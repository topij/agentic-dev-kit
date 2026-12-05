## Reconcile's bounded runner stops its process group through the shared runner

CHANGED (#1508). `reconcile_sessions.sh` now imports `lib/subprocess_runner.py` from
the `lib/` beside it, so refresh the two together, with
`tests/test_reconcile_sessions.py` and `tests/test_process_group_stop.py`. Without the
runner, every bounded `gh` and `git` read exits 127 and names the missing module.

BREAKING (argument positions): `_bounded_run`'s embedded Python now takes the `lib/`
path as its first argument. A test or wrapper that fakes `python3` and matches
`_bounded_run`'s arguments by position must now read the seconds at `$4` and the
command at `$5`.

- A group signal refused with `EPERM` no longer escapes as a traceback. The run
  keeps the command's status. If the group may still hold a live member, stderr
  says `[reconcile] warning: process group <pgid> refused a signal …`.
- `test_process_group_stop.py` now fails if `reconcile_sessions.sh` names `killpg`
  anywhere, comments included.
