## Triage read-back: a square bracket Linear escapes no longer holds the run

CHANGED (gate semantics): a tracker read-back that differs from the approved payload
only in that a literal `[` or `]` outside code comes back as `\[` or `\]` now verifies
instead of holding the operation as `ambiguous` (#1563). Linear's editor stores a bracket
that way whatever was sent. Inside fenced code or an inline code span every byte still
has to match, as does any other escape, an escaped backslash before a bracket (`\\[`),
and a `\]` followed by `(`, `[` or `:`, which could close a link, an image or a
reference. A body that defines a link reference (`[label]: …`) relaxes no bracket. The
list-layout rules (bullet marker, one empty line before a list) apply as before.

Refresh `scripts/lib/triage/model.py` with
`docs/agentic-dev-kit/workflows/triage-friction-log/state-schema.md`,
`scripts/tests/test_triage_providers.py` and `scripts/tests/test_triage_engine.py`.
Change nothing in `config/dev-model.yaml` while a run is held: the run is bound to the
configuration's fingerprint. A run held for this difference alone verifies the existing
issue by its marker on the next `resume --enable-tracker`, with no second create and no
new approval.
