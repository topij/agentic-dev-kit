## kit_doctor lite upgrade: a retried apply stages what an interrupted one copied

CHANGED — CLI output: Refresh `kit_doctor.py` and the shared `upgrade.md`. When an
apply stopped after copying files, the retry used to stage only what it took itself, so
the copied files were left unstaged; when the baseline already named the kit, the retry
printed `nothing to do:` and the copies were discarded with the task worktree. The
retry now prints a `stage:` line for every file the plan reads as unchanged that differs
from HEAD, and in the second case prints `nothing to record:` instead of `nothing to
do:`. A wrapper that matches `nothing to do:` to decide there is nothing to commit must
also treat `nothing to record:` as "commit the `stage:` paths".
