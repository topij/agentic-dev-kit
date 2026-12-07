from __future__ import annotations

import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _repo_layout import engine_dir  # noqa: E402
from conftest import HostileGit, isolated_git_env  # noqa: E402

ENGINE_DIR = engine_dir(Path(__file__))
sys.path.insert(0, str(ENGINE_DIR / "lib"))

from triage.canonical import digest, dumps, loads_exact  # noqa: E402
from triage.gate import acquire  # noqa: E402
from triage.model import Paths, Settings, TriageError, repository_identity, state_base  # noqa: E402
from triage.recovery import (  # noqa: E402
    MERGED_SWEEP_ACTION,
    capture_state_present,
    gate_only_plan,
    prepare_gate_only,
    prepare_state_action,
    resume_gate_only,
    resume_state_action,
    state_action_plan,
)
from triage.storage import ArtifactStore, observe  # noqa: E402

pytestmark = pytest.mark.usefixtures("isolate_git")


def settings(tmp_path: Path) -> Settings:
    if not (tmp_path / ".git").exists():
        subprocess.run(["git", "-C", str(tmp_path), "init", "-b", "main"], check=True, capture_output=True, env=isolated_git_env())
        subprocess.run(
            ["git", "-C", str(tmp_path), "remote", "add", "origin", "https://github.com/example/recovery.git"],
            check=True, env=isolated_git_env(),
        )
    paths = Paths(tmp_path, tmp_path / "inbox", tmp_path / "archive", tmp_path / "scripts", "state/triage/state_{mode}.json", "state/triage/gate_{mode}.lock", "state/triage/recovery_{mode}_{gate_digest}.json", "state/triage/frozen_{mode}_{date}_{session}.json", tmp_path / "reports", "reports/triage_{mode}_{date}_{session}.md")
    return Settings({}, "0" * 64, paths, "main", "chore/triage-{date}", "default", tmp_path / "draft", tmp_path / "finalize", "engine-backed", "subject", {}, {})


CHILD = r'''
import os, sys, time
from pathlib import Path
from triage.gate import acquire
from triage.model import Paths, Settings
from triage.storage import ArtifactStore, exclusive_create
root=Path(sys.argv[1]); mode=sys.argv[2]; artifact=sys.argv[3]; alias=sys.argv[4]=='alias'
paths=Paths(root,root/'inbox',root/'archive',root/'scripts','state/triage/state_{mode}.json','state/triage/gate_{mode}.lock','state/triage/recovery_{mode}_{gate_digest}.json','state/triage/frozen_{mode}_{date}_{session}.json',root/'reports','reports/triage_{mode}_{date}_{session}.md')
settings=Settings({},'0'*64,paths,'main','chore/triage-{date}','default',root/'draft',root/'finalize','engine-backed','subject',{}, {})
store=ArtifactStore(settings,mode)
lease=acquire(store,repository_identity={'root':str(root),'remote':'https://github.com/example/recovery.git'},config_fingerprint='0'*64,run_identity=None)
if artifact != 'absent': exclusive_create(store.state_path, bytes.fromhex(artifact))
if alias: os.link(store.gate_path, store.gate_path.parent / ('.'+store.gate_path.name+'.'+lease.owner_token+'.tmp'))
print('ready',flush=True)
time.sleep(300)
'''


