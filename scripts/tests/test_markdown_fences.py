"""The input-shape class of ``lib/markdown_fences.py``: opener, closer, indent,
list marker, info string and comment, enumerated (#1171, #1080)."""

from __future__ import annotations

import itertools
import sys
from pathlib import Path

import pytest
from _repo_layout import engine_dir

sys.path.insert(0, str(engine_dir(Path(__file__)) / "lib"))

from markdown_fences import COMMENT, FENCE, TEXT, Scanner, scan  # noqa: E402

_LETTERS = {TEXT: "T", FENCE: "F", COMMENT: "C"}
MARKERS = ["", "- ", "* ", "+ ", "1. ", "10) ", "- - ", "- 1. "]


def _kinds(document: str, **options) -> str:
    return "".join(_LETTERS[line.kind] for line in scan(document.split("\n"), **options))


@pytest.mark.parametrize("indent, marker, run, info", list(itertools.product(
    range(5), MARKERS, ["``", "```", "````", "~~~", "~~~~"], ["", " py", " a`b", " a~b", " <!--"])))
def test_what_opens_a_fence(indent, marker, run, info) -> None:
    opens = indent <= 3 and len(run) >= 3 and not (run[0] == "`" and "`" in info)
    scanner = Scanner()
    line = scanner.feed(" " * indent + marker + run + info)
    assert line.delimiter is opens
    if opens:
        assert line.kind == FENCE and scanner.open
    if indent == 4:  # read as text, where an inline `<!--` still opens a comment
        assert line.kind == TEXT and scanner.open is ("<!--" in info)


@pytest.mark.parametrize("marker, run, offset, other, extra, tail", list(itertools.product(
    ["", "- ", "1. ", "- - "], ["````", "~~~~"], range(5), [False, True], [-1, 0, 1],
    ["", "  ", "\t", " x", "\u00a0"])))
def test_what_closes_a_fence(marker, run, offset, other, extra, tail) -> None:
    base = len(marker)
    char = {"`": "~", "~": "`"}[run[0]] if other else run[0]
    closer = " " * (base + offset) + char * (len(run) + extra) + tail
    scanner = Scanner()
    scanner.feed(marker + run)
    line = scanner.feed(closer)
    closes = not other and extra >= 0 and offset <= 3 and tail.strip(" \t") == ""
    assert line.kind == FENCE
    assert line.delimiter is closes
    assert scanner.open is not closes


@pytest.mark.parametrize("document, kinds", [
    # Fences.
    ("```\nx\n```\ny", "FFFT"),
    ("```\nx", "FF"),
    ("```\n\n```", "FFF"),
    ("```\n``` x\n```", "FFF"),
    ("```\n    ```\nx\n```", "FFFF"),
    ("  ```\nx\n```", "FFF"),
    ("\t```\nx", "TT"),
    ("text\n```\nx\n```", "TFFF"),
    # List markers: the opener's content column bounds the closer, and the first
    # non-blank line left of it ends the fence, as CommonMark ends the item.
    ("- ```\n  x\n  ```\ny", "FFFT"),
    ("- ```\n\n  x\n  ```\ny", "FFFFT"),
    ("- ```\n  x\ny", "FFT"),
    ("- ```\n  x\n```\ny", "FFFF"),
    ("- ```\n- y", "FT"),
    ("- - ````\n    x\n    ````\ny", "FFFT"),
    ("- - ````\n  x", "FT"),
    ("10. ```\n    x\n    ```\ny", "FFFT"),
    ("10. ```\n    x\n        ```\ny", "FFFT"),
    ("- item\n\n  ```\n  x\n  ```\ny", "TTFFFT"),
    ("-\t```\n    x\n    ```\ny", "FFFT"),
    # A tab after the marker reaches column 4, so a two-space line is left of it.
    ("-\t```\n  x", "FT"),
    ("-     ```\nx", "FT"),
    ("text\n2. ```\nx", "TFT"),
    ("- - -\n    ```", "TT"),
    # The line that ends a list item's fence is read afresh, so a fence or
    # comment it opens hides the lines after it (#1598's round-2 F1).
    ("- ```\n~~~\nS1\n  ```\nS2", "FFFFF"),
    ("* ```\n````\n<!--\n   ```\nS4", "FFFFF"),
    ("* ```\n```\nx\n```\ny", "FFFFT"),
    ("- ```\n- ~~~\n  x\n  ~~~\ny", "FFFFT"),
    ("- ```\n- ~~~\nx\n~~~\ny", "FFTFF"),
    ("- - ```\n  ~~~\nx\n  ~~~\ny", "FFFFT"),
    ("- ```\n``` a`b\nx\n  ```\ny", "FTTFF"),
    ("- ```\n\n  x\n\n```\ny", "FFFFFF"),
    ("- ```\n<!--\nx\n  ```\ny", "FCCCC"),
    # #1598's adversarial F1: an empty item before a fence.
    ("\n-\n\n  ```\nquoted\n```\nafter", "TTTFFFT"),
    ("-\n\n    x", "TTT"),
    # Four or more spaces is read as text, not as indented code.
    ("    ```\nx", "TT"),
    ("\n    x\n    y\nz", "TTTT"),
    ("```\n```\n    x", "FFT"),
    # Comments.
    ("<!--\nx\n-->\ny", "CCCT"),
    ("<!--\nx", "CC"),
    ("<!-->\nx", "CT"),
    ("<!--->\nx", "CT"),
    ("<!-- c -->\nx", "CT"),
    ("<!-- c -->\n    x", "CT"),
    ("<!--\n```\n-->\nx", "CCCT"),
    ("```\n<!--\n```\nx", "FFFT"),
    ("~~~ <!--\nx\n~~~\ny", "FFFT"),
    ("``` <!--\nx\n```\ny", "FFFT"),
    ("``` ` <!--\nx\n-->\ny", "TCCT"),
    ("<!--\n--> ```\nx", "CCT"),
    ("<!-- c --> ```\nx", "CT"),
    ("- <!--\n  x\n  -->\ny", "CCCT"),
    ("    <!--\nx", "TC"),
])
def test_each_line_is_text_fence_or_comment(document, kinds) -> None:
    assert _kinds(document) == kinds


