from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _repo_layout import engine_dir  # noqa: E402

ENGINE_DIR = engine_dir(Path(__file__))
sys.path.insert(0, str(ENGINE_DIR / "lib"))

from triage.finalize import _entry_lead, _issue_link, _record_lines, render_sweep  # noqa: E402
from triage.inbox import (  # noqa: E402
    append_archive_sections,
    exact_sweep,
    normalize_seams,
    parse,
    take_migration_markers,
)
from triage.model import TriageError  # noqa: E402


def test_mixed_section_keeps_historically_annotated_and_open_entries() -> None:
    raw = b"# Log\n\n## 2026-01-02\n\n- **Already done.** details\n  **Filed 2026-01-02 as #1.**\n\n- **Still active.** parked.\n"
    candidates = parse(raw)
    assert [candidate.raw for candidate in candidates] == [
        b"- **Already done.** details\n  **Filed 2026-01-02 as #1.**\n\n",
        b"- **Still active.** parked.\n",
    ]


@pytest.mark.parametrize(
    "annotation",
    [
        b"**Filed 2026-01-02\n  as [#1](https://example.test/1), on approval.**",
        b"**Routed\n  2026-01-02 to\n  [#1](https://example.test/1) as an occurrence.**",
        b"**Reconciled 2026-01-02 under #1:** the prior filing accounts for it.",
    ],
)
@pytest.mark.parametrize("placement", [b"  {annotation}\n", b"Details complete.   {annotation}\n"])
def test_dated_accounting_annotations_remain_visible_across_hard_wrapping(
    annotation: bytes, placement: bytes
) -> None:
    raw = b"# Log\n\n## 2026-01-02\n\n- **Already done.** body\n" + placement.replace(
        b"{annotation}", annotation
    )
    assert [candidate.raw for candidate in parse(raw)] == [raw[raw.index(b"- **Already done."):]]


@pytest.mark.parametrize(
    "entry",
    [
        b"- **Parser bug.** The prior entry was handled. **Filed 2026-01-02 as #1** was its annotation, not ours.\n",
        b"- **Title.** Some text ends here. **Filed 2026-01-01 as** duplicate, but actually still open.\n",
        b"- **Parser bug.** We fixed it. **Filed 2026-01-02 as #1, on the operator go-ahead.**\n",
        b"- **Parser bug.** The phrase **Filed 2026-01-02 as #1** is discussed, not asserted.\n",
    ],
)
def test_submitted_accounting_regressions_remain_candidates(entry: bytes) -> None:
    other = b"- **Unrelated open entry.** Still needs triage.\n"
    raw = b"# Log\n\n## 2026-01-02\n\n" + entry + other
    assert [candidate.raw for candidate in parse(raw)] == [entry, other]


def test_accounting_words_inside_an_entry_are_not_substring_authority() -> None:
    raw = b'# Log\n\n## 2026-01-02\n\n- **Parser bug.** The quoted example says "**Filed someday**" but no filing happened.\n'
    assert len(parse(raw)) == 1


@pytest.mark.parametrize(
    "mention",
    [
        b'The quoted example says "**Filed 2026-01-02 as #1.**" but no filing happened.',
        b"The inline code says `Example. **Filed 2026-01-02 as #1.**` but records nothing.",
        b"The phrase **Reconciled 2026-01-02 under #1:** is discussed, not asserted.",
        b"The words Filed, Routed, and Reconciled are ordinary narrative.",
    ],
)
def test_accounting_words_and_inline_literals_are_not_annotation_authority(mention: bytes) -> None:
    raw = b"# Log\n\n## 2026-01-02\n\n- **Parser bug.** " + mention + b"\n"
    assert len(parse(raw)) == 1


def test_wrapped_inline_code_annotation_example_remains_active() -> None:
    raw = b'''# Log

## 2026-01-02

- **Parser bug.** The code says `Example.
  **Filed 2026-01-02 as #1.**` but records nothing.
'''
    assert len(parse(raw)) == 1


def test_inline_code_requires_equal_delimiters_and_ends_before_real_annotation() -> None:
    raw = b'''# Log

## 2026-01-02

- **Literal only.** The code says `prefix `` Example. **Filed 2026-01-02 as #1.**`.
- **Already done.** The code says `prefix `` Example. **Filed 2026-01-02 as #1.**`.
  Complete. **Routed 2026-01-02 to #1.**
'''
    candidates = parse(raw)
    assert [candidate.raw for candidate in candidates] == [
        b"- **Literal only.** The code says `prefix `` Example. **Filed 2026-01-02 as #1.**`.\n",
        b"- **Already done.** The code says `prefix `` Example. **Filed 2026-01-02 as #1.**`.\n  Complete. **Routed 2026-01-02 to #1.**\n",
    ]


def test_unclosed_inline_code_does_not_mask_the_next_entry() -> None:
    raw = b'''# Log

## 2026-01-02

- **First.** An unmatched `code span stays literal.
- **Second.** Its own `code` remains inside this active entry.
'''
    assert [candidate.raw for candidate in parse(raw)] == [
        b"- **First.** An unmatched `code span stays literal.\n",
        b"- **Second.** Its own `code` remains inside this active entry.\n",
    ]


def test_graduation_marker_section_remains_excluded() -> None:
    raw = (
        b"# Log\n\n"
        b"## 2026-01-01 \xe2\x80\x94 Backlog migrated by triage session retained\n\n"
        b"- **Graduated.** archive record.\n"
        b"## 2026-01-02\n\n"
        b"- **Inbox.** review me.\n"
    )
    assert [candidate.raw for candidate in parse(raw)] == [b"- **Inbox.** review me.\n"]


def test_duplicate_active_source_blocks_remain_refused() -> None:
    raw = (
        b"# Log\n\n## 2026-01-02\n\n"
        b"- **Repeated.** same bytes.\n"
        b"- **Repeated.** same bytes.\n"
    )
    with pytest.raises(TriageError, match="duplicate active source block"):
        parse(raw)


