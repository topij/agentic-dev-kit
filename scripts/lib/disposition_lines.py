"""The typed disposition line, and the check for one that takes the record route.

A fallback panel's findings reach a pull request as one typed line each
(fallback-review-panel.md, *Typed dispositions*):

    <lens> [R<k>] F<n> <SEVERITY> [regression]: <stance> — <route, evidence or objection>

``LINE`` is that grammar, kept here once. ``lib/systemize/normalize.py`` counts the
lines of a posted comment with it. ``pr_watch.py --record-review`` refuses, with
:func:`recorded_findings`, the ones a pull request may not post (#1602).

Stdlib only: ``pr_watch.py`` has no dependencies.
"""

from __future__ import annotations

import re

STANCES = ("accept", "dispute-evidence", "dispute-concern")
LINE = re.compile(
    r"^[ \t]*(?:[-*][ \t]+)?`?(?P<lens>[A-Za-z0-9_.-]+)(?: R(?P<round>[1-9][0-9]*))? F(?P<n>[1-9][0-9]*)"
    r"(?: (?P<severity>[A-Za-z0-9-]+))?(?: (?P<regression>(?i:regression)))?"
    r": (?P<stance>(?i:accept|dispute-evidence|dispute-concern))"
    r"(?=[ :—`]|$)(?P<rest>[^\n]*)$",
    re.MULTILINE,
)
_LINE_END = re.compile(r"\r\n?|\n")
_CLOSED_COMMENT = re.compile(r"<!--.*?-->")
# Emphasis and code marks are dropped before the route is read, so `_recorded_` and
# `**record** route` read as the words they show. What may still stand between the
# stance and the route's first word: spaces, dashes, a colon, an opening bracket.
_MARKS = re.compile(r"[*_`]")
_RECORD_ROUTE = re.compile(r"[\s:\-–—(\[]*record(?:ed\b|[ -]route\b)", re.IGNORECASE)


def takes_record_route(line: re.Match[str]) -> bool:
    """Whether a typed line accepts its finding and defers it by the record route.

    The route is what the text after ``accept`` opens with: ``recorded`` or
    ``record route``, whatever follows it (``recorded: <path>``, ``recorded on this
    PR``, ``recorded, not fixed here``, ``recorded (first occurrence)``,
    ``record route.``).
    A record clause further along, as in ``accept — fixed in abc1234; the rest
    recorded``, is not seen: past its first words a route is prose. A ``dispute-*``
    line names no route.
    """
    route = _MARKS.sub("", line["rest"])
    return line["stance"].lower() == "accept" and _RECORD_ROUTE.match(route) is not None


def recorded_findings(prose: str) -> list[str]:
    """The findings ``prose`` records, each named once as ``<lens> [R<k>] F<n>``.

    Every line is read by itself, stripped, without the HTML comments that open and
    close on it. Nothing on another line can hide it, so a line inside a fence, or
    inside a comment that spans lines, is named too: which lines those are takes a
    reading of Markdown, and a wrong one hides every line that follows (#1613's
    review). A line behind ``>`` is outside the grammar, which is how a disposition
    quotes another round's.
    """
    found: dict[str, None] = {}
    for text in _LINE_END.split(prose):
        line = LINE.match(_CLOSED_COMMENT.sub("", text).strip())
        if line and takes_record_route(line):
            tag = f" R{line['round']}" if line["round"] else ""
            found[f"{line['lens']}{tag} F{line['n']}"] = None
    return list(found)
