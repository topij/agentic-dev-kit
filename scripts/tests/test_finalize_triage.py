from __future__ import annotations

import os
import shutil
import subprocess
import sys
from copy import deepcopy
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _repo_layout import engine_dir, find_repo_root, triage_config_text  # noqa: E402
from conftest import HostileGit, isolated_git_env  # noqa: E402

ENGINE_DIR = engine_dir(Path(__file__))
REPO_ROOT = find_repo_root(ENGINE_DIR)
sys.path.insert(0, str(ENGINE_DIR / "lib"))

import merge_predicate  # noqa: E402
from triage import model as triage_model  # noqa: E402
from triage.approval import ApprovalContext  # noqa: E402
from triage.canonical import (  # noqa: E402
    decode_bytes,
    digest,
    digest_bytes,
    dumps,
    encode_bytes,
    loads_exact,
)
from triage.engine import (  # noqa: E402
    _branch_date,
    _frozen_candidates,
    _pr_result_fields,
    _sweep_cleanup,
    _sweep_cleanup_kept,
    _validate_commit_updates,
    _verify_forge_read_back,
    _worktree_conflicts_with_checkout,
    run,
)
from triage.finalize import render_sweep, sweep_ids  # noqa: E402
from triage.inbox import parse  # noqa: E402
from triage.model import (  # noqa: E402
    SWEEP_CLEANUP_ARTIFACTS,
    Paths,
    Settings,
    TriageError,
    canonical_state,
    load_settings,
    validate_sweep_cleanup,
)
from triage.providers import FakeForge, ProviderObservation  # noqa: E402
from triage.storage import ArtifactStore  # noqa: E402

pytestmark = pytest.mark.usefixtures("isolate_git")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=isolated_git_env()
    ).stdout.strip()


def repository(
    tmp_path: Path, *, prior_marker: bool = False, intro_section: bool = False, trailing_blank: bool = False
) -> Path:
    root = tmp_path / "repo"
    (root / "config").mkdir(parents=True)
    (root / "config/dev-model.yaml").write_text(triage_config_text(), encoding="utf-8")
    (root / "docs").mkdir()
    # `prior_marker` adds an earlier sweep's graduation marker, which a current
    # sweep moves to the archive and a pre-#187 one left in place. `intro_section`
    # puts first a dated section with an intro and one entry, so sweeping TRI-01
    # empties it: a current sweep archives the intro, a pre-#1018 one left it.
    # `trailing_blank` ends the inbox in a blank line, which a current sweep
    # trims and a pre-#1474 one left.
    (root / "docs/kit-friction-log.md").write_bytes(
        b"# Log\n\n"
        + ("## 2026-01-01 — Backlog migrated by triage session earlier\n\nEngine mode: `engine-backed`.\n\n".encode() if prior_marker else b"")
        + (b"## 2026-01-03\n\nAn intro the sweep carries.\n\n- **Emptied section.** exact bytes.\n\n" if intro_section else b"")
        + b"## 2026-01-02\n\n"
        b"- **Approved archive.** exact bytes. **Filed 2026-01-02 as #17.**\n\n"
        b"- **Window addition.** The prior Filed annotation is discussed; keep me.\n"
        + (b"\n" if trailing_blank else b"")
    )
    (root / "docs/kit-friction-log-archive.md").write_bytes(b"# Archive\n")
    (root / "scripts").mkdir()
    (root / "scripts/triage_friction_log.py").write_text("# engine\n", encoding="utf-8")
    (root / "scripts/finalize_triage.py").write_text("# engine\n", encoding="utf-8")
    git(root, "init", "-b", "main")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "config", "user.name", "Test")
    git(root, "add", ".")
    git(root, "commit", "-m", "fixture")
    git(root, "remote", "add", "origin", "https://github.com/topij/agentic-dev-kit.git")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    return root


def test_fixture_git_ignores_a_hostile_caller_environment(hostile_git: HostileGit, tmp_path: Path) -> None:
    """#1394: `repository`, through `git`, runs Git on the fixture alone,
    whatever the caller exported or configured (`conftest.hostile_git`)."""
    root = hostile_git.build(lambda: repository(tmp_path))
    assert root is not None
    assert Path(git(root, "rev-parse", "--show-toplevel")).resolve() == root.resolve()
    assert git(root, "log", "--format=%s") == "fixture"


def proposal_request(root: Path) -> tuple[dict, str]:
    candidates = parse((root / "docs/kit-friction-log.md").read_bytes())
    candidate = candidates[0]
    return ({
        "proposals": [
            {
                "candidate_id": item.candidate_id,
                "source_block_digest": item.digest,
                "title": item.title.rstrip("."),
                "body_without_marker": "exact bytes.",
                "project": "topij/agentic-dev-kit",
                "labels": ["maintenance"],
            }
            for item in candidates
        ],
    }, candidate.candidate_id)


def approval(state: dict, command: str) -> tuple[dict, ApprovalContext]:
    set_digest = digest(state["proposal_payload_digests"])
    request = {"approval": {"command": command, "proposal_set_digest": set_digest}}
    context = ApprovalContext("current-session", "operator", {
        "approver_identity": "operator",
        "text": command,
        "proposal_set_digest": set_digest,
        "payload_digests": state["proposal_payload_digests"],
    })
    return request, context


def verified(read_back: dict) -> ProviderObservation:
    return ProviderObservation("verified", {"synthetic": True}, read_back)


def finalize_branch(state: dict) -> str:
    """The branch `_advance_finalize` computes under the shipped default
    pattern, `chore/triage-{date}-{session}`: today's date bound to this run's
    own session prefix (#807)."""
    return f"chore/triage-{date.today().isoformat()}-{state['run_identity']['session'][:8]}"


def native_watch_receipt(url: str, head: str) -> dict:
    return {
        "converged": True, "mergeable": True, "done": True,
        "merge_blockers": [], "head": head, "url": url,
        "truncated_reads": [], "review_evidence": {"valid": True},
    }


def test_terminal_receipt_is_read_through_the_shared_merge_predicate() -> None:
    """`terminal_pr_watch_receipt` is `merge_predicate.readiness` for a head and
    a URL. Each field its own earlier copy required still refuses."""
    url, head = "https://example.test/acme/widgets/pull/8", "a" * 40
    terminal = triage_model.terminal_pr_watch_receipt
    receipt = native_watch_receipt(url, head)
    assert terminal(receipt, head=head, url=url) is True
    for change in (
        {"converged": False},
        {"mergeable": False},
        {"done": False},
        {"merge_blockers": ["pending review"]},
        {"truncated_reads": ["comments"]},
        {"review_evidence": {"valid": False}},
        {"review_evidence": None},
        {"head": "b" * 40},
        {"url": "https://example.test/acme/widgets/pull/9"},
    ):
        assert terminal({**receipt, **change}, head=head, url=url) is False, change
    assert terminal(None, head=head, url=url) is False
    # A receipt and an intent that both lack a head used to compare equal.
    headless = {key: value for key, value in receipt.items() if key != "head"}
    assert terminal(headless, head=None, url=url) is False  # type: ignore[arg-type]


def test_terminal_receipt_spells_no_field_check_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """The structural check for `triage/model.py`, by substitution rather than
    by searching its text for field names.

    With `readiness` replaced by one that accepts everything, an EMPTY receipt
    must be terminal: any report field the function still read for itself would
    refuse it. With one that refuses everything, a complete receipt must not be
    terminal: a function that had kept its own checks and ignored the module
    would accept it. The identity it was handed is also checked, so a call that
    dropped `head` or `url` fails here."""
    url, head = "https://example.test/acme/widgets/pull/8", "a" * 40
    seen: list[dict] = []

    def accept(report: object, **identity: object) -> tuple[str, str]:
        seen.append(identity)
        return merge_predicate.READY, ""

    monkeypatch.setattr(merge_predicate, "readiness", accept)
    assert triage_model.terminal_pr_watch_receipt({}, head=head, url=url) is True
    assert seen == [{"head": head, "url": url}]

    monkeypatch.setattr(
        merge_predicate, "readiness", lambda report, **identity: ("not-mergeable", "")
    )
    receipt = native_watch_receipt(url, head)
    assert triage_model.terminal_pr_watch_receipt(receipt, head=head, url=url) is False


def test_sweep_set_is_union_of_verified_filed_and_explicit_archive_decisions() -> None:
    state = {
        "decisions": [
            {"candidate_id": "TRI-01", "decision": "file"},
            {"candidate_id": "TRI-02", "decision": "archive"},
            {"candidate_id": "TRI-03", "decision": "park"},
        ],
        "operations": [
            {"candidate_id": "TRI-01", "decision": "file", "status": "verified"},
        ],
    }
    assert sweep_ids(state) == {"TRI-01", "TRI-02"}


@pytest.mark.parametrize(
    "operations",
    [
        [],
        [
            {"candidate_id": "TRI-01", "decision": "file", "status": "verified"},
            {"candidate_id": "TRI-02", "decision": "file", "status": "ambiguous"},
        ],
        [{"candidate_id": "TRI-01", "decision": "file", "status": "verified"}],
    ],
    ids=["unattempted", "ambiguous", "one-of-two-verified"],
)
def test_sweep_set_refuses_a_filed_decision_without_a_verified_operation(operations) -> None:
    """No inbox entry leaves the inbox for a filing that was not read back (#919).

    The test above covers the accounted batch only. Sweeping a filed entry whose
    tracker write is unverified would archive it with no ticket behind it, which is
    the partial-batch loss `runtime-parity.md`'s *Triage integrations* row says the
    accounted sweep set prevents.
    """
    state = {
        "decisions": [
            {"candidate_id": "TRI-01", "decision": "file"},
            {"candidate_id": "TRI-02", "decision": "file"},
            {"candidate_id": "TRI-03", "decision": "archive"},
        ],
        "operations": operations,
    }
    with pytest.raises(TriageError, match="not authoritatively accounted") as raised:
        sweep_ids(state)
    assert raised.value.outcome == "operator-held"


def test_fabricated_verified_watch_receipt_is_rejected_at_engine_boundary() -> None:
    head = "a" * 40
    url = "https://github.com/owner/repo/pull/17"
    intent = {"pr": url, "base_branch": "main", "head": head}
    read_back = {
        "url": url, "baseRefName": "main", "headRefOid": head,
        "reviewed_head": head, "receipt": {"status": "ready"},
    }
    with pytest.raises(TriageError, match="authoritative read-back"):
        _verify_forge_read_back("pr-watch", intent, read_back)


@pytest.mark.evidence
def test_archive_only_finalize_retains_exact_new_block_and_waits_for_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = repository(tmp_path)
    config = root / "config/dev-model.yaml"
    before = config.read_text(encoding="utf-8")
    changed = before.replace('project_name: "topij/agentic-dev-kit"', 'project_name: "central/triage-tracker"')
    assert changed != before, "tracker destination fault injection did not land"
    config.write_text(changed, encoding="utf-8")
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    draft_request, candidate_id = proposal_request(root)
    assert run("new", context="interactive", request=draft_request, start=root)["outcome"] == "operator-held"
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    presented = loads_exact(state_path.read_bytes())
    request, context = approval(presented, f"archive {candidate_id}")

    worktree = tmp_path / "isolated-finalize"
    shutil.copytree(root, worktree)
    branch = finalize_branch(presented)
    base = git(root, "rev-parse", "HEAD")
    tree = "1" * 40
    commit = "2" * 40
    pr_url = "https://github.com/topij/agentic-dev-kit/pull/999"
    paths = ["docs/kit-friction-log-archive.md", "docs/kit-friction-log.md"]
    forge = FakeForge([
        verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "head": base, "tree": "0" * 40}),
        verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "commit": commit, "tree": tree, "subject": "docs(triage): graduate friction-log entries", "paths": paths}),
        verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "remote_head": commit, "tree": tree}),
        verified({"url": pr_url, "baseRefName": "main", "headRefName": branch, "headRefOid": commit, "isDraft": False, "files": paths}),
        verified({"url": pr_url, "baseRefName": "main", "headRefName": branch, "headRefOid": commit, "isDraft": False, "files": paths, "reviewed_head": commit, "receipt": native_watch_receipt(pr_url, commit)}),
    ])
    result = run(
        "resume",
        context="interactive",
        request={**request, "finalize": True, "worktree": str(worktree)},
        start=root,
        approval_context=context,
        forge=forge,
    )
    assert result["outcome"] == "operator-held"
    assert result["pull_request_url"] == pr_url
    assert result["observed_pr_head"] == commit
    assert result["reviewed_head"] == commit
    report = Path(result["report"]).read_text(encoding="utf-8")
    assert f"Pull request: `{pr_url}`" in report
    assert f"Observed PR head: `{commit}`" in report
    assert f"Reviewed head: `{commit}`" in report
    state = loads_exact(state_path.read_bytes())
    assert state["phase"] == "archive-sweep"
    assert [operation["kind"] for operation in state["finalization_operations"]] == [
        "branch-create", "commit", "push", "pull-request", "pr-watch"
    ]
    branch_intent = next(call[1] for call in forge.calls if call[0] == "branch-create")
    assert branch_intent["repository"] == "topij/agentic-dev-kit"
    assert b"- **Approved archive.**" not in (worktree / "docs/kit-friction-log.md").read_bytes()
    assert b"Window addition" in (worktree / "docs/kit-friction-log.md").read_bytes()
    assert b"- **Approved archive.**" in (worktree / "docs/kit-friction-log-archive.md").read_bytes()
    assert b"Filed 2026-01-02 as #17" in (
        worktree / "docs/kit-friction-log-archive.md"
    ).read_bytes()

    scalar_operation = {**state, "finalization_operations": [17]}
    with pytest.raises(TriageError, match="finalization operation order mismatch"):
        canonical_state(dumps(scalar_operation), settings=load_settings(root), mode="live")

    tampered_receipt = deepcopy(state)
    review_operation = deepcopy(tampered_receipt["finalization_operations"][-1])
    changed_read_back = {
        **review_operation["read_back"],
        "receipt": {
            **review_operation["read_back"]["receipt"],
            "head": "f" * 40,
        },
    }
    review_operation["read_back"] = changed_read_back
    review_operation["attempts"][-1] = {
        **review_operation["attempts"][-1], "read_back": changed_read_back,
    }
    tampered_receipt["finalization_operations"][-1] = review_operation
    tampered_receipt["pull_request_evidence"][-1] = review_operation
    with pytest.raises(TriageError, match="verified finalization read-back mismatch"):
        canonical_state(dumps(tampered_receipt), settings=load_settings(root), mode="live")

    swapped_predecessor = deepcopy(state)
    commit_operation = deepcopy(swapped_predecessor["finalization_operations"][1])
    changed_intent = {**commit_operation["intent"], "base": "f" * 40}
    changed_read_back = {**commit_operation["read_back"], "base": "f" * 40}
    changed_attempts = []
    for attempt in commit_operation["attempts"]:
        changed_attempts.append({
            **attempt,
            "intent": changed_intent,
            "intent_digest": digest(changed_intent),
            "read_back": changed_read_back if attempt["read_back"] is not None else None,
        })
    commit_operation = {
        **commit_operation,
        "intent": changed_intent,
        "intent_digest": digest(changed_intent),
        "read_back": changed_read_back,
        "attempts": changed_attempts,
    }
    swapped_predecessor["finalization_operations"][1] = commit_operation
    swapped_predecessor["repository_evidence"] = swapped_predecessor["finalization_operations"][:3]
    with pytest.raises(TriageError, match="predecessor binding mismatch"):
        canonical_state(dumps(swapped_predecessor), settings=load_settings(root), mode="live")

    retained_intent = deepcopy(state["finalization_operations"][-1]["intent"])
    pending_attempt = {
        "kind": "pr-watch",
        "intent": retained_intent,
        "intent_digest": digest(retained_intent),
        "status": "unsettled",
        "response": {"poll": "pending"},
        "read_back": {
            "url": pr_url,
            "baseRefName": "main",
            "headRefOid": commit,
        },
    }
    pending_operation = {
        **pending_attempt,
        "attempts": [*state["finalization_operations"][-1]["attempts"], pending_attempt],
    }
    pending = {
        **state,
        "phase": "forge-finalize",
        "finalization_operations": [*state["finalization_operations"][:-1], pending_operation],
        "pull_request_evidence": [
            operation for operation in state["pull_request_evidence"]
            if operation["kind"] != "pr-watch"
        ],
    }
    pending.pop("archive_sweep")
    state_path.write_bytes(dumps(pending))
    # #1017: a continuation without `finalize: true` advances nothing, and its
    # resume_action names the flag rather than a bare "resume".
    flagless_forge = FakeForge([])
    flagless = run("resume", context="interactive", request={}, start=root, forge=flagless_forge)
    assert (flagless["outcome"], flagless["detail"]) == ("operator-held", "active session resumed")
    assert flagless["resume_action"] == 'resume with {"finalize": true}'
    assert flagless_forge.calls == []
    assert loads_exact(state_path.read_bytes())["finalization_operations"] == pending["finalization_operations"]
    retried_forge = FakeForge([verified({
        "url": pr_url,
        "baseRefName": "main",
        "headRefName": branch,
        "headRefOid": commit,
        "isDraft": False,
        "files": paths,
        "reviewed_head": commit,
        "receipt": native_watch_receipt(pr_url, commit),
    })])
    retried = run(
        "resume", context="interactive", request={"finalize": True},
        start=root, forge=retried_forge,
    )
    assert retried["outcome"] == "operator-held"
    assert loads_exact(state_path.read_bytes())["phase"] == "archive-sweep"
    retry_call = next(call for call in retried_forge.calls if call[0] == "pr-watch")
    assert retry_call[1] == retained_intent

    pending_merge = FakeForge([ProviderObservation("unsettled", {"poll": "unmerged"}, {
        "url": pr_url,
        "baseRefName": "main",
        "headRefOid": commit,
        "merged": False,
    })])
    pending_result = run(
        "resume", context="interactive", request={"finalize": True},
        start=root, forge=pending_merge,
    )
    assert pending_result["outcome"] == "operator-held"
    pending_state = loads_exact(state_path.read_bytes())
    assert pending_state["finalization_operations"][-1]["status"] == "unsettled"
    retained_merge_intent = pending_state["finalization_operations"][-1]["intent"]

    merge = FakeForge([verified({
        "url": pr_url,
        "baseRefName": "main",
        "headRefName": branch,
        "headRefOid": commit,
        "merged": True,
    })])
    completed = run("resume", context="interactive", request={"finalize": True}, start=root, forge=merge)
    assert completed["outcome"] == "degraded-success"
    merge_call = next(call for call in merge.calls if call[0] == "merge-read-back")
    assert merge_call[1] == retained_merge_intent
    assert completed["pull_request_url"] == pr_url
    assert completed["observed_pr_head"] == commit
    assert completed["reviewed_head"] == commit
    assert completed["report"] == pending_state["proposal_payloads"][0]["report_binding"]["path"]
    terminal = loads_exact(state_path.read_bytes())
    assert terminal["phase"] == "completed"
    assert terminal["completion"]["route"] == "archive-sweep"
    assert terminal["finalization_operations"][-1]["kind"] == "merge-read-back"

    changed_summary = deepcopy(terminal)
    changed_summary["archive_sweep"] = {
        **changed_summary["archive_sweep"], "pr": "https://github.com/topij/agentic-dev-kit/pull/foreign",
    }
    changed_summary["completion"]["receipt_core"] = {
        **changed_summary["completion"]["receipt_core"],
        "archive_sweep": changed_summary["archive_sweep"],
    }
    changed_summary["completion"]["completed_receipt_digest"] = digest(
        changed_summary["completion"]["receipt_core"]
    )
    with pytest.raises(TriageError, match="archive summary does not derive"):
        canonical_state(dumps(changed_summary), settings=load_settings(root), mode="live")

    shortened = deepcopy(terminal)
    shortened["finalization_operations"] = shortened["finalization_operations"][:-1]
    shortened["pull_request_evidence"] = shortened["pull_request_evidence"][:-1]
    shortened["completion"]["receipt_core"] = {
        **shortened["completion"]["receipt_core"],
        "finalization_operations": shortened["finalization_operations"],
        "merge_read_back": None,
    }
    shortened["completion"]["completed_receipt_digest"] = digest(
        shortened["completion"]["receipt_core"]
    )
    with pytest.raises(TriageError, match="verified finalization chain"):
        canonical_state(dumps(shortened), settings=load_settings(root), mode="live")


