"""Durable triage orchestration; all side effects pass through persisted state."""

from __future__ import annotations

import difflib
import os
import re
import tempfile
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from kitconfig import load_config

from .approval import ApprovalContext, approval_record, parse_commands
from .canonical import (
    CanonicalError,
    decode_bytes,
    digest,
    digest_bytes,
    dumps,
    encode_bytes,
    loads_exact,
)
from .finalize import RENDERINGS, render_sweep, sweep_ids, validate_reviewed_head
from .gate import GateLease, acquire, owner_status, validate_record
from .inbox import Candidate, _inline_literal, parse, snapshot_content
from .model import (
    CAPABILITIES,
    CONFIG_REBIND_KIND,
    FINGERPRINT_SCOPE,
    LOCAL_COMMIT_DISCARD_KIND,
    OID_RE,
    SHA256_RE,
    SWEEP_CLEANUP_ARTIFACTS,
    Settings,
    TriageError,
    canonical_state,
    changed_fingerprint_keys,
    config_rebind_approval,
    discard_completed,
    legacy_fingerprint,
    load_settings,
    local_commit_discard_approval,
    local_commit_discard_refusal,
    new_run_identity,
    recorded_gate_fingerprints,
    repository_identity,
    repository_identity_matches,
    scoped_fingerprint,
    state_base,
    terminal_pr_watch_receipt,
    today_string,
    tracker_destination,
    tracker_payload_matches,
    validate_state,
    validate_sweep_cleanup,
)
from .model import worktree_conflicts_with_checkout as _worktree_conflicts_with_checkout
from .outcome import disposition_fields, session_waiting_on
from .providers import (
    ForgeProvider,
    NotificationProvider,
    ProviderObservation,
    TrackerProvider,
)
from .recovery import (
    MERGED_SWEEP_ACTION,
    _git_bytes,
    _GitUnanswered,
    capture_state_present,
    completed_phase,
    gate_only_plan,
    merged_sweep_shape,
    persist_test_gate_held,
    prepare_gate_only,
    prepare_state_action,
    resume_gate_only,
    resume_state_action,
    state_action_plan,
    test_gate_state_plan,
    unsettled_watch_shape,
    watched_pull_request_merged,
)
from .storage import (
    ArtifactStore,
    Observation,
    SymlinkedAncestorError,
    atomic_replace,
    exclusive_create,
    observe,
    preflight_artifacts,
    quarantine_inode,
)


def _capabilities() -> dict[str, dict[str, str]]:
    return {name: {"status": "not-triggered", "mechanism": "not triggered"} for name in CAPABILITIES}


def _request_shape_error(request: dict[str, Any]) -> str | None:
    allowed = {
        "operator_identity", "source", "proposals", "approval",
        "recovery_approval", "finalize", "worktree",
        "config_rebind", "commit_reconciliation",
    }
    unexpected = sorted(set(request) - allowed)
    if unexpected:
        return f"request contains unsupported policy fields: {', '.join(unexpected)}"
    proposals = request.get("proposals")
    if proposals is not None:
        if not isinstance(proposals, list) or any(not isinstance(item, dict) for item in proposals):
            return "request proposals must be an array of objects"
        for item in proposals:
            if "labels" in item and (not isinstance(item["labels"], list) or any(not isinstance(label, str) for label in item["labels"])):
                return "request proposal labels must be an array of strings"
    approval = request.get("approval")
    if approval is not None and not isinstance(approval, dict):
        return "request approval must be an object"
    recovery = request.get("recovery_approval")
    if recovery is not None and not isinstance(recovery, dict):
        return "request recovery_approval must be an object"
    for name in ("config_rebind", "commit_reconciliation"):
        if name in request and not isinstance(request[name], dict):
            return f"request {name} must be an object"
    if "finalize" in request and not isinstance(request["finalize"], bool):
        return "request finalize must be a boolean"
    if "worktree" in request and not isinstance(request["worktree"], str):
        return "request worktree must be a string"
    for name in ("operator_identity", "source"):
        if name in request and not isinstance(request[name], str):
            return f"request {name} must be a string"
    return None


def _result(
    capabilities: dict[str, dict[str, str]],
    outcome: str,
    *,
    mode: str,
    engine_mode: str | None,
    report: str | None,
    frozen: str | None,
    resume_action: str,
    detail: str,
    identifiers: list[str] | None = None,
    recovery_plan: dict[str, Any] | None = None,
    candidate_index: list[dict[str, Any]] | None = None,
    pull_request_url: str | None = None,
    observed_pr_head: str | None = None,
    reviewed_head: str | None = None,
    observed_protected_head: str | None = None,
    waiting_on: str | None = None,
    refusal_code: str | None = None,
) -> dict[str, Any]:
    return {
        "capabilities": capabilities,
        "outcome": outcome,
        **disposition_fields(outcome, waiting_on=waiting_on, refusal_code=refusal_code),
        "execution_mode": mode,
        "engine_mode": engine_mode,
        "report": report,
        "frozen_snapshot": frozen,
        "verified_tracker_identifiers": identifiers or [],
        "resume_action": resume_action,
        "detail": detail,
        "recovery_plan": recovery_plan,
        "candidate_index": candidate_index or [],
        "pull_request_url": pull_request_url,
        "observed_pr_head": observed_pr_head,
        "reviewed_head": reviewed_head,
        "observed_protected_head": observed_protected_head,
    }


def _active_resume_action(state: dict[str, Any]) -> str:
    """The `resume_action` for an active session: the forge transition runs only
    when the request carries `finalize: true`, so a finalize-phase session names the
    flag every continuation needs (#1017) rather than a bare `resume`."""
    if state.get("phase") in {"forge-finalize", "archive-sweep"}:
        return 'resume with {"finalize": true}'
    return "resume"


def _draft_resume_action(state: dict[str, Any]) -> str:
    """The `resume_action` for the result of a run that just wrote a new draft."""
    if state["phase"] == "reserved":
        return "resume with analysis bound to the frozen candidate index"
    return "rerun with the exact pending approval or provider action"


def _pr_result_fields(state: dict[str, Any]) -> dict[str, str | None]:
    url = None
    observed = None
    reviewed = None
    for operation in state.get("finalization_operations", []):
        read_back = operation.get("read_back")
        intent = operation.get("intent")
        if not isinstance(read_back, dict) or not isinstance(intent, dict):
            continue
        if operation.get("kind") == "pull-request" and operation.get("status") == "verified":
            if read_back.get("baseRefName") == intent.get("base_branch") and read_back.get("headRefOid") == intent.get("head"):
                url = read_back.get("url") if isinstance(read_back.get("url"), str) else None
                observed = read_back.get("headRefOid") if isinstance(read_back.get("headRefOid"), str) else None
        elif (
            operation.get("kind") == "pr-watch"
            and read_back.get("url") == intent.get("pr")
            and read_back.get("baseRefName") == intent.get("base_branch")
            and read_back.get("headRefOid") == intent.get("head")
        ):
            url = read_back.get("url") if isinstance(read_back.get("url"), str) else url
            observed = read_back.get("headRefOid") if isinstance(read_back.get("headRefOid"), str) else observed
            if operation.get("status") == "verified" and read_back.get("reviewed_head") == observed and read_back.get("receipt"):
                reviewed = observed
    return {"pull_request_url": url, "observed_pr_head": observed, "reviewed_head": reviewed}


def _notification_read_back_exact(
    operation: dict[str, Any], read_back: Any, session: str
) -> bool:
    return (
        isinstance(read_back, dict)
        and isinstance(read_back.get("thread_reference"), str)
        and bool(read_back["thread_reference"])
        and read_back.get("marker") == session
        and read_back.get("target") == operation["target"]
        and read_back.get("rendered_payload") == operation["rendered_payload"]
        and read_back.get("rendered_payload_digest") == operation["rendered_payload_digest"]
        and read_back.get("match_count") == 1
    )


def _observe_protected_head(
    settings: Settings,
    state: dict[str, Any],
    authority: ForgeProvider | None,
) -> str:
    if authority is None:
        raise TriageError("protected branch refresh authority is unavailable")
    draft_head = state["run_identity"]["protected_branch_head"]
    observed = authority.authority("protected-head", {
        "repository_identity": state["run_identity"]["repository_identity"],
        "protected_branch": settings.protected_branch,
        "draft_head": draft_head,
    })
    if (
        not isinstance(observed, dict)
        or set(observed) != {"draft_head", "observed_head", "descends_from_draft"}
        or observed.get("draft_head") != draft_head
        or not isinstance(observed.get("observed_head"), str)
        or not OID_RE.fullmatch(observed["observed_head"])
        or observed.get("descends_from_draft") is not True
    ):
        raise TriageError("protected branch refresh is missing, divergent, or unverifiable")
    return observed["observed_head"]


def _recovery_approval(request: dict[str, Any], context: ApprovalContext | None, core_digest: str) -> dict[str, Any] | None:
    supplied = request.get("recovery_approval")
    if supplied is None:
        return None
    if context is None or context.source != "current-session" or not context.operator_identity:
        raise TriageError("recovery approval requires the trusted current-session operator", outcome="operator-held")
    expected = {
        "decision": "approve",
        "source": "current-session",
        "approver_identity": context.operator_identity,
        "core_digest": core_digest,
    }
    if supplied != expected:
        raise TriageError("recovery approval does not bind the prepared core", outcome="operator-held")
    read_back = context.source_read_back
    if not isinstance(read_back, dict) or read_back.get("decision") != "approve" or read_back.get("core_digest") != core_digest or read_back.get("approver_identity") != context.operator_identity:
        raise TriageError("recovery approval source read-back mismatch", outcome="operator-held")
    return expected


def _gate_only_state_value(store: ArtifactStore, state_raw: bytes | None) -> dict[str, Any] | None:
    if state_raw is None:
        return None
    try:
        value = loads_exact(state_raw)
    except Exception:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("kind"), str) or value.get("kind") not in {
        "gate-only-recovery-intent", "test-gate-recovery-intent", "gate-only-operator-held"
    }:
        return None
    intent_keys = {
        "kind", "schema_version", "prepared_core_digest", "old_gate_digest",
        "configured_bundle_path", "repository_identity", "mode", "replacement_gate_run_identity",
    }
    receipt_keys = {
        "kind", "schema_version", "mode", "prepared_core_digest", "old_gate_digest",
        "configured_bundle_path", "repository_identity", "quarantine_observations",
        "replacement_quarantine_observations", "recovery_gate_owner_token", "recovery_gate_record",
    }
    expected_keys = receipt_keys if value.get("kind") == "gate-only-operator-held" else intent_keys
    if set(value) != expected_keys or value.get("schema_version") != 1:
        raise TriageError("gate-only state evidence has the wrong shape", outcome="operator-held")
    if value.get("mode") != store.mode:
        raise TriageError("gate-only state evidence is foreign", outcome="operator-held")
    if not repository_identity_matches(
        value.get("repository_identity"), repository_identity(store.settings), own_root=str(store.settings.paths.repo)
    ):
        raise TriageError("gate-only state evidence is foreign", outcome="operator-held", code="repository-identity")
    old_gate_digest = value.get("old_gate_digest")
    if not isinstance(old_gate_digest, str) or value.get("configured_bundle_path") != str(store.recovery_path(old_gate_digest)):
        raise TriageError("gate-only state bundle binding is invalid", outcome="operator-held")
    return value


def _prepared_gate_only_bundle(
    store: ArtifactStore, state_value: dict[str, Any], *, own_gate_raw: bytes | None = None
) -> dict[str, Any]:
    bundle_path = Path(state_value["configured_bundle_path"])
    _, bundle_raw = observe(bundle_path)
    if bundle_raw is None:
        raise TriageError("recorded gate-only prepared bundle is missing", outcome="operator-held")
    try:
        bundle = loads_exact(bundle_raw)
    except Exception as exc:
        raise TriageError("recorded gate-only prepared bundle is malformed", outcome="operator-held") from exc
    envelope_keys = {
        "kind", "schema_version", "prepared_core", "prepared_core_digest", "approval",
        "intended_intent", "intended_intent_digest",
    }
    expected_kind = "test-gate-only-prepared" if store.mode == "test" else "gate-only-prepared"
    if not isinstance(bundle, dict) or set(bundle) != envelope_keys or bundle.get("kind") != expected_kind or bundle.get("schema_version") != 1:
        raise TriageError("recorded gate-only prepared bundle has the wrong shape", outcome="operator-held")
    if digest(bundle.get("prepared_core")) != bundle.get("prepared_core_digest") or digest(bundle.get("intended_intent")) != bundle.get("intended_intent_digest"):
        raise TriageError("recorded gate-only prepared bundle digest mismatch", outcome="operator-held")
    if bundle.get("prepared_core_digest") != state_value.get("prepared_core_digest"):
        raise TriageError("gate-only state does not bind its prepared core", outcome="operator-held")
    if state_value["kind"] != "gate-only-operator-held" and bundle.get("intended_intent") != state_value:
        raise TriageError("gate-only intent does not match its prepared bundle", outcome="operator-held")
    if state_value["kind"] == "gate-only-operator-held":
        intended = bundle["intended_intent"]
        record = state_value["recovery_gate_record"]
        validate_record(
            record,
            repository_identity=repository_identity(store.settings),
            config_fingerprint=recorded_gate_fingerprints(store.settings),
            own_root=str(store.settings.paths.repo),
        )
        if (
            record.get("owner_token") != state_value["recovery_gate_owner_token"]
            or record.get("owner_run_identity") != intended.get("replacement_gate_run_identity")
            or state_value["old_gate_digest"] != intended.get("old_gate_digest")
        ):
            raise TriageError("gate-only held receipt owner binding mismatch", outcome="operator-held")
        for item in [*state_value["quarantine_observations"], *state_value["replacement_quarantine_observations"]]:
            if not isinstance(item, dict):
                raise TriageError("gate-only held receipt observation is malformed", outcome="operator-held")
            approved = Observation(**item)
            observed, raw = observe(Path(approved.path), allow_links=True)
            if raw is None or observed != approved:
                raise TriageError("gate-only held receipt quarantine changed", outcome="operator-held")
        _, gate_raw = observe(store.gate_path, allow_links=True)
        # An entry that acquired the gate before reading the receipt finds its own
        # lease at the path, not a changed replacement gate (#864).
        if gate_raw is not None and gate_raw != dumps(record) and gate_raw != own_gate_raw:
            raise TriageError("gate-only held receipt replacement gate changed", outcome="operator-held")
    return bundle


def _require_terminated_owner(gate_raw: bytes) -> None:
    """Hold unless the owner of these exact gate bytes is proven dead (#863).

    Only the record's shape is validated here, not its repository or configuration
    identity: the bundle was found by this gate's exact digest and its capture already
    checked that identity. Re-checking against the current configuration would hold
    an approved, half-done transition for good after any configuration change.
    """
    try:
        record = loads_exact(gate_raw)
    except Exception as exc:
        raise TriageError("blocking gate is malformed", outcome="operator-held") from exc
    validate_record(record)
    if owner_status(record) != "terminated":
        raise TriageError("blocking gate owner is active or uncertain", outcome="operator-held")


