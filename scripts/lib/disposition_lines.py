"""The typed disposition line, read the same way by every engine that reads one.

A fallback panel's findings reach a pull request as one typed line each
(fallback-review-panel.md, *Typed dispositions*):

    <lens> [R<k>] F<n> <SEVERITY> [regression]: <stance> — <route, evidence or objection>

``lib/systemize/normalize.py`` reads those lines out of a posted comment, and
``pr_watch.py --record-review`` reads them in the text it is about to post
(#1602). The line grammar lives here once. What each does with a line is its own:
systemize skips quotations, lenses the receipt does not name and repeated ids, and
the refusal skips none of those.

Stdlib only, plus ``markdown_fences``: ``pr_watch.py`` has no dependencies.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import markdown_fences

STANCES = ("accept", "dispute-evidence", "dispute-concern")
_LINE = re.compile(
    r"^[ \t]*(?:[-*][ \t]+)?`?(?P<lens>[A-Za-z0-9_.-]+)(?: R(?P<round>[1-9][0-9]*))? F(?P<n>[1-9][0-9]*)"
    r"(?: (?P<severity>[A-Za-z0-9-]+))?(?: (?P<regression>(?i:regression)))?"
    r": (?P<stance>(?i:accept|dispute-evidence|dispute-concern))"
    r"(?=[ :—`]|$)(?P<rest>[^\n]*)$",
    re.MULTILINE,
)
# Emphasis and code marks are dropped before the route is read, so `_recorded_` and
# `**record** route` read as the words they show. What may still stand between the
# stance and the route's first word: spaces, dashes, a colon, an opening bracket.
_MARKS = re.compile(r"[*_`]")
_RECORD_ROUTE = re.compile(r"[\s:\-–—(\[]*record(?:ed\b|[ -]route\b)", re.IGNORECASE)


def unfenced(prose: str) -> str:
    """``prose`` without its fenced blocks and HTML comments.

    ``markdown_fences`` says which lines those are; an unclosed fence or comment
    runs to the end.
    """
    return "\n".join(line.visible for line in markdown_fences.scan(prose.split("\n")))


def typed_lines(prose: str) -> Iterator[re.Match[str]]:
    """Each typed disposition line in ``prose``, outside fences and HTML comments.

    A line inside a blockquote does not match either: all three are quotations.
    """
    return _LINE.finditer(unfenced(prose.replace("\r\n", "\n")))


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


def finding_name(line: re.Match[str]) -> str:
    """``<lens> [R<k>] F<n>``, as the line names its finding."""
    tag = f" R{line['round']}" if line["round"] else ""
    return f"{line['lens']}{tag} F{line['n']}"


def recorded_findings(prose: str) -> list[str]:
    """Every finding a typed line in ``prose`` records, for a gate that must miss none.

    :func:`typed_lines` skips quotations by a reading of Markdown that can hide a
    line GitHub shows: a ``<!--`` inside a code span hides every line after it. A
    count can live with that and a refusal cannot, so this reads the text both ways,
    as written and with fences and comments cut out, and takes a line either one
    finds. A line quoted in a fence or a comment is therefore named too. One quoted
    with ``>`` is not: it does not match the grammar.
    """
    lines = [*_LINE.finditer(prose.replace("\r\n", "\n")), *typed_lines(prose)]
    return list(dict.fromkeys(finding_name(line) for line in lines if takes_record_route(line)))