def test_exact_sweep_uses_parsed_boundaries_and_preserves_same_date_addition() -> None:
    frozen_raw = b"# Log\n\n## 2026-01-02\n\n- **First.** body\n"
    frozen = parse(frozen_raw)
    current = b"# Log\n\n## 2026-01-02\n\n- **First.** body\n- **New.** later\n"
    active, archive = exact_sweep(current, frozen, {"TRI-01"})
    assert b"- **New.** later" in active
    assert b"- **First.** body" not in active
    assert archive == b"## 2026-01-02\n\n- **First.** body\n"


def test_matching_excerpt_inside_changed_block_is_not_a_sweep_match() -> None:
    frozen = parse(b"# Log\n\n## 2026-01-02\n\n- **First.** body\n")
    current = b"# Log\n\n## 2026-01-02\n\n- **Changed.** quote follows:\n  - **First.** body\n"
    with pytest.raises(TriageError, match="changed or is ambiguous"):
        exact_sweep(current, frozen, {"TRI-01"})


def test_fenced_headings_entries_and_accounting_markers_are_literal_examples() -> None:
    raw = b'''# Log

```markdown
## 2026-01-01

- **Quoted fake.** not active
```

## 2026-01-02

- **Real entry.** body

  ~~~~markdown
  - **Nested quoted entry.** example
  **Filed:** example only
  ~~~~
'''
    candidates = parse(raw)
    assert [candidate.title for candidate in candidates] == ["2026-01-02"]
    assert len(candidates) == 1
    assert b"Nested quoted entry" in candidates[0].raw


def test_exact_sweep_preserves_fenced_examples_without_splitting_them_into_archive() -> None:
    raw = b'''# Log

```markdown
## 2026-01-01
- **Quoted fake.** not active
```

## 2026-01-02

- **Real entry.** body
'''
    candidates = parse(raw)
    active, archive = exact_sweep(raw, candidates, {"TRI-01"})
    assert b"Quoted fake" in active
    assert b"Quoted fake" not in archive
    assert archive == b"## 2026-01-02\n\n- **Real entry.** body\n"


def test_render_sweep_places_migration_marker_before_first_real_section() -> None:
    raw = b'''# Log

```markdown
## quoted heading
```

## 2026-01-02

- **Real entry.** body
'''
    candidates = parse(raw)
    marker = "## 2026-01-02 — migrated\n\n".encode()
    active, archive = render_sweep(
        raw,
        b"# Archive\n",
        candidates,
        {
            "operations": [],
            "decisions": [{"candidate_id": "TRI-01", "decision": "archive"}],
        },
        marker,
    )
    assert active.index(b"```markdown") < active.index(marker)
    assert active.index(b"```\n") < active.index(marker)
    assert b"quoted heading" in active
    assert b"quoted heading" not in archive


def test_graduation_marker_section_is_never_removed_as_empty_even_at_eof() -> None:
    """#806: the empty-section removal used to delete a bare marker heading —
    exactly the shape a prior sweep's own marker takes — because it has no
    entries of its own. It must reuse `parse`'s own recognizer, not a second
    one, and must not touch it even when it is the file's last section."""
    raw = (
        b"# Log\n\n"
        b"## 2026-01-01 \xe2\x80\x94 Backlog migrated by triage session retained\n\n"
        b"## 2026-01-02\n\n"
        b"- **Only entry.** gets swept\n"
    )
    candidates = parse(raw)
    assert len(candidates) == 1
    active, archive = exact_sweep(raw, candidates, {candidates[0].candidate_id})
    assert b"Backlog migrated by triage session retained" in active
    assert not active.endswith(b"\n\n"), "emptied trailing section left a blank line at EOF"
    assert active == (
        b"# Log\n\n## 2026-01-01 \xe2\x80\x94 Backlog migrated by triage session retained\n"
    )


def test_exact_sweep_trims_the_separating_blank_line_when_the_last_section_empties() -> None:
    """#806: removing an empty dated section deleted from its `## ` heading to
    the next section or EOF, but never the blank line that separated it from
    whatever precedes it — which is harmless mid-file (a single blank line
    still separates the surviving neighbours) but becomes a trailing blank
    line when the emptied section was the file's last."""
    raw = (
        b"# Log\n\n## 2026-09-20\n\n- **Kept.** still open\n\n"
        b"## 2026-09-10\n\n- **Sole entry.** gets swept\n"
    )
    candidates = parse(raw)
    sole = next(candidate for candidate in candidates if b"Sole entry" in candidate.raw)
    active, archive = exact_sweep(raw, candidates, {sole.candidate_id})
    assert active == b"# Log\n\n## 2026-09-20\n\n- **Kept.** still open\n"
    assert archive == b"## 2026-09-10\n\n- **Sole entry.** gets swept\n"


def _render_sweep_state(*, filed: list[tuple[str, str]] | None = None, archived: list[str] | None = None, approval: tuple[str, str] | None = None, engine_mode: str | None = "engine-backed") -> dict:
    operations = []
    decisions = []
    for candidate_id, identifier in filed or []:
        operations.append({
            "candidate_id": candidate_id,
            "decision": "file",
            "status": "verified",
            "returned_identifier": identifier,
            "destination": {
                "backend": "github-issues",
                "host": "github.com",
                "repository": "topij/agentic-dev-kit",
                "project": "topij/agentic-dev-kit",
            },
        })
        decisions.append({"candidate_id": candidate_id, "decision": "file"})
    for candidate_id in archived or []:
        decisions.append({"candidate_id": candidate_id, "decision": "archive"})
    state: dict = {"operations": operations, "decisions": decisions}
    if engine_mode is not None:
        state["engine_mode"] = engine_mode
    if approval is not None:
        command, approver = approval
        state["approval"] = {"approver_identity": approver, "source_read_back": {"text": command}}
    return state