def _blocking_recovery(
    settings: Settings,
    store: ArtifactStore,
    request: dict[str, Any],
    context: ApprovalContext | None,
    forge: ForgeProvider | None = None,
) -> tuple[str, str, dict[str, Any] | None, str | None]:
    """Returns the outcome, detail, recovery plan and what the result waits on;
    None for that last element makes the result a refusal (held evidence).

    `forge` is the one a `recover` run with the forge enabled supplies. The
    state-action plan reads it only for a valid state stuck on a merged sweep
    pull request (#1474), so the approving rerun rebuilds the digest the first
    `recover` showed."""
    gate_observation, gate_raw = observe(store.gate_path, allow_links=True)
    if gate_raw is None:
        raise TriageError("blocking gate disappeared", outcome="operator-held")
    # State presence and recovery-bundle reads are also observations. Prove the
    # blocking owner dead before selecting any state-bearing recovery predicate.
    _require_terminated_owner(gate_raw)
    _, state_raw = observe(store.state_path)
    gate_only_state = _gate_only_state_value(store, state_raw)
    if gate_only_state is not None:
        if gate_only_state["kind"] == "gate-only-operator-held":
            _prepared_gate_only_bundle(store, gate_only_state)
            return "operator-held", "gate-only-operator-held", None, None
        bundle = _prepared_gate_only_bundle(store, gate_only_state)
        receipt = resume_gate_only(store, settings, bundle)
        return "operator-held", receipt["kind"], None, None
    bundle_path = store.recovery_path(digest_bytes(gate_raw))
    _, bundle_raw = observe(bundle_path)
    if bundle_raw is not None:
        try:
            bundle = loads_exact(bundle_raw)
        except Exception as exc:
            raise TriageError("current-gate recovery bundle is malformed", outcome="operator-held") from exc
        kind = bundle.get("kind") if isinstance(bundle, dict) else None
        if kind in {"state-present-capture", "state-present-prepared"}:
            # An ungated `recover` leaves its capture bound to its own gate, so this
            # bundle's owner may still be running. Plan from it or act on it only
            # once that owner is proven dead (#863).
            _require_terminated_owner(gate_raw)
        if kind in {"gate-only-prepared", "test-gate-only-prepared"}:
            receipt = resume_gate_only(store, settings, bundle)
            return "operator-held", receipt["kind"], None, None
        if kind == "state-present-capture":
            plan = state_action_plan(store, settings, bundle, forge=forge)
            if plan.get("held") is not None:
                held = prepare_state_action(store, settings, bundle, approval={}, operator="")
                return "operator-held", held["terminal_classification"], plan, None
            approval = _recovery_approval(request, context, plan["action_core_digest"])
            if approval is None:
                return "operator-held", "state-present recovery action awaits exact approval", plan, "recovery-approval"
            prepared = prepare_state_action(store, settings, bundle, approval=approval, operator=context.operator_identity, forge=forge)
            result = resume_state_action(store, prepared)
            return "operator-held", str(result.get("result", result.get("kind"))), None, "rerun"
        if kind == "state-present-prepared":
            result = resume_state_action(store, bundle)
            return "operator-held", str(result.get("result", result.get("kind"))), None, "rerun"
        return "operator-held", f"recovery evidence retained: {kind}", None, None
    if state_raw is None:
        plan = gate_only_plan(store, settings)
        approval = _recovery_approval(request, context, plan["prepared_core_digest"])
        if approval is None:
            return "operator-held", "gate-only recovery capture awaits exact approval", plan, "recovery-approval"
        envelope = prepare_gate_only(store, settings, approval=approval, operator=context.operator_identity)
        receipt = resume_gate_only(store, settings, envelope)
        return "operator-held", receipt["kind"], None, None
    if store.mode == "test":
        plan = test_gate_state_plan(store, settings)
        approval = _recovery_approval(request, context, plan["capture_core_digest"])
        if approval is None:
            return "operator-held", "blocking test gate state capture awaits exact held-evidence approval", plan, "recovery-approval"
        held = persist_test_gate_held(store, settings, plan, approval=approval, operator=context.operator_identity)
        return "operator-held", held["terminal_classification"], None, None
    bundle = capture_state_present(store, settings)
    plan = state_action_plan(store, settings, bundle, forge=forge)
    if plan.get("held") is not None:
        held = prepare_state_action(store, settings, bundle, approval={}, operator="")
        return "operator-held", held["terminal_classification"], plan, None
    approval = _recovery_approval(request, context, plan["action_core_digest"])
    if approval is None:
        return "operator-held", "state-present recovery action awaits exact approval", plan, "recovery-approval"
    prepared = prepare_state_action(store, settings, bundle, approval=approval, operator=context.operator_identity, forge=forge)
    result = resume_state_action(store, prepared)
    return "operator-held", str(result.get("result", result.get("kind"))), None, "rerun"


def _restart_receipt(store: ArtifactStore, raw: bytes) -> tuple[dict[str, Any], bytes, bytes] | None:
    try:
        receipt = loads_exact(raw)
    except Exception:
        return None
    expected_kind = "test-recovered-safe-to-restart" if store.mode == "test" else "recovered-safe-to-restart"
    if not isinstance(receipt, dict) or receipt.get("kind") != expected_kind:
        return None
    required = {"kind", "schema_version", "mode", "old_gate_digest", "configured_bundle_path", "capture_core_digest", "quarantine_path", "prepared_envelope_digest", "quarantine_observation"}
    if set(receipt) != required or receipt.get("schema_version") != 1 or receipt.get("mode") != store.mode:
        raise TriageError("safe-restart receipt has the wrong shape", outcome="operator-held")
    if (
        any(
            not isinstance(receipt.get(name), str)
            or not SHA256_RE.fullmatch(receipt[name])
            for name in ("old_gate_digest", "capture_core_digest", "prepared_envelope_digest")
        )
        or not isinstance(receipt.get("configured_bundle_path"), str)
        or not isinstance(receipt.get("quarantine_path"), str)
        or not isinstance(receipt.get("quarantine_observation"), dict)
    ):
        raise TriageError("safe-restart receipt has malformed fields", outcome="operator-held")
    expected_path = store.recovery_path(receipt["old_gate_digest"])
    if receipt["configured_bundle_path"] != str(expected_path):
        raise TriageError("safe-restart bundle path mismatch", outcome="operator-held")
    _, envelope_raw = observe(expected_path)
    if envelope_raw is None or digest_bytes(envelope_raw) != receipt["prepared_envelope_digest"]:
        raise TriageError("safe-restart prepared envelope is missing or changed", outcome="operator-held")
    try:
        envelope = loads_exact(envelope_raw)
    except Exception as exc:
        raise TriageError("safe-restart prepared envelope is malformed", outcome="operator-held") from exc
    envelope_keys = {
        "kind",
        "schema_version",
        "capture_core",
        "capture_core_digest",
        "action_core",
        "action_core_digest",
        "approval",
    }
    if (
        not isinstance(envelope, dict)
        or set(envelope) != envelope_keys
        or envelope.get("kind") != "state-present-prepared"
        or envelope.get("schema_version") != 1
        or not isinstance(envelope.get("capture_core"), dict)
        or not isinstance(envelope.get("action_core"), dict)
        or envelope.get("capture_core_digest") != receipt["capture_core_digest"]
        or digest(envelope.get("capture_core")) != receipt["capture_core_digest"]
    ):
        raise TriageError("safe-restart prepared envelope binding mismatch", outcome="operator-held")
    receipt_core = envelope["action_core"].get("receipt_core")
    if (
        not isinstance(receipt_core, dict)
        or digest(envelope["action_core"]) != envelope.get("action_core_digest")
        or receipt_core.get("configured_bundle_path") != str(expected_path)
    ):
        raise TriageError("safe-restart action binding mismatch", outcome="operator-held")
    try:
        approved_quarantine = Observation(**receipt["quarantine_observation"])
    except (TypeError, ValueError) as exc:
        raise TriageError("safe-restart quarantine observation is malformed", outcome="operator-held") from exc
    if approved_quarantine.path != receipt["quarantine_path"]:
        raise TriageError("safe-restart quarantine path mismatch", outcome="operator-held")
    observed_quarantine, quarantined_raw = observe(
        Path(receipt["quarantine_path"]), allow_links=True
    )
    try:
        captured_raw = decode_bytes(envelope["capture_core"]["state_bytes"])
    except (KeyError, TypeError, ValueError, CanonicalError) as exc:
        raise TriageError("safe-restart captured state bytes are malformed", outcome="operator-held") from exc
    if observed_quarantine != approved_quarantine or quarantined_raw != captured_raw:
        raise TriageError("safe-restart quarantine evidence changed", outcome="operator-held")
    return receipt, raw, envelope_raw


def _initial_claim(binding: dict[str, Any]) -> dict[str, Any]:
    return {
        "reason": "initial-reservation",
        "previous_gate_binding": None,
        "current_gate_binding": binding,
        "captured_state_digest": None,
        "recovery_bundle_digest": None,
        "approval_digest": None,
    }


def _persist(
    store: ArtifactStore,
    lease: GateLease,
    state: dict[str, Any],
    *,
    previous_digest: str,
) -> str:
    lease.verify()
    if state["gate_owner_token"] != lease.owner_token or state["gate_binding"] != lease.binding:
        raise TriageError("state is not bound to the held gate", outcome="operator-held")
    validate_state(state, settings=store.settings, mode=store.mode)
    return atomic_replace(store.state_path, dumps(state), expected_digest=previous_digest)


def _rebind(
    store: ArtifactStore,
    lease: GateLease,
    state: dict[str, Any],
    raw: bytes,
) -> tuple[dict[str, Any], str]:
    previous_binding = state["gate_binding"]
    rebound = deepcopy(state)
    rebound["gate_owner_token"] = lease.owner_token
    rebound["gate_binding"] = lease.binding
    rebound["state_claim"] = {
        "reason": "normal-resume",
        "previous_gate_binding": previous_binding,
        "current_gate_binding": lease.binding,
        "captured_state_digest": digest_bytes(raw),
        "recovery_bundle_digest": None,
        "approval_digest": None,
    }
    new_digest = atomic_replace(store.state_path, dumps(rebound), expected_digest=digest_bytes(raw))
    return rebound, new_digest


def _marker(session: str, candidate_id: str, core_digest: str) -> str:
    return f"<!-- triage-payload:{session}:{candidate_id}:{core_digest} -->"


