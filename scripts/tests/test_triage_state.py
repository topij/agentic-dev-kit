from __future__ import annotations

import errno
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _repo_layout import engine_dir, find_repo_root, triage_config_text  # noqa: E402
from conftest import HostileGit, isolated_git_env  # noqa: E402

ENGINE_DIR = engine_dir(Path(__file__))
REPO_ROOT = find_repo_root(ENGINE_DIR)
sys.path.insert(0, str(ENGINE_DIR / "lib"))

import triage.gate as gate  # noqa: E402
import triage.storage as storage  # noqa: E402
from triage.canonical import digest_bytes, dumps, loads_exact  # noqa: E402
from triage.engine import run  # noqa: E402
from triage.inbox import Candidate, parse  # noqa: E402
from triage.model import TriageError  # noqa: E402
from triage.providers import FakeTracker  # noqa: E402
from triage.storage import (  # noqa: E402
    SymlinkedAncestorError,
    atomic_replace,
    exclusive_create,
    observe,
    preflight_artifacts,
    quarantine_inode,
)

pytestmark = pytest.mark.usefixtures("isolate_git")


def _triage_repository(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "config").mkdir(parents=True)
    (repo / "config/dev-model.yaml").write_text(triage_config_text(), encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs/kit-friction-log.md").write_bytes(
        b"# Log\n\n## 2026-01-02\n\n"
        b"- **Handled.** details. **Filed 2026-01-02 as #17.**\n"
        b"- **Open.** details.\n"
    )
    (repo / "docs/kit-friction-log-archive.md").write_bytes(b"# Archive\n")
    (repo / "scripts").mkdir()
    (repo / "scripts/triage_friction_log.py").write_text("# engine\n", encoding="utf-8")
    (repo / "scripts/finalize_triage.py").write_text("# engine\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True, env=isolated_git_env())
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.invalid"], check=True, env=isolated_git_env())
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True, env=isolated_git_env())
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, env=isolated_git_env())
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "fixture"], check=True, capture_output=True, env=isolated_git_env())
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/example/project.git"], check=True, env=isolated_git_env())
    subprocess.run(["git", "-C", str(repo), "update-ref", "refs/remotes/origin/main", "HEAD"], check=True, env=isolated_git_env())
    return repo


def test_fixture_git_ignores_a_hostile_caller_environment(hostile_git: HostileGit, tmp_path: Path) -> None:
    """#1394, #1557: `_triage_repository` runs Git on the fixture alone
    (`conftest.hostile_git`)."""
    hostile_git.build(lambda: _triage_repository(tmp_path))


def test_saved_index_that_omits_historical_entry_is_refused_before_tracker_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _triage_repository(tmp_path)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    candidates = parse((repo / "docs/kit-friction-log.md").read_bytes())
    proposals = [
        {
            "candidate_id": candidate.candidate_id,
            "source_block_digest": candidate.digest,
            "title": candidate.title,
            "body_without_marker": "Observed details.",
            "project": "topij/agentic-dev-kit",
            "labels": ["bug"],
        }
        for candidate in candidates
    ]
    drafted = run("new", context="interactive", request={"proposals": proposals}, start=repo)
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    state = loads_exact(state_path.read_bytes())
    old_open = {
        **state["frozen_snapshot"]["content"]["candidate_index"][1],
        "candidate_id": "TRI-01",
    }
    state["frozen_snapshot"]["content"]["candidate_index"] = [old_open]
    frozen_path = Path(drafted["frozen_snapshot"])
    frozen = loads_exact(frozen_path.read_bytes())
    frozen["frozen_snapshot"] = state["frozen_snapshot"]
    frozen_path.write_bytes(dumps(frozen))
    retained = dumps(state)
    state_path.write_bytes(retained)
    tracker = FakeTracker()
    result = run("resume", context="interactive", request={}, start=repo, tracker=tracker)
    assert result["outcome"] == "operator-held"
    assert result["detail"] == "frozen snapshot candidate index mismatch"
    assert tracker.calls == []
    assert state_path.read_bytes() == retained