def test_render_sweep_writes_a_record_block_under_the_marker() -> None:
    raw = b"# Log\n\n## 2026-09-20\n\n- **Filed one.** body\n\n- **Archived one.** body\n"
    candidates = parse(raw)
    filed_id, archived_id = candidates[0].candidate_id, candidates[1].candidate_id
    state = _render_sweep_state(
        filed=[(filed_id, "793")],
        archived=[archived_id],
        approval=(f"approve {filed_id}", "topi"),
    )
    marker = "## 2026-09-26 — Backlog migrated by triage session abc123\n\n".encode()
    active, archive = render_sweep(raw, b"# Archive\n", candidates, state, marker)
    assert b"Engine mode: `engine-backed`." in active
    assert f"Filed [#793](https://github.com/topij/agentic-dev-kit/issues/793) from {filed_id}, the `2026-09-20` entry `Filed one.`.".encode() in active
    assert f"Archived without filing: {archived_id}, the `2026-09-20` entry `Archived one.`.".encode() in active
    assert f"Approval command: `approve {filed_id}`. Approver: `topi`.".encode() in active
    # Marker was inserted at absolute EOF (the sole section emptied and was
    # removed), so the record's own trailing blank line must not survive either.
    assert not active.endswith(b"\n\n")


def test_render_sweep_record_orders_candidates_numerically_not_lexically() -> None:
    state = _render_sweep_state(filed=[("TRI-10", "910"), ("TRI-2", "902")], archived=["TRI-10", "TRI-2"])
    # Lexical order would put TRI-10 before TRI-2.
    lines = _record_lines(state)
    assert "Filed: [#902](https://github.com/topij/agentic-dev-kit/issues/902), [#910](https://github.com/topij/agentic-dev-kit/issues/910)." in lines
    assert "Archived without filing: TRI-2, TRI-10." in lines


def test_record_shows_each_command_of_a_multi_command_approval_as_its_own_span() -> None:
    # #820: one reply may carry several commands, one per line.
    state = _render_sweep_state(filed=[("TRI-01", "900")], archived=["TRI-02"], approval=("approve TRI-01\narchive TRI-02", "topi"))
    lines = _record_lines(state)
    assert "Approval commands: `approve TRI-01`, `archive TRI-02`. Approver: `topi`." in lines
    assert not any("\n" in line or "escaped" in line for line in lines)


def test_record_keeps_a_multi_line_modify_as_one_escaped_literal() -> None:
    # A modify body may span lines; its body lines must not read as commands.
    command = "modify TRI-01: First line.\napprove the change once reviewed"
    lines = _record_lines(_render_sweep_state(approval=(command, "topi")))
    assert f"Approval command: `{command!r}` (escaped Python string literal). Approver: `topi`." in lines
    assert not any(line.startswith("Approval commands:") for line in lines)


@pytest.mark.parametrize(
    ("destination", "identifier"),
    [
        ({"backend": "github-issues", "host": "github.com", "repository": "topij/agentic-dev-kit"}, "DROP TABLE #1"),
        ({"backend": "github-issues", "host": "github.com", "repository": "topij/agentic-dev-kit"}, "0793"),
        ({"backend": "github-issues", "host": "github.com", "repository": "topij/agentic-dev-kit"}, "793\n## Injected"),
        ({"backend": "github-issues", "host": "evil.example/x", "repository": "topij/agentic-dev-kit"}, "793"),
        ({"backend": "github-issues", "host": "github.com", "repository": "a/b)[x](y"}, "793"),
        ({"backend": "linear", "host": "github.com", "repository": "topij/agentic-dev-kit"}, "793"),
        (None, "793"),
    ],
)
def test_issue_link_falls_back_to_an_inline_literal_for_any_unverified_shape(destination, identifier) -> None:
    rendered = _issue_link(destination, identifier)
    assert "](" not in rendered
    assert rendered.startswith("`")
    assert "\n" not in rendered


def test_render_sweep_record_block_omits_lines_it_has_no_data_for() -> None:
    raw = b"# Log\n\n## 2026-09-20\n\n- **Archived one.** body\n"
    candidates = parse(raw)
    state = _render_sweep_state(archived=[candidates[0].candidate_id], engine_mode=None)
    marker = "## 2026-09-26 — Backlog migrated by triage session abc123\n\n".encode()
    active, _archive = render_sweep(raw, b"# Archive\n", candidates, state, marker)
    assert b"Engine mode:" not in active
    assert b"Filed:" not in active
    assert b"Archived without filing:" in active
    assert b"Approval command:" not in active


def test_render_sweep_second_sweep_same_day_moves_the_first_markers_record_to_the_archive() -> None:
    """#806's own reproduction, under #187: a second engine-backed sweep the same day
    must not delete the first sweep's marker or its record. It moves them, byte for
    byte, to the archive, and keeps only its own marker in the inbox."""
    raw = (
        b"# Log\n\n## 2026-09-20\n\n- **First.** body\n\n"
        b"## 2026-09-10\n\n- **Older.** still open\n"
    )
    candidates_a = parse(raw)
    state_a = _render_sweep_state(archived=[candidates_a[0].candidate_id], approval=("archive TRI-01", "topi"))
    marker_a = "## 2026-09-26 — Backlog migrated by triage session AAA\n\n".encode()
    active_a, archive_a = render_sweep(raw, b"# Archive\n", candidates_a, state_a, marker_a)
    section_a = active_a[active_a.index(marker_a):active_a.index(b"## 2026-09-10")]

    candidates_b = parse(active_a)
    assert len(candidates_b) == 1  # only "Older." remains, freshly numbered TRI-01
    state_b = _render_sweep_state(
        filed=[(candidates_b[0].candidate_id, "900")],
        approval=(f"approve {candidates_b[0].candidate_id}", "topi"),
    )
    marker_b = "## 2026-09-26 — Backlog migrated by triage session BBB\n\n".encode()
    active_b, archive_b = render_sweep(active_a, archive_a, candidates_b, state_b, marker_b)

    assert b"session AAA" not in active_b
    assert b"session BBB" in active_b
    assert b"Filed [#900](https://github.com/topij/agentic-dev-kit/issues/900) from TRI-01, the `2026-09-10` entry `Older.`." in active_b
    assert b"Archived without filing: TRI-01, the `2026-09-20` entry `First.`." in section_a
    assert archive_b == (
        archive_a + b"\n" + section_a.rstrip(b"\n") + b"\n"
        + b"\n## 2026-09-10\n\n- **Older.** still open\n"
    )


