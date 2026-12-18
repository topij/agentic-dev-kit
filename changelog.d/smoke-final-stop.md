## Runtime smoke runner stops what a completed run left registered, and names what it could not stop

Report shape (#1530). Refresh `runtime_smoke.py` and `tests/test_runtime_smoke.py`
together, where you carry them.

- A run that completes now ends with the same stop an interrupted or failed run does.
  It signals and reaps a client group whose worker could not observe it. This replaces
  the #1517 entry's "a run that completes normally runs no such stop".
- A group that still cannot be shown stopped is named on stderr: `runtime_smoke:
  completed; client process groups that outlived the stop: <pgid>, ...`. If you treat any
  stderr output of a completed run as a failure, allow for that line. The record, the
  row's `error`, stdout and the exit status are unchanged, and a run with nothing left
  registered prints nothing new.
- Such a stop can add about ten seconds to the end of the run. An interrupt that arrives
  during it is ignored: the record is already at `--out`.
