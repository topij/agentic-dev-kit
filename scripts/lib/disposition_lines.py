"""The typed disposition line, and the search for one that takes the record route.

A fallback panel's findings reach a pull request as one typed line each
(fallback-review-panel.md, *Typed dispositions*):

    <lens> [R<k>] F<n> <SEVERITY> [regression]: <stance> — <route, evidence or objection>

``LINE`` is that grammar. ``lib/systemize/normalize.py`` counts the lines of a posted
comment with it. :func:`recorded_findings` is what ``pr_watch.py --record-review``
refuses a disposition by (#1602). It shares the grammar's ``_FINDING`` part and nothing
else, because the two err in opposite directions: a count must not take in a quoted
line, and a refusal may, since its author can reword it.

Stdlib only: ``pr_watch.py`` has no dependencies.
"""

from __future__ import annotations

import re

STANCES = ("accept", "dispute-evidence", "dispute-concern")
_FINDING = (
    r"(?P<lens>[A-Za-z0-9_.-]+)(?: R(?P<round>[1-9][0-9]*))? F(?P<n>[1-9][0-9]*)"
    r"(?: (?P<severity>[A-Za-z0-9-]+))?(?: (?P<regression>(?i:regression)))?: "
)
LINE = re.compile(
    r"^[ \t]*(?:[-*][ \t]+)?`?" + _FINDING +
    r"(?P<stance>(?i:accept|dispute-evidence|dispute-concern))(?=[ :—`]|$)[^\n]*$",
    re.MULTILINE,
)
# An accepted finding whose route opens `recorded` or `record route`, whatever follows
# (`recorded: <path>`, `recorded on this PR`, `record route.`). What may stand between
# the stance and that word: spaces, dashes, a colon, an opening bracket, an underscore,
# and whole HTML comments (`<!-->` and `<!--->` are whole ones). The lookbehind and the
# atomic and possessive groups stop the search from backtracking through a long text.
_RECORDED = re.compile(
    r"(?<![A-Za-z0-9_.-])" + _FINDING +
    r"accept(?:(?><!---?>|<!--.*?-->)|[^\S\n]|[:\-–—(\[_])*+record(?:ed|_?[ -]_?route)(?!_*[A-Za-z0-9])",
    re.IGNORECASE | re.DOTALL,
)


def recorded_findings(prose: str) -> list[str]:
    """The findings ``prose`` records, each named once as ``<lens> [R<k>] F<n>``.

    The whole text is searched, with no step that decides which lines count. A
    quotation, a fence and an HTML comment are therefore searched like the rest. Each
    version in #1613's review that left one of those out also left out a line that a
    reader sees.

    Not found: a record clause further along, as in ``accept — fixed in abc1234; the
    rest recorded``, because past its first words a route is prose; a record in other
    words; and a route that starts on the next line.
    """
    found: dict[str, None] = {}
    for match in _RECORDED.finditer(re.sub(r"[*`]", "", prose)):
        tag = f" R{match['round']}" if match["round"] else ""
        found[f"{match['lens']}{tag} F{match['n']}"] = None
    return list(found)