def test_a_fence_opened_left_of_a_list_fence_is_its_own_delimiter() -> None:
    lines = scan(["- ```", "~~~", "x", "~~~", "y"])
    assert [line.delimiter for line in lines] == [True, True, False, True, False]
    assert lines[-1].kind == TEXT


@pytest.mark.parametrize("line, visible, carries", [
    ("a <!-- c --> b", "a  b", False),
    ("a <!--> b", "a  b", False),
    ("a <!---> b", "a  b", False),
    ("a <!-- c --> b <!-- d", "a  b ", True),
    ("<!-- c --> b", " b", False),
    ("<!-- c --> <!-- d", " ", True),
    ("- <!-- c --> b", "-  b", False),
    ("a --> b", "a --> b", False),
])
def test_visible_is_the_line_without_its_comments(line, visible, carries) -> None:
    scanner = Scanner()
    assert scanner.feed(line).visible == visible
    assert scanner.open is carries


def test_visible_resumes_after_a_carried_comment_closes() -> None:
    assert [line.visible for line in scan(["a <!--", "b", "c --> d"])] == ["a ", "", " d"]


@pytest.mark.parametrize("document, kinds", [
    # A mid-line opener is inline text, so the fence after it is real.
    ("a <!--\n```\n-->", "TFF"),
    ("<!-- c --> <!--\n```\n-->", "CFF"),
    # A comment at a line's start is a block, closed by any later `-->` line.
    ("<!--\n```\n-->\nx", "CCCT"),
    ("<!-->\nx", "CT"),
])
def test_without_inline_comments_only_a_line_start_opens_one(document, kinds) -> None:
    assert _kinds(document, inline_comments=False) == kinds


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("document, kinds", [
    ("<!--\n```\n-->\nx", "TFFF"),
    ("<!-- c -->\nx", "TT"),
    ("a <!-- b\n   ```\n  x\n```\ny", "TFFFT"),
    # The line that would close a list item's fence opens one instead.
    ("- ```\n  x\n  ```\ny", "TTFF"),
    ("1. ~~~\nx", "TT"),
    ("    ```\nx", "TT"),
])
def test_with_fences_only_neither_comments_nor_list_markers_are_read(document, kinds, inline) -> None:
    assert _kinds(document, inline_comments=inline, fences_only=True) == kinds
    lines = scan(document.split("\n"), inline_comments=inline, fences_only=True)
    assert [line.visible for line in lines] == [
        line if kind == "T" else "" for line, kind in zip(document.split("\n"), kinds, strict=True)]


@pytest.mark.parametrize("line", [
    "- " * 32700 + "x",
    "- " * 32700 + "```",
    "1. " * 21800 + "x",
])
def test_a_line_of_nested_markers_scans_in_linear_time(line) -> None:
    """#1598's adversarial F2: 65k characters of markers took 28 s with a rescan per marker."""
    import time

    started = time.perf_counter()
    scan([line, "x"])
    assert time.perf_counter() - started < 1.0
