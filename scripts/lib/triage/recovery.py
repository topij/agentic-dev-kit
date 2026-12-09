"""Capture-before-parse recovery transitions for live and test state."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from subprocess_runner import (
    CommandError,
    run_bytes,
    run_result,
    run_stdout,
    without_git_environment,
)

from .canonical import decode_bytes, digest, digest_bytes, dumps, encode_bytes, loads_exact
from .gate import acquire, owner_status, validate_record
from .model import (
    BASE_KEYS,
    GIT_TIMEOUT,
    OID_RE,
    Settings,
    TriageError,
    canonical_state,
    recorded_gate_fingerprints,
    repository_identity,
    repository_identity_matches,
)
from .storage import (
    ArtifactStore,
    Observation,
    atomic_replace,
    exclusive_create,
    observe,
    quarantine_inode,
)


def _approval(core_digest: str, supplied: dict[str, Any], *, operator: str) -> dict[str, Any]:
    expected = {"decision", "source", "approver_identity", "core_digest"}
    if not isinstance(supplied, dict) or set(supplied) != expected:
        raise TriageError("recovery approval has the wrong shape", outcome="operator-held")
    if supplied["decision"] != "approve" or supplied["core_digest"] != core_digest:
        raise TriageError("recovery approval is not bound to the prepared core", outcome="operator-held")
    if supplied["source"] != "current-session" or supplied["approver_identity"] != operator or not isinstance(operator, str) or not operator:
        raise TriageError("recovery approval identity is not authoritative", outcome="operator-held")
    return supplied


def _gate_capture(store: ArtifactStore, *, require_terminated: bool = True) -> tuple[dict[str, Any], bytes, Observation, list[dict[str, Any]]]:
    observation, raw = observe(store.gate_path, allow_links=True)
    if raw is None:
        raise TriageError("blocking gate disappeared", outcome="operator-held")
    try:
        record = loads_exact(raw)
    except Exception as exc:
        raise TriageError("blocking gate is malformed", outcome="operator-held") from exc
    validate_record(record, repository_identity=repository_identity(store.settings), config_fingerprint=recorded_gate_fingerprints(store.settings), own_root=str(store.settings.paths.repo))
    if require_terminated and owner_status(record) != "terminated":
        raise TriageError("blocking gate owner is active or uncertain", outcome="operator-held")
    aliases: list[dict[str, Any]] = []
    expected_alias = f".{store.gate_path.name}.{record['owner_token']}.tmp"
    for candidate in store.gate_path.parent.iterdir():
        if candidate == store.gate_path:
            continue
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if (info.st_dev, info.st_ino) == (observation.device, observation.inode):
            if candidate.name != expected_alias:
                raise TriageError("blocking gate has an unexpected same-inode name", outcome="operator-held")
            alias_observation, alias_raw = observe(candidate, allow_links=True)
            if alias_raw != raw:
                raise TriageError("same-inode gate name changed bytes", outcome="operator-held")
            aliases.append(alias_observation.as_dict())
    if observation.links != 1 + len(aliases):
        raise TriageError("blocking gate has an unaccounted same-inode name", outcome="operator-held")
    return record, raw, observation, aliases


def _quarantine(path: Path, target: Path, approved: Observation, approved_raw: bytes) -> dict[str, Any]:
    return quarantine_inode(path, target, approved, approved_raw).as_dict()


def _quarantine_group(items: list[tuple[Path, Path, Observation]], approved_raw: bytes) -> list[dict[str, Any]]:
    if not items:
        raise TriageError("empty quarantine group", outcome="operator-held")
    expected_inode = (items[0][2].device, items[0][2].inode)
    if any((item[2].device, item[2].inode) != expected_inode for item in items):
        raise TriageError("gate quarantine group crosses inodes", outcome="operator-held")
    results: list[dict[str, Any]] = []
    for source, target, approved in items:
        source_observation, source_raw = observe(source, allow_links=True)
        target_observation, target_raw = observe(target, allow_links=True)
        if source_raw is not None:
            if source_raw != approved_raw or (source_observation.device, source_observation.inode) != expected_inode:
                raise TriageError("gate source changed before quarantine", outcome="operator-held")
            target_observation = Observation(**_quarantine(source, target, approved, approved_raw))
            target_raw = approved_raw
            source_raw = None
            if target_raw != approved_raw or (target_observation.device, target_observation.inode) != expected_inode:
                raise TriageError("gate quarantine target mismatch", outcome="operator-held")
            if source_raw is not None:
                raise TriageError("gate quarantine source remained after publication", outcome="operator-held")
        elif target_raw != approved_raw or (target_observation.device, target_observation.inode) != expected_inode:
            raise TriageError("gate name lacks approved source or quarantine", outcome="operator-held")
    for _, target, _ in items:
        observation, raw = observe(target, allow_links=True)
        if raw != approved_raw or (observation.device, observation.inode) != expected_inode:
            raise TriageError("gate quarantine read-back mismatch", outcome="operator-held")
        results.append(observation.as_dict())
    if results[0]["links"] != len(items) or any(result["links"] != len(items) for result in results):
        raise TriageError("unaccounted same-inode gate name", outcome="operator-held")
    return results


def _old_gate_quarantine_items(store: ArtifactStore, core: dict[str, Any]) -> list[tuple[Path, Path, Observation]]:
    """Every name the captured old gate had, each with its quarantine target.

    A process killed between publishing its gate and unlinking the gate's temporary
    leaves both names on one inode (`_gate_capture` records the second). Each must be
    quarantined, or the survivor blocks every later acquisition (#862). The aliases
    come first: a stop between two moves then leaves the primary gate in place, still
    blocking, so `recover` resumes the move. The other order leaves only an alias,
    which acquisition refuses and `recover` cannot find.
    """
    suffix = core["old_gate_digest"][:16]
    sources = [(Path(alias["path"]), Observation(**alias)) for alias in core["old_gate_alias_observations"]]
    sources.append((store.gate_path, Observation(**core["old_gate_observation"])))
    return [(source, source.with_name(source.name + f".quarantine-{suffix}"), observation) for source, observation in sources]


def gate_only_plan(store: ArtifactStore, settings: Settings) -> dict[str, Any]:
    record, gate_raw, gate_observation, aliases = _gate_capture(store)
    state_observation, state_raw = observe(store.state_path)
    if state_raw is not None:
        raise TriageError("gate-only recovery requires absent state", outcome="operator-held")
    repeated, repeated_raw = observe(store.state_path)
    if repeated_raw is not None:
        raise TriageError("state appeared during gate-only capture", outcome="operator-held")
    gate_digest = digest_bytes(gate_raw)
    bundle_path = store.recovery_path(gate_digest)
    core = {
        "repository_identity": repository_identity(settings),
        "mode": store.mode,
        "configured_bundle_path": str(bundle_path),
        "old_gate_bytes_encoding": "base64",
        "old_gate_bytes": encode_bytes(gate_raw),
        "old_gate_digest": gate_digest,
        "old_gate_record": record,
        "old_gate_observation": gate_observation.as_dict(),
        "old_gate_alias_observations": aliases,
        "state_absence_observations": [state_observation.as_dict(), repeated.as_dict()],
        "intent_kind": "test-gate-recovery-intent" if store.mode == "test" else "gate-only-recovery-intent",
    }
    return {"prepared_core": core, "prepared_core_digest": digest(core)}


def prepare_gate_only(
    store: ArtifactStore,
    settings: Settings,
    *,
    approval: dict[str, Any],
    operator: str,
) -> dict[str, Any]:
    plan = gate_only_plan(store, settings)
    core = plan["prepared_core"]
    core_digest = plan["prepared_core_digest"]
    gate_digest = core["old_gate_digest"]
    bundle_path = Path(core["configured_bundle_path"])
    approved = _approval(core_digest, approval, operator=operator)
    replacement_run_identity = {
        "kind": "gate-only-recovery",
        "mode": store.mode,
        "prepared_core_digest": core_digest,
    }
    intent = {
        "kind": core["intent_kind"],
        "schema_version": 1,
        "prepared_core_digest": core_digest,
        "old_gate_digest": gate_digest,
        "configured_bundle_path": str(bundle_path),
        "repository_identity": core["repository_identity"],
        "mode": store.mode,
        "replacement_gate_run_identity": replacement_run_identity,
    }
    envelope = {
        "kind": "test-gate-only-prepared" if store.mode == "test" else "gate-only-prepared",
        "schema_version": 1,
        "prepared_core": core,
        "prepared_core_digest": core_digest,
        "approval": approved,
        "intended_intent": intent,
        "intended_intent_digest": digest(intent),
    }
    exclusive_create(bundle_path, dumps(envelope))
    return envelope


def resume_gate_only(store: ArtifactStore, settings: Settings, envelope: dict[str, Any]) -> dict[str, Any]:
    expected_envelope_keys = {
        "kind", "schema_version", "prepared_core", "prepared_core_digest", "approval",
        "intended_intent", "intended_intent_digest",
    }
    if not isinstance(envelope, dict) or set(envelope) != expected_envelope_keys:
        raise TriageError("prepared gate-only bundle has the wrong shape", outcome="operator-held")
    expected_kind = "test-gate-only-prepared" if store.mode == "test" else "gate-only-prepared"
    if envelope.get("kind") != expected_kind or envelope.get("schema_version") != 1:
        raise TriageError("prepared gate-only bundle has the wrong identity", outcome="operator-held")
    core = envelope["prepared_core"]
    intent = envelope["intended_intent"]
    if digest(core) != envelope.get("prepared_core_digest") or digest(intent) != envelope.get("intended_intent_digest"):
        raise TriageError("prepared gate-only bundle digest mismatch", outcome="operator-held")
    expected_bundle_path = store.recovery_path(core.get("old_gate_digest", ""))
    current_identity = repository_identity(settings)
    own_root = str(settings.paths.repo)
    if (
        not repository_identity_matches(core.get("repository_identity"), current_identity, own_root=own_root)
        or not repository_identity_matches(intent.get("repository_identity"), current_identity, own_root=own_root)
    ):
        raise TriageError("prepared gate-only bundle is foreign", outcome="operator-held", code="repository-identity")
    if (
        core.get("mode") != store.mode
        or core.get("configured_bundle_path") != str(expected_bundle_path)
        or intent.get("prepared_core_digest") != envelope["prepared_core_digest"]
        or intent.get("old_gate_digest") != core.get("old_gate_digest")
        or intent.get("configured_bundle_path") != str(expected_bundle_path)
        or intent.get("repository_identity") != core.get("repository_identity")
        or intent.get("mode") != store.mode
    ):
        raise TriageError("prepared gate-only bundle is foreign", outcome="operator-held")
    replacement_run_identity = intent.get("replacement_gate_run_identity")
    if replacement_run_identity != {
        "kind": "gate-only-recovery",
        "mode": store.mode,
        "prepared_core_digest": envelope["prepared_core_digest"],
    }:
        raise TriageError("replacement gate identity is not bound to the prepared core", outcome="operator-held")
    _approval(envelope["prepared_core_digest"], envelope["approval"], operator=envelope["approval"].get("approver_identity", ""))
    gate_raw = decode_bytes(core["old_gate_bytes"])
    if digest_bytes(gate_raw) != core["old_gate_digest"]:
        raise TriageError("prepared old gate bytes mismatch", outcome="operator-held")
    intent_raw = dumps(intent)
    _, state_raw = observe(store.state_path)
    if state_raw is None:
        exclusive_create(store.state_path, intent_raw)
    elif state_raw != intent_raw:
        raise TriageError("gate-only intent path contains foreign bytes", outcome="operator-held")
    quarantine_items = _old_gate_quarantine_items(store, core)
    current_gate_observation, current_gate_raw = observe(store.gate_path, allow_links=True)
    replacement_quarantine: list[dict[str, Any]] = []
    if current_gate_raw == gate_raw:
        quarantine_records = _quarantine_group(quarantine_items, gate_raw)
    else:
        if current_gate_raw is not None:
            try:
                replacement_record = loads_exact(current_gate_raw)
            except Exception as exc:
                raise TriageError("replacement gate is malformed", outcome="operator-held") from exc
            validate_record(
                replacement_record,
                repository_identity=repository_identity(settings),
                config_fingerprint=recorded_gate_fingerprints(settings),
                own_root=str(settings.paths.repo),
            )
            if replacement_record.get("owner_run_identity") != replacement_run_identity:
                raise TriageError("replacement gate is foreign to the prepared transition", outcome="operator-held")
            if owner_status(replacement_record) != "terminated":
                raise TriageError("replacement gate owner is active or uncertain", outcome="operator-held")
            replacement_digest = digest_bytes(current_gate_raw)
            target = store.gate_path.with_name(store.gate_path.name + f".recovery-quarantine-{replacement_digest[:16]}")
            replacement_quarantine.append(
                _quarantine(store.gate_path, target, current_gate_observation, current_gate_raw)
            )
        quarantine_records = _quarantine_group(quarantine_items, gate_raw)
    _, verified_intent_raw = observe(store.state_path)
    if verified_intent_raw != intent_raw:
        raise TriageError("gate-only intent changed before replacement gate acquisition", outcome="operator-held")
    lease = acquire(
        store,
        repository_identity=repository_identity(settings),
        config_fingerprint=settings.fingerprint,
        run_identity=replacement_run_identity,
        own_root=str(settings.paths.repo),
    )
    _, verified_intent_raw = observe(store.state_path)
    if verified_intent_raw != intent_raw:
        raise TriageError("gate-only intent changed under replacement gate", outcome="operator-held")
    receipt = {
        "kind": "gate-only-operator-held",
        "schema_version": 1,
        "mode": store.mode,
        "prepared_core_digest": envelope["prepared_core_digest"],
        "old_gate_digest": core["old_gate_digest"],
        "configured_bundle_path": core["configured_bundle_path"],
        "repository_identity": core["repository_identity"],
        "quarantine_observations": quarantine_records,
        "replacement_quarantine_observations": replacement_quarantine,
        "recovery_gate_owner_token": lease.owner_token,
        "recovery_gate_record": lease.record,
    }
    atomic_replace(store.state_path, dumps(receipt), expected_digest=digest_bytes(intent_raw))
    lease.release()
    return receipt


def capture_state_present(store: ArtifactStore, settings: Settings, *, require_terminated: bool = True, publish: bool = True) -> dict[str, Any]:
    record, gate_raw, gate_observation, aliases = _gate_capture(store, require_terminated=require_terminated)
    state_observation, state_raw = observe(store.state_path)
    if state_raw is None:
        raise TriageError("state-present recovery requires state", outcome="operator-held")
    gate_digest = digest_bytes(gate_raw)
    core = {
        "repository_identity": repository_identity(settings),
        "mode": store.mode,
        "configured_bundle_path": str(store.recovery_path(gate_digest)),
        "old_gate_bytes_encoding": "base64",
        "old_gate_bytes": encode_bytes(gate_raw),
        "old_gate_digest": gate_digest,
        "old_gate_record": record,
        "old_gate_observation": gate_observation.as_dict(),
        "old_gate_alias_observations": aliases,
        "state_bytes_encoding": "base64",
        "state_bytes": encode_bytes(state_raw),
        "state_digest": digest_bytes(state_raw),
        "state_observation": state_observation.as_dict(),
    }
    bundle = {"kind": "state-present-capture", "schema_version": 1, "capture_core": core, "capture_core_digest": digest(core)}
    if publish:
        exclusive_create(store.recovery_path(gate_digest), dumps(bundle))
    return bundle


def test_gate_state_plan(store: ArtifactStore, settings: Settings) -> dict[str, Any]:
    if store.mode != "test":
        raise TriageError("test-gate held evidence is test-confined", outcome="operator-held")
    record, gate_raw, gate_observation, aliases = _gate_capture(store)
    state_observation, state_raw = observe(store.state_path)
    if state_raw is None:
        raise TriageError("test-gate state evidence is absent", outcome="operator-held")
    gate_digest = digest_bytes(gate_raw)
    core = {
        "repository_identity": repository_identity(settings),
        "mode": "test",
        "configured_bundle_path": str(store.recovery_path(gate_digest)),
        "old_gate_bytes_encoding": "base64",
        "old_gate_bytes": encode_bytes(gate_raw),
        "old_gate_digest": gate_digest,
        "old_gate_record": record,
        "old_gate_observation": gate_observation.as_dict(),
        "old_gate_alias_observations": aliases,
        "state_bytes_encoding": "base64",
        "state_bytes": encode_bytes(state_raw),
        "state_digest": digest_bytes(state_raw),
        "state_observation": state_observation.as_dict(),
    }
    return {"capture_core": core, "capture_core_digest": digest(core)}


def persist_test_gate_held(
    store: ArtifactStore,
    settings: Settings,
    plan: dict[str, Any],
    *,
    approval: dict[str, Any],
    operator: str,
) -> dict[str, Any]:
    expected = test_gate_state_plan(store, settings)
    if expected != plan:
        raise TriageError("test-gate capture changed before held publication", outcome="operator-held")
    approved = _approval(plan["capture_core_digest"], approval, operator=operator)
    core = plan["capture_core"]
    held = {
        "kind": "state-present-test-gate-held",
        "schema_version": 1,
        "capture_core": core,
        "capture_core_digest": plan["capture_core_digest"],
        "approval": approved,
        "terminal_classification": "test-gate-state-present",
    }
    exclusive_create(Path(core["configured_bundle_path"]), dumps(held))
    return held


def prepare_state_action(
    store: ArtifactStore,
    settings: Settings,
    bundle: dict[str, Any],
    *,
    approval: dict[str, Any],
    operator: str,
    forge: Any = None,
) -> dict[str, Any]:
    plan = state_action_plan(store, settings, bundle, forge=forge)
    if plan.get("held") is not None:
        held = plan["held"]
        core = bundle["capture_core"]
        atomic_replace(store.recovery_path(core["old_gate_digest"]), dumps(held), expected_digest=digest_bytes(dumps(bundle)))
        return held
    core = bundle["capture_core"]
    action_core = plan["action_core"]
    action_digest = plan["action_core_digest"]
    approved = _approval(action_digest, approval, operator=operator)
    prepared = {
        "kind": "state-present-prepared",
        "schema_version": 1,
        "capture_core": core,
        "capture_core_digest": bundle["capture_core_digest"],
        "action_core": action_core,
        "action_core_digest": action_digest,
        "approval": approved,
    }
    atomic_replace(store.recovery_path(core["old_gate_digest"]), dumps(prepared), expected_digest=digest_bytes(dumps(bundle)))
    return prepared


_SETTLED = {"verified"}
_FORGE_SETTLED = {"verified", "unsettled"}


def _intent_pairing(entry: dict[str, Any]) -> tuple[str, ...] | None:
    """What pairs a finalization attempt with its answer: its `intent_digest`."""
    intent = entry.get("intent_digest")
    return ("intent", intent) if isinstance(intent, str) else None


def _tracker_pairing(entry: dict[str, Any]) -> tuple[str, ...] | None:
    """What pairs a top-level tracker attempt with its answer (#1542).

    The engine's tracker-create records carry no `intent_digest`: an attempt and
    its answer share the `candidate_id` and `proposal_digest` it filed. Both must
    be strings, so two entries missing them never pair. An entry that does carry
    an `intent_digest` pairs by it, as every top-level log did before.
    """
    intent = _intent_pairing(entry)
    if intent is not None:
        return intent
    candidate, proposal = entry.get("candidate_id"), entry.get("proposal_digest")
    if isinstance(candidate, str) and isinstance(proposal, str):
        return ("tracker", candidate, proposal)
    return None


def _attempt_log_settled(
    entries: Any,
    allowed: set[str],
    pairing: Callable[[dict[str, Any]], tuple[str, ...] | None] = _intent_pairing,
    reconciled_identifiers: list[str] | None = None,
) -> bool:
    """Whether every attempt in a log is settled.

    The engine persists an `attempting` entry before each external call and a
    second entry with the call's outcome after it (#833), so an `attempting`
    entry is settled only when the very next entry pairs with it and has a
    status in `allowed`. One left without that answer, or answered by anything
    else, may still be in flight. `pairing` names what pairs them: a
    finalization attempt's `intent_digest` (the default), or for the top-level
    tracker log `_tracker_pairing`.

    `reconciled_identifiers` is given only by `_tracker_log_settled`, for the
    tracker log of the `forge-finalize` shapes, and only when the state's
    `verified_tracker_identifiers` is a list of strings. With it, an
    `attempting` entry answered `failed` or `ambiguous` is also settled when
    `resume` later reconciled it: see `_reconciled_end`. Without it, such an
    answer leaves the log unsettled: so it is for every finalization log, the
    finished-run route's tracker log, and a tracker log whose identifier list
    is not all strings.
    """
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        return False
    index = 0
    while index < len(entries):
        entry = entries[index]
        if entry.get("status") in allowed:
            index += 1
            continue
        following = entries[index + 1] if index + 1 < len(entries) else None
        key = pairing(entry)
        if entry.get("status") != "attempting" or following is None or key is None or pairing(following) != key:
            return False
        if following.get("status") in allowed:
            index += 2
            continue
        end = _reconciled_end(entries, index + 1, key, pairing, reconciled_identifiers)
        if end is None:
            return False
        index = end
    return True


_UNSETTLED_TRACKER_ANSWERS = {"failed", "ambiguous"}


def _reconciled_end(
    entries: list[dict[str, Any]],
    start: int,
    key: tuple[str, ...],
    pairing: Callable[[dict[str, Any]], tuple[str, ...] | None],
    reconciled_identifiers: list[str] | None,
) -> int | None:
    """Where a tracker create's reconciliation ends in its log, or None (#1568).

    A create answered `failed` or `ambiguous` holds the run. The next `resume`
    searches the tracker for it and appends one entry per search: `ambiguous`
    while the read-back is not exact, then `verified` with the issue it read
    back (`engine._advance_tracker_batch`). Nothing else is written to the log between
    them, so the whole reconciliation is contiguous. It is settled only if,
    starting at `entries[start]`:

    - the answer is `failed` or `ambiguous`;
    - zero or more `ambiguous` entries follow, then one `verified`;
    - every one of them pairs with the `attempting` entry under `key`;
    - the `verified` entry's `returned_identifier` is in
      `verified_tracker_identifiers`, and its read-back names the same one.
      `_tracker_log_settled` passes that list only when every item is a
      string, so membership is what makes the identifier a string.

    Returns the index after the `verified` entry. These keep the log unsettled
    (None), so the state stays held:

    - no `reconciled_identifiers`: every finalization log, the finished-run
      route's tracker log (`_terminal_evidence`), and a tracker log whose
      `verified_tracker_identifiers` is not a list of strings;
    - a trailing `failed` or `ambiguous` with no `verified` after it, which may
      be a ticket still to be found;
    - any entry inside the reconciliation, from the `attempting` entry to the
      `verified` one, that pairs under another key, or under none;
    - a `verified` entry whose identifier differs from its read-back's or is
      not in `verified_tracker_identifiers`;
    - a `failed` after the answer, which the reconciliation never writes;
    - a reconciliation of a create that was never attempted, when it took
      more than one search: a pre-existing non-exact match is recorded
      `ambiguous` in `operations` only, so a reconciliation whose first search
      is still not exact leaves `ambiguous` then `verified` with no
      `attempting` before them. The engine can write that shape, but no
      failure has been observed in it, so it is not admitted here. (One exact
      search leaves a lone `verified`, which was already settled.)
    """
    if reconciled_identifiers is None or entries[start].get("status") not in _UNSETTLED_TRACKER_ANSWERS:
        return None
    index = start + 1
    while index < len(entries) and entries[index].get("status") == "ambiguous" and pairing(entries[index]) == key:
        index += 1
    if index >= len(entries):
        return None
    final = entries[index]
    identifier = final.get("returned_identifier")
    read_back = final.get("read_back")
    if (
        final.get("status") != "verified"
        or pairing(final) != key
        or not isinstance(read_back, dict)
        or read_back.get("identifier") != identifier
        or identifier not in reconciled_identifiers
    ):
        return None
    return index + 1


def _tracker_log_settled(parsed: dict[str, Any]) -> bool:
    """Whether a state's top-level tracker `attempts` log is settled, counting a
    create that `resume` reconciled to an identifier the state records as
    verified (#1568). A `verified_tracker_identifiers` that is not a list of
    strings admits no reconciliation."""
    identifiers = parsed.get("verified_tracker_identifiers")
    if not isinstance(identifiers, list) or any(not isinstance(item, str) for item in identifiers):
        identifiers = None
    return _attempt_log_settled(parsed.get("attempts", []), _SETTLED, _tracker_pairing, identifiers)


def _terminal_evidence(parsed: Any) -> dict[str, Any] | None:
    """Summarise an invalid but finished run, or return None to keep it held.

    An invalid state that records external writes cannot be abandoned, because
    nothing proves none is still in flight. A run whose own bytes record every
    tracker and forge operation as verified, and a verified merge whose final
    head is the reviewed head, has nothing in flight: it can be retired to its
    quarantine path like an abandoned one, keeping every byte. `unsettled` is
    accepted only on a `pr-watch` observation, which writes nothing. Anything
    unrecognised keeps the state held.

    Two finished layouts are recognised. An LLM-only session records a top-level
    `reviewed_head` and `completion.merge_read_back`, including the merge commit.
    The engine keeps the reviewed head under `archive_sweep` and its merge
    read-back as the last finalization operation, and that read-back names no
    merge commit (#833): `merge_commit` is then None and `state_action_plan`
    looks for the sweep in git instead of trusting a recorded one.
    """
    if (
        not isinstance(parsed, dict)
        or parsed.get("kind") != "triage-run-state"
        or isinstance(parsed.get("schema_version"), bool)
        or parsed.get("schema_version") != 1
        or parsed.get("phase") != "completed"
    ):
        return None
    completion = parsed.get("completion")
    identifiers = parsed.get("verified_tracker_identifiers")
    if (
        not isinstance(completion, dict)
        or completion.get("route") != "archive-sweep"
        or not isinstance(identifiers, list)
        or any(not isinstance(item, str) for item in identifiers)
    ):
        return None
    if "merge_read_back" in completion:
        merge = completion["merge_read_back"]
        reviewed_head = parsed.get("reviewed_head")
        if (
            not isinstance(merge, dict)
            or merge.get("merged") is not True
            or not isinstance(reviewed_head, str)
            or merge.get("final_head") != reviewed_head
            # This layout records its merge commit; one that does not is
            # held rather than looked for in git, which is the engine
            # layout's route only.
            or merge.get("merge_commit") is None
        ):
            return None
        pull_request, merge_commit = merge.get("pull_request"), merge.get("merge_commit")
    else:
        archive = parsed.get("archive_sweep")
        reviewed_head = archive.get("reviewed_head") if isinstance(archive, dict) else None
        operations = parsed.get("finalization_operations")
        last = operations[-1] if isinstance(operations, list) and operations else None
        read_back = last.get("read_back") if isinstance(last, dict) else None
        if (
            not isinstance(reviewed_head, str)
            or not OID_RE.fullmatch(reviewed_head)
            or not isinstance(read_back, dict)
            or read_back.get("merged") is not True
            or read_back.get("headRefOid") != reviewed_head
        ):
            return None
        pull_request, merge_commit = read_back.get("url"), None
    for name in ("operations", "notification_operations"):
        entries = parsed.get(name, [])
        if not isinstance(entries, list) or any(not isinstance(entry, dict) or entry.get("status") not in _SETTLED for entry in entries):
            return None
    # Strict on purpose: a finished run whose tracker log holds a reconciled
    # create stays held here. `_tracker_log_settled` admits that create only on
    # the `forge-finalize` shapes, whose failure was observed (#1568); none has
    # been on this route, which reads a state that failed validation.
    if not _attempt_log_settled(parsed.get("attempts", []), _SETTLED, _tracker_pairing):
        return None
    forge = parsed.get("finalization_operations")
    if not isinstance(forge, list) or not forge or any(not isinstance(entry, dict) for entry in forge):
        return None
    for entry in forge:
        allowed = _FORGE_SETTLED if entry.get("kind") == "pr-watch" else _SETTLED
        if entry.get("status") not in allowed or not _attempt_log_settled(entry.get("attempts", []), allowed):
            return None
    if forge[-1].get("kind") != "merge-read-back" or forge[-1].get("status") != "verified":
        return None
    run_identity = parsed.get("run_identity")
    return {
        "session": run_identity.get("session") if isinstance(run_identity, dict) else None,
        "verified_tracker_identifiers": identifiers,
        "pull_request": pull_request,
        "merge_commit": merge_commit,
        "final_head": reviewed_head,
    }


def _engine_block_text(record: Any) -> tuple[str, str] | None:
    """One engine `candidate_index` record as (candidate id, source text).

    The engine stores each block base64-encoded with its trailing newlines, and
    the archive keeps the block's bytes but may drop those newlines where it
    joins the group, so they are trimmed off the needle.
    """
    if (
        not isinstance(record, dict)
        or not isinstance(record.get("candidate_id"), str)
        or record.get("source_block_encoding") != "base64"
    ):
        return None
    try:
        text = decode_bytes(record.get("source_block")).decode("utf-8")
    except Exception:
        return None
    return record["candidate_id"], text.rstrip("\n")


def _swept_blocks(parsed: dict[str, Any]) -> dict[str, str] | None:
    """The frozen source text of every block the run decided to file or archive.

    Reads the LLM-only layout's `content.blocks` or the engine's
    `content.candidate_index` (#833), whichever the snapshot carries.
    """
    snapshot = parsed.get("frozen_snapshot")
    content = snapshot.get("content") if isinstance(snapshot, dict) else None
    decisions = parsed.get("decisions")
    if not isinstance(content, dict) or not isinstance(decisions, list):
        return None
    texts: dict[str, str] = {}
    if "blocks" in content:
        blocks = content["blocks"]
        if not isinstance(blocks, list):
            return None
        for block in blocks:
            if not isinstance(block, dict) or not isinstance(block.get("candidate_id"), str) or not isinstance(block.get("source_block"), str):
                return None
            texts[block["candidate_id"]] = block["source_block"]
    else:
        records = content.get("candidate_index")
        if not isinstance(records, list):
            return None
        for record in records:
            entry = _engine_block_text(record)
            if entry is None:
                return None
            texts[entry[0]] = entry[1]
    swept: dict[str, str] = {}
    for decision in decisions:
        if not isinstance(decision, dict) or not isinstance(decision.get("candidate_id"), str):
            return None
        if decision.get("decision") in {"file", "archive"}:
            text = texts.get(decision["candidate_id"])
            if not text or not text.strip():
                return None
            swept[decision["candidate_id"]] = text
    return swept or None


class _GitUnanswered(Exception):
    """Git timed out or could not start, so it said nothing about the file."""


def _git_bytes(settings: Settings, revision: str, path: Path) -> bytes | None:
    """The file's exact bytes at `revision`, or None when Git reports it missing.

    A non-zero exit, which is how `git show` reports a path missing at that
    revision, answers None. A timeout or a Git that cannot start raises
    `_GitUnanswered`, because Git gave no answer at all.
    """
    rel = path.relative_to(settings.paths.repo).as_posix()
    try:
        result = run_bytes(["git", "-C", str(settings.paths.repo), "show", f"{revision}:{rel}"],
                           cwd=None, timeout=GIT_TIMEOUT, env=without_git_environment())
    except CommandError as exc:
        raise _GitUnanswered(str(exc)) from exc
    return None if result.returncode else result.stdout


def _git_read(settings: Settings, revision: str, path: Path) -> str | None:
    """`_git_bytes` as UTF-8 text, with output that is not UTF-8 also answering None."""
    data = _git_bytes(settings, revision, path)
    if data is None:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _git_show(settings: Settings, revision: str, path: Path) -> str | None:
    """`_git_read`, with a read Git gave no answer to also returning None.

    None keeps the state held, so a read that fails, times out or cannot start is
    treated like a missing file.
    """
    try:
        return _git_read(settings, revision, path)
    except _GitUnanswered:
        return None


def _is_ancestor(repo: str, commit: str, ref: str) -> bool:
    """Whether `commit` is an ancestor of `ref`: `merge-base --is-ancestor`'s exit code.

    Only exit 0 is yes. Exit 1 (not an ancestor), any other exit, a timeout and a Git
    that cannot start all answer no, which keeps the state held.
    """
    try:
        done = run_result(["git", "-C", repo, "merge-base", "--is-ancestor", commit, ref],
                          cwd=None, timeout=GIT_TIMEOUT, env=without_git_environment())
    except CommandError:
        return False
    return done.returncode == 0


def _sweep_landed(settings: Settings, parsed: dict[str, Any], merge_commit: Any) -> str | None:
    """Return the protected ref the run's own sweep is proven on, or None.

    The bytes of an invalid state are claims, not proof, and neither a reachable
    commit nor the working tree proves the sweep: any merged commit is
    reachable, and uncommitted edits can say anything. What makes a new session
    safe is that this run's swept blocks left the inbox, so it cannot re-file
    them. Everything is therefore read from git: the recorded merge commit must
    be reachable from the protected ref and be the sweep itself, so each block
    the run filed or archived is in its parent's friction log, gone from its own
    and present in its archive, and still gone from the protected ref's. That
    proves the protected ref, not the invoking checkout, so the restart that
    follows also refuses a checkout whose inbox holds a block the protected
    ref's inbox does not hold byte for byte (#1539).
    """
    swept = _swept_blocks(parsed)
    if swept is None or not isinstance(merge_commit, str) or not OID_RE.fullmatch(merge_commit):
        return None
    ref = f"refs/remotes/origin/{settings.protected_branch}"
    if not _is_ancestor(str(settings.paths.repo), merge_commit, ref):
        return None
    log, archive = settings.paths.friction_log, settings.paths.archive
    before = _git_show(settings, f"{merge_commit}^", log)
    after = _git_show(settings, merge_commit, log)
    archived = _git_show(settings, merge_commit, archive)
    current = _git_show(settings, ref, log)
    if None in (before, after, archived, current):
        return None
    for text in swept.values():
        if text not in before or text in after or text not in archived or text in current:
            return None
    return ref


def _find_sweep_commit(settings: Settings, parsed: dict[str, Any]) -> str | None:
    """Find the sweep of a run in the engine's layout, which names no merge commit (#833).

    Walks the protected ref's first-parent history from the run's own draft head,
    and only commits that change the friction log. A candidate is a commit that
    takes every block the run filed or archived out of the inbox and has each in
    its archive. Exactly one candidate is the sweep; none, or more than one,
    returns None and the state stays held. A read Git gives no answer to also
    returns None: skipping that commit could leave a single candidate standing
    when the unread one would have been a second. `_sweep_landed` then re-checks
    the commit it returns exactly as it checks a recorded one.
    """
    swept = _swept_blocks(parsed)
    identity = parsed.get("run_identity")
    since = identity.get("protected_branch_head") if isinstance(identity, dict) else None
    if swept is None or not isinstance(since, str) or not OID_RE.fullmatch(since):
        return None
    repo = str(settings.paths.repo)
    ref = f"refs/remotes/origin/{settings.protected_branch}"
    log, archive = settings.paths.friction_log, settings.paths.archive
    if not _is_ancestor(repo, since, ref):
        return None
    try:
        listed = run_stdout(
            ["git", "-C", repo, "rev-list", "--first-parent", f"{since}..{ref}", "--",
             log.relative_to(settings.paths.repo).as_posix()],
            cwd=None, timeout=GIT_TIMEOUT, env=without_git_environment(),
        )
    except CommandError:
        return None
    found: list[str] = []
    for commit in listed.split():
        try:
            before = _git_read(settings, f"{commit}^", log)
            after = _git_read(settings, commit, log)
            archived = _git_read(settings, commit, archive)
        except _GitUnanswered:
            return None
        if None in (before, after, archived):
            continue
        if all(text in before and text not in after and text in archived for text in swept.values()):
            found.append(commit)
    return found[0] if len(found) == 1 else None


# The forge operations a sweep PR's finalization records before anything that
# only reads: each of these writes, so each must be verified before a merged
# sweep can be retired. `pr-watch` and `merge-read-back` after them only read.
_WRITING_FORGE_PREFIX = ["branch-create", "commit", "push", "pull-request"]
_READ_ONLY_FORGE_TAIL = {"pr-watch", "merge-read-back"}
MERGED_SWEEP_ACTION = "retire-merged-sweep-state"


def merged_sweep_shape(parsed: Any) -> dict[str, Any] | None:
    """The pull request a stuck `forge-finalize` state names, or None (#1474).

    The shape `resume` cannot leave: the engine's `pr-watch` (or, after review,
    `merge-read-back`) ended in a status `resume` does not retry, so the run waits
    on reconciliation for good. The common cause is a sweep PR that needed a fix
    commit and moved its head off the engine's, which reads back `ambiguous`; a
    `pr-watch` left `failed`, `ambiguous` or `attempting` at the engine's own
    head holds the same way. Read from the state alone: phase
    `forge-finalize`, every tracker and notification operation and every
    writing forge operation verified with a settled attempt log, and after them
    only read-only operations, the last of which is neither `verified` nor
    `unsettled`. An `unsettled` watch is the ordinary wait for checks, which
    `resume` retries, so it is not stuck (#1505 review F1); whether its pull
    request merged anyway is for the forge to say, through
    `unsettled_watch_shape` (#1568). Returns the pull request's URL, branch and
    engine head from the verified `pull-request` read-back.
    """
    return _sweep_finalize_shape(parsed, lambda tail: tail[-1].get("status") not in {"verified", "unsettled"})


def unsettled_watch_shape(parsed: Any) -> dict[str, Any] | None:
    """The pull request a `forge-finalize` state waiting on its watch names, or None (#1568).

    The same shape as `merged_sweep_shape`, except that the one read-only
    operation after the writes is a `pr-watch` left `unsettled`: the ordinary
    wait for checks, which `resume` retries. That retry settles only while the
    pull request is open. `pr_watch.py` lists a merged pull request's state as a
    merge blocker, so once the operator merges before a `resume` persisted the
    terminal receipt, every retry records `unsettled` again. Reading the state
    alone cannot tell the two apart, so this only admits the state to the forge
    read that can: `_merged_sweep_evidence` retires it only on the same merged
    read-back and git proof as a stuck sweep. An `unsettled` `merge-read-back` is
    not admitted: it binds a persisted `reviewed_head`, and `resume` settles it
    once the merge lands.
    """
    return _sweep_finalize_shape(parsed, lambda tail: len(tail) == 1 and tail[0].get("status") == "unsettled")


def _sweep_finalize_shape(
    parsed: Any, tail_admitted: Callable[[list[dict[str, Any]]], bool]
) -> dict[str, Any] | None:
    """What `merged_sweep_shape` and `unsettled_watch_shape` share: every write
    verified and settled, then read-only operations whose statuses
    `tail_admitted` accepts. Returns the pull request's URL, branch and engine
    head from the verified `pull-request` read-back.

    A tracker create that `resume` reconciled to `verified` after a `failed` or
    `ambiguous` answer counts as settled, on the terms `_reconciled_end` sets
    (#1568). Both shapes take it: the tracker log is the same whatever the
    forge tail, and a reconciled ticket is as proven as one created cleanly.
    The finalization logs keep the strict rule."""
    if not isinstance(parsed, dict) or parsed.get("phase") != "forge-finalize":
        return None
    for name in ("operations", "notification_operations"):
        entries = parsed.get(name, [])
        if not isinstance(entries, list) or any(not isinstance(entry, dict) or entry.get("status") not in _SETTLED for entry in entries):
            return None
    if not _tracker_log_settled(parsed):
        return None
    forge = parsed.get("finalization_operations")
    if not isinstance(forge, list) or any(not isinstance(entry, dict) for entry in forge):
        return None
    prefix, tail = forge[: len(_WRITING_FORGE_PREFIX)], forge[len(_WRITING_FORGE_PREFIX):]
    if [entry.get("kind") for entry in prefix] != _WRITING_FORGE_PREFIX:
        return None
    if any(entry.get("status") not in _SETTLED or not _attempt_log_settled(entry.get("attempts", []), _SETTLED) for entry in prefix):
        return None
    if (
        not tail
        or len(tail) > len(_READ_ONLY_FORGE_TAIL)
        or [entry.get("kind") for entry in tail] != ["pr-watch", "merge-read-back"][: len(tail)]
        or not tail_admitted(tail)
    ):
        return None
    read_back = prefix[-1].get("read_back")
    if not isinstance(read_back, dict):
        return None
    url, branch, head = read_back.get("url"), read_back.get("headRefName"), read_back.get("headRefOid")
    if not isinstance(url, str) or not isinstance(branch, str) or not isinstance(head, str) or not OID_RE.fullmatch(head):
        return None
    return {"pull_request": url, "branch": branch, "engine_head": head}


def _merged_sweep_evidence(settings: Settings, parsed: dict[str, Any], forge: Any) -> dict[str, Any] | None:
    """Prove a stuck `forge-finalize` state's sweep merged, or return None (#1474).

    The forge must read the state's own pull request back as merged into the
    protected branch, at any head. A merge at the engine's own head qualifies
    too: the stuck shape admits only last statuses `resume` cannot clear
    (`failed`, `ambiguous`, `attempting`), so `resume` would hold on it as it
    does on a moved head (#1505 review round 4, F1). The `unsettled_watch_shape`
    is admitted on the same terms: an `unsettled` watch on a pull request the
    forge reads back as merged is one `resume` re-records `unsettled` for good
    (#1568), and one still open fails the `merged` check below and keeps its
    `resume`. The engine's head is not required
    to be an ancestor of the merged head, because a squash merge leaves the
    branch commits out of the protected branch's history and git here may not
    have them. What makes a new session safe is the same git proof the finished
    run's retirement uses: exactly one first-parent commit since the run's
    `protected_branch_head` moves every decided block out of the inbox and into
    the archive, and the protected ref still lacks them. The evidence names
    only fields a merged pull request does not change, so a second `recover`
    rebuilds the same action digest the operator approved.

    The two halves are proven independently: nothing ties the sweep commit git
    finds to the pull request the forge reads as merged (the read-back carries
    no merge commit). Retirement needs only that the run's blocks left the
    inbox, which the git half proves; the forge half shows the run's own pull
    request is no longer open.
    """
    shape = merged_sweep_shape(parsed) or unsettled_watch_shape(parsed)
    if shape is None or forge is None:
        return None
    read_back = _merged_read_back(settings, parsed, shape, forge)
    if read_back is None:
        return None
    sweep = _find_sweep_commit(settings, parsed)
    landed = _sweep_landed(settings, parsed, sweep)
    if not landed:
        return None
    identity = parsed["run_identity"]
    return {
        "session": identity["session"],
        "verified_tracker_identifiers": parsed.get("verified_tracker_identifiers"),
        "pull_request": shape["pull_request"],
        "branch": shape["branch"],
        "engine_head": shape["engine_head"],
        "merged_head": read_back["headRefOid"],
        "merged_at": read_back["mergedAt"],
        "merge_commit": sweep,
        "merge_commit_source": "found-in-git",
        "merge_commit_reachable_from": landed,
        "swept_candidates": sorted(_swept_blocks(parsed) or {}),
    }


def watched_pull_request_merged(settings: Settings, parsed: Any, forge: Any) -> bool:
    """Whether a state in the `unsettled_watch_shape` names a pull request the
    forge reads back as merged into the protected branch (#1568).

    Only the forge half: `recover` uses it to word its refusal when
    `_merged_sweep_evidence` found no git proof, so a merged pull request is not
    sent back to the `resume` that cannot settle it. It authorizes nothing.
    """
    shape = unsettled_watch_shape(parsed)
    if shape is None or forge is None:
        return False
    return _merged_read_back(settings, parsed, shape, forge) is not None


def _merged_read_back(settings: Settings, parsed: dict[str, Any], shape: dict[str, Any], forge: Any) -> dict[str, Any] | None:
    """The forge's read-back of the shape's pull request when it shows that pull
    request merged into the protected branch, with a `mergedAt` and a head, or None.
    """
    # Imported here: the engine imports this module.
    from .engine import _forge_destination

    identity = parsed["run_identity"]
    host, repository = _forge_destination(identity["repository_identity"]["remote"])
    try:
        read_back = forge.authority(
            "pull-request-read-back", {"host": host, "repository": repository, "pr": shape["pull_request"]}
        )
    except TriageError:
        raise
    except Exception as exc:
        # A `gh` that cannot start or a forge client that fails some other way
        # must refuse like a failed read-back, so `recover` releases its gate
        # rather than leaving it held behind an escaped exception (#1505 review
        # round 2, F2).
        raise TriageError(f"pull-request read-back failed: {type(exc).__name__}", outcome="operator-held") from exc
    if (
        not isinstance(read_back, dict)
        or read_back.get("url") != shape["pull_request"]
        or read_back.get("headRefName") != shape["branch"]
        or read_back.get("baseRefName") != settings.protected_branch
        or read_back.get("merged") is not True
        or not isinstance(read_back.get("mergedAt"), str)
        or not isinstance(read_back.get("headRefOid"), str)
        or not OID_RE.fullmatch(read_back["headRefOid"])
    ):
        return None
    return read_back


def state_action_plan(
    store: ArtifactStore, settings: Settings, bundle: dict[str, Any], *, forge: Any = None
) -> dict[str, Any]:
    """Choose the recovery action for a captured state.

    `forge` is given only by a `recover` the operator ran with the forge
    enabled; with it a valid state stuck in the `merged_sweep_shape`, or waiting
    in the `unsettled_watch_shape` (#1568), is offered
    `retire-merged-sweep-state` when `_merged_sweep_evidence` proves its sweep
    merged. Without it, or without that proof, a valid state is preserved.
    """
    core = bundle.get("capture_core")
    if not isinstance(core, dict) or digest(core) != bundle.get("capture_core_digest"):
        raise TriageError("state capture digest mismatch", outcome="operator-held")
    # Imported here: the engine imports this module.
    from .engine import validate_recoverable_state

    state_raw = decode_bytes(core["state_bytes"])
    valid = False
    parses = False
    try:
        # `retiring=True` as `recover` judges a state with no gate: a completed
        # state valid but for a later configuration change is one the next
        # session-starting entry retires, so it is preserved here, not held
        # (#1272). The tolerance covers completed states only.
        live = store.mode == "live"
        canonical_state(state_raw, settings=settings, mode=store.mode, retiring=True, config_identity=not live)
        parses = True
        # `recover`'s own predicate: a completed state whose frozen artifact
        # is gone is not preserved as valid, because the entry `recover` would
        # send the operator to hard-stops on it (#859). An in-flight state
        # keeps `canonical_state` alone, so it stays restorable.
        validate_recoverable_state(store, settings, state_raw, mode=store.mode, retiring=True, config_identity=not live)
        valid = True
    except TriageError:
        pass
    merged_evidence = None
    if valid:
        action = "preserve-valid-state-and-quarantine-old-gate"
        if forge is not None:
            merged_evidence = _merged_sweep_evidence(settings, loads_exact(state_raw), forge)
            if merged_evidence is not None:
                action = MERGED_SWEEP_ACTION
    else:
        try:
            parsed = loads_exact(state_raw)
        except Exception:
            parsed = None
        evidence_names = ("attempts", "verified_tracker_identifiers", "repository_evidence", "pull_request_evidence")
        abandonable = (
            isinstance(parsed, dict)
            and set(parsed) == BASE_KEYS
            and parsed.get("kind") == "triage-run-state"
            and parsed.get("schema_version") == 1
            and isinstance(parsed.get("phase"), str)
            and parsed.get("phase") not in {
                "reserved", "propose", "notification-delivery", "awaiting-approval",
                "tracker-write", "forge-finalize", "archive-sweep", "completed",
            }
            and all(parsed.get(name) == [] for name in evidence_names)
        )
        terminal_evidence = None if abandonable else _terminal_evidence(parsed)
        if terminal_evidence is not None:
            merge_commit = terminal_evidence["merge_commit"]
            source = "recorded"
            if merge_commit is None:
                # Only the engine's layout gets here: `_terminal_evidence` holds
                # an LLM-only state that names no merge commit.
                merge_commit, source = _find_sweep_commit(settings, parsed), "found-in-git"
            landed = _sweep_landed(settings, parsed, merge_commit)
            terminal_evidence = {
                **terminal_evidence,
                "merge_commit": merge_commit,
                "merge_commit_source": source,
                "merge_commit_reachable_from": landed,
                "swept_candidates": sorted(_swept_blocks(parsed) or {}),
            } if landed else None
        if not abandonable and terminal_evidence is None and parses:
            # A completed state that passes state validation and fails only the
            # artifact or forge checks, with no retirement proven: preserve it
            # as before #859 rather than hold it for good. Restoring its
            # artifact, or landing its sweep, leaves a route out.
            action = "preserve-valid-state-and-quarantine-old-gate"
        elif not abandonable and terminal_evidence is None:
            held = {**bundle, "kind": "state-present-held", "terminal_classification": "external-attempt-absence-unproven"}
            return {"held": held}
        else:
            action = "abandon-invalid-state" if abandonable else "retire-terminal-invalid-state"
    quarantine_path = str(store.state_path) + f".quarantine-{core['state_digest'][:16]}"
    moves_state = action in {"abandon-invalid-state", "retire-terminal-invalid-state", MERGED_SWEEP_ACTION}
    receipt_core = {
        "kind": "test-recovered-safe-to-restart" if store.mode == "test" else "recovered-safe-to-restart",
        "mode": store.mode,
        "old_gate_digest": core["old_gate_digest"],
        "configured_bundle_path": core["configured_bundle_path"],
        "capture_core_digest": bundle["capture_core_digest"],
        "quarantine_path": quarantine_path,
    }
    action_core = {
        "capture_core_digest": bundle["capture_core_digest"],
        "old_gate_digest": core["old_gate_digest"],
        "action": action,
        "quarantine_path": quarantine_path if moves_state else None,
        "receipt_core": receipt_core if moves_state else None,
    }
    if action == "retire-terminal-invalid-state":
        # Bound into the digest the operator approves, so the approval names
        # the external writes the retired bytes record as finished.
        action_core["terminal_evidence"] = terminal_evidence
    if action == MERGED_SWEEP_ACTION:
        # Bound the same way: the approval names the merged pull request, the
        # head it merged at, and the sweep commit git found.
        action_core["merged_sweep_evidence"] = merged_evidence
    return {"action_core": action_core, "action_core_digest": digest(action_core), "held": None}


def completed_phase(state_raw: bytes) -> bool:
    try:
        parsed = loads_exact(state_raw)
    except Exception:
        return False
    return isinstance(parsed, dict) and parsed.get("phase") == "completed"


def resume_state_action(store: ArtifactStore, prepared: dict[str, Any]) -> dict[str, Any]:
    core = prepared["capture_core"]
    action = prepared["action_core"]
    if digest(core) != prepared.get("capture_core_digest") or digest(action) != prepared.get("action_core_digest"):
        raise TriageError("prepared state action digest mismatch", outcome="operator-held")
    state_raw = decode_bytes(core["state_bytes"])
    state_observation = Observation(**core["state_observation"])
    gate_raw = decode_bytes(core["old_gate_bytes"])
    if action["action"] == "preserve-valid-state-and-quarantine-old-gate":
        _quarantine_group(_old_gate_quarantine_items(store, core), gate_raw)
        # `resume` reports a completed state and never retires it, and refuses
        # one written under an earlier configuration, so a completed state
        # names the session-starting entry that retires it (#1272).
        result = "start-new-session" if completed_phase(state_raw) else "resume"
        return {"result": result, "state_digest": core["state_digest"]}
    target = Path(action["quarantine_path"])
    current_state_observation, current_state_raw = observe(store.state_path)
    if current_state_raw == state_raw:
        target_observation = _quarantine(store.state_path, target, state_observation, state_raw)
        current_state_raw = None
    elif current_state_raw is None:
        target_observation, target_raw = observe(target)
        if target_raw != state_raw:
            raise TriageError("prepared state quarantine is missing", outcome="operator-held")
        target_observation = target_observation.as_dict()
    else:
        target_observation, target_raw = observe(target)
        if target_raw != state_raw:
            raise TriageError("state changed outside prepared recovery", outcome="operator-held")
        target_observation = target_observation.as_dict()
    envelope_digest = digest_bytes(dumps(prepared))
    receipt = {**action["receipt_core"], "schema_version": 1, "prepared_envelope_digest": envelope_digest, "quarantine_observation": target_observation}
    if current_state_raw is None:
        exclusive_create(store.state_path, dumps(receipt))
    elif current_state_raw != dumps(receipt):
        raise TriageError("state path contains neither source nor exact receipt", outcome="operator-held")
    _quarantine_group(_old_gate_quarantine_items(store, core), gate_raw)
    return receipt
