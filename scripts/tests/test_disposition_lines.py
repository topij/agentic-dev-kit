"""``lib/disposition_lines.py``: the typed line grammar and how a route opens.

The grammar's own cases, as systemize counts them, are in ``test_systemize_digest.py``.
These cover what #1602 added on top: naming a finding, and telling a record route.
"""

from __future__ import annotations

import itertools
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _repo_layout import engine_dir  # noqa: E402

sys.path.insert(0, str(engine_dir(Path(__file__)) / "lib"))

from disposition_lines import LINE, recorded_findings  # noqa: E402
from systemize.normalize import unfenced  # noqa: E402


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
        "record  route: x",
        "_recorded_: x",
        "__recorded__: x",
        "**record** route: x",
        "(recorded: x)",
        "[recorded] x",
    ],
)
def test_a_route_opening_with_the_record_words_is_a_record_route(route: str) -> None:
    assert recorded_findings(f"adversarial F1 LOW: accept — {route}") == ["adversarial F1"]


@pytest.mark.parametrize(
    "separator", [" — ", " – ", " - ", ": ", " ", " (", ", ", "; ", " → ", ' — "', " — ~~", " —\u200b"]
)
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
        # The route starts on the next line, a documented limit.
        "adversarial F1 LOW: accept\nRecorded by the session.",
        "adversarial F1 LOW: accept\r\nRecorded by the session.",
        # Markup with letters in it stands before the route, a documented limit.
        "adversarial F1 LOW: accept — <b>recorded</b>: x",
        "adversarial F1 LOW: accept — &nbsp;recorded: x",
        # A line that names no finding.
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
        # Text a Markdown scanner can read as an open comment or fence.
        "Reviewed the `<!--` marker handling.\n{line}",
        "adversarial F1 MEDIUM: accept — fixed: an unclosed `<!--` hides nothing\n{line}",
        "- note:\n  ```\n  code\n{line}",
        # A quotation, however it is spelled, is refused with the rest.
        "> {line}",
        "<!-- round 1\n> --> {line}",
        "```\n{line}\n```",
        "<!--\n{line}\n-->",
        "<!-- {line} -->",
        # Comments that open or close on the line.
        "<!-- note -->{line}",
        "<!-- note --> {line} <!-- note -->",
        "Reviewed the `<!--` marker handling.\n<!-- note -->{line}",
        "<!-- round 1\n--> {line}",
        "<!-->{line} -->",
        "<!--->{line} -->",
        # Places a typed line is not written in, where a reader still sees it.
        "1. {line}",
        "**{line}**",
        "| {line} |",
        "adversarial F1 LOW: accept — fixed; {line}",
        "\ufeff{line}",
        # Line endings and spaces a comment is posted with.
        "No findings above LOW.\r\n{line}\r\nDone.",
        "No findings above LOW.\r{line}",
        "No findings above LOW.\n\u00a0{line}",
    ],
)
def test_nothing_around_a_record_line_hides_it(prose: str) -> None:
    line = "correctness F2 LOW: accept — recorded: scripts/x.py:3"
    assert recorded_findings(prose.format(line=line)) == ["correctness F2"]


@pytest.mark.parametrize(
    "text",
    ["a" * 60_000, "a F1 LOW: accept — " + "- " * 30_000, "a F1: accept <!-- " * 3_600, "a F1 " * 13_000],
)
def test_a_long_text_does_not_stall_the_search(text: str) -> None:
    """A comment holds 65536 characters. The first text hung a draft of the pattern."""
    probe = "import sys; from disposition_lines import recorded_findings as f; print(f(sys.stdin.read()))"
    lib = engine_dir(Path(__file__)) / "lib"
    done = subprocess.run([sys.executable, "-c", probe], input=text, cwd=lib, text=True,
                          capture_output=True, timeout=20, check=True)
    assert done.stdout.strip() == "[]"


@pytest.mark.parametrize(
    "line",
    [
        "**correctness F2 LOW:** accept — recorded: x",
        "`correctness` F2 **LOW**: accept — recorded: x",
        "correctness F2 LOW: accept — re**corded**: x",
    ],
)
def test_emphasis_and_code_marks_inside_a_record_line_do_not_hide_it(line: str) -> None:
    assert recorded_findings(line) == ["correctness F2"]


def test_a_finding_recorded_twice_is_named_once() -> None:
    line = "correctness F2 LOW: accept — recorded: x"
    assert recorded_findings(f"{line} <!-- n -->\n{line}") == ["correctness F2"]


def _records_systemize_counts(text: str) -> list[str]:
    """The findings whose line that reader counts, and whose route's first words are the
    record words, judged by the words and not by the pattern under test."""
    names = []
    for match in LINE.finditer(unfenced(text)):
        words = re.findall(r"[a-z0-9]+", match[0][match.end("stance") - match.start():].lower())
        if match["stance"].lower() == "accept" and (
            words[:1] == ["recorded"] or words[:2] == ["record", "route"]
        ):
            names.append(f"{match['lens']} F{match['n']}")
    return names


_PIECES = ("<!--", "-->", "<!-- a -->", "<!-->", "<!--->", "`", "**", "```", "~~~", "\n", "\n> ",
           "> ", "- ", "note ", '"', "adversarial F1 LOW: accept — ")


@pytest.mark.parametrize("route", ["recorded: x", "record route: x"])
def test_a_record_systemize_counts_is_found_or_stands_beside_a_comment_marker(route: str) -> None:
    """The backfill's reader judges fences and cuts comments out before it counts a line.
    Whatever stands before a record line or inside it, a record that reader counts is one
    the search finds, or the text holds the marker ``check_record_route`` refuses."""
    line = f"correctness F2 LOW: accept — {route}"
    lines = {line} | {line[:at] + piece + line[at:] for piece in _PIECES for at in range(len(line))}
    counted = hidden = 0
    for size in range(3):
        for before in itertools.product(_PIECES, repeat=size):
            for text in ("".join(before) + end for end in lines):
                for name in _records_systemize_counts(text):
                    counted += 1
                    if name not in recorded_findings(text):
                        hidden += 1
                        assert "<!--" in text, text
    assert counted and hidden, "the pieces no longer reach both halves of the rule"