@pytest.mark.evidence
def test_commit_authority_failure_leaves_clean_worktree_and_fresh_retry_can_continue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = repository(tmp_path)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    draft_request, candidate_id = proposal_request(root)
    run("new", context="interactive", request=draft_request, start=root)
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    presented = loads_exact(state_path.read_bytes())
    approved, context = approval(presented, f"archive {candidate_id}")
    worktree = tmp_path / "isolated-finalize"
    shutil.copytree(root, worktree)
    shutil.rmtree(worktree / "reports")
    inbox_before = (worktree / "docs/kit-friction-log.md").read_bytes()
    archive_before = (worktree / "docs/kit-friction-log-archive.md").read_bytes()
    base = git(root, "rev-parse", "HEAD")
    branch = finalize_branch(presented)

    class FailingCommitAuthority(FakeForge):
        def authority(self, action, request):
            if action == "worktree-clean":
                return {"clean": True}
            if action == "commit":
                raise TriageError("synthetic staged-tree authority outage", outcome="operator-held")
            return super().authority(action, request)

    first_forge = FailingCommitAuthority([verified({
        "repository": "topij/agentic-dev-kit",
        "base": base,
        "branch": branch,
        "worktree": str(worktree),
        "head": base,
        "tree": "0" * 40,
    })])
    first = run(
        "resume",
        context="interactive",
        request={**approved, "finalize": True, "worktree": str(worktree)},
        start=root,
        approval_context=context,
        forge=first_forge,
    )
    assert first["outcome"] == "operator-held"
    assert first["detail"] == "synthetic staged-tree authority outage"
    assert (worktree / "docs/kit-friction-log.md").read_bytes() == inbox_before
    assert (worktree / "docs/kit-friction-log-archive.md").read_bytes() == archive_before
    retained = loads_exact(state_path.read_bytes())
    assert [operation["kind"] for operation in retained["finalization_operations"]] == ["branch-create"]
    monkeypatch.setattr("triage.engine.today_string", lambda: "2099-01-01")

    tree = "1" * 40
    commit = "2" * 40
    paths = ["docs/kit-friction-log-archive.md", "docs/kit-friction-log.md"]
    pr_url = "https://github.com/topij/agentic-dev-kit/pull/999"
    retry_forge = FakeForge([
        verified({
            "repository": "topij/agentic-dev-kit", "base": base,
            "branch": branch, "worktree": str(worktree), "commit": commit,
            "tree": tree, "subject": "docs(triage): graduate friction-log entries",
            "paths": paths,
        }),
        verified({
            "repository": "topij/agentic-dev-kit", "base": base,
            "branch": branch, "worktree": str(worktree), "remote_head": commit,
            "tree": tree,
        }),
        verified({
            "url": pr_url, "baseRefName": "main", "headRefName": branch,
            "headRefOid": commit, "isDraft": False, "files": paths,
        }),
        verified({
            "url": pr_url, "baseRefName": "main", "headRefName": branch,
            "headRefOid": commit, "isDraft": False, "files": paths,
            "reviewed_head": commit, "receipt": native_watch_receipt(pr_url, commit),
        }),
    ])
    retried = run(
        "resume", context="interactive", request={"finalize": True},
        start=root, forge=retry_forge,
    )
    assert retried["outcome"] == "operator-held"
    assert loads_exact(state_path.read_bytes())["phase"] == "archive-sweep"
    assert b"- **Approved archive.**" not in (worktree / "docs/kit-friction-log.md").read_bytes()
    assert b"- **Approved archive.**" in (worktree / "docs/kit-friction-log-archive.md").read_bytes()


@pytest.mark.evidence
@pytest.mark.parametrize("mutation", ["derived-content", "foreign-path", "legacy-rendering", "pre-818-rendering", "pre-187-rendering", "pre-1018-rendering", "pre-1474-rendering"])
def test_fresh_process_refuses_mutated_retained_commit_updates_before_rebind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    root = repository(
        tmp_path, prior_marker=mutation == "pre-187-rendering", intro_section=mutation == "pre-1018-rendering",
        trailing_blank=mutation == "pre-1474-rendering",
    )
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    draft_request, candidate_id = proposal_request(root)
    run("new", context="interactive", request=draft_request, start=root)
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    presented = loads_exact(state_path.read_bytes())
    approved, context = approval(presented, f"archive {candidate_id}")
    worktree = tmp_path / "isolated-finalize"
    shutil.copytree(root, worktree)
    shutil.rmtree(worktree / "reports")
    base = git(root, "rev-parse", "HEAD")
    branch = finalize_branch(presented)
    tree = "1" * 40
    forge = FakeForge([
        verified({
            "repository": "topij/agentic-dev-kit", "base": base,
            "branch": branch, "worktree": str(worktree), "head": base,
            "tree": "0" * 40,
        }),
        ProviderObservation("ambiguous", {"accepted": True}, {
            "repository": "topij/agentic-dev-kit", "base": base,
            "branch": branch, "worktree": str(worktree), "tree": tree,
        }),
    ])
    held = run(
        "resume", context="interactive",
        request={**approved, "finalize": True, "worktree": str(worktree)},
        start=root, approval_context=context, forge=forge,
    )
    assert held["outcome"] == "operator-held"
    state = loads_exact(state_path.read_bytes())
    operation = state["finalization_operations"][-1]
    assert operation["kind"] == "commit"
    intent = deepcopy(operation["intent"])
    if mutation == "derived-content":
        raw = decode_bytes(intent["updates"][0]["content"]) + b"tampered\n"
        intent["updates"][0]["content"] = encode_bytes(raw)
        intent["updates"][0]["content_digest"] = digest_bytes(raw)
        expected_detail = "commit updates do not match the approved sweep"
    elif mutation in {"legacy-rendering", "pre-818-rendering", "pre-187-rendering", "pre-1018-rendering", "pre-1474-rendering"}:
        # A commit an engine before #812 rendered (bare marker, no record), one
        # before #818 rendered (no source entries, archive heading repeated), one
        # before #187 rendered (earlier marker left in the inbox), or one before
        # #1018 rendered (an emptied section's intro left in the inbox), or one
        # before #1474 rendered (a blank line left at EOF) must still
        # validate, so the restart gets past the content check instead of holding
        # on it.
        updates = {update["path"]: update for update in intent["updates"]}
        inbox, archive = updates["docs/kit-friction-log.md"], updates["docs/kit-friction-log-archive.md"]
        legacy = render_sweep(
            decode_bytes(inbox["previous_content"]), decode_bytes(archive["previous_content"]),
            _frozen_candidates(state), state, intent["migration_marker"].encode(),
            rendering={"legacy-rendering": "pre-812", "pre-818-rendering": "pre-818", "pre-187-rendering": "pre-187", "pre-1018-rendering": "pre-1018", "pre-1474-rendering": "pre-1474"}[mutation],
        )
        assert legacy != (decode_bytes(inbox["content"]), decode_bytes(archive["content"]))
        for update, raw in zip((inbox, archive), legacy, strict=True):
            update["content"] = encode_bytes(raw)
            update["content_digest"] = digest_bytes(raw)
        expected_detail = None
    else:
        intent["updates"][0]["path"] = "aaa-foreign.md"
        intent["paths"][0] = "aaa-foreign.md"
        intent["authority_read_back"]["paths"][0] = "aaa-foreign.md"
        expected_detail = "commit update intent is malformed"
    intent_digest = digest(intent)
    operation["intent"] = intent
    operation["intent_digest"] = intent_digest
    for attempt in operation["attempts"]:
        attempt["intent"] = deepcopy(intent)
        attempt["intent_digest"] = intent_digest
    state_path.write_bytes(dumps(state))
    state_before = state_path.read_bytes()
    inbox_before = (worktree / "docs/kit-friction-log.md").read_bytes()
    archive_before = (worktree / "docs/kit-friction-log-archive.md").read_bytes()
    code = (
        "from pathlib import Path; from triage.engine import run; "
        f"print(__import__('triage.canonical', fromlist=['dumps']).dumps(run('resume', context='interactive', request={{'finalize': True}}, start=Path({str(root)!r}))).decode())"
    )
    environment = dict(__import__("os").environ)
    environment["PYTHONPATH"] = str(ENGINE_DIR / "lib")
    restarted = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True,
        text=True, env=environment,
    )
    result = loads_exact(restarted.stdout.strip().encode())
    if expected_detail is None:
        # Past the content check, the restart stops at the next step this
        # subprocess cannot perform: it has no forge to refresh the protected
        # branch through.
        assert (result["outcome"], result["detail"]) == ("hard-stop", "protected branch refresh authority is unavailable")
    else:
        assert result["outcome"] == "operator-held"
        assert result["detail"] == expected_detail
        assert state_path.read_bytes() == state_before
    assert (worktree / "docs/kit-friction-log.md").read_bytes() == inbox_before
    assert (worktree / "docs/kit-friction-log-archive.md").read_bytes() == archive_before


def test_unsettled_merge_is_retained_and_retried_without_a_merge_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The detailed finalization test establishes an archive-sweep state; this
    # focused provider assertion pins that the adapter surface has no merge
    # action at all.
    from triage.providers import GitHubForge

    forge = GitHubForge(tmp_path)
    with pytest.raises(Exception, match="unsupported forge action"):
        forge.perform("merge", {})


def test_unsettled_pr_readback_reports_observed_head_without_claiming_reviewed_head() -> None:
    head = "a" * 40
    url = "https://github.com/topij/agentic-dev-kit/pull/17"
    state = {
        "finalization_operations": [{
            "kind": "pr-watch",
            "status": "unsettled",
            "intent": {"pr": url, "base_branch": "main", "head": head},
            "read_back": {"url": url, "baseRefName": "main", "headRefOid": head},
        }],
    }
    assert _pr_result_fields(state) == {
        "pull_request_url": url,
        "observed_pr_head": head,
        "reviewed_head": None,
    }


def test_provider_verified_mismatch_is_persisted_ambiguous_and_cannot_advance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = repository(tmp_path)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    draft_request, candidate_id = proposal_request(root)
    run("new", context="interactive", request=draft_request, start=root)
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    presented = loads_exact(state_path.read_bytes())
    approved, context = approval(presented, f"archive {candidate_id}")
    worktree = tmp_path / "isolated-finalize"
    base = git(root, "rev-parse", "HEAD")
    mismatched = FakeForge([verified({
        "repository": "foreign/repository",
        "base": base,
        "branch": "chore/triage-2026-09-21",
        "worktree": str(worktree),
        "head": base,
        "tree": "0" * 40,
    })])
    first = run(
        "resume",
        context="interactive",
        request={**approved, "finalize": True, "worktree": str(worktree)},
        start=root,
        approval_context=context,
        forge=mismatched,
    )
    assert first["outcome"] == "operator-held"
    retained = loads_exact(state_path.read_bytes())
    assert retained["finalization_operations"][0]["status"] == "ambiguous"
    unused = FakeForge([verified({"unexpected": True})])
    second = run("resume", context="interactive", request={"finalize": True}, start=root, forge=unused)
    assert second["outcome"] == "operator-held"
    assert [call[0] for call in unused.calls] == ["authority:protected-head"]


@pytest.mark.parametrize("placement", ["inside", "containing"])
def test_conflicting_worktree_is_refused_before_branch_authority_or_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, placement: str
) -> None:
    root = repository(tmp_path)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    draft_request, candidate_id = proposal_request(root)
    run("new", context="interactive", request=draft_request, start=root)
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    presented = loads_exact(state_path.read_bytes())
    approved, context = approval(presented, f"archive {candidate_id}")
    forge = FakeForge([])
    worktree = root / "nested" if placement == "inside" else root.parent
    result = run(
        "resume",
        context="interactive",
        request={**approved, "finalize": True, "worktree": str(worktree)},
        start=root,
        approval_context=context,
        forge=forge,
    )
    assert result["outcome"] == "operator-held"
    assert result["detail"] == (
        "finalization worktree must lie outside the repository checkout, neither inside it nor containing it"
    )
    assert [call[0] for call in forge.calls] == ["authority:protected-head"]
    assert not (root / "nested").exists()


def _skip_unless_case_insensitive(directory: Path) -> None:
    probe = directory / "case-probe"
    probe.write_bytes(b"")
    folded = (directory / "CASE-PROBE").exists()
    probe.unlink()
    if not folded:
        pytest.skip("filesystem is case-sensitive; a case-variant path names a different directory")


def _case_variant(root: Path, placement: str) -> Path:
    """A differently cased spelling of the checkout, of a path inside it, or of its parent (#856)."""
    variant = root.with_name(root.name.swapcase())
    if placement == "same":
        return variant
    if placement == "inside":
        return variant / "nested"
    return root.parent.with_name(root.parent.name.swapcase())


