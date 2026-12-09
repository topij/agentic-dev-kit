## triage recover: a merged sweep whose run reconciled a tracker create is retired

CHANGED (gate semantics): `recover --enable-github-forge` now offers
`retire-merged-sweep-state` for a `forge-finalize` run whose tracker create was answered
`failed` or `ambiguous` and later reconciled to `verified` by `resume`. Until now such a
run's tracker `attempts` log was never settled, so the `#1474` stuck-sweep shape and the
`#1568` unsettled-watch shape both refused it as valid and named `resume`, which cannot
settle a merged pull request. The reconciled create counts only when its log entries
are consecutive and share one pairing key (the `intent_digest` when an entry carries
one, as the engine's tracker entries do not; otherwise `candidate_id` and
`proposal_digest`), and the identifier
read back is in `verified_tracker_identifiers`. The forge and git proofs are unchanged.
A finished run on the `retire-terminal-invalid-state` route keeps the strict rule.

If a held run is waiting on this, upgrade the kit, then run `recover --context
interactive --enable-github-forge` with an empty request. Check that its plan's
`merged_sweep_evidence` names your sweep commit, and approve its digest.