def dead_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, mode: str, artifact: bytes | None, alias: bool = False) -> tuple[ArtifactStore, subprocess.Popen[str]]:
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    store = ArtifactStore(settings(tmp_path), mode)
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ENGINE_DIR / "lib")
    process = subprocess.Popen(
        [sys.executable, "-c", CHILD, str(tmp_path), mode, artifact.hex() if artifact is not None else "absent", "alias" if alias else "plain"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "ready"
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=10)
    return store, process


def approval(core_digest: str) -> dict[str, str]:
    return {"decision": "approve", "source": "current-session", "approver_identity": "operator", "core_digest": core_digest}


def unknown_phase_state(tmp_path: Path, *, attempts: list | None = None) -> bytes:
    identity = {
        "repository_identity": {"root": str(tmp_path), "remote": "https://github.com/example/recovery.git"},
        "friction_log": "inbox",
        "protected_branch_head": "1" * 40,
        "mode": "test",
        "session": "recovery-session",
        "config_fingerprint": "0" * 64,
    }
    binding = {"gate_path": "gate", "owner_token": "owner", "owner_run_identity": None, "gate_claim_core_digest": "2" * 64}
    state = state_base(identity, binding, {}, "3" * 64, {}, "engine-backed")
    state["phase"] = "unknown"
    state["attempts"] = attempts or []
    return dumps(state)


def test_gate_only_recovery_preserves_same_inode_names_and_finishes_held(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, _ = dead_owner(tmp_path, monkeypatch, mode="live", artifact=None, alias=True)
    plan = gate_only_plan(store, settings(tmp_path))
    envelope = prepare_gate_only(store, settings(tmp_path), approval=approval(plan["prepared_core_digest"]), operator="operator")
    receipt = resume_gate_only(store, settings(tmp_path), envelope)
    assert receipt["kind"] == "gate-only-operator-held"
    assert not store.gate_path.exists()
    assert len(receipt["quarantine_observations"]) == 2
    assert {item["links"] for item in receipt["quarantine_observations"]} == {2}
    assert observe(store.state_path)[1] == dumps(receipt)


@pytest.mark.parametrize("mutation", ["malformed", "digest-mismatch", "foreign"])
def test_gate_only_prepared_bundle_refuses_before_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    store, _ = dead_owner(tmp_path, monkeypatch, mode="live", artifact=None)
    configured = settings(tmp_path)
    plan = gate_only_plan(store, configured)
    envelope = prepare_gate_only(
        store,
        configured,
        approval=approval(plan["prepared_core_digest"]),
        operator="operator",
    )
    candidate: object = deepcopy(envelope)
    if mutation == "malformed":
        candidate = []
    elif mutation == "digest-mismatch":
        candidate["intended_intent"]["old_gate_digest"] = "f" * 64
    else:
        foreign = {"root": "/foreign", "remote": "https://example.invalid/foreign"}
        candidate["prepared_core"]["repository_identity"] = foreign
        candidate["prepared_core_digest"] = digest(candidate["prepared_core"])
        candidate["intended_intent"]["repository_identity"] = foreign
        candidate["intended_intent"]["prepared_core_digest"] = candidate["prepared_core_digest"]
        candidate["intended_intent_digest"] = digest(candidate["intended_intent"])
    gate_before = store.gate_path.read_bytes()
    bundle_before = store.recovery_path(plan["prepared_core"]["old_gate_digest"]).read_bytes()
    with pytest.raises(TriageError):
        resume_gate_only(store, configured, candidate)
    assert store.gate_path.read_bytes() == gate_before
    assert store.recovery_path(plan["prepared_core"]["old_gate_digest"]).read_bytes() == bundle_before
    assert not store.state_path.exists()


def test_invalid_state_recovery_requires_action_bound_approval_and_restarts_by_cutpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    invalid = unknown_phase_state(tmp_path)
    store, _ = dead_owner(tmp_path, monkeypatch, mode="test", artifact=invalid)
    capture = capture_state_present(store, settings(tmp_path))
    plan = state_action_plan(store, settings(tmp_path), capture)
    prepared = prepare_state_action(store, settings(tmp_path), capture, approval=approval(plan["action_core_digest"]), operator="operator")
    receipt = resume_state_action(store, prepared)
    assert receipt["kind"] == "test-recovered-safe-to-restart"
    assert observe(Path(receipt["quarantine_path"]))[1] == invalid
    assert observe(store.state_path)[1] == dumps(receipt)
    assert resume_state_action(store, prepared) == receipt


def test_state_with_unproven_attempts_becomes_terminal_held(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    invalid = unknown_phase_state(tmp_path, attempts=[{"status": "attempting"}])
    store, _ = dead_owner(tmp_path, monkeypatch, mode="test", artifact=invalid)
    capture = capture_state_present(store, settings(tmp_path))
    plan = state_action_plan(store, settings(tmp_path), capture)
    assert plan["held"]["kind"] == "state-present-held"


def test_malformed_base_with_empty_evidence_is_held(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    malformed = dumps({"kind": "unknown", "attempts": [], "verified_tracker_identifiers": [], "repository_evidence": [], "pull_request_evidence": []})
    store, _ = dead_owner(tmp_path, monkeypatch, mode="test", artifact=malformed)
    capture = capture_state_present(store, settings(tmp_path))
    assert state_action_plan(store, settings(tmp_path), capture)["held"]["kind"] == "state-present-held"


def test_gate_capture_rejects_unaccounted_hardlink_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, _ = dead_owner(tmp_path, monkeypatch, mode="live", artifact=None)
    os.link(store.gate_path, store.gate_path.parent / "unexpected-alias")
    with pytest.raises(Exception, match="unexpected same-inode"):
        gate_only_plan(store, settings(tmp_path))


def test_gate_capture_rejects_top_level_owner_mismatch_before_death_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, _ = dead_owner(tmp_path, monkeypatch, mode="live", artifact=None)
    record = loads_exact(store.gate_path.read_bytes())
    record["process_id"] = 99999999
    store.gate_path.write_bytes(dumps(record))
    with pytest.raises(Exception, match="core binding mismatch"):
        gate_only_plan(store, settings(tmp_path))


def test_gate_capture_rejects_foreign_repository_even_with_self_consistent_core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, _ = dead_owner(tmp_path, monkeypatch, mode="live", artifact=None)
    record = loads_exact(store.gate_path.read_bytes())
    record["gate_claim_core"]["repository_identity"] = {"root": "/foreign", "remote": "https://example.invalid/foreign"}
    record["repository_identity"] = record["gate_claim_core"]["repository_identity"]
    record["gate_claim_core_digest"] = digest(record["gate_claim_core"])
    store.gate_path.write_bytes(dumps(record))
    with pytest.raises(Exception, match="repository identity is foreign"):
        gate_only_plan(store, settings(tmp_path))


@pytest.mark.parametrize("observed_start", [None, "ps-lstart:different-owner"])
def test_gate_only_recovery_refuses_uncertain_live_owner_without_persisted_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    observed_start: str | None,
) -> None:
    configured = settings(tmp_path)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    store = ArtifactStore(configured, "live")
    lease = acquire(
        store,
        repository_identity=repository_identity(configured),
        config_fingerprint=configured.fingerprint,
        run_identity=None,
    )
    before = {
        path.relative_to(state_root): path.read_bytes()
        for path in state_root.rglob("*")
        if path.is_file()
    }
    monkeypatch.setattr("triage.gate._process_start", lambda _pid: observed_start)
    with pytest.raises(TriageError, match="owner is active or uncertain"):
        gate_only_plan(store, configured)
    after = {
        path.relative_to(state_root): path.read_bytes()
        for path in state_root.rglob("*")
        if path.is_file()
    }
    assert after == before
    lease.release()


def _plain_git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd, env=isolated_git_env(), check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.mark.parametrize("helper", ["settings", "_plain_git"])
def test_fixture_git_ignores_a_hostile_caller_environment(hostile_git: HostileGit, tmp_path: Path, helper: str) -> None:
    """#1394, #1557: `settings` and `_plain_git` (through `_repo_with_a_sweep`)
    run Git on the fixture alone (`conftest.hostile_git`)."""
    root = tmp_path / helper

    def make() -> Path:
        if helper == "settings":
            root.mkdir()
            settings(root)
        else:
            _repo_with_a_sweep(root)
        return root

    hostile_git.build(make)


def _repo_with_a_sweep(root: Path) -> tuple[str, str]:
    """A repository whose `origin/main` holds one commit moving BLOCK-A to the archive."""
    root.mkdir(parents=True)
    _plain_git(root, "init", "-q", "-b", "main")
    (root / "friction.md").write_text("BLOCK-A\n", encoding="utf-8")
    (root / "archive.md").write_text("", encoding="utf-8")
    _plain_git(root, "add", "-A")
    _plain_git(root, "commit", "-qm", "seed")
    since = _plain_git(root, "rev-parse", "HEAD")
    (root / "friction.md").write_text("", encoding="utf-8")
    (root / "archive.md").write_text("BLOCK-A\n", encoding="utf-8")
    _plain_git(root, "commit", "-qam", "sweep")
    sweep = _plain_git(root, "rev-parse", "HEAD")
    _plain_git(root, "update-ref", "refs/remotes/origin/main", sweep)
    return since, sweep


@pytest.mark.parametrize("variable", [None, "GIT_DIR", "GIT_COMMON_DIR"])
def test_the_sweep_commit_is_found_in_the_named_repository_whatever_git_inherits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str | None
) -> None:
    """Every Git read in `_find_sweep_commit` drops inherited `GIT_*` variables.

    Before, an inherited `GIT_DIR` sent them to another repository, where the
    run's commits do not exist, and the sweep was never found.
    """
    from types import SimpleNamespace

    from triage import recovery

    repo = tmp_path / "repo"
    since, sweep = _repo_with_a_sweep(repo)
    other = tmp_path / "other"
    other.mkdir()
    _plain_git(other, "init", "-q")
    if variable:
        monkeypatch.setenv(variable, str(other / ".git"))
    settings = SimpleNamespace(
        paths=SimpleNamespace(repo=repo, friction_log=repo / "friction.md", archive=repo / "archive.md"),
        protected_branch="main",
    )
    parsed = {
        "run_identity": {"protected_branch_head": since},
        "frozen_snapshot": {"content": {"blocks": [{"candidate_id": "a", "source_block": "BLOCK-A\n"}]}},
        "decisions": [{"candidate_id": "a", "decision": "archive"}],
    }
    assert recovery._find_sweep_commit(settings, parsed) == sweep
    assert recovery._sweep_landed(settings, parsed, sweep) == "refs/remotes/origin/main"


def test_a_rev_list_that_cannot_answer_finds_no_sweep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A timed-out or failed `rev-list` through the shared runner leaves the state held."""
    from types import SimpleNamespace

    from subprocess_runner import CommandTimedOut
    from triage import recovery

    repo = tmp_path / "repo"
    since, _ = _repo_with_a_sweep(repo)

    def timed_out(*_args, **_kwargs):
        raise CommandTimedOut("git rev-list timed out after 30s")

    monkeypatch.setattr(recovery, "run_stdout", timed_out)
    settings = SimpleNamespace(
        paths=SimpleNamespace(repo=repo, friction_log=repo / "friction.md", archive=repo / "archive.md"),
        protected_branch="main",
    )
    parsed = {
        "run_identity": {"protected_branch_head": since},
        "frozen_snapshot": {"content": {"blocks": [{"candidate_id": "a", "source_block": "BLOCK-A\n"}]}},
        "decisions": [{"candidate_id": "a", "decision": "archive"}],
    }
    assert recovery._find_sweep_commit(settings, parsed) is None


def test_git_output_reads_the_named_repository_despite_an_inherited_git_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from triage.model import git_output

    repo = tmp_path / "repo"
    _, sweep = _repo_with_a_sweep(repo)
    other = tmp_path / "other"
    other.mkdir()
    _plain_git(other, "init", "-q")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    assert git_output(repo, "rev-parse", "refs/remotes/origin/main") == sweep


def test_git_output_names_the_failed_command_and_its_stderr(tmp_path: Path) -> None:
    from triage.model import git_output

    repo = tmp_path / "repo"
    _repo_with_a_sweep(repo)
    with pytest.raises(TriageError, match=r"^git rev-parse --verify refs/remotes/origin/absent failed: .+"):
        git_output(repo, "rev-parse", "--verify", "refs/remotes/origin/absent")


@pytest.mark.parametrize("answer", ["no", "exit-128", "timeout", "cannot-start"])
def test_only_an_ancestor_exit_of_zero_answers_yes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    """`merge-base --is-ancestor`'s exit 1, any other exit, a timeout and a Git that
    cannot start all keep the state held."""
    from subprocess_runner import CommandTimedOut, CommandUnavailable, Completed
    from triage import recovery

    seen = {}

    def merge_base(argv, *, cwd, timeout, **_kwargs):
        seen["timeout"] = timeout
        if answer == "timeout":
            raise CommandTimedOut("git merge-base timed out after 30s")
        if answer == "cannot-start":
            raise CommandUnavailable("git could not run")
        return Completed({"no": 1, "exit-128": 128}[answer], "", "")

    monkeypatch.setattr(recovery, "run_result", merge_base)
    assert recovery._is_ancestor(str(tmp_path), "a" * 40, "refs/remotes/origin/main") is False
    assert seen == {"timeout": recovery.GIT_TIMEOUT}


def test_an_ancestor_exit_of_zero_answers_yes(tmp_path: Path) -> None:
    from triage import recovery

    repo = tmp_path / "repo"
    since, sweep = _repo_with_a_sweep(repo)
    assert recovery._is_ancestor(str(repo), since, "refs/remotes/origin/main") is True
    assert recovery._is_ancestor(str(repo), sweep, since) is False


@pytest.mark.parametrize("answer", ["timeout", "not-utf8"])
def test_a_show_git_cannot_give_as_text_reads_as_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    from types import SimpleNamespace

    from subprocess_runner import CommandTimedOut, Completed
    from triage import recovery

    seen = {}

    def show(argv, *, cwd, timeout, **_kwargs):
        seen["timeout"] = timeout
        if answer == "timeout":
            raise CommandTimedOut("git show timed out after 30s")
        return Completed(0, b"\xff\xfe", "")

    monkeypatch.setattr(recovery, "run_bytes", show)
    settings = SimpleNamespace(paths=SimpleNamespace(repo=tmp_path))
    assert recovery._git_show(settings, "HEAD", tmp_path / "friction.md") is None
    assert seen == {"timeout": recovery.GIT_TIMEOUT}


def test_the_sweep_commit_rev_list_is_bounded_by_git_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from triage import recovery

    repo = tmp_path / "repo"
    since, _ = _repo_with_a_sweep(repo)
    seen = {}

    def rev_list(argv, *, cwd, timeout, **_kwargs):
        seen["timeout"] = timeout
        return ""

    monkeypatch.setattr(recovery, "run_stdout", rev_list)
    settings = SimpleNamespace(
        paths=SimpleNamespace(repo=repo, friction_log=repo / "friction.md", archive=repo / "archive.md"),
        protected_branch="main",
    )
    parsed = {
        "run_identity": {"protected_branch_head": since},
        "frozen_snapshot": {"content": {"blocks": [{"candidate_id": "a", "source_block": "BLOCK-A\n"}]}},
        "decisions": [{"candidate_id": "a", "decision": "archive"}],
    }
    assert recovery._find_sweep_commit(settings, parsed) is None
    assert seen == {"timeout": recovery.GIT_TIMEOUT}
    assert recovery.GIT_TIMEOUT == 30


def test_git_output_is_bounded_by_git_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from triage import model

    seen = {}

    def recording(argv, *, cwd, timeout, **_kwargs):
        seen["timeout"] = timeout
        return "x\n"

    monkeypatch.setattr(model, "run_stdout", recording)
    assert model.git_output(tmp_path, "rev-parse", "HEAD") == "x"
    assert seen == {"timeout": model.GIT_TIMEOUT}


@pytest.mark.parametrize("failure", ["timeout", "cannot-start", "exit-128"])
def test_a_candidate_read_git_gives_no_answer_to_finds_no_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """Two commits qualify, so the search must hold. When a read of the first times
    out or Git cannot start, skipping it would leave the second as the only
    candidate; the search ends with None instead. A non-zero exit is how `git show`
    reports a path missing at a revision, so that candidate is skipped and the
    other is returned."""
    from types import SimpleNamespace

    from subprocess_runner import CommandTimedOut, CommandUnavailable, Completed
    from triage import recovery

    repo = tmp_path / "repo"
    since, first = _repo_with_a_sweep(repo)
    (repo / "friction.md").write_text("BLOCK-A\n", encoding="utf-8")
    _plain_git(repo, "commit", "-qam", "re-add")
    (repo / "friction.md").write_text("", encoding="utf-8")
    _plain_git(repo, "commit", "-qam", "second sweep")
    second = _plain_git(repo, "rev-parse", "HEAD")
    _plain_git(repo, "update-ref", "refs/remotes/origin/main", second)
    settings = SimpleNamespace(
        paths=SimpleNamespace(repo=repo, friction_log=repo / "friction.md", archive=repo / "archive.md"),
        protected_branch="main",
    )
    parsed = {
        "run_identity": {"protected_branch_head": since},
        "frozen_snapshot": {"content": {"blocks": [{"candidate_id": "a", "source_block": "BLOCK-A\n"}]}},
        "decisions": [{"candidate_id": "a", "decision": "archive"}],
    }
    assert recovery._find_sweep_commit(settings, parsed) is None
    real = recovery.run_bytes

    def show(argv, **kwargs):
        if argv[-1] == f"{first}:archive.md":
            if failure == "timeout":
                raise CommandTimedOut("git show timed out after 30s")
            if failure == "cannot-start":
                raise CommandUnavailable("git could not run")
            return Completed(128, b"", "fatal: path does not exist")
        return real(argv, **kwargs)

    monkeypatch.setattr(recovery, "run_bytes", show)
    expected = second if failure == "exit-128" else None
    assert recovery._find_sweep_commit(settings, parsed) == expected


@pytest.mark.parametrize("case", ["absent-at-head", "git-unanswered", "no-candidates"])
def test_the_restart_inbox_guard_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """#1539: a head whose friction log cannot be read refuses the restart, each with
    its own reason, and an inbox with no candidates asks Git nothing."""
    from triage import engine
    from triage.inbox import parse

    current = settings(tmp_path)
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit", "-q", "--allow-empty", "-m", "head"], check=True, env=env)
    head = subprocess.run(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], check=True, capture_output=True,
                          text=True, env=env).stdout.strip()
    identity = {"protected_branch_head": head}
    candidates = parse(b"# Log\n\n## 2026-01-02\n\n- **Block.** details.\n")
    assert candidates
    if case == "git-unanswered":
        def unanswered(*_args):
            raise engine._GitUnanswered("git timed out")
        monkeypatch.setattr(engine, "_git_bytes", unanswered)
    elif case == "no-candidates":
        def asked(*_args):
            raise AssertionError("no candidates must not read Git")
        monkeypatch.setattr(engine, "_git_bytes", asked)
        engine._require_candidates_on_protected_head(current, identity, [], "retire-terminal-invalid-state")
        return
    with pytest.raises(TriageError) as raised:
        engine._require_candidates_on_protected_head(current, identity, candidates, "retire-terminal-invalid-state")
    assert raised.value.outcome == "operator-held"
    expected = "absent at the protected branch head" if case == "absent-at-head" else "cannot read the friction log"
    assert expected in str(raised.value)


@pytest.mark.parametrize("case", ["span-intact", "span-changed", "local-only", "block-edited"])
def test_the_restart_inbox_guard_admits_only_blocks_the_head_holds_byte_for_byte(
    tmp_path: Path, case: str
) -> None:
    """#1539: the guard admits a block only when the head's inbox holds its bytes
    under the same heading, which is how the sweep later finds it (`sweep_groups`). A checkout behind
    the head by a block that leaves its own spans intact restarts; one whose last
    block the head appended after reads as changed, because a block's span runs to
    the next entry, and is refused, since the sweep would refuse it after filing."""
    from triage import engine
    from triage.inbox import parse, sweep_groups

    current = settings(tmp_path)
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    head_raw = b"# Log\n\n## 2026-01-03\n\n- **Newer.** later.\n\n## 2026-01-02\n\n- **A.** x\n\n- **C.** y\n"
    current.paths.friction_log.write_bytes(head_raw)
    subprocess.run(["git", "-C", str(tmp_path), "add", "inbox"], check=True, env=env)
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit", "-q", "-m", "head"], check=True, env=env)
    head = subprocess.run(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], check=True, capture_output=True,
                          text=True, env=env).stdout.strip()
    checkout = {
        # Behind by the newer section; both blocks keep their bytes.
        "span-intact": b"# Log\n\n## 2026-01-02\n\n- **A.** x\n\n- **C.** y\n",
        # Behind by C only, but A now ends at EOF where the head's A runs on to C.
        "span-changed": b"# Log\n\n## 2026-01-02\n\n- **A.** x\n",
        "local-only": head_raw + b"\n- **Local.** never merged.\n",
        "block-edited": head_raw.replace(b"- **C.** y", b"- **C.** y, edited"),
    }[case]
    candidates = parse(checkout)
    assert candidates
    swept = {candidates[0].candidate_id} if case in {"span-intact", "span-changed"} else {candidates[-1].candidate_id}
    if case == "span-intact":
        engine._require_candidates_on_protected_head(current, {"protected_branch_head": head}, candidates, MERGED_SWEEP_ACTION)
        sweep_groups(head_raw, candidates, swept)
        return
    with pytest.raises(TriageError) as raised:
        engine._require_candidates_on_protected_head(current, {"protected_branch_head": head}, candidates, MERGED_SWEEP_ACTION)
    assert raised.value.outcome == "operator-held"
    assert "byte for byte" in str(raised.value)
    with pytest.raises(TriageError, match="frozen source block changed"):
        sweep_groups(head_raw, candidates, swept)


def _commit_head_inbox(tmp_path: Path, raw: bytes):
    current = settings(tmp_path)
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    current.paths.friction_log.write_bytes(raw)
    subprocess.run(["git", "-C", str(tmp_path), "add", "inbox"], check=True, env=env)
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit", "-q", "-m", "head"], check=True, env=env)
    head = subprocess.run(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], check=True, capture_output=True,
                          text=True, env=env).stdout.strip()
    return current, {"protected_branch_head": head}


@pytest.mark.parametrize(
    "action", ["abandon-invalid-state", "retire-terminal-invalid-state", MERGED_SWEEP_ACTION]
)
def test_the_restart_inbox_guard_applies_only_to_a_receipt_whose_sweep_landed(
    tmp_path: Path, action: str
) -> None:
    """#1539: only `retire-terminal-invalid-state` and `retire-merged-sweep-state`
    rest on `_sweep_landed`. An `abandon-invalid-state` receipt filed and swept
    nothing, so a restart from it drafts an unpushed local block as any draft does;
    a sweep receipt refuses the same inbox."""
    from triage import engine
    from triage.inbox import parse

    head_raw = b"# Log\n\n## 2026-01-02\n\n- **A.** x\n"
    current, identity = _commit_head_inbox(tmp_path, head_raw)
    candidates = parse(head_raw + b"\n## 2099-01-01\n\n- **Local only.** never pushed.\n")
    if action == "abandon-invalid-state":
        engine._require_candidates_on_protected_head(current, identity, candidates, action)
        return
    with pytest.raises(TriageError) as raised:
        engine._require_candidates_on_protected_head(current, identity, candidates, action)
    assert raised.value.outcome == "operator-held"
    assert "byte for byte" in str(raised.value)


def test_the_restart_inbox_guard_refuses_a_block_the_head_holds_under_another_heading(tmp_path: Path) -> None:
    """#1539: the same bytes under another `## <date>` heading match by digest, but
    the sweep finds a block by its bytes and its heading, so the guard does too."""
    from triage import engine
    from triage.inbox import parse, sweep_groups

    head_raw = b"# Log\n\n## 2026-01-03\n\n- **A.** x\n"
    current, identity = _commit_head_inbox(tmp_path, head_raw)
    candidates = parse(b"# Log\n\n## 2026-01-02\n\n- **A.** x\n")
    assert candidates[0].digest == parse(head_raw)[0].digest
    with pytest.raises(TriageError) as raised:
        engine._require_candidates_on_protected_head(current, identity, candidates, MERGED_SWEEP_ACTION)
    assert raised.value.outcome == "operator-held"
    assert "byte for byte" in str(raised.value)
    with pytest.raises(TriageError, match="frozen source block changed"):
        sweep_groups(head_raw, candidates, {candidates[0].candidate_id})


def test_the_restart_inbox_guard_holds_a_head_inbox_that_does_not_parse(tmp_path: Path) -> None:
    """#1539: a head inbox `parse` refuses stops the restart operator-held, as an
    unreadable head does."""
    from triage import engine
    from triage.inbox import parse

    current, identity = _commit_head_inbox(tmp_path, b"# Log\n\n## 2026-01-02 \xff\n\n- **A.** x\n")
    candidates = parse(b"# Log\n\n## 2026-01-02\n\n- **A.** x\n")
    with pytest.raises(TriageError) as raised:
        engine._require_candidates_on_protected_head(current, identity, candidates, MERGED_SWEEP_ACTION)
    assert raised.value.outcome == "operator-held"
    assert "does not parse" in str(raised.value) and "not UTF-8" in str(raised.value)
