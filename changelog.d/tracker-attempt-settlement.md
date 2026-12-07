## Triage recover: retire a stuck or finished run that filed tracker tickets

FIXED — gate semantics: Refresh `lib/triage/recovery.py` and the shared
`triage-friction-log/recovery.md`. `retire-merged-sweep-state` (from
`triage-merged-sweep-retire`) and `retire-terminal-invalid-state` never matched a run
that filed at least one tracker ticket. They paired each top-level tracker `attempting`
entry with its answer by `intent_digest`, which the engine's tracker attempts never
carry, so `recover` refused such a state with `captured state is valid; recovery
refused` and `resume` waited on `reconciliation` for good. They now pair a tracker
attempt by `candidate_id` and `proposal_digest`. States already on disk need no change:
after the refresh, run `recover` interactively, with `--enable-github-forge` for a
stuck sweep whose pull request merged, and approve the offered plan as before. A
tracker create that was answered `failed` or `ambiguous` and later reconciled still
leaves the run held.