def test_render_sweep_moves_every_earlier_marker_and_keeps_parked_entries_in_place() -> None:
    """#187's acceptance: against an inbox holding several engine-written markers,
    a hand-written one and parked entries between them, the sweep moves every earlier
    marker section to the archive in file order and keeps only its own marker. Parked
    sections keep their place, and a marker heading inside a code fence is text."""
    engine_1 = "## 2026-09-27 — Backlog migrated by triage session one\n\nEngine mode: `engine-backed`.\n\nFiled [#1](https://github.com/o/r/issues/1) from TRI-01.\n".encode()
    engine_2 = "## 2026-09-26 — Backlog migrated by triage session two\n\nEngine mode: `engine-backed`.\n\nArchived without filing: TRI-02.\n".encode()
    engine_3 = "## 2026-09-25 — Backlog migrated by triage session three\n\nEngine mode: `engine-backed`.\n".encode()
    hand = "## 2026-09-06 — Backlog migrated to GitHub Issues (#693)\n\nA hand-written record.\n".encode()
    parked_1 = b"## 2026-09-11\n\n- **Parked one.** stays\n"
    parked_2 = b"## 2026-08-27\n\n- **Parked two.** stays\n\n```markdown\n## 2026-01-01 \xe2\x80\x94 Backlog migrated quoted\n```\n"
    raw = (
        b"# Log\n\nIntro.\n\n## 2026-09-28\n\n- **Swept.** body\n\n"
        + engine_1 + b"\n" + engine_2 + b"\n" + engine_3 + b"\n"
        + parked_1 + b"\n" + hand + b"\n" + parked_2
    )
    candidates = parse(raw)
    assert [candidate.title for candidate in candidates] == ["2026-09-28", "2026-09-11", "2026-08-27"]
    swept = candidates[0].candidate_id
    state = _render_sweep_state(archived=[swept], approval=(f"archive {swept}", "topi"))
    marker = "## 2026-09-28 — Backlog migrated by triage session new\n\n".encode()
    active, archive = render_sweep(raw, b"# Archive\n", candidates, state, marker)

    record = f"Engine mode: `engine-backed`.\n\nArchived without filing: {swept}, the `2026-09-28` entry `Swept.`.\n\nApproval command: `archive {swept}`. Approver: `topi`.\n".encode()
    assert active == b"# Log\n\nIntro.\n\n" + marker + record + b"\n" + parked_1 + b"\n" + parked_2
    assert archive == (
        b"# Archive\n\n" + engine_1 + b"\n" + engine_2 + b"\n" + engine_3 + b"\n" + hand
        + b"\n## 2026-09-28\n\n- **Swept.** body\n"
    )
    assert [candidate.raw for candidate in parse(active)] == [candidate.raw for candidate in candidates[1:]]


def test_marker_titled_section_holding_an_entry_is_not_moved() -> None:
    """A dated entry whose heading only mentions the marker phrase carries an entry
    line, which no marker record does; moving it would archive it unannotated."""
    lookalike = "## 2026-09-15 — Backlog migrated leaves too many markers\n\n- **Marker growth.** each sweep leaves a record\n".encode()
    marker = "## 2026-09-14 — Backlog migrated by triage session old\n\nEngine mode: `engine-backed`.\n".encode()
    active, taken = take_migration_markers(b"# Log\n\n" + lookalike + b"\n" + marker)
    assert active == b"# Log\n\n" + lookalike
    assert taken == [marker]


@pytest.mark.parametrize(
    ("archive", "expected"),
    [
        (b"", b"## A\n"),
        (b"# Archive\n", b"# Archive\n\n## A\n"),
        (b"# Archive\n\n", b"# Archive\n\n## A\n"),
        (b"# Archive", b"# Archive\n\n## A\n"),
    ],
)
def test_append_archive_sections_leaves_exactly_one_blank_line_before_each(archive: bytes, expected: bytes) -> None:
    assert append_archive_sections(archive, [b"## A\n"]) == expected
    assert append_archive_sections(archive, [b"## A\n", b"## B\n"]) == expected + b"\n## B\n"


def test_render_sweep_pre_187_keeps_earlier_markers_in_the_inbox() -> None:
    """`rendering="pre-187"` is the renderer before #187, kept so a sweep it committed
    still validates: the earlier marker stays, below the new one."""
    earlier = "## 2026-09-20 — Backlog migrated by triage session older\n\nEngine mode: `engine-backed`.\n".encode()
    raw = b"# Log\n\n## 2026-09-26\n\n- **Swept.** body\n\n" + earlier
    candidates = parse(raw)
    state = _render_sweep_state(archived=[candidates[0].candidate_id], engine_mode=None)
    marker = "## 2026-09-26 — Backlog migrated by triage session new\n\n".encode()
    active, archive = render_sweep(raw, b"# Archive\n", candidates, state, marker, rendering="pre-187")
    assert active == b"# Log\n\n" + marker + b"Archived without filing: TRI-01, the `2026-09-26` entry `Swept.`.\n\n" + earlier
    assert archive == b"# Archive\n\n## 2026-09-26\n\n- **Swept.** body\n"
    current_active, current_archive = render_sweep(raw, b"# Archive\n", candidates, state, marker)
    assert earlier not in current_active and earlier in current_archive