@pytest.mark.parametrize("placement", ["same", "inside", "containing"])
def test_case_variant_worktree_is_refused_before_branch_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, placement: str
) -> None:
    """`resolve()` keeps the spelling it was given, so the guard decides by filesystem identity (#856)."""
    _skip_unless_case_insensitive(tmp_path)
    root = repository(tmp_path)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    draft_request, candidate_id = proposal_request(root)
    run("new", context="interactive", request=draft_request, start=root)
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    approved, context = approval(loads_exact(state_path.read_bytes()), f"archive {candidate_id}")
    worktree = _case_variant(root, placement)
    assert worktree != root and not worktree.is_relative_to(root) and not root.is_relative_to(worktree)
    forge = _BaseAuthority([], git(root, "rev-parse", "HEAD"))
    result = run(
        "resume",
        context="interactive",
        request={**approved, "finalize": True, "worktree": str(worktree)},
        start=root,
        approval_context=context,
        forge=forge,
    )
    assert result["outcome"] == "operator-held"
    assert result["detail"] == (
        "finalization worktree must lie outside the repository checkout, neither inside it nor containing it"
    )
    assert [call[0] for call in forge.calls] == ["authority:protected-head"]
    assert not (root / "nested").exists()


class _BaseAuthority(FakeForge):
    """A fake forge whose branch-create authority does not depend on an observation."""

    def __init__(self, observations, base: str) -> None:
        super().__init__(observations)
        self.base = base

    def authority(self, action, request):
        if action == "branch-create":
            self.calls.append(("authority:branch-create", request))
            return {"finalize_base_head": self.base, "descends_from_draft": True}
        if action == "worktree-clean":
            return {"clean": True}
        if action == "commit":
            raise TriageError("stop after branch-create", outcome="operator-held")
        return super().authority(action, request)


def _failed_branch_create(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Drive a live archive session to a single failed branch-create, as a same-day branch collision leaves it."""
    root = repository(tmp_path)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    draft_request, candidate_id = proposal_request(root)
    run("new", context="interactive", request=draft_request, start=root)
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    approved, context = approval(loads_exact(state_path.read_bytes()), f"archive {candidate_id}")
    worktree = tmp_path / "isolated-finalize"
    base = git(root, "rev-parse", "HEAD")
    failing = _BaseAuthority([ProviderObservation(
        "failed", {"stderr": "fatal: a branch named 'chore/triage-x' already exists\n"}, {"effect": "unverified"},
    )], base)
    held = run(
        "resume", context="interactive",
        request={**approved, "finalize": True, "worktree": str(worktree)},
        start=root, approval_context=context, forge=failing,
    )
    assert held["outcome"] == "operator-held"
    retained = loads_exact(state_path.read_bytes())
    assert [(op["kind"], op["status"]) for op in retained["finalization_operations"]] == [("branch-create", "failed")]
    return root, state_path, worktree, base, retained


@pytest.mark.evidence
def test_failed_branch_create_is_retried_with_its_intent_once_read_back_shows_nothing_was_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state_path, worktree, base, failed = _failed_branch_create(tmp_path, monkeypatch)
    intent = failed["finalization_operations"][0]["intent"]
    shutil.copytree(root, worktree)  # what the real branch-create produces
    shutil.rmtree(worktree / "reports", ignore_errors=True)
    retry = _BaseAuthority([verified({
        "repository": "topij/agentic-dev-kit", "base": base, "branch": intent["branch"],
        "worktree": str(worktree), "head": base, "tree": "0" * 40,
    })], base)
    result = run("resume", context="interactive", request={"finalize": True}, start=root, forge=retry)
    assert result["detail"] == "stop after branch-create"
    assert ("authority:branch-create-absent", {"branch": intent["branch"], "worktree": intent["worktree"]}) in retry.calls
    assert [call for call in retry.calls if call[0] == "branch-create"] == [("branch-create", intent)]
    operation = loads_exact(state_path.read_bytes())["finalization_operations"][0]
    assert (operation["kind"], operation["status"], operation["intent"]) == ("branch-create", "verified", intent)
    assert [attempt["status"] for attempt in operation["attempts"]] == ["attempting", "failed", "attempting", "verified"]


_MISSING = object()


@pytest.mark.parametrize("left", ["local_branch_absent", "worktree_absent", "remote_branch_absent"])
@pytest.mark.parametrize("answer", [False, None, "yes", 1, _MISSING], ids=["false", "none", "truthy-str", "one", "missing"])
def test_failed_branch_create_stays_held_while_anything_it_could_have_left_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, left: str, answer: object
) -> None:
    """Only a literal True from the provider counts as absent; anything else holds."""
    root, state_path, worktree, base, failed = _failed_branch_create(tmp_path, monkeypatch)
    before = failed["finalization_operations"]
    retry = _BaseAuthority([], base)
    if answer is _MISSING:
        del retry.branch_create_absence[left]
    else:
        retry.branch_create_absence[left] = answer
    result = run("resume", context="interactive", request={"finalize": True}, start=root, forge=retry)
    assert result["outcome"] == "operator-held"
    assert result["capabilities"]["forge-pr-write-readback"]["mechanism"] == (
        "failed branch-create left an artifact read-back cannot rule out"
    )
    assert not [call for call in retry.calls if call[0] == "branch-create"]
    # A resume rebinds the gate claim, so compare the operation record, not the bytes.
    assert loads_exact(state_path.read_bytes())["finalization_operations"] == before


@pytest.mark.evidence
@pytest.mark.parametrize("placement", ["inside", "containing"])
def test_commit_step_refuses_a_recorded_worktree_that_conflicts_with_the_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, placement: str
) -> None:
    """The commit step re-checks the worktree the branch-create read-back recorded,
    not the one the request named (#857). Every other route reaches it with a
    worktree the branch-create guard already passed, so this rewrites the retained
    read-back, through the state validator, to one inside or containing the checkout."""
    root = repository(tmp_path)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    draft_request, candidate_id = proposal_request(root)
    run("new", context="interactive", request=draft_request, start=root)
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    presented = loads_exact(state_path.read_bytes())
    approved, context = approval(presented, f"archive {candidate_id}")
    worktree = tmp_path / "isolated-finalize"
    shutil.copytree(root, worktree)
    shutil.rmtree(worktree / "reports")
    base = git(root, "rev-parse", "HEAD")
    first = run(
        "resume", context="interactive",
        request={**approved, "finalize": True, "worktree": str(worktree)},
        start=root, approval_context=context,
        forge=_BaseAuthority([verified({
            "repository": "topij/agentic-dev-kit", "base": base, "branch": finalize_branch(presented),
            "worktree": str(worktree), "head": base, "tree": "0" * 40,
        })], base),
    )
    assert first["detail"] == "stop after branch-create"
    state = loads_exact(state_path.read_bytes())
    operation = state["finalization_operations"][0]
    assert (operation["kind"], operation["status"]) == ("branch-create", "verified")
    assert state["repository_evidence"] == [operation]
    recorded = str(root / "nested" if placement == "inside" else root.parent)
    intent = {**operation["intent"], "worktree": recorded}
    read_back = {**operation["read_back"], "worktree": recorded}
    attempts = [
        {**attempt, "intent": intent, "intent_digest": digest(intent), "read_back": read_back if attempt["read_back"] is not None else None}
        for attempt in operation["attempts"]
    ]
    operation = {**operation, "intent": intent, "intent_digest": digest(intent), "read_back": read_back, "attempts": attempts}
    state = {**state, "finalization_operations": [operation], "repository_evidence": [operation]}
    canonical_state(dumps(state), settings=load_settings(root), mode="live")
    state_path.write_bytes(dumps(state))
    inbox_before = (root / "docs/kit-friction-log.md").read_bytes()
    archive_before = (root / "docs/kit-friction-log-archive.md").read_bytes()
    forge = FakeForge([])
    result = run("resume", context="interactive", request={"finalize": True}, start=root, forge=forge)
    assert result["outcome"] == "operator-held"
    assert result["detail"] == (
        "finalization worktree must lie outside the repository checkout, neither inside it nor containing it"
    )
    # Held before the worktree-clean authority, and before any commit was attempted.
    assert [call[0] for call in forge.calls] == ["authority:protected-head"]
    assert loads_exact(state_path.read_bytes())["finalization_operations"] == [operation]
    assert (root / "docs/kit-friction-log.md").read_bytes() == inbox_before
    assert (root / "docs/kit-friction-log-archive.md").read_bytes() == archive_before
    assert not (root / "nested").exists()


@pytest.mark.evidence
@pytest.mark.parametrize("placement", ["same", "inside", "containing"])
def test_commit_step_refuses_a_recorded_case_variant_of_the_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, placement: str
) -> None:
    """The commit-step re-check decides by filesystem identity too (#856): the
    retained branch-create read-back is rewritten, through the state validator, to
    a differently cased spelling of the checkout, of a path inside it, or of its parent."""
    _skip_unless_case_insensitive(tmp_path)
    root = repository(tmp_path)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    draft_request, candidate_id = proposal_request(root)
    run("new", context="interactive", request=draft_request, start=root)
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    presented = loads_exact(state_path.read_bytes())
    approved, context = approval(presented, f"archive {candidate_id}")
    worktree = tmp_path / "isolated-finalize"
    shutil.copytree(root, worktree)
    shutil.rmtree(worktree / "reports")
    base = git(root, "rev-parse", "HEAD")
    first = run(
        "resume", context="interactive",
        request={**approved, "finalize": True, "worktree": str(worktree)},
        start=root, approval_context=context,
        forge=_BaseAuthority([verified({
            "repository": "topij/agentic-dev-kit", "base": base, "branch": finalize_branch(presented),
            "worktree": str(worktree), "head": base, "tree": "0" * 40,
        })], base),
    )
    assert first["detail"] == "stop after branch-create"
    state = loads_exact(state_path.read_bytes())
    operation = state["finalization_operations"][0]
    recorded = _case_variant(root, placement)
    assert recorded != root and not recorded.is_relative_to(root) and not root.is_relative_to(recorded)
    intent = {**operation["intent"], "worktree": str(recorded)}
    read_back = {**operation["read_back"], "worktree": str(recorded)}
    attempts = [
        {**attempt, "intent": intent, "intent_digest": digest(intent), "read_back": read_back if attempt["read_back"] is not None else None}
        for attempt in operation["attempts"]
    ]
    operation = {**operation, "intent": intent, "intent_digest": digest(intent), "read_back": read_back, "attempts": attempts}
    state = {**state, "finalization_operations": [operation], "repository_evidence": [operation]}
    canonical_state(dumps(state), settings=load_settings(root), mode="live")
    state_path.write_bytes(dumps(state))
    inbox_before = (root / "docs/kit-friction-log.md").read_bytes()
    archive_before = (root / "docs/kit-friction-log-archive.md").read_bytes()
    forge = _BaseAuthority([], base)
    result = run("resume", context="interactive", request={"finalize": True}, start=root, forge=forge)
    assert result["outcome"] == "operator-held"
    assert result["detail"] == (
        "finalization worktree must lie outside the repository checkout, neither inside it nor containing it"
    )
    assert [call[0] for call in forge.calls] == ["authority:protected-head"]
    assert loads_exact(state_path.read_bytes())["finalization_operations"] == [operation]
    assert (root / "docs/kit-friction-log.md").read_bytes() == inbox_before
    assert (root / "docs/kit-friction-log-archive.md").read_bytes() == archive_before


def _branch_date_settings(tmp_path: Path, pattern: str) -> Settings:
    paths = Paths(
        tmp_path, tmp_path / "inbox", tmp_path / "archive", tmp_path / "scripts",
        "state/triage/state_{mode}.json", "state/triage/gate_{mode}.lock",
        "state/triage/recovery_{mode}_{gate_digest}.json",
        "state/triage/frozen_{mode}_{date}_{session}.json", tmp_path / "reports",
        "reports/triage_{mode}_{date}_{session}.md",
    )
    return Settings({}, "0" * 64, paths, "main", pattern, "default", tmp_path / "draft", tmp_path / "finalize", "engine-backed", "subject", {}, {})


def test_branch_date_binds_the_session_prefix_and_rejects_another_sessions_branch(tmp_path: Path) -> None:
    """#807 point 2a: a branch produced under the new pattern binds both the
    date and the state's own session prefix; a branch carrying a different
    session's prefix is rejected."""
    settings = _branch_date_settings(tmp_path, "chore/triage-{date}-{session}")
    session = "a" * 32
    branch = f"chore/triage-2026-09-26-{session[:8]}"
    assert _branch_date(settings, branch, session) == "2026-09-26"
    other_session = "b" * 32
    with pytest.raises(TriageError, match="session prefix"):
        _branch_date(settings, branch, other_session)


def test_branch_date_rejects_a_branch_that_does_not_match_the_pattern_at_all(tmp_path: Path) -> None:
    settings = _branch_date_settings(tmp_path, "chore/triage-{date}-{session}")
    session = "a" * 32
    with pytest.raises(TriageError, match="branch date is not bound"):
        _branch_date(settings, "some/other-branch-2026-09-26", session)


def test_branch_date_without_session_placeholder_never_checks_a_session(tmp_path: Path) -> None:
    """A pattern that never adopted `{session}` keeps its collision risk, but
    still parses the date, and binds no session — matching either run's."""
    settings = _branch_date_settings(tmp_path, "chore/triage-{date}")
    branch = "chore/triage-2026-09-26"
    assert _branch_date(settings, branch, "a" * 32) == "2026-09-26"
    assert _branch_date(settings, branch, "b" * 32) == "2026-09-26"


def test_legacy_no_session_branch_still_parses_under_the_new_default_pattern(tmp_path: Path) -> None:
    """#807 point 2b: a branch a previous engine wrote under the old default
    (`chore/triage-{date}`, no `{session}`) still parses once this repo's
    config carries the new default (`chore/triage-{date}-{session}`)."""
    settings = _branch_date_settings(tmp_path, "chore/triage-{date}-{session}")
    legacy_branch = "chore/triage-2026-01-02"
    assert _branch_date(settings, legacy_branch, "c" * 32) == "2026-01-02"


@pytest.mark.parametrize(
    ("pattern", "legacy_branch"),
    [
        ("chore/triage-{date}__{session}", "chore/triage-2026-01-02"),
        ("chore/triage-{date}/-{session}", "chore/triage-2026-01-02"),
        ("chore/triage-{session}--{date}", "chore/triage-2026-01-02"),
        ("chore/{session}-triage-{date}", "chore/triage-2026-01-02"),
    ],
)
def test_legacy_fallback_drops_the_whole_separator_beside_session(
    tmp_path: Path, pattern: str, legacy_branch: str
) -> None:
    settings = _branch_date_settings(tmp_path, pattern)
    assert _branch_date(settings, legacy_branch, "c" * 32) == "2026-01-02"


@pytest.mark.evidence
def test_retained_old_pattern_finalization_state_replays_cleanly_under_the_new_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#807 point 2b, at the shape the previous engine actually wrote: a
    verified branch-create whose branch has no `{session}` segment, replayed
    through the current engine's own commit-validation function against this
    controlled fixture config with `vcs.triage_branch_pattern` set to
    `chore/triage-{date}-{session}`."""
    root = repository(tmp_path)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    draft_request, candidate_id = proposal_request(root)
    run("new", context="interactive", request=draft_request, start=root)
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    presented = loads_exact(state_path.read_bytes())
    request, context = approval(presented, f"archive {candidate_id}")
    worktree = tmp_path / "isolated-finalize"
    shutil.copytree(root, worktree)
    shutil.rmtree(worktree / "reports", ignore_errors=True)
    base = git(root, "rev-parse", "HEAD")
    # What a previous engine (no {session}) wrote: a branch of exactly that shape.
    legacy_branch = f"chore/triage-{date.today().isoformat()}"
    forge = FakeForge([verified({
        "repository": "topij/agentic-dev-kit", "base": base, "branch": legacy_branch,
        "worktree": str(worktree), "head": base, "tree": "0" * 40,
    })])
    result = run(
        "resume", context="interactive",
        request={**request, "finalize": True, "worktree": str(worktree)},
        start=root, approval_context=context, forge=forge,
    )
    assert result["outcome"] == "operator-held"
    state = loads_exact(state_path.read_bytes())
    assert state["finalization_operations"][0]["read_back"]["branch"] == legacy_branch

    settings = load_settings(root)
    assert settings.triage_branch_pattern == "chore/triage-{date}-{session}"
    inbox_rel = "docs/kit-friction-log.md"
    archive_rel = "docs/kit-friction-log-archive.md"
    current = (worktree / inbox_rel).read_bytes()
    archive_bytes = (worktree / archive_rel).read_bytes()
    branch_date = date.today().isoformat()
    marker = f"## {branch_date} — Backlog migrated by triage session {state['run_identity']['session']}\n\n".encode()
    new_inbox, new_archive = render_sweep(current, archive_bytes, _frozen_candidates(state), state, marker)
    paths = sorted([inbox_rel, archive_rel])
    updates = sorted([
        {
            "path": inbox_rel, "previous_content": encode_bytes(current),
            "previous_digest": digest_bytes(current), "content": encode_bytes(new_inbox),
            "content_digest": digest_bytes(new_inbox),
        },
        {
            "path": archive_rel, "previous_content": encode_bytes(archive_bytes),
            "previous_digest": digest_bytes(archive_bytes), "content": encode_bytes(new_archive),
            "content_digest": digest_bytes(new_archive),
        },
    ], key=lambda item: item["path"])
    intent = {
        "host": "github.com", "repository": "topij/agentic-dev-kit", "base": base,
        "branch": legacy_branch, "worktree": str(worktree), "subject": settings.commit_subject,
        "paths": paths, "migration_marker": marker.decode(), "updates": updates,
        "authority_read_back": {"paths": paths, "staged_tree": "f" * 40},
    }
    _validate_commit_updates(state, settings, intent)  # must not raise


@pytest.mark.evidence
def test_verified_merge_read_back_retires_the_sweeps_own_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#807 point 3: a verified merge read-back retires this sweep's own
    worktree, local branch, and remote branch before writing completion. The
    result lands in `completion.sweep_cleanup`, outside `receipt_core`, so
    the completed-receipt digest is unaffected, and a completed state
    written before this field existed still validates without it."""
    root = repository(tmp_path)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    draft_request, candidate_id = proposal_request(root)
    run("new", context="interactive", request=draft_request, start=root)
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    presented = loads_exact(state_path.read_bytes())
    request, context = approval(presented, f"archive {candidate_id}")
    worktree = tmp_path / "isolated-finalize"
    shutil.copytree(root, worktree)
    shutil.rmtree(worktree / "reports", ignore_errors=True)
    branch = finalize_branch(presented)
    base = git(root, "rev-parse", "HEAD")
    tree = "1" * 40
    commit = "2" * 40
    pr_url = "https://github.com/topij/agentic-dev-kit/pull/999"
    paths = ["docs/kit-friction-log-archive.md", "docs/kit-friction-log.md"]
    forge = FakeForge([
        verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "head": base, "tree": "0" * 40}),
        verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "commit": commit, "tree": tree, "subject": "docs(triage): graduate friction-log entries", "paths": paths}),
        verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "remote_head": commit, "tree": tree}),
        verified({"url": pr_url, "baseRefName": "main", "headRefName": branch, "headRefOid": commit, "isDraft": False, "files": paths}),
        verified({"url": pr_url, "baseRefName": "main", "headRefName": branch, "headRefOid": commit, "isDraft": False, "files": paths, "reviewed_head": commit, "receipt": native_watch_receipt(pr_url, commit)}),
    ])
    swept = run(
        "resume", context="interactive",
        request={**request, "finalize": True, "worktree": str(worktree)},
        start=root, approval_context=context, forge=forge,
    )
    assert swept["outcome"] == "operator-held"

    cleanup_result = {
        "worktree": {"result": "removed", "reason": None},
        "local_branch": {"result": "removed", "reason": None},
        "remote_branch": {"result": "kept", "reason": "remote branch head moved since this run pushed it"},
    }
    merge_forge = FakeForge([
        verified({"url": pr_url, "baseRefName": "main", "headRefName": branch, "headRefOid": commit, "merged": True}),
        ProviderObservation("verified", None, cleanup_result),
    ])
    completed = run("resume", context="interactive", request={"finalize": True}, start=root, forge=merge_forge)
    assert completed["outcome"] == "degraded-success"
    assert [call[0] for call in merge_forge.calls][-2:] == ["merge-read-back", "sweep-cleanup"]
    terminal = loads_exact(state_path.read_bytes())
    assert terminal["completion"]["sweep_cleanup"] == cleanup_result
    receipt_core = terminal["completion"]["receipt_core"]
    assert "sweep_cleanup" not in receipt_core
    assert terminal["completion"]["completed_receipt_digest"] == digest(receipt_core)
    canonical_state(dumps(terminal), settings=load_settings(root), mode="live")  # revalidates with the field present

    # A completed state written before this field existed (no `sweep_cleanup`
    # key at all) must still validate and retire.
    legacy_completed = deepcopy(terminal)
    del legacy_completed["completion"]["sweep_cleanup"]
    canonical_state(dumps(legacy_completed), settings=load_settings(root), mode="live")

    # The recorded field is validated, not only tolerated: a reason accompanies
    # `kept` and nothing else. The route restriction is covered from a
    # decision-only completion in test_triage_engine.py.
    for mutate, message in (
        (lambda completion: completion["sweep_cleanup"]["remote_branch"].update(reason=None), "kept entry lacks a reason"),
        (lambda completion: completion["sweep_cleanup"]["remote_branch"].update(reason=""), "kept entry lacks a reason"),
        (lambda completion: completion["sweep_cleanup"]["worktree"].update(reason="invented"), "fabricates a reason"),
        (lambda completion: completion["sweep_cleanup"].pop("local_branch"), "wrong shape"),
    ):
        tampered = deepcopy(terminal)
        mutate(tampered["completion"])
        with pytest.raises(TriageError, match=message):
            canonical_state(dumps(tampered), settings=load_settings(root), mode="live")


