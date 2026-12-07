"""Pytest configuration that travels with the kit's tests.

WHY A CONFTEST AND NOT A ROOT INI FILE (issues #33, #112). The `driftcheck`
marker below has to be registered wherever these tests are *collected*, and the
kit's tests are vendored into adopter repos under `paths.engines`, and `/adopt`
and `/upgrade` both tell adopters to run `<engine-dir>/tests` — collecting them
against THEIR rootdir and THEIR ini file. Registration in this repo's root would
therefore work here and silently do nothing for every adopter, which is the
failure mode the kit exists to avoid. A conftest beside the tests moves with
them.

Two caveats, stated because the paragraph above reads as a working guarantee and
is only half of one. Test paths are kit-owned and `/upgrade` can deliver them now,
but each remains declinable: a sized-down adopter can install a test module without
this file. And in a copied tree with no `.git`, `_repo_layout.py` must fall back to
layout arithmetic that cannot identify an arbitrarily nested engine directory
(#233). Registration itself works when this conftest is present in a real vendored
checkout; the upgrade workflow enumerates the installed test modules rather than
assuming every test root was accepted.

`pyproject.toml` is doubly excluded: besides not travelling, a root
`pyproject.toml` makes `uv run --with pytest … python` fall into project mode
and materialise a `.venv/` and a stub `uv.lock` — see the header of `ruff.toml`,
where that was measured.

THE #428 GUARD'S TWO HALVES NOW LIVE IN DIFFERENT FILES, deliberately.
``_hermetic_state_root`` below is the PREVENTION and stays here, because it must
not reach ``lib/state_paths/tests`` — those tests drive ``$DEVKIT_STATE_ROOT``
themselves, and several assert on its ABSENCE, so an autouse fixture setting it
would rewrite the very condition under test. The DETECTION half — the baseline
snapshot and `pytest_sessionfinish` — moved up to ``<engine-dir>/conftest.py``,
which every test directory reaches (#448). Detection without prevention is the
correct arrangement for ``state_paths``: those tests should not be sandboxed,
and should still be caught if they write into the real ``state/``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _repo_layout import engine_dir, find_repo_root  # noqa: E402

ENGINE_DIR = engine_dir(Path(__file__))
REPO_ROOT = find_repo_root(ENGINE_DIR)

# Whether a `.git` marker was actually found. With none, `find_repo_root` falls
# back to `start.parent`, which is right for a flat layout and short by one or
# more levels for a nested one — and nothing here can tell those apart, because
# the only signal that would is exactly what is missing.
#
# THREE ATTEMPTS TO BE CLEVER ABOUT THIS WERE WITHDRAWN, one per review round,
# and the next one should not be made here:
#
#   round 1 — disable skipping entirely when no `.git` was found. Broke the FLAT
#             sized-down tarball case, which had been skipping correctly: an
#             accurate skip became a raw FileNotFoundError, #134's own harm class.
#   round 2 — search both `REPO_ROOT` and its parent. Still wrong at nesting
#             depth > 1 (`tools/internal/devkit/`), where it emitted a confident
#             `not vendored` about a file present at the true root; and in the
#             flat case the second candidate sits OUTSIDE the tree, so a
#             same-named file above it suppressed a skip that should have fired.
#   round 3 — this. No guess at all.
#
# The root is unknowable without `.git`, so the skip no longer pretends
# otherwise: it searches the one resolved root and SAYS the root was a guess.
# That is not a false claim — it states exactly what was checked — and it keeps
# the clean run a sized-down adopter is owed. #233 holds the resolution.
_ROOT_FOUND = any((c / ".git").exists() for c in (ENGINE_DIR, *ENGINE_DIR.parents))
_UNRESOLVED = (
    "" if _ROOT_FOUND else f" (repo root unresolved — no .git above {ENGINE_DIR}; see #233)"
)


# --------------------------------------------------------------------------- #
# hermetic state root (#428) — the PREVENTION half; detection is one level up
# --------------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def _hermetic_state_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Redirect every ``$DEVKIT_STATE_ROOT``-resolved write into a per-test dir.

    #428: `pr_watch.py` computes its persistence root as a MODULE-LEVEL
    constant, evaluated once at import time (``STATE_DIR = _STATE_ROOT /
    "pr-watch"``, resolving ``$DEVKIT_STATE_ROOT``, then a
    ``.devkit_state_root`` marker, then the primary cockpit checkout). It is the only
    engine here that reaches ``state/`` at all, and it resolves at import
    rather than per call — which is why this fixture sets the env var, which
    a fresh module load will read, rather than patching an attribute on a
    module instance that does not outlive the test. A test that
    exercises the persistence path without individually remembering
    ``monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path)`` therefore
    inherits the exact default the real CLI uses. Confirmed via `make test`
    on the unpatched suite: an ordinary run overwrote this repo's own
    ``state/pr-watch/1.json`` and ``4242.json`` with fixture data (a
    fabricated ``fallback:panel`` review receipt; a reset ``seen`` set) —
    the artifact the merge gate reads as proof a review happened.

    This sets the env var rather than patching ``STATE_DIR`` on an
    already-loaded module, because no such shared module exists to patch:
    `test_pr_watch.py`'s ``_load_pr_watch()`` (and similar helpers in other
    modules here) builds a FRESH module instance inside every test body via
    ``importlib.util.spec_from_file_location``. Each fresh exec reads
    ``os.environ`` again when it computes ``_STATE_ROOT``, so setting the
    var here — a normal autouse fixture, which pytest runs before the test
    body — reaches every one of them, in this module and any other
    collected under ``scripts/tests/``. It also means the module keeps
    doing its OWN real derivation; nothing here shortcuts or replaces it
    (see ``test_primary_and_linked_cockpits_share_review_state`` in
    ``test_pr_watch.py``, which pins that derivation directly and opts out
    of this fixture to do it).

    DELIBERATELY SCOPED TO THIS DIRECTORY, and not moved up beside the
    detection half. ``lib/state_paths/tests`` drives ``$DEVKIT_STATE_ROOT``
    as its subject — setting it, clearing it, and asserting on the
    unset case — so an autouse fixture setting it there would not sandbox
    those tests, it would rewrite what they are testing.

    The 6 tests that already ``monkeypatch.setattr(pr_watch, "STATE_DIR",
    tmp_path)`` by hand stay correct and are not redundant to remove: their
    explicit patch, applied after this fixture's env var already took
    effect, simply overrides it to their own literal path.

    ``monkeypatch.setenv`` restores whatever was ambient before the test
    (normally unset) once the test ends, so this cannot leak between tests
    or outlive the run.
    """
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(tmp_path / "state"))


