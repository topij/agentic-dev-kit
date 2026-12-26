## A process whose main thread exited counts as running; the smoke runner's rows and aborts say why a stop ended

BREAKING (gate semantics and report text, #1591, #1592, #1601). Refresh
`lib/subprocess_runner.py` and `tests/test_process_group_stop.py` together, and
`runtime_smoke.py` with `tests/test_runtime_smoke.py` where you carry them.

- On Linux, `group_has_live_member` now answers `True` for a group member that reads
  `Z` in `/proc/<pid>/stat` with more than one thread: its main thread has exited and
  others run. It answered "no live member" before, so a group stop could end early and
  a lane launch could pass as clean with that process running. `stop_group` now waits
  for it, and sends SIGKILL if it outlives SIGTERM's grace. `launch_lane.py` fails the
  launch and stops it, as for any other member left behind. A zombie of that
  group whose `stat` has no thread count raises `GroupObserverUnavailable`, unless
  another member is seen running first; a test that stubs `/proc` must give its zombies
  all the fields up to the 20th.
- `test_process_group_stop.py`'s guard now also refuses, in the Python engines it
  covers, the string `"killpg"` and an `os.kill` whose pid is not a positive literal, in
  the spellings its tests list. If you signal a single process from one of those
  engines, add a pair for each call to `REVIEWED_KILLS`, in source order: its function,
  and the call as `ast.unparse` prints it. `reconcile_sessions.sh` is read as text: any
  `os.kill` in it fails, `REVIEWED_KILLS` does not apply, and other spellings are not
  seen.
- A `runtime_smoke.py` row whose group was not shown stopped after a refused signal
  ends its `error` with `; a signal to the group was refused`. Match the start of
  that text, not all of it.
- When the stop of an interrupted or failed smoke run itself raises, the run still
  exits 4 and its one stderr line says `the stop failed, so clients may still be
  running: <Type>: <message>`. It ended in a traceback before.
