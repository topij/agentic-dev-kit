"""``lib/disposition_lines.py``: the typed line grammar and how a route opens.

The grammar's own cases, as systemize counts them, are in ``test_systemize_digest.py``.
These cover what #1602 added on top: naming a finding, and telling a record route.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _repo_layout import engine_dir  # noqa: E402

sys.path.insert(0, str(engine_dir(Path(__file__)) / "lib"))

from disposition_lines import finding_name, recorded_findings, typed_lines  # noqa: E402


@pytest.mark.parametrize(
    "route",
    [
        # Each spelling below opens a route on a pull request the D3 trial read.
        "recorded: scripts/x.py:3, a fix would pin it",
        "recorded on this PR: nothing pins it",
        "recorded on this PR, with R3 F2 as one follow-up: x",
        "recorded, not fixed here. The docstring is stale",
        "recorded (first occurrence, D3). The message names the pgid",
        "record route (first occurrence, D3). Near-equivalent",
        "record route. Two callers do not catch it",
        # The same words under case and Markdown marks.
        "Recorded: x",
        "**recorded:** x",
        "`recorded`: x",
        "record-route: x",
        "_recorded_: x",
        "__recorded__: x",
        "**record** route: x",
        "(recorded: x)",
        "[recorded] x",
    ],
)
def test_a_route_opening_with_the_record_words_is_a_record_route(route: str) -> None:
    assert recorded_findings(f"adversarial F1 LOW: accept — {route}") == ["adversarial F1"]


@pytest.mark.parametrize("separator", [" — ", " – ", " - ", ": ", " ", " ("])
def test_the_separator_before_the_route_does_not_hide_it(separator: str) -> None:
    assert recorded_findings(f"correctness F2 LOW: accept{separator}recorded: x") == ["correctness F2"]


@pytest.mark.parametrize(
    "line",
    [
        "adversarial F1 LOW: accept — ticket #12: recorded on #11 already",
        "adversarial F1 LOW: accept — fixed in abc1234",
        # Words that share the prefix, or a record that is not the route.
        "adversarial F1 LOW: accept — recording the head before the push",
        "adversarial F1 LOW: accept — records are now pinned",
        "adversarial F1 LOW: accept — record the receipt first",
        # Past the opening words a route is prose, a documented limit.
        "adversarial F1 LOW: accept — fixed in abc1234; the rest recorded: scripts/x.py:3",
        # A dispute names no route.
        "adversarial F1 LOW: dispute-evidence — recorded at scripts/x.py:3",
        "adversarial F1 LOW: dispute-concern — recorded",
        "adversarial F1 LOW: accept — `recorded_here` no longer needs `owed`",
        # A quotation, and a line outside the grammar.
        "> adversarial F1 LOW: accept — recorded: x",
        "adversarial finding 1: accept — recorded: x",
    ],
)
def test_other_lines_are_not_record_routes(line: str) -> None:
    assert recorded_findings(line) == []


def test_each_record_line_is_named_with_its_round() -> None:
    prose = (
        "adversarial R2 F1 LOW: accept — recorded: x\r\n"
        "correctness F3 LOW regression: accept — fixed\r\n"
        "- `correctness F4 LOW: accept — recorded: y`\r\n"
    )
    assert recorded_findings(prose) == ["adversarial R2 F1", "correctness F4"]


@pytest.mark.parametrize(
    "prose",
    [
        # Text the scanner reads as an open comment or fence, and GitHub does not.
        "Reviewed the `<!--` marker handling.\n{line}",
        "adversarial F1 MEDIUM: accept — fixed: an unclosed `<!--` hides nothing\n{line}",
        "- note:\n  ```\n  code\n{line}",
        # A quotation spelled as a fence or a comment is refused with the rest.
        "```\n{line}\n```",
        "<!--\n{line}\n-->",
        # Only the reading without comments sees these.
        "<!-- note -->{line}",
    ],
)
def test_no_reading_of_markdown_hides_a_record_line(prose: str) -> None:
    line = "correctness F2 LOW: accept — recorded: scripts/x.py:3"
    assert recorded_findings(prose.format(line=line)) == ["correctness F2"]


def test_a_comment_before_the_route_does_not_hide_it() -> None:
    assert recorded_findings("correctness F2 LOW: accept — <!-- n -->recorded: x") == [
        "correctness F2"
    ]


def test_a_fence_in_a_crlf_disposition_closes() -> None:
    """Read with its carriage return the closing fence does not close, and the count
    of typed lines would skip every line after it as quoted."""
    prose = (
        "```\r\nadversarial F1 LOW: accept — recorded: quoted\r\n```\r\n"
        "correctness F2 LOW: accept — recorded: x\r\n"
    )
    assert [finding_name(line) for line in typed_lines(prose)] == ["correctness F2"]