@pytest.mark.evidence
def test_sweep_cleanup_never_un_completes_a_verified_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cleanup provider that raises, or answers with a malformed result,
    never withholds completion (#807 point 3): the run still completes, with
    every artifact recorded `kept` and a reason naming what went wrong."""
    root = repository(tmp_path)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    draft_request, candidate_id = proposal_request(root)
    run("new", context="interactive", request=draft_request, start=root)
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    presented = loads_exact(state_path.read_bytes())
    request, context = approval(presented, f"archive {candidate_id}")
    worktree = tmp_path / "isolated-finalize"
    shutil.copytree(root, worktree)
    shutil.rmtree(worktree / "reports", ignore_errors=True)
    branch = finalize_branch(presented)
    base = git(root, "rev-parse", "HEAD")
    tree = "1" * 40
    commit = "2" * 40
    pr_url = "https://github.com/topij/agentic-dev-kit/pull/999"
    paths = ["docs/kit-friction-log-archive.md", "docs/kit-friction-log.md"]
    forge = FakeForge([
        verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "head": base, "tree": "0" * 40}),
        verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "commit": commit, "tree": tree, "subject": "docs(triage): graduate friction-log entries", "paths": paths}),
        verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "remote_head": commit, "tree": tree}),
        verified({"url": pr_url, "baseRefName": "main", "headRefName": branch, "headRefOid": commit, "isDraft": False, "files": paths}),
        verified({"url": pr_url, "baseRefName": "main", "headRefName": branch, "headRefOid": commit, "isDraft": False, "files": paths, "reviewed_head": commit, "receipt": native_watch_receipt(pr_url, commit)}),
    ])
    run(
        "resume", context="interactive",
        request={**request, "finalize": True, "worktree": str(worktree)},
        start=root, approval_context=context, forge=forge,
    )

    class RaisingCleanupForge(FakeForge):
        def perform(self, action, intent):
            if action == "sweep-cleanup":
                self.calls.append((action, intent))
                raise RuntimeError("synthetic cleanup outage")
            return super().perform(action, intent)

    merge_forge = RaisingCleanupForge([
        verified({"url": pr_url, "baseRefName": "main", "headRefName": branch, "headRefOid": commit, "merged": True}),
    ])
    completed = run("resume", context="interactive", request={"finalize": True}, start=root, forge=merge_forge)
    assert completed["outcome"] == "degraded-success"
    terminal = loads_exact(state_path.read_bytes())
    assert terminal["phase"] == "completed"
    sweep_cleanup = terminal["completion"]["sweep_cleanup"]
    assert all(entry["result"] == "kept" for entry in sweep_cleanup.values())
    assert all("synthetic cleanup outage" in entry["reason"] for entry in sweep_cleanup.values())


def _cleanup_inputs(root: Path, worktree: Path) -> tuple[Settings, dict, dict]:
    settings = load_settings(root)
    state = {"finalization_operations": [{"kind": "branch-create", "read_back": {"worktree": str(worktree)}}]}
    archive = {"repository": "topij/agentic-dev-kit", "branch": "chore/triage-2026-09-26-abcdef12", "base": "main", "commit": "2" * 40}
    return settings, state, archive


def test_sweep_cleanup_never_hands_the_caller_checkout_to_the_provider(tmp_path: Path) -> None:
    """The engine's own caller-checkout guard (#807), independent of the one in
    `GitHubForge`: a recorded worktree that is, contains, or sits inside the
    caller's repository is kept without the provider ever being asked."""
    root = repository(tmp_path)
    for worktree in (root, root / "nested", tmp_path):
        settings, state, archive = _cleanup_inputs(root, worktree)
        forge = FakeForge([])
        result = _sweep_cleanup(settings, forge, state, archive)
        assert forge.calls == []
        assert {entry["result"] for entry in result.values()} == {"kept"}
        assert all("conflicts with the caller checkout" in entry["reason"] for entry in result.values())


@pytest.mark.parametrize("placement", ["same", "inside", "containing"])
def test_sweep_cleanup_keeps_a_case_variant_of_the_caller_checkout(tmp_path: Path, placement: str) -> None:
    """The cleanup guard decides by filesystem identity, not spelling (#856)."""
    _skip_unless_case_insensitive(tmp_path)
    root = repository(tmp_path)
    worktree = _case_variant(root, placement)
    assert worktree != root and not worktree.is_relative_to(root) and not root.is_relative_to(worktree)
    settings, state, archive = _cleanup_inputs(root, worktree)
    forge = FakeForge([])
    result = _sweep_cleanup(settings, forge, state, archive)
    assert forge.calls == []
    assert {entry["result"] for entry in result.values()} == {"kept"}
    assert all("conflicts with the caller checkout" in entry["reason"] for entry in result.values())


@pytest.mark.parametrize(
    ("worktree", "conflicts"),
    [
        ("/repo/CHECKOUT", True),
        ("/REPO/checkout/nested", True),
        ("/REPO", True),
        ("/repo/checkout-sibling", False),
        ("/elsewhere/checkout", False),
    ],
)
def test_worktree_conflict_predicate_decides_by_identity_on_any_filesystem(
    monkeypatch: pytest.MonkeyPatch, worktree: str, conflicts: bool
) -> None:
    """The case-variant tests above skip on a case-sensitive filesystem, which is
    what CI runs on (#856). This pins the predicate's identity branches everywhere,
    by giving `Path.stat` a case-folding identity: every spelling below names the
    same directory as its lowercase form, and `/repo/checkout/nested` does not exist yet."""
    # (st_dev, st_ino) per lowercase path. `/elsewhere` sits on another device and
    # reuses the inode numbers of `/repo` and `/repo/checkout`, so an identity that
    # ignored the device would call `/elsewhere/checkout` the checkout.
    identities = {
        "/": (1, 1),
        "/repo": (1, 2),
        "/repo/checkout": (1, 3),
        "/repo/checkout-sibling": (1, 4),
        "/elsewhere": (2, 2),
        "/elsewhere/checkout": (2, 3),
    }

    def fake_stat(self: Path, *args: object, **kwargs: object) -> os.stat_result:
        folded = str(self).lower()
        if folded not in identities:
            raise FileNotFoundError(str(self))
        device, inode = identities[folded]
        return os.stat_result((0, inode, device, 0, 0, 0, 0, 0, 0, 0))

    monkeypatch.setattr(Path, "stat", fake_stat)
    repo = Path("/repo/checkout")
    candidate = Path(worktree)
    assert candidate != repo and not candidate.is_relative_to(repo) and not repo.is_relative_to(candidate)
    assert _worktree_conflicts_with_checkout(candidate, repo) is conflicts


@pytest.mark.parametrize(
    ("worktree", "conflicts"),
    [
        ("/gone/checkout", True),
        ("/gone/checkout/nested", True),
        ("/gone", True),
        ("/gone/checkout-sibling", False),
    ],
)
def test_worktree_conflict_predicate_keeps_the_structural_test_when_nothing_can_be_stat(
    monkeypatch: pytest.MonkeyPatch, worktree: str, conflicts: bool
) -> None:
    """When no path can be stat'ed, the identity checks have nothing to compare,
    and the structural test alone still refuses a worktree that lies inside or
    contains (or is) the checkout (#856)."""

    def fake_stat(self: Path, *args: object, **kwargs: object) -> os.stat_result:
        raise FileNotFoundError(str(self))

    monkeypatch.setattr(Path, "stat", fake_stat)
    assert _worktree_conflicts_with_checkout(Path(worktree), Path("/gone/checkout")) is conflicts


@pytest.mark.parametrize(
    "read_back",
    [
        None,
        {"worktree": {"result": "removed", "reason": None}, "local_branch": {"result": "removed", "reason": None}},
        {"worktree": {"result": "gone", "reason": None}, "local_branch": {"result": "removed", "reason": None}, "remote_branch": {"result": "removed", "reason": None}},
        {"worktree": {"result": "kept", "reason": None}, "local_branch": {"result": "removed", "reason": None}, "remote_branch": {"result": "removed", "reason": None}},
        {"worktree": {"result": "kept", "reason": ""}, "local_branch": {"result": "removed", "reason": None}, "remote_branch": {"result": "removed", "reason": None}},
        {"worktree": {"result": "removed", "reason": None, "note": "extra"}, "local_branch": {"result": "removed", "reason": None}, "remote_branch": {"result": "removed", "reason": None}},
        {"worktree": {"result": "removed"}, "local_branch": {"result": "absent"}, "remote_branch": {"result": "kept", "reason": "moved"}},
        {"worktree": {"result": "removed", "reason": None}, "local_branch": {"result": "removed", "reason": None}, "remote_branch": {"result": "removed", "reason": None}, "extra": {"result": "removed", "reason": None}},
        {"worktree": {"result": "removed", "reason": "invented"}, "local_branch": {"result": "removed", "reason": None}, "remote_branch": {"result": "removed", "reason": None}},
        {"worktree": "removed", "local_branch": {"result": "removed", "reason": None}, "remote_branch": {"result": "removed", "reason": None}},
    ],
)
def test_sweep_cleanup_records_a_malformed_provider_answer_as_kept(tmp_path: Path, read_back) -> None:
    """A provider that answers `sweep-cleanup` with anything but the three-entry
    shape is recorded as `kept` for every artifact, never passed through."""
    settings, state, archive = _cleanup_inputs(repository(tmp_path), tmp_path / "isolated-finalize")
    forge = FakeForge([ProviderObservation("verified", None, read_back)])
    result = _sweep_cleanup(settings, forge, state, archive)
    assert [call[0] for call in forge.calls] == ["sweep-cleanup"]
    assert result == {
        name: {"result": "kept", "reason": "sweep-cleanup provider returned a malformed result"}
        for name in ("worktree", "local_branch", "remote_branch")
    }
    # What the write accepts, every later read accepts too.
    validate_sweep_cleanup(result)


@pytest.mark.parametrize("status", ["failed", "ambiguous", "unsettled"])
def test_sweep_cleanup_records_a_non_verified_answer_as_kept(tmp_path: Path, status: str) -> None:
    """#827: a well-formed record that says `removed` is believed only under a
    `verified` status; any other answer keeps every artifact."""
    settings, state, archive = _cleanup_inputs(repository(tmp_path), tmp_path / "isolated-finalize")
    removed = {name: {"result": "removed", "reason": None} for name in SWEEP_CLEANUP_ARTIFACTS}
    forge = FakeForge([ProviderObservation(status, None, removed)])
    result = _sweep_cleanup(settings, forge, state, archive)
    assert [call[0] for call in forge.calls] == ["sweep-cleanup"]
    assert result == {
        name: {"result": "kept", "reason": f"sweep-cleanup provider answered {status}"}
        for name in SWEEP_CLEANUP_ARTIFACTS
    }
    validate_sweep_cleanup(result)


def test_sweep_cleanup_fallback_follows_the_artifact_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """#827: the `kept` fallback is built from `SWEEP_CLEANUP_ARTIFACTS`, so a
    change to the set cannot leave the fallback failing its own validator."""
    widened = (*SWEEP_CLEANUP_ARTIFACTS, "extra_artifact")
    monkeypatch.setattr("triage.model.SWEEP_CLEANUP_ARTIFACTS", widened)
    monkeypatch.setattr("triage.engine.SWEEP_CLEANUP_ARTIFACTS", widened)
    fallback = _sweep_cleanup_kept("synthetic reason")
    assert set(fallback) == set(widened)
    validate_sweep_cleanup(fallback)


@pytest.mark.evidence
def test_resume_completes_a_verified_merge_read_back_whose_completion_was_never_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#826: a run that dies after persisting its verified `merge-read-back`
    but before writing completion leaves every finalization operation verified
    in `forge-finalize`. A resume completes it from the recorded read-back,
    without a second merge read-back, and writes the same completion the live
    path would have."""
    root = repository(tmp_path)
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    draft_request, candidate_id = proposal_request(root)
    run("new", context="interactive", request=draft_request, start=root)
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    presented = loads_exact(state_path.read_bytes())
    request, context = approval(presented, f"archive {candidate_id}")
    worktree = tmp_path / "isolated-finalize"
    shutil.copytree(root, worktree)
    shutil.rmtree(worktree / "reports", ignore_errors=True)
    branch = finalize_branch(presented)
    base = git(root, "rev-parse", "HEAD")
    tree = "1" * 40
    commit = "2" * 40
    pr_url = "https://github.com/topij/agentic-dev-kit/pull/999"
    paths = ["docs/kit-friction-log-archive.md", "docs/kit-friction-log.md"]
    forge = FakeForge([
        verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "head": base, "tree": "0" * 40}),
        verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "commit": commit, "tree": tree, "subject": "docs(triage): graduate friction-log entries", "paths": paths}),
        verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "remote_head": commit, "tree": tree}),
        verified({"url": pr_url, "baseRefName": "main", "headRefName": branch, "headRefOid": commit, "isDraft": False, "files": paths}),
        verified({"url": pr_url, "baseRefName": "main", "headRefName": branch, "headRefOid": commit, "isDraft": False, "files": paths, "reviewed_head": commit, "receipt": native_watch_receipt(pr_url, commit)}),
    ])
    swept = run(
        "resume", context="interactive",
        request={**request, "finalize": True, "worktree": str(worktree)},
        start=root, approval_context=context, forge=forge,
    )
    assert swept["outcome"] == "operator-held"

    cleanup_result = {name: {"result": "removed", "reason": None} for name in SWEEP_CLEANUP_ARTIFACTS}
    live = run("resume", context="interactive", request={"finalize": True}, start=root, forge=FakeForge([
        verified({"url": pr_url, "baseRefName": "main", "headRefName": branch, "headRefOid": commit, "merged": True}),
        ProviderObservation("verified", None, cleanup_result),
    ]))
    assert live["outcome"] == "degraded-success"
    terminal = loads_exact(state_path.read_bytes())

    # What `_forge_attempt` persisted before the process died: the verified
    # merge read-back in `forge-finalize`, with no derived summary and no
    # completion. It is a valid retained state in its own right.
    interrupted = deepcopy(terminal)
    interrupted["phase"] = "forge-finalize"
    del interrupted["archive_sweep"]
    del interrupted["completion"]
    assert [(op["kind"], op["status"]) for op in interrupted["finalization_operations"]][-1] == ("merge-read-back", "verified")
    canonical_state(dumps(interrupted), settings=load_settings(root), mode="live")
    state_path.write_bytes(dumps(interrupted))

    resume_forge = FakeForge([ProviderObservation("verified", None, cleanup_result)])
    resumed = run("resume", context="interactive", request={"finalize": True}, start=root, forge=resume_forge)
    assert resumed["outcome"] == "degraded-success"
    assert resumed["pull_request_url"] == pr_url
    assert resumed["reviewed_head"] == commit
    assert "merge-read-back" not in [call[0] for call in resume_forge.calls]
    assert [call[0] for call in resume_forge.calls][-1] == "sweep-cleanup"
    completed = loads_exact(state_path.read_bytes())
    assert completed["phase"] == "completed"
    assert completed["archive_sweep"] == terminal["archive_sweep"]
    assert completed["completion"] == terminal["completion"]
    canonical_state(dumps(completed), settings=load_settings(root), mode="live")


def _engine_completed_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, swept_before_draft: bool = False
) -> tuple[Path, Path, Path, dict]:
    """Drive a real engine run to a completed archive-sweep state (#833).

    Returns the repository, the live state path, the finalization worktree
    holding the rendered sweep, and the completed state. Nothing after the
    draft is committed to the repository's own history: each caller builds the
    history it needs. `swept_before_draft` first sweeps the entry the run will
    archive and puts it back, both before the run's draft head.
    """
    root = repository(tmp_path)
    if swept_before_draft:
        inbox, archive = root / "docs/kit-friction-log.md", root / "docs/kit-friction-log-archive.md"
        original = inbox.read_text(encoding="utf-8")
        block = "- **Approved archive.** exact bytes. **Filed 2026-01-02 as #17.**"
        inbox.write_text(original.replace(block + "\n\n", ""), encoding="utf-8")
        archive.write_text(archive.read_text(encoding="utf-8") + "\n" + block + "\n", encoding="utf-8")
        _commit_to_main(root, "an earlier sweep of the same entry")
        inbox.write_text(original, encoding="utf-8")
        _commit_to_main(root, "the entry is back in the inbox")
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    draft_request, candidate_id = proposal_request(root)
    run("new", context="interactive", request=draft_request, start=root)
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    presented = loads_exact(state_path.read_bytes())
    request, context = approval(presented, f"archive {candidate_id}")
    worktree = tmp_path / "isolated-finalize"
    shutil.copytree(root, worktree)
    shutil.rmtree(worktree / "reports", ignore_errors=True)
    branch = finalize_branch(presented)
    base = git(root, "rev-parse", "HEAD")
    tree, commit = "1" * 40, "2" * 40
    pr_url = "https://github.com/topij/agentic-dev-kit/pull/999"
    paths = ["docs/kit-friction-log-archive.md", "docs/kit-friction-log.md"]
    run(
        "resume", context="interactive",
        request={**request, "finalize": True, "worktree": str(worktree)},
        start=root, approval_context=context, forge=FakeForge([
            verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "head": base, "tree": "0" * 40}),
            verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "commit": commit, "tree": tree, "subject": "docs(triage): graduate friction-log entries", "paths": paths}),
            verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "remote_head": commit, "tree": tree}),
            verified({"url": pr_url, "baseRefName": "main", "headRefName": branch, "headRefOid": commit, "isDraft": False, "files": paths}),
            verified({"url": pr_url, "baseRefName": "main", "headRefName": branch, "headRefOid": commit, "isDraft": False, "files": paths, "reviewed_head": commit, "receipt": native_watch_receipt(pr_url, commit)}),
        ]),
    )
    cleanup_result = {name: {"result": "kept", "reason": "fixture"} for name in SWEEP_CLEANUP_ARTIFACTS}
    completed = run("resume", context="interactive", request={"finalize": True}, start=root, forge=FakeForge([
        verified({"url": pr_url, "baseRefName": "main", "headRefName": branch, "headRefOid": commit, "merged": True}),
        ProviderObservation("verified", None, cleanup_result),
    ]))
    assert completed["outcome"] == "degraded-success"
    terminal = loads_exact(state_path.read_bytes())
    assert terminal["phase"] == "completed" and "merge_read_back" not in terminal["completion"]
    return root, state_path, worktree, terminal


def _commit_to_main(root: Path, message: str) -> str:
    git(root, "add", "docs/kit-friction-log.md", "docs/kit-friction-log-archive.md")
    git(root, "commit", "-q", "--allow-empty", "-m", message)
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    return git(root, "rev-parse", "HEAD")


def _land_sweep(root: Path, worktree: Path) -> str:
    for rel in ("docs/kit-friction-log.md", "docs/kit-friction-log-archive.md"):
        shutil.copy2(worktree / rel, root / rel)
    return _commit_to_main(root, "docs(triage): graduate friction-log entries (#999)")


def _invalidate(state_path: Path, terminal: dict) -> bytes:
    """Make the completed state invalid in one field, the way an older or
    hand-edited state fails validation, and keep its finished evidence."""
    raw = dumps({**terminal, "schema_deviations": [{"id": "hand-recorded"}]})
    state_path.write_bytes(raw)
    return raw


def _recover_approval(core_digest: str) -> tuple[dict, ApprovalContext]:
    supplied = {"decision": "approve", "source": "current-session", "approver_identity": "operator", "core_digest": core_digest}
    context = ApprovalContext("current-session", "operator", {"decision": "approve", "approver_identity": "operator", "core_digest": core_digest})
    return {"recovery_approval": supplied}, context


@pytest.mark.evidence
def test_recover_retires_an_invalid_engine_written_completed_sweep_found_in_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#833: the engine's finished layout names no merge commit, so `recover`
    finds this run's sweep on the protected ref and retires the run on exact
    approval instead of holding it for good."""
    root, state_path, worktree, terminal = _engine_completed_sweep(tmp_path, monkeypatch)
    sweep = _land_sweep(root, worktree)
    raw = _invalidate(state_path, terminal)
    with pytest.raises(TriageError):
        canonical_state(raw, settings=load_settings(root), mode="live", retiring=True)

    # Planned in its own process, as through the CLI: the capture's gate owner must be
    # proven dead before the approval acts on it (#863).
    child = (
        "import sys\nfrom pathlib import Path\nfrom triage.canonical import dumps\n"
        "from triage.engine import run\n"
        "print(dumps(run('recover', context='interactive', request={}, start=Path(sys.argv[1]))).decode(), flush=True)\n"
    )
    environment = {**os.environ, "PYTHONPATH": str(ENGINE_DIR / "lib") + os.pathsep + str(ENGINE_DIR)}
    completed = subprocess.run([sys.executable, "-c", child, str(root)], check=True, capture_output=True, text=True, env=environment)
    planned = loads_exact(completed.stdout.strip().encode())
    plan = planned["recovery_plan"]
    assert plan["action_core"]["action"] == "retire-terminal-invalid-state"
    evidence = plan["action_core"]["terminal_evidence"]
    assert evidence["merge_commit"] == sweep
    assert evidence["merge_commit_source"] == "found-in-git"
    assert evidence["merge_commit_reachable_from"] == "refs/remotes/origin/main"
    assert evidence["final_head"] == terminal["archive_sweep"]["reviewed_head"]
    assert evidence["pull_request"] == "https://github.com/topij/agentic-dev-kit/pull/999"
    assert evidence["swept_candidates"] == [terminal["decisions"][0]["candidate_id"]]
    assert state_path.read_bytes() == raw

    request, context = _recover_approval(plan["action_core_digest"])
    recovered = run("recover", context="interactive", request=request, start=root, approval_context=context)
    assert recovered["detail"] == "recovered-safe-to-restart"
    assert loads_exact(state_path.read_bytes())["kind"] == "recovered-safe-to-restart"
    assert Path(plan["action_core"]["quarantine_path"]).read_bytes() == raw
    restarted = run("new", context="interactive", request={}, start=root)
    assert restarted["detail"] == "verified recovery receipt replaced by reserved new state"


@pytest.mark.evidence
@pytest.mark.parametrize("checkout", ["before-the-sweep", "local-block"])
def test_a_restart_refuses_an_inbox_the_protected_head_does_not_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkout: str
) -> None:
    """#1539: the receipt proves the sweep on the protected ref, not in this
    checkout. A checkout still before the sweep holds the swept block, and one
    with a local block holds one the head never had: the restart refuses before
    it reserves anything, then drafts once the inbox is level with the head."""
    root, state_path, worktree, terminal = _engine_completed_sweep(tmp_path, monkeypatch)
    _land_sweep(root, worktree)
    _invalidate(state_path, terminal)
    # Planned in its own process: the capture's gate owner must be proven dead (#863).
    child = (
        "import sys\nfrom pathlib import Path\nfrom triage.canonical import dumps\n"
        "from triage.engine import run\n"
        "print(dumps(run('recover', context='interactive', request={}, start=Path(sys.argv[1]))).decode(), flush=True)\n"
    )
    environment = {**os.environ, "PYTHONPATH": str(ENGINE_DIR / "lib") + os.pathsep + str(ENGINE_DIR)}
    planned = subprocess.run([sys.executable, "-c", child, str(root)], check=True, capture_output=True, text=True, env=environment)
    plan = loads_exact(planned.stdout.strip().encode())["recovery_plan"]
    request, context = _recover_approval(plan["action_core_digest"])
    assert run("recover", context="interactive", request=request, start=root, approval_context=context)["detail"] == "recovered-safe-to-restart"
    receipt = state_path.read_bytes()
    inbox = root / "docs/kit-friction-log.md"
    level = inbox.read_bytes()
    if checkout == "before-the-sweep":
        inbox.write_bytes(subprocess.run(
            ["git", "-C", str(root), "show", "HEAD^:docs/kit-friction-log.md"], check=True, capture_output=True,
            env=isolated_git_env(),
        ).stdout)
    else:
        inbox.write_bytes(level + b"\n## 2099-01-01\n\n- **Local only.** never merged.\n")
    assert parse(inbox.read_bytes())
    frozen = sorted(tmp_path.rglob("frozen_live_*"))

    held = run("new", context="interactive", request={}, start=root)
    assert held["outcome"] == "operator-held"
    assert "the protected branch head" in held["detail"] and "does not" in held["detail"]
    assert state_path.read_bytes() == receipt
    assert sorted(tmp_path.rglob("frozen_live_*")) == frozen

    # Level with the head again, the restart drafts.
    inbox.write_bytes(level)
    restarted = run("new", context="interactive", request={}, start=root)
    assert restarted["detail"] == "verified recovery receipt replaced by reserved new state"


@pytest.mark.evidence
@pytest.mark.parametrize("history", ["not-landed", "swept-twice", "block-back-in-inbox"])
def test_recover_holds_an_invalid_engine_written_completed_sweep_git_does_not_prove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, history: str
) -> None:
    """No commit, or more than one, is this run's sweep, or the swept block is
    back in the protected ref's inbox: the run stays held, bytes untouched."""
    root, state_path, worktree, terminal = _engine_completed_sweep(tmp_path, monkeypatch)
    inbox = root / "docs/kit-friction-log.md"
    if history != "not-landed":
        _land_sweep(root, worktree)
        block = next(
            decode_bytes(record["source_block"]).decode("utf-8").rstrip("\n")
            for record in terminal["frozen_snapshot"]["content"]["candidate_index"]
            if record["candidate_id"] == terminal["decisions"][0]["candidate_id"]
        )
        swept_inbox = inbox.read_text(encoding="utf-8")
        inbox.write_text(swept_inbox + "\n" + block + "\n", encoding="utf-8")
        _commit_to_main(root, "block re-added to the inbox")
        if history == "swept-twice":
            inbox.write_text(swept_inbox, encoding="utf-8")
            _commit_to_main(root, "a second commit sweeps the same block")
    raw = _invalidate(state_path, terminal)
    held = run("recover", context="interactive", request={}, start=root)
    assert held["outcome"] == "operator-held"
    assert held["detail"] == "external-attempt-absence-unproven"
    assert state_path.read_bytes() == raw