def test_render_sweep_carries_an_emptied_sections_intro_to_the_archive() -> None:
    """#1018: a sweep that removed every entry of a dated section left its heading and
    intro paragraph in the inbox with nothing to introduce, and the archive without
    it. The intro now goes to the archive under the same heading, ahead of the
    entries; a section that keeps an entry keeps its intro. `pre-1018` is the old
    rendering, kept so a sweep it committed still validates."""
    raw = (
        b"# Log\n\n## 2026-10-03\n\nParked rather than filed: the intro.\n\n"
        b"- **One.** body\n\n- **Two.** body\n\n"
        b"## 2026-10-01\n\nKept intro.\n\n- **Three.** body\n\n- **Four.** stays\n"
    )
    candidates = parse(raw)
    state = _render_sweep_state(archived=["TRI-01", "TRI-02", "TRI-03"])
    active, archive = render_sweep(raw, b"# Archive\n", candidates, state, b"")
    assert active == b"# Log\n\n## 2026-10-01\n\nKept intro.\n\n- **Four.** stays\n"
    assert archive == (
        b"# Archive\n\n## 2026-10-03\n\nParked rather than filed: the intro.\n\n"
        b"- **One.** body\n\n- **Two.** body\n\n"
        b"## 2026-10-01\n\n- **Three.** body\n"
    )
    old_active, old_archive = render_sweep(raw, b"# Archive\n", candidates, state, b"", rendering="pre-1018")
    assert old_active == b"# Log\n\n## 2026-10-03\n\nParked rather than filed: the intro.\n\n## 2026-10-01\n\nKept intro.\n\n- **Four.** stays\n"
    assert b"Parked rather than filed" not in old_archive


def test_render_sweep_puts_a_carried_intro_under_an_existing_archive_heading() -> None:
    """A date the archive already has keeps one heading; the carried intro goes
    directly under it, ahead of the entries archived there earlier."""
    raw = b"# Log\n\n## 2026-10-03\n\nThe intro.\n\n- **One.** body\n"
    candidates = parse(raw)
    state = _render_sweep_state(archived=["TRI-01"])
    prior = b"# Archive\n\n## 2026-10-03\n\n- **Earlier.** archived\n\n## 2026-10-04\n\n- **Later.** x\n"
    active, archive = render_sweep(raw, prior, candidates, state, b"")
    assert active == b"# Log\n"
    assert archive == (
        b"# Archive\n\n## 2026-10-03\n\nThe intro.\n\n- **Earlier.** archived\n\n- **One.** body\n\n"
        b"## 2026-10-04\n\n- **Later.** x\n"
    )


def test_render_sweep_adds_a_blank_line_before_the_appended_archive_heading() -> None:
    raw = b"# Log\n\n## 2026-09-20\n\n- **Archived one.** body\n"
    candidates = parse(raw)
    state = _render_sweep_state(archived=[candidates[0].candidate_id], approval=("archive TRI-01", "topi"))
    marker = "## 2026-09-26 — Backlog migrated by triage session abc123\n\n".encode()
    _active, archive = render_sweep(raw, b"# Archive\n\nprior content\n", candidates, state, marker)
    assert archive == b"# Archive\n\nprior content\n\n## 2026-09-20\n\n- **Archived one.** body\n"


def _passes_whitespace_hooks(raw: bytes) -> bool:
    """What `end-of-file-fixer` and `trailing-whitespace` would leave unchanged."""
    lines = raw.split(b"\n")
    return raw.endswith(b"\n") and not raw.endswith(b"\n\n") and all(line == line.rstrip() for line in lines)


def _headings_without_a_blank_line(raw: bytes) -> list[bytes]:
    lines = raw.split(b"\n")
    return [line for index, line in enumerate(lines) if index and line.startswith(b"## ") and lines[index - 1] != b""]


def test_render_sweep_keeps_one_final_newline_when_the_swept_last_entry_leaves_an_earlier_one() -> None:
    """#1474: sweeping the file's last entry while its section keeps an earlier one
    left that entry's separating blank line at EOF, which `end-of-file-fixer`
    rejects. `pre-1474` is the old rendering, kept so a sweep it committed still
    validates."""
    raw = b"# Log\n\n## 2026-11-12\n\n- **Kept.** stays\n\n- **Swept.** goes\n"
    candidates = parse(raw)
    state = _render_sweep_state(archived=["TRI-02"])
    active, archive = render_sweep(raw, b"# Archive\n", candidates, state, b"")
    assert active == b"# Log\n\n## 2026-11-12\n\n- **Kept.** stays\n"
    assert _passes_whitespace_hooks(active) and _passes_whitespace_hooks(archive)
    old_active, old_archive = render_sweep(raw, b"# Archive\n", candidates, state, b"", rendering="pre-1474")
    assert old_active == b"# Log\n\n## 2026-11-12\n\n- **Kept.** stays\n\n"
    assert old_archive == archive


def test_render_sweep_keeps_the_blank_line_before_a_heading_after_a_partly_swept_section() -> None:
    """#1396: when a section's entries are contiguous and the sweep removes the last
    one, the removed block carried the only blank line before the next heading. The
    next heading now keeps exactly one blank line above it, with a marker record or
    without one."""
    raw = (
        b"# Log\n\n## 2026-11-12\n\n- **Kept.** stays\n- **Swept.** goes\n\n"
        b"## 2026-11-10\n\n- **Older.** stays\n"
    )
    candidates = parse(raw)
    state = _render_sweep_state(archived=["TRI-02"], approval=("archive TRI-02", "topi"))
    active, _archive = render_sweep(raw, b"# Archive\n", candidates, state, b"")
    assert active == b"# Log\n\n## 2026-11-12\n\n- **Kept.** stays\n\n## 2026-11-10\n\n- **Older.** stays\n"
    marker = "## 2026-11-23 — Backlog migrated by triage session abc123\n\n".encode()
    marked, _archive = render_sweep(raw, b"# Archive\n", candidates, state, marker)
    assert _headings_without_a_blank_line(marked) == [] and _passes_whitespace_hooks(marked)
    old_active, _old_archive = render_sweep(raw, b"# Archive\n", candidates, state, b"", rendering="pre-1474")
    assert b"- **Kept.** stays\n## 2026-11-10" in old_active


def test_render_sweep_seam_normalization_leaves_headings_inside_code_alone() -> None:
    """A `## ` line inside a fenced block is not a heading, so its spacing is the
    entry's own text and the normalization does not touch it."""
    raw = (
        b"# Log\n\n## 2026-11-12\n\n- **Kept.** an example:\n\n  ```\n  x\n## not a heading\n  ```\n"
        b"- **Swept.** goes\n"
    )
    candidates = parse(raw)
    assert [candidate.candidate_id for candidate in candidates] == ["TRI-01", "TRI-02"]
    state = _render_sweep_state(archived=["TRI-02"])
    active, _archive = render_sweep(raw, b"# Archive\n", candidates, state, b"")
    assert active == b"# Log\n\n## 2026-11-12\n\n- **Kept.** an example:\n\n  ```\n  x\n## not a heading\n  ```\n"