def test_a_session_the_engine_before_the_shared_scanner_left_still_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#837, #1171: 15ad0f7f read this inbox as one candidate, because the closing line
    of a list item's fence hides what follows it, headings included. A session holding
    that index, written here from the block captured by running that commit, resumes."""
    block = b"- **First.** steps:\n- ```\n  make test\n  ```\n- **Second.** x\n\n## Parked\n\ntext\n"
    repo = _triage_repository(tmp_path)
    (repo / "docs/kit-friction-log.md").write_bytes(b"# Log\n\n## 2026-01-02\n\n" + block)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    proposal = {
        "candidate_id": "TRI-01", "source_block_digest": digest_bytes(block), "title": "2026-01-02",
        "body_without_marker": "Observed details.", "project": "topij/agentic-dev-kit", "labels": ["bug"],
    }
    run("new", context="interactive", request={"proposals": [proposal]}, start=repo)
    state = loads_exact((state_root / "triage/triage-pipeline-state_live.json").read_bytes())
    assert state["frozen_snapshot"]["content"]["candidate_index"] == [
        Candidate("TRI-01", "2026-01-02", block, digest_bytes(block), 0, 0).record()]
    result = run("resume", context="interactive", request={}, start=repo)
    assert (result["detail"], result["waiting_on"]) == ("active session resumed", "approval")


@pytest.mark.parametrize("below", [(), ("sub",), ("sub", "deeper")])
def test_observe_refuses_a_symlinked_ancestor_by_name_as_operator_held(
    tmp_path: Path, below: tuple[str, ...]
) -> None:
    """The refusal names the symlinked directory itself, wherever it sits in the
    chain, not the artifact's parent below it."""
    real = tmp_path / "real"
    real.joinpath(*below).mkdir(parents=True, exist_ok=True)
    linked = tmp_path / "linked"
    linked.symlink_to(real, target_is_directory=True)
    target = linked.joinpath(*below, "state.json")
    with pytest.raises(TriageError, match=f"symlinked parent is refused: {re.escape(str(linked))}$") as excinfo:
        observe(target)
    assert excinfo.value.outcome == "operator-held"
    assert isinstance(excinfo.value, SymlinkedAncestorError)


def test_observe_names_a_symlinked_ancestor_the_open_reports_as_eloop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Linux reports a no-follow open of a symlink as ELOOP where macOS reports
    ENOTDIR. The open is made to answer ELOOP for the linked component, so the
    named refusal is pinned for both errnos on either host."""
    real = tmp_path / "real"
    real.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(real, target_is_directory=True)
    real_open = os.open
    answered: list[str] = []

    def open_answering_eloop(path: object, flags: int, *args: object, **kwargs: object) -> int:
        if path == linked.name and kwargs.get("dir_fd") is not None and flags & getattr(os, "O_NOFOLLOW", 0):
            answered.append(linked.name)
            raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), linked.name)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_answering_eloop)
    with pytest.raises(TriageError, match=f"symlinked parent is refused: {re.escape(str(linked))}$"):
        observe(linked / "state.json")
    assert answered, "the open was not made to answer ELOOP, so that branch was not exercised"


def test_a_component_gone_before_lstat_reraises_the_opens_own_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the open fails and the component is gone before `lstat` can say what
    it was, the open's own error is re-raised: nothing shows it was a symlink."""
    real = tmp_path / "real"
    real.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(real, target_is_directory=True)
    real_lstat = os.lstat
    answered: list[str] = []

    def lstat_finding_it_gone(path: object, *args: object, **kwargs: object) -> os.stat_result:
        if path == linked.name and kwargs.get("dir_fd") is not None:
            answered.append(linked.name)
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), linked.name)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat_finding_it_gone)
    with pytest.raises(OSError) as excinfo:
        observe(linked / "state.json")
    assert answered, "lstat was not made to fail, so that branch was not exercised"
    assert not isinstance(excinfo.value, TriageError)
    assert excinfo.value.errno in (errno.ENOTDIR, errno.ELOOP)


@pytest.mark.parametrize("below", [(), ("sub",)])
def test_observe_refuses_an_ancestor_swapped_for_a_symlink_while_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, below: tuple[str, ...]
) -> None:
    """The revalidation walk opens each component again by name, so a directory
    replaced by a symlink after the first walk ends `operator-held` with the
    same named refusal, not a bare OS error from the second walk."""
    real = tmp_path / "real"
    real.joinpath(*below).mkdir(parents=True, exist_ok=True)
    held = tmp_path / "held"
    held.joinpath(*below).mkdir(parents=True)
    target = held.joinpath(*below, "state.json")
    target.write_bytes(b"{}")
    observe_at = storage._observe_at

    def swap_then_observe(*args: object, **kwargs: object) -> object:
        result = observe_at(*args, **kwargs)
        held.rename(tmp_path / "moved")
        held.symlink_to(real, target_is_directory=True)
        return result

    monkeypatch.setattr(storage, "_observe_at", swap_then_observe)
    with pytest.raises(TriageError, match=f"symlinked parent is refused: {re.escape(str(held))}$") as excinfo:
        observe(target)
    assert held.is_symlink(), "the swap did not run, so the revalidation walk was not exercised"
    assert excinfo.value.outcome == "operator-held"