@pytest.mark.evidence
def test_recover_refuses_a_completed_state_valid_but_for_a_later_config_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#833's second reproduction: a self-consistent completed state written
    under an earlier configuration is valid for retirement, so `recover` refuses
    it as valid rather than capturing it as invalid and holding it for good."""
    root, state_path, _worktree, _terminal = _engine_completed_sweep(tmp_path, monkeypatch)
    config = root / "config/dev-model.yaml"
    config.write_text(
        config.read_text(encoding="utf-8").replace("  backend: slack\n", "  backend: email\n"),
        encoding="utf-8",
    )
    raw = state_path.read_bytes()
    with pytest.raises(TriageError, match="configuration identity mismatch"):
        canonical_state(raw, settings=load_settings(root), mode="live")
    result = run("recover", context="interactive", request={}, start=root)
    assert result["outcome"] == "operator-held"
    assert result["detail"] == "captured state is valid; recovery refused"
    assert state_path.read_bytes() == raw
    restarted = run("new", context="interactive", request={}, start=root)
    assert loads_exact(state_path.read_bytes())["phase"] == "reserved", restarted


def _plan_recover_in_child(root: Path) -> dict:
    """Run `recover` without approval in its own process, as through the CLI, so
    its gate owner is proven dead before an approval acts on the capture (#863)."""
    child = (
        "import sys\nfrom pathlib import Path\nfrom triage.canonical import dumps\n"
        "from triage.engine import run\n"
        "print(dumps(run('recover', context='interactive', request={}, start=Path(sys.argv[1]))).decode(), flush=True)\n"
    )
    environment = {**os.environ, "PYTHONPATH": str(ENGINE_DIR / "lib") + os.pathsep + str(ENGINE_DIR)}
    completed = subprocess.run([sys.executable, "-c", child, str(root)], check=True, capture_output=True, text=True, env=environment)
    return loads_exact(completed.stdout.strip().encode())


def _drop_frozen_artifact(root: Path, terminal: dict, *, drift: bool) -> None:
    """Delete the run's published frozen-inbox artifact, and with `drift` also
    change the configuration after the run finished (#859's reproduction)."""
    ArtifactStore(load_settings(root), "live").resolve(terminal["frozen_snapshot"]["path"]).unlink()
    if drift:
        config = root / "config/dev-model.yaml"
        config.write_text(
            config.read_text(encoding="utf-8").replace("  backend: slack\n", "  backend: email\n"),
            encoding="utf-8",
        )


@pytest.mark.evidence
@pytest.mark.parametrize("drift", [False, True], ids=["current-config", "config-drift"])
def test_recover_retires_a_completed_state_whose_frozen_artifact_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drift: bool
) -> None:
    """#859: `canonical_state` alone accepts a completed state whose published
    frozen artifact is gone, and the session-starting entry hard-stops on it.
    `recover` judges it with that entry's predicate, so it routes to the
    invalid-state plan, retires the finished run on exact approval, and `new`
    then starts fresh instead of the operator being sent to an entry that fails.
    With the old `canonical_state`-only judgement `recover` refused it as valid."""
    root, state_path, worktree, terminal = _engine_completed_sweep(tmp_path, monkeypatch)
    _land_sweep(root, worktree)
    _drop_frozen_artifact(root, terminal, drift=drift)
    raw = state_path.read_bytes()
    assert canonical_state(raw, settings=load_settings(root), mode="live", retiring=True)["phase"] == "completed"

    planned = _plan_recover_in_child(root)
    assert planned["outcome"] == "operator-held"
    assert planned["detail"] == "invalid state captured before parse"
    plan = planned["recovery_plan"]
    assert plan["action_core"]["action"] == "retire-terminal-invalid-state"
    assert state_path.read_bytes() == raw

    request, context = _recover_approval(plan["action_core_digest"])
    recovered = run("recover", context="interactive", request=request, start=root, approval_context=context)
    assert recovered["detail"] == "recovered-safe-to-restart"
    assert Path(plan["action_core"]["quarantine_path"]).read_bytes() == raw
    restarted = run("new", context="interactive", request={}, start=root)
    assert restarted["detail"] == "verified recovery receipt replaced by reserved new state"
    state = loads_exact(state_path.read_bytes())
    assert state["phase"] == "reserved"
    # #1575: the restart reports the draft as an ordinary `new` does.
    frozen_index = state["frozen_snapshot"]["content"]["candidate_index"]
    assert frozen_index
    assert restarted["candidate_index"] == frozen_index
    assert restarted["resume_action"] == "resume with analysis bound to the frozen candidate index"


