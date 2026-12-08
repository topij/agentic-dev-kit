"""Stdlib-only reader for ``config/dev-model.yaml`` — the kit's single config surface.

Why not PyYAML: the kit's engines are deliberately dependency-free where they sit
in a hot loop (``pr_watch.py`` declares ``dependencies = []``) or run from a git
hook, so *requiring* a third-party parser just to read a config value is what
forces adopters to hardcode the value into the engine instead — the exact
Principle #10 failure the config surface exists to prevent.

This parses the **deliberately simple, hand-authored** subset the kit's config
actually uses, and nothing else:

- nested block mappings (``review:`` / ``linear:`` / ``tiers:``), any depth
- scalars, with ``#`` comments stripped and one layer of matching quotes removed
- inline flow lists — ``bots: [coderabbit, bugbot]`` / ``[]``
- block lists of scalars (``- coderabbit``)
- block lists of mappings (``doc_budgets``)
- ``true``/``false``/``null`` and integers coerced to Python types

It is **not** a YAML implementation: no anchors, no multi-line scalars, no flow
mappings, no multi-document streams. A construct it does not understand is
skipped rather than guessed at. If you need those, use PyYAML directly — do not
reach for ``devmodel_config.py``, which is superseded and has no callers (see its
docstring). What the suite actually pins is this module against ``yaml.safe_load``:
``test_kitconfig.py`` asserts ``kitconfig.loads(text) == yaml.safe_load(text)`` over
every construct the kit uses, behind an ``importorskip``.

Usage:
    from kitconfig import get, load_config

    config = load_config()                              # config/dev-model.yaml
    branch = get(config, "vcs.protected_branch")         # fail-loud if absent
    bots = get(config, "review.bots", [])                # optional, with default
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_PATH = "config/dev-model.yaml"

# A dash item opens a MAPPING only when it really looks like `key: value` —
# YAML requires the colon be followed by whitespace or end-of-line. Testing for
# a bare `":" in body` instead turns `- https://example.com` into
# {"https": "//example.com"}: a silent guess, which this module's contract
# explicitly forbids in favour of skipping.
_DASH_MAPPING_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]*:(?:\s|$)")

# Sentinel so `get()` can distinguish "no default supplied" from a legitimate
# default of None.
_MISSING = object()

def repo_root(start: Path | None = None) -> Path:
    """Nearest ancestor carrying a ``.git`` entry (dir in a checkout, file in a
    linked worktree). Walking up for the marker — rather than counting
    ``parents[N]`` — is what lets the kit be vendored at any depth
    (``scripts/devkit/lib/``) without rewriting a single path.

    KNOWN LIMITATION, and it is deliberate (issue #60 stays open). When there is
    no ``.git`` anywhere — an exported tarball, a ``GIT_DIR``-only setup — the
    fallback is depth arithmetic calibrated for the kit's OWN ``scripts/lib/``
    layout. From the vendored ``scripts/devkit/lib/`` layout it yields
    ``<repo>/scripts``, and ``load_config`` then fails naming a path that does
    not exist.

    That is a WRONG answer, but a LOUD and LOCAL one, and it is the better of
    the two available failures. The obvious fix — also probe upward for
    ``config/dev-model.yaml`` — was implemented twice here and escaped both
    times: unbounded it walks to ``/``; bounded to the deepest prescribed layout
    it still reaches one directory above the root in the SHALLOWEST layout. Both
    versions returned a FOREIGN project's root from a tree the arithmetic
    resolved correctly, silently, to a caller that rewrites the paths it is
    given. Two failed tightenings on a path this load-bearing is the signal to
    remove the mechanism, not to tighten it a third time
    (``safety-critical-changes.md`` rule 1).

    A depth bound cannot work, and that is worth stating so nobody tries again:
    the root sits at ``parents[2]`` in one prescribed layout and ``parents[3]``
    in the other, so no single bound distinguishes "the root" from "one above
    the root" without knowing the layout it is trying to discover. A probe that
    validated a candidate against its own ``paths.engines`` could work; a depth
    bound cannot.
    """
    here = (start or Path(__file__)).resolve()
    for candidate in (here, *here.parents):
        if (candidate / ".git").exists():
            return candidate
    return here.parents[2] if len(here.parents) >= 3 else here.parent


def _strip_comment(value: str) -> str:
    """Drop a trailing ``#`` comment that is outside quotes.

    Naive splitting on ``#`` would truncate a legitimate value containing one
    (a URL fragment, a branch pattern). Track quote state instead.
    """
    quote: str | None = None
    for i, ch in enumerate(value):
        if quote is None and ch in ("'", '"'):
            quote = ch
        elif quote is not None and ch == quote:
            quote = None
        # Only a `#` preceded by whitespace (or at the start) opens a comment,
        # matching YAML — so `chore/triage-{date}-{session}#1` keeps its suffix.
        elif quote is None and ch == "#" and (i == 0 or value[i - 1] in (" ", "\t")):
            return value[:i]
    return value


# Transcribed from PyYAML's own float resolver, not approximated from it — the
# sign rules are asymmetric in a way no reasonable guess reproduces:
#   - the exponent's [-+] is REQUIRED  (`1.0e+3` is a float, `1.0e3` a string)
#   - a leading sign is allowed on `digits.digits` but NOT on `.digits`
#     (`-0.5` is a float, `-.5` a string)
#   - `_` is a digit separator anywhere in the mantissa (`1_0.5` -> 10.5)
# Omits PyYAML's `.inf` / `.nan` / sexagesimal (`1:30.0`) branches — see _coerce.
_YAML_FLOAT_RE = re.compile(
    r"""^(?:
          [-+]? [0-9][0-9_]* \. [0-9_]*  (?:[eE][-+][0-9]+)?   # 1.  1.5  -0.5  1_0.5
        |        \.          [0-9][0-9_]* (?:[eE][-+][0-9]+)?  # .5   (unsigned only)
        )$""",
    re.VERBOSE,
)


def _coerce(raw: str) -> Any:
    """Turn one scalar token into a Python value."""
    text = _strip_comment(raw).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1]
    if text in ("", "~", "null"):
        return None
    low = text.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        return int(text)
    except ValueError:
        pass
    # Floats, matched against YAML 1.1's own resolver rather than handed to
    # `float()`. `float()` accepts `nan`, `inf` and `1e5`, and PyYAML resolves
    # all three as STRINGS — so the loose version would trade one divergence
    # from the parity invariant for three more. Note the exponent's sign is
    # mandatory: PyYAML reads `1.0e+3` as 1000.0 but `1.0e3` as the string
    # "1.0e3", and matching that exactly is the whole point of using its rule
    # instead of an approximation of it.
    #
    # Two known, deliberate gaps remain, both pinned by the parity test: YAML
    # 1.1's `.inf` / `.nan` special forms, and its sexagesimal floats (`1:30.0`
    # → 90.0). Neither is meaningful as a config value in this kit, and
    # supporting them would mean carrying YAML's special-form table for no
    # adopter benefit.
    if _YAML_FLOAT_RE.match(text):
        try:
            return float(text.replace("_", ""))  # `_` is a YAML digit separator
        except ValueError:  # pragma: no cover — the pattern already guarantees this
            return text
    return text


def _parse_flow_list(text: str) -> list[Any]:
    """``[a, b, "c d"]`` -> ``["a", "b", "c d"]``. Empty ``[]`` -> ``[]``."""
    inner = text.strip()[1:-1].strip()
    if not inner:
        return []
    items: list[str] = []
    current = ""
    quote: str | None = None
    for ch in inner:
        if quote is None and ch in ("'", '"'):
            quote = ch
            current += ch
        elif quote is not None and ch == quote:
            quote = None
            current += ch
        elif quote is None and ch == ",":
            items.append(current)
            current = ""
        else:
            current += ch
    items.append(current)
    return [_coerce(item) for item in items if item.strip()]


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def loads(text: str) -> dict[str, Any]:
    """Parse the supported subset of a config document into nested dicts/lists."""
    # Each frame is (indent, container, kind). Dedenting pops frames until the
    # indent matches — but a LIST frame pops on a different rule than a mapping
    # frame, because YAML lets a block list sit at the SAME indent as its key:
    #
    #     doc_budgets:          doc_budgets:
    #     - path: a       vs      - path: a
    #       budget: 1               budget: 1
    #
    # Both are valid and both appear in the wild (formatters emit the left one).
    # A single `indent <= frame_indent` rule handles only the right one and
    # silently corrupts the left — the list is never created, its dashes are
    # dropped, and its nested keys land in the PARENT mapping.
    root: dict[str, Any] = {}
    stack: list[tuple[int, Any, str]] = [(-1, root, "map")]

    def pop_to(indent: int, *, for_dash: bool) -> None:
        # A mapping frame closes when a line is at or left of its indent. A list
        # frame closes at or left of its DASH indent for a key-line, but a dash
        # at exactly that indent is the next sibling item, so it must not close.
        while len(stack) > 1:
            frame_indent, _, kind = stack[-1]
            if kind == "list" and for_dash:
                if indent < frame_indent:
                    stack.pop()
                    continue
                break
            if indent <= frame_indent:
                stack.pop()
                continue
            break

    lines = text.splitlines()
    index = 0
    while index < len(lines):
        raw_line = lines[index]
        index += 1
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = _indent_of(raw_line)
        is_dash = stripped.startswith("- ") or stripped == "-"

        pop_to(indent, for_dash=is_dash)
        container = stack[-1][1]

        # ---- list item ----------------------------------------------------
        if is_dash:
            item_body = stripped[2:].strip() if stripped != "-" else ""
            if not isinstance(container, list):
                continue  # a stray dash with no owning key — skip, never guess
            if _DASH_MAPPING_KEY.match(item_body):
                # `- path: docs/handoff.md` opens a mapping item whose remaining
                # keys are indented further on the following lines. A scalar that
                # merely contains a colon (`- https://host/p`) does not.
                item: dict[str, Any] = {}
                container.append(item)
                key, _, value = item_body.partition(":")
                item[key.strip()] = _coerce(value)
                # Keys of this item sit right of the dash column.
                stack.append((indent + 1, item, "map"))
            else:
                container.append(_coerce(item_body))
            continue

        # ---- `key:` or `key: value` ---------------------------------------
        if ":" not in stripped:
            continue
        key, _, value = stripped.partition(":")
        key = key.strip()
        value = _strip_comment(value).strip()
        if not isinstance(container, dict):
            continue

        if value.startswith("[") and value.endswith("]"):
            container[key] = _parse_flow_list(value)
        elif value:
            container[key] = _coerce(value)
        else:
            # Bare `key:` — a nested mapping or a block list, decided by the next
            # meaningful line. Peeking (rather than defaulting to {} and mutating
            # later) keeps the container type correct from the start.
            nxt = next(
                (
                    line
                    for line in lines[index:]
                    if line.strip() and not line.strip().startswith("#")
                ),
                None,
            )
            nxt_indent = _indent_of(nxt) if nxt is not None else -1
            nxt_is_dash = nxt is not None and (
                nxt.strip().startswith("- ") or nxt.strip() == "-"
            )
            if nxt_is_dash and nxt_indent >= indent:
                # A block list may sit at or right of its key's indent.
                # The frame records the DASH indent so sibling items survive.
                container[key] = []
                stack.append((nxt_indent, container[key], "list"))
            elif nxt is not None and nxt_indent > indent:
                container[key] = {}
                stack.append((indent, container[key], "map"))
            else:
                container[key] = None  # `key:` with nothing under it
    return root


_DANGLING_YAML_TOKENS = {"|", ">", "|-", ">-", "|+", ">+", "&", "*"}


def _deep_merge(
    base: dict[str, Any], overlay: dict[str, Any], where: str, problems: list[str]
) -> dict[str, Any]:
    """Overlay wins per leaf; maps merge, everything else replaces.

    Anything it will not merge is appended to ``problems`` rather than applied, and
    ``load_config`` turns a non-empty ``problems`` into a ``ValueError``. The branches
    below each carry their own message and the reason it exists — read them there
    rather than from a summary here, which has drifted from the code in every review
    round so far (it said "two shapes" while implementing six).

    The through-line: an overlay *supplies values* for keys the tracked file already
    declares. It is never the schema, and it never deletes.
    """
    out = dict(base)
    for key, value in overlay.items():
        path = f"{where}.{key}" if where else key
        if key not in base:
            problems.append(f"  {path} — no such key in the tracked config")
            continue
        if value is None and base[key] is not None:
            problems.append(
                f"  {path} — nothing cannot replace a value; "
                f"a key with no value is almost always a typo or a stray indent"
            )
            continue
        if isinstance(value, dict) and not value:
            # `notify:` whose child lost its colon parses to an empty block. Merging
            # it is a clean no-op, so the overlay silently applies nothing — the
            # failure every other rule here exists to prevent (panel, adversarial).
            problems.append(
                f"  {path} — this block sets nothing; its children did not parse "
                f"(a missing colon, or a tab where spaces are required)"
            )
            continue
        if isinstance(value, str) and value.strip() in _DANGLING_YAML_TOKENS:
            # A bare `|` / `>` / anchor token is YAML syntax the reader could not
            # complete, landing verbatim as the value — worse than a no-op.
            problems.append(
                f"  {path} — the value is the bare YAML token {value.strip()!r}, "
                f"which means its block or anchor did not parse"
            )
            continue
        if isinstance(base[key], dict):
            if not isinstance(value, dict):
                problems.append(
                    f"  {path} — a {type(value).__name__} cannot replace a block; "
                    f"set the keys under it instead"
                )
                continue
            out[key] = _deep_merge(base[key], value, path, problems)
        elif isinstance(value, dict):
            problems.append(
                f"  {path} — a block cannot replace a plain value; "
                f"the tracked file declares this as a single value"
            )
            continue
        else:
            out[key] = value
    return out


#: Dotted key prefixes a local overlay may set.
#:
#: A key belongs here only if EVERY reader of it merges the overlay — including
#: readers that are prose instructions to an agent rather than code. Widening this
#: list means enumerating them and checking each. `tracker.*` was here and failed
#: that bar; `test_tracker_is_not_overlayable` records why.
#:
#: ``state.test_guard_exclude`` names directories in THIS checkout's ``state/``;
#: its one reader is ``<engine-dir>/conftest.py``, which loads with the overlay.
#:
#: ``systemize.operator_logins`` is an identity: the forge logins whose review
#: findings ``post-merge-systemize`` trusts (#1296). It is read by
#: ``systemize/config.py``'s ``load_settings``, which loads with the overlay, and by
#: ``post-merge-systemize.md``, which reads the merged view. ``init.sh`` writes the
#: tracked value and never reads it back for a decision. The trust argument: the
#: overlay is a file local to one checkout, so whoever can write it can already
#: edit the tracked config there, and it grants nothing that person lacks. That
#: holds only while the overlay is untracked: one committed with ``git add -f``
#: would reach every checkout of its branch through a pull request that does not
#: change ``config/dev-model.yaml``. So ``load_config`` refuses an overlay Git
#: tracks (``_tracked_overlay``), which an adopter cannot decline the way it can
#: decline a test file (#1538); ``test_no_local_config_overlay_is_tracked`` in
#: ``test_kitconfig.py`` also fails CI on such a pull request. What the key adds is that the kit
#: repository can name its own operator without the shipped template, which every
#: adopter copies, trusting that foreign identity. A checkout without the file
#: reads the tracked value only: a fresh clone, or a worktree made by plain
#: ``git worktree add``. ``dev_session.sh`` copies the primary checkout's overlay
#: into a lane it creates when the lane's base ref ignores the file.
#:
#: ``review.fallback_panel.subscription_route.operator_logins`` is an identity on
#: the same footing (#1534): the logins whose pull requests may be reviewed on the
#: operator's subscription with no credential-free boundary. Empty, as shipped,
#: turns the route off. Its readers are ``pr_watch.py``'s
#: ``subscription_route_logins``, which takes this overlay's value over the tracked
#: one read at the pull request's base (``panel_prompt.py`` reaches it through
#: that function), and ``kit_doctor.py``, which loads with the overlay and reads
#: the checkout's merged value, advisory only. No shell script and no workflow
#: document reads it. The overlay is what lets the kit repository turn the route on
#: for itself while every adopter copying the tracked file gets it off.
OVERLAYABLE_PREFIXES = (
    "notify.user_key",
    "review.fallback_panel.subscription_route.operator_logins",
    "state.test_guard_exclude",
    "systemize.operator_logins",
)


def _overlay_paths(node: Any, where: str = "") -> list[str]:
    """Every dotted leaf path an overlay sets, so each can be checked in turn."""
    if not isinstance(node, dict) or not node:
        return [where] if where else []
    out: list[str] = []
    for key, value in node.items():
        out.extend(_overlay_paths(value, f"{where}.{key}" if where else key))
    return out


def _git_entry_above(directory: Path) -> Path | None:
    """The nearest ``.git`` entry at or above ``directory`` that is a repository
    Git failed to read, if any.

    A gitfile counts (its gitdir may be missing or moved), and so does a ``.git``
    directory that is not empty, or cannot be listed. An empty ``.git``
    directory is not a repository, so it does not count.
    """
    for candidate in (directory.resolve(), *directory.resolve().parents):
        entry = candidate / ".git"
        if not os.path.lexists(entry):
            continue
        # An unreadable `.git` cannot be shown empty, so it counts as a
        # repository: `lexists` would read EACCES as absence.
        try:
            if not stat.S_ISDIR(os.lstat(entry).st_mode) or os.listdir(entry):
                return entry
        except OSError:
            return entry
    return None


def _tracked_overlay(overlay_path: Path) -> list[str]:
    """The names Git's index holds for the overlay, in any letter case (#1538).

    ``:(top,icase)`` over the path from the repository's top, because a
    case-insensitive filesystem serves a tracked ``Config/Dev-Model.Local.yaml``
    to the loader's lower-case path. Every inherited
    ``GIT_*`` variable is dropped, so an exported ``GIT_DIR`` or ``GIT_INDEX_FILE``
    cannot point the read at another repository or index. The read is of the
    repository's default index, so a commit staged in an alternate index (a
    hook run under ``git commit -a``) is not seen here; the test that fails a
    tracked overlay in CI covers that commit. A directory outside any
    repository tracks nothing, once no unreadable repository sits above it. Any other failed read raises, because an
    empty answer is what lets the overlay apply.
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["LC_ALL"] = "C"

    def git(*args: str) -> subprocess.CompletedProcess[bytes] | None:
        try:
            result = subprocess.run(
                ["git", "-C", str(overlay_path.parent), *args],
                capture_output=True, env=env, timeout=60, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError(
                f"cannot tell whether Git tracks the local config overlay {overlay_path} ({exc}); "
                f"refusing to apply it"
            ) from exc
        if result.returncode != 0:
            stderr = result.stderr.decode(errors="replace").strip()
            # Git says the same words for a repository it cannot read (a gitfile
            # naming a missing gitdir, a moved main worktree, a corrupt HEAD), so
            # the words alone do not mean "outside any repository": that is
            # established here by finding no `.git` entry above the overlay.
            if "not a git repository" in stderr and not _git_entry_above(overlay_path.parent):
                return None
            raise ValueError(
                f"cannot tell whether Git tracks the local config overlay {overlay_path} "
                f"(git {args[0]} exit {result.returncode}: {stderr}); refusing to apply it"
            )
        return result

    # The whole path from the repository's top is matched without case, not
    # only the file name: `-C` the overlay's directory alone would prefix the
    # pathspec with that directory's on-disk spelling, so a tracked
    # `Config/dev-model.local.yaml` served as `config/...` would go unseen.
    prefix = git("rev-parse", "--show-prefix")
    if prefix is None:
        return []
    relative = os.fsdecode(prefix.stdout).rstrip("\n") + overlay_path.name
    result = git("ls-files", "-z", "--", f":(top,icase,literal){relative}")
    if result is None:
        return []
    return [name for name in result.stdout.decode(errors="replace").split("\0") if name]


def load_config(path: str | Path = DEFAULT_CONFIG_PATH, *, overlay: bool = True) -> dict[str, Any]:
    """Load and parse the config. A relative path resolves against the repo root.

    Merges a gitignored sibling ``<name>.local.<ext>`` over the tracked file for the
    keys in :data:`OVERLAYABLE_PREFIXES`, so a value that must not enter git can be
    supplied without committing it. The tracked file stays the schema of record.

    ``overlay=False`` reads the tracked file alone — what a test asserting something
    about the *shipped* config needs.

    Raises ``FileNotFoundError`` if the tracked file is absent. A missing overlay is
    silent; an overlay that exists and cannot be applied raises ``ValueError`` naming
    what it refused and why. That includes an overlay Git tracks: a committed one
    would set its keys for every checkout of the branch (#1538).
    """
    target = Path(path)
    if not target.is_absolute():
        target = repo_root() / target
    if not target.is_file():
        raise FileNotFoundError(
            f"dev-model config not found: {target} (run ./init.sh, or pass an explicit path)"
        )
    config = loads(target.read_text(encoding="utf-8"))

    overlay_path = target.with_suffix(f".local{target.suffix}")
    if overlay and overlay_path.is_file():
        tracked = _tracked_overlay(overlay_path)
        if tracked:
            raise ValueError(
                f"local config overlay is tracked by Git: {overlay_path} (index holds "
                f"{', '.join(tracked)}). A committed overlay sets its keys, among them "
                f"systemize.operator_logins, for every checkout of the branch. Remove it "
                f"from the index with 'git rm --cached <path>' and keep "
                f"'config/*.local.yaml' in .gitignore."
            )
        raw = overlay_path.read_text(encoding="utf-8")
        overlay_data = loads(raw)
        # `loads()` yields {} for anything it cannot read as a mapping. Content
        # that produced no keys at all is a syntax error (a line with no colon,
        # say), not an empty overlay — but a file holding only comments or YAML's
        # structural markers legitimately IS empty, so those do not count as
        # content.
        structural = {"---", "...", "{}", "null", "~"}
        has_content = any(
            stripped and not stripped.startswith("#") and stripped not in structural
            for stripped in (line.strip() for line in raw.splitlines())
        )
        if has_content and not overlay_data:
            raise ValueError(
                f"local config overlay has content but produced no keys: {overlay_path} "
                f"(expected a mapping like 'notify:\\n  user_key: \"…\"')"
            )
        problems: list[str] = []
        for leaf in _overlay_paths(overlay_data):
            # An ANCESTOR of an overlayable key passes here on purpose — a
            # valueless `notify:` yields the path `notify`, and the block/None
            # guards below say something far more useful about it than "not
            # overlayable" would.
            allowed = leaf.startswith(OVERLAYABLE_PREFIXES) or any(
                (prefix.rstrip(".") + ".").startswith(f"{leaf}.") for prefix in OVERLAYABLE_PREFIXES
            )
            if not allowed:
                problems.append(
                    f"  {leaf} — not overlayable. Only {', '.join(OVERLAYABLE_PREFIXES)} "
                    f"may be set locally; everything else is also read by shell "
                    f"scripts that do not merge this file, so an override here would "
                    f"apply in Python engines and silently not in them"
                )
        merged = _deep_merge(config, overlay_data, "", problems)
        if problems:
            raise ValueError(
                f"local config overlay cannot be applied: {overlay_path}\n"
                + "\n".join(problems)
                + f"\nThe overlay supplies values for keys {target.name} already declares; "
                f"it is not the schema. Check indentation (tabs do not indent YAML) "
                f"and spelling against the tracked file."
            )
        config = merged
    return config


def get(config: dict[str, Any], dotted_key: str, default: Any = _MISSING) -> Any:
    """Look up a dotted key (``"review.bots"``) in a loaded config.

    Fail-loud (``KeyError``) when the key is missing and no ``default`` is given:
    a required key silently reading as ``None`` is how an engine ends up writing
    to the wrong path with no signal.
    """
    node: Any = config
    parts = dotted_key.split(".")
    for i, part in enumerate(parts):
        if not isinstance(node, dict) or part not in node:
            if default is not _MISSING:
                return default
            raise KeyError(
                f"required config key '{dotted_key}' not found "
                f"(missing at '{'.'.join(parts[: i + 1])}')"
            )
        node = node[part]
    return node


def resolve_path(config: dict[str, Any], dotted_key: str, *, root: Path | None = None) -> Path:
    """Resolve a config path value (``"paths.handoff"``) to an absolute ``Path``.

    A relative value resolves against the repo root (or ``root`` if given); an
    already-absolute value passes through unchanged.
    """
    value = get(config, dotted_key)
    candidate = Path(str(value))
    if candidate.is_absolute():
        return candidate
    return (root or repo_root()) / candidate


def get_str_list(config: dict[str, Any], dotted_key: str, default: list[str]) -> list[str]:
    """``get`` narrowed to a list of strings, tolerating a single scalar.

    Config lists are hand-authored, so a lone value written without brackets
    (``informational_checks: coderabbit``) is accepted as a one-item list rather
    than silently iterated character-by-character.
    """
    value = get(config, dotted_key, None)
    if value is None:
        return list(default)
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(item) for item in value if item is not None]
    return list(default)