def _swap_for_symlink(directory: Path, moved: Path) -> None:
    directory.rename(moved)
    directory.symlink_to(moved, target_is_directory=True)


@pytest.mark.parametrize(("entry", "context"), [("new", "unattended"), ("recover", "interactive")])
def test_a_gate_directory_swapped_for_a_symlink_is_not_reported_as_a_held_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str, context: str
) -> None:
    """The engine resolves the state root before it opens anything, so a
    symlinked gate ancestor is reachable only by a swap after that resolution.
    Swapped before the gate is published, it is refused by name, without the
    held-gate advice to recover a proven-dead owner, and an interactive
    `recover` does not go on to inspect a gate it cannot open."""
    repo = _triage_repository(tmp_path)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    gate_directory = state_root / "triage"
    moved = tmp_path / "triage-moved"
    process_start = gate._process_start

    def swap_then_read_start(pid: int) -> str | None:
        if not moved.exists():
            _swap_for_symlink(gate_directory, moved)
        return process_start(pid)

    monkeypatch.setattr(gate, "_process_start", swap_then_read_start)
    result = run(entry, context=context, request={}, start=repo)

    assert moved.exists(), "the swap did not run, so the gate was not opened through a symlink"
    assert result["outcome"] == "operator-held", result
    assert result["detail"] == f"symlinked parent is refused: {gate_directory}"
    assert result["refusal_code"] == "single-writer-gate"
    assert "proven-dead owner" not in result["resume_action"]
    assert f"put the real directory back at {gate_directory}" in result["resume_action"]
    assert not list(moved.iterdir()), "a gate was published through the symlink"