@pytest.mark.evidence
@pytest.mark.parametrize("drift", [False, True], ids=["current-config", "config-drift"])
def test_recover_refuses_a_completed_state_whose_frozen_artifact_is_missing_and_sweep_unproven(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drift: bool
) -> None:
    """With no retirement proven, `recover` refuses the state and writes nothing,
    rather than capturing it into a held state that nothing clears. Restoring the
    artifact then lets `new` retire the completed run as before. The config-drift
    case pins that the refusal judges parsing as a retiring entry does."""
    root, state_path, _worktree, terminal = _engine_completed_sweep(tmp_path, monkeypatch)
    frozen = ArtifactStore(load_settings(root), "live").resolve(terminal["frozen_snapshot"]["path"])
    frozen_raw = frozen.read_bytes()
    _drop_frozen_artifact(root, terminal, drift=drift)
    raw = state_path.read_bytes()
    state_dir = state_path.parent
    entries_before = sorted(path.name for path in state_dir.iterdir())

    refused = run("recover", context="interactive", request={}, start=root)
    assert refused["outcome"] == "operator-held"
    assert refused["detail"] == "state fails the session-starting checks and no retirement is proven; recovery refused"
    assert refused["resume_action"] == "restore the published frozen snapshot artifact, or land the run's sweep, then retry"
    assert state_path.read_bytes() == raw
    assert sorted(path.name for path in state_dir.iterdir()) == entries_before

    frozen.write_bytes(frozen_raw)
    restarted = run("new", context="interactive", request={}, start=root)
    assert "single-writer gate" not in str(restarted.get("detail")), restarted
    assert loads_exact(state_path.read_bytes())["phase"] == "reserved"


@pytest.mark.evidence
def test_state_action_plan_preserves_a_completed_state_whose_retirement_is_unproven(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dead-owner plan keeps the pre-#859 answer for a state that passes state
    validation and fails only the artifact check with no retirement proven: it
    preserves the state rather than returning a terminal hold."""
    from triage.gate import acquire
    from triage.model import repository_identity
    from triage.recovery import capture_state_present, state_action_plan

    root, _state_path, _worktree, terminal = _engine_completed_sweep(tmp_path, monkeypatch)
    _drop_frozen_artifact(root, terminal, drift=False)
    settings = load_settings(root)
    store = ArtifactStore(settings, "live")
    lease = acquire(store, repository_identity=repository_identity(settings), config_fingerprint=settings.fingerprint, run_identity=None)
    try:
        captured = capture_state_present(store, settings, require_terminated=False, publish=False)
        plan = state_action_plan(store, settings, captured)
    finally:
        lease.release()
    assert plan["held"] is None
    assert plan["action_core"]["action"] == "preserve-valid-state-and-quarantine-old-gate"


@pytest.mark.evidence
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads a mode-000 file")
def test_recover_judges_a_completed_state_with_an_unreadable_frozen_artifact_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unreadable frozen artifact makes the completed state invalid for
    recovery rather than an OSError that escapes `recover` with its gate held."""
    root, state_path, worktree, terminal = _engine_completed_sweep(tmp_path, monkeypatch)
    _land_sweep(root, worktree)
    frozen = ArtifactStore(load_settings(root), "live").resolve(terminal["frozen_snapshot"]["path"])
    raw = state_path.read_bytes()
    frozen.chmod(0)
    try:
        planned = _plan_recover_in_child(root)
    finally:
        frozen.chmod(0o600)
    assert planned["outcome"] == "operator-held"
    assert planned["detail"] == "invalid state captured before parse"
    assert planned["recovery_plan"]["action_core"]["action"] == "retire-terminal-invalid-state"
    assert state_path.read_bytes() == raw


@pytest.mark.evidence
def test_recover_routes_a_completed_state_whose_forge_prefix_check_fails_to_the_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The forge half of the session-starting predicate reaches `recover`: with
    the frozen artifact intact and the forge-prefix check failing, the completed
    state routes to the invalid-state plan instead of being refused as valid."""
    from triage import engine as triage_engine

    root, state_path, worktree, terminal = _engine_completed_sweep(tmp_path, monkeypatch)
    _land_sweep(root, worktree)
    assert terminal.get("finalization_operations")
    raw = state_path.read_bytes()

    def mismatch(*_args: object, **_kwargs: object) -> None:
        raise TriageError("forge predecessor binding mismatch", outcome="operator-held")

    monkeypatch.setattr(triage_engine, "_validate_forge_prefix", mismatch)
    held = run("recover", context="interactive", request={}, start=root)
    assert held["outcome"] == "operator-held"
    assert held["detail"] == "invalid state captured before parse"
    assert held["recovery_plan"]["action_core"]["action"] == "retire-terminal-invalid-state"
    assert state_path.read_bytes() == raw


@pytest.mark.evidence
def test_recover_refusal_of_a_forge_prefix_failure_does_not_send_the_operator_to_the_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1001: a completed state whose frozen artifact is intact but whose
    forge-prefix check fails, with no retirement proven, is refused unwritten
    with a resume action naming the forge operations, not the artifact."""
    from triage import engine as triage_engine

    root, state_path, _worktree, terminal = _engine_completed_sweep(tmp_path, monkeypatch)
    assert ArtifactStore(load_settings(root), "live").resolve(terminal["frozen_snapshot"]["path"]).exists()
    raw = state_path.read_bytes()
    state_dir = state_path.parent
    entries_before = sorted(path.name for path in state_dir.iterdir())

    def mismatch(*_args: object, **_kwargs: object) -> None:
        raise TriageError("forge predecessor binding mismatch", outcome="operator-held")

    monkeypatch.setattr(triage_engine, "_validate_forge_prefix", mismatch)
    refused = run("recover", context="interactive", request={}, start=root)
    assert refused["outcome"] == "operator-held"
    assert refused["detail"] == "state fails the session-starting checks and no retirement is proven; recovery refused"
    assert refused["resume_action"] == "reconcile the state's recorded forge operations with the forge, or land the run's sweep, then retry"
    assert "frozen snapshot artifact" not in refused["resume_action"]
    assert state_path.read_bytes() == raw
    assert sorted(path.name for path in state_dir.iterdir()) == entries_before


@pytest.mark.evidence
def test_recover_takes_the_first_parent_merge_commit_of_a_merge_landed_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sweep landed by a merge commit moves the block in both the branch
    commit and the merge; only the first-parent walk makes the merge the one
    candidate, so the run retires rather than being held as ambiguous."""
    root, state_path, worktree, terminal = _engine_completed_sweep(tmp_path, monkeypatch)
    git(root, "checkout", "-q", "-b", "sweep-branch")
    branch_commit = _land_sweep(root, worktree)
    git(root, "checkout", "-q", "main")
    git(root, "merge", "-q", "--no-ff", "-m", "Merge the sweep", "sweep-branch")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    merge = git(root, "rev-parse", "HEAD")
    assert git(root, "rev-parse", f"{merge}^2") == branch_commit
    _invalidate(state_path, terminal)
    plan = run("recover", context="interactive", request={}, start=root)["recovery_plan"]
    assert plan["action_core"]["action"] == "retire-terminal-invalid-state"
    assert plan["action_core"]["terminal_evidence"]["merge_commit"] == merge


@pytest.mark.evidence
def test_a_stale_gate_plan_preserves_a_finished_sweep_valid_but_for_a_later_config_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1272: a completed archive-sweep state whose sweep landed, captured over a
    gate, differs from the current configuration only in its fingerprint. The plan
    preserves it for the session-starting entry to retire, rather than retiring it
    as an invalid state or holding it."""
    from triage.gate import acquire
    from triage.model import repository_identity
    from triage.recovery import capture_state_present, state_action_plan

    root, state_path, worktree, _terminal = _engine_completed_sweep(tmp_path, monkeypatch)
    _land_sweep(root, worktree)
    config = root / "config/dev-model.yaml"
    before = config.read_text(encoding="utf-8")
    after = before.replace("  backend: slack\n", "  backend: email\n")
    assert after != before
    config.write_text(after, encoding="utf-8")
    settings = load_settings(root)
    raw = state_path.read_bytes()
    with pytest.raises(TriageError, match="configuration identity mismatch"):
        canonical_state(raw, settings=settings, mode="live")
    store = ArtifactStore(settings, "live")
    lease = acquire(store, repository_identity=repository_identity(settings), config_fingerprint=settings.fingerprint, run_identity=None)
    try:
        capture = capture_state_present(store, settings, require_terminated=False, publish=False)
        plan = state_action_plan(store, settings, capture)
    finally:
        lease.release()
    assert plan["held"] is None
    assert plan["action_core"]["action"] == "preserve-valid-state-and-quarantine-old-gate"
    assert state_path.read_bytes() == raw


@pytest.mark.evidence
def test_recover_looks_for_the_sweep_only_after_the_runs_draft_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same entry was swept once and put back before this run drafted: that
    earlier commit is not this run's sweep, so only the one after the draft head
    counts and the run retires."""
    root, state_path, worktree, terminal = _engine_completed_sweep(tmp_path, monkeypatch, swept_before_draft=True)
    sweep = _land_sweep(root, worktree)
    _invalidate(state_path, terminal)
    plan = run("recover", context="interactive", request={}, start=root)["recovery_plan"]
    assert plan["action_core"]["action"] == "retire-terminal-invalid-state"
    assert plan["action_core"]["terminal_evidence"]["merge_commit"] == sweep


@pytest.mark.evidence
def test_recover_holds_when_the_runs_draft_head_is_not_on_the_protected_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A recorded draft head the protected ref does not contain bounds nothing,
    so the state stays held even though a sweep is on the ref."""
    root, state_path, worktree, terminal = _engine_completed_sweep(tmp_path, monkeypatch)
    git(root, "checkout", "-q", "-b", "elsewhere")
    git(root, "commit", "-q", "--allow-empty", "-m", "never merged")
    foreign = git(root, "rev-parse", "HEAD")
    git(root, "checkout", "-q", "main")
    _land_sweep(root, worktree)
    moved = deepcopy(terminal)
    moved["run_identity"]["protected_branch_head"] = foreign
    raw = _invalidate(state_path, moved)
    held = run("recover", context="interactive", request={}, start=root)
    assert held["detail"] == "external-attempt-absence-unproven"
    assert state_path.read_bytes() == raw


# #1474: a sweep PR that needed a fix commit. The engine's `pr-watch` reads the
# moved head back `ambiguous`, so `resume` holds for good; `recover` with the forge
# enabled retires the state once the forge reads the PR back merged and git proves
# the sweep landed.
_MERGED_PLAN_CHILD = r'''
import json, sys
from pathlib import Path
from triage.canonical import dumps
from triage.engine import run
from triage.providers import FakeForge
forge = None
if sys.argv[2] != "null":
    forge = FakeForge([])
    forge.pull_request_read_back = json.loads(sys.argv[2])
print(dumps(run("recover", context="interactive", request={}, start=Path(sys.argv[1]), forge=forge)).decode(), flush=True)
'''


def _plan_merged_in_own_process(root: Path, read_back: dict | None) -> dict:
    """Plan `recover` in its own process, as the CLI does, so a later approval can
    prove the planning gate's owner dead (#863)."""
    import json

    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ENGINE_DIR / "lib") + os.pathsep + str(ENGINE_DIR)
    completed = subprocess.run(
        [sys.executable, "-c", _MERGED_PLAN_CHILD, str(root), json.dumps(read_back) if read_back is not None else "null"],
        check=True, capture_output=True, text=True, env=environment,
    )
    return loads_exact(completed.stdout.strip().encode())


class _CreatingTracker:
    """A tracker that files each approved payload as its own issue and reads it
    back exactly, as `GitHubTrackerProvider` does on a clean create."""

    def __init__(self) -> None:
        self.created: list[dict] = []

    def search(self, destination: dict, marker: str) -> list[dict]:
        return []

    def create(self, destination: dict, payload: dict) -> ProviderObservation:
        number = 100 + len(self.created)
        marker = next(line for line in payload["body"].splitlines() if "triage-payload:" in line)
        record = {
            "identifier": f"https://github.com/topij/agentic-dev-kit/issues/{number}",
            "payload": payload, "payload_digest": digest(payload), "marker": marker, "destination": destination,
        }
        self.created.append(record)
        return ProviderObservation("verified", {"number": number}, record, "created-and-read-back")


class _LosingTracker(_CreatingTracker):
    """Files every payload, but answers the create at index `lost` `ambiguous`,
    as a lost response does; a later search reads the issue back exactly, so the
    next `resume` reconciles it to `verified` (#1568)."""

    def __init__(self, lost: int) -> None:
        super().__init__()
        self.lost = lost

    def search(self, destination: dict, marker: str) -> list[dict]:
        return [record for record in self.created if record["marker"] == marker]

    def create(self, destination: dict, payload: dict) -> ProviderObservation:
        observed = super().create(destination, payload)
        if len(self.created) - 1 == self.lost:
            return ProviderObservation("ambiguous", None, None)
        return observed


