#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Rank headless lanes by the tokens and cost they recorded (read-only).

Two sources, kept apart because neither is known to contain the other:

* **result** — what `launch_lane.py` already wrote into each terminal receipt:
  `terminal.usage` for the launch round plus every `terminal.resumes[].usage`. These
  are the runtime's own figures from Claude's `--output-format json` result object.
  A Codex lane records `usage: null` there, so it has no result row.
* **subagents** — the per-subagent transcripts Claude Code writes beside the parent
  session, `<projects-root>/<project>/<session-id>/subagents/*.jsonl`, each message
  carrying its own `usage` block. The session ids come from the receipt (the launch
  round's result object and each resume entry), so no project-slug guess is needed.
  The transcript layout is a harness artifact, not a documented interface: a missing
  or unreadable one is reported, never treated as zero. The records Claude Code
  writes per content block of one response are counted once.

Whether the result object's `usage` already counts subagent spend is the runtime's
definition, which this does not check, so the two are never added together.

**Tokens, not dollars, from transcripts.** No price table lives here: prices are
external facts that rot in a repository, and a lane run under a subscription has a
shadow price, not an invoice. `total_cost_usd` is shown only where the runtime itself
reported it.

**Best-effort by contract.** It reads, never writes, and a malformed receipt or
transcript becomes an explicit note on its row, and a directory it cannot list is
named under `unlisted_dirs`. Exit 0 unless `--strict` is passed and no lane had any
usage or a directory could not be listed; exit 2 when the sessions directory cannot
be resolved or does not exist, or `--since` is not a date.

Usage:
    uv run <engine-dir>/lane_usage.py                  # every lane, ranked
    uv run <engine-dir>/lane_usage.py --since 2026-11-01 --json
    uv run <engine-dir>/lane_usage.py --sessions-dir <dir> --rank-by subagent-tokens
"""

from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import json
import math
import os
import stat
import sys
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from state_paths.repo_root import primary_worktree, walk_up_for_marker  # noqa: E402

TOKEN_FIELDS = (
    "input_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "output_tokens",
)
RANK_KEYS = ("result-tokens", "subagent-tokens", "cost")


def _empty_tokens() -> dict[str, int]:
    return dict.fromkeys(TOKEN_FIELDS, 0)


def _int(value: object) -> int | None:
    """A non-negative int, or None: a negative token count is not a measurement."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _finite(value: object) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _read_json(path: Path) -> Any:
    """Parse one JSON file, or None when it is absent, unreadable or not JSON."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return None


def _canonical_session_id(value: object) -> str | None:
    """A session id only when it is a canonical UUID: it becomes a path component."""
    if not isinstance(value, str):
        return None
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return None
    return value if str(parsed) == value else None


def _launch_session_id(final_message_path: object) -> str | None:
    """The `session_id` of the launch round's Claude JSON result, if it has one."""
    if not isinstance(final_message_path, str) or not final_message_path:
        return None
    value = _read_json(Path(final_message_path))
    if not isinstance(value, dict) or value.get("type") != "result":
        return None
    return _canonical_session_id(value.get("session_id"))


def _utc(stamp: object) -> dt.datetime | None:
    """An aware UTC instant, or None. A naive stamp has no knowable instant."""
    if not isinstance(stamp, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(dt.timezone.utc)


# --- result-object source -------------------------------------------------------


def result_usage(terminal: dict[str, Any]) -> dict[str, Any]:
    """Sum the runtime-reported usage over the launch round and every resume round.

    Returns `{"available": False, "reason": ...}` when no round carried figures,
    never a zero row, so a lane with no record cannot read as a free one.
    """
    rounds: list[tuple[str, object]] = [("launch", terminal.get("usage"))]
    resumes = terminal.get("resumes")
    if isinstance(resumes, list):
        for index, entry in enumerate(resumes, 1):
            if isinstance(entry, dict):
                rounds.append((f"resume-{entry.get('round', index)}", entry.get("usage")))
            else:
                rounds.append((f"resume-{index}", None))
    elif resumes is not None:
        rounds.append(("resumes", None))

    tokens = _empty_tokens()
    cost: float | int | None = None
    models: set[str] = set()
    counted: list[str] = []
    missing: list[str] = []
    invalid: list[str] = []
    # Rounds that were counted but lack one metric: their sum for that metric is a
    # lower bound, so it is not published as the lane's figure.
    without_tokens: list[str] = []
    without_cost: list[str] = []
    token_rounds = 0
    for name, usage in rounds:
        if not isinstance(usage, dict):
            missing.append(name)
            continue
        figures = usage.get("usage")
        figures = figures if isinstance(figures, dict) else {}
        reported = [field for field in TOKEN_FIELDS if field in figures]
        valid = {f: _int(figures[f]) for f in reported if _int(figures[f]) is not None}
        round_cost = _finite(usage.get("total_cost_usd"))
        if round_cost is not None and round_cost < 0:
            round_cost = None
        if len(valid) != len(reported) or (
            usage.get("total_cost_usd") is not None and round_cost is None
        ):
            # A field the runtime reported but that is not a non-negative number
            # makes the round's figures untrustworthy, so none of them count.
            invalid.append(name)
            continue
        if not valid and round_cost is None:
            # An empty usage object says nothing; counting it would read as zero.
            missing.append(name)
            continue
        counted.append(name)
        token_rounds += bool(valid)
        if not valid:
            without_tokens.append(name)
        if round_cost is None:
            without_cost.append(name)
        for field, value in valid.items():
            tokens[field] += value
        if round_cost is not None:
            cost = round_cost if cost is None else cost + round_cost
        round_models = usage.get("models")
        if isinstance(round_models, dict):
            models.update(str(m) for m in round_models)

    if not counted:
        reason = "no round recorded runtime usage"
        if invalid:
            reason += f"; malformed figures in {', '.join(invalid)}"
        return {"available": False, "reason": reason}
    # Each metric is complete only when every round of the lane reported it: a
    # missing or malformed round, or a round that carried only the other metric,
    # leaves that metric's sum a lower bound.
    uncounted = missing + invalid
    tokens_complete = token_rounds > 0 and not uncounted and not without_tokens
    cost_complete = cost is not None and not uncounted and not without_cost
    result: dict[str, Any] = {
        "available": True,
        # None when the counted rounds reported a cost but no token field: a
        # cost-only result is not a token measurement of zero.
        "tokens": tokens if token_rounds else None,
        "total_tokens": sum(tokens.values()) if token_rounds else None,
        "total_cost_usd": cost,
        "tokens_complete": tokens_complete,
        "cost_complete": cost_complete,
        "models": sorted(models),
        "rounds_counted": counted,
    }
    if missing:
        result["rounds_without_usage"] = missing
    if invalid:
        result["rounds_with_malformed_usage"] = invalid
    gaps = []
    if uncounted:
        gaps.append(f"round(s) {', '.join(uncounted)} not counted")
    if token_rounds and without_tokens:
        gaps.append(f"no token figures in {', '.join(without_tokens)}")
    if cost is not None and without_cost:
        gaps.append(f"no cost in {', '.join(without_cost)}")
    if gaps:
        result["reason"] = "partial: " + "; ".join(gaps)
    return result


# --- subagent-transcript source --------------------------------------------------


def _read_records(path: Path) -> tuple[list[dict[str, Any]], int, bool]:
    """Return usable records, the malformed line count and whether all bytes were readable.

    An unparseable line (a transcript being written can end mid-line) does not
    discard the rest, but it is counted: whatever it held is not in the sum, so the
    caller reports the transcript as partial rather than as complete.
    """
    records: list[dict[str, Any]] = []
    torn = 0
    readable = True
    try:
        with path.open("rb") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line.decode("utf-8"))
                except UnicodeDecodeError:
                    readable = False
                    continue
                except (ValueError, RecursionError):
                    torn += 1
                    continue
                if isinstance(record, dict):
                    records.append(record)
                else:
                    torn += 1
    except OSError:
        readable = False
    return records, torn, readable


def summarize_agent(transcript: Path) -> dict[str, Any]:
    """Total one subagent transcript's usage, once per API response.

    Claude Code writes one record per content block of a response, each repeating
    that response's `usage`, so records sharing `(requestId, message.id)` are one
    response. Merge their reported fields and keep the largest streamed output
    count. Conflicting input counts make the sum partial, with the smaller
    observation retained as its lower bound. A record with neither id stands alone.
    """
    records, torn, readable = _read_records(transcript)
    tokens = _empty_tokens()
    models: set[str] = set()
    responses: dict[object, dict[str, int]] = {}
    malformed: set[object] = set()
    conflicting: set[str] = set()
    missing_usage = False
    for index, record in enumerate(records):
        message = record.get("message")
        record_type = record.get("type")
        if record_type is None and isinstance(message, dict):
            # Older records carry the role in the message or omit both tags.
            record_type = message.get("role", "assistant")
        if record_type != "assistant":
            continue
        usage = message.get("usage") if isinstance(message, dict) else None
        if not isinstance(usage, dict):
            missing_usage = True
            continue
        model = message.get("model")
        if isinstance(model, str):
            models.add(model)
        request_id, message_id = record.get("requestId"), message.get("id")
        key: object = (
            (str(request_id), str(message_id))
            if isinstance(request_id, str) or isinstance(message_id, str)
            else index
        )
        kept = responses.setdefault(key, {})
        fields = [field for field in TOKEN_FIELDS if field in usage]
        if not fields:
            malformed.add(key)
        for field in fields:
            value = _int(usage[field])
            if value is None:
                malformed.add(key)
                continue
            if field not in kept:
                kept[field] = value
            elif field == "output_tokens":
                kept[field] = max(kept[field], value)
            elif kept[field] != value:
                conflicting.add(field)
                kept[field] = min(kept[field], value)
    for figures in responses.values():
        for field, value in figures.items():
            tokens[field] += value
    gaps = []
    if not readable:
        gaps.append("unreadable")
    if missing_usage or not responses:
        gaps.append("missing assistant usage")
    if torn:
        gaps.append(f"{torn} unparseable line(s)")
    if malformed:
        gaps.append(f"{len(malformed)} response(s) with malformed token fields")
    if conflicting:
        gaps.append(f"conflicting response counts for {', '.join(sorted(conflicting))}")
    messages = len(responses)
    meta = _read_json(transcript.with_name(f"{transcript.stem}.meta.json"))
    description = meta.get("description") if isinstance(meta, dict) else None
    return {
        "agent_id": transcript.stem,
        "readable": readable,
        "gaps": gaps,
        "description": description if isinstance(description, str) else None,
        "models": sorted(models),
        "assistant_messages": messages,
        "tokens": tokens,
    }


def _session_dirs(projects_root: Path, session_id: str) -> tuple[list[Path], list[str]]:
    """Every `<project>/<session_id>` directory under the transcript root, and what
    could not be looked at.

    Session ids are UUIDs, so one match is the expected case. A project directory
    that cannot be checked is named in the second list: the session may be there,
    so a sum without it is not complete.
    """
    found: list[Path] = []
    errors: list[str] = []
    try:
        entries = sorted(projects_root.iterdir())
    except FileNotFoundError:
        return found, errors
    except OSError as exc:
        return found, [f"cannot list {projects_root}: {exc.strerror or exc}"]
    for project in entries:
        candidate = project / session_id
        try:
            if stat.S_ISDIR(candidate.stat().st_mode):
                found.append(candidate)
        except (NotADirectoryError, FileNotFoundError):
            continue
        except OSError as exc:
            errors.append(f"cannot check {candidate}: {exc.strerror or exc}")
    return found, errors


def _transcripts(session_dir: Path) -> tuple[list[Path], str | None]:
    """The `subagents/*.jsonl` files of one session, or the reason they could not be
    listed. No `subagents/` directory is a session that dispatched nothing.
    """
    directory = session_dir / "subagents"
    try:
        entries = list(directory.iterdir())
    except FileNotFoundError:
        return [], None
    except OSError as exc:
        return [], f"cannot list {directory}: {exc.strerror or exc}"
    return sorted(p for p in entries if p.suffix == ".jsonl"), None


def subagent_usage(
    projects_root: Path, session_ids: list[str], *, missing_ids: bool = False
) -> dict[str, Any]:
    """Sum the subagent transcripts of every session the lane ran under."""
    if not session_ids:
        return {"available": False, "reason": "receipt names no Claude session id"}
    agents: list[dict[str, Any]] = []
    located: list[str] = []
    listing_errors: list[str] = []
    for session_id in session_ids:
        dirs, errors = _session_dirs(projects_root, session_id)
        listing_errors.extend(errors)
        if dirs:
            located.append(session_id)
        for session_dir in dirs:
            paths, error = _transcripts(session_dir)
            if error:
                listing_errors.append(error)
            agents.extend(summarize_agent(p) for p in paths)
    if not located:
        reason = f"no transcript directory for the lane's session under {projects_root}"
        if listing_errors:
            reason += "; " + "; ".join(listing_errors)
        return {"available": False, "reason": reason}
    tokens = _empty_tokens()
    for agent in agents:
        for field in TOKEN_FIELDS:
            tokens[field] += agent["tokens"][field]
    missing = [sid for sid in session_ids if sid not in located]
    gaps = []
    if missing_ids:
        gaps.append("a lane round has no Claude session id")
    if missing:
        gaps.append(f"no transcript directory for session(s) {', '.join(missing)}")
    gaps.extend(listing_errors)
    unreadable = [a["agent_id"] for a in agents if not a["readable"]]
    if unreadable:
        gaps.append(f"unreadable transcript(s) {', '.join(unreadable)}")
    gaps.extend(
        f"{a['agent_id']}: {gap}"
        for a in agents
        if a["readable"]
        for gap in a["gaps"]
    )
    result: dict[str, Any] = {
        # A located session with no subagents/ directory is a real zero: the
        # transcript exists and the lane dispatched nothing.
        "available": True,
        # False when anything the lane had could not be read in full (a session,
        # a listing, a transcript, a line or a token field): the totals are then a
        # lower bound, and the flat `subagent_tokens` is None.
        "complete": not gaps,
        "agent_count": len(agents),
        "tokens": tokens,
        "total_tokens": sum(tokens.values()),
        "agents": sorted(agents, key=lambda a: -sum(a["tokens"].values())),
    }
    if gaps:
        result["reason"] = "; ".join(gaps)
    return result


# --- receipts --------------------------------------------------------------------


def lane_row(receipt_path: Path, projects_root: Path) -> dict[str, Any]:
    """One lane's row from its terminal receipt."""
    row: dict[str, Any] = {
        "scope": receipt_path.parent.name,
        "receipt": str(receipt_path),
    }
    receipt = _read_json(receipt_path)
    if not isinstance(receipt, dict):
        row["note"] = "receipt is unreadable or not a JSON object"
        row["result"] = {"available": False, "reason": "unreadable receipt"}
        row["subagents"] = {"available": False, "reason": "unreadable receipt"}
        return _with_flat_fields(row)
    request = receipt.get("request") if isinstance(receipt.get("request"), dict) else {}
    compute = request.get("compute") if isinstance(request.get("compute"), dict) else {}
    row.update(
        {
            "descriptor_id": receipt.get("descriptor_id"),
            "status": receipt.get("status"),
            "runtime": request.get("runtime"),
            "tier": compute.get("tier"),
            "model": compute.get("model"),
        }
    )
    terminal = receipt.get("terminal")
    if not isinstance(terminal, dict):
        reason = "receipt has no terminal record (lane still running or never finished)"
        row["result"] = {"available": False, "reason": reason}
        row["subagents"] = {"available": False, "reason": reason}
        return _with_flat_fields(row)
    row["finished_at"] = terminal.get("finished_at")
    row["lane_state"] = terminal.get("lane_state")
    row["result"] = result_usage(terminal)
    if row["runtime"] == "codex" and not row["result"]["available"]:
        row["result"]["reason"] = "codex's final-text transport carries no usage figures"

    session_ids: list[str] = []
    launch_id = _launch_session_id(terminal.get("final_message_path"))
    if launch_id:
        session_ids.append(launch_id)
    resumes = terminal.get("resumes")
    missing_ids = launch_id is None or (resumes is not None and not isinstance(resumes, list))
    for entry in resumes if isinstance(resumes, list) else []:
        sid = _canonical_session_id(entry.get("session_id")) if isinstance(entry, dict) else None
        if sid and sid not in session_ids:
            session_ids.append(sid)
        if sid is None:
            missing_ids = True
    row["session_ids"] = session_ids
    row["subagents"] = subagent_usage(projects_root, session_ids, missing_ids=missing_ids)
    return _with_flat_fields(row)


def _with_flat_fields(row: dict[str, Any]) -> dict[str, Any]:
    """Copy the headline figures to the top of the row for a budget or queue reader.

    `tokens` and `cost_usd` are the runtime's own figures (the result source);
    `subagent_tokens` is the transcript sum, kept separate for the reason the module
    docstring gives. Each is None when its source is unavailable, never 0, and also
    None when its sum is a lower bound: `tokens` or `cost_usd` when a round of the
    lane did not report that metric, `subagent_tokens` when the transcript sum is
    incomplete. Ranking, the text report and `--strict` all read these fields.
    """
    result, subagents = row["result"], row["subagents"]
    available = bool(result.get("available"))
    row["tokens"] = (
        result.get("total_tokens") if available and result.get("tokens_complete") else None
    )
    row["cost_usd"] = (
        result.get("total_cost_usd") if available and result.get("cost_complete") else None
    )
    row["subagent_tokens"] = (
        subagents.get("total_tokens")
        if subagents.get("available") and subagents.get("complete")
        else None
    )
    return row


def _receipts(sessions_dir: Path) -> tuple[list[Path], list[dict[str, str]]]:
    """Every lane's launch receipts, and each directory that could not be listed.

    The lane directories are listed one by one rather than through a wildcard,
    which skips a directory it cannot list without a word (#1536): the report
    would then look complete with that lane missing. A listing failure is kept
    as `{"path", "reason"}`, so an empty result is a scan that found nothing.
    """
    receipts: list[Path] = []
    unlisted: list[dict[str, str]] = []
    try:
        entries = [entry for entry in os.scandir(sessions_dir) if not entry.name.startswith(".")]
    except OSError as exc:
        return [], [{"path": str(sessions_dir), "reason": f"{type(exc).__name__}: {exc.strerror or exc}"}]
    lanes: list[str] = []
    for entry in entries:
        # One entry whose type cannot be read (a symlink loop, say) is that
        # entry's failure, not the sessions directory's: the other lanes list.
        try:
            if entry.is_dir():
                lanes.append(entry.path)
        except OSError as exc:
            unlisted.append({"path": entry.path, "reason": f"{type(exc).__name__}: {exc.strerror or exc}"})
    for lane in sorted(lanes):
        try:
            receipts.extend(
                Path(entry.path) for entry in os.scandir(lane)
                if fnmatch.fnmatchcase(entry.name, "launch-receipt-*.json")
            )
        except OSError as exc:
            unlisted.append({"path": lane, "reason": f"{type(exc).__name__}: {exc.strerror or exc}"})
    return sorted(receipts), sorted(unlisted, key=lambda item: item["path"])


def _rank_value(row: dict[str, Any], rank_by: str) -> float:
    # The flat fields, so an incomplete transcript sum ranks as unavailable
    # rather than as a total.
    if rank_by == "subagent-tokens":
        value = row["subagent_tokens"]
    elif rank_by == "cost":
        value = row["cost_usd"]
    else:
        value = row["tokens"]
    return float(value) if isinstance(value, (int, float)) else -1.0


def _has_usage(row: dict[str, Any]) -> bool:
    """A lane has usage when either source gave a complete figure.

    A transcript sum with an unreadable transcript or a missing session is a lower
    bound, not a measurement, so it does not count here (nor for `--strict`).
    """
    return (
        row["tokens"] is not None
        or row["cost_usd"] is not None
        or row["subagent_tokens"] is not None
    )


def build_report(
    sessions_dir: Path,
    projects_root: Path,
    *,
    since: dt.date | None = None,
    rank_by: str = "result-tokens",
) -> dict[str, Any]:
    receipts, unlisted = _receipts(sessions_dir)
    rows = [lane_row(path, projects_root) for path in receipts]
    if since is not None:
        floor = dt.datetime.combine(since, dt.time(), tzinfo=dt.timezone.utc)
        kept = []
        for row in rows:
            finished = _utc(row.get("finished_at"))
            # A lane with no finish instant cannot be placed in the window; it is
            # kept so the report shows it rather than silently shortening the list.
            if finished is None or finished >= floor:
                kept.append(row)
        rows = kept
    rows.sort(key=lambda r: (-_rank_value(r, rank_by), r["scope"]))
    return {
        "sessions_dir": str(sessions_dir),
        "projects_root": str(projects_root),
        "since": since.isoformat() if since else None,
        "rank_by": rank_by,
        "lanes": rows,
        "lanes_without_usage": [
            r["scope"]
            for r in rows
            if not _has_usage(r)
        ],
        # Directories the scan could not list: their lanes are missing from
        # `lanes`, so the report is incomplete and `--strict` fails.
        "unlisted_dirs": unlisted,
    }


# --- CLI -------------------------------------------------------------------------


def _default_sessions_dir(cwd: Path) -> Path | None:
    """`$DEVKIT_SESSIONS_DIR`, else the sibling `dev-model-sessions` of the primary
    checkout — the same default `dev_session.sh` resolves (`scripts/lib/repo_root.sh`).

    The primary comes from the shared `state_paths.repo_root.primary_worktree`, the
    resolver `pr_watch.py` uses, rather than a copy of it here. It runs Git without any
    inherited `GIT_*` variable, since one such as `GIT_DIR` would otherwise answer for
    another repository, and, as the shell does, it keeps the invoking checkout when the
    primary is bare or is not a checkout. `None` means `cwd` is in no checkout.
    """
    override = os.environ.get("DEVKIT_SESSIONS_DIR")
    if override:
        return Path(override).expanduser().resolve()
    checkout = walk_up_for_marker(cwd)
    if checkout is None:
        return None
    return primary_worktree(checkout).parent / "dev-model-sessions"


def _format_tokens(source: dict[str, Any]) -> str:
    total = source.get("total_tokens")
    if not source.get("available") or total is None:
        return "—"
    if source.get("complete", source.get("tokens_complete")) is False:
        return f">={total:,} part"
    return f"{total:,}"


def _format_cost(result: dict[str, Any]) -> str:
    cost = result.get("total_cost_usd")
    if not result.get("available") or not isinstance(cost, (int, float)):
        return "—"
    if result.get("cost_complete") is False:
        return f">={cost:.4f}"
    return f"{cost:.4f}"


def render_text(report: dict[str, Any]) -> str:
    lines = [
        f"lane usage — {report['sessions_dir']} (ranked by {report['rank_by']})",
        "result tokens are the runtime's own report; subagent tokens are summed from "
        "transcripts and may overlap them, so the columns are never added",
        "",
        f"{'scope':<28} {'status':<10} {'model':<10} {'result tok':>14} {'cost usd':>9} "
        f"{'subagent tok':>14}",
    ]
    for row in report["lanes"]:
        lines.append(
            f"{row['scope'][:28]:<28} {str(row.get('status'))[:10]:<10} "
            f"{str(row.get('model'))[:10]:<10} {_format_tokens(row['result']):>14} "
            f"{_format_cost(row['result']):>9} "
            f"{_format_tokens(row['subagents']):>14}"
        )
    if not report["lanes"]:
        lines.append(
            "(no launch receipts found)" if not report["unlisted_dirs"]
            else "(no launch receipts found in the directories that could be listed)"
        )
    if report["unlisted_dirs"]:
        lines.append("")
        lines.append("incomplete: these directories could not be listed, so their lanes are missing:")
        lines.extend(f"  {item['path']}: {item['reason']}" for item in report["unlisted_dirs"])
    if report["lanes_without_usage"]:
        lines.append("")
        lines.append(
            "no usage recorded from either source: "
            + ", ".join(report["lanes_without_usage"])
        )
    notes = []
    for row in report["lanes"]:
        for source in ("result", "subagents"):
            reason = row[source].get("reason")
            if reason:
                notes.append(f"  {row['scope']} {source}: {reason}")
    if notes:
        lines.append("")
        lines.append("gaps:")
        lines.extend(notes)
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--sessions-dir", help="lane sessions directory (default: dev_session.sh's)")
    parser.add_argument(
        "--projects-root",
        default=os.environ.get("CLAUDE_PROJECTS_DIR") or str(Path.home() / ".claude" / "projects"),
        help="root holding Claude Code's per-project transcript directories",
    )
    parser.add_argument("--since", help="only lanes that finished on or after this ISO date")
    parser.add_argument("--rank-by", choices=RANK_KEYS, default="result-tokens")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument(
        "--strict", action="store_true",
        help="exit 1 when no lane had usage from either source, or a directory could not be listed",
    )
    args = parser.parse_args(argv)

    since = None
    if args.since:
        try:
            since = dt.date.fromisoformat(args.since)
        except ValueError:
            print(f"error: --since is not an ISO date: {args.since!r}", file=sys.stderr)
            return 2

    if args.sessions_dir:
        sessions_dir = Path(args.sessions_dir).expanduser().resolve()
    else:
        found = _default_sessions_dir(Path.cwd())
        if found is None:
            print(
                "error: cannot resolve the sessions directory; pass --sessions-dir "
                "or set DEVKIT_SESSIONS_DIR",
                file=sys.stderr,
            )
            return 2
        sessions_dir = found

    if not sessions_dir.is_dir():
        print(f"error: sessions directory not found: {sessions_dir}", file=sys.stderr)
        return 2

    report = build_report(
        sessions_dir,
        Path(args.projects_root).expanduser(),
        since=since,
        rank_by=args.rank_by,
    )
    if args.json:
        json.dump(report, sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(render_text(report))
    any_usage = any(_has_usage(r) for r in report["lanes"])
    return 1 if args.strict and (not any_usage or report["unlisted_dirs"]) else 0


if __name__ == "__main__":
    sys.exit(main())
