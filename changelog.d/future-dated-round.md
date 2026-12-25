## A future-dated file no longer keeps a finished review round or scratch folder

CHANGED (gate semantics): when `sweep_scratch.py --finish-review-round` or
`session_cleanup.py apply` retires a folder by its receipt, a timestamp later than the
clock is now ignored. Before, one file a test had dated ahead kept the whole folder as
`in-grace: modified 0m ago, inside the 0m grace window` until that date arrived.

- Every other keeper still applies: a registered worktree, a git dir something outside
  depends on, an unreadable path.
- As before, end every process that writes to the folder first. A write during the check
  is not reliably detected.
- The age sweep (`--apply --older-than`) is unchanged: it still keeps a future-dated entry.

Refresh `scripts/sweep_scratch.py` and its tests. If a folder of yours was kept for this
reason, run its preview and apply again after the refresh. Do not reset the file's timestamp.
