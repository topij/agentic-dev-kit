"""Which lines of a Markdown document are fenced code, HTML comment or text.

The one scanner behind the engines that must not read a quotation as content
(#1171). It follows CommonMark 0.31 for what decides that, and no further:

* A fence opens on three or more backticks or tildes indented at most three
  spaces, optionally after list markers. A backtick fence whose info string
  holds a backtick opens nothing. The opener check runs before comment handling,
  so ``<!--`` in an info string is part of the opener.
* It closes on a run of the same character, at least as long, indented at most
  three spaces, with only spaces or tabs after it. Inside a list item both
  indents count from the item's content column, and a line indented less than
  that column ends the item and the fence with it.
* ``<!-->`` and ``<!--->`` are complete comments. Text after a comment's ``-->``
  never opens a fence.
* A line indented four or more spaces past the enclosing list item is indented
  code, unless it continues a paragraph.

Not modelled: block quotes (a fence or comment opener behind ``>`` is ordinary
text here), HTML blocks other than comments, and link reference definitions. A
comment runs to its ``-->`` wherever it opened, past the end of a list item.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import NamedTuple

TEXT = "text"
FENCE = "fence"
COMMENT = "comment"
CODE = "code"  # indented code

_FENCE_RUN = re.compile(r"`{3,}|~{3,}")
_CLOSER = re.compile(r"[ \t]*(`{3,}|~{3,})[ \t]*")
_MARKER = re.compile(r"(?:[-+*]|(?P<number>[0-9]{1,9})[.)])(?= |$)")
_THEMATIC = re.compile(r"([-*_])(?: *\1){2,} *$")
_ATX = re.compile(r"#{1,6}(?: |$)")
_SETEXT = re.compile(r"(?:=+|-+) *$")


class Line(NamedTuple):
    """What one physical line is.

    ``kind`` is where the line sits. A ``COMMENT`` line opens a comment at its
    start or continues one. ``visible`` is the part of the line outside every
    fence, comment and indented code block. ``delimiter`` marks a fence's opening
    or closing line.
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
    """

    def __init__(self, *, inline_comments: bool = True) -> None:
        self._inline = inline_comments
        self._fence = ""
        self._base = 0  # content column of the list item holding the open fence
        self._items: list[int] = []  # content columns of the open list items
        self._comment = False
        self._paragraph = False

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
        blank = not line.strip(" \t")

        if self._fence:
            if blank or indent >= self._base:
                closer = _CLOSER.fullmatch(line)
                closed = bool(closer and indent - self._base <= 3 and closer[1][0] == self._fence[0]
                              and len(closer[1]) >= len(self._fence))
                if closed:
                    self._fence = ""
                return Line(FENCE, "", closed)
            self._fence = ""  # the list item ended, so read the line afresh

        if self._comment:
            if self._inline:
                return Line(COMMENT, self._uncomment(line))
            self._comment = "-->" not in line
            return Line(COMMENT, "")

        if blank:
            self._paragraph = False
            return Line(TEXT, line)

        items = [column for column in self._items if column <= indent]
        base = items[-1] if items else 0
        content = expanded[indent:]
        if self._paragraph:
            if indent - base >= 4:
                return self._text(line)  # indented code cannot interrupt a paragraph
            if len(items) < len(self._items) and not (
                _opener(content) or content.startswith(("<!--", ">")) or _ATX.match(content)
                or _THEMATIC.match(content) or _MARKER.match(content)
            ):
                return self._text(line)  # lazy continuation: the list item stays open
        in_list, self._items = bool(self._items), items
        if indent - base >= 4:
            return Line(CODE, "")

        position = indent
        while not _THEMATIC.match(expanded, position):
            marker = _MARKER.match(expanded, position)
            if marker is None:
                break
            rest = expanded[marker.end():]
            spaces = len(rest) - len(rest.lstrip(" "))
            empty = spaces == len(rest)
            # Only a non-empty bullet or a list starting at 1 interrupts a paragraph.
            if self._paragraph and not in_list and (empty or marker["number"] not in (None, "1")):
                break
            self._paragraph = False
            if empty or spaces >= 5:
                items.append(marker.end() + 1)
                if empty:
                    return self._text(line)
                return Line(CODE, "")
            position = marker.end() + spaces
            items.append(position)
        content = expanded[position:]

        run = _opener(content)
        if run:
            self._fence, self._base, self._paragraph = run, items[-1] if items else 0, False
            return Line(FENCE, "", True)
        if content.startswith("<!--"):
            self._paragraph = False
            if self._inline:
                return Line(COMMENT, self._uncomment(line))
            self._comment = "-->" not in content[2:]
            return Line(COMMENT, "")
        self._paragraph = not (_ATX.match(content) or _THEMATIC.match(content)
                               or (self._paragraph and _SETEXT.match(content)))
        return self._text(line)


def scan(lines: Iterable[str], *, inline_comments: bool = True) -> list[Line]:
    """One :class:`Line` for each of ``lines``."""
    scanner = Scanner(inline_comments=inline_comments)
    return [scanner.feed(line) for line in lines]
