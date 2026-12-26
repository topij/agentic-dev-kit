## A process whose main thread exited counts as running; the smoke runner's rows and aborts say why a stop ended

Gate semantics and report text (#1591, #1592, #1601). Refresh
`lib/subprocess_runner.py` and `tests/test_process_group_stop.py` together, and
`runtime_smoke.py` with `tests/test_runtime_smoke.py` where you carry them.

- On Linux, `group_has_live_member` now answers `True` for a group member that reads
  `Z` in `/proc/<pid>/stat` with more than one thread: its main thread has exited and
  others run. It answered "no live member" before, so a group stop could end early and
  a lane launch could pass as clean with that process running. `stop_group` now goes on
  to SIGKILL for it, and `launch_lane.py` fails the launch and stops it, as for any
  other member left behind. A zombie whose `stat` has no thread count raises
  `GroupObserverUnavailable`; a test that stubs `/proc` must give its zombies all the
  fields up to the 20th.
- `test_process_group_stop.py`'s guard now also refuses the string `"killpg"` and any
  `os.kill` in the engines it covers, except a call with a positive literal pid and the
  one in `launch_lane.py`'s `signal_current_lineage`. If you signal a single process
  from one of those engines, add its function to `REVIEWED_KILLS`.
- A `runtime_smoke.py` row whose group was not shown stopped after a refused signal
  ends its `error` with `; a signal to the group was refused`. Match the start of
  that text, not all of it.
- When the stop of an interrupted or failed smoke run itself raises, the run still
  exits 4 and its one stderr line says `the stop failed, so clients may still be
  running: <Type>: <message>`. It ended in a traceback before.
