"""Strict configuration, identity, state, and operation models."""

from __future__ import annotations

import os
import re
import subprocess
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

import merge_predicate
from kitconfig import get, load_config, repo_root
from subprocess_runner import CommandError, CommandFailed, run_stdout, without_git_environment

from .canonical import CanonicalError, decode_bytes, digest, digest_bytes, loads_exact

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
OID_RE = re.compile(r"^[0-9a-f]{40,64}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
PHASES = {
    "reserved",
    "propose",
    "notification-delivery",
    "awaiting-approval",
    "tracker-write",
    "forge-finalize",
    "archive-sweep",
    "completed",
}
CAPABILITIES = (
    "repository-config-read",
    "shared-state-resolver",
    "single-writer-state-gate",
    "frozen-inbox-state",
    "draft-finalize-engine-set",
    "notification-thread",
    "tracker-write-readback",
    "forge-pr-write-readback",
    "pr-watch",
    "runtime-compute-selection",
)


# Machine-readable refusal reasons a result's `refusal_code` carries, so an
# automated caller can tell an identity or configuration refusal from other
# refusals without parsing `detail` (#1103). A refusal no site classifies is
# `unclassified`; the code never turns a refusal into anything else.
REFUSAL_CODES = (
    "repository-identity",
    "configuration-identity",
    "single-writer-gate",
    "active-state",
    "invalid-invocation",
    "unclassified",
)


class TriageError(RuntimeError):
    def __init__(self, message: str, *, outcome: str = "hard-stop", code: str = "unclassified") -> None:
        super().__init__(message)
        self.outcome = outcome
        self.code = code if code in REFUSAL_CODES else "unclassified"


_CODE_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_LIST_MARKER = re.compile(r"^([ \t]*)[-*+](?=[ \t])")


def _editor_list_form(body: str) -> str:
    """Compare a body's lists as Linear's editor stores them, outside fenced code.

    Each unordered-list marker is spelled `-`, and a single empty line between
    a text line and the list item that follows it is dropped. A text line is any
    line with non-space content that is not a list item and not fenced code, so
    a heading, quote or ordered item counts. A fence delimiter is neither, so a
    blank line beside one stays.
    """
    lines = body.split("\n")
    # For each line: "code" inside a fence or a delimiter, "list", "blank",
    # "space" (whitespace only) or "text".
    kinds = []
    fence = ""
    for index, line in enumerate(lines):
        opened = _CODE_FENCE.match(line)
        if fence:
            if (opened and opened.group(1)[0] == fence[0] and len(opened.group(1)) >= len(fence)
                    and not line[opened.end():].strip()):
                fence = ""
            kinds.append("code")
        elif opened:
            fence = opened.group(1)
            kinds.append("code")
        elif _LIST_MARKER.match(line):
            lines[index] = _LIST_MARKER.sub(r"\1-", line, count=1)
            kinds.append("list")
        else:
            kinds.append("blank" if line == "" else "text" if line.strip() else "space")
    return "\n".join(
        line for index, line in enumerate(lines)
        if not (kinds[index] == "blank" and 0 < index < len(lines) - 1
                and kinds[index - 1] == "text" and kinds[index + 1] == "list")
    )


_BACKTICKS = re.compile(r"`+")
_BACKSLASH_PAIR = re.compile(r"\\(.)", re.DOTALL)
# Lines that may open a block of their own, so a code span cannot run into them
# from the line above. Markdown does not settle every case from one line: an
# ordered item not numbered 1, or a list item with no content, interrupts a
# paragraph only inside a list. So there are two readings: one that ends a
# span's search at every candidate (`_MAY_START_BLOCK`), and one that ends it
# only where a paragraph is always interrupted (`_INTERRUPTS_PARAGRAPH`).
_MAY_START_BLOCK = re.compile(r" {0,3}(?:[-*+](?:[ \t]|$)|#{1,6}(?:[ \t]|$)|>|\d{1,9}[.)](?:[ \t]|$))")
_INTERRUPTS_PARAGRAPH = re.compile(r" {0,3}(?:[-*+][ \t]+\S|#{1,6}(?:[ \t]|$)|>|1[.)][ \t]+\S)")
# A block that is one line long, so the line after it starts a block too: an
# ATX heading, a thematic break, or a setext underline.
_ONE_LINE_BLOCK = re.compile(
    r" {0,3}(?:#{1,6}(?:[ \t].*)?|(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,}|=+[ \t]*|-+[ \t]*)$"
)
# A link reference definition, `[label]: destination`, escaped or not.
_REFERENCE_DEFINITION = re.compile(r"(?m)^ {0,3}\\?\[[^\n]*?\\?\]:")


def _code_intervals(segment: str) -> list[tuple[int, int]]:
    """Where a run of lines holds inline code, as [start, end) offsets.

    A span opens at a run of backticks (one escaped by an odd number of
    backslashes loses that backtick) and closes at the next run of exactly the
    same length. Should an opening run have no closing run, the rest of the
    segment counts as code: where the comparison cannot tell whether text is
    code, it keeps that text exact.
    """
    intervals = []
    search = 0
    while True:
        opener = _BACKTICKS.search(segment, search)
        if opener is None:
            return intervals
        start, end = opener.span()
        backslash = start
        while backslash and segment[backslash - 1] == "\\":
            backslash -= 1
        if (start - backslash) % 2:
            start += 1
            if start == end:
                search = end
                continue
        closer = next((run for run in _BACKTICKS.finditer(segment, end) if len(run.group(0)) == end - start), None)
        if closer is None:
            intervals.append((start, len(segment)))
            return intervals
        intervals.append((start, closer.end()))
        search = closer.end()


def _unescape_brackets(text: str, after: str) -> str:
    r"""Spell `\[` as `[` and `\]` as `]`, reading backslash pairs left to right.

    A pair is read as a whole, so `\\[` (an escaped backslash, then a bracket)
    keeps its bytes, and no other escape changes. A `\]` followed by `(`, `[`
    or `:` keeps its bytes too: unescaped, it could close a link, an image or a
    reference, which renders differently from a literal bracket. `after` is the
    text that follows `text` on its line.
    """
    def spell(pair: re.Match[str]) -> str:
        if pair.group(1) == "[":
            return "["
        if pair.group(1) == "]" and (text[pair.end():] + after)[:1] not in ("(", "[", ":"):
            return "]"
        return pair.group(0)
    return _BACKSLASH_PAIR.sub(spell, text)


def _editor_bracket_form(body: str) -> str:
    r"""Compare a body's square brackets as Linear's editor stores them.

    Linear returns a literal `[` or `]` as `\[` or `\]` (CUS-2063, 2026-12-08,
    #1563), so outside fenced code and inline code spans each escaped bracket
    is spelled bare (`_unescape_brackets`). Fenced code and code spans keep
    every byte. A fence counts as `_editor_list_form` counts it. A span is
    looked for within a run of lines that no blank line, fence line or block
    start interrupts, under both readings of a block start; a bracket that
    either reading puts in code keeps its bytes. A body holding a link
    reference definition relaxes no bracket, since any `[label]` in it may be
    a link.
    """
    if _REFERENCE_DEFINITION.search(body):
        return body
    lines = body.split("\n")
    offsets = []
    position = 0
    for line in lines:
        offsets.append(position)
        position += len(line) + 1
    content: list[int] = []
    fence = ""
    for index, line in enumerate(lines):
        opened = _CODE_FENCE.match(line)
        if fence:
            if (opened and opened.group(1)[0] == fence[0] and len(opened.group(1)) >= len(fence)
                    and not line[opened.end():].strip()):
                fence = ""
        elif opened:
            fence = opened.group(1)
        else:
            content.append(index)
    code: list[tuple[int, int]] = []
    for starts_block in (_MAY_START_BLOCK, _INTERRUPTS_PARAGRAPH):
        segments: list[list[int]] = []
        previous_one_line = False
        for index in content:
            line = lines[index]
            if not line.strip():
                continue
            one_line = bool(_ONE_LINE_BLOCK.match(line))
            if (not segments or previous_one_line or one_line or segments[-1][-1] != index - 1
                    or starts_block.match(line)):
                segments.append([])
            segments[-1].append(index)
            previous_one_line = one_line
        for segment in segments:
            first = offsets[segment[0]]
            text = body[first:offsets[segment[-1]] + len(lines[segment[-1]])]
            code.extend((first + start, first + end) for start, end in _code_intervals(text))
    merged: list[list[int]] = []
    for start, end in sorted(code):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    out = []
    prose = set(content)
    cursor_interval = 0
    for index, line in enumerate(lines):
        if index not in prose:
            out.append(line)
            continue
        first, last = offsets[index], offsets[index] + len(line)
        while cursor_interval < len(merged) and merged[cursor_interval][1] <= first:
            cursor_interval += 1
        pieces, cursor, scan = [], 0, cursor_interval
        while scan < len(merged) and merged[scan][0] < last:
            start, end = merged[scan][0] - first, min(merged[scan][1], last) - first
            if start > cursor:
                pieces.append(_unescape_brackets(line[cursor:start], line[start:start + 1]))
            pieces.append(line[max(cursor, start):end])
            cursor = max(cursor, end)
            scan += 1
        pieces.append(_unescape_brackets(line[cursor:], ""))
        out.append("".join(pieces))
    return "\n".join(out)


def _editor_form(body: str) -> str:
    return _editor_bracket_form(_editor_list_form(body))


def tracker_payload_matches(observed: Any, approved: dict[str, Any]) -> bool:
    r"""Whether a tracker read-back carries the approved payload.

    Linear stores Markdown through its editor, which rewrites some of it
    whatever was sent. It returns every bullet as `*` (CUS-1670, 2026-10-05)
    and puts an empty line between a text line and a list item that follows it
    (CUS-1862, 2026-10-29, #1291): `_editor_list_form`. It returns a literal
    square bracket outside code as `\[` or `\]` (CUS-2063, 2026-12-08, #1563):
    `_editor_bracket_form`. So both sides are compared in that form
    (`_editor_form`). Every other byte of the title, body, project and labels
    must still be equal, and the read-back keeps the bytes the tracker
    returned.
    """
    if not isinstance(observed, dict) or not isinstance(observed.get("body"), str) or not isinstance(approved.get("body"), str):
        return False
    return (digest({**observed, "body": _editor_form(observed["body"])})
            == digest({**approved, "body": _editor_form(approved["body"])}))


def tracker_destination(tracker: dict[str, Any]) -> dict[str, Any]:
    try:
        host = urlparse(str(tracker.get("url", ""))).hostname
    except ValueError as exc:
        raise TriageError("tracker.url is malformed", outcome="operator-held") from exc
    destination = {
        "backend": tracker.get("backend"),
        "host": host,
        "repository": tracker.get("project_name"),
        "project": tracker.get("project_name"),
    }
    if destination["backend"] == "linear":
        linear = tracker.get("linear")
        if not isinstance(linear, dict):
            raise TriageError("tracker.linear must be a mapping", outcome="operator-held")
        for key in ("team_id", "project_id"):
            value = linear.get(key)
            if not isinstance(value, str) or not value.strip():
                raise TriageError(f"tracker.linear.{key} is required", outcome="operator-held")
            destination[key] = value
        label = linear.get("label_name", "")
        if not isinstance(label, str):
            raise TriageError("tracker.linear.label_name must be a string", outcome="operator-held")
        destination["label_name"] = label
        if destination["host"] != "linear.app" or not isinstance(destination["project"], str) or not destination["project"]:
            raise TriageError("Linear requires tracker.url on linear.app and project_name", outcome="operator-held")
    return destination


@dataclass(frozen=True)
class Paths:
    repo: Path
    friction_log: Path
    archive: Path
    engine_dir: Path
    state_fragment: str
    gate_fragment: str
    recovery_pattern: str
    frozen_pattern: str
    report_root: Path
    report_pattern: str


@dataclass(frozen=True)
class Settings:
    config: dict[str, Any]
    fingerprint: str
    paths: Paths
    protected_branch: str
    triage_branch_pattern: str
    analysis_tier: str
    draft_engine: Path
    finalize_engine: Path
    engine_mode: str
    commit_subject: str
    tracker: dict[str, Any]
    notify: dict[str, Any]


def _required(config: dict[str, Any], name: str) -> Any:
    try:
        return get(config, name)
    except (KeyError, TypeError) as exc:
        raise TriageError(
            f"missing configuration key {name}; refresh init.sh and rerun ./init.sh --no-clobber"
        ) from exc


def _fragment(value: Any, name: str, placeholders: tuple[str, ...] = ()) -> str:
    if not isinstance(value, str) or not value:
        raise TriageError(f"{name} must be a non-empty string")
    pure = PurePosixPath(value)
    if pure.is_absolute() or ".." in pure.parts:
        raise TriageError(f"{name} must be a contained relative path")
    for placeholder in placeholders:
        if "{" + placeholder + "}" not in value:
            raise TriageError(f"{name} must contain {{{placeholder}}}")
    return value


def _engine_path(engine_dir: Path, value: Any, name: str) -> Path:
    fragment = _fragment(value, name)
    candidate = engine_dir / fragment
    resolved_parent = candidate.parent.resolve()
    engine_root = engine_dir.resolve()
    if not resolved_parent.is_relative_to(engine_root):
        raise TriageError(f"{name} escapes paths.engines")
    if candidate.exists() and (candidate.is_symlink() or not candidate.is_file()):
        raise TriageError(f"{name} is not a contained regular file")
    if candidate.exists() and not candidate.resolve().is_relative_to(engine_root):
        raise TriageError(f"{name} resolves outside paths.engines")
    return candidate


def _repo_path(root: Path, value: Any, name: str) -> Path:
    fragment = _fragment(value, name)
    candidate = root / fragment
    resolved_parent = candidate.parent.resolve()
    if not resolved_parent.is_relative_to(root):
        raise TriageError(f"{name} escapes the repository")
    if candidate.exists() and (candidate.is_symlink() or not candidate.is_file()):
        raise TriageError(f"{name} is not a contained regular file")
    if candidate.exists() and not candidate.resolve().is_relative_to(root):
        raise TriageError(f"{name} resolves outside the repository")
    return candidate


# The configuration a triage run's `config_fingerprint` binds (#1303): every key
# `load_settings` reads into `Settings`, and nothing else. A change to a key the
# triage engines never read (`review.*`, say) no longer strands a held session,
# while a change to one they act on still refuses it. `pr_watch.py`, which the
# forge provider runs as a subprocess, reads `review.*` itself at watch time; that
# is deliberate: the review gate the sweep PR must pass is the one current when it
# is watched, and the triage engine never merges. `models.tiers` is read only
# to check that `triage.analysis_tier` names a tier, a load-time precondition
# rather than a value the run acts on, so it is left out. A test pins this list
# against the `_required` calls below, so a key read later cannot be missed.
FINGERPRINT_SCOPE = "triage-consumed-config/v1"
FINGERPRINT_KEYS = (
    "paths.engines",
    "paths.friction_log",
    "paths.friction_log_archive",
    "state.dirname",
    "triage.state_path",
    "triage.gate_path",
    "triage.recovery_bundle_pattern",
    "triage.frozen_inbox_pattern",
    "triage.report_root",
    "triage.report_pattern",
    "triage.analysis_tier",
    "triage.pr_draft",
    "triage.commit_subject",
    "triage.draft_engine",
    "triage.finalize_engine",
    "vcs.protected_branch",
    "vcs.triage_branch_pattern",
    "tracker",
    "notify",
)
VALIDATION_ONLY_KEYS = ("models.tiers",)


def scoped_fingerprint(config: dict[str, Any]) -> str:
    """The `config_fingerprint` of a merged config: the digest of the
    `FINGERPRINT_KEYS` values only, tagged with `FINGERPRINT_SCOPE` so it can never
    equal a whole-config digest. A missing key raises, as `load_settings` does."""
    values = {key: _required(config, key) for key in FINGERPRINT_KEYS}
    return digest({"scope": FINGERPRINT_SCOPE, "values": values})


def legacy_fingerprint(config: dict[str, Any]) -> str:
    """The `config_fingerprint` every engine before #1303 recorded: the digest of
    the whole merged config. Only the config-rebind route computes it, from
    configuration bytes the operator supplies, to prove a held session's record."""
    return digest(config)


def recorded_gate_fingerprints(settings: Settings) -> tuple[str, str]:
    """The configuration identities a gate an earlier invocation left may carry:
    the current fingerprint, or the whole-config digest of the current
    configuration, which an engine before #1303 wrote. The second proves the gate
    was written under byte-for-byte this configuration, so a dead owner's gate
    from before an upgrade stays recoverable. A session's state never takes it
    this way; see the config-rebind route."""
    return (settings.fingerprint, legacy_fingerprint(settings.config))


def changed_fingerprint_keys(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """The `FINGERPRINT_KEYS` whose values differ between two merged configs; a key
    missing from either side counts as changed."""
    changed = []
    for key in FINGERPRINT_KEYS:
        try:
            same = get(before, key) == get(after, key)
        except (KeyError, TypeError):
            same = False
        if not same:
            changed.append(key)
    return changed


def load_settings(start: Path | None = None) -> Settings:
    root = repo_root(start).resolve()
    config = load_config(root / "config/dev-model.yaml")
    fingerprint = scoped_fingerprint(config)
    engine_dir = root / _fragment(_required(config, "paths.engines"), "paths.engines")
    if engine_dir.exists() and (engine_dir.is_symlink() or not engine_dir.is_dir()):
        raise TriageError("paths.engines must be a contained directory")
    if not engine_dir.resolve().is_relative_to(root):
        raise TriageError("paths.engines escapes the repository")
    friction = _repo_path(root, _required(config, "paths.friction_log"), "paths.friction_log")
    archive = _repo_path(root, _required(config, "paths.friction_log_archive"), "paths.friction_log_archive")
    if friction == archive:
        raise TriageError("friction log and archive paths collide")
    state_dir = _required(config, "state.dirname")
    if state_dir != "state":
        raise TriageError("state.dirname does not match state_paths.STATE_DIRNAME")
    state_path = _fragment(_required(config, "triage.state_path"), "triage.state_path", ("mode",))
    gate_path = _fragment(_required(config, "triage.gate_path"), "triage.gate_path", ("mode",))
    recovery = _fragment(
        _required(config, "triage.recovery_bundle_pattern"),
        "triage.recovery_bundle_pattern",
        ("mode", "gate_digest"),
    )
    frozen = _fragment(
        _required(config, "triage.frozen_inbox_pattern"),
        "triage.frozen_inbox_pattern",
        ("mode", "date", "session"),
    )
    for name, value in (("state", state_path), ("gate", gate_path), ("recovery", recovery), ("frozen", frozen)):
        if not value.startswith(state_dir + "/"):
            raise TriageError(f"triage {name} path must begin with state.dirname")
    rendered_artifacts: list[str] = []
    for mode in ("live", "test"):
        rendered_artifacts.extend([
            state_path.replace("{mode}", mode),
            gate_path.replace("{mode}", mode),
            recovery.replace("{mode}", mode).replace("{gate_digest}", "0" * 64),
            frozen.replace("{mode}", mode).replace("{date}", "2000-01-01").replace("{session}", "session"),
        ])
    if len(rendered_artifacts) != len(set(rendered_artifacts)):
        raise TriageError("configured triage artifact paths collide")
    report_root_rel = _fragment(_required(config, "triage.report_root"), "triage.report_root")
    report_root = (root / report_root_rel).resolve()
    if report_root == root or not report_root.is_relative_to(root):
        raise TriageError("triage.report_root must be a contained child")
    report_pattern = _fragment(
        _required(config, "triage.report_pattern"),
        "triage.report_pattern",
        ("mode", "date", "session"),
    )
    report_candidate = (root / report_pattern.replace("{mode}", "live").replace("{date}", "2000-01-01").replace("{session}", "x")).resolve()
    if not report_candidate.is_relative_to(report_root):
        raise TriageError("triage.report_pattern must resolve below triage.report_root")
    analysis = _required(config, "triage.analysis_tier")
    tiers = _required(config, "models.tiers")
    if not isinstance(analysis, str) or not isinstance(tiers, dict) or analysis not in tiers:
        raise TriageError("triage.analysis_tier must name models.tiers")
    if _required(config, "triage.pr_draft") is not False:
        raise TriageError("triage.pr_draft must be false")
    protected_branch = _required(config, "vcs.protected_branch")
    branch_pattern = _required(config, "vcs.triage_branch_pattern")
    if not isinstance(protected_branch, str) or not protected_branch:
        raise TriageError("vcs.protected_branch must be a non-empty string")
    if not isinstance(branch_pattern, str) or branch_pattern.count("{date}") != 1:
        raise TriageError("vcs.triage_branch_pattern must contain {date} exactly once")
    if branch_pattern.count("{session}") > 1:
        raise TriageError("vcs.triage_branch_pattern may contain {session} at most once")
    if "{date}{session}" in branch_pattern or "{session}{date}" in branch_pattern:
        # The engine's legacy-branch fallback drops `{session}` with one adjacent
        # separator; with no separator it would cut into `{date}` instead (#807).
        raise TriageError("vcs.triage_branch_pattern must separate {session} from {date}")
    subject = _required(config, "triage.commit_subject")
    if not isinstance(subject, str) or not subject:
        raise TriageError("triage.commit_subject must be non-empty")
    draft = _engine_path(engine_dir, _required(config, "triage.draft_engine"), "triage.draft_engine")
    finalize = _engine_path(engine_dir, _required(config, "triage.finalize_engine"), "triage.finalize_engine")
    presence = (draft.is_file(), finalize.is_file())
    if presence == (True, True):
        engine_mode = "engine-backed"
    elif presence == (False, False):
        engine_mode = "llm-only"
    else:
        raise TriageError("configured triage engine set is partial")
    tracker = _required(config, "tracker")
    notify = _required(config, "notify")
    if not isinstance(tracker, dict) or not isinstance(notify, dict):
        raise TriageError("tracker and notify configuration must be mappings")
    paths = Paths(root, friction, archive, engine_dir, state_path, gate_path, recovery, frozen, report_root, report_pattern)
    return Settings(
        config,
        fingerprint,
        paths,
        protected_branch,
        branch_pattern,
        analysis,
        draft,
        finalize,
        engine_mode,
        subject,
        dict(tracker),
        dict(notify),
    )


# How long one Git read may run before it is killed.
GIT_TIMEOUT = 30


def git_output(repo: Path, *args: str) -> str:
    """Git's stripped stdout for the repository at ``repo``, or ``TriageError``.

    Runs through the shared runner without any inherited ``GIT_*`` variable, so a
    hook's ``GIT_DIR`` cannot answer for another repository. ``_identity_git`` below
    keeps its own narrower filter on purpose and does not use this.
    """
    try:
        out = run_stdout(["git", "-C", str(repo), *args], cwd=None, timeout=GIT_TIMEOUT,
                         env=without_git_environment())
    except CommandFailed as exc:
        raise TriageError(f"git {' '.join(args)} failed: {exc.stderr}") from exc
    except CommandError as exc:
        raise TriageError(str(exc)) from exc
    return out.strip()


# Variables that make git read a repository other than the one at `-C <path>`.
_GIT_LOCATION_VARIABLES = frozenset({
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
    "GIT_CEILING_DIRECTORIES",
    "GIT_DISCOVERY_ACROSS_FILESYSTEM",
})


def _identity_git(path: Path | str, *args: str) -> subprocess.CompletedProcess[str]:
    """Run git against the checkout at `path` and nothing else.

    The variables that relocate a repository are dropped: with `GIT_DIR`,
    `GIT_WORK_TREE` or `GIT_COMMON_DIR` set (a hook exports `GIT_DIR`), every
    path would report the caller's repository and any recorded checkout would
    pass as a member of it. Configuration variables (`GIT_CONFIG_*`) are kept,
    so a remote rewritten by `url.<base>.insteadOf` reads the same as it did
    when the identity was recorded."""
    environment = {name: value for name, value in os.environ.items() if name not in _GIT_LOCATION_VARIABLES}
    return subprocess.run(
        ["git", "-C", str(path), *args], check=False, capture_output=True, text=True, env=environment
    )


def _same_file(left: str | Path, right: str | Path) -> bool:
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def _worktree_locations(path: Path | str) -> tuple[str, str, str] | None:
    """The top level, git dir and common dir of the worktree at `path`, or None
    when `path` is not inside a worktree (a bare repository has no top level)."""
    result = _identity_git(
        path, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir", "--git-common-dir"
    )
    lines = result.stdout.split("\n")
    if result.returncode or len(lines) != 4 or lines[3] != "" or not all(lines[:3]):
        return None
    return lines[0], lines[1], lines[2]


def canonical_repository_root(repo: Path) -> str:
    """The checkout root that names this repository in a run identity (#1103).

    Every worktree of one repository names the same root, so a session created in
    one linked worktree continues from the primary checkout or from a later linked
    worktree that shares its state root. The primary checkout names itself, as
    `str(settings.paths.repo)`, exactly as before this function existed; so does a
    checkout whose git dir is its own common dir (a submodule, a
    `--separate-git-dir` checkout). A linked worktree names the main worktree Git
    records for its common dir, once that main worktree proves to have that same
    common dir. A linked worktree whose main worktree Git cannot name as a
    checkout of that common dir names itself, as before #1103: a linked worktree
    of a bare repository, and one whose primary was made with
    `--separate-git-dir` (Git then reports the git dir as the main worktree).
    So does a linked worktree on a Git older than 2.36, which has no
    `worktree list -z`, and every checkout on a Git older than 2.31, which has
    no `rev-parse --path-format`. Whenever the main worktree cannot be proven,
    the checkout names itself, as every run did before #1103; only a path where
    Git sees no work tree at all (a broken gitfile, say) stops.

    The report a session writes lives below this root too (`report_location`), so
    a report written by a temporary worktree outlives it."""
    here = _worktree_locations(repo)
    if here is None:
        # A Git too old for `--path-format`, or any other failed probe, in a
        # place Git still sees a work tree: name the checkout, as before #1103.
        if _identity_git(repo, "rev-parse", "--show-toplevel").returncode == 0:
            return str(repo)
        raise TriageError("repository checkout is not a Git worktree", code="repository-identity")
    _, git_dir, common = here
    if _same_file(git_dir, common):
        return str(repo)
    listing = _identity_git(repo, "worktree", "list", "--porcelain", "-z")
    first = listing.stdout.split("\0\0", 1)[0].split("\0")
    if listing.returncode or not first or not first[0].startswith("worktree "):
        return str(repo)
    main = Path(first[0][len("worktree "):])
    located = _worktree_locations(main) if main.is_absolute() else None
    if (
        located is None
        or not _same_file(located[0], main)
        or not _same_file(located[1], located[2])
        or not _same_file(located[2], common)
    ):
        return str(repo)
    return str(main.resolve())


def report_location(settings: Settings, root: str | Path) -> tuple[Path, Path]:
    """The configured report root and the checkout it sits in, for the checkout a
    run identity names rather than the one invoking the engine (#1103)."""
    base = Path(root)
    return base, base / settings.paths.report_root.relative_to(settings.paths.repo)


def repository_identity(settings: Settings) -> dict[str, Any]:
    repo = settings.paths.repo
    remote = _identity_git(repo, "remote", "get-url", "origin")
    if remote.returncode:
        raise TriageError(f"git remote get-url origin failed: {remote.stderr.strip()}", code="repository-identity")
    return {"root": canonical_repository_root(repo), "remote": remote.stdout.strip()}


def repository_identity_matches(recorded: Any, current: dict[str, Any], *, own_root: str | None = None) -> bool:
    """Whether a recorded repository identity names the repository `current` does.

    Exact equality, and nothing else: a recorded root is never probed with Git,
    because it comes from state on disk that may name a removed, moved or
    corrupted path. Every worktree of a repository records the same root
    (`canonical_repository_root`), so a session continues across worktrees by
    equality alone. `own_root` is the invoking checkout's own root,
    `str(settings.paths.repo)`: a recorded identity equal to `current` with that
    root also matches. That is what every run recorded before #1103, so a
    session a linked worktree recorded then continues from a checkout at that
    worktree's path, as it did before; it does not continue from any other
    worktree. A caller that passes no `own_root` matches by equality alone.
    Stored identities are compared, never rewritten: approval and gate bindings
    digest the bytes they were written with."""
    if not isinstance(recorded, dict):
        return False
    return recorded == current or (own_root is not None and recorded == {**current, "root": own_root})


def new_run_identity(settings: Settings, mode: str, session: str | None = None) -> dict[str, Any]:
    if mode not in {"live", "test"}:
        raise TriageError("invalid triage mode")
    head = git_output(settings.paths.repo, "rev-parse", f"refs/remotes/origin/{settings.protected_branch}")
    if not OID_RE.fullmatch(head):
        raise TriageError("protected branch head is not a full lowercase object id")
    return {
        "repository_identity": repository_identity(settings),
        "friction_log": str(settings.paths.friction_log.relative_to(settings.paths.repo)),
        "protected_branch_head": head,
        "mode": mode,
        "session": session or uuid.uuid4().hex,
        "config_fingerprint": settings.fingerprint,
    }


def state_base(
    run_identity: dict[str, Any],
    gate_binding: dict[str, Any],
    state_claim: dict[str, Any],
    frozen_digest: str,
    frozen_snapshot: dict[str, Any],
    engine_mode: str,
) -> dict[str, Any]:
    return {
        "kind": "triage-run-state",
        "schema_version": 1,
        "phase": "reserved",
        "mode": run_identity["mode"],
        "run_identity": run_identity,
        "gate_owner_token": gate_binding["owner_token"],
        "gate_binding": gate_binding,
        "state_claim": state_claim,
        "config_fingerprint": run_identity["config_fingerprint"],
        "frozen_inbox_digest": frozen_digest,
        "frozen_snapshot": frozen_snapshot,
        "engine_mode": engine_mode,
        "attempts": [],
        "verified_tracker_identifiers": [],
        "repository_evidence": [],
        "pull_request_evidence": [],
    }


BASE_KEYS = set(state_base(
    {"mode": "live", "config_fingerprint": "x"},
    {"owner_token": "x"},
    {},
    "x",
    {},
    "engine-backed",
))


SWEEP_CLEANUP_ARTIFACTS = ("worktree", "local_branch", "remote_branch")


def worktree_conflicts_with_checkout(worktree_path: Path, repo: Path) -> bool:
    """Whether a resolved worktree path is, contains, or lies inside the checkout.

    `resolve()` does not fold case, so on a case-insensitive filesystem a
    differently spelled path to the checkout passes a structural comparison
    (#856). Containment is therefore also decided by filesystem identity: the
    worktree path or any existing ancestor is the checkout, or the checkout or
    any ancestor is the worktree. The worktree need not exist yet, so only its
    existing ancestors take part. The structural test runs first, for every path;
    the identity checks then catch the spellings it misses.

    Shared by the engine's worktree guards and `GitHubForge`'s sweep-cleanup guard
    (#891), so the provider cannot decide containment differently."""
    if worktree_path == repo or repo.is_relative_to(worktree_path) or worktree_path.is_relative_to(repo):
        return True

    def identity(path: Path) -> tuple[int, int] | None:
        try:
            status = path.stat()
        except OSError:
            return None
        return (status.st_dev, status.st_ino)

    repo_identity = identity(repo)
    if repo_identity is not None and any(identity(path) == repo_identity for path in (worktree_path, *worktree_path.parents)):
        return True
    worktree_identity = identity(worktree_path)
    return worktree_identity is not None and any(identity(path) == worktree_identity for path in (repo, *repo.parents))


def validate_sweep_cleanup(sweep_cleanup: Any) -> None:
    """Validate an optional `completion.sweep_cleanup` (#807): one guarded,
    idempotent result per retired artifact, `removed`/`absent` with no reason or
    `kept` with one. Absent entirely is valid — a state a previous engine
    completed before this field existed, or a run whose merge verified before the
    cleanup step existed."""
    if sweep_cleanup is None:
        return
    if not isinstance(sweep_cleanup, dict) or set(sweep_cleanup) != set(SWEEP_CLEANUP_ARTIFACTS):
        raise TriageError("sweep cleanup record has the wrong shape", outcome="operator-held")
    for entry in sweep_cleanup.values():
        if not isinstance(entry, dict) or set(entry) != {"result", "reason"} or entry.get("result") not in {"removed", "absent", "kept"}:
            raise TriageError("sweep cleanup entry has the wrong shape", outcome="operator-held")
        if entry["result"] == "kept":
            if not isinstance(entry.get("reason"), str) or not entry["reason"]:
                raise TriageError("sweep cleanup kept entry lacks a reason", outcome="operator-held")
        elif entry.get("reason") is not None:
            raise TriageError("sweep cleanup removed or absent entry fabricates a reason", outcome="operator-held")


def terminal_pr_watch_receipt(receipt: Any, *, head: str, url: str) -> bool:
    """Whether a `pr_watch.py --json` report is merge-ready for this head and URL.

    The reads are `merge_predicate.readiness`, shared with `dev_session.sh merge`
    and `reconcile_sessions.sh`, and called through the module so nothing here
    spells a report field."""
    verdict, _detail = merge_predicate.readiness(receipt, head=head, url=url)
    return verdict == merge_predicate.READY


CONFIG_REBIND_KIND = "triage-config-rebind"
CONFIG_REBIND_DECISION = "rebind-config"


def config_rebind_approval(core_digest: str, approver: str) -> dict[str, Any]:
    """The exact approval record a config rebind carries."""
    return {"decision": CONFIG_REBIND_DECISION, "source": "current-session", "approver_identity": approver, "core_digest": core_digest}


def validate_config_rebind(record: Any, value: dict[str, Any]) -> None:
    """A `config_rebind` record (#1303): an approval-bound proof that a session
    recorded under the legacy whole-config fingerprint was drafted under a
    configuration whose `FINGERPRINT_KEYS` values equal the ones the rebind
    names. The engine wrote the proof only after recomputing the legacy digest
    from operator-supplied bytes and comparing the scoped subset; validation
    re-checks the record's own bindings, never the bytes, which it does not keep."""
    identity = value["run_identity"]
    core_keys = {
        "kind", "scope", "session", "legacy_fingerprint", "scoped_fingerprint",
        "legacy_config_digest", "legacy_local_config_digest", "captured_state_digest",
    }
    if not isinstance(record, dict) or set(record) != {"core", "core_digest", "approval"}:
        raise TriageError("config rebind record is malformed", outcome="operator-held", code="configuration-identity")
    core = record["core"]
    if (
        not isinstance(core, dict)
        or set(core) != core_keys
        or core["kind"] != CONFIG_REBIND_KIND
        or core["scope"] != FINGERPRINT_SCOPE
        or core["session"] != identity.get("session")
        or core["legacy_fingerprint"] != identity.get("config_fingerprint")
        or core["legacy_fingerprint"] == core["scoped_fingerprint"]
        or any(
            not isinstance(core[name], str) or SHA256_RE.fullmatch(core[name]) is None
            for name in ("legacy_fingerprint", "scoped_fingerprint", "legacy_config_digest", "captured_state_digest")
        )
        or not (
            core["legacy_local_config_digest"] is None
            or (isinstance(core["legacy_local_config_digest"], str) and SHA256_RE.fullmatch(core["legacy_local_config_digest"]))
        )
        or record["core_digest"] != digest(core)
    ):
        raise TriageError("config rebind record does not bind this session", outcome="operator-held", code="configuration-identity")
    approval = record["approval"]
    if (
        not isinstance(approval, dict)
        or not isinstance(approval.get("approver_identity"), str)
        or not approval["approver_identity"]
        or approval != config_rebind_approval(record["core_digest"], approval["approver_identity"])
    ):
        raise TriageError("config rebind approval does not bind its core", outcome="operator-held", code="configuration-identity")


LOCAL_COMMIT_DISCARD_KIND = "local-commit-discard"
LOCAL_COMMIT_DISCARD_DECISION = "discard-local-commit"
DISCARD_READ_BACK_KEYS = {
    "branch", "base", "worktree", "paths", "local_head", "local_parents", "local_paths",
    "worktree_present", "worktree_registered", "worktree_branch", "worktree_head",
    "worktree_clean", "other_checkouts", "remote_branch_absent", "pull_requests",
}


def local_commit_discard_approval(plan_digest: str, approver: str) -> dict[str, Any]:
    """The exact approval record a local-commit discard carries."""
    return {"decision": LOCAL_COMMIT_DISCARD_DECISION, "source": "current-session", "approver_identity": approver, "plan_digest": plan_digest}


def local_commit_discard_refusal(read_back: Any, operations: Any) -> str | None:
    """Why a finalization chain may not be discarded, or None when it may (#1302).

    Only a chain whose `branch-create` verified and whose `commit` is
    `ambiguous` qualifies, and only when the read-back proves the commit never
    left the machine: no remote branch of that name, no pull request from it, and
    a local branch that is the recorded base or exactly one commit on it touching
    only the two recorded paths (and, when the ambiguous attempt read a commit
    back, that very commit). A present worktree must be the recorded one, clean,
    on that branch. The branch may be checked out nowhere else."""
    if (
        not isinstance(operations, list)
        or [item.get("kind") if isinstance(item, dict) else None for item in operations] != ["branch-create", "commit"]
        or [item.get("status") for item in operations] != ["verified", "ambiguous"]
        or not isinstance(operations[0].get("read_back"), dict)
        or not isinstance(operations[1].get("intent"), dict)
    ):
        return "only a verified branch-create followed by an ambiguous commit can be discarded"
    branch_read_back = operations[0]["read_back"]
    commit_intent = operations[1]["intent"]
    if not isinstance(read_back, dict) or set(read_back) != DISCARD_READ_BACK_KEYS:
        return "discard read-back is malformed"
    base = branch_read_back.get("base")
    branch = branch_read_back.get("branch")
    if (
        read_back["branch"] != branch
        or read_back["base"] != base
        or branch_read_back.get("head") != base
        or read_back["worktree"] != branch_read_back.get("worktree")
        or read_back["paths"] != commit_intent.get("paths")
        or not isinstance(base, str)
        or OID_RE.fullmatch(base) is None
    ):
        return "discard read-back does not name the recorded branch, base, worktree and paths"
    if read_back["remote_branch_absent"] is not True:
        return "a remote branch of that name exists, so the commit may have left the machine"
    if read_back["pull_requests"] != []:
        return "a pull request from that branch exists"
    if read_back["other_checkouts"] != []:
        return "the branch is checked out in another worktree"
    local_head = read_back["local_head"]
    recorded = operations[1].get("read_back")
    recorded_commit = recorded.get("commit") if isinstance(recorded, dict) else None
    if local_head is None:
        pass
    elif not isinstance(local_head, str) or OID_RE.fullmatch(local_head) is None:
        return "local branch head is malformed"
    elif local_head != base:
        local_paths = read_back["local_paths"]
        if read_back["local_parents"] != [base]:
            return "the local branch is not exactly one commit on the recorded base"
        if (
            not isinstance(local_paths, list)
            or not local_paths
            or any(path not in commit_intent.get("paths", []) for path in local_paths)
        ):
            return "the local commit touches a path other than the two recorded ones"
        if isinstance(recorded_commit, str) and local_head != recorded_commit:
            return "the local branch head is not the commit the ambiguous attempt read back"
    if read_back["worktree_present"] is True:
        if (
            read_back["worktree_registered"] is not True
            or read_back["worktree_branch"] != f"refs/heads/{branch}"
            or read_back["worktree_head"] != local_head
            or read_back["worktree_clean"] is not True
        ):
            return "the recorded worktree is not a clean checkout of that branch"
    elif read_back["worktree_present"] is not False or not isinstance(read_back["worktree_registered"], bool):
        return "discard read-back is malformed"
    return None


def discard_completed(read_back: Any, plan_read_back: dict[str, Any]) -> bool:
    """Whether a post-discard read-back proves the branch, the worktree and its
    registration gone, and still no remote branch or pull request."""
    return (
        isinstance(read_back, dict)
        and set(read_back) == DISCARD_READ_BACK_KEYS
        and all(read_back[name] == plan_read_back[name] for name in ("branch", "base", "worktree", "paths"))
        and read_back["local_head"] is None
        and read_back["worktree_present"] is False
        and read_back["worktree_registered"] is False
        and read_back["other_checkouts"] == []
        and read_back["remote_branch_absent"] is True
        and read_back["pull_requests"] == []
    )


def validate_finalization_reconciliations(records: Any, value: dict[str, Any]) -> None:
    """The append-only history of discarded local-only finalization chains (#1302).

    Every record binds a plan (the read-back that proved the commit local-only and
    the digest of the chain it supersedes) and an exact approval of that plan. A
    `discarded` record keeps the superseded chain byte-for-byte and the read-back
    that proved its branch and worktree gone; the live chain restarted after it.
    Only the last record may still be `discarding`, and then the live chain is
    the one its plan names, unchanged."""
    if not isinstance(records, list) or not records:
        raise TriageError("finalization reconciliation history is malformed", outcome="operator-held")
    session = value["run_identity"].get("session")
    for position, record in enumerate(records):
        if (
            not isinstance(record, dict)
            or set(record) != {"plan", "plan_digest", "approval", "status", "superseded_operations", "discard_read_back"}
            or not isinstance(record["plan"], dict)
            or set(record["plan"]) != {"kind", "session", "superseded_operations_digest", "read_back"}
            or record["plan"]["kind"] != LOCAL_COMMIT_DISCARD_KIND
            or record["plan"]["session"] != session
            or record["plan_digest"] != digest(record["plan"])
            or not isinstance(record["status"], str)
            or record["status"] not in {"discarding", "discarded"}
        ):
            raise TriageError("finalization reconciliation record is malformed", outcome="operator-held")
        approval = record["approval"]
        if (
            not isinstance(approval, dict)
            or not isinstance(approval.get("approver_identity"), str)
            or not approval["approver_identity"]
            or approval != local_commit_discard_approval(record["plan_digest"], approval["approver_identity"])
        ):
            raise TriageError("finalization reconciliation approval does not bind its plan", outcome="operator-held")
        plan = record["plan"]
        # The plan's read-back is checked first, so a malformed one refuses here
        # rather than raising while the discard read-back is compared with it.
        if not isinstance(plan["read_back"], dict) or set(plan["read_back"]) != DISCARD_READ_BACK_KEYS:
            raise TriageError("finalization reconciliation plan read-back is malformed", outcome="operator-held")
        if record["status"] == "discarding":
            superseded = value.get("finalization_operations")
            if position != len(records) - 1 or record["superseded_operations"] is not None or record["discard_read_back"] is not None:
                raise TriageError("only the last finalization reconciliation may be in progress", outcome="operator-held")
        else:
            superseded = record["superseded_operations"]
            if not discard_completed(record["discard_read_back"], plan["read_back"]):
                raise TriageError("finalization reconciliation lacks a proven discard", outcome="operator-held")
        if digest(superseded) != plan["superseded_operations_digest"]:
            raise TriageError("finalization reconciliation does not bind the chain it supersedes", outcome="operator-held")
        refusal = local_commit_discard_refusal(plan["read_back"], superseded)
        if refusal is not None:
            raise TriageError(f"finalization reconciliation plan is not eligible: {refusal}", outcome="operator-held")


def validate_state(
    value: Any,
    *,
    settings: Settings,
    mode: str,
    retiring: bool = False,
    config_identity: bool = True,
) -> dict[str, Any]:
    """Validate a complete state against the current settings.

    `config_identity=False` skips only the comparison of the recorded
    configuration fingerprint with the current one; the config-rebind route
    (#1303) uses it to read a held session it is about to prove and rebind.
    Every other check applies."""
    if (
        not isinstance(value, dict)
        or value.get("kind") != "triage-run-state"
        or isinstance(value.get("schema_version"), bool)
        or value.get("schema_version") != 1
    ):
        raise TriageError("invalid triage state", outcome="operator-held")
    phase = value.get("phase")
    if not isinstance(phase, str) or phase not in PHASES:
        raise TriageError("unrecognized triage state phase", outcome="operator-held")
    required = BASE_KEYS | {
        "propose": {"proposal_payloads", "proposal_payload_digests"},
        "notification-delivery": {"proposal_payloads", "proposal_payload_digests", "notification_operations"},
        "awaiting-approval": {"proposal_payloads", "proposal_payload_digests", "approval", "notification_thread_reference", "notification_operations", "decisions"},
        "tracker-write": {"proposal_payloads", "proposal_payload_digests", "approval", "notification_thread_reference", "notification_operations", "decisions", "operations"},
        "forge-finalize": {"proposal_payloads", "proposal_payload_digests", "approval", "notification_thread_reference", "notification_operations", "decisions", "operations", "finalization_operations"},
        "archive-sweep": {"proposal_payloads", "proposal_payload_digests", "approval", "notification_thread_reference", "notification_operations", "decisions", "operations", "finalization_operations", "archive_sweep"},
        "completed": {"completion"},
    }.get(phase, set())
    if phase == "completed" and isinstance(value.get("completion"), dict):
        route = value["completion"].get("route")
        if route == "decision-only":
            required = BASE_KEYS | {"proposal_payloads", "proposal_payload_digests", "approval", "decisions", "completion"}
        elif route == "test-render":
            required = BASE_KEYS | {"proposal_payloads", "proposal_payload_digests", "approval", "notification_thread_reference", "notification_operations", "decisions", "operations", "completion"}
        elif route == "archive-sweep":
            required = BASE_KEYS | {"proposal_payloads", "proposal_payload_digests", "approval", "notification_thread_reference", "notification_operations", "decisions", "operations", "finalization_operations", "archive_sweep", "completion"}
    # Two optional keys (#1302, #1303): `config_rebind`, in any phase, once an
    # operator rebinds a session recorded under the whole-config fingerprint; and
    # `finalization_reconciliations`, wherever finalization evidence lives, once
    # an operator discards a local-only sweep commit. Each is absent until its
    # route runs, so a state written before either existed still validates.
    optional = {"config_rebind"}
    if "finalization_operations" in required:
        optional.add("finalization_reconciliations")
    if set(value) - (optional & set(value)) != required:
        raise TriageError("triage state has missing or extra phase fields", outcome="operator-held")
    identity = value.get("run_identity")
    if not isinstance(identity, dict) or set(identity) != {"repository_identity", "friction_log", "protected_branch_head", "mode", "session", "config_fingerprint"}:
        raise TriageError("invalid run identity", outcome="operator-held")
    if identity["mode"] != mode or value.get("mode") != mode:
        raise TriageError("cross-mode state", outcome="operator-held")
    rebind = value.get("config_rebind")
    if "config_rebind" in value:
        validate_config_rebind(rebind, value)
    effective_fingerprint = rebind["core"]["scoped_fingerprint"] if rebind is not None else identity["config_fingerprint"]
    if value.get("config_fingerprint") != identity["config_fingerprint"]:
        raise TriageError("configuration identity mismatch", outcome="operator-held", code="configuration-identity")
    if config_identity and effective_fingerprint != settings.fingerprint:
        # A completed run holds nothing pending, so a config change made after it
        # finished must not stop a session-starting entry from retiring it (the
        # retirement would otherwise block every later run of the mode). The run
        # still has to agree with itself; every other phase and entry stays bound
        # to the current configuration.
        drifted_completed = (
            retiring
            and phase == "completed"
            and isinstance(identity["config_fingerprint"], str)
            and SHA256_RE.fullmatch(identity["config_fingerprint"]) is not None
            and value.get("config_fingerprint") == identity["config_fingerprint"]
        )
        if not drifted_completed:
            raise TriageError("configuration identity mismatch", outcome="operator-held", code="configuration-identity")
    if not repository_identity_matches(
        identity.get("repository_identity"), repository_identity(settings), own_root=str(settings.paths.repo)
    ):
        raise TriageError("repository identity mismatch", outcome="operator-held", code="repository-identity")
    if identity.get("friction_log") != str(settings.paths.friction_log.relative_to(settings.paths.repo)):
        raise TriageError("friction-log identity mismatch", outcome="operator-held")
    if (
        not isinstance(identity.get("protected_branch_head"), str)
        or not OID_RE.fullmatch(identity["protected_branch_head"])
        or not isinstance(identity.get("session"), str)
        or not TOKEN_RE.fullmatch(identity["session"])
    ):
        raise TriageError("run identity has malformed immutable fields", outcome="operator-held")
    if not isinstance(value.get("engine_mode"), str) or value.get("engine_mode") not in {"engine-backed", "llm-only"}:
        raise TriageError("invalid persisted engine mode", outcome="operator-held")
    if not SHA256_RE.fullmatch(str(value.get("frozen_inbox_digest", ""))):
        raise TriageError("invalid frozen digest", outcome="operator-held")
    for name in ("attempts", "verified_tracker_identifiers", "repository_evidence", "pull_request_evidence"):
        if not isinstance(value.get(name), list):
            raise TriageError(f"{name} must be an array", outcome="operator-held")
    binding = value.get("gate_binding")
    if not isinstance(binding, dict) or set(binding) != {"gate_path", "owner_token", "owner_run_identity", "gate_claim_core_digest"}:
        raise TriageError("invalid gate binding", outcome="operator-held")
    expected_gate = settings.paths.gate_fragment.replace("{mode}", mode)
    if expected_gate.startswith("state/"):
        from state_paths import resolve_write_path

        expected_gate_path = str(resolve_write_path(expected_gate[len("state/"):]))
    else:
        raise TriageError("configured gate path is outside shared state", outcome="operator-held")
    if (
        binding.get("gate_path") != expected_gate_path
        or binding.get("owner_token") != value.get("gate_owner_token")
        or not isinstance(value.get("gate_owner_token"), str)
        or not TOKEN_RE.fullmatch(value["gate_owner_token"])
        or not isinstance(binding.get("gate_claim_core_digest"), str)
        or not SHA256_RE.fullmatch(binding["gate_claim_core_digest"])
    ):
        raise TriageError("gate binding identity mismatch", outcome="operator-held")
    claim = value.get("state_claim")
    if not isinstance(claim, dict) or set(claim) != {"reason", "previous_gate_binding", "current_gate_binding", "captured_state_digest", "recovery_bundle_digest", "approval_digest"} or claim.get("current_gate_binding") != binding:
        raise TriageError("invalid state claim", outcome="operator-held")
    if not isinstance(claim.get("reason"), str) or claim.get("reason") not in {"initial-reservation", "normal-resume", "approved-recovery", "live-receipt-restart", "test-receipt-restart"}:
        raise TriageError("invalid state-claim reason", outcome="operator-held")
    frozen = value.get("frozen_snapshot")
    if not isinstance(frozen, dict) or set(frozen) != {"path", "content", "raw_encoding", "raw"} or frozen.get("raw_encoding") != "base64":
        raise TriageError("invalid frozen snapshot", outcome="operator-held")
    try:
        frozen_raw = decode_bytes(frozen["raw"])
    except (CanonicalError, KeyError) as exc:
        raise TriageError("invalid frozen snapshot bytes", outcome="operator-held") from exc
    if digest_bytes(frozen_raw) != value["frozen_inbox_digest"]:
        raise TriageError("frozen snapshot digest mismatch", outcome="operator-held")
    from .inbox import parse, snapshot_content

    frozen_candidates = parse(frozen_raw)
    if frozen.get("content") != snapshot_content(frozen_raw, frozen_candidates):
        raise TriageError("frozen snapshot candidate index mismatch", outcome="operator-held")
    expected_frozen = settings.paths.frozen_pattern.replace("{mode}", mode).replace("{session}", identity["session"])
    if not isinstance(frozen.get("path"), str) or not re.fullmatch(re.escape(expected_frozen).replace(re.escape("{date}"), r"\d{4}-\d{2}-\d{2}"), frozen["path"]):
        raise TriageError("frozen snapshot path mismatch", outcome="operator-held")
    proposals = value.get("proposal_payloads")
    if proposals is not None:
        if not isinstance(proposals, list) or not proposals or value.get("proposal_payload_digests") != [item.get("payload_digest") for item in proposals if isinstance(item, dict)]:
            raise TriageError("proposal payload set mismatch", outcome="operator-held")
        index = {item.candidate_id: item for item in frozen_candidates}
        for proposal in proposals:
            keys = {"candidate_id", "payload_core", "payload_core_digest", "marker", "payload", "payload_digest", "source_block_digest", "source_block", "report_binding"}
            if not isinstance(proposal, dict) or set(proposal) != keys or proposal.get("candidate_id") not in index:
                raise TriageError("invalid proposal record", outcome="operator-held")
            candidate = index[proposal["candidate_id"]]
            core = proposal["payload_core"]
            payload = proposal["payload"]
            marker = proposal["marker"]
            expected_marker = f"<!-- triage-payload:{identity['session']}:{proposal['candidate_id']}:{proposal['payload_core_digest']} -->"
            if (
                proposal["source_block"] != candidate.record()
                or proposal["source_block_digest"] != candidate.digest
                or not isinstance(core, dict)
                or set(core) != {"title", "body_without_marker", "project", "labels"}
                or not isinstance(core.get("title"), str)
                or not isinstance(core.get("body_without_marker"), str)
                or not isinstance(core.get("project"), str)
                or not isinstance(core.get("labels"), list)
                or any(not isinstance(label, str) for label in core.get("labels", []))
                or digest(core) != proposal["payload_core_digest"]
                or marker != expected_marker
                or not isinstance(payload, dict)
                or set(payload) != {"title", "body", "project", "labels"}
                or payload != {
                    "title": core["title"],
                    "body": core["body_without_marker"].rstrip() + "\n\n" + marker,
                    "project": core["project"],
                    "labels": core["labels"],
                }
                or digest(payload) != proposal["payload_digest"]
            ):
                raise TriageError("proposal authority mismatch", outcome="operator-held")
            if not isinstance(marker, str) or proposal["payload"].get("body", "").count(marker) != 1:
                raise TriageError("proposal marker mismatch", outcome="operator-held")
        candidate_ids = [proposal["candidate_id"] for proposal in proposals]
        if (
            candidate_ids != [candidate.candidate_id for candidate in frozen_candidates]
            or len(candidate_ids) != len(set(candidate_ids))
            or len(value["proposal_payload_digests"]) != len(set(value["proposal_payload_digests"]))
        ):
            raise TriageError("proposal identifiers or digests are not unique", outcome="operator-held")
        report_core = {
            "run_identity": identity,
            "frozen_inbox_digest": value["frozen_inbox_digest"],
            "proposals": [
                {
                    "candidate_id": proposal["candidate_id"],
                    "source_block_digest": proposal["source_block_digest"],
                    "payload_digest": proposal["payload_digest"],
                }
                for proposal in proposals
            ],
        }
        binding = proposals[0]["report_binding"]
        report_base, _ = report_location(settings, identity["repository_identity"]["root"])
        expected_report = str(report_base / settings.paths.report_pattern.replace("{mode}", mode).replace("{session}", identity["session"]))
        if (
            not isinstance(binding, dict)
            or set(binding) != {"path", "report_core", "report_core_digest"}
            or binding.get("report_core") != report_core
            or binding.get("report_core_digest") != digest(report_core)
            or not isinstance(binding.get("path"), str)
            or not re.fullmatch(re.escape(expected_report).replace(re.escape("{date}"), r"\d{4}-\d{2}-\d{2}"), binding["path"])
            or any(proposal["report_binding"] != binding for proposal in proposals)
        ):
            raise TriageError("proposal report binding mismatch", outcome="operator-held")
    approval = value.get("approval")
    decisions = value.get("decisions")
    if approval is not None:
        if not isinstance(approval, dict) or set(approval) != {"source", "approver_identity", "commands", "proposal_set_digest", "source_read_back"}:
            raise TriageError("approval record has the wrong shape", outcome="operator-held")
        if not isinstance(approval.get("source"), str) or approval.get("source") not in {"current-session", "notification-thread"} or not isinstance(approval.get("approver_identity"), str) or not approval["approver_identity"]:
            raise TriageError("approval identity is invalid", outcome="operator-held")
        if approval.get("proposal_set_digest") != digest(value.get("proposal_payload_digests")) or approval.get("commands") != decisions:
            raise TriageError("approval does not bind the decision plan", outcome="operator-held")
        read_back = approval.get("source_read_back")
        if not isinstance(read_back, dict) or read_back.get("approver_identity") != approval["approver_identity"] or read_back.get("proposal_set_digest") != approval["proposal_set_digest"] or read_back.get("payload_digests") != value["proposal_payload_digests"]:
            raise TriageError("approval source read-back mismatch", outcome="operator-held")
    if decisions is not None:
        if not isinstance(decisions, list) or any(not isinstance(item, dict) or set(item) - {"candidate_id", "decision", "proposal_digest", "replacement_body"} for item in decisions):
            raise TriageError("decision plan is malformed", outcome="operator-held")
        if decisions and proposals is not None and [(item.get("candidate_id"), item.get("proposal_digest")) for item in decisions] != [(item["candidate_id"], item["payload_digest"]) for item in proposals]:
            raise TriageError("decision plan does not cover proposals exactly", outcome="operator-held")
    notification_operations = value.get("notification_operations")
    if notification_operations is not None:
        if not isinstance(notification_operations, list) or len(notification_operations) > 2:
            raise TriageError("notification operations are malformed", outcome="operator-held")
        if [item.get("kind") for item in notification_operations if isinstance(item, dict)] != ["initial", "reminder"][:len(notification_operations)]:
            raise TriageError("notification operation order is malformed", outcome="operator-held")
        notification_keys = {
            "kind", "target", "proposal_set_digest", "rendered_payload",
            "rendered_payload_digest", "idempotency_key", "status", "response",
            "read_back", "attempts",
        }
        attempt_keys = notification_keys - {"attempts"}
        for operation in notification_operations:
            if not isinstance(operation, dict) or set(operation) != notification_keys:
                raise TriageError("notification operation has the wrong shape", outcome="operator-held")
            if not isinstance(operation["target"], str) or not operation["target"]:
                raise TriageError("notification target is malformed", outcome="operator-held")
            rendered = operation["rendered_payload"]
            if (
                not isinstance(rendered, str)
                or operation["rendered_payload_digest"] != digest(rendered)
                or operation["proposal_set_digest"] != digest(value.get("proposal_payload_digests"))
                or operation["idempotency_key"] != digest({"session": identity["session"], "kind": operation["kind"]})
            ):
                raise TriageError("notification operation binding mismatch", outcome="operator-held")
            if not isinstance(operation["status"], str) or operation["status"] not in {"attempting", "verified", "failed", "ambiguous"}:
                raise TriageError("notification operation status is invalid", outcome="operator-held")
            attempts = operation["attempts"]
            if not isinstance(attempts, list) or not attempts or any(not isinstance(item, dict) or set(item) != attempt_keys for item in attempts):
                raise TriageError("notification attempt history is malformed", outcome="operator-held")
            if attempts and any(
                any(item.get(name) != operation.get(name) for name in (
                    "kind", "target", "proposal_set_digest", "rendered_payload",
                    "rendered_payload_digest", "idempotency_key",
                ))
                for item in attempts
            ):
                raise TriageError("notification attempt history changes immutable intent", outcome="operator-held")
            if attempts and any(operation.get(name) != attempts[-1].get(name) for name in ("status", "response", "read_back")):
                raise TriageError("notification operation does not repeat its last attempt", outcome="operator-held")
            if operation["status"] == "verified":
                read_back = operation["read_back"]
                if (
                    not isinstance(read_back, dict)
                    or not isinstance(read_back.get("thread_reference"), str)
                    or not read_back["thread_reference"]
                    or read_back.get("marker") != identity["session"]
                    or read_back.get("target") != operation["target"]
                    or read_back.get("rendered_payload") != rendered
                    or read_back.get("rendered_payload_digest") != operation["rendered_payload_digest"]
                    or read_back.get("match_count") != 1
                ):
                    raise TriageError("verified notification read-back mismatch", outcome="operator-held")
    operations = value.get("operations")
    if operations is not None:
        if not isinstance(operations, list) or any(not isinstance(item, dict) for item in operations):
            raise TriageError("tracker operations must be an array", outcome="operator-held")
        filed = [item for item in decisions or [] if item.get("decision") == "file"]
        if [item.get("candidate_id") for item in operations] != [item.get("candidate_id") for item in filed[:len(operations)]]:
            raise TriageError("tracker operations are not the filed decision prefix", outcome="operator-held")
        identifiers = []
        proposal_by_candidate = {
            item["candidate_id"]: item for item in proposals or []
        }
        configured_destination = tracker_destination(settings.tracker)
        for operation in operations:
            if not isinstance(operation, dict):
                raise TriageError("tracker operation has the wrong shape", outcome="operator-held")
            if not isinstance(operation.get("status"), str) or operation.get("status") not in {"attempting", "verified", "failed", "ambiguous", "would-create"}:
                raise TriageError("invalid tracker operation status", outcome="operator-held")
            proposal = proposal_by_candidate.get(operation.get("candidate_id"))
            if proposal is None or operation.get("decision") != "file" or operation.get("proposal_digest") != proposal["payload_digest"]:
                raise TriageError("tracker operation proposal binding mismatch", outcome="operator-held")
            if operation["status"] == "would-create":
                if set(operation) != {"candidate_id", "decision", "proposal_digest", "status", "response", "returned_identifier", "read_back"}:
                    raise TriageError("test tracker operation has the wrong shape", outcome="operator-held")
                continue
            expected_keys = {
                "candidate_id", "decision", "proposal_digest", "marker", "destination",
                "status", "response", "returned_identifier", "read_back",
                "verified_route", "search_read_back",
            }
            if set(operation) != expected_keys:
                raise TriageError("tracker operation has the wrong shape", outcome="operator-held")
            if operation["marker"] != proposal["marker"] or operation["destination"] != configured_destination or not isinstance(operation["search_read_back"], list):
                raise TriageError("tracker operation authority mismatch", outcome="operator-held")
            if operation.get("status") == "verified":
                read_back = operation.get("read_back")
                route = operation.get("verified_route")
                if not isinstance(route, str) or route not in {
                    "created-and-read-back", "pre-existing-exact-match",
                    "failed-response-then-exact-read-back",
                    "ambiguous-response-then-exact-read-back",
                }:
                    raise TriageError("verified tracker route is invalid", outcome="operator-held")
                if route == "pre-existing-exact-match" and operation.get("response") is not None:
                    raise TriageError("pre-existing tracker route fabricates a create response", outcome="operator-held")
                if route == "failed-response-then-exact-read-back" and operation.get("response") is None:
                    raise TriageError("failed-response tracker route lacks its response", outcome="operator-held")
                if (
                    not isinstance(read_back, dict)
                    or not isinstance(operation.get("returned_identifier"), str)
                    or read_back.get("identifier") != operation.get("returned_identifier")
                    or not tracker_payload_matches(read_back.get("payload"), proposal["payload"])
                    or read_back.get("payload_digest") != digest(read_back.get("payload"))
                    or read_back.get("marker") != operation.get("marker")
                    or read_back.get("destination") != operation.get("destination")
                ):
                    raise TriageError("verified tracker read-back mismatch", outcome="operator-held")
                identifiers.append(operation["returned_identifier"])
        if identifiers != value["verified_tracker_identifiers"] or len(identifiers) != len(set(identifiers)):
            raise TriageError("verified tracker identifier accounting mismatch", outcome="operator-held")
        for attempt in value["attempts"]:
            if not isinstance(attempt, dict) or set(attempt) != {
                "candidate_id", "decision", "proposal_digest", "marker", "destination",
                "status", "response", "returned_identifier", "read_back",
                "verified_route", "search_read_back",
            }:
                raise TriageError("tracker attempt history is malformed", outcome="operator-held")
            operation = next((item for item in operations if item.get("candidate_id") == attempt.get("candidate_id")), None)
            if operation is None or any(attempt.get(name) != operation.get(name) for name in ("candidate_id", "decision", "proposal_digest", "marker", "destination")):
                raise TriageError("tracker attempt history changes immutable intent", outcome="operator-held")
    finalization = value.get("finalization_operations")
    if finalization is not None:
        order = ["branch-create", "commit", "push", "pull-request", "pr-watch", "merge-read-back"]
        if (
            not isinstance(finalization, list)
            or any(not isinstance(item, dict) for item in finalization)
            or [item.get("kind") for item in finalization] != order[:len(finalization)]
        ):
            raise TriageError("finalization operation order mismatch", outcome="operator-held")
        for position, operation in enumerate(finalization):
            if (
                not isinstance(operation, dict)
                or set(operation) != {
                    "kind", "intent", "intent_digest", "status", "response",
                    "read_back", "attempts",
                }
                or not isinstance(operation.get("intent"), dict)
                or digest(operation.get("intent")) != operation.get("intent_digest")
                or not isinstance(operation.get("status"), str)
                or operation.get("status") not in {"attempting", "verified", "failed", "ambiguous", "unsettled"}
            ):
                raise TriageError("finalization operation is malformed", outcome="operator-held")
            if position < len(finalization) - 1 and operation.get("status") != "verified":
                raise TriageError("finalization operation prefix is not verified", outcome="operator-held")
            if operation.get("kind") == "commit":
                intent = operation["intent"]
                expected_paths = sorted([
                    str(settings.paths.friction_log.relative_to(settings.paths.repo)),
                    str(settings.paths.archive.relative_to(settings.paths.repo)),
                ])
                updates = intent.get("updates")
                authority = intent.get("authority_read_back")
                if (
                    intent.get("paths") != expected_paths
                    or not isinstance(updates, list)
                    or len(updates) != len(expected_paths)
                    or any(not isinstance(update, dict) for update in updates)
                    or [update.get("path") for update in updates] != expected_paths
                    or any(
                        set(update) != {
                            "path", "previous_content", "previous_digest",
                            "content", "content_digest",
                        }
                        for update in updates
                    )
                    or not isinstance(authority, dict)
                    or authority.get("paths") != expected_paths
                    or not isinstance(authority.get("staged_tree"), str)
                    or not isinstance(intent.get("migration_marker"), str)
                ):
                    raise TriageError("commit update intent is malformed", outcome="operator-held")
                try:
                    for update in updates:
                        previous = decode_bytes(update["previous_content"])
                        content = decode_bytes(update["content"])
                        if (
                            digest_bytes(previous) != update["previous_digest"]
                            or digest_bytes(content) != update["content_digest"]
                        ):
                            raise TriageError("commit update intent digest mismatch", outcome="operator-held")
                except (KeyError, TypeError, ValueError, CanonicalError) as exc:
                    raise TriageError("commit update intent is malformed", outcome="operator-held") from exc
            attempts = operation.get("attempts")
            if not isinstance(attempts, list) or not attempts:
                raise TriageError("finalization attempt history is missing", outcome="operator-held")
            last = attempts[-1]
            attempt_keys = {"kind", "intent", "intent_digest", "status", "response", "read_back"}
            if any(
                not isinstance(attempt, dict)
                or set(attempt) != attempt_keys
                or attempt.get("kind") != operation.get("kind")
                or attempt.get("intent") != operation.get("intent")
                or attempt.get("intent_digest") != operation.get("intent_digest")
                or digest(attempt.get("intent")) != attempt.get("intent_digest")
                for attempt in attempts
            ):
                raise TriageError("finalization attempt history changes immutable intent", outcome="operator-held")
            if any(operation.get(name) != last.get(name) for name in ("kind", "intent", "intent_digest", "status", "response", "read_back")):
                raise TriageError("finalization operation does not repeat its last attempt", outcome="operator-held")
            if operation["status"] == "verified" and not _forge_read_back_matches(
                operation["kind"], operation["intent"], operation["read_back"]
            ):
                raise TriageError("verified finalization read-back mismatch", outcome="operator-held")
        for previous, current in zip(finalization, finalization[1:], strict=False):
            if previous["status"] != "verified" or not _forge_predecessor_matches(
                previous["read_back"], current["kind"], current["intent"]
            ):
                raise TriageError("finalization predecessor binding mismatch", outcome="operator-held")
        expected_repository_evidence = [
            item for item in finalization
            if item.get("kind") in {"branch-create", "commit", "push"} and item.get("status") == "verified"
        ]
        expected_pull_request_evidence = [
            item for item in finalization
            if item.get("kind") in {"pull-request", "pr-watch", "merge-read-back"} and item.get("status") == "verified"
        ]
        if value["repository_evidence"] != expected_repository_evidence or value["pull_request_evidence"] != expected_pull_request_evidence:
            raise TriageError("finalization evidence accounting mismatch", outcome="operator-held")
        if "finalization_reconciliations" in value:
            validate_finalization_reconciliations(value["finalization_reconciliations"], value)
    elif value["repository_evidence"] or value["pull_request_evidence"]:
        raise TriageError("forge evidence exists before finalization", outcome="operator-held")
    completion = value.get("completion")
    if completion is not None:
        # `sweep_cleanup` (#807) sits beside `receipt_core`, never inside it, so a
        # completed state written before it existed keeps its exact receipt digest
        # and still validates without the key.
        completion_keys = {"route", "outcome", "receipt_core", "completed_receipt_digest"}
        if isinstance(completion, dict) and "sweep_cleanup" in completion:
            completion_keys = completion_keys | {"sweep_cleanup"}
        if not isinstance(completion, dict) or set(completion) != completion_keys or digest(completion.get("receipt_core")) != completion.get("completed_receipt_digest"):
            raise TriageError("completed receipt digest mismatch", outcome="operator-held")
        if "sweep_cleanup" in completion and completion.get("route") != "archive-sweep":
            raise TriageError("sweep cleanup recorded outside an archive-sweep completion", outcome="operator-held")
        validate_sweep_cleanup(completion.get("sweep_cleanup"))
        receipt = completion["receipt_core"]
        if not isinstance(receipt, dict) or receipt.get("route") != completion["route"] or receipt.get("outcome") != completion["outcome"] or receipt.get("run_identity") != identity or receipt.get("frozen_inbox_digest") != value["frozen_inbox_digest"]:
            raise TriageError("completed receipt authority mismatch", outcome="operator-held")
        route = completion["route"]
        if route == "no-op":
            if frozen["content"].get("candidate_index") != []:
                raise TriageError("no-op receipt contradicts the frozen candidate index", outcome="operator-held")
            expected = {
                "route": route, "outcome": "successful-completion",
                "run_identity": identity,
                "frozen_inbox_digest": value["frozen_inbox_digest"],
                "candidate_index": [],
            }
            if receipt != expected:
                raise TriageError("no-op receipt authority mismatch", outcome="operator-held")
        elif route == "decision-only":
            expected = {
                "route": route, "outcome": completion["outcome"],
                "run_identity": identity,
                "frozen_inbox_digest": value["frozen_inbox_digest"],
                "proposal_payloads": value["proposal_payloads"],
                "approval": value["approval"], "decisions": value["decisions"],
                "operations": [], "attempts": [],
            }
            if not isinstance(completion["outcome"], str) or completion["outcome"] not in {"degraded-success", "successful-completion"} or receipt != expected:
                raise TriageError("decision-only receipt authority mismatch", outcome="operator-held")
        elif route == "test-render":
            expected = {
                "route": route, "outcome": completion["outcome"],
                "run_identity": identity,
                "frozen_inbox_digest": value["frozen_inbox_digest"],
                "proposal_payloads": value["proposal_payloads"],
                "approval": value["approval"], "decisions": value["decisions"],
                "operations": value["operations"], "attempts": [],
                "proposed_diff": receipt.get("proposed_diff"),
            }
            if (
                not isinstance(completion["outcome"], str)
                or completion["outcome"] not in {"degraded-success", "successful-completion"}
                or not isinstance(receipt.get("proposed_diff"), str)
                or receipt != expected
            ):
                raise TriageError("test-render receipt authority mismatch", outcome="operator-held")
        elif route == "archive-sweep":
            final_order = ["branch-create", "commit", "push", "pull-request", "pr-watch", "merge-read-back"]
            if (
                not isinstance(finalization, list)
                or [item.get("kind") for item in finalization] != final_order
                or any(item.get("status") != "verified" for item in finalization)
            ):
                raise TriageError("archive completion lacks a verified finalization chain", outcome="operator-held")
            branch_read_back = finalization[0]["read_back"]
            push_read_back = finalization[2]["read_back"]
            review_read_back = finalization[4]["read_back"]
            expected_archive = {
                "repository": branch_read_back["repository"],
                "base": settings.protected_branch,
                "branch": branch_read_back["branch"],
                "commit": push_read_back["remote_head"],
                "pr": review_read_back["url"],
                "observed_head": review_read_back["headRefOid"],
                "reviewed_head": review_read_back["reviewed_head"],
                "pr_watch_receipt": review_read_back["receipt"],
            }
            if value.get("archive_sweep") != expected_archive:
                raise TriageError("archive summary does not derive from finalization evidence", outcome="operator-held")
            merge_read_back = finalization[-1].get("read_back") if finalization else None
            expected = {
                "route": route, "outcome": completion["outcome"],
                "run_identity": identity,
                "frozen_inbox_digest": value["frozen_inbox_digest"],
                "tracker_operations": value["operations"],
                "finalization_operations": value["finalization_operations"],
                "archive_sweep": value["archive_sweep"],
                "merge_read_back": merge_read_back,
            }
            expected_outcome = (
                "degraded-success"
                if value.get("notification_thread_reference") is None
                and value.get("notification_operations") == []
                else "successful-completion"
            )
            if completion["outcome"] != expected_outcome or receipt != expected:
                raise TriageError("archive completion receipt authority mismatch", outcome="operator-held")
        else:
            raise TriageError("completed receipt route is invalid", outcome="operator-held")
    return value


def _forge_read_back_matches(kind: str, intent: dict[str, Any], read_back: Any) -> bool:
    if not isinstance(read_back, dict):
        return False
    if kind == "branch-create":
        return (
            read_back.get("repository") == intent.get("repository")
            and read_back.get("branch") == intent.get("branch")
            and read_back.get("worktree") == intent.get("worktree")
            and read_back.get("head") == read_back.get("base") == intent.get("finalize_base_head")
        )
    if kind == "commit":
        authority = intent.get("authority_read_back")
        return (
            isinstance(authority, dict)
            and read_back.get("repository") == intent.get("repository")
            and read_back.get("branch") == intent.get("branch")
            and read_back.get("base") == intent.get("base")
            and read_back.get("worktree") == intent.get("worktree")
            and read_back.get("subject") == intent.get("subject")
            and read_back.get("paths") == intent.get("paths")
            and read_back.get("tree") == authority.get("staged_tree")
        )
    if kind == "push":
        return (
            read_back.get("repository") == intent.get("repository")
            and read_back.get("branch") == intent.get("branch")
            and read_back.get("remote_head") == intent.get("commit")
            and read_back.get("tree") == intent.get("tree")
        )
    if kind == "pull-request":
        return (
            read_back.get("baseRefName") == intent.get("base_branch")
            and read_back.get("headRefName") == intent.get("branch")
            and read_back.get("headRefOid") == intent.get("head")
            and read_back.get("isDraft") is False
            and read_back.get("files") == intent.get("paths")
        )
    if kind == "pr-watch":
        return (
            read_back.get("url") == intent.get("pr")
            and read_back.get("baseRefName") == intent.get("base_branch")
            and read_back.get("headRefOid") == intent.get("head")
            and read_back.get("reviewed_head") == intent.get("head")
            and terminal_pr_watch_receipt(
                read_back.get("receipt"), head=intent.get("head"), url=intent.get("pr")
            )
        )
    if kind == "merge-read-back":
        return (
            read_back.get("url") == intent.get("pr")
            and read_back.get("baseRefName") == intent.get("base")
            and read_back.get("headRefOid") == intent.get("reviewed_head")
            and read_back.get("merged") is True
        )
    return False


def _forge_predecessor_matches(
    read_back: Any, kind: str, intent: dict[str, Any]
) -> bool:
    if not isinstance(read_back, dict):
        return False
    if kind == "commit":
        return (
            all(intent.get(name) == read_back.get(name) for name in ("repository", "branch", "worktree"))
            and intent.get("base") == read_back.get("head")
        )
    if kind == "push":
        return (
            all(intent.get(name) == read_back.get(name) for name in ("repository", "branch", "worktree", "tree"))
            and intent.get("commit") == read_back.get("commit")
        )
    if kind == "pull-request":
        return (
            intent.get("repository") == read_back.get("repository")
            and intent.get("branch") == read_back.get("branch")
            and intent.get("head") == read_back.get("remote_head")
        )
    if kind == "pr-watch":
        return (
            intent.get("head") == read_back.get("headRefOid")
            and intent.get("pr") == read_back.get("url")
        )
    if kind == "merge-read-back":
        return (
            intent.get("reviewed_head") == read_back.get("reviewed_head")
            and intent.get("pr") == read_back.get("url")
        )
    return False


def canonical_state(
    raw: bytes, *, settings: Settings, mode: str, retiring: bool = False, config_identity: bool = True
) -> dict[str, Any]:
    """Parse and validate state bytes. `retiring` is for a session-starting entry
    only: it lets a `completed` state written under an earlier configuration
    validate so that it can be retired (see `validate_state`). `config_identity`
    is False only for the config-rebind route (see `validate_state`)."""
    try:
        value = loads_exact(raw)
    except CanonicalError as exc:
        raise TriageError(str(exc), outcome="operator-held") from exc
    return validate_state(value, settings=settings, mode=mode, retiring=retiring, config_identity=config_identity)


def today_string() -> str:
    return date.today().isoformat()