def test_render_sweep_seam_normalization_keeps_a_crlf_inbox_crlf() -> None:
    """A CRLF inbox keeps CRLF at every seam it closes, and its EOF loses the blank
    line as an LF inbox does (#1504's review F1)."""
    raw = (
        b"# Log\r\n\r\n## 2026-11-12\r\n\r\n- **Kept.** stays\r\n- **Swept.** goes\r\n\r\n"
        b"## 2026-11-10\r\n\r\n- **Older.** stays\r\n\r\n- **Last.** goes\r\n"
    )
    candidates = parse(raw)
    state = _render_sweep_state(archived=["TRI-02", "TRI-04"])
    active, _archive = render_sweep(raw, b"# Archive\n", candidates, state, b"")
    assert active == (
        b"# Log\r\n\r\n## 2026-11-12\r\n\r\n- **Kept.** stays\r\n\r\n"
        b"## 2026-11-10\r\n\r\n- **Older.** stays\r\n"
    )


@pytest.mark.parametrize("separator", [b" \n", b"\t\n\n", b"\n \n"])
def test_normalize_seams_counts_a_whitespace_only_line_as_blank(separator: bytes) -> None:
    """A whitespace-only separator line already separates the heading; it is one
    blank line, not a reason to add another."""
    assert normalize_seams(b"# L\n\n## A\n- x\n" + separator + b"## B\n") == b"# L\n\n## A\n- x\n\n## B\n"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"# L\n\n## A\n- x", b"# L\n\n## A\n- x\n"),
        (b"# L\r\n\r\n## A\r\n- x", b"# L\r\n\r\n## A\r\n- x\r\n"),
        (b"# L\n\n## A\n- x\n## B", b"# L\n\n## A\n- x\n\n## B\n"),
        (b"# L\r\n\r\n## A\r\n- x\r\n## B", b"# L\r\n\r\n## A\r\n- x\r\n\r\n## B\r\n"),
    ],
    ids=["lf-content", "crlf-content", "lf-heading", "crlf-heading"],
)
def test_normalize_seams_ends_a_file_without_a_final_newline_in_one_pass(raw: bytes, expected: bytes) -> None:
    """A last line with no ending gets the ending of the line above it, and a last
    line that is a heading also gets its blank line in the same pass (#1504
    review round 2, F1 and F2)."""
    assert normalize_seams(raw) == expected
    assert normalize_seams(expected) == expected


def test_normalize_seams_closes_every_seam_in_one_pass() -> None:
    """Several headings missing their blank line in one inbox: each gets exactly
    one, and no other line moves."""
    raw = b"# L\n\n## A\n- x\n## B\n- y\n\n\n## C\n- z\n\n"
    assert normalize_seams(raw) == b"# L\n\n## A\n- x\n\n## B\n- y\n\n## C\n- z\n"


def test_render_sweep_pre_1474_keeps_every_other_current_behaviour() -> None:
    """`pre-1474` differs from `current` only in the seams: it still carries an
    emptied section's intro to the archive and moves earlier markers out of the inbox."""
    raw = (
        "# Log\n\n## 2026-10-04 — Backlog migrated by triage session older\n\nEngine mode: `engine-backed`.\n\n"
        "## 2026-10-03\n\nThe intro.\n\n- **One.** body\n\n"
        "## 2026-10-01\n\n- **Kept.** stays\n"
    ).encode()
    candidates = parse(raw)
    state = _render_sweep_state(archived=["TRI-01"])
    current = render_sweep(raw, b"# Archive\n", candidates, state, b"")
    old = render_sweep(raw, b"# Archive\n", candidates, state, b"", rendering="pre-1474")
    assert old == current
    assert b"The intro." in old[1] and b"Backlog migrated by triage session older" in old[1]
    assert b"Backlog migrated" not in old[0]


def test_render_sweep_legacy_reproduces_the_pre_812_bytes() -> None:
    """`rendering="pre-812"` exists so a sweep an engine before #812 committed still
    validates. These bytes are what that engine rendered for this input: the older
    bare marker deleted as empty, the new marker bare, and no blank line before the
    appended archive heading."""
    raw = (
        "# Log\n\n## 2026-09-20 — Backlog migrated by triage session older\n\n"
        "## 2026-09-10\n\n- **Swept.** body\n"
    ).encode()
    candidates = parse(raw)
    state = _render_sweep_state(archived=[candidates[0].candidate_id], approval=("archive TRI-01", "topi"))
    marker = "## 2026-09-26 — Backlog migrated by triage session new\n\n".encode()
    active, archive = render_sweep(raw, b"# Archive\nprior", candidates, state, marker, rendering="pre-812")
    assert active == "# Log\n\n## 2026-09-26 — Backlog migrated by triage session new\n\n".encode()
    assert archive == b"# Archive\nprior\n## 2026-09-10\n\n- **Swept.** body\n"
    current_active, current_archive = render_sweep(raw, b"# Archive\nprior", candidates, state, marker)
    assert current_active != active and current_archive != archive


# #818: an inbox and archive where the old renderer shows all three defects — the
# record does not name its sources, the archive already has a `## 2026-09-20`
# section, and the swept block's trailing separator lands at the archive's EOF.
_818_INBOX = (
    b"# Log\n\n## 2026-09-20\n\n- **Filed one.** body\n\n- **Archived one.** body\n\n- **Kept.** stays\n\n"
    b"## 2026-09-10\n\n- **Older.** body\n"
)
_818_ARCHIVE = b"# Archive\n\n## 2026-09-20\n\n- **Earlier.** body\n"
_818_MARKER = "## 2026-09-26 — Backlog migrated by triage session abc123\n\n".encode()
_818_RECORD_HEAD = "# Log\n\n## 2026-09-26 — Backlog migrated by triage session abc123\n\nEngine mode: `engine-backed`.\n\n"

