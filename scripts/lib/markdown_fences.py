"""Which lines of a Markdown document are fenced code, HTML comment or text.

The one scanner behind the engines that must not read a quotation as content
(#1171). It decides that line by line, in time linear in the line's length:

* A fence opens on three or more backticks or tildes indented at most three
  spaces, optionally after one or more list markers (``- ``, ``1. ``, ``- - ``).
  A backtick fence whose info string holds a backtick opens nothing. The opener
  check runs before comment handling, so ``<!--`` in an info string is part of
  the opener.
* It closes on a run of the same character, at least as long, with only spaces
  or tabs after it, indented at most three spaces past the opener's content
  column (the column after its list markers, or 0). A closer deeper than that
  is content.
* A fence opened behind list markers also ends, as CommonMark ends its list item,
  at the first non-blank line left of its content column. That line is read
  afresh: it may be text, or open a fence or a comment.
* ``<!-->`` and ``<!--->`` are complete comments. Text after a comment's ``-->``
  never opens a fence.

Where this differs from CommonMark 0.31, on purpose (#1171, #1598's review),
list items and the other containers are not modelled:

* a line indented four or more spaces is read as text, not as indented code,
  and a fence indented that far from the line's start opens nothing, even under
  a nested list marker; after a list marker, though, a fence opens however many
  spaces precede it, where CommonMark reads five or more as indented code;
* a fence opened in a list item's continuation, with no marker on its own line,
  has content column 0, so it does not end with the item;
* a comment opened in a list item runs to its ``-->`` past the item's end;
* with ``inline_comments`` a ``<!--`` in the middle of a line opens a comment,
  which CommonMark reads as text;
* with ``fences_only`` neither list markers nor comments are read, so a fence behind
  a marker opens nothing and a fence spelled inside a comment opens;
* an opener behind ``>`` is ordinary text, and HTML blocks other than comments
  and link reference definitions are not modelled, so a fence spelled inside
  one opens.

Each of these can hide a line CommonMark would show, and each can also show a
line CommonMark would hide: a delimiter the scanner and CommonMark read
differently leaves them out of step for the lines after it. Write lines that
must not be misread unindented, outside lists, quotes and HTML.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import NamedTuple

TEXT = "text"
FENCE = "fence"
COMMENT = "comment"

_FENCE_RUN = re.compile(r"`{3,}|~{3,}")
_CLOSER = re.compile(r"[ \t]*(`{3,}|~{3,})[ \t]*")
# Linear: each repetition consumes a marker and its spaces, and a failed fence
# run after them backtracks once per marker without rescanning the line.
_PREFIX = re.compile(r" {0,3}(?:(?:[-+*]|[0-9]{1,9}[.)])[ \t]+)*")
_INDENT = re.compile(r" {0,3}")


class Line(NamedTuple):
    """What one physical line is.

    ``kind`` is where the line sits. A ``COMMENT`` line opens a comment at its
    start or continues one. ``visible`` is the part of the line outside every
    fence and comment. ``delimiter`` marks a fence's opening or closing line.
    """

    kind: str
    visible: str
    delimiter: bool = False


def _opener(content: str) -> str | None:
    run = _FENCE_RUN.match(content)
    if run is None or (run[0][0] == "`" and "`" in content[run.end():]):
        return None
    return run[0]


class Scanner:
    """Feed a document's lines in order, without their line endings.

    With ``inline_comments`` (the default) a ``<!--`` anywhere in a text line
    opens a comment, and ``visible`` has every comment cut out. Without it only a
    comment that starts its line counts, as CommonMark's HTML block does; the
    whole of its closing line belongs to it, and other lines are left alone.

    With ``fences_only`` every line is text or in a fence that no list marker
    precedes, whatever ``inline_comments`` says.
    """

    def __init__(self, *, inline_comments: bool = True, fences_only: bool = False) -> None:
        self._fences_only = fences_only
        self._inline = inline_comments and not fences_only
        self._fence = ""
        self._base = 0  # content column of the open fence's opener
        self._comment = False

    @property
    def open(self) -> bool:
        """Whether the next line starts inside a fence or a comment."""
        return bool(self._fence) or self._comment

    def _uncomment(self, line: str) -> str:
        """``line`` without its comment text, carrying an unclosed one forward."""
        kept: list[str] = []
        position = 0
        while True:
            if self._comment:
                end = line.find("-->", position)
                if end < 0:
                    break
                position, self._comment = end + 3, False
            start = line.find("<!--", position)
            if start < 0:
                kept.append(line[position:])
                break
            kept.append(line[position:start])
            # Searched from the opener's own dashes: `<!-->` and `<!--->` are whole.
            end = line.find("-->", start + 2)
            if end < 0:
                self._comment = True
                break
            position = end + 3
        return "".join(kept)

    def _text(self, line: str) -> Line:
        return Line(TEXT, self._uncomment(line) if self._inline else line)

    def feed(self, line: str) -> Line:
        expanded = line.expandtabs(4)
        indent = len(expanded) - len(expanded.lstrip(" "))

        if self._fence:
            closer = _CLOSER.fullmatch(line)
            closed = bool(closer and 0 <= indent - self._base <= 3 and closer[1][0] == self._fence[0]
                          and len(closer[1]) >= len(self._fence))
            if closed:
                self._fence = ""
                return Line(FENCE, "", True)
            # A non-blank line left of a list item's content column ends the item,
            # and with it the item's fence: a fence has no lazy continuation. It is
            # read below afresh, so one that opens a fence or a comment hides the
            # lines after it (#1598's round-2 F1).
            if indent >= self._base or not expanded.strip():
                return Line(FENCE, "", False)
            self._fence = ""

        if self._comment:
            if self._inline:
                return Line(COMMENT, self._uncomment(line))
            self._comment = "-->" not in line
            return Line(COMMENT, "")

        prefix = (_INDENT if self._fences_only else _PREFIX).match(expanded)
        run = _opener(expanded[prefix.end():])
        if run:
            self._fence = run
            self._base = prefix.end() if prefix.end() > indent else 0
            return Line(FENCE, "", True)
        if not self._fences_only and expanded.startswith("<!--", prefix.end()):
            if self._inline:
                return Line(COMMENT, self._uncomment(line))
            self._comment = "-->" not in expanded[prefix.end() + 2:]
            return Line(COMMENT, "")
        return self._text(line)


def scan(lines: Iterable[str], *, inline_comments: bool = True, fences_only: bool = False) -> list[Line]:
    """One :class:`Line` for each of ``lines``."""
    scanner = Scanner(inline_comments=inline_comments, fences_only=fences_only)
    return [scanner.feed(line) for line in lines]