def test_a_gate_published_before_its_directory_was_swapped_is_reported_held_once_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A swap after the gate is linked leaves that gate behind the moved
    directory with no lease to release it. The refusal's advice says so: once
    the directory is put back, the next run reports the gate as held."""
    repo = _triage_repository(tmp_path)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    gate_directory = state_root / "triage"
    moved = tmp_path / "triage-moved"
    real_link = os.link

    def link_then_swap(*args: object, **kwargs: object) -> None:
        real_link(*args, **kwargs)
        if not moved.exists() and args[1] == "triage-pipeline-gate_live.lock":
            _swap_for_symlink(gate_directory, moved)

    monkeypatch.setattr(os, "link", link_then_swap)
    refused = run("new", context="unattended", request={}, start=repo)
    monkeypatch.setattr(os, "link", real_link)

    assert moved.exists(), "the swap did not run after the gate was linked"
    assert refused["detail"] == f"symlinked parent is refused: {gate_directory}", refused
    assert "a gate this run published before the swap is then reported as held" in refused["resume_action"]
    assert (moved / "triage-pipeline-gate_live.lock").exists()

    gate_directory.unlink()
    moved.rename(gate_directory)
    again = run("new", context="unattended", request={}, start=repo)
    assert (again["outcome"], again["refusal_code"]) == ("operator-held", "single-writer-gate"), again
    assert again["detail"] == "single-writer gate is already held"


def test_observe_does_not_report_a_regular_file_ancestor_as_a_symlinked_parent(tmp_path: Path) -> None:
    """A regular file where a directory is expected also fails the walk with
    ENOTDIR; only a component that `lstat` shows is a symlink gets the named
    refusal."""
    regular = tmp_path / "regular"
    regular.write_bytes(b"")
    with pytest.raises(NotADirectoryError):
        observe(regular / "g")


def test_preflight_rejects_tracked_and_control_artifact_targets(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True, env=isolated_git_env())
    tracked = repo / "tracked-report.md"
    tracked.write_text("tracked", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "tracked-report.md"], check=True, env=isolated_git_env())
    with pytest.raises(TriageError, match="tracked by the repository"):
        preflight_artifacts([tracked], controls=[], repo=repo)

    control = repo / "config.yaml"
    control.write_text("control", encoding="utf-8")
    with pytest.raises(TriageError, match="workflow control input"):
        preflight_artifacts([control], controls=[control], repo=repo)


def test_exclusive_create_publishes_only_a_complete_fsynced_inode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "state.json"
    raw = b"x" * 32768
    original = os.link
    observations: list[tuple[bool, bytes]] = []

    def inspect_link(source, destination, **kwargs):
        parent_fd = kwargs["src_dir_fd"]
        with open(source, "rb", opener=lambda name, flags: os.open(name, flags, dir_fd=parent_fd)) as stream:
            staged = stream.read()
        observations.append((target.exists(), staged))
        result = original(source, destination, **kwargs)
        observations.append((target.exists(), target.read_bytes()))
        return result

    monkeypatch.setattr(os, "link", inspect_link)
    exclusive_create(target, raw)
    assert observations == [(False, raw), (True, raw)]


def test_exclusive_create_never_replaces_existing_target(tmp_path: Path) -> None:
    target = tmp_path / "state.json"
    exclusive_create(target, b"first")
    with pytest.raises(FileExistsError):
        exclusive_create(target, b"second")
    assert target.read_bytes() == b"first"


@pytest.mark.parametrize("artifact_name", ["state.json", "frozen.json", "report.md"])
@pytest.mark.parametrize("cutpoint", ["before-publication", "after-publication"])
def test_owned_process_loss_around_non_gate_publication_restarts_safely(
    tmp_path: Path, artifact_name: str, cutpoint: str
) -> None:
    target = tmp_path / artifact_name
    marker = tmp_path / f"{artifact_name}.{cutpoint}.marker"
    raw = b"complete durable artifact\n"
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ENGINE_DIR / "lib")
    child = r'''
import os,sys,time
from pathlib import Path
import triage.storage as storage
target=Path(sys.argv[1]); marker=Path(sys.argv[2]); cutpoint=sys.argv[3]
original=os.link
def controlled(source,destination,**kwargs):
 if cutpoint=='before-publication': marker.write_text(cutpoint); time.sleep(300)
 result=original(source,destination,**kwargs)
 if cutpoint=='after-publication': marker.write_text(cutpoint); time.sleep(300)
 return result
os.link=controlled
storage.exclusive_create(target,bytes.fromhex(sys.argv[4]))
'''
    process = subprocess.Popen(
        [sys.executable, "-c", child, str(target), str(marker), cutpoint, raw.hex()],
        env=environment,
    )
    try:
        deadline = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert marker.exists()
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=10)
    if cutpoint == "before-publication":
        assert not target.exists()
    else:
        assert target.read_bytes() == raw
    restart = r'''
import sys
from pathlib import Path
from triage.storage import exclusive_create,observe
target=Path(sys.argv[1]); raw=bytes.fromhex(sys.argv[2])
try:
 exclusive_create(target,raw)
except FileExistsError:
 pass
print(observe(target)[1].hex(),flush=True)
'''
    restarted = subprocess.run(
        [sys.executable, "-c", restart, str(target), raw.hex()],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert bytes.fromhex(restarted.stdout.strip()) == raw


def test_expected_digest_is_rechecked_after_staging(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "state.json"
    target.write_bytes(b"old")
    from triage.canonical import digest_bytes

    original_replace = os.replace

    def should_not_replace(*args, **kwargs):
        raise AssertionError("replacement reached despite digest mismatch")

    monkeypatch.setattr(os, "replace", should_not_replace)
    target.write_bytes(b"concurrent")
    with pytest.raises(TriageError, match="concurrent"):
        atomic_replace(target, b"new", expected_digest=digest_bytes(b"old"))
    monkeypatch.setattr(os, "replace", original_replace)


def test_atomic_replace_cleanup_uses_held_parent_after_parent_retarget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    parent = tmp_path / "artifacts"
    parent.mkdir()
    target = parent / "state.json"
    target.write_bytes(b"old")
    moved = tmp_path / "original-parent"
    from triage import storage
    from triage.canonical import digest_bytes

    original_observe = storage._observe_at

    def retarget_after_capture(parent_descriptor, name, path):
        result = original_observe(parent_descriptor, name, path)
        parent.rename(moved)
        parent.mkdir()
        temporary = next(moved.glob(".state.json.*.tmp"))
        (parent / temporary.name).write_bytes(b"unrelated replacement-directory file")
        return result

    monkeypatch.setattr(storage, "_observe_at", retarget_after_capture)
    with pytest.raises(TriageError, match="ancestor chain retargeted"):
        atomic_replace(target, b"new", expected_digest=digest_bytes(b"old"))
    assert (moved / "state.json").read_bytes() == b"old"
    replacement_files = list(parent.iterdir())
    assert len(replacement_files) == 1
    assert replacement_files[0].read_bytes() == b"unrelated replacement-directory file"


def test_atomic_replace_revalidates_the_complete_ancestor_chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ancestor = tmp_path / "outer"
    parent = ancestor / "artifacts"
    parent.mkdir(parents=True)
    target = parent / "state.json"
    target.write_bytes(b"old")
    moved = tmp_path / "original-outer"
    from triage import storage
    from triage.canonical import digest_bytes

    original_revalidate = storage._revalidate_parent_chain
    changed = False

    def retarget_ancestor(descriptors, identities, components):
        nonlocal changed
        if not changed:
            changed = True
            ancestor.rename(moved)
            parent.mkdir(parents=True)
            (parent / "state.json").write_bytes(b"unrelated")
        return original_revalidate(descriptors, identities, components)

    monkeypatch.setattr(storage, "_revalidate_parent_chain", retarget_ancestor)
    with pytest.raises(TriageError, match="ancestor chain retargeted"):
        atomic_replace(target, b"new", expected_digest=digest_bytes(b"old"))
    assert (moved / "artifacts/state.json").read_bytes() == b"old"
    assert (parent / "state.json").read_bytes() == b"unrelated"


def test_quarantine_refuses_to_unlink_a_replaced_source_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "gate.lock"
    target = tmp_path / "gate.lock.quarantine"
    approved_raw = b"approved gate"
    source.write_bytes(approved_raw)
    approved, _ = observe(source, allow_links=True)
    from triage import storage

    original_observe_at = storage._observe_at
    swapped = False

    def swap_after_target_readback(parent_descriptor, name, display_path, **kwargs):
        nonlocal swapped
        result = original_observe_at(parent_descriptor, name, display_path, **kwargs)
        if display_path == target and result[1] == approved_raw and not swapped:
            swapped = True
            source.unlink()
            source.write_bytes(b"unrelated replacement")
        return result

    monkeypatch.setattr(storage, "_observe_at", swap_after_target_readback)
    with pytest.raises(TriageError, match="quarantine publication identity mismatch"):
        quarantine_inode(source, target, approved, approved_raw)
    assert source.read_bytes() == b"unrelated replacement"
    assert target.read_bytes() == approved_raw


def test_preflight_reads_the_named_checkout_despite_an_inherited_git_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before, an inherited `GIT_DIR` naming another repository answered `ls-files`
    for it, and a tracked target read as untracked."""
    clean = isolated_git_env()
    repo = tmp_path / "repo"
    other = tmp_path / "other"
    for root in (repo, other):
        root.mkdir()
        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, capture_output=True, env=clean)
    tracked = repo / "tracked-report.md"
    tracked.write_text("tracked", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "tracked-report.md"], check=True, env=clean)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    with pytest.raises(TriageError, match="tracked by the repository"):
        preflight_artifacts([tracked], controls=[], repo=repo)


