"""The input-shape class of ``lib/markdown_fences.py``: opener, closer, indent,
list marker, info string and comment, enumerated (#1171, #1080)."""

from __future__ import annotations

import itertools
import sys
from pathlib import Path

import pytest

from _repo_layout import engine_dir

sys.path.insert(0, str(engine_dir(Path(__file__)) / "lib"))

from markdown_fences import CODE, COMMENT, FENCE, TEXT, Scanner, scan  # noqa: E402

_LETTERS = {TEXT: "T", FENCE: "F", COMMENT: "C", CODE: "I"}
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
    if indent == 4:
        assert line.kind == CODE and not scanner.open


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
    ("\t```\nx", "IT"),
    ("text\n```\nx\n```", "TFFF"),
    # List items: the content column carries the fence, and a dedent ends it.
    ("- ```\n  x\n  ```\ny", "FFFT"),
    ("- ```\n\n  x\n  ```\ny", "FFFFT"),
    ("- ```\n  x\ny", "FFT"),
    ("- ```\n  x\n```\ny", "FFFF"),
    ("- ```\n- y", "FT"),
    ("- - ````\n    x\n    ````\ny", "FFFT"),
    ("- - ````\n  x", "FT"),
    ("- item\n\n  ```\n  x\n  ```\ny", "TTFFFT"),
    ("1. item\n\n    ```\n    x\n    ```", "TTFFF"),
    ("- a\n- b\n\n      ```\ny", "TTTIT"),
    ("- a\nlazy\n\n    ```\n    x\n    ```", "TTTFFF"),
    ("- a\n\nb\n\n    ```", "TTTTI"),
    ("- - -\n    ```", "TI"),
    ("-\t```\n    x\n    ```\ny", "FFFT"),
    ("-     ```\nx", "IT"),
    ("text\n2. ```\nx", "TTT"),
    ("text\n1. ```\nx", "TFT"),
    ("1. a\n2. ```\n   x", "TFF"),
    # Indented code.
    ("    ```\nx", "IT"),
    ("\n    x\n    y\nz", "TIIT"),
    ("text\n    x", "TT"),
    ("# heading\n    x", "TI"),
    ("heading\n---\n    x", "TTI"),
    ("```\n```\n    x", "FFI"),
    ("<!-- c -->\n    x", "CI"),
    ("    <!--\nx", "IT"),
    ("- item\n\n    x", "TTT"),
    ("- item\n\n      x", "TTI"),
    # Comments.
    ("<!--\nx\n-->\ny", "CCCT"),
    ("<!--\nx", "CC"),
    ("<!-->\nx", "CT"),
    ("<!--->\nx", "CT"),
    ("<!-- c -->\nx", "CT"),
    ("<!--\n```\n-->\nx", "CCCT"),
    ("```\n<!--\n```\nx", "FFFT"),
    ("~~~ <!--\nx\n~~~\ny", "FFFT"),
    ("``` <!--\nx\n```\ny", "FFFT"),
    ("``` ` <!--\nx\n-->\ny", "TCCT"),
    ("<!--\n--> ```\nx", "CCT"),
    ("<!-- c --> ```\nx", "CT"),
    ("- <!--\n  x\n  -->\ny", "CCCT"),
])
def test_each_line_is_text_fence_comment_or_code(document, kinds) -> None:
    assert _kinds(document) == kinds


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