# Exactly what the engine at 9968905 (after #812, before #818) rendered for these
# inputs — captured by running that commit's `render_sweep`, not derived from this
# one — for its two possible single-command approvals.
_PRE_818_BYTES = {
    "archive TRI-02": (
        (_818_RECORD_HEAD + "Archived without filing: TRI-02.\n\nApproval command: `archive TRI-02`. Approver: `topi`.\n\n"
         "## 2026-09-20\n\n- **Filed one.** body\n\n- **Kept.** stays\n\n## 2026-09-10\n\n- **Older.** body\n").encode(),
        b"# Archive\n\n## 2026-09-20\n\n- **Earlier.** body\n\n## 2026-09-20\n\n- **Archived one.** body\n\n",
    ),
    "approve TRI-01": (
        (_818_RECORD_HEAD + "Filed: [#793](https://github.com/topij/agentic-dev-kit/issues/793).\n\n"
         "Approval command: `approve TRI-01`. Approver: `topi`.\n\n"
         "## 2026-09-20\n\n- **Archived one.** body\n\n- **Kept.** stays\n\n## 2026-09-10\n\n- **Older.** body\n").encode(),
        b"# Archive\n\n## 2026-09-20\n\n- **Earlier.** body\n\n## 2026-09-20\n\n- **Filed one.** body\n\n",
    ),
}


def _818_state(command: str) -> dict:
    if command == "archive TRI-02":
        return _render_sweep_state(archived=["TRI-02"], approval=(command, "topi"))
    return _render_sweep_state(filed=[("TRI-01", "793")], approval=(command, "topi"))


@pytest.mark.parametrize("command", sorted(_PRE_818_BYTES))
def test_pre_818_rendering_reproduces_what_the_older_engine_committed(command: str) -> None:
    candidates = parse(_818_INBOX)
    state = _818_state(command)
    rendered = render_sweep(_818_INBOX, _818_ARCHIVE, candidates, state, _818_MARKER, rendering="pre-818")
    assert rendered == _PRE_818_BYTES[command]
    assert render_sweep(_818_INBOX, _818_ARCHIVE, candidates, state, _818_MARKER) != rendered


def test_current_rendering_fixes_all_three_818_defects() -> None:
    candidates = parse(_818_INBOX)
    state = _render_sweep_state(filed=[("TRI-01", "793")], archived=["TRI-02", "TRI-04"], approval=("approve TRI-01\narchive TRI-02 TRI-04", "topi"))
    active, archive = render_sweep(_818_INBOX, _818_ARCHIVE, candidates, state, _818_MARKER)
    assert active == (
        _818_RECORD_HEAD
        + "Filed [#793](https://github.com/topij/agentic-dev-kit/issues/793) from TRI-01, the `2026-09-20` entry `Filed one.`.\n\n"
        + "Archived without filing: TRI-02, the `2026-09-20` entry `Archived one.`.\n\n"
        + "Archived without filing: TRI-04, the `2026-09-10` entry `Older.`.\n\n"
        + "Approval commands: `approve TRI-01`, `archive TRI-02 TRI-04`. Approver: `topi`.\n\n"
        + "## 2026-09-20\n\n- **Kept.** stays\n"
    ).encode()
    # The swept 2026-09-20 blocks join the archive's existing section rather than
    # repeating its heading, and the archive ends in exactly one newline.
    assert archive == (
        b"# Archive\n\n## 2026-09-20\n\n- **Earlier.** body\n\n- **Filed one.** body\n\n- **Archived one.** body\n\n"
        b"## 2026-09-10\n\n- **Older.** body\n"
    )


def test_a_same_date_group_joins_an_earlier_section_and_keeps_the_next_heading_apart() -> None:
    candidates = parse(b"# Log\n\n## 2026-09-20\n\n- **Swept.** body\n\n")
    state = _render_sweep_state(archived=["TRI-01"])
    archive = b"# Archive\n\n## 2026-09-20\n\n- **Earlier.** body\n\n## 2026-09-24\n\n- **Later.** body\n"
    _active, rendered = render_sweep(b"# Log\n\n## 2026-09-20\n\n- **Swept.** body\n\n", archive, candidates, state, _818_MARKER)
    assert rendered == (
        b"# Archive\n\n## 2026-09-20\n\n- **Earlier.** body\n\n- **Swept.** body\n\n"
        b"## 2026-09-24\n\n- **Later.** body\n"
    )


def test_a_same_date_group_joins_the_last_of_several_sections_with_that_heading() -> None:
    # The archive may already repeat a date heading (older sweeps did); the join
    # goes to the newest copy, and the older one is left exactly as it was.
    raw = b"# Log\n\n## 2026-09-24\n\n- **Swept.** body\n"
    archive = (
        b"# Archive\n\n## 2026-09-24\n\n- **Oldest.** body\n\n"
        b"## 2026-09-10\n\n- **Between.** body\n\n"
        b"## 2026-09-24\n\n- **Newer.** body\n\n"
        b"## 2026-09-25\n\n- **Last.** body\n"
    )
    _active, rendered = render_sweep(raw, archive, parse(raw), _render_sweep_state(archived=["TRI-01"]), _818_MARKER)
    assert rendered == (
        b"# Archive\n\n## 2026-09-24\n\n- **Oldest.** body\n\n"
        b"## 2026-09-10\n\n- **Between.** body\n\n"
        b"## 2026-09-24\n\n- **Newer.** body\n\n- **Swept.** body\n\n"
        b"## 2026-09-25\n\n- **Last.** body\n"
    )


def test_a_fenced_date_heading_in_the_archive_is_not_a_section_to_join() -> None:
    raw = b"# Log\n\n## 2026-09-20\n\n- **Swept.** body\n"
    archive = b"# Archive\n\n```\n## 2026-09-20\n```\n"
    _active, rendered = render_sweep(raw, archive, parse(raw), _render_sweep_state(archived=["TRI-01"]), _818_MARKER)
    assert rendered == archive + b"\n## 2026-09-20\n\n- **Swept.** body\n"


