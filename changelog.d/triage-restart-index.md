## Triage: a restart from a recovery receipt reports its candidate index

- **report / return shape (#1575):** the result of a run restarted from a verified
  recovery receipt (`detail`: `verified recovery receipt replaced by reserved new
  state`) now carries the frozen snapshot's `candidate_index` instead of an empty
  list, and its `resume_action` follows the draft's phase: for a `reserved` draft,
  `resume with analysis bound to the frozen candidate index`. **What you must do:**
  read `candidate_index` and `resume_action` from a receipt-restart result the same
  way as from an ordinary `new` result.
