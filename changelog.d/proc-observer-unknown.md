## The process-group observer reports unknown where `/proc` cannot show a group empty

`lib/subprocess_runner.py`'s `group_has_live_member` now raises
`GroupObserverUnavailable`, instead of answering "no live member", in these cases on
Linux:

- Any mount on `/proc` that `/proc/self/mountinfo` lists is `hidepid` with a value
  other than `0`/`off`, or `mountinfo` cannot be read or has no line for `/proc`. A
  `hidepid` mount that an unhidden one covers, a `gid=` exemption and a root caller
  are not considered: such a host fails closed as well.
- A `/proc/<pid>/stat` read fails with anything other than `ENOENT`/`ESRCH`, or reads
  too short to parse, and no live member was found.
- `/proc` gains a new pid in every one of `PROC_LISTINGS` successive listings. An
  empty answer now needs a second listing that adds no pid, so that a member forked
  during the scan is found.

`exited_unreaped` now raises `GroupObserverUnavailable` for an `OSError` from
`os.waitid`, `select.kqueue()` or its `control` call, `ECHILD` included, where it
used to raise the raw `OSError`.

What you see: on a host with `/proc` mounted `hidepid`, `launch_lane.py` fails a
launch whose child has exited with `cannot observe the child process group: … is mounted
hidepid=…`. `runtime_smoke.py` records `cannot observe the client's process group …`
as the run's error, and `stop_group` sends SIGKILL and returns
`GroupStop(stopped=False)`. To run lanes or the smoke runner there, remount `/proc`
without `hidepid`, or run them on another host. Code that caught only `OSError` from
`exited_unreaped` must catch `GroupObserverUnavailable` too. The engines shipped with
the kit already do.