def _stuck_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, filed: int = 0, watch: str = "ambiguous", lost: int | None = None
) -> dict:
    """Finalize to a pull request whose head then moved: the state `resume` cannot leave.

    `filed` adds that many inbox blocks and approves each one, so the run files
    a tracker ticket for each before it finalizes and its top-level `attempts`
    log holds the engine's own `attempting`/`verified` pair per create (#1542).
    `lost` answers that create `ambiguous` instead: the run holds, and the next
    `resume` reads the ticket back, reconciles it to `verified` and finalizes,
    leaving `attempting`/`ambiguous`/`verified` for it in the log (#1568).
    `watch="unsettled"` instead leaves the watch waiting on checks at the
    engine's own head, and its `merged` read-back is a merge at that head (#1568).
    """
    root = repository(tmp_path)
    if filed:
        inbox = root / "docs/kit-friction-log.md"
        inbox.write_bytes(inbox.read_bytes() + b"".join(
            f"\n- **Filed defect {index}.** detail {index}.\n".encode() for index in range(1, filed + 1)
        ))
        git(root, "commit", "-q", "-am", "add the blocks the run will file")
        git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(state_root))
    draft_request, candidate_id = proposal_request(root)
    run("new", context="interactive", request=draft_request, start=root)
    state_path = state_root / "triage/triage-pipeline-state_live.json"
    presented = loads_exact(state_path.read_bytes())
    filed_ids = [item.candidate_id for item in parse((root / "docs/kit-friction-log.md").read_bytes())][-filed:] if filed else []
    command = f"archive {candidate_id}" + (f"\napprove {' '.join(filed_ids)}" if filed_ids else "")
    request, context = approval(presented, command)
    worktree = tmp_path / "isolated-finalize"
    shutil.copytree(root, worktree)
    branch = finalize_branch(presented)
    base = git(root, "rev-parse", "HEAD")
    tree, commit, fixed = "1" * 40, "2" * 40, "3" * 40
    pr_url = "https://github.com/topij/agentic-dev-kit/pull/999"
    paths = ["docs/kit-friction-log-archive.md", "docs/kit-friction-log.md"]
    pr_read_back = {"url": pr_url, "baseRefName": "main", "headRefName": branch, "isDraft": False, "files": paths}
    forge = FakeForge([
        verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "head": base, "tree": "0" * 40}),
        verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "commit": commit, "tree": tree, "subject": "docs(triage): graduate friction-log entries", "paths": paths}),
        verified({"repository": "topij/agentic-dev-kit", "base": base, "branch": branch, "worktree": str(worktree), "remote_head": commit, "tree": tree}),
        verified({**pr_read_back, "headRefOid": commit}),
        # What `GitHubForge` returns when the head moved under the watch, or
        # while checks are still pending at the engine's own head.
        ProviderObservation("ambiguous", native_watch_receipt(pr_url, fixed), {**pr_read_back, "headRefOid": fixed})
        if watch == "ambiguous"
        else ProviderObservation("unsettled", {**native_watch_receipt(pr_url, commit), "converged": False}, {**pr_read_back, "headRefOid": commit, "mergedAt": None}),
    ])
    tracker = (_CreatingTracker() if lost is None else _LosingTracker(lost)) if filed else None
    held = run(
        "resume", context="interactive", request={**request, "finalize": True, "worktree": str(worktree)},
        start=root, approval_context=context, forge=forge, tracker=tracker,
    )
    assert held["outcome"] == "operator-held"
    if lost is not None:
        # Held on the lost create, before any forge write; the next `resume`
        # reconciles it and finalizes with the same forge queue.
        assert [item["status"] for item in loads_exact(state_path.read_bytes())["operations"]][-1] == "ambiguous"
        assert {name for name, _ in forge.calls} <= {"authority:protected-head"}
        held = run(
            "resume", context="interactive", request={"finalize": True, "worktree": str(worktree)},
            start=root, forge=forge, tracker=tracker,
        )
        assert held["outcome"] == "operator-held"
    if watch == "unsettled":
        # The ordinary wait for checks on an open pull request: the next finalize
        # run polls it again, and nothing names `recover` (#1568 review F1).
        assert held["waiting_on"] == "finalize"
        assert "recover" not in held["resume_action"]
    raw = state_path.read_bytes()
    state = loads_exact(raw)
    assert state["phase"] == "forge-finalize"
    assert [(item["kind"], item["status"]) for item in state["finalization_operations"]][-1] == ("pr-watch", watch)
    merged_head = fixed if watch == "ambiguous" else commit
    return {
        "root": root, "worktree": worktree, "state_path": state_path, "raw": raw, "commit": commit, "filed_ids": filed_ids,
        "fixed": fixed, "merged": {**pr_read_back, "headRefOid": merged_head, "mergedAt": "2026-11-18T10:00:00Z", "merged": True},
    }


def _land_fixed_sweep(stuck: dict) -> str:
    """Merge the (fixed) sweep into the protected branch as one commit."""
    root, worktree = stuck["root"], stuck["worktree"]
    for name in ("docs/kit-friction-log.md", "docs/kit-friction-log-archive.md"):
        (root / name).write_bytes((worktree / name).read_bytes())
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "docs(triage): graduate friction-log entries (#999)")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    return git(root, "rev-parse", "HEAD")


@pytest.mark.evidence
def test_recover_retires_a_stuck_sweep_whose_fixed_pull_request_merged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stuck = _stuck_sweep(tmp_path, monkeypatch)
    root, state_path, raw = stuck["root"], stuck["state_path"], stuck["raw"]
    # `resume` has no way out: the moved head reads back ambiguous every time.
    resumed = run("resume", context="interactive", request={"finalize": True}, start=root, forge=FakeForge([]))
    assert resumed["outcome"] == "operator-held"
    raw = state_path.read_bytes()
    assert [(item["kind"], item["status"]) for item in loads_exact(raw)["finalization_operations"]][-1] == ("pr-watch", "ambiguous")
    # Without the forge, `recover` cannot prove the merge and names the flag.
    unforged = run("recover", context="interactive", request={}, start=root)
    assert unforged["detail"] == "sweep pull request watch cannot complete and its merged sweep is not proven; recovery refused"
    assert "--enable-github-forge" in unforged["resume_action"]
    assert state_path.read_bytes() == raw
    # The forge says merged, but git has no sweep commit yet.
    unlanded = _plan_merged_in_own_process(root, stuck["merged"])
    assert unlanded["detail"] == "sweep pull request watch cannot complete and its merged sweep is not proven; recovery refused"
    assert state_path.read_bytes() == raw
    sweep = _land_fixed_sweep(stuck)
    planned = _plan_merged_in_own_process(root, stuck["merged"])
    assert (planned["outcome"], planned["waiting_on"]) == ("operator-held", "recovery-approval")
    assert planned["detail"] == "merged sweep state captured for retirement"
    plan = planned["recovery_plan"]
    assert plan["action_core"]["action"] == "retire-merged-sweep-state"
    evidence = plan["action_core"]["merged_sweep_evidence"]
    assert evidence["merge_commit"] == sweep
    assert evidence["merge_commit_source"] == "found-in-git"
    assert evidence["merge_commit_reachable_from"] == "refs/remotes/origin/main"
    assert (evidence["engine_head"], evidence["merged_head"]) == (stuck["commit"], stuck["fixed"])
    assert evidence["swept_candidates"] == ["TRI-01"]
    assert state_path.read_bytes() == raw
    core_digest = plan["action_core_digest"]
    supplied = {"decision": "approve", "source": "current-session", "approver_identity": "operator", "core_digest": core_digest}
    context = ApprovalContext("current-session", "operator", {"decision": "approve", "approver_identity": "operator", "core_digest": core_digest})
    # The approving rerun must read the same merged pull request to rebuild the digest.
    unforged_approval = run("recover", context="interactive", request={"recovery_approval": supplied}, start=root, approval_context=context)
    assert unforged_approval["outcome"] == "operator-held"
    assert state_path.read_bytes() == raw
    forge = FakeForge([])
    forge.pull_request_read_back = stuck["merged"]
    recovered = run("recover", context="interactive", request={"recovery_approval": supplied}, start=root, approval_context=context, forge=forge)
    assert recovered["outcome"] == "operator-held"
    assert loads_exact(state_path.read_bytes())["kind"] == "recovered-safe-to-restart"
    retained = Path(plan["action_core"]["quarantine_path"])
    assert retained.read_bytes() == raw
    restarted = run("new", context="interactive", request={}, start=root)
    assert restarted["detail"] == "verified recovery receipt replaced by reserved new state"
    assert loads_exact(state_path.read_bytes())["phase"] == "reserved"


# The keys of a top-level tracker attempt, as `_advance_tracker_batch` in
# `triage/engine.py` writes them. It carries no `intent_digest`: an attempt and
# its answer share `candidate_id` and `proposal_digest` (#1542).
ENGINE_TRACKER_ATTEMPT_KEYS = {
    "candidate_id", "decision", "destination", "marker", "proposal_digest", "read_back",
    "response", "returned_identifier", "search_read_back", "status", "verified_route",
}


