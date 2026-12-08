## Triage: retire a sweep merged while its engine watch was unsettled

CHANGED — gate semantics and report shape: Refresh `lib/triage/recovery.py`,
`lib/triage/engine.py`, `scripts/tests/test_finalize_triage.py`, and the shared
`triage-friction-log/recovery.md`, `finalize.md`, `engine-cli.md`,
`triage-friction-log.md` and `pr-watch.md`. A sweep pull request merged before a
finalize `resume` persisted the engine's review receipt left the run in
`forge-finalize` for good: every `resume` re-recorded its `pr-watch` `unsettled`, because
`pr_watch.py` counts a merged pull request's state as a merge blocker, and `recover`
refused the state as valid (#1568).

- `recover` with `--enable-github-forge` now reads the forge for a valid state whose only
  operation after the verified writes is a `pr-watch` left `unsettled`. Merged, and with
  git proving the sweep as for `retire-merged-sweep-state`, it offers that action. Not
  merged, it refuses as before and names `resume`. To make that call it now reads the
  pull request back for such a state, so a custom `ForgeProvider` must answer the
  `pull-request-read-back` authority action even for an ordinary wait on checks, or the
  forge-enabled `recover` refuses with `pull-request read-back failed`. Merged without git proof, it refuses
  with `sweep pull request merged while its watch was unsettled and its merged sweep is
  not proven; recovery refused` and names the forge-enabled `recover`, not `resume`.
- Without the forge, `recover` on such a state still refuses as valid, but its
  `resume_action` is now `resume; if the sweep pull request has already merged, rerun
  recover with the forge enabled (--enable-github-forge)` instead of `resume`. A caller
  that matches `resume_action` exactly must accept it.
- A finalize `resume` whose `pr-watch` retry reads the pull request back merged reports
  `waiting_on: reconciliation` (was `finalize`) and a `resume_action` naming `recover
  --enable-github-forge`. The recorded state is unchanged, so this is a property of that
  finalize result only: an invocation without `finalize: true`, or any entry that reads
  `waiting_on` from the state alone, still reports `finalize`. A scheduled caller that
  alerts on `reconciliation` alerts on each finalize run that reads the merge.
- The interactive flow (`finalize.md`) now runs one more finalize `resume` after
  `pr_watch.py` reports the sweep pull request converged, unless a result already names
  its `reviewed_head`, and calls it merge-ready only once a result names a
  `reviewed_head` equal to the pull request's head.
