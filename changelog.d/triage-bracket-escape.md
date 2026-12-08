## Triage read-back: a square bracket Linear escapes no longer holds the run

CHANGED (gate semantics): a tracker read-back that differs from the approved payload
only in that a literal bracket pair `[…]` comes back escaped as `\[…\]` now verifies
instead of holding the operation as `ambiguous` (#1563). Linear's editor stores a bracket
that way whatever was sent. The rule relaxes only a pair nothing can give a meaning:
on one line, holding no bracket, backtick or backslash, followed by neither `(` nor
`[`, not a task-list box and not inside a URL, outside fenced code and inline code, in
a run of lines with no unclosed code span, no `<` and no line indented (after any list
or quote markers) by a tab or four spaces, in a body with no `]:`, no fence marker
outside a margin fence, no open HTML comment and no raw HTML block that can run past a
blank line. Anything else, including a lone escaped
bracket and every other escape, still has to match exactly. The list-layout rules
(bullet marker, one empty line before a list) apply as before.

Refresh `scripts/lib/triage/model.py` with
`docs/agentic-dev-kit/workflows/triage-friction-log/state-schema.md`,
`scripts/tests/test_triage_providers.py` and `scripts/tests/test_triage_engine.py`.
Change nothing in `config/dev-model.yaml` while a run is held: the run is bound to the
configuration's fingerprint. A run held for this difference alone verifies the existing
issue by its marker on the next `resume --enable-tracker`, with no second create and no
new approval.