def test_the_archive_append_leaves_no_trailing_blank_line() -> None:
    raw = b"# Log\n\n## 2026-09-20\n\n- **Swept.** body\n\n- **Kept.** stays\n"
    _active, rendered = render_sweep(raw, b"# Archive\n", parse(raw), _render_sweep_state(archived=["TRI-01"]), _818_MARKER)
    assert rendered == b"# Archive\n\n## 2026-09-20\n\n- **Swept.** body\n"


def test_a_wrapped_lead_is_collapsed_and_an_entry_without_one_names_only_its_date() -> None:
    raw = b"# Log\n\n## 2026-09-20\n\n- **A lead that wraps\n  onto a second line.** body\n\n- **Unclosed bold\n\nlater `**` text\n"
    candidates = parse(raw)
    sources = {candidate.candidate_id: candidate for candidate in candidates}
    lines = _record_lines(_render_sweep_state(archived=["TRI-01", "TRI-02"]), sources)
    assert "Archived without filing: TRI-01, the `2026-09-20` entry `A lead that wraps onto a second line.`." in lines
    assert "Archived without filing: TRI-02, the `2026-09-20` entry." in lines


@pytest.mark.parametrize(
    ("entry", "lead"),
    [
        (b"- **Do **not** panic.** body\n", "Do **not** panic."),
        (b"- **Uses `**` literally.** body\n", "Uses `**` literally."),
        (b"- **Ends at the first closer.** then **bold** later\n", "Ends at the first closer."),
        (b"- **Opens **nested but never closes it.** body\n", ""),
        (b"- **Lead has ** stray stars ** and more.** body\n", "Lead has ** stray stars ** and more."),
        (b"- **No closer before the blank line\n\nnext paragraph** body\n", ""),
    ],
)
def test_a_lead_with_nested_bold_ends_at_its_own_closer(entry: bytes, lead: str) -> None:
    raw = b"# Log\n\n## 2026-09-20\n\n" + entry
    assert _entry_lead(parse(raw)[0].raw) == lead


def test_a_hostile_lead_cannot_open_a_heading_or_close_its_span() -> None:
    raw = b"# Log\n\n## 2026-09-20\n\n- **x``\n  ## Injected** body\n"
    candidates = parse(raw)
    lines = _record_lines(_render_sweep_state(archived=["TRI-01"]), {candidate.candidate_id: candidate for candidate in candidates})
    line = next(line for line in lines if line.startswith("Archived"))
    assert "\n" not in line
    assert line == "Archived without filing: TRI-01, the `2026-09-20` entry ```x`` ## Injected```."


# What the engine at 15ad0f7f, before the shared fence scanner, read from this inbox
# and committed for a sweep of its first entry: captured by running that commit, not
# derived from this one (#837, #1171). It holds a fenced heading and entry, a fence
# inside a comment, a comment left open and a wrapped code span.
_PRE_SCANNER_HEAD = (
    b"# Log\n\n<!-- a note\n```\n## 2026-01-01\n- **In a comment's fence.** no\n```\n-->\n\n"
    b"## 2026-01-02\n\nIntro.\n\n"
)
_PRE_SCANNER_ENTRIES = [
    b"- **Fenced.** says\n  ~~~ md\n  ## 2026-01-03\n- **Quoted.** no\n  ~~~\n",
    b"- **Commented.** <!-- open\n",
    b"- **Kept.** `a\n  b` c\n",
]


@pytest.mark.parametrize("ending", [b"\n", b"\r\n"])
def test_an_inbox_reads_and_sweeps_as_the_engine_before_the_shared_scanner_did(ending: bytes) -> None:
    def spelled(text: bytes) -> bytes:
        return text.replace(b"\n", ending)
    entries = [spelled(entry) for entry in _PRE_SCANNER_ENTRIES]
    raw = spelled(_PRE_SCANNER_HEAD) + b"".join(entries)
    candidates = parse(raw)
    assert [candidate.raw for candidate in candidates] == entries
    active, archive = render_sweep(raw, b"# Archive\n", candidates, _render_sweep_state(archived=["TRI-01"]), b"")
    assert active == spelled(_PRE_SCANNER_HEAD) + b"".join(entries[1:])
    heading = b"## 2026-01-02" + ending.removesuffix(b"\n") + b"\n\n"
    assert archive == b"# Archive\n\n" + heading + entries[0]


def test_a_list_items_fence_reads_and_sweeps_as_the_engine_before_the_shared_scanner_did() -> None:
    """The closing line of a fence behind a list marker is read as an opener, so what
    follows it is hidden. That is not how CommonMark reads it, but a saved session
    is checked by this same reading (#837): 15ad0f7f put the swept entry at the end of
    this archive, past the heading its reading hid. Captured by running that commit."""
    blocks = b"- **First.** steps:\n- ```\n  make test\n  ```\n- **Second.** x\n"
    assert [candidate.raw for candidate in parse(b"## 2026-01-02\n\n" + blocks)] == [blocks]
    raw = b"# Log\n\n## 2026-01-02\n\n- **Swept.** x\n\n- **Kept.** y\n"
    archive = (
        b"# Archive\n\n## 2026-01-02\n\n- **Old.** steps:\n- ```\n  make test\n  ```\n\n"
        b"## 2026-01-01\n\n- **Older.** z\n"
    )
    assert render_sweep(raw, archive, parse(raw), _render_sweep_state(archived=["TRI-01"]), b"") == (
        b"# Log\n\n## 2026-01-02\n\n- **Kept.** y\n", archive + b"\n- **Swept.** x\n")


def test_an_inbox_that_is_not_utf8_keeps_its_offsets() -> None:
    entries = [b"- **A.** \xff\xc3\n  ```\n- **no** \xe2\x80\n  ```\n", b"- **B.** \x85\xa0\n"]
    assert [candidate.raw for candidate in parse(b"## 2026-01-02\n" + b"".join(entries))] == entries