def test_preflight_refuses_a_target_git_cannot_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from subprocess_runner import CommandTimedOut
    from triage import storage

    seen = {}

    def timed_out(argv, *, cwd, timeout, **_kwargs):
        seen["timeout"] = timeout
        raise CommandTimedOut("git ls-files timed out after 30s")

    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(storage, "run_result", timed_out)
    with pytest.raises(TriageError, match=r"could not check whether the artifact target is tracked: git ls-files timed out") as caught:
        preflight_artifacts([repo / "report.md"], controls=[], repo=repo)
    assert caught.value.outcome == "hard-stop"
    assert seen == {"timeout": storage.GIT_TIMEOUT}


def test_preflight_refuses_a_target_when_git_reports_a_corrupt_index(tmp_path: Path) -> None:
    """`ls-files` exits 128 on a corrupt index. That is not "not tracked": before, a
    tracked target passed the guard this way."""
    clean = isolated_git_env()
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, capture_output=True, env=clean)
    tracked = repo / "tracked-report.md"
    tracked.write_text("tracked", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "tracked-report.md"], check=True, env=clean)
    index = repo / ".git" / "index"
    index.write_bytes(index.read_bytes()[:20])
    with pytest.raises(TriageError, match=r"could not check whether the artifact target is tracked: git ls-files exited 128") as caught:
        preflight_artifacts([tracked], controls=[], repo=repo)
    assert caught.value.outcome == "hard-stop"


@pytest.mark.parametrize("code", [-9, 2])
def test_preflight_refuses_a_target_on_any_exit_but_zero_or_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    from subprocess_runner import Completed
    from triage import storage

    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(storage, "run_result", lambda *a, **k: Completed(code, "", "boom"))
    with pytest.raises(TriageError, match=rf"git ls-files exited {code}: boom$"):
        preflight_artifacts([repo / "report.md"], controls=[], repo=repo)


def test_preflight_passes_a_target_git_reports_untracked(tmp_path: Path) -> None:
    clean = isolated_git_env()
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, capture_output=True, env=clean)
    preflight_artifacts([repo / "untracked-report.md"], controls=[], repo=repo)