# --------------------------------------------------------------------------- #
# a temp dir whose path a character rule accepts (#1257)
# --------------------------------------------------------------------------- #

# The characters `panel_prompt.py --verifier` accepts in `--scratch`. A copy, not an
# import: importing an engine here would abort collection in a tree that declined it.
# `test_panel_prompt.py` pins this copy to the engine's `_SAFE_PATH`.
SAFE_PATH_PATTERN = r"[A-Za-z0-9._/-]+"


# The identity a fixture repository commits under when the caller's own Git
# configuration is out of reach (#1394).
GIT_FIXTURE_IDENTITY = {
    "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
}


def isolated_git_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """An environment in which a fixture's Git runs on the fixture alone (#1394).

    Drops every inherited ``GIT_*`` variable: Git exports ``GIT_INDEX_FILE`` to
    the hooks it runs, so a hook-driven pytest run would otherwise point a
    fixture's ``git add`` at the caller's index, and an exported ``GIT_DIR``
    would send every command to the enclosing repository. Reads no global or
    system configuration, so a developer's ``commit.gpgsign`` cannot prompt or
    fail a fixture commit and their ``core.hooksPath`` cannot replace the hooks a
    fixture installs under ``.git/hooks``. Supplies an identity in their place.
    ``base`` defaults to ``os.environ``.
    """
    source = os.environ if base is None else base
    env = {key: value for key, value in source.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", **GIT_FIXTURE_IDENTITY)
    return env


@pytest.fixture
def isolate_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Put ``isolated_git_env`` in the test's ``os.environ``.

    Every Git that inherits the process environment then gets it, the engine's
    included, except the engine calls that pass ``without_git_environment()``
    (``scripts/lib/triage/model.py``, ``storage.py``, ``recovery.py``): that
    drops every ``GIT_*`` variable, this fixture's ``GIT_CONFIG_*`` and identity
    among them, so those calls read the caller's global and system
    configuration as they would outside a test. They are read-only. A module opts in with ``pytestmark = pytest.mark.usefixtures("isolate_git")``.
    A test can still set a hostile variable afterwards to check that the code
    under test ignores it; fixture helpers that pass ``isolated_git_env()``
    explicitly ignore it too.
    """
    for key in [key for key in os.environ if key.startswith("GIT_")]:
        monkeypatch.delenv(key)
    for key, value in isolated_git_env({}).items():
        monkeypatch.setenv(key, value)


def _tree_digest(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "dir"
        for path in sorted(root.rglob("*"))
    }


@dataclass(frozen=True)
class HostileGit:
    """What ``hostile_git`` planted, and the check a fixture helper must pass under it."""

    root: Path
    decoy: Path
    evidence: Path
    template: Path
    real_git: str

    def ran(self) -> list[str]:
        """What the hostile configuration ran: its hooks, its signer and its trace2 target."""
        return sorted(path.name for path in self.evidence.iterdir())

    def build(self, make: Callable[[], Path | None]) -> Path | None:
        """Run ``make``, a fixture helper, and fail unless its Git ran on the fixture alone."""
        before = _tree_digest(self.decoy)
        try:
            built = make()
        except subprocess.CalledProcessError as error:
            pytest.fail(f"fixture Git failed under the hostile environment: {error.stderr!r}; hostile ran: {self.ran()}")
        assert self.ran() == [], f"the hostile configuration reached fixture Git: {self.ran()}"
        leaked = [path for path in self.root.rglob(HOSTILE_TEMPLATE_FILE) if self.template not in path.parents]
        assert leaked == [], f"fixture Git initialised from the hostile init.templateDir: {leaked}"
        assert _tree_digest(self.decoy) == before, "fixture Git wrote to the repository the caller's GIT_DIR names"
        if built is not None:
            identity = subprocess.run(
                [self.real_git, "-C", str(built), "log", "-1", "--format=%an <%ae>%n%cn <%ce>"],
                capture_output=True, text=True, env=isolated_git_env(),
            )
            if identity.returncode == 0:
                fixture = f"{GIT_FIXTURE_IDENTITY['GIT_AUTHOR_NAME']} <{GIT_FIXTURE_IDENTITY['GIT_AUTHOR_EMAIL']}>"
                assert identity.stdout.split("\n")[:2] == [fixture, fixture], identity.stdout
        return built


HOSTILE_TEMPLATE_FILE = "hostile-template"


@pytest.fixture
def hostile_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HostileGit:
    """Plant the caller environment a fixture's Git must ignore (#1394, #1557).

    - ``GIT_DIR``, ``GIT_WORK_TREE`` and ``GIT_INDEX_FILE`` name a decoy
      repository, as a hook exports them.
    - One hostile configuration is reachable four ways: ``$HOME/.gitconfig``,
      ``$XDG_CONFIG_HOME/git/config``, an exported ``GIT_CONFIG_GLOBAL`` and an
      exported ``GIT_CONFIG_SYSTEM``. Dropping the caller's ``GIT_*`` removes the
      two variables but not the two files, so the files are what pin
      ``GIT_CONFIG_GLOBAL`` in ``isolated_git_env``.
    - The system configuration at Git's own path needs write access to that
      path, so a ``git`` shim first on ``PATH`` sets ``GIT_CONFIG_SYSTEM`` to the
      hostile file in every Git a fixture starts, after any environment the
      fixture built, as a system file would apply. Git ignores it only under
      ``GIT_CONFIG_NOSYSTEM``, so the shim pins that variable.
    - ``EMAIL`` names a hostile identity, which Git falls back to without one.

    The configuration sets ``core.hooksPath`` (hooks that record they ran),
    ``commit.gpgsign`` with a signer that records and fails, ``init.templateDir``
    (a template that leaves a marker file in every repository made from it), and
    ``trace2.normalTarget``, which Git reads only from global and system
    configuration and which records every Git command that reads it.
    """
    real_git = shutil.which("git")
    assert real_git is not None
    hostile = tmp_path / "hostile"
    decoy = hostile / "decoy"
    subprocess.run([real_git, "init", "-q", str(decoy)], check=True, capture_output=True, env=isolated_git_env())
    evidence = hostile / "ran"
    evidence.mkdir()
    hooks = hostile / "hooks"
    hooks.mkdir()
    for name in ("pre-commit", "commit-msg", "post-commit", "post-checkout", "reference-transaction"):
        (hooks / name).write_text(f"#!/bin/sh\necho ran >> '{evidence / name}'\n", encoding="utf-8")
        (hooks / name).chmod(0o755)
    signer = hostile / "gpg"
    signer.write_text(f"#!/bin/sh\necho ran >> '{evidence / 'gpg'}'\nexit 1\n", encoding="utf-8")
    signer.chmod(0o755)
    template = hostile / "template"
    template.mkdir()
    (template / HOSTILE_TEMPLATE_FILE).write_text("hostile\n", encoding="utf-8")
    config = (
        f"[core]\n\thooksPath = {hooks}\n[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = {signer}\n"
        f"[init]\n\ttemplateDir = {template}\n[trace2]\n\tnormalTarget = {evidence / 'trace2'}\n"
    )
    home = hostile / "home"
    (home / ".config" / "git").mkdir(parents=True)
    (home / ".gitconfig").write_text(config, encoding="utf-8")
    (home / ".config" / "git" / "config").write_text(config, encoding="utf-8")
    global_config = hostile / "global-config"
    global_config.write_text(config, encoding="utf-8")
    system_config = hostile / "system-config"
    system_config.write_text(config, encoding="utf-8")
    shim = hostile / "bin"
    shim.mkdir()
    (shim / "git").write_text(
        f"#!/bin/sh\nGIT_CONFIG_SYSTEM='{system_config}'\nexport GIT_CONFIG_SYSTEM\nexec '{real_git}' \"$@\"\n", encoding="utf-8"
    )
    (shim / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("EMAIL", "hostile@example.invalid")
    monkeypatch.setenv("GIT_DIR", str(decoy / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(decoy))
    monkeypatch.setenv("GIT_INDEX_FILE", str(decoy / ".git" / "hostile-index"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(system_config))
    monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
    return HostileGit(tmp_path, decoy, evidence, template, real_git)


@pytest.fixture
def safe_tmp_path(tmp_path: Path):
    """``tmp_path``, or a fresh directory outside it when its path is not safe.

    pytest names its basetemp ``pytest-of-<user>`` from ``getpass.getuser()``, which
    reads ``LOGNAME`` and ``USER`` first. A shell whose ``USER`` is an email address
    puts an ``@`` in every ``tmp_path``, and an engine that refuses such a path refuses
    the fixture before it reaches what the test is about (#1257). A test that hands a
    path to such a rule builds it here instead.

    Every directory under the basetemp carries the user name, so ``tmp_path_factory``
    cannot help. The fallback is a ``mkdtemp`` under the system temp dir, removed at
    teardown. A killed run leaves it behind, as a killed run leaves its basetemp
    (#895). A temp dir that is itself unsafe fails here and names ``TMPDIR``.
    """
    import re
    import shutil
    import tempfile

    if re.fullmatch(SAFE_PATH_PATTERN, str(tmp_path)):
        yield tmp_path
        return
    root = Path(tempfile.mkdtemp(prefix="devkit-test-")).resolve()
    try:
        if not re.fullmatch(SAFE_PATH_PATTERN, str(root)):
            pytest.fail(
                f"safe_tmp_path: neither {tmp_path} nor the system temp dir {root.parent} "
                f"matches {SAFE_PATH_PATTERN}; point TMPDIR at a directory that does",
                pytrace=False,
            )
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def read_workflow(path: Path) -> str:
    """A shared workflow's complete text: the entry file, then its reference files.

    A workflow at ``workflows/<slug>.md`` may keep part of its normative text in
    ``workflows/<slug>/*.md`` and link each file from the entry. The agent reads
    them as one workflow, so a pin on that workflow's prose reads them as one too.
    They are appended in the order the entry first links them, which keeps the
    sections each file holds in the order a reader meets them.
    """

    import re

    entry = path.read_text(encoding="utf-8")
    seen: list[str] = []
    for name in re.findall(rf"\]\({re.escape(path.stem)}/([A-Za-z0-9_-]+\.md)\)", entry):
        if name not in seen:
            seen.append(name)
    parts = [entry]
    for name in seen:
        parts.append((path.parent / path.stem / name).read_text(encoding="utf-8"))
    return "\n".join(parts)


def require_kit_paths(*paths: str) -> None:
    """Skip the current test unless every path is present, from inside a fixture.

    The fixture-time counterpart of the `kit_repo_only` marker, and the same
    predicate. It exists because a dependency introduced by a FIXTURE cannot be
    declared on the tests that use it without repeating a marker on every one of
    them — and a marker repeated 38 times goes stale the first time someone adds
    a 39th test. Expressed at the fixture, a new user of that fixture inherits
    it. `test_kit_repo_only.py` scans for both spellings.
    """
    _skip_if_missing(paths, "a fixture this test uses needs")


def is_install_baseline() -> bool:
    """Whether this tree's manifest is an adopter's recorded install baseline.

    `kit_commit` is written ONLY by `--record-install`, so its presence separates
    an adopter's baseline from the kit's own `--generate-manifest` output.

    **The question `kit_repo_only` cannot ask, and why it needs asking (#534).**
    That marker skips on a MISSING PATH, which answers "did this adopter vendor
    the file" — exactly right for a test whose subject an adopter may simply not
    have. It cannot answer "is the file at this path the KIT's copy", because
    existence is not identity: an adopter can hold a file at the same path that
    is their own. `.codex/hooks.json` and `.claude/settings.json` are the sharp
    case — the kit prints both and writes neither (#303), so in an adopter those
    paths are hand-written registrations that a path check happily accepts.

    Derived from a documented property of the artifact, so this is NOT the
    sentinel file the `kit_repo_only` docstring below rules out: it does not
    judge which repository this is, it reads which command wrote the manifest.
    """
    manifest = REPO_ROOT / "kit-manifest.json"
    if not manifest.is_file():
        return False
    try:
        return "kit_commit" in json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # An unreadable or malformed manifest is not evidence of an install, and
        # guessing "adopter" here would silently skip kit coverage. Fail open to
        # running the test, which is the loud direction.
        return False


# A file the kit owns with the `repo-only` role, which `--record-install` never
# offers an adopter and `CHANGELOG.md` #670 tells existing adopters to remove.
# Its presence is therefore evidence the tree is the kit's own source, in a way
# `kit_commit` alone is not. Pinned to that role by
# `test_kit_doctor.py::test_the_kit_only_witness_is_still_repo_only`, so it
# cannot quietly stop being kit-only; kept as a literal here rather than derived
# because importing `kit_doctor` at conftest import time would abort COLLECTION
# in any tree that declined that engine.
KIT_ONLY_WITNESS = "scripts/verify_live_validation_bundle.py"


def looks_like_kit_source() -> bool:
    """Whether this tree carries a file only the kit's own source has."""
    return (REPO_ROOT / KIT_ONLY_WITNESS).is_file()


# The kit's OWN copies of the two registrations it ships but does not write
# (#303). Engine-relative, so they travel with `paths.engines` and resolve in
# any layout — unlike `REPO_ROOT / ".codex"`, which in an adopter is that
# adopter's hand-written file (#534's silent-false-pass family). Kept equal to
# the live files by
# `test_kit_doctor.py::test_the_reference_registrations_match_the_shipped_files`,
# so reading these is not the copy-against-a-copy those assertions avoid.
SHIPPED_REGISTRATIONS = ENGINE_DIR / "tests" / "fixtures" / "shipped-registrations"


def shipped_registration(name: str) -> Path:
    """A reference registration, or a skip declaring why it is unavailable.

    An accessor rather than a module constant so the dependency is declared ONCE
    and every future reader inherits it — the reasoning `require_kit_paths`
    gives for expressing a fixture-introduced dependency at the fixture instead
    of repeating a marker per test.

    Without this, declining these two installable files would raise
    FileNotFoundError, which is #534 cause 2.

    **Here rather than in a test module** because `test_init_sh.py` and
    `test_kit_doctor.py` each carried a byte-identical copy, which a review lens
    on PR #705 noted. Two copies of a rule about declines is two places for the
    rule to drift, and the decline behaviour is exactly what an adopter meets.
    """
    path = SHIPPED_REGISTRATIONS / name
    return _required_shipped_input(path)


def shipped_test_input(name: str) -> Path:
    """Read a controlled input beside the installed tests, never adopter policy."""
    return _required_shipped_input(ENGINE_DIR / "tests" / "fixtures" / name)


def generated_adapter_source(root: Path) -> Path:
    """Build generated adapters explicitly; an installed adapter may be authored.

    Existing workflow bodies are retained for callers testing their semantics.
    Adapter-report tests only need the workflow's presence and can use the stub.
    This fixture does not establish that the real kit adapters match the renderer;
    that assertion remains a separate source-only test.
    """
    require_kit_paths(
        (ENGINE_DIR / "lib/runtime_adapters.py").relative_to(REPO_ROOT).as_posix(),
        (ENGINE_DIR / "lib/adapter_templates").relative_to(REPO_ROOT).as_posix(),
    )
    sys.path.insert(0, str(ENGINE_DIR / "lib"))
    import runtime_adapters

    for runtime in runtime_adapters.RUNTIMES:
        for slug in runtime_adapters.WORKFLOW_SLUGS:
            shared = f"docs/agentic-dev-kit/workflows/{slug}.md"
            workflow = root / shared
            workflow.parent.mkdir(parents=True, exist_ok=True)
            if not workflow.exists():
                workflow.write_text(f"# {slug}\n", encoding="utf-8")
            rel = runtime_adapters._adapter_path(runtime, slug)
            adapter = root / rel
            adapter.parent.mkdir(parents=True, exist_ok=True)
            adapter.write_text(
                runtime_adapters.render_adapter(runtime, slug, f"Exercise {slug}.", shared),
                encoding="utf-8",
            )
            if runtime == "codex":
                interface = adapter.parent / "agents" / "openai.yaml"
                interface.parent.mkdir()
                metadata = {"interface": {
                    "short_description": "Exercise the shared development workflow",
                    "default_prompt": f"Use ${slug} for this task.",
                }}
                if slug in runtime_adapters.EXPLICIT_INVOCATION_ONLY:
                    metadata["policy"] = {"allow_implicit_invocation": False}
                interface.write_text(json.dumps(metadata), encoding="utf-8")
        # The lite bindings a lite adapter report reads from its source kit (#1320).
        for slug in runtime_adapters.LITE_SLUGS:
            workflow_path = runtime_adapters.LITE_WORKFLOW_PATH.format(slug=slug)
            workflow = root / workflow_path
            workflow.parent.mkdir(parents=True, exist_ok=True)
            if not workflow.exists():
                workflow.write_text(f"# lite {slug}\n", encoding="utf-8")
            source = root / runtime_adapters.LITE_SOURCE_PATH.format(runtime=runtime, slug=slug)
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(
                runtime_adapters.render_adapter(
                    runtime, slug, f"Exercise lite {slug}.", workflow_path, profile="lite"
                ),
                encoding="utf-8",
            )
    return root


@pytest.fixture
def adapter_source(tmp_path: Path) -> Path:
    return generated_adapter_source(tmp_path / "adapter-source")


def _required_shipped_input(path: Path) -> Path:
    if path.is_file():
        return path
    # Absent. For an adopter who declined these installable files that is a
    # legitimate decline and must be a skip (#534 cause 2). In the KIT's own
    # tree it is a DELETED shipped file, and nothing else catches that:
    # `test_kit_repo_self_check_is_clean` compares the bytes of files that
    # exist and passes when one is removed — verified by deleting this fixture
    # in a clone at `cd6f180`, where that test still reported one passed.
    if looks_like_kit_source():
        pytest.fail(
            f"{path} is missing from the kit's own tree. The kit ships this "
            "test input and the drift gate does not catch a "
            "deletion, so restore it or drop its KIT_OWNED entry."
        )
    pytest.skip(
        "needs a kit test input: not vendored in this "
        f"tree: {path.name}"
    )


def require_kit_source() -> None:
    """Skip unless this tree is the kit's own source rather than an install.

    For a test asserting a property of what the kit SHIPS, where an adopter's
    copy at the same path is legitimately different — a rendered skeleton, a
    stale engine awaiting `/upgrade`, their own registration. Against such a
    tree the assertion does not report a kit defect, it reports the adopter
    having adopted.
    """
    if not is_install_baseline():
        return
    # `kit_commit` is unauthenticated. When the kit-only witness is present,
    # fail on that stray baseline key instead of skipping source assertions.
    if looks_like_kit_source():
        pytest.fail(
            f"{REPO_ROOT / 'kit-manifest.json'} carries `kit_commit`, which only "
            "--record-install writes, but this tree also holds "
            f"{KIT_ONLY_WITNESS}, which --record-install never installs. That is "
            "the kit's own tree with a stray baseline key, and skipping here "
            "would disable the kit's drift gate silently. Remove `kit_commit` "
            "and regenerate with `kit_doctor.py --generate-manifest`."
        )
    pytest.skip(
        "asserts about the kit's own shipped source; this tree carries a "
        "recorded install baseline (kit_commit present)"
    )


def _skip_if_missing(paths, prefix: str) -> None:
    if not paths:
        return
    missing = [rel for rel in paths if not (REPO_ROOT / rel).exists()]
    if missing:
        pytest.skip(f"{prefix}: not vendored in this tree: {', '.join(missing)}{_UNRESOLVED}")


def pytest_configure(config) -> None:
    """Register the marks, so `-m` expressions naming them are supported.

    Unregistered marks still *match* under `-m`, so the exclusion would work
    without this — it would just warn (`PytestUnknownMarkWarning`) on every run.
    A warning attached to the one command a reviewer is told to trust is exactly
    the kind of noise that gets the command dropped, so the mark is declared.
    """
    config.addinivalue_line(
        "markers",
        "driftcheck: compares bytes against kit-manifest.json rather than "
        "asserting behaviour. Excluded from mutation-testing runs "
        "(`-m 'not driftcheck'`) because ANY mutation fails it, which reads "
        "as a kill while nothing behavioural caught anything (#33/#112).",
    )
    config.addinivalue_line(
        "markers",
        "evidence: in test_live_validation_bundle.py, which builds or walks "
        "evidence bundles, or copies a tree in one of "
        "the files #875 picked by per-test time (test_finalize_triage.py, "
        "test_kit_doctor.py, test_lane_launcher.py, test_portability.py); a "
        "tree copy elsewhere stays unmarked. `make test-fast` deselects these "
        "(`-m 'not evidence'`) for a quicker inner loop; `make test` runs them "
        "and stays the verification command (#875).",
    )
    config.addinivalue_line(
        "markers",
        "kit_repo_only(*paths): asserts against files the kit ships but an "
        "adopter need not vendor. Skipped when any named path is absent, so a "
        "sized-down adoption gets a clean run instead of inapplicable failures "
        "(#134 cause 2).",
    )


def pytest_runtest_setup(item) -> None:
    """Skip a `kit_repo_only` test whose required paths this tree does not have.

    **Why a skip and not a fix.** These tests are not path-portable-with-effort;
    they are *inapplicable*. `test_init_sh.py` asserts on `init.sh`'s behaviour,
    and an adopter who vendored engines and config has no `init.sh` to assert
    about. Repairing the paths would only convert a `FileNotFoundError` into a
    differently-worded failure — #134 says exactly that, and the repair of
    cause 1 in PR #202 demonstrated it: it turned a collection abort into 90
    legible failures rather than into a clean run.

    **Why the marker takes paths rather than probing for "the kit's own repo".**
    A test declares what it needs, and the answer is then a fact about the tree
    rather than a judgement about which repo this is. Any such judgement would
    be a bound the author sets — the shape `fallback-review-panel.md` records as
    having opened a hole three times — and no marker file distinguishes the
    kit's checkout from a full-vendor adoption anyway. A full vendor that keeps
    `scripts/` runs these tests, correctly, because it genuinely has the files.

    **The limit this leaves, corrected from a claim that was wrong.** An earlier
    version of this docstring said a deleted kit file would "go quiet rather
    than red". It does not: `test_kit_repo_only.py`'s positive control asserts
    every marked path exists in a complete kit tree, and it fires on a deletion
    exactly as readily as on a typo — measured by deleting each marked path in
    turn. Deleting `scripts/kit_doctor.py` is louder still, since
    `test_kit_doctor.py` imports it at module scope and collection aborts.

    What the control genuinely cannot do is tell a deletion from a typo, and it
    is scoped to trees that hold every file `kit-manifest.json` lists — so a
    marker naming `init.sh`, which the manifest does not track, is the one path
    whose typo could go unnoticed in a tree that is otherwise incomplete.
    """
    # `iter_markers`, not `get_closest_marker`: a function-level marker must ADD
    # to a module-level one rather than replace it. `test_init_sh.py`'s six
    # seeding tests, which need `docs/templates` on top of the module's
    # `init.sh`, are exactly that case, and
    # with `get_closest_marker` the function marker silently dropped the
    # module's `init.sh` requirement. Correctness lens, PR #232 round 1.
    paths = sorted({rel for m in item.iter_markers("kit_repo_only") for rel in m.args})
    _skip_if_missing(paths, "needs")
