## Runtime smoke runner stops client groups through the shared runner; the runner refuses group 0 and 1

CHANGED (gate semantics and engine surface, #1517). Refresh `lib/subprocess_runner.py`,
`tests/test_process_group_stop.py`, and, where you carry them, `runtime_smoke.py` and
`tests/test_runtime_smoke.py` together.

- `signal_group`, `group_has_live_member`, `stop_group` and `wait_group_empty` raise
  `ValueError` for a process group id below 2. `os.killpg(0, ...)` signals the
  caller's own group, so a caller that passed 0 or 1 by mistake now fails instead of
  signalling itself or init.
- `group_has_live_member` raises `GroupObserverUnavailable` when listing `/proc`
  fails (`EMFILE`, say), where it raised a raw `OSError` before. A caller that caught
  only `OSError` there must also catch `GroupObserverUnavailable`.
- `runtime_smoke.py` imports `lib/subprocess_runner.py`, and its harness check
  refuses a run unless that file is also the revision's own bytes.
- In `runtime_smoke.py`, a client whose process group cannot be observed (`/bin/ps`
  failing on macOS, a raw `OSError` from the exit watch) no longer ends the whole run
  with no record. Its row fails with an `error` starting `cannot observe the client's
  process group`, the client's group is stopped as if it still had a live member,
  and the group stays registered, so an interrupt's or failure's stop reaches it
  again. A run that completes normally runs no such stop; the row's `error` records
  the group.
- `test_process_group_stop.py`'s guard now refuses an `os.killpg` call in
  `runtime_smoke.py`.