def _proposal_records(
    candidates: list[Candidate],
    supplied: Any,
    *,
    run_identity: dict[str, Any],
    frozen_digest: str,
    report_path: Path,
    configured_project: str | None = None,
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    if not isinstance(supplied, list):
        raise TriageError("runtime proposal analysis is required", outcome="operator-held")
    by_id = {item.get("candidate_id"): item for item in supplied if isinstance(item, dict)}
    if set(by_id) != {candidate.candidate_id for candidate in candidates} or len(by_id) != len(supplied):
        raise TriageError("proposal analysis must cover the frozen candidate index exactly", outcome="operator-held")
    intermediate: list[dict[str, Any]] = []
    for candidate in candidates:
        item = by_id[candidate.candidate_id]
        expected = {"candidate_id", "source_block_digest", "title", "body_without_marker", "project", "labels"}
        if set(item) != expected or item["source_block_digest"] != candidate.digest:
            raise TriageError("proposal source authority mismatch", outcome="operator-held")
        if not isinstance(item["title"], str) or not item["title"] or not isinstance(item["body_without_marker"], str):
            raise TriageError("proposal title/body is invalid", outcome="operator-held")
        if (
            not isinstance(item["project"], str)
            or not isinstance(item["labels"], list)
            or any(not isinstance(label, str) or not label for label in item["labels"])
            or len(item["labels"]) != len(set(item["labels"]))
        ):
            raise TriageError("proposal project/labels are invalid", outcome="operator-held")
        if configured_project is not None and item["project"] != configured_project:
            raise TriageError("proposal Linear project differs from configured destination", outcome="operator-held")
        labels = sorted(item["labels"])
        core = {
            "title": item["title"],
            "body_without_marker": item["body_without_marker"],
            "project": item["project"],
            "labels": labels,
        }
        core_digest = digest(core)
        marker = _marker(run_identity["session"], candidate.candidate_id, core_digest)
        body = item["body_without_marker"].rstrip() + "\n\n" + marker
        payload = {"title": item["title"], "body": body, "project": item["project"], "labels": labels}
        intermediate.append({
            "candidate_id": candidate.candidate_id,
            "payload_core": core,
            "payload_core_digest": core_digest,
            "marker": marker,
            "payload": payload,
            "payload_digest": digest(payload),
            "source_block_digest": candidate.digest,
            "source_block": candidate.record(),
        })
    report_core = {
        "run_identity": run_identity,
        "frozen_inbox_digest": frozen_digest,
        "proposals": [
            {"candidate_id": record["candidate_id"], "source_block_digest": record["source_block_digest"], "payload_digest": record["payload_digest"]}
            for record in intermediate
        ],
    }
    binding = {"path": str(report_path), "report_core": report_core, "report_core_digest": digest(report_core)}
    records = [{**record, "report_binding": binding} for record in intermediate]
    return records, [record["payload_digest"] for record in records], binding


def _source_literal(raw: bytes) -> tuple[str, str, str]:
    """Return an honest readable rendering and a content-safe Markdown fence."""
    try:
        rendered = raw.decode("utf-8")
    except UnicodeDecodeError:
        rendered = ascii(raw)
        description = (
            "Python bytes literal; escapes are part of this unambiguous rendering and "
            "the exact authoritative bytes are retained in state"
        )
    else:
        if all(character.isprintable() or character in "\n\t" for character in rendered):
            description = (
                "printable UTF-8 text with LF/TAB whitespace; the exact authoritative "
                "bytes are retained in state"
            )
        else:
            rendered = ascii(raw)
            description = (
                "Python bytes literal; escapes are part of this unambiguous rendering and "
                "the exact authoritative bytes are retained in state"
            )
    runs = {
        marker: max((len(match.group()) for match in re.finditer(re.escape(marker) + "+", rendered)), default=0)
        for marker in ("`", "~")
    }
    marker = min(runs, key=runs.get)
    fence = marker * max(3, runs[marker] + 1)
    return rendered, fence, description


def _literal_block(label: str, raw: bytes, *, info: str = "") -> list[str]:
    """Return captioned literal-block lines; ``info`` applies only to verbatim text."""
    rendered, fence, description = _source_literal(raw)
    try:
        verbatim = rendered == raw.decode("utf-8")
    except UnicodeDecodeError:
        verbatim = False
    return [f"{label} ({description}):", "", fence + info if verbatim else fence, rendered, fence]


def _report_text(state: dict[str, Any], capabilities: dict[str, dict[str, str]], outcome: str) -> bytes:
    # Every value taken from state, configuration or a service enters the report
    # through _inline_literal or _literal_block and in no other way. The report's
    # Markdown structure is the engine's own; no inbox, proposal-analysis or
    # read-back text is ever rendered as report Markdown.
    lines = [
        "# Triage friction log report", "", f"Outcome: {_inline_literal(outcome)}",
        f"Mode: {_inline_literal(state['mode'])}",
        f"Engine mode: {_inline_literal(state['engine_mode'])}",
        f"Run identity: {_inline_literal(dumps(state['run_identity']).decode())}",
        f"Frozen inbox digest: {_inline_literal(state['frozen_inbox_digest'])}",
        "", "## Capabilities", "",
    ]
    for name in CAPABILITIES:
        entry = capabilities[name]
        lines.append(
            f"- {_inline_literal(name)}: {_inline_literal(entry['status'])}"
            f" — {_inline_literal(entry['mechanism'])}"
        )
    proposals = state.get("proposal_payloads", [])
    if proposals:
        lines.extend(["", "## Exact proposal payloads", ""])
        for proposal in proposals:
            payload = proposal["payload"]
            source_raw = decode_bytes(proposal["source_block"]["source_block"])
            lines.extend([
                f"### {_inline_literal(proposal['candidate_id'])}", "",
                f"Source-block digest: {_inline_literal(proposal['source_block_digest'])}", "",
                *_literal_block("Original source", source_raw), "",
                f"Payload digest: {_inline_literal(proposal['payload_digest'])}", "",
                f"Title: {_inline_literal(payload['title'])}", "",
                *_literal_block("Body", payload["body"].encode("utf-8")), "",
                f"Project: {_inline_literal(payload['project'])}", "",
                "Labels: " + ", ".join(_inline_literal(label) for label in payload["labels"]), "",
            ])
        lines.extend([
            "Historical annotations are evidence for review, not executable accounting instructions.",
            "Use `archive <ids>` for already handled entries without filing, and use `park <ids>` or leave an entry unmentioned to retain it.",
            "`approve all` files every displayed payload, including historically annotated entries; it does not archive already handled entries.",
            "One reply may carry several commands, one per line, such as `approve <ids>` on one line and `archive <ids>` on the next; each id may appear in only one of them. `approve all`, `modify` and `cancel` must each be sent alone.",
            "Ids are space-separated, as in `approve TRI-01 TRI-02`; a comma is not a separator.",
        ])
    if state.get("operations"):
        lines.extend(["", "## Tracker operations", ""])
        for operation in state["operations"]:
            lines.append(
                f"- {_inline_literal(operation['candidate_id'])}: {_inline_literal(operation['status'])}"
                f" — {_inline_literal(operation.get('returned_identifier'))}"
            )
    if state.get("finalization_operations"):
        lines.extend(["", "## Finalization operations", ""])
        for operation in state["finalization_operations"]:
            lines.append(f"- {_inline_literal(operation['kind'])}: {_inline_literal(operation['status'])}")
        pr_fields = _pr_result_fields(state)
        lines.extend([
            "",
            f"Pull request: {_inline_literal(pr_fields['pull_request_url'])}",
            f"Observed PR head: {_inline_literal(pr_fields['observed_pr_head'])}",
            f"Reviewed head: {_inline_literal(pr_fields['reviewed_head'])}",
        ])
    completion = state.get("completion")
    if isinstance(completion, dict):
        proposed_diff = completion.get("receipt_core", {}).get("proposed_diff")
        if isinstance(proposed_diff, str):
            lines.extend([
                "", "## Proposed source diff", "",
                *_literal_block("Proposed source diff", proposed_diff.rstrip().encode("utf-8"), info="diff"),
                "",
            ])
    return ("\n".join(lines).rstrip() + "\n").encode()


def _write_report(path: Path, state: dict[str, Any], capabilities: dict[str, dict[str, str]], outcome: str) -> None:
    atomic_replace(path, _report_text(state, capabilities, outcome))


def _refusal_resume_action(exc: TriageError) -> str:
    """The safe next step for a refused run. A repository-identity refusal is
    answered from a checkout of the recorded repository; a session a linked
    worktree recorded before #1103 names that worktree, and continues only from
    a checkout at its path (`repository_identity_matches`)."""
    if exc.code == "repository-identity":
        return (
            "run from a checkout of the recorded repository, with its origin; a session recorded "
            "before #1103 by a linked worktree continues only from a checkout at that worktree's path "
            "(add a worktree there again if it was removed)"
        )
    return "inspect retained evidence and follow the named recovery route"


def _require_writable_directory(directory: Path) -> None:
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise TriageError(f"report directory cannot be created: {exc}") from exc
    if not os.access(directory, os.W_OK | os.X_OK):
        raise TriageError(f"report directory is not writable: {directory}")


# The receipt actions whose approval rests on `_sweep_landed`: the earlier run's
# sweep reached the protected branch. `abandon-invalid-state` filed and swept
# nothing, so a restart from its receipt has no sweep to be behind.
_SWEPT_RECEIPT_ACTIONS = frozenset({"retire-terminal-invalid-state", MERGED_SWEEP_ACTION})


def _require_candidates_on_protected_head(
    settings: Settings, identity: dict[str, Any], candidates: list[Candidate], action: Any
) -> None:
    """Refuse a restart whose inbox holds a block the protected head's inbox does not (#1539).

    It applies only to a receipt whose `action` is in `_SWEPT_RECEIPT_ACTIONS`
    (`retire-terminal-invalid-state`, `retire-merged-sweep-state`), in either
    mode. Such a receipt proves the previous run's sweep landed on the protected
    branch, not that the invoking checkout has it. The draft parses this
    checkout's inbox, so a checkout still behind that sweep would draft, and
    file, the blocks it already filed. An `abandon-invalid-state` receipt
    restarts as any draft does.

    A block is admitted by the sweep's own rule (`exact_sweep`): the head's inbox
    holds the same bytes under the same `## <date>` heading. A checkout whose
    every block is so held drafts as before. A block's bytes run to the next
    entry or heading, so a block the head has since appended an entry after, or
    moved under another heading, reads as changed and is refused, as the sweep
    would refuse it after the tracker creates. A head inbox that does not parse
    (a duplicate block, a heading that is not UTF-8) is refused too. The check
    runs before anything is reserved, so a refusal leaves the gate and the
    receipt as they were.

    `git show` gives the blob's bytes, not the checkout's, so a checkout whose Git
    converts line endings (`core.autocrlf`) is refused too. A run frozen from such
    a checkout does not earn the receipt either, since `_sweep_landed` looks for
    its CRLF blocks in the LF blobs. Reading the head with `git cat-file --filters`
    would give the bytes a checkout of it holds.

    Only a restart takes it. Every other draft also parses this checkout's inbox
    against a recorded protected head, and drafting uncommitted entries is a
    flow that completes on a route with no forge sweep, so it stays open there:
    on the forge route finalize refuses a filed or archived block the head's
    inbox lacks, after the tracker creates. It reads the head recorded in
    `identity`, the local `refs/remotes/origin/<protected>`, without fetching,
    which is the ref the restart's sweep proof read.
    """
    if not candidates or action not in _SWEPT_RECEIPT_ACTIONS:
        return
    head = identity["protected_branch_head"]
    try:
        on_head_raw = _git_bytes(settings, head, settings.paths.friction_log)
    except _GitUnanswered as exc:
        raise TriageError(
            f"cannot read the friction log at the protected branch head {head}: {exc}",
            outcome="operator-held",
        ) from exc
    if on_head_raw is None:
        raise TriageError(
            f"the friction log is absent at the protected branch head {head}",
            outcome="operator-held",
        )
    try:
        on_head = {(block.raw, block.title) for block in parse(on_head_raw)}
    except TriageError as exc:
        raise TriageError(
            f"the friction log at the protected branch head {head} does not parse: {exc}",
            outcome="operator-held",
        ) from exc
    missing = [
        candidate.candidate_id for candidate in candidates if (candidate.raw, candidate.title) not in on_head
    ]
    if missing:
        raise TriageError(
            f"the friction log here holds {len(missing)} block(s) the protected branch head "
            f"{head} does not hold byte for byte ({', '.join(missing)}): a block's bytes run "
            "to the next entry, so update this checkout to the protected branch, or merge "
            "the blocks first, then rerun",
            outcome="operator-held",
        )


def _new_draft(
    settings: Settings,
    store: ArtifactStore,
    lease: GateLease,
    capabilities: dict[str, dict[str, str]],
    request: dict[str, Any],
    *,
    context: str,
    notification: NotificationProvider | None,
    restart_receipt: tuple[dict[str, Any], bytes, bytes] | None = None,
) -> tuple[dict[str, Any], str, Path, Path, list[Candidate], str | None]:
    inbox_observation, inbox_raw = observe(settings.paths.friction_log)
    if inbox_raw is None:
        raise TriageError("configured friction log is missing")
    candidates = parse(inbox_raw)
    if context == "unattended" and candidates:
        target = settings.notify.get("user_key")
        if notification is None:
            raise TriageError("scheduled draft requires a notification provider before reservation")
        if not isinstance(target, str) or not target:
            raise TriageError("scheduled draft requires a configured notification target before reservation")
    identity = new_run_identity(settings, store.mode)
    if restart_receipt is not None:
        # `_restart_receipt` verified the envelope against the receipt's digest.
        action = loads_exact(restart_receipt[2])["action_core"].get("action")
        _require_candidates_on_protected_head(settings, identity, candidates, action)
    day = today_string()
    frozen_path = store.frozen_path(session=identity["session"], day=day)
    report_path = store.report_path(session=identity["session"], day=day, root=identity["repository_identity"]["root"])
    preflight_artifacts(
        [store.state_path, store.gate_path, frozen_path, report_path],
        controls=[
            settings.paths.repo / "config/dev-model.yaml",
            settings.paths.repo / "config/dev-model.local.yaml",
            settings.paths.friction_log,
            settings.paths.archive,
            settings.draft_engine,
            settings.finalize_engine,
        ],
        repo=settings.paths.repo,
        also=(Path(identity["repository_identity"]["root"]),),
    )
    # The report lives below the identity's root, which for a linked worktree is
    # the primary checkout. Prove its directory writable before any state exists:
    # a report write failing after the reservation leaves the gate held.
    _require_writable_directory(report_path.parent)
    frozen_path = store.frozen_path(session=identity["session"], day=day, mkdir=True)
    content = snapshot_content(inbox_raw, candidates)
    frozen_snapshot = {
        "path": settings.paths.frozen_pattern.replace("{mode}", store.mode).replace("{date}", day).replace("{session}", identity["session"]),
        "content": content,
        "raw_encoding": "base64",
        "raw": encode_bytes(inbox_raw),
    }
    frozen_digest = digest_bytes(inbox_raw)
    frozen_artifact = {
        "kind": "triage-frozen-inbox",
        "schema_version": 1,
        "run_identity": identity,
        "frozen_inbox_digest": frozen_digest,
        "frozen_snapshot": frozen_snapshot,
    }
    exclusive_create(frozen_path, dumps(frozen_artifact))
    claim = _initial_claim(lease.binding)
    if restart_receipt is not None:
        receipt, receipt_raw, envelope_raw = restart_receipt
        envelope = loads_exact(envelope_raw)
        claim = {
            "reason": "test-receipt-restart" if store.mode == "test" else "live-receipt-restart",
            "previous_gate_binding": None,
            "current_gate_binding": lease.binding,
            "captured_state_digest": digest_bytes(receipt_raw),
            "recovery_bundle_digest": digest_bytes(envelope_raw),
            "approval_digest": digest(envelope["approval"]),
        }
    base = state_base(identity, lease.binding, claim, frozen_digest, frozen_snapshot, settings.engine_mode)
    if restart_receipt is None:
        state_digest = exclusive_create(store.state_path, dumps(base))
    else:
        state_digest = atomic_replace(store.state_path, dumps(base), expected_digest=digest_bytes(restart_receipt[1]))
    capabilities["frozen-inbox-state"] = {"status": "ready", "mechanism": "atomic exact-byte snapshot and canonical state"}
    if not candidates:
        completed = deepcopy(base)
        completed["phase"] = "completed"
        receipt_core = {"route": "no-op", "outcome": "successful-completion", "run_identity": identity, "frozen_inbox_digest": frozen_digest, "candidate_index": []}
        completed["completion"] = {"route": "no-op", "outcome": "successful-completion", "receipt_core": receipt_core, "completed_receipt_digest": digest(receipt_core)}
        state_digest = _persist(store, lease, completed, previous_digest=state_digest)
        _write_report(report_path, completed, capabilities, "successful-completion")
        return completed, state_digest, report_path, frozen_path, candidates, "successful-completion"
    if request.get("proposals") is None:
        _write_report(report_path, base, capabilities, "operator-held")
        return base, state_digest, report_path, frozen_path, candidates, None
    proposals, proposal_digests, _ = _proposal_records(candidates, request.get("proposals"), run_identity=identity, frozen_digest=frozen_digest, report_path=report_path, configured_project=settings.tracker.get("project_name") if settings.tracker.get("backend") == "linear" else None)
    proposed = {**base, "phase": "propose", "proposal_payloads": proposals, "proposal_payload_digests": proposal_digests}
    state_digest = _persist(store, lease, proposed, previous_digest=state_digest)
    _write_report(report_path, proposed, capabilities, "operator-held")
    if context == "unattended":
        if notification is None:
            capabilities["notification-thread"] = {"status": "stop", "mechanism": "scheduled draft requires send and thread read-back"}
            return proposed, state_digest, report_path, frozen_path, candidates, "operator-held"
        # Persist the attempt before dispatch. The notification provider performs
        # its own destination read-back and returns that observation.
        target = settings.notify.get("user_key")
        if not isinstance(target, str) or not target:
            capabilities["notification-thread"] = {"status": "stop", "mechanism": "configured notification target is absent"}
            return proposed, state_digest, report_path, frozen_path, candidates, "operator-held"
        rendered = _report_text(proposed, capabilities, "operator-held").decode()
        initial_attempt = {"kind": "initial", "target": target, "proposal_set_digest": digest(proposal_digests), "rendered_payload": rendered, "rendered_payload_digest": digest(rendered), "idempotency_key": digest({"session": identity["session"], "kind": "initial"}), "status": "attempting", "response": None, "read_back": None}
        operation = {**initial_attempt, "attempts": [initial_attempt]}
        delivering = {**proposed, "phase": "notification-delivery", "notification_operations": [operation]}
        state_digest = _persist(store, lease, delivering, previous_digest=state_digest)
        observation = notification.send_and_read_back(target, rendered, identity["session"])
        if observation.status == "verified" and not _notification_read_back_exact(
            operation, observation.read_back, identity["session"]
        ):
            observation = ProviderObservation("ambiguous", observation.response, observation.read_back)
        attempt = {**{name: item for name, item in operation.items() if name != "attempts"}, "status": observation.status, "response": observation.response, "read_back": observation.read_back}
        operation = {**attempt, "attempts": [initial_attempt, attempt]}
        verified_notification = observation.status == "verified" and _notification_read_back_exact(
            operation, observation.read_back, identity["session"]
        )
        if not verified_notification:
            held = {**delivering, "notification_operations": [operation]}
            state_digest = _persist(store, lease, held, previous_digest=state_digest)
            capabilities["notification-thread"] = {"status": "operator-held", "mechanism": "notification was not authoritatively verified"}
            return held, state_digest, report_path, frozen_path, candidates, "operator-held"
        awaiting = {**proposed, "phase": "awaiting-approval", "approval": None, "notification_thread_reference": observation.read_back.get("thread_reference"), "notification_operations": [operation], "decisions": []}
        state_digest = _persist(store, lease, awaiting, previous_digest=state_digest)
        capabilities["notification-thread"] = {"status": "ready", "mechanism": "exact message independently read back"}
        return awaiting, state_digest, report_path, frozen_path, candidates, None
    capabilities["notification-thread"] = {"status": "degraded", "mechanism": "interactive current-session presentation"}
    awaiting = {**proposed, "phase": "awaiting-approval", "approval": None, "notification_thread_reference": None, "notification_operations": [], "decisions": []}
    state_digest = _persist(store, lease, awaiting, previous_digest=state_digest)
    _write_report(report_path, awaiting, capabilities, "operator-held")
    return awaiting, state_digest, report_path, frozen_path, candidates, None


def _resume_reserved(
    settings: Settings,
    store: ArtifactStore,
    lease: GateLease,
    state: dict[str, Any],
    state_digest: str,
    request: dict[str, Any],
    capabilities: dict[str, dict[str, str]],
) -> tuple[dict[str, Any], str, Path]:
    frozen_raw = decode_bytes(state["frozen_snapshot"]["raw"])
    candidates = parse(frozen_raw)
    report_path = store.report_path(session=state["run_identity"]["session"], day=today_string(), root=state["run_identity"]["repository_identity"]["root"])
    _require_writable_directory(report_path.parent)
    proposals, proposal_digests, _ = _proposal_records(
        candidates,
        request.get("proposals"),
        run_identity=state["run_identity"],
        frozen_digest=state["frozen_inbox_digest"],
        report_path=report_path,
        configured_project=settings.tracker.get("project_name") if settings.tracker.get("backend") == "linear" else None,
    )
    proposed = {**state, "phase": "propose", "proposal_payloads": proposals, "proposal_payload_digests": proposal_digests}
    state_digest = _persist(store, lease, proposed, previous_digest=state_digest)
    capabilities["notification-thread"] = {"status": "degraded", "mechanism": "interactive current-session presentation"}
    awaiting = {**proposed, "phase": "awaiting-approval", "approval": None, "notification_thread_reference": None, "notification_operations": [], "decisions": []}
    state_digest = _persist(store, lease, awaiting, previous_digest=state_digest)
    _write_report(report_path, awaiting, capabilities, "operator-held")
    return awaiting, state_digest, report_path


def _approval_authority(
    state: dict[str, Any],
    request: dict[str, Any],
    approval_context: ApprovalContext | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    supplied = request.get("approval")
    if not isinstance(supplied, dict):
        return None
    if approval_context is None:
        raise TriageError("approval requires a trusted runtime context", outcome="operator-held")
    displayed = state["proposal_payload_digests"]
    displayed_set_digest = digest(displayed)
    source_read_back = approval_context.source_read_back
    if supplied.get("proposal_set_digest") != displayed_set_digest:
        raise TriageError("approval is not bound to the displayed proposal set", outcome="operator-held")
    if not isinstance(source_read_back, dict) or source_read_back.get("proposal_set_digest") != displayed_set_digest or source_read_back.get("payload_digests") != displayed:
        raise TriageError("approval source did not read back the displayed payload digests", outcome="operator-held")
    command = supplied.get("command")
    if not isinstance(command, str):
        raise TriageError("approval command must be exact", outcome="operator-held")
    digests = {proposal["candidate_id"]: proposal["payload_digest"] for proposal in state["proposal_payloads"]}
    decisions = parse_commands(command, digests)
    approval = approval_record(
        decisions,
        context=approval_context,
        proposal_set_digest=displayed_set_digest,
        command_text=command,
    )
    return decisions, approval


def _apply_approval(
    settings: Settings,
    store: ArtifactStore,
    lease: GateLease,
    state: dict[str, Any],
    state_digest: str,
    request: dict[str, Any],
    capabilities: dict[str, dict[str, str]],
    tracker: TrackerProvider | None,
    approval_context: ApprovalContext | None,
) -> tuple[dict[str, Any], str, str]:
    authority = _approval_authority(state, request, approval_context)
    if authority is None:
        return state, state_digest, "operator-held"
    decisions, approval = authority
    if settings.tracker.get("backend") == "linear":
        filed_ids = {item["candidate_id"] for item in decisions if item["decision"] == "file"}
        if any(item["candidate_id"] in filed_ids and item["payload"]["project"] != settings.tracker.get("project_name") for item in state["proposal_payloads"]):
            raise TriageError("approved Linear project differs from configured destination before tracker-write", outcome="operator-held")
    if any(decision["decision"] == "modify" for decision in decisions):
        modified = deepcopy(state["proposal_payloads"])
        modification = next(decision for decision in decisions if decision["decision"] == "modify")
        for proposal in modified:
            if proposal["candidate_id"] != modification["candidate_id"]:
                continue
            core = {**proposal["payload_core"], "body_without_marker": modification["replacement_body"]}
            core_digest = digest(core)
            marker = _marker(state["run_identity"]["session"], proposal["candidate_id"], core_digest)
            payload = {**proposal["payload"], "body": modification["replacement_body"].rstrip() + "\n\n" + marker}
            proposal.update({"payload_core": core, "payload_core_digest": core_digest, "marker": marker, "payload": payload, "payload_digest": digest(payload)})
        proposal_digests = [proposal["payload_digest"] for proposal in modified]
        old_binding = modified[0]["report_binding"]
        report_core = {
            "run_identity": state["run_identity"],
            "frozen_inbox_digest": state["frozen_inbox_digest"],
            "proposals": [
                {"candidate_id": proposal["candidate_id"], "source_block_digest": proposal["source_block_digest"], "payload_digest": proposal["payload_digest"]}
                for proposal in modified
            ],
        }
        binding = {"path": old_binding["path"], "report_core": report_core, "report_core_digest": digest(report_core)}
        modified = [{**proposal, "report_binding": binding} for proposal in modified]
        represented = {**state, "proposal_payloads": modified, "proposal_payload_digests": proposal_digests, "approval": None, "decisions": []}
        state_digest = _persist(store, lease, represented, previous_digest=state_digest)
        capabilities["tracker-write-readback"] = {"status": "not-triggered", "mechanism": "modified payload requires re-presentation and later approval"}
        return represented, state_digest, "operator-held"
    filed = [decision for decision in decisions if decision["decision"] == "file"]
    archived_decisions = [decision for decision in decisions if decision["decision"] == "archive"]
    if not filed and not archived_decisions:
        completed = {**state, "phase": "completed", "approval": approval, "decisions": decisions}
        completed.pop("notification_thread_reference", None)
        completed.pop("notification_operations", None)
        receipt_core = {"route": "decision-only", "outcome": "degraded-success" if capabilities["notification-thread"]["status"] == "degraded" else "successful-completion", "run_identity": state["run_identity"], "frozen_inbox_digest": state["frozen_inbox_digest"], "proposal_payloads": state["proposal_payloads"], "approval": approval, "decisions": decisions, "operations": [], "attempts": []}
        completed["completion"] = {"route": "decision-only", "outcome": receipt_core["outcome"], "receipt_core": receipt_core, "completed_receipt_digest": digest(receipt_core)}
        # Completed routes have retained route authority, so validation is
        # performed by the completed-shape validator rather than awaiting keys.
        state_digest = atomic_replace(store.state_path, dumps(completed), expected_digest=state_digest)
        return completed, state_digest, receipt_core["outcome"]
    writing = {**state, "phase": "tracker-write", "approval": approval, "decisions": decisions, "operations": []}
    state_digest = _persist(store, lease, writing, previous_digest=state_digest)
    if store.mode == "test":
        operations = [{"candidate_id": decision["candidate_id"], "decision": "file", "proposal_digest": decision["proposal_digest"], "status": "would-create", "response": None, "returned_identifier": None, "read_back": None} for decision in filed]
        rendered = {**writing, "operations": operations}
        state_digest = _persist(store, lease, rendered, previous_digest=state_digest)
        receipt_core = {"route": "test-render", "outcome": "degraded-success" if capabilities["notification-thread"]["status"] == "degraded" else "successful-completion", "run_identity": state["run_identity"], "frozen_inbox_digest": state["frozen_inbox_digest"], "proposal_payloads": state["proposal_payloads"], "approval": approval, "decisions": decisions, "operations": operations, "attempts": [], "proposed_diff": _test_render_diff(settings, rendered)}
        completed = {**rendered, "phase": "completed", "completion": {"route": "test-render", "outcome": receipt_core["outcome"], "receipt_core": receipt_core, "completed_receipt_digest": digest(receipt_core)}}
        state_digest = atomic_replace(store.state_path, dumps(completed), expected_digest=state_digest)
        return completed, state_digest, receipt_core["outcome"]
    if tracker is None:
        capabilities["tracker-write-readback"] = _tracker_unavailable(decisions, "approved payload requires tracker provider")
        return writing, state_digest, "operator-held"
    return _advance_tracker_batch(settings, store, lease, writing, state_digest, capabilities, tracker)


def _tracker_unavailable(decisions: list[dict[str, Any]], held_mechanism: str) -> dict[str, str]:
    """Report a missing tracker as holding only when an approved decision files."""
    if not any(decision["decision"] == "file" for decision in decisions):
        return {"status": "not-triggered", "mechanism": "archive-only approval files no tracker payload; continue with finalize"}
    return {"status": "operator-held", "mechanism": held_mechanism}


def _advance_tracker_batch(
    settings: Settings,
    store: ArtifactStore,
    lease: GateLease,
    writing: dict[str, Any],
    state_digest: str,
    capabilities: dict[str, dict[str, str]],
    tracker: TrackerProvider,
) -> tuple[dict[str, Any], str, str]:
    destination = tracker_destination(settings.tracker)
    operations: list[dict[str, Any]] = deepcopy(writing.get("operations", []))
    proposals = {proposal["candidate_id"]: proposal for proposal in writing["proposal_payloads"]}
    filed = [decision for decision in writing["decisions"] if decision["decision"] == "file"]
    if operations and operations[-1].get("status") != "verified":
        pending = operations[-1]
        proposal = proposals[pending["candidate_id"]]
        matches = tracker.search(destination, proposal["marker"])
        exact = [match for match in matches if tracker_payload_matches(match.get("payload"), proposal["payload"])]
        reconciliation_route = (
            "failed-response-then-exact-read-back"
            if pending.get("status") == "failed"
            else "ambiguous-response-then-exact-read-back"
        )
        reconciliation = {
            **pending,
            "status": "verified" if len(matches) == 1 and len(exact) == 1 else "ambiguous",
            "response": pending.get("response"),
            "returned_identifier": exact[0]["identifier"] if len(matches) == 1 and len(exact) == 1 else None,
            "read_back": exact[0] if len(matches) == 1 and len(exact) == 1 else {"matches": matches},
            "verified_route": reconciliation_route if len(matches) == 1 and len(exact) == 1 else None,
            "search_read_back": matches,
        }
        operations[-1] = reconciliation
        attempts = [*writing.get("attempts", []), reconciliation]
        verified_ids = [item["returned_identifier"] for item in operations if item["status"] == "verified"]
        writing = {**writing, "operations": operations, "attempts": attempts, "verified_tracker_identifiers": verified_ids}
        state_digest = _persist(store, lease, writing, previous_digest=state_digest)
        if reconciliation["status"] != "verified":
            capabilities["tracker-write-readback"] = {"status": "operator-held", "mechanism": "retained tracker attempt is not authoritatively reconciled"}
            return writing, state_digest, "operator-held"
    for decision in filed[len(operations):]:
        proposal = proposals[decision["candidate_id"]]
        matches = tracker.search(destination, proposal["marker"])
        exact = [match for match in matches if tracker_payload_matches(match.get("payload"), proposal["payload"])]
        if len(matches) == 1 and len(exact) == 1:
            operation = {"candidate_id": decision["candidate_id"], "decision": "file", "proposal_digest": proposal["payload_digest"], "marker": proposal["marker"], "destination": destination, "status": "verified", "response": None, "returned_identifier": exact[0]["identifier"], "read_back": exact[0], "verified_route": "pre-existing-exact-match", "search_read_back": matches}
            operations.append(operation)
            writing = {**writing, "operations": operations, "verified_tracker_identifiers": [item["returned_identifier"] for item in operations]}
            state_digest = _persist(store, lease, writing, previous_digest=state_digest)
            continue
        if matches:
            operation = {"candidate_id": decision["candidate_id"], "decision": "file", "proposal_digest": proposal["payload_digest"], "marker": proposal["marker"], "destination": destination, "status": "ambiguous", "response": None, "returned_identifier": None, "read_back": {"matches": matches}, "verified_route": None, "search_read_back": matches}
            operations.append(operation)
            writing = {**writing, "operations": operations}
            state_digest = _persist(store, lease, writing, previous_digest=state_digest)
            capabilities["tracker-write-readback"] = {"status": "operator-held", "mechanism": "marker read-back is non-exact or multiple"}
            return writing, state_digest, "operator-held"
        attempting = {"candidate_id": decision["candidate_id"], "decision": "file", "proposal_digest": proposal["payload_digest"], "marker": proposal["marker"], "destination": destination, "status": "attempting", "response": None, "returned_identifier": None, "read_back": None, "verified_route": None, "search_read_back": []}
        operations.append(attempting)
        writing = {**writing, "operations": operations, "attempts": [*writing["attempts"], attempting]}
        state_digest = _persist(store, lease, writing, previous_digest=state_digest)
        observed = tracker.create(destination, proposal["payload"])
        read_back = observed.read_back
        identifier = read_back.get("identifier") if isinstance(read_back, dict) else None
        final = {**attempting, "status": observed.status, "response": observed.response, "returned_identifier": identifier, "read_back": read_back, "verified_route": observed.verified_route}
        operations[-1] = final
        attempts = [*writing["attempts"], final]
        verified_ids = [item["returned_identifier"] for item in operations if item["status"] == "verified"]
        writing = {**writing, "operations": operations, "attempts": attempts, "verified_tracker_identifiers": verified_ids}
        state_digest = _persist(store, lease, writing, previous_digest=state_digest)
        if observed.status != "verified":
            capabilities["tracker-write-readback"] = {"status": "operator-held", "mechanism": "tracker create is unresolved after authoritative read-back"}
            return writing, state_digest, "operator-held"
    capabilities["tracker-write-readback"] = {"status": "ready", "mechanism": "every approved payload authoritatively read back"}
    return writing, state_digest, "operator-held"


def _unattended_reminder(
    settings: Settings,
    store: ArtifactStore,
    lease: GateLease,
    state: dict[str, Any],
    state_digest: str,
    capabilities: dict[str, dict[str, str]],
    notification: NotificationProvider | None,
) -> tuple[dict[str, Any], str]:
    operations = state["notification_operations"]
    if any(operation.get("kind") == "reminder" for operation in operations):
        capabilities["notification-thread"] = {"status": "operator-held", "mechanism": "the single reminder attempt is already retained"}
        return state, state_digest
    target = settings.notify.get("user_key")
    if notification is None or not isinstance(target, str) or not target:
        capabilities["notification-thread"] = {"status": "operator-held", "mechanism": "unattended reminder provider or target is unavailable"}
        return state, state_digest
    rendered = _report_text(state, capabilities, "operator-held").decode()
    reminder_attempt = {
        "kind": "reminder",
        "target": target,
        "proposal_set_digest": digest(state["proposal_payload_digests"]),
        "rendered_payload": rendered,
        "rendered_payload_digest": digest(rendered),
        "idempotency_key": digest({"session": state["run_identity"]["session"], "kind": "reminder"}),
        "status": "attempting",
        "response": None,
        "read_back": None,
    }
    operation = {**reminder_attempt, "attempts": [reminder_attempt]}
    attempting = {**state, "notification_operations": [*operations, operation]}
    state_digest = _persist(store, lease, attempting, previous_digest=state_digest)
    observed = notification.send_and_read_back(target, rendered, state["run_identity"]["session"])
    if observed.status == "verified" and not _notification_read_back_exact(
        operation, observed.read_back, state["run_identity"]["session"]
    ):
        observed = ProviderObservation("ambiguous", observed.response, observed.read_back)
    attempt = {**{name: item for name, item in operation.items() if name != "attempts"}, "status": observed.status, "response": observed.response, "read_back": observed.read_back}
    retained = {**attempt, "attempts": [reminder_attempt, attempt]}
    updated = {**attempting, "notification_operations": [*operations, retained]}
    state_digest = _persist(store, lease, updated, previous_digest=state_digest)
    capabilities["notification-thread"] = {
        "status": "ready" if observed.status == "verified" else "operator-held",
        "mechanism": "reminder independently read back" if observed.status == "verified" else "reminder result is unresolved",
    }
    return updated, state_digest


def _resume_notification_delivery(
    store: ArtifactStore,
    lease: GateLease,
    state: dict[str, Any],
    state_digest: str,
    capabilities: dict[str, dict[str, str]],
    notification: NotificationProvider | None,
) -> tuple[dict[str, Any], str, str]:
    operations = state.get("notification_operations")
    if not isinstance(operations, list) or len(operations) != 1 or operations[0].get("kind") != "initial":
        raise TriageError("notification delivery evidence is malformed", outcome="operator-held")
    operation = operations[0]
    rendered = operation.get("rendered_payload")
    if not isinstance(rendered, str) or operation.get("rendered_payload_digest") != digest(rendered):
        raise TriageError("notification delivery payload binding mismatch", outcome="operator-held")
    reader = getattr(notification, "read_back", None) if notification is not None else None
    if not callable(reader):
        capabilities["notification-thread"] = {"status": "operator-held", "mechanism": "notification read-back provider is unavailable"}
        return state, state_digest, "operator-held"
    observed = reader(operation["target"], rendered, state["run_identity"]["session"])
    attempt = {**{name: item for name, item in operation.items() if name != "attempts"}, "status": observed.status, "response": observed.response, "read_back": observed.read_back}
    retained = {**attempt, "attempts": [*operation.get("attempts", []), attempt]}
    if observed.status != "verified" or not _notification_read_back_exact(
        operation, observed.read_back, state["run_identity"]["session"]
    ):
        held = {**state, "notification_operations": [retained]}
        state_digest = _persist(store, lease, held, previous_digest=state_digest)
        capabilities["notification-thread"] = {"status": "operator-held", "mechanism": "notification read-back remains unresolved"}
        return held, state_digest, "operator-held"
    awaiting = {
        **state,
        "phase": "awaiting-approval",
        "approval": None,
        "notification_thread_reference": observed.read_back["thread_reference"],
        "notification_operations": [retained],
        "decisions": [],
    }
    state_digest = _persist(store, lease, awaiting, previous_digest=state_digest)
    capabilities["notification-thread"] = {"status": "ready", "mechanism": "retained delivery independently read back"}
    return awaiting, state_digest, "operator-held"


def _frozen_candidates(state: dict[str, Any]) -> list[Candidate]:
    candidates = []
    for proposal in state["proposal_payloads"]:
        source = proposal["source_block"]
        raw = decode_bytes(source["source_block"])
        if digest_bytes(raw) != source["source_block_digest"]:
            raise TriageError("frozen proposal source bytes changed", outcome="operator-held")
        candidates.append(Candidate(source["candidate_id"], source["title"], raw, source["source_block_digest"], 0, 0))
    return candidates


def _validate_frozen_artifact(store: ArtifactStore, state: dict[str, Any]) -> Path:
    frozen_path = store.resolve(state["frozen_snapshot"]["path"])
    _, frozen_raw = observe(frozen_path)
    if frozen_raw is None:
        raise TriageError("published frozen snapshot artifact is missing")
    try:
        artifact = loads_exact(frozen_raw)
    except Exception as exc:
        raise TriageError("published frozen snapshot artifact is malformed") from exc
    if (
        not isinstance(artifact, dict)
        or set(artifact) != {
            "kind", "schema_version", "run_identity", "frozen_inbox_digest",
            "frozen_snapshot",
        }
        or artifact.get("kind") != "triage-frozen-inbox"
        or isinstance(artifact.get("schema_version"), bool)
        or artifact.get("schema_version") != 1
        or artifact.get("run_identity") != state["run_identity"]
        or artifact.get("frozen_inbox_digest") != state["frozen_inbox_digest"]
        or artifact.get("frozen_snapshot") != state["frozen_snapshot"]
    ):
        raise TriageError("published frozen snapshot artifact does not match active state")
    return frozen_path


def _test_render_diff(settings: Settings, state: dict[str, Any]) -> str:
    projection = deepcopy(state)
    projection["operations"] = [
        {**operation, "status": "verified"}
        for operation in projection["operations"]
    ]
    frozen_inbox = decode_bytes(state["frozen_snapshot"]["raw"])
    archive = settings.paths.archive.read_bytes()
    marker = f"## {today_string()} — Proposed triage archive sweep\n\n".encode()
    proposed_inbox, proposed_archive = render_sweep(
        frozen_inbox,
        archive,
        _frozen_candidates(state),
        projection,
        marker,
    )
    pieces = []
    for before, after, path in (
        (frozen_inbox, proposed_inbox, str(settings.paths.friction_log.relative_to(settings.paths.repo))),
        (archive, proposed_archive, str(settings.paths.archive.relative_to(settings.paths.repo))),
    ):
        pieces.extend(difflib.unified_diff(
            before.decode("utf-8").splitlines(),
            after.decode("utf-8").splitlines(),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            lineterm="",
        ))
    return "\n".join(pieces) + "\n"


def _branch_pattern_regex(pattern: str) -> re.Pattern[str]:
    escaped = re.escape(pattern)
    escaped = escaped.replace(re.escape("{date}"), r"(?P<date>\d{4}-\d{2}-\d{2})")
    # Sessions come from `new_run_identity`, which uses `uuid4().hex`.
    escaped = escaped.replace(re.escape("{session}"), r"(?P<session>[0-9a-f]{8})")
    return re.compile(escaped)


def _legacy_pattern_without_session(pattern: str) -> str | None:
    """The pattern a previous engine without `{session}` would have rendered
    (#807): the placeholder and the run of separator characters beside it
    removed. The motivating case is this repo's own upgrade, the default moving
    from `chore/triage-{date}` to `chore/triage-{date}-{session}`; a branch the
    old default wrote must still parse under the new one. For a custom pattern
    this is a best guess at its session-less form, and a miss fails closed."""
    index = pattern.find("{session}")
    if index == -1:
        return None
    start, end = index, index + len("{session}")
    # Drop the separator on the side facing `{date}`: the text between the two
    # placeholders is what `{session}` was added into.
    if index > pattern.find("{date}"):
        while start > 0 and not pattern[start - 1].isalnum() and pattern[start - 1] != "}":
            start -= 1
    else:
        while end < len(pattern) and not pattern[end].isalnum() and pattern[end] != "{":
            end += 1
    return pattern[:start] + pattern[end:]


def _branch_date(settings: Settings, branch: Any, session: str) -> str:
    """Parse the date out of a finalization branch, binding it to `session`
    (this run's own `run_identity.session`) whenever the configured pattern
    carries `{session}`. A branch a previous engine wrote under a pattern
    lacking `{session}` (this repo's own pre-#807 default) still parses: no
    session segment means no session to bind."""
    if not isinstance(branch, str):
        raise TriageError("commit update branch date is not bound", outcome="operator-held")
    pattern = settings.triage_branch_pattern
    match = _branch_pattern_regex(pattern).fullmatch(branch)
    if match is not None:
        if "{session}" in pattern and match.group("session") != session[:8]:
            raise TriageError("commit update branch session prefix does not bind this run", outcome="operator-held")
        return match.group("date")
    legacy_pattern = _legacy_pattern_without_session(pattern)
    if legacy_pattern is not None:
        legacy_match = _branch_pattern_regex(legacy_pattern).fullmatch(branch)
        if legacy_match is not None:
            return legacy_match.group("date")
    raise TriageError("commit update branch date is not bound", outcome="operator-held")


def _validate_commit_updates(
    state: dict[str, Any], settings: Settings, intent: dict[str, Any]
) -> None:
    inbox_rel = str(settings.paths.friction_log.relative_to(settings.paths.repo))
    archive_rel = str(settings.paths.archive.relative_to(settings.paths.repo))
    expected_paths = sorted([inbox_rel, archive_rel])
    updates = intent.get("updates")
    if (
        intent.get("paths") != expected_paths
        or not isinstance(updates, list)
        or [update.get("path") for update in updates if isinstance(update, dict)] != expected_paths
        or any(
            not isinstance(update, dict)
            or set(update) != {
                "path", "previous_content", "previous_digest", "content", "content_digest",
            }
            for update in updates
        )
    ):
        raise TriageError("commit update path set is invalid", outcome="operator-held")
    decoded: dict[str, tuple[bytes, bytes]] = {}
    try:
        for update in updates:
            previous = decode_bytes(update["previous_content"])
            content = decode_bytes(update["content"])
            if (
                digest_bytes(previous) != update["previous_digest"]
                or digest_bytes(content) != update["content_digest"]
            ):
                raise TriageError("commit update digest mismatch", outcome="operator-held")
            decoded[update["path"]] = (previous, content)
    except (KeyError, TypeError, ValueError, CanonicalError) as exc:
        raise TriageError("commit update content is malformed", outcome="operator-held") from exc
    branch_date = _branch_date(settings, intent.get("branch"), state["run_identity"]["session"])
    marker_text = intent.get("migration_marker")
    expected_marker = (
        f"## {branch_date} — Backlog migrated by triage session "
        f"{state['run_identity']['session']}\n\n"
    )
    if marker_text != expected_marker:
        raise TriageError("commit migration marker is not bound to its branch", outcome="operator-held")
    marker = expected_marker.encode()
    committed = (decoded[inbox_rel][1], decoded[archive_rel][1])
    # A sweep an older engine committed — before #812 without the marker record,
    # before #818 without source entries and with a separate same-date archive
    # section, before #187 with earlier markers left in the inbox, before #1018 with
    # an emptied section's intro left in the inbox, before #1474 with the blank lines
    # around a removed entry left as they fell — left states (completed, or mid-finalization across an upgrade) that
    # must still validate. Every rendering is a deterministic function of the same
    # approved state and prior bytes; a commit matching none of them is rejected.
    renderings = (
        render_sweep(decoded[inbox_rel][0], decoded[archive_rel][0], _frozen_candidates(state), state, marker, rendering=rendering)
        for rendering in RENDERINGS
    )
    if not any(committed == rendered for rendered in renderings):
        raise TriageError("commit updates do not match the approved sweep", outcome="operator-held")
    authority = intent.get("authority_read_back")
    if (
        not isinstance(authority, dict)
        or authority.get("paths") != expected_paths
        or not isinstance(authority.get("staged_tree"), str)
    ):
        raise TriageError("commit updates lack staged-tree authority", outcome="operator-held")


def _forge_attempt(
    store: ArtifactStore,
    lease: GateLease,
    state: dict[str, Any],
    state_digest: str,
    forge: ForgeProvider,
    kind: str,
    intent: dict[str, Any],
) -> tuple[dict[str, Any], str, ProviderObservation]:
    operations = deepcopy(state.get("finalization_operations", []))
    retry = bool(
        operations
        and operations[-1].get("kind") == kind
        and (operations[-1].get("status") == "unsettled" or (kind == "branch-create" and operations[-1].get("status") == "failed"))
    )
    attempt = {"kind": kind, "intent": intent, "intent_digest": digest(intent), "status": "attempting", "response": None, "read_back": None}
    if retry:
        prior_attempts = operations[-1].get("attempts", [])
        operation = {**attempt, "attempts": [*prior_attempts, attempt]}
        operations[-1] = operation
    else:
        operation = {**attempt, "attempts": [attempt]}
        operations.append(operation)
    attempting = {**state, "phase": "forge-finalize", "finalization_operations": operations}
    state_digest = _persist(store, lease, attempting, previous_digest=state_digest)
    if kind == "commit":
        _validate_commit_updates(state, store.settings, intent)
        worktree = Path(intent["worktree"]).resolve()
        for update in intent.get("updates", []):
            relative = Path(update["path"])
            target = (worktree / relative).resolve()
            if relative.is_absolute() or not target.is_relative_to(worktree):
                raise TriageError("commit update path escapes the isolated worktree", outcome="operator-held")
            content = decode_bytes(update["content"])
            if digest_bytes(content) != update.get("content_digest"):
                raise TriageError("commit update content digest mismatch", outcome="operator-held")
            atomic_replace(target, content, expected_digest=update.get("previous_digest"))
    observed = forge.perform(kind, intent)
    if observed.status == "verified":
        if not isinstance(observed.read_back, dict):
            observed = ProviderObservation("ambiguous", observed.response, observed.read_back)
        else:
            try:
                _verify_forge_read_back(kind, intent, observed.read_back)
            except TriageError:
                observed = ProviderObservation("ambiguous", observed.response, observed.read_back)
    final_attempt = {**attempt, "status": observed.status, "response": observed.response, "read_back": observed.read_back}
    operations[-1] = {**final_attempt, "attempts": [*operation["attempts"], final_attempt]}
    repository_evidence = [*attempting["repository_evidence"]]
    pull_request_evidence = [*attempting["pull_request_evidence"]]
    if observed.status == "verified":
        if kind in {"branch-create", "commit", "push"}:
            repository_evidence.append(operations[-1])
        else:
            pull_request_evidence.append(operations[-1])
    updated = {**attempting, "finalization_operations": operations, "repository_evidence": repository_evidence, "pull_request_evidence": pull_request_evidence}
    state_digest = _persist(store, lease, updated, previous_digest=state_digest)
    return updated, state_digest, observed


def _archive_summary(state: dict[str, Any], settings: Settings) -> dict[str, Any]:
    operations = state["finalization_operations"]
    if len(operations) < 5 or [item.get("kind") for item in operations[:5]] != ["branch-create", "commit", "push", "pull-request", "pr-watch"]:
        raise TriageError("finalization evidence is not a complete reviewed prefix", outcome="operator-held")
    if any(item.get("status") != "verified" for item in operations[:5]):
        raise TriageError("finalization evidence is not verified", outcome="operator-held")
    branch, _commit, push, _pull_request, review = [item["read_back"] for item in operations[:5]]
    return {
        "repository": branch["repository"],
        "base": settings.protected_branch,
        "branch": branch["branch"],
        "commit": push["remote_head"],
        "pr": review["url"],
        "observed_head": review["headRefOid"],
        "reviewed_head": review["reviewed_head"],
        "pr_watch_receipt": review["receipt"],
    }


def _sweep_cleanup_kept(reason: str) -> dict[str, Any]:
    return {name: {"result": "kept", "reason": reason} for name in SWEEP_CLEANUP_ARTIFACTS}


def _sweep_cleanup(
    settings: Settings, forge: ForgeProvider | None, state: dict[str, Any], archive: dict[str, Any]
) -> dict[str, Any]:
    """Best-effort retirement of this sweep's own worktree, local branch, and
    remote branch after a verified merge read-back (#807). Each artifact's guard
    is independent and idempotent, and nothing here can prevent completion: a
    provider outage or an unexpected exception is recorded as `kept` with a
    reason, never raised, since a run whose merge verified must still complete."""
    branch_operation = next(
        (item for item in state["finalization_operations"] if item.get("kind") == "branch-create"), None
    )
    if forge is None or not isinstance(branch_operation, dict) or not isinstance(branch_operation.get("read_back"), dict):
        return _sweep_cleanup_kept("sweep-cleanup provider or branch-create read-back is unavailable")
    worktree_path = Path(branch_operation["read_back"]["worktree"]).resolve()
    if _worktree_conflicts_with_checkout(worktree_path, settings.paths.repo):
        # The same conflict guard `_advance_finalize` applies before ever using an
        # isolated worktree: retirement never touches the caller's own checkout.
        return _sweep_cleanup_kept("sweep-cleanup worktree conflicts with the caller checkout")
    intent = {
        "repository": archive["repository"],
        "branch": archive["branch"],
        "worktree": str(worktree_path),
        "base": archive["base"],
        "pushed_head": archive["commit"],
    }
    try:
        observed = forge.perform("sweep-cleanup", intent)
    except Exception as exc:  # noqa: BLE001 - cleanup never un-completes a verified merge
        return _sweep_cleanup_kept(f"sweep-cleanup raised: {exc}")
    # Only a verified answer is evidence of what cleanup did (#827): a record
    # that says `removed` under any other status is not believed.
    if observed.status != "verified":
        return _sweep_cleanup_kept(f"sweep-cleanup provider answered {observed.status}")
    # The completion validator is the one definition of a well-formed record,
    # so the write accepts exactly what every later read will: anything it
    # refuses is recorded as `kept` rather than written through.
    result = observed.read_back
    try:
        if not isinstance(result, dict):
            raise TriageError("sweep cleanup record has the wrong shape")
        validate_sweep_cleanup(result)
    except TriageError:
        return _sweep_cleanup_kept("sweep-cleanup provider returned a malformed result")
    return result


def _verify_forge_read_back(kind: str, intent: dict[str, Any], read_back: dict[str, Any]) -> None:
    if kind == "branch-create":
        required = (read_back.get("repository") == intent["repository"] and read_back.get("branch") == intent["branch"] and read_back.get("worktree") == intent["worktree"] and read_back.get("head") == read_back.get("base") == intent["finalize_base_head"])
    elif kind == "commit":
        required = (read_back.get("repository") == intent["repository"] and read_back.get("branch") == intent["branch"] and read_back.get("base") == intent["base"] and read_back.get("worktree") == intent["worktree"] and read_back.get("subject") == intent["subject"] and read_back.get("paths") == intent["paths"] and read_back.get("tree") == intent["authority_read_back"]["staged_tree"])
    elif kind == "push":
        required = (read_back.get("repository") == intent["repository"] and read_back.get("branch") == intent["branch"] and read_back.get("remote_head") == intent["commit"] and read_back.get("tree") == intent["tree"])
    elif kind == "pull-request":
        required = (read_back.get("baseRefName") == intent["base_branch"] and read_back.get("headRefName") == intent["branch"] and read_back.get("headRefOid") == intent["head"] and read_back.get("isDraft") is False and read_back.get("files") == intent["paths"])
    elif kind == "pr-watch":
        required = (
            read_back.get("url") == intent["pr"]
            and read_back.get("baseRefName") == intent["base_branch"]
            and read_back.get("headRefOid") == intent["head"]
            and read_back.get("reviewed_head") == intent["head"]
            and terminal_pr_watch_receipt(
                read_back.get("receipt"), head=intent["head"], url=intent["pr"]
            )
        )
    elif kind == "merge-read-back":
        required = (read_back.get("url") == intent["pr"] and read_back.get("baseRefName") == intent["base"] and read_back.get("headRefOid") == intent["reviewed_head"] and read_back.get("merged") is True)
    else:
        required = False
    if not required:
        raise TriageError(f"{kind} authoritative read-back does not match its intent", outcome="operator-held")


def _validate_forge_prefix(
    operations: list[dict[str, Any]], state: dict[str, Any], settings: Settings
) -> None:
    for operation in operations:
        if operation.get("kind") == "commit" and isinstance(operation.get("intent"), dict):
            _validate_commit_updates(state, settings, operation["intent"])
        if operation.get("status") == "verified":
            read_back = operation.get("read_back")
            if not isinstance(read_back, dict):
                raise TriageError("verified forge operation lacks read-back", outcome="operator-held")
            _verify_forge_read_back(operation["kind"], operation["intent"], read_back)
    for previous, current in zip(operations, operations[1:], strict=False):
        if previous.get("status") != "verified":
            break
        read_back = previous["read_back"]
        intent = current["intent"]
        if current["kind"] == "commit":
            bound = all(intent.get(name) == read_back.get(name) for name in ("repository", "branch", "worktree")) and intent.get("base") == read_back.get("head")
        elif current["kind"] == "push":
            bound = all(intent.get(name) == read_back.get(name) for name in ("repository", "branch", "worktree", "tree")) and intent.get("commit") == read_back.get("commit")
        elif current["kind"] == "pull-request":
            bound = intent.get("repository") == read_back.get("repository") and intent.get("branch") == read_back.get("branch") and intent.get("head") == read_back.get("remote_head")
        elif current["kind"] == "pr-watch":
            bound = intent.get("head") == read_back.get("headRefOid") and intent.get("pr") == read_back.get("url")
        elif current["kind"] == "merge-read-back":
            bound = intent.get("reviewed_head") == read_back.get("reviewed_head") and intent.get("pr") == read_back.get("url")
        else:
            bound = False
        if not bound:
            raise TriageError("forge predecessor binding mismatch", outcome="operator-held")


class ForgePrefixError(TriageError):
    """A `validate_session_state` failure in the forge-prefix checks, so a
    refusal can tell it from a frozen-artifact failure (#1001). Every handler of
    `TriageError` catches it unchanged."""


def validate_session_state(
    store: ArtifactStore,
    settings: Settings,
    state_raw: bytes,
    *,
    mode: str,
    retiring: bool,
    retain: Callable[[dict[str, Any], Path], None] | None = None,
    config_identity: bool = True,
) -> tuple[dict[str, Any], Path]:
    """The validity predicate a session-starting entry applies before it retires.

    `canonical_state` alone accepts a state whose published frozen artifact is
    gone or whose forge prefix does not bind, and the session-starting path
    hard-stops on either. `validate_recoverable_state` applies this function to
    a completed state, so recovery, from `recover` and from the `test` entry,
    calls valid only a completed state that path accepts (#859, #1002).
    `retain` sees the parsed state once its frozen artifact is proven, so a
    forge-prefix failure can still report it; that failure is raised as
    `ForgePrefixError` with its message and outcome kept.
    """
    state = canonical_state(state_raw, settings=settings, mode=mode, retiring=retiring, config_identity=config_identity)
    frozen_path = _validate_frozen_artifact(store, state)
    if retain is not None:
        retain(state, frozen_path)
    if state.get("finalization_operations"):
        try:
            _validate_forge_prefix(state["finalization_operations"], state, settings)
        except TriageError as exc:
            raise ForgePrefixError(str(exc), outcome=exc.outcome, code=exc.code) from exc
    return state, frozen_path


def _loads_or_none(raw: bytes) -> Any:
    try:
        return loads_exact(raw)
    except Exception:
        return None


def _parses(state_raw: bytes, settings: Settings, mode: str) -> bool:
    try:
        canonical_state(state_raw, settings=settings, mode=mode, retiring=True)
    except TriageError:
        return False
    return True


def validate_recoverable_state(
    store: ArtifactStore,
    settings: Settings,
    state_raw: bytes,
    *,
    mode: str,
    retiring: bool,
    config_identity: bool = True,
) -> None:
    """The validity `recover`, the `test` entry and `state_action_plan` apply (#859, #1002).

    Live recovery passes `config_identity=False`: a live state valid but for its
    configuration fingerprint (a session an engine before #1303 recorded, or one
    whose bound configuration changed) is preserved rather than captured into a
    terminal hold, and `resume` then refuses it with `configuration-identity`
    until the operator rebinds it or restores the configuration. The `test`
    entry keeps the check, since its isolated recovery restarts a test session.

    A completed state is judged by `validate_session_state`: its retirement is
    the session-starting path's, so one that path would hard-stop on is not
    valid: recovery retires it, holds it, or refuses it with its own reason, as
    below, instead of refusing it as valid toward an entry that fails. Any
    other state keeps `canonical_state` alone. An
    in-flight run whose frozen artifact is missing or unreadable is refused as
    valid and keeps its gate free, so restoring the artifact lets it resume;
    judging it invalid would capture it into a terminal hold that nothing
    clears. An artifact that cannot be read makes a completed state fail this
    predicate rather than raise an exception that escapes recovery with its gate
    held. A completed state that fails only the artifact or forge checks, and
    so still passes `canonical_state` as a retiring entry, is captured by
    `recover` or `test` only when its retirement is proven; otherwise the
    entry refuses it, writing nothing. When retirement is not proven, `state_action_plan`
    preserves such a state if it also passes `canonical_state` as a retiring
    entry, and holds it otherwise. A completed state that fails
    `canonical_state` itself is captured as any invalid state.
    """
    state = canonical_state(state_raw, settings=settings, mode=mode, retiring=retiring, config_identity=config_identity)
    if state.get("phase") != "completed":
        return
    try:
        validate_session_state(store, settings, state_raw, mode=mode, retiring=retiring)
    except OSError as exc:
        raise TriageError(
            f"published frozen snapshot artifact is unreadable ({type(exc).__name__})"
        ) from exc


def _unproven_retirement_action(error: TriageError, *, retry: str) -> str:
    """What an operator does about a completed state that recovery refuses
    because it fails only the artifact or forge checks and no retirement is
    proven. A forge-prefix failure leaves the frozen artifact present, so it
    is not told to restore it (#1001)."""
    if isinstance(error, ForgePrefixError):
        return f"reconcile the state's recorded forge operations with the forge, or land the run's sweep, then {retry}"
    return f"restore the published frozen snapshot artifact, or land the run's sweep, then {retry}"


def _forge_destination(remote: str) -> tuple[str, str]:
    if remote.startswith("git@") and ":" in remote:
        host, repository = remote[4:].split(":", 1)
    else:
        parsed = urlparse(remote)
        host = parsed.hostname or ""
        repository = parsed.path.lstrip("/")
    if repository.endswith(".git"):
        repository = repository[:-4]
    parts = repository.split("/")
    if not host or len(parts) != 2 or any(not part or not all(character.isalnum() or character in "._-" for character in part) for part in parts):
        raise TriageError("origin does not identify a supported forge repository", outcome="hard-stop")
    return host.lower(), repository


def _complete_archive_sweep(
    settings: Settings,
    store: ArtifactStore,
    state: dict[str, Any],
    state_digest: str,
    forge: ForgeProvider | None,
    merge_read_back: dict[str, Any],
) -> tuple[dict[str, Any], str, str]:
    """Write the archive-sweep completion from a verified merge read-back that
    is already the last persisted finalization operation in `state`."""
    archive = _archive_summary(state, settings)
    validate_reviewed_head({"archive_sweep": archive}, merge_read_back)
    outcome = (
        "degraded-success"
        if state.get("notification_thread_reference") is None
        and state.get("notification_operations") == []
        else "successful-completion"
    )
    receipt_core = {"route": "archive-sweep", "outcome": outcome, "run_identity": state["run_identity"], "frozen_inbox_digest": state["frozen_inbox_digest"], "tracker_operations": state["operations"], "finalization_operations": state["finalization_operations"], "archive_sweep": archive, "merge_read_back": merge_read_back}
    # Retirement is best-effort and sits outside receipt_core (#807): its
    # result can never change the completed-receipt digest, and a state
    # completed before this field existed still validates without it.
    sweep_cleanup = _sweep_cleanup(settings, forge, state, archive)
    completed = {**state, "phase": "completed", "archive_sweep": archive, "completion": {"route": "archive-sweep", "outcome": outcome, "receipt_core": receipt_core, "completed_receipt_digest": digest(receipt_core), "sweep_cleanup": sweep_cleanup}}
    state_digest = atomic_replace(store.state_path, dumps(completed), expected_digest=state_digest)
    return completed, state_digest, outcome


def _current_session_approval(
    supplied: Any, context: ApprovalContext | None, expected: dict[str, Any], *, digest_name: str, what: str
) -> dict[str, Any]:
    """Check an operator approval the request carries against the record it must
    equal and the runtime-attested current-session read-back, as
    `_recovery_approval` does for recovery."""
    if context is None or context.source != "current-session" or not context.operator_identity:
        raise TriageError(f"{what} approval requires the trusted current-session operator", outcome="operator-held")
    if supplied != expected:
        raise TriageError(f"{what} approval does not bind the presented plan", outcome="operator-held")
    read_back = context.source_read_back
    if (
        not isinstance(read_back, dict)
        or read_back.get("decision") != expected["decision"]
        or read_back.get(digest_name) != expected[digest_name]
        or read_back.get("approver_identity") != context.operator_identity
    ):
        raise TriageError(f"{what} approval source read-back mismatch", outcome="operator-held")
    return expected


def _read_operator_file(value: Any, name: str) -> bytes:
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise TriageError(f"config_rebind.{name} must be an absolute path", outcome="operator-held", code="invalid-invocation")
    try:
        _, raw = observe(Path(value))
    except (OSError, TriageError) as exc:
        raise TriageError(f"config_rebind.{name} is not a readable single-link regular file: {exc}", outcome="operator-held", code="invalid-invocation") from exc
    if raw is None:
        raise TriageError(f"config_rebind.{name} does not exist", outcome="operator-held", code="invalid-invocation")
    return raw


def _config_rebind(
    store: ArtifactStore,
    settings: Settings,
    state_raw: bytes,
    request: dict[str, Any],
    approval_context: ApprovalContext | None,
    plan_out: dict[str, Any],
    retain: Callable[[dict[str, Any], Path], None],
) -> bytes | None:
    """Rebind a session recorded under the legacy whole-config fingerprint to the
    scoped one (#1303), or present the plan for it.

    The operator supplies the configuration bytes the session was drafted under
    (the tracked file, and the local overlay when one existed). The engine merges
    them as `load_config` does, requires their whole-config digest to equal the
    session's recorded fingerprint, which proves they are that configuration,
    and requires their `FINGERPRINT_KEYS` values to equal the current ones. A
    first call returns the plan; a call carrying the exact current-session
    approval of its core digest adds `config_rebind` to the state, a
    digest-checked replacement that leaves every other field as it was. A
    legacy fingerprint is never accepted any other way. Returns the new state
    bytes, or None when only the plan was presented."""
    spec = request["config_rebind"]
    if set(spec) - {"legacy_config", "legacy_local_config", "approval"} or "legacy_config" not in spec:
        raise TriageError("config_rebind carries legacy_config, optional legacy_local_config and optional approval only", outcome="operator-held", code="invalid-invocation")
    state, _ = validate_session_state(store, settings, state_raw, mode=store.mode, retiring=False, retain=retain, config_identity=False)
    if "config_rebind" in state:
        raise TriageError("the session is already rebound; a second rebind is refused", outcome="operator-held", code="configuration-identity")
    recorded = state["run_identity"]["config_fingerprint"]
    if recorded == settings.fingerprint:
        raise TriageError("the session already matches the current configuration; config_rebind is not needed", outcome="operator-held", code="invalid-invocation")
    tracked_raw = _read_operator_file(spec["legacy_config"], "legacy_config")
    local_value = spec.get("legacy_local_config")
    local_raw = None if local_value is None else _read_operator_file(local_value, "legacy_local_config")
    try:
        with tempfile.TemporaryDirectory(prefix="triage-legacy-config-") as scratch:
            tracked_path = Path(scratch) / "dev-model.yaml"
            tracked_path.write_bytes(tracked_raw)
            if local_raw is not None:
                (Path(scratch) / "dev-model.local.yaml").write_bytes(local_raw)
            legacy = load_config(tracked_path)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise TriageError(f"the supplied configuration cannot be read: {exc}", outcome="operator-held", code="configuration-identity") from exc
    try:
        reproduced = legacy_fingerprint(legacy)
    except CanonicalError as exc:
        raise TriageError(f"the supplied configuration cannot be canonicalized: {exc}", outcome="operator-held", code="configuration-identity") from exc
    if reproduced != recorded:
        raise TriageError(
            "the supplied configuration does not reproduce the session's recorded fingerprint",
            outcome="operator-held", code="configuration-identity",
        )
    changed = changed_fingerprint_keys(legacy, settings.config)
    try:
        legacy_scoped = scoped_fingerprint(legacy)
    except (TriageError, CanonicalError):
        legacy_scoped = None
    if changed or legacy_scoped != settings.fingerprint:
        raise TriageError(
            "a configuration key the triage engines read changed since the session was drafted: " + ", ".join(changed or ["(scope)"]),
            outcome="operator-held", code="configuration-identity",
        )
    core = {
        "kind": CONFIG_REBIND_KIND,
        "scope": FINGERPRINT_SCOPE,
        "session": state["run_identity"]["session"],
        "legacy_fingerprint": recorded,
        "scoped_fingerprint": settings.fingerprint,
        "legacy_config_digest": digest_bytes(tracked_raw),
        "legacy_local_config_digest": None if local_raw is None else digest_bytes(local_raw),
        "captured_state_digest": digest_bytes(state_raw),
    }
    core_digest = digest(core)
    plan_out["plan"] = {"kind": "config-rebind", "core": core, "core_digest": core_digest}
    supplied = spec.get("approval")
    if supplied is None:
        return None
    operator = approval_context.operator_identity if approval_context is not None else ""
    approval = _current_session_approval(
        supplied, approval_context, config_rebind_approval(core_digest, operator),
        digest_name="core_digest", what="config rebind",
    )
    plan_out.pop("plan", None)  # applied: nothing awaits approval any more
    rebound = {**state, "config_rebind": {"core": core, "core_digest": core_digest, "approval": approval}}
    validate_state(rebound, settings=settings, mode=store.mode)
    raw = dumps(rebound)
    atomic_replace(store.state_path, raw, expected_digest=digest_bytes(state_raw))
    return raw


def _discardable_chain(operations: list[dict[str, Any]]) -> bool:
    return [item.get("kind") for item in operations] == ["branch-create", "commit"] and [
        item.get("status") for item in operations
    ] == ["verified", "ambiguous"]


def _reconcile_local_commit(
    settings: Settings,
    store: ArtifactStore,
    lease: GateLease,
    state: dict[str, Any],
    state_digest: str,
    request: dict[str, Any],
    capabilities: dict[str, dict[str, str]],
    forge: ForgeProvider,
    approval_context: ApprovalContext | None,
    plan_out: dict[str, Any],
) -> tuple[dict[str, Any], str, bool]:
    """Discard an ambiguous sweep commit that never left the machine (#1302).

    The read-back must show the commit local-only (`local_commit_discard_refusal`).
    With the exact current-session approval of that read-back's plan digest, the
    engine persists a `discarding` record, removes the recorded worktree and the
    local branch (each guarded), persists the record `discarded` with the
    superseded chain kept byte-for-byte, and restarts finalization from
    `branch-create` on the current protected head. It restarts rather than
    re-committing on the recorded base because that base may be stale: the inbox
    takes new sections at the top, where the sweep writes its marker, so a sweep
    on an old base conflicts with them. A crash after `discarding` resumes the
    discard without a new approval; the provider re-reads before it acts.
    Returns the state, its digest, and whether finalization may continue."""
    reconciliations = list(state.get("finalization_reconciliations", []))
    pending = reconciliations[-1] if reconciliations and reconciliations[-1]["status"] == "discarding" else None
    operations = state["finalization_operations"]
    branch_read_back = operations[0]["read_back"]
    host, repository = _forge_destination(state["run_identity"]["repository_identity"]["remote"])
    request_core = {
        "host": host, "repository": repository, "branch": branch_read_back["branch"],
        "base": branch_read_back["base"], "worktree": branch_read_back["worktree"],
        "paths": operations[1]["intent"]["paths"],
    }
    resume = 'resume with {"finalize": true, "worktree": "<new absolute path>", "commit_reconciliation": <approval of plan_digest>}'
    if pending is None:
        read_back = forge.authority("commit-discard-read-back", request_core)
        refusal = local_commit_discard_refusal(read_back, operations)
        plan = {
            "kind": LOCAL_COMMIT_DISCARD_KIND,
            "session": state["run_identity"]["session"],
            "superseded_operations_digest": digest(operations),
            "read_back": read_back,
        }
        plan_digest = digest(plan)
        plan_out["plan"] = {"kind": "commit-reconciliation", "plan": plan, "plan_digest": plan_digest, "eligible": refusal is None, "refusal": refusal}
        if refusal is not None:
            capabilities["forge-pr-write-readback"] = {"status": "operator-held", "mechanism": f"ambiguous commit cannot be discarded: {refusal}"}
            return state, state_digest, False
        supplied = request.get("commit_reconciliation")
        if supplied is None:
            capabilities["forge-pr-write-readback"] = {"status": "operator-held", "mechanism": "ambiguous local-only commit awaits an approved discard"}
            plan_out["waiting_on"] = "recovery-approval"
            plan_out["resume_action"] = resume
            return state, state_digest, False
        operator = approval_context.operator_identity if approval_context is not None else ""
        approval = _current_session_approval(
            supplied, approval_context, local_commit_discard_approval(plan_digest, operator),
            digest_name="plan_digest", what="commit reconciliation",
        )
        worktree = request.get("worktree")
        if (
            not isinstance(worktree, str)
            or not Path(worktree).is_absolute()
            or os.path.lexists(worktree)
            or _worktree_conflicts_with_checkout(Path(worktree).resolve(), settings.paths.repo)
        ):
            raise TriageError("an approved discard must carry the new isolated worktree: an absolute path outside the checkout that does not exist", outcome="operator-held")
        plan_out.pop("plan", None)  # approved: the plan no longer awaits a decision
        pending = {"plan": plan, "plan_digest": plan_digest, "approval": approval, "status": "discarding", "superseded_operations": None, "discard_read_back": None}
        reconciliations.append(pending)
        state = {**state, "finalization_reconciliations": reconciliations}
        state_digest = _persist(store, lease, state, previous_digest=state_digest)
    plan = pending["plan"]
    observed = forge.perform("commit-discard", {**request_core, "expected_local_head": plan["read_back"]["local_head"]})
    if observed.status != "verified" or not discard_completed(observed.read_back, plan["read_back"]):
        capabilities["forge-pr-write-readback"] = {"status": "operator-held", "mechanism": f"local-commit discard did not complete ({observed.status}); a rerun resumes it once the read-back shows the branch local-only again"}
        plan_out["waiting_on"] = "reconciliation"
        return state, state_digest, False
    done = {**pending, "status": "discarded", "superseded_operations": operations, "discard_read_back": observed.read_back}
    restarted = {
        **state,
        "finalization_reconciliations": [*reconciliations[:-1], done],
        "finalization_operations": [],
        "repository_evidence": [],
        "pull_request_evidence": [],
    }
    state_digest = _persist(store, lease, restarted, previous_digest=state_digest)
    return restarted, state_digest, True


def _advance_finalize(
    settings: Settings,
    store: ArtifactStore,
    lease: GateLease,
    state: dict[str, Any],
    state_digest: str,
    request: dict[str, Any],
    capabilities: dict[str, dict[str, str]],
    forge: ForgeProvider | None,
    approval_context: ApprovalContext | None = None,
    plan_out: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str, str]:
    if plan_out is None:
        plan_out = {}
    if store.mode == "test":
        return state, state_digest, "operator-held"
    if forge is None or request.get("finalize") is not True:
        capabilities["forge-pr-write-readback"] = {"status": "operator-held", "mechanism": "exact finalization continuation/provider is required"}
        return state, state_digest, "operator-held"
    if state["phase"] == "tracker-write":
        sweep_ids(state)
        state = {**state, "phase": "forge-finalize", "finalization_operations": []}
        state_digest = _persist(store, lease, state, previous_digest=state_digest)
    if state["phase"] == "archive-sweep":
        resumed = {**state, "phase": "forge-finalize"}
        resumed.pop("archive_sweep")
        state_digest = _persist(store, lease, resumed, previous_digest=state_digest)
        state = resumed
    if state["phase"] != "forge-finalize":
        return state, state_digest, "operator-held"
    operations = state["finalization_operations"]
    _validate_forge_prefix(operations, state, settings)
    reconciliations = state.get("finalization_reconciliations", [])
    if _discardable_chain(operations) or (reconciliations and reconciliations[-1]["status"] == "discarding"):
        state, state_digest, restarted = _reconcile_local_commit(
            settings, store, lease, state, state_digest, request, capabilities, forge, approval_context, plan_out
        )
        if not restarted:
            return state, state_digest, "operator-held"
        operations = state["finalization_operations"]
    order = ["branch-create", "commit", "push", "pull-request", "pr-watch", "merge-read-back"]
    failed_branch_create = (
        len(operations) == 1
        and operations[0].get("kind") == "branch-create"
        and operations[0].get("status") == "failed"
    )
    if failed_branch_create:
        # A failed branch-create is local, but git can create the branch ref
        # before failing to create the worktree, so it is retried with the same
        # intent only once read-back shows it left nothing: no local branch, no
        # worktree, no remote branch of that name.
        prior = operations[0]["intent"]
        absence = forge.authority("branch-create-absent", {"branch": prior["branch"], "worktree": prior["worktree"]})
        if not isinstance(absence, dict) or any(
            absence.get(name) is not True
            for name in ("local_branch_absent", "worktree_absent", "remote_branch_absent")
        ):
            capabilities["forge-pr-write-readback"] = {"status": "operator-held", "mechanism": "failed branch-create left an artifact read-back cannot rule out"}
            return state, state_digest, "operator-held"
    if operations and operations[-1].get("status") != "verified" and not failed_branch_create:
        if operations[-1].get("status") != "unsettled" or operations[-1].get("kind") not in {"pr-watch", "merge-read-back"}:
            return state, state_digest, "operator-held"
        next_kind = operations[-1]["kind"]
    elif failed_branch_create:
        next_kind = "branch-create"
    else:
        next_kind = order[len(operations)] if len(operations) < len(order) else None
    if next_kind is None:
        if operations[-1].get("kind") == "merge-read-back" and operations[-1].get("status") == "verified":
            # A run that died between persisting its verified merge read-back
            # and writing completion (#826). `_validate_forge_prefix` above has
            # already re-verified that read-back against its intent, so the
            # recorded observation completes the run; no second read-back.
            return _complete_archive_sweep(settings, store, state, state_digest, forge, operations[-1]["read_back"])
        return state, state_digest, "operator-held"
    retry_intent = (
        deepcopy(operations[-1]["intent"])
        if operations and (operations[-1].get("status") == "unsettled" or failed_branch_create)
        else None
    )
    previous = operations[-1]["read_back"] if operations and not failed_branch_create else None
    forge_host, repository = _forge_destination(state["run_identity"]["repository_identity"]["remote"])
    branch = settings.triage_branch_pattern.replace("{date}", today_string()).replace(
        "{session}", state["run_identity"]["session"][:8]
    )
    worktree = request.get("worktree")
    if retry_intent is not None:
        intent = retry_intent
    elif next_kind == "branch-create":
        if not isinstance(worktree, str) or not Path(worktree).is_absolute():
            raise TriageError("finalization worktree must be an explicit absolute path", outcome="operator-held")
        worktree_path = Path(worktree).resolve()
        if _worktree_conflicts_with_checkout(worktree_path, settings.paths.repo):
            raise TriageError(
                "finalization worktree must lie outside the repository checkout, neither inside it nor containing it",
                outcome="operator-held",
            )
        request_core = {"host": forge_host, "repository": repository, "protected_branch": settings.protected_branch, "draft_head": state["run_identity"]["protected_branch_head"], "branch": branch, "worktree": worktree}
        authority = forge.authority("branch-create", request_core)
        if not isinstance(authority, dict) or authority.get("descends_from_draft") is not True or not isinstance(authority.get("finalize_base_head"), str):
            raise TriageError("protected branch ancestry is not authoritative", outcome="hard-stop")
        intent = {**request_core, "finalize_base_head": authority["finalize_base_head"], "authority_read_back": authority}
    elif next_kind == "commit":
        if not isinstance(previous, dict):
            raise TriageError("branch read-back is missing", outcome="operator-held")
        worktree_path = Path(previous["worktree"]).resolve()
        if _worktree_conflicts_with_checkout(worktree_path, settings.paths.repo):
            raise TriageError(
                "finalization worktree must lie outside the repository checkout, neither inside it nor containing it",
                outcome="operator-held",
            )
        inbox_rel = str(settings.paths.friction_log.relative_to(settings.paths.repo))
        archive_rel = str(settings.paths.archive.relative_to(settings.paths.repo))
        clean = forge.authority("worktree-clean", {"repository": repository, "worktree": str(worktree_path)})
        if clean != {"clean": True}:
            raise TriageError("finalization worktree is not clean", outcome="operator-held")
        current = (worktree_path / inbox_rel).read_bytes()
        archive_bytes = (worktree_path / archive_rel).read_bytes()
        branch_date = _branch_date(settings, previous["branch"], state["run_identity"]["session"])
        marker = (
            f"## {branch_date} — Backlog migrated by triage session "
            f"{state['run_identity']['session']}\n\n"
        ).encode()
        new_inbox, new_archive = render_sweep(current, archive_bytes, _frozen_candidates(state), state, marker)
        paths = sorted([inbox_rel, archive_rel])
        updates = [
            {
                "path": inbox_rel,
                "previous_content": encode_bytes(current),
                "previous_digest": digest_bytes(current),
                "content": encode_bytes(new_inbox),
                "content_digest": digest_bytes(new_inbox),
            },
            {
                "path": archive_rel,
                "previous_content": encode_bytes(archive_bytes),
                "previous_digest": digest_bytes(archive_bytes),
                "content": encode_bytes(new_archive),
                "content_digest": digest_bytes(new_archive),
            },
        ]
        updates.sort(key=lambda item: item["path"])
        request_core = {"host": forge_host, "repository": repository, "base": previous["base"], "branch": previous["branch"], "worktree": previous["worktree"], "subject": settings.commit_subject, "paths": paths, "migration_marker": marker.decode(), "updates": updates}
        authority = forge.authority("commit", request_core)
        if not isinstance(authority, dict) or authority.get("paths") != paths or not isinstance(authority.get("staged_tree"), str):
            raise TriageError("commit staged-tree authority is incomplete", outcome="operator-held")
        intent = {**request_core, "authority_read_back": authority}
        _validate_commit_updates(state, settings, intent)
    elif next_kind == "push":
        intent = {"host": forge_host, "repository": repository, "base": previous["base"], "branch": previous["branch"], "worktree": previous["worktree"], "commit": previous["commit"], "tree": previous["tree"]}
    elif next_kind == "pull-request":
        paths = sorted([str(settings.paths.friction_log.relative_to(settings.paths.repo)), str(settings.paths.archive.relative_to(settings.paths.repo))])
        intent = {"host": forge_host, "repository": repository, "base_branch": settings.protected_branch, "branch": previous["branch"], "worktree": previous["worktree"], "head": previous["remote_head"], "tree": previous["tree"], "paths": paths, "draft": False, "title": settings.commit_subject, "body": "Archive only the exact approved and accounted friction blocks."}
    elif next_kind == "pr-watch":
        pr_identity = previous.get("url")
        intent = {"host": forge_host, "repository": repository, "pr": pr_identity, "base_branch": settings.protected_branch, "head": previous["headRefOid"], "tree": operations[-2]["read_back"]["tree"] if len(operations) >= 2 else None}
    else:
        archive = _archive_summary(state, settings)
        intent = {"host": forge_host, "repository": archive["repository"], "pr": archive["pr"], "base": archive["base"], "reviewed_head": archive["reviewed_head"], "receipt": archive["pr_watch_receipt"]}
    state, state_digest, observed = _forge_attempt(store, lease, state, state_digest, forge, next_kind, intent)
    if observed.status != "verified" or not isinstance(observed.read_back, dict):
        capabilities["forge-pr-write-readback"] = {"status": "operator-held", "mechanism": f"{next_kind} lacks authoritative verification"}
        if (
            next_kind == "pr-watch"
            and observed.status == "unsettled"
            and isinstance(observed.read_back, dict)
            and observed.read_back.get("mergedAt")
        ):
            # Merged before a `resume` persisted the terminal receipt: no later
            # watch can settle it, since `pr_watch.py` counts the merged state as
            # a merge blocker (#1568). Name the route that can. This only words
            # the result; the state is as `resume` recorded it.
            capabilities["forge-pr-write-readback"]["mechanism"] = "pr-watch cannot settle: the pull request merged before its review receipt was persisted"
            plan_out["resume_action"] = "rerun recover with the forge enabled (--enable-github-forge); it offers retire-merged-sweep-state once git proves the sweep"
            plan_out["waiting_on"] = "reconciliation"
        return state, state_digest, "operator-held"
    _verify_forge_read_back(next_kind, intent, observed.read_back)
    if next_kind == "merge-read-back":
        return _complete_archive_sweep(settings, store, state, state_digest, forge, observed.read_back)
    if next_kind == "pr-watch":
        read_back = observed.read_back
        if read_back.get("headRefOid") != read_back.get("reviewed_head") or not read_back.get("receipt"):
            raise TriageError("terminal review evidence does not bind the current head", outcome="operator-held")
        archive = _archive_summary(state, settings)
        swept = {**state, "phase": "archive-sweep", "archive_sweep": archive}
        state_digest = _persist(store, lease, swept, previous_digest=state_digest)
        capabilities["forge-pr-write-readback"] = {"status": "ready", "mechanism": "ready pull request and exact-head review read back"}
        capabilities["pr-watch"] = {"status": "ready", "mechanism": "terminal receipt persisted before merge"}
        return swept, state_digest, "operator-held"
    return _advance_finalize(settings, store, lease, state, state_digest, request, capabilities, forge, approval_context, plan_out)


def run(
    entry: str | None,
    *,
    context: str,
    request: dict[str, Any] | None = None,
    start: Path | None = None,
    tracker: TrackerProvider | None = None,
    notification: NotificationProvider | None = None,
    approval_context: ApprovalContext | None = None,
    forge: ForgeProvider | None = None,
    head_authority: ForgeProvider | None = None,
) -> dict[str, Any]:
    capabilities = _capabilities()
    if request is None:
        request = {}
    if not isinstance(request, dict):
        return _result(capabilities, "hard-stop", mode="unknown", engine_mode=None, report=None, frozen=None, resume_action="supply a canonical request object", detail="request root must be an object", refusal_code="invalid-invocation")
    shape_error = _request_shape_error(request)
    if shape_error is not None:
        return _result(capabilities, "hard-stop", mode="unknown", engine_mode=None, report=None, frozen=None, resume_action="supply a well-typed canonical request", detail=shape_error, refusal_code="invalid-invocation")
    if entry is not None and (not isinstance(entry, str) or entry not in {"resume", "new", "recover", "test"}):
        return _result(capabilities, "hard-stop", mode="unknown", engine_mode=None, report=None, frozen=None, resume_action="invoke with a supported entry keyword", detail="unknown or combined entry keyword", refusal_code="invalid-invocation")
    if not isinstance(context, str) or context not in {"interactive", "unattended"}:
        return _result(capabilities, "hard-stop", mode="unknown", engine_mode=None, report=None, frozen=None, resume_action="supply an explicit execution context", detail="invalid execution context", refusal_code="invalid-invocation")
    if request.get("config_rebind") is not None and entry != "resume":
        return _result(capabilities, "hard-stop", mode="unknown", engine_mode=None, report=None, frozen=None, resume_action="send config_rebind with resume", detail="config_rebind is accepted only with resume", refusal_code="invalid-invocation")
    mode = "test" if entry == "test" else "live"
    observed_protected_head = None
    result_engine_mode: str | None = None
    result_report: str | None = None
    result_frozen: str | None = None
    result_state: dict[str, Any] | None = None
    if context == "unattended" and entry == "recover":
        return _result(capabilities, "operator-held", mode=mode, engine_mode=None, report=None, frozen=None, resume_action="rerun recover interactively", detail="unattended recovery does not inspect or change artifacts", refusal_code="invalid-invocation")
    try:
        settings = load_settings(start)
        result_engine_mode = settings.engine_mode
        capabilities["repository-config-read"] = {"status": "ready", "mechanism": "merged kitconfig and repository inputs validated"}
        capabilities["shared-state-resolver"] = {"status": "ready", "mechanism": "own-session resolve_write_path"}
        capabilities["draft-finalize-engine-set"] = {"status": "ready", "mechanism": settings.engine_mode}
        capabilities["runtime-compute-selection"] = {"status": "degraded", "mechanism": f"{settings.analysis_tier} is instructed guidance"}
        store = ArtifactStore(settings, mode)
        # Computed before the gate, so a checkout whose identity cannot be
        # established refuses as that, not as a held gate.
        current_identity = repository_identity(settings)
        try:
            lease = acquire(store, repository_identity=current_identity, config_fingerprint=settings.fingerprint, run_identity=None, own_root=str(settings.paths.repo))
        except TriageError as gate_error:
            capabilities["single-writer-state-gate"] = {"status": "operator-held", "mechanism": str(gate_error)}
            if isinstance(gate_error, SymlinkedAncestorError):
                # The state root was resolved before this, so the link appeared
                # after resolution. No gate can be read through it, so `recover`
                # cannot inspect one yet. A swap after `exclusive_create` linked
                # the gate leaves that gate behind the moved directory with no
                # lease to release it; once the directory is back, the next run
                # reports it as held and `recover` handles it as usual.
                return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action=f"a directory above the gate became a symlink after the state root was resolved: put the real directory back at {gate_error.directory}, then rerun; a gate this run published before the swap is then reported as held, for interactive recover", detail=str(gate_error), refusal_code="single-writer-gate")
            if context == "interactive" and entry in {"recover", "test"}:
                outcome, detail, plan, waiting_on = _blocking_recovery(settings, store, request, approval_context, forge)
                return _result(capabilities, outcome, mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action="review or resume the exact recorded recovery transition", detail=detail, recovery_plan=plan, waiting_on=waiting_on)
            gate_code = gate_error.code if gate_error.code in {"repository-identity", "configuration-identity"} else "single-writer-gate"
            return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action=_refusal_resume_action(gate_error) if gate_code == "repository-identity" else "use interactive recover for a proven-dead owner", detail=str(gate_error), refusal_code=gate_code)
        capabilities["single-writer-state-gate"] = {"status": "ready", "mechanism": "exclusive complete-record hard-link gate"}
        try:
            state_observation, state_raw = observe(store.state_path)
            if state_raw is None:
                if entry in {"resume", "recover"}:
                    lease.release()
                    return _result(capabilities, "hard-stop", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action="start with new or no argument" if entry == "resume" else "no recovery is available", detail="required active state is absent")
                state, state_digest, report_path, frozen_path, candidates, terminal = _new_draft(settings, store, lease, capabilities, request, context=context, notification=notification)
                _write_report(report_path, state, capabilities, terminal or "operator-held")
                lease.release()
                return _result(capabilities, terminal or "operator-held", mode=mode, engine_mode=settings.engine_mode, report=str(report_path), frozen=str(frozen_path), resume_action=_draft_resume_action(state), detail="durable triage state retained", identifiers=state.get("verified_tracker_identifiers"), candidate_index=state["frozen_snapshot"]["content"]["candidate_index"], waiting_on=session_waiting_on(state))
            gate_only_state = _gate_only_state_value(store, state_raw)
            if gate_only_state is not None:
                bundle = _prepared_gate_only_bundle(store, gate_only_state, own_gate_raw=lease.verify())
                if gate_only_state["kind"] == "gate-only-operator-held":
                    lease.release()
                    return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action="preserve the terminal gate-only evidence", detail="gate-only-operator-held")
                permitted = context == "interactive" and ((mode == "live" and entry == "recover") or mode == "test")
                if not permitted:
                    lease.release()
                    return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action="resume the exact recorded recovery transition interactively", detail=gate_only_state["kind"])
                # The generic entry gate was acquired before state observation. It
                # is not the replacement gate declared by the durable intent, so
                # release it and let the digest-bound recovery transition acquire
                # its own identity. The intent continues to block ordinary work.
                lease.release()
                receipt = resume_gate_only(store, settings, bundle)
                return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action="preserve the terminal gate-only evidence", detail=receipt["kind"])
            restart = _restart_receipt(store, state_raw)
            if restart is not None:
                if entry == "resume" or entry == "recover":
                    lease.release()
                    return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action="start a new run from the verified restart receipt", detail="safe-restart receipt is not an active session")
                state, state_digest, report_path, frozen_path, candidates, terminal = _new_draft(
                    settings, store, lease, capabilities, request, context=context, notification=notification, restart_receipt=restart
                )
                _write_report(report_path, state, capabilities, terminal or "operator-held")
                lease.release()
                return _result(capabilities, terminal or "operator-held", mode=mode, engine_mode=settings.engine_mode, report=str(report_path), frozen=str(frozen_path), resume_action=_draft_resume_action(state), detail="verified recovery receipt replaced by reserved new state", identifiers=state.get("verified_tracker_identifiers"), candidate_index=state["frozen_snapshot"]["content"]["candidate_index"], waiting_on=session_waiting_on(state))
            if entry == "recover":
                captured = capture_state_present(store, settings, require_terminated=False, publish=False)
                # A valid state stuck on a sweep pull request whose watch can no
                # longer verify, as when a fix commit moved its head (#1474):
                # `merged_sweep_shape` reads the state alone, and only
                # a `recover` run with the forge enabled can prove the merge.
                parsed_state = _loads_or_none(state_raw)
                stuck = merged_sweep_shape(parsed_state)
                # A `pr-watch` left `unsettled` is the ordinary wait for checks,
                # unless its pull request merged before a `resume` persisted the
                # terminal receipt: `resume` then re-records `unsettled` for
                # good (#1568). Only the forge tells the two apart.
                waiting = unsettled_watch_shape(parsed_state) if stuck is None else None
                retire_merged = False
                try:
                    # A completed state that is valid but for a later config
                    # change is one a session-starting entry retires; treating
                    # it as invalid here would hold it for good (#833). A
                    # completed state that path would hard-stop on is not valid
                    # either, or the refusal below sends the operator to an
                    # entry that fails (#859).
                    validate_recoverable_state(store, settings, state_raw, mode=mode, retiring=True, config_identity=False)
                except TriageError as invalid:
                    if _parses(state_raw, settings, mode):
                        # The state itself is valid and fails only the artifact
                        # or forge checks. Capture it into the invalid-state
                        # route only when the plan can retire it; otherwise a
                        # restorable state would be held for good.
                        proposed = state_action_plan(store, settings, captured)
                        action = (proposed.get("action_core") or {}).get("action")
                        if action != "retire-terminal-invalid-state":
                            lease.release()
                            return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action=_unproven_retirement_action(invalid, retry="retry"), detail="state fails the session-starting checks and no retirement is proven; recovery refused")
                else:
                    if (stuck is not None or waiting is not None) and forge is not None:
                        proposed = state_action_plan(store, settings, captured, forge=forge)
                        retire_merged = (proposed.get("action_core") or {}).get("action") == MERGED_SWEEP_ACTION
                    if not retire_merged:
                        if waiting is not None and forge is not None and watched_pull_request_merged(settings, parsed_state, forge):
                            # Merged, but git does not prove the sweep: hold, and
                            # do not name the `resume` that cannot settle it.
                            lease.release()
                            return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action="fetch the protected branch, then rerun recover with the forge enabled (--enable-github-forge)", detail="sweep pull request merged while its watch was unsettled and its merged sweep is not proven; recovery refused")
                        lease.release()
                        if stuck is not None:
                            # `resume` holds on this state (its last watch is
                            # neither verified nor unsettled), so it is not named.
                            next_entry = (
                                "rerun recover with the forge enabled (--enable-github-forge)"
                                if forge is None
                                else "merge the sweep pull request if it is still open, fetch the protected branch, then rerun recover"
                            )
                            return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action=next_entry, detail="sweep pull request watch cannot complete and its merged sweep is not proven; recovery refused")
                        # A completed state is retired by a session-starting entry, never
                        # by `resume`, which refuses one written under an earlier
                        # configuration (#1272).
                        next_entry = "start a new session (no entry, or new); it retires the completed state" if completed_phase(state_raw) else "resume"
                        if waiting is not None and forge is None:
                            # Without the forge an open pull request and a merged
                            # one look the same; name the route for the merged one.
                            next_entry = "resume; if the sweep pull request has already merged, rerun recover with the forge enabled (--enable-github-forge)"
                        return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action=next_entry, detail="captured state is valid; recovery refused")
                captured = capture_state_present(store, settings, require_terminated=False, publish=True)
                plan = state_action_plan(store, settings, captured, forge=forge)
                # The forge is read again for the captured plan; word the result
                # from the action that plan offers, not the earlier read (#1505
                # review round 2, F1).
                retire_merged = (plan.get("action_core") or {}).get("action") == MERGED_SWEEP_ACTION
                if plan.get("held") is not None:
                    held = prepare_state_action(store, settings, captured, approval={}, operator="")
                    lease.held = False
                    return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action="inspect retained state-present held evidence", detail=held["terminal_classification"], recovery_plan=plan)
                approval = _recovery_approval(request, approval_context, plan["action_core_digest"])
                if approval is None:
                    lease.held = False
                    return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action="approve the exact recorded recovery action", detail="merged sweep state captured for retirement" if retire_merged else "invalid state captured before parse", recovery_plan=plan, waiting_on="recovery-approval")
                prepared = prepare_state_action(store, settings, captured, approval=approval, operator=approval_context.operator_identity, forge=forge)
                receipt = resume_state_action(store, prepared)
                lease.held = False
                return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action="restart only from the exact recovery receipt", detail=str(receipt.get("kind")), waiting_on="rerun")
            if entry == "test":
                try:
                    # `recover`'s predicate (#1002): a completed test state the
                    # session-starting path below would hard-stop on is not
                    # valid here, or test mode has no route out of it (#859).
                    validate_recoverable_state(store, settings, state_raw, mode=mode, retiring=True)
                except TriageError as invalid:
                    if context == "unattended":
                        lease.release()
                        return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action="rerun test interactively to inspect exact recovery evidence", detail="invalid test state preserved without unattended recovery")
                    if _parses(state_raw, settings, mode):
                        # As in `recover`: a parsing state that fails only the
                        # artifact or forge checks is captured only when the
                        # plan can retire it, and otherwise refused unwritten.
                        probe = capture_state_present(store, settings, require_terminated=False, publish=False)
                        proposed = state_action_plan(store, settings, probe)
                        action = (proposed.get("action_core") or {}).get("action")
                        if action != "retire-terminal-invalid-state":
                            lease.release()
                            return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action=_unproven_retirement_action(invalid, retry="rerun test"), detail="test state fails the session-starting checks and no retirement is proven; recovery refused")
                    captured = capture_state_present(store, settings, require_terminated=False, publish=True)
                    plan = state_action_plan(store, settings, captured)
                    if plan.get("held") is not None:
                        held = prepare_state_action(store, settings, captured, approval={}, operator="")
                        lease.held = False
                        return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action="inspect retained test state held evidence", detail=held["terminal_classification"], recovery_plan=plan)
                    approval = _recovery_approval(request, approval_context, plan["action_core_digest"])
                    if approval is None:
                        lease.held = False
                        return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action="approve the exact recorded test recovery action", detail="invalid test state captured before parse", recovery_plan=plan, waiting_on="recovery-approval")
                    prepared = prepare_state_action(store, settings, captured, approval=approval, operator=approval_context.operator_identity)
                    receipt = resume_state_action(store, prepared)
                    lease.held = False
                    return _result(capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode, report=None, frozen=None, resume_action="restart test only from the exact recovery receipt", detail=str(receipt.get("kind")), waiting_on="rerun")
            def retain(parsed: dict[str, Any], path: Path) -> None:
                nonlocal result_state, result_frozen, result_report
                result_state = parsed
                result_frozen = str(path)
                if parsed.get("proposal_payloads"):
                    result_report = parsed["proposal_payloads"][0]["report_binding"]["path"]

            plan_out: dict[str, Any] = {}
            if request.get("config_rebind") is not None:
                # `run` refuses config_rebind on any other entry before routing.
                rebound = _config_rebind(store, settings, state_raw, request, approval_context, plan_out, retain)
                if rebound is None:
                    lease.release()
                    return _result(
                        capabilities, "operator-held", mode=mode, engine_mode=settings.engine_mode,
                        report=result_report, frozen=result_frozen,
                        resume_action='resume with {"config_rebind": {..., "approval": <approval of core_digest>}}',
                        detail="config rebind plan presented; the legacy fingerprint and the read configuration were proven",
                        recovery_plan=plan_out["plan"], waiting_on="recovery-approval",
                        identifiers=(result_state or {}).get("verified_tracker_identifiers"),
                    )
                state_raw = rebound
            # A session-starting entry retires a completed state below, so it may
            # accept one written under an earlier configuration; see `validate_state`.
            state, frozen_path = validate_session_state(
                store, settings, state_raw, mode=mode, retiring=entry in {None, "new", "test"}, retain=retain
            )
            if state["phase"] == "completed" and entry in {None, "new", "test"}:
                # A completed session holds no pending approval, attempt or merge,
                # so a session-starting entry retires it rather than letting it end
                # the mode (#425). The bytes are renamed, never deleted, under the
                # held gate and only after the full validation above. A draft that
                # fails with a TriageError after the rename releases that gate over
                # an absent state, so the next run starts fresh. A kill, or an
                # exception other than TriageError (the `except Exception` below
                # re-raises with the gate kept), leaves the gate held instead, and
                # every later session-starting entry of this mode holds (#874).
                # With the gate held and retirement stopped before the rename's
                # link, the state is intact and `recover` releases the gate over
                # it; between the link and the unlink, every read refuses the
                # two-link state and no route clears it; after the unlink, the
                # state is absent and the gate-only route ends in its terminal
                # held receipt.
                retired_path = Path(f"{store.state_path}.completed-{state['completion']['completed_receipt_digest'][:16]}")
                quarantine_inode(store.state_path, retired_path, state_observation, state_raw)
                retired = f"retired completed state to {retired_path} (sha256 {digest_bytes(state_raw)})"
                # The retired session is no longer active evidence: a draft that
                # fails from here must not report its report, snapshot or
                # candidates, and must say the state path is now empty.
                result_state = None
                result_frozen = None
                result_report = None
                try:
                    state, state_digest, report_path, frozen_path, candidates, terminal = _new_draft(settings, store, lease, capabilities, request, context=context, notification=notification)
                except TriageError as exc:
                    raise TriageError(f"{retired}; the new draft did not start, so the next run starts fresh: {exc}", outcome=exc.outcome, code=exc.code) from exc
                _write_report(report_path, state, capabilities, terminal or "operator-held")
                lease.release()
                return _result(capabilities, terminal or "operator-held", mode=mode, engine_mode=settings.engine_mode, report=str(report_path), frozen=str(frozen_path), resume_action=_draft_resume_action(state), detail=f"{retired}; durable triage state retained", identifiers=state.get("verified_tracker_identifiers"), candidate_index=state["frozen_snapshot"]["content"]["candidate_index"], waiting_on=session_waiting_on(state))
            if entry == "new":
                lease.release()
                return _result(
                    capabilities,
                    "operator-held",
                    mode=mode,
                    engine_mode=state["engine_mode"],
                    report=result_report,
                    frozen=result_frozen,
                    resume_action=_active_resume_action(state),
                    detail="new refuses to overwrite active state",
                    refusal_code="active-state",
                    identifiers=state.get("verified_tracker_identifiers"),
                    candidate_index=state["frozen_snapshot"]["content"]["candidate_index"],
                    **_pr_result_fields(state),
                )
            if state["phase"] == "completed":
                completion = state["completion"]
                lease.release()
                return _result(
                    capabilities,
                    completion["outcome"],
                    mode=mode,
                    engine_mode=state["engine_mode"],
                    report=result_report,
                    frozen=str(frozen_path),
                    resume_action="preserve the completed receipt",
                    detail=f"completed/{completion['route']}",
                    identifiers=state.get("verified_tracker_identifiers"),
                    candidate_index=state["frozen_snapshot"]["content"]["candidate_index"],
                    **_pr_result_fields(state),
                )
            if state["phase"] == "awaiting-approval" and isinstance(request.get("approval"), dict):
                _approval_authority(state, request, approval_context)
            # Every resume writes the report, which lives below the identity's
            # root (the primary checkout, for a linked worktree). Prove its
            # directory writable before the session is rebound or advanced, so an
            # unwritable root refuses here instead of raising mid-transition with
            # the gate held. A reserved session's report path is not bound yet.
            if state.get("proposal_payloads"):
                _require_writable_directory(Path(state["proposal_payloads"][0]["report_binding"]["path"]).parent)
            elif state["phase"] == "reserved":
                _require_writable_directory(store.report_path(
                    session=state["run_identity"]["session"], day=today_string(),
                    root=state["run_identity"]["repository_identity"]["root"],
                ).parent)
            state, state_digest = _rebind(store, lease, state, state_raw)
            tracker_transition = tracker is not None and (
                (state["phase"] == "awaiting-approval" and isinstance(request.get("approval"), dict))
                or state["phase"] == "tracker-write"
            )
            forge_transition = request.get("finalize") is True and state["phase"] in {
                "tracker-write", "forge-finalize", "archive-sweep"
            }
            if tracker_transition or forge_transition:
                pending_report = Path(state["proposal_payloads"][0]["report_binding"]["path"])
                _write_report(pending_report, state, capabilities, "operator-held")
                observed_protected_head = _observe_protected_head(
                    settings, state, head_authority or forge
                )
            report_path = Path(state["proposal_payloads"][0]["report_binding"]["path"]) if state.get("proposal_payloads") else None
            terminal = "operator-held"
            freshly_presented = False
            if state["phase"] == "notification-delivery":
                state, state_digest, terminal = _resume_notification_delivery(
                    store, lease, state, state_digest, capabilities, notification
                )
            if state["phase"] == "reserved":
                if context != "interactive":
                    lease.release()
                    return _result(capabilities, "operator-held", mode=mode, engine_mode=state["engine_mode"], report=None, frozen=str(frozen_path), resume_action="resume interactively with analysis bound to the frozen snapshot", detail="reserved analysis handoff cannot infer an unattended provider", candidate_index=state["frozen_snapshot"]["content"]["candidate_index"], waiting_on="analysis")
                state, state_digest, report_path = _resume_reserved(settings, store, lease, state, state_digest, request, capabilities)
                freshly_presented = True
            if state["phase"] == "awaiting-approval" and not freshly_presented:
                if state.get("notification_thread_reference") is None and state.get("notification_operations") == []:
                    capabilities["notification-thread"] = {"status": "degraded", "mechanism": "interactive current-session presentation"}
                if context == "unattended" and not isinstance(request.get("approval"), dict):
                    state, state_digest = _unattended_reminder(settings, store, lease, state, state_digest, capabilities, notification)
                else:
                    state, state_digest, terminal = _apply_approval(settings, store, lease, state, state_digest, request, capabilities, tracker, approval_context)
            if state["phase"] == "tracker-write" and not isinstance(request.get("approval"), dict):
                if tracker is None:
                    capabilities["tracker-write-readback"] = _tracker_unavailable(
                        state["decisions"], "retained tracker batch requires a read-back provider"
                    )
                else:
                    state, state_digest, terminal = _advance_tracker_batch(
                        settings, store, lease, state, state_digest, capabilities, tracker
                    )
            if state["phase"] in {"tracker-write", "forge-finalize", "archive-sweep"}:
                if request.get("finalize") is True and observed_protected_head is None:
                    if state.get("proposal_payloads"):
                        pending_report = Path(state["proposal_payloads"][0]["report_binding"]["path"])
                        _write_report(pending_report, state, capabilities, "operator-held")
                    observed_protected_head = _observe_protected_head(
                        settings, state, head_authority or forge
                    )
                state, state_digest, terminal = _advance_finalize(settings, store, lease, state, state_digest, request, capabilities, forge, approval_context, plan_out)
            if report_path is not None:
                _write_report(report_path, state, capabilities, terminal)
            lease.release()
            return _result(capabilities, terminal, mode=mode, engine_mode=state["engine_mode"], report=str(report_path) if report_path else None, frozen=str(frozen_path), resume_action=plan_out.get("resume_action") or _active_resume_action(state), detail="active session resumed", identifiers=state.get("verified_tracker_identifiers"), observed_protected_head=observed_protected_head, waiting_on=plan_out.get("waiting_on") or session_waiting_on(state), recovery_plan=plan_out.get("plan"), **_pr_result_fields(state))
        except TriageError:
            if lease.held:
                lease.release()
            raise
        except Exception:
            # Preserve the complete gate on an unexpected interruption path.
            # A handled TriageError is reported by the outer block, but the gate
            # remains when durable state may need recovery classification.
            raise
    except TriageError as exc:
        retained = result_state or {}
        return _result(
            capabilities,
            exc.outcome,
            mode=mode,
            engine_mode=result_engine_mode,
            report=result_report,
            frozen=result_frozen,
            resume_action=_refusal_resume_action(exc),
            detail=str(exc),
            refusal_code=exc.code,
            identifiers=retained.get("verified_tracker_identifiers"),
            candidate_index=retained.get("frozen_snapshot", {}).get("content", {}).get("candidate_index"),
            **_pr_result_fields(retained),
        )