@pytest.mark.evidence
def test_recover_retires_a_stuck_sweep_that_filed_tracker_tickets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1542: a stuck sweep that filed tickets is in the #1474 shape. Its
    top-level `attempts` log, written by the engine itself (#837), pairs each
    create by `candidate_id` and `proposal_digest`, never by `intent_digest`."""
    from triage.recovery import merged_sweep_shape

    stuck = _stuck_sweep(tmp_path, monkeypatch, filed=6)
    root, state_path, raw = stuck["root"], stuck["state_path"], stuck["raw"]
    state = loads_exact(raw)
    # The shape the engine writes, asserted so a writer change cannot turn this
    # test green for another reason.
    assert [(item["candidate_id"], item["status"]) for item in state["operations"]] == [
        (candidate_id, "verified") for candidate_id in stuck["filed_ids"]
    ]
    attempts = state["attempts"]
    assert [item["status"] for item in attempts] == ["attempting", "verified"] * 6
    assert all(set(item) == ENGINE_TRACKER_ATTEMPT_KEYS for item in attempts)
    for attempting, answer in zip(attempts[::2], attempts[1::2], strict=True):
        assert (attempting["candidate_id"], attempting["proposal_digest"]) == (answer["candidate_id"], answer["proposal_digest"])
    assert [
        (item["kind"], item["status"]) for item in state["finalization_operations"]
    ] == [("branch-create", "verified"), ("commit", "verified"), ("push", "verified"), ("pull-request", "verified"), ("pr-watch", "ambiguous")]
    assert merged_sweep_shape(state) == {
        "pull_request": stuck["merged"]["url"], "branch": stuck["merged"]["headRefName"], "engine_head": stuck["commit"],
    }
    sweep = _land_fixed_sweep(stuck)
    planned = _plan_merged_in_own_process(root, stuck["merged"])
    assert planned["detail"] == "merged sweep state captured for retirement"
    plan = planned["recovery_plan"]
    assert plan["action_core"]["action"] == "retire-merged-sweep-state"
    evidence = plan["action_core"]["merged_sweep_evidence"]
    assert evidence["merge_commit"] == sweep
    assert sorted(evidence["swept_candidates"]) == sorted(["TRI-01", *stuck["filed_ids"]])
    assert state_path.read_bytes() == raw
    core_digest = plan["action_core_digest"]
    supplied = {"decision": "approve", "source": "current-session", "approver_identity": "operator", "core_digest": core_digest}
    context = ApprovalContext("current-session", "operator", {"decision": "approve", "approver_identity": "operator", "core_digest": core_digest})
    forge = FakeForge([])
    forge.pull_request_read_back = stuck["merged"]
    recovered = run("recover", context="interactive", request={"recovery_approval": supplied}, start=root, approval_context=context, forge=forge)
    assert recovered["outcome"] == "operator-held"
    assert loads_exact(state_path.read_bytes())["kind"] == "recovered-safe-to-restart"
    assert Path(plan["action_core"]["quarantine_path"]).read_bytes() == raw


@pytest.mark.evidence
@pytest.mark.parametrize("change", ["unmerged", "merged-without-time", "other-pull-request", "other-base", "other-branch"])
def test_recover_refuses_a_stuck_sweep_the_forge_does_not_show_merged_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """Only a merge into the protected branch of this run's own pull request
    retires the state; anything else leaves it."""
    stuck = _stuck_sweep(tmp_path, monkeypatch)
    _land_fixed_sweep(stuck)
    read_back = dict(stuck["merged"])
    if change == "unmerged":
        read_back.update(merged=False, mergedAt=None)
    elif change == "merged-without-time":
        read_back["mergedAt"] = None
    elif change == "other-pull-request":
        read_back["url"] = "https://github.com/topij/agentic-dev-kit/pull/1000"
    elif change == "other-base":
        read_back["baseRefName"] = "release"
    else:
        read_back["headRefName"] = "chore/someone-else"
    refused = _plan_merged_in_own_process(stuck["root"], read_back)
    assert refused["detail"] == "sweep pull request watch cannot complete and its merged sweep is not proven; recovery refused"
    assert "recovery_plan" not in refused or refused["recovery_plan"] is None
    assert stuck["state_path"].read_bytes() == stuck["raw"]


@pytest.mark.evidence
@pytest.mark.parametrize("change", [
    "phase", "tracker-unverified", "notification-unverified", "attempt-unsettled", "push-unverified",
    "branch-create-attempt-unsettled", "commit-attempt-unsettled", "push-attempt-unsettled",
    "pull-request-attempt-unsettled", "no-tail", "watch-verified", "watch-unsettled", "tail-out-of-order",
    "engine-head-not-a-sha",
])
def test_merged_sweep_shape_reads_only_a_stuck_sweep_with_every_write_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The state alone decides whether `recover` reads the forge at all: every
    tracker, notification and writing forge operation verified, and after them
    only `pr-watch`/`merge-read-back`, the last never verified."""
    from triage.recovery import merged_sweep_shape

    stuck = _stuck_sweep(tmp_path, monkeypatch)
    state = loads_exact(stuck["raw"])
    assert merged_sweep_shape(state) == {
        "pull_request": stuck["merged"]["url"], "branch": stuck["merged"]["headRefName"], "engine_head": stuck["commit"],
    }
    operations = state["finalization_operations"]
    if change == "phase":
        state["phase"] = "archive-sweep"
    elif change == "tracker-unverified":
        state["operations"] = [{"status": "ambiguous"}]
    elif change == "notification-unverified":
        state["notification_operations"] = [{"status": "ambiguous"}]
    elif change.endswith("-attempt-unsettled"):
        index = ["branch-create", "commit", "push", "pull-request"].index(change.removesuffix("-attempt-unsettled"))
        operations[index]["attempts"] = [*operations[index]["attempts"], {"status": "attempting", "intent_digest": "x"}]
    elif change == "watch-unsettled":
        operations[-1]["status"] = "unsettled"
    elif change == "attempt-unsettled":
        state["attempts"] = [*state["attempts"], {"status": "attempting", "intent_digest": "x"}]
    elif change == "push-unverified":
        operations[2]["status"] = "ambiguous"
    elif change == "no-tail":
        del operations[4:]
    elif change == "watch-verified":
        operations[-1]["status"] = "verified"
    elif change == "tail-out-of-order":
        operations[-1]["kind"] = "merge-read-back"
    else:
        operations[3]["read_back"]["headRefOid"] = "not-a-sha"
    assert merged_sweep_shape(state) is None


@pytest.mark.evidence
@pytest.mark.parametrize("failure", [OSError("gh not found"), RuntimeError("client failed")], ids=["oserror", "runtime"])
def test_a_forge_read_that_fails_any_way_refuses_and_releases_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    """A forge read that raises is a held refusal, and the gate is released, so the
    next `recover` plans normally (#1505 review round 2, F2)."""
    stuck = _stuck_sweep(tmp_path, monkeypatch)
    _land_fixed_sweep(stuck)

    class Failing(FakeForge):
        def authority(self, action: str, request: dict) -> dict:
            if action == "pull-request-read-back":
                raise failure
            return super().authority(action, request)

    refused = run("recover", context="interactive", request={}, start=stuck["root"], forge=Failing([]))
    assert refused["outcome"] == "operator-held"
    assert "pull-request read-back failed" in refused["detail"]
    assert stuck["state_path"].read_bytes() == stuck["raw"]
    planned = _plan_merged_in_own_process(stuck["root"], stuck["merged"])
    assert planned["detail"] == "merged sweep state captured for retirement"


@pytest.mark.evidence
def test_the_captured_plan_decides_the_recover_wording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the forge's answer changes between the decision read and the captured
    plan, the result is worded from the captured plan (#1505 review round 2, F1)."""
    stuck = _stuck_sweep(tmp_path, monkeypatch)
    _land_fixed_sweep(stuck)

    class Flipping(FakeForge):
        reads = 0

        def authority(self, action: str, request: dict) -> dict:
            if action == "pull-request-read-back":
                Flipping.reads += 1
                if Flipping.reads > 1:
                    return {**stuck["merged"], "merged": False, "mergedAt": None}
            return super().authority(action, request)

    forge = Flipping([])
    forge.pull_request_read_back = stuck["merged"]
    result = run("recover", context="interactive", request={}, start=stuck["root"], forge=forge)
    assert result["recovery_plan"]["action_core"]["action"] == "preserve-valid-state-and-quarantine-old-gate"
    assert result["detail"] != "merged sweep state captured for retirement"


@pytest.mark.evidence
@pytest.mark.parametrize(
    ("landed", "merged_at"),
    [(False, None), (True, None), (True, "2026-11-18T10:00:00Z")],
    ids=["sweep-not-in-git", "sweep-in-git", "sweep-in-git-merged-false-with-time"],
)
def test_recover_still_names_resume_for_a_watch_waiting_on_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, landed: bool, merged_at: str | None
) -> None:
    """An `unsettled` watch on a pull request the forge reads back as still open
    is the ordinary wait for checks, which `resume` retries, so `recover` refuses
    it as valid and names `resume` (#1505 review F1). The forge decides, not git:
    even with the sweep's blocks already on the protected branch an open pull
    request keeps the state (#1568). `recover` only reads the forge."""
    stuck = _stuck_sweep(tmp_path, monkeypatch, watch="unsettled")
    if landed:
        _land_fixed_sweep(stuck)
    forge = FakeForge([])
    # `merged: false` with a `mergedAt` is not a merge: each of the two fields
    # refuses on its own.
    forge.pull_request_read_back = {**stuck["merged"], "merged": False, "mergedAt": merged_at}
    refused = run("recover", context="interactive", request={}, start=stuck["root"], forge=forge)
    assert (refused["detail"], refused["resume_action"]) == ("captured state is valid; recovery refused", "resume")
    assert refused.get("recovery_plan") is None
    assert forge.calls and {name for name, _ in forge.calls} == {"authority:pull-request-read-back"}
    assert stuck["state_path"].read_bytes() == stuck["raw"]


@pytest.mark.evidence
def test_recover_without_the_forge_names_its_route_for_a_watch_waiting_on_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the forge an open and a merged pull request look the same, so the
    refusal names `resume` and the forge-enabled `recover` (#1568)."""
    stuck = _stuck_sweep(tmp_path, monkeypatch, watch="unsettled")
    refused = run("recover", context="interactive", request={}, start=stuck["root"])
    assert refused["detail"] == "captured state is valid; recovery refused"
    assert refused["resume_action"].startswith("resume;")
    assert "--enable-github-forge" in refused["resume_action"]
    assert stuck["state_path"].read_bytes() == stuck["raw"]


@pytest.mark.evidence
def test_recover_retires_a_sweep_merged_while_its_watch_was_unsettled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1568: the operator merged the sweep pull request at the engine's own head
    (a squash merge) before a `resume` persisted the terminal receipt. Every
    `resume` re-records the watch `unsettled`, so `recover` with the forge retires
    the state on the same forge and git proofs as a stuck sweep."""
    stuck = _stuck_sweep(tmp_path, monkeypatch, watch="unsettled")
    root, state_path = stuck["root"], stuck["state_path"]
    state = loads_exact(stuck["raw"])
    # The held state the issue reports, asserted so a writer change cannot turn
    # this test green for another reason.
    assert state["phase"] == "forge-finalize"
    assert [(item["kind"], item["status"]) for item in state["finalization_operations"]] == [
        ("branch-create", "verified"), ("commit", "verified"), ("push", "verified"), ("pull-request", "verified"), ("pr-watch", "unsettled"),
    ]
    sweep = _land_fixed_sweep(stuck)
    # What `GitHubForge` records on the merged pull request: `pr_watch.py` lists
    # `PR state is MERGED` as a blocker, so the receipt is not terminal.
    merged_receipt = {**native_watch_receipt(stuck["merged"]["url"], stuck["commit"]), "mergeable": False, "merge_blockers": ["PR state is MERGED"]}
    merged_watch = {key: value for key, value in stuck["merged"].items() if key != "merged"}
    resumed = run(
        "resume", context="interactive", request={"finalize": True}, start=root,
        forge=FakeForge([ProviderObservation("unsettled", merged_receipt, merged_watch)]),
    )
    assert resumed["outcome"] == "operator-held"
    assert resumed["waiting_on"] == "reconciliation"
    assert "recover" in resumed["resume_action"] and "--enable-github-forge" in resumed["resume_action"]
    raw = state_path.read_bytes()
    assert [(item["kind"], item["status"]) for item in loads_exact(raw)["finalization_operations"]][-1] == ("pr-watch", "unsettled")
    planned = _plan_merged_in_own_process(root, stuck["merged"])
    assert (planned["outcome"], planned["waiting_on"]) == ("operator-held", "recovery-approval")
    assert planned["detail"] == "merged sweep state captured for retirement"
    plan = planned["recovery_plan"]
    assert plan["action_core"]["action"] == "retire-merged-sweep-state"
    evidence = plan["action_core"]["merged_sweep_evidence"]
    assert evidence["merge_commit"] == sweep
    assert evidence["engine_head"] == evidence["merged_head"] == stuck["commit"]
    assert evidence["swept_candidates"] == ["TRI-01"]
    assert state_path.read_bytes() == raw
    core_digest = plan["action_core_digest"]
    supplied = {"decision": "approve", "source": "current-session", "approver_identity": "operator", "core_digest": core_digest}
    context = ApprovalContext("current-session", "operator", {"decision": "approve", "approver_identity": "operator", "core_digest": core_digest})
    forge = FakeForge([])
    forge.pull_request_read_back = stuck["merged"]
    recovered = run("recover", context="interactive", request={"recovery_approval": supplied}, start=root, approval_context=context, forge=forge)
    assert recovered["outcome"] == "operator-held"
    assert loads_exact(state_path.read_bytes())["kind"] == "recovered-safe-to-restart"
    assert Path(plan["action_core"]["quarantine_path"]).read_bytes() == raw
    restarted = run("new", context="interactive", request={}, start=root)
    assert restarted["detail"] == "verified recovery receipt replaced by reserved new state"


@pytest.mark.evidence
def test_recover_retires_a_merged_unsettled_watch_whose_run_reconciled_a_tracker_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1568, second fix: the adopter's run filed two tickets, the second create
    answered `ambiguous`, and a later `resume` read it back and reconciled it to
    `verified` before finalizing. Its watch was left `unsettled` and the sweep
    pull request merged. The reconciled create's three log entries are settled,
    so `recover` with the forge retires the state on the #1569 proofs."""
    stuck = _stuck_sweep(tmp_path, monkeypatch, filed=2, watch="unsettled", lost=1)
    root, state_path, raw = stuck["root"], stuck["state_path"], stuck["raw"]
    state = loads_exact(raw)
    # The adopter's log, written by the engine itself, asserted so a writer
    # change cannot turn this test green for another reason.
    first, second = stuck["filed_ids"]
    assert [(item["candidate_id"], item["status"]) for item in state["attempts"]] == [
        (first, "attempting"), (first, "verified"),
        (second, "attempting"), (second, "ambiguous"), (second, "verified"),
    ]
    assert all(set(item) == ENGINE_TRACKER_ATTEMPT_KEYS for item in state["attempts"])
    reconciled = state["attempts"][-1]
    assert reconciled["verified_route"] == "ambiguous-response-then-exact-read-back"
    assert len({(item["candidate_id"], item["proposal_digest"]) for item in state["attempts"][2:]}) == 1
    assert state["verified_tracker_identifiers"] == [state["attempts"][1]["returned_identifier"], reconciled["returned_identifier"]]
    assert [(item["kind"], item["status"]) for item in state["finalization_operations"]] == [
        ("branch-create", "verified"), ("commit", "verified"), ("push", "verified"), ("pull-request", "verified"), ("pr-watch", "unsettled"),
    ]
    sweep = _land_fixed_sweep(stuck)
    planned = _plan_merged_in_own_process(root, stuck["merged"])
    assert (planned["outcome"], planned["waiting_on"]) == ("operator-held", "recovery-approval")
    assert planned["detail"] == "merged sweep state captured for retirement"
    plan = planned["recovery_plan"]
    assert plan["action_core"]["action"] == "retire-merged-sweep-state"
    evidence = plan["action_core"]["merged_sweep_evidence"]
    assert evidence["merge_commit"] == sweep
    assert evidence["verified_tracker_identifiers"] == state["verified_tracker_identifiers"]
    assert sorted(evidence["swept_candidates"]) == sorted(["TRI-01", first, second])
    assert state_path.read_bytes() == raw
    core_digest = plan["action_core_digest"]
    supplied = {"decision": "approve", "source": "current-session", "approver_identity": "operator", "core_digest": core_digest}
    context = ApprovalContext("current-session", "operator", {"decision": "approve", "approver_identity": "operator", "core_digest": core_digest})
    forge = FakeForge([])
    forge.pull_request_read_back = stuck["merged"]
    recovered = run("recover", context="interactive", request={"recovery_approval": supplied}, start=root, approval_context=context, forge=forge)
    assert recovered["outcome"] == "operator-held"
    assert loads_exact(state_path.read_bytes())["kind"] == "recovered-safe-to-restart"
    assert Path(plan["action_core"]["quarantine_path"]).read_bytes() == raw


@pytest.mark.evidence
@pytest.mark.parametrize("change", [
    "none", "answer-failed", "reconciled-twice", "failed-then-ambiguous",
    "trailing-attempting", "trailing-ambiguous", "trailing-failed", "trailing-reconciliation-ambiguous",
    "identifier-not-listed", "identifiers-not-a-list", "identifiers-not-strings", "identifier-not-a-string",
    "read-back-names-another", "read-back-not-a-dict",
    "answer-other-candidate", "answer-other-proposal", "verified-other-candidate", "verified-other-proposal",
    "middle-other-proposal", "keyless-run", "failed-after-answer", "interleaved", "no-attempting",
    "answer-attempting", "verified-status-other",
])
def test_a_reconciled_tracker_create_is_settled_only_on_its_own_terms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """#1568: the tracker log a reconciled create leaves (`attempting`, `failed`
    or `ambiguous`, any `ambiguous` retries, `verified`) is settled only when every
    entry pairs under one key and the read-back's identifier is one the state
    lists as verified. Each case starts from the engine's own reconciled state and
    changes only the log or the identifier list, so the rule under test is what
    refuses."""
    from triage.recovery import unsettled_watch_shape

    stuck = _stuck_sweep(tmp_path, monkeypatch, filed=2, watch="unsettled", lost=1)
    state = loads_exact(stuck["raw"])
    attempts = state["attempts"]
    first, attempting, answer, verified = attempts[0], attempts[2], attempts[3], attempts[4]
    assert [item["status"] for item in attempts] == ["attempting", "verified", "attempting", "ambiguous", "verified"]
    accepted = {"none", "answer-failed", "reconciled-twice", "failed-then-ambiguous"}
    if change == "answer-failed":
        answer["status"] = "failed"
    elif change == "reconciled-twice":
        attempts.insert(4, deepcopy(answer))
    elif change == "failed-then-ambiguous":
        answer["status"] = "failed"
        attempts.insert(4, {**deepcopy(answer), "status": "ambiguous"})
    elif change == "trailing-attempting":
        del attempts[3:]
    elif change == "trailing-ambiguous":
        del attempts[4:]
    elif change == "trailing-failed":
        answer["status"] = "failed"
        del attempts[4:]
    elif change == "trailing-reconciliation-ambiguous":
        verified.update(status="ambiguous", returned_identifier=None, read_back={"matches": []})
    elif change == "identifier-not-listed":
        state["verified_tracker_identifiers"] = state["verified_tracker_identifiers"][:1]
    elif change == "identifiers-not-a-list":
        state["verified_tracker_identifiers"] = verified["returned_identifier"]
    elif change == "identifiers-not-strings":
        state["verified_tracker_identifiers"] = [*state["verified_tracker_identifiers"], 7]
    elif change == "identifier-not-a-string":
        state["verified_tracker_identifiers"] = [*state["verified_tracker_identifiers"], None]
        verified["returned_identifier"] = None
        verified["read_back"] = {**verified["read_back"], "identifier": None}
    elif change == "read-back-names-another":
        verified["read_back"] = {**verified["read_back"], "identifier": state["verified_tracker_identifiers"][0]}
    elif change == "read-back-not-a-dict":
        verified["read_back"] = None
    elif change in {"answer-other-candidate", "verified-other-candidate"}:
        (answer if change.startswith("answer") else verified)["candidate_id"] = first["candidate_id"]
    elif change in {"answer-other-proposal", "verified-other-proposal"}:
        (answer if change.startswith("answer") else verified)["proposal_digest"] = first["proposal_digest"]
    elif change == "middle-other-proposal":
        attempts.insert(4, {**deepcopy(answer), "proposal_digest": first["proposal_digest"]})
    elif change == "keyless-run":
        for item in (attempting, answer, verified):
            del item["candidate_id"]
    elif change == "failed-after-answer":
        attempts.insert(4, {**deepcopy(answer), "status": "failed"})
    elif change == "interleaved":
        attempts.insert(4, deepcopy(attempts[1]))
    elif change == "no-attempting":
        del attempts[2]
    elif change == "answer-attempting":
        answer["status"] = "attempting"
    elif change == "verified-status-other":
        verified["status"] = "unsettled"
    shape = unsettled_watch_shape(state)
    if change in accepted:
        assert shape == {"pull_request": stuck["merged"]["url"], "branch": stuck["merged"]["headRefName"], "engine_head": stuck["commit"]}
    else:
        assert shape is None


@pytest.mark.evidence
def test_a_reconciled_tracker_create_admits_the_stuck_shape_but_not_a_finalization_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1568: `merged_sweep_shape` reads the same tracker log, so a stuck sweep
    whose run reconciled a create is admitted too. The finalization logs keep the
    strict rule: the same `attempting`/`ambiguous`/`verified` run there is not
    settled, because nothing records a forge write's reconciliation. That is
    checked both on the function's default and at `_sweep_finalize_shape`'s own
    call for each writing forge operation."""
    from triage.recovery import _SETTLED, _attempt_log_settled, _intent_pairing, merged_sweep_shape

    stuck = _stuck_sweep(tmp_path, monkeypatch, filed=2, lost=1)
    state = loads_exact(stuck["raw"])
    assert [item["status"] for item in state["attempts"]] == ["attempting", "verified", "attempting", "ambiguous", "verified"]
    assert merged_sweep_shape(state) == {"pull_request": stuck["merged"]["url"], "branch": stuck["merged"]["headRefName"], "engine_head": stuck["commit"]}
    log = [{"status": "attempting", "intent_digest": "x"}, {"status": "ambiguous", "intent_digest": "x"}, {"status": "verified", "intent_digest": "x"}]
    assert _attempt_log_settled(log, _SETTLED) is False
    assert _attempt_log_settled(log, _SETTLED, _intent_pairing) is False
    for index in range(4):
        forged = loads_exact(stuck["raw"])
        operation = forged["finalization_operations"][index]
        attempting = {**operation["attempts"][0], "status": "attempting"}
        # The `verified` entry names a listed identifier, as a reconciled
        # tracker create's does, so only the call's strictness refuses it.
        listed = forged["verified_tracker_identifiers"][0]
        verified = {**operation["attempts"][-1], "status": "verified", "returned_identifier": listed}
        verified["read_back"] = {**(verified.get("read_back") or {}), "identifier": listed}
        operation["attempts"] = [attempting, {**attempting, "status": "ambiguous"}, verified]
        assert merged_sweep_shape(forged) is None, operation["kind"]


@pytest.mark.evidence
@pytest.mark.parametrize("merged_head", ["engine", "other"])
def test_recover_holds_a_merged_unsettled_watch_whose_sweep_git_cannot_prove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, merged_head: str
) -> None:
    """The forge reads the pull request back as merged, at the engine's head or
    another, but no sweep commit is on the protected branch: nothing is
    retired, the state stays byte-identical, and the refusal does not send the
    operator back to the `resume` that cannot settle it (#1568)."""
    stuck = _stuck_sweep(tmp_path, monkeypatch, watch="unsettled")
    read_back = {**stuck["merged"], "headRefOid": stuck["commit"] if merged_head == "engine" else stuck["fixed"]}
    refused = _plan_merged_in_own_process(stuck["root"], read_back)
    assert refused["outcome"] == "operator-held"
    assert refused["detail"] == "sweep pull request merged while its watch was unsettled and its merged sweep is not proven; recovery refused"
    assert refused["resume_action"] != "resume" and "--enable-github-forge" in refused["resume_action"]
    assert refused.get("recovery_plan") is None
    assert stuck["state_path"].read_bytes() == stuck["raw"]


@pytest.mark.evidence
@pytest.mark.parametrize("change", ["none", "watch-ambiguous", "merge-read-back-unsettled", "push-unverified", "watch-verified"])
def test_unsettled_watch_shape_admits_only_a_lone_unsettled_watch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The waiting shape is the stuck shape with one `pr-watch` left `unsettled`
    after the verified writes, and nothing else (#1568). An `unsettled`
    `merge-read-back` binds a persisted reviewed head, which `resume` settles."""
    from triage.recovery import merged_sweep_shape, unsettled_watch_shape

    stuck = _stuck_sweep(tmp_path, monkeypatch, watch="unsettled")
    state = loads_exact(stuck["raw"])
    operations = state["finalization_operations"]
    expected = {"pull_request": stuck["merged"]["url"], "branch": stuck["merged"]["headRefName"], "engine_head": stuck["commit"]}
    if change == "none":
        assert unsettled_watch_shape(state) == expected
        assert merged_sweep_shape(state) is None
        return
    if change == "watch-ambiguous":
        operations[-1]["status"] = "ambiguous"
    elif change == "merge-read-back-unsettled":
        operations[-1]["status"] = "verified"
        operations.append({**operations[-1], "kind": "merge-read-back", "status": "unsettled"})
    elif change == "push-unverified":
        operations[2]["status"] = "ambiguous"
    else:
        operations[-1]["status"] = "verified"
    assert unsettled_watch_shape(state) is None


@pytest.mark.evidence
def test_recover_retires_a_stuck_sweep_merged_at_the_engines_own_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A watch that never verified, merged at the engine's own head with no fix
    commit, is as stuck as a moved head: `resume` holds, so `recover` retires it
    once git proves the sweep (#1505 review round 4, F1)."""
    stuck = _stuck_sweep(tmp_path, monkeypatch)
    _land_fixed_sweep(stuck)
    at_engine_head = {**stuck["merged"], "headRefOid": stuck["commit"]}
    resumed = run("resume", context="interactive", request={"finalize": True}, start=stuck["root"], forge=FakeForge([]))
    assert resumed["outcome"] == "operator-held"
    planned = _plan_merged_in_own_process(stuck["root"], at_engine_head)
    assert planned["detail"] == "merged sweep state captured for retirement"
    evidence = planned["recovery_plan"]["action_core"]["merged_sweep_evidence"]
    assert evidence["engine_head"] == evidence["merged_head"] == stuck["commit"]
