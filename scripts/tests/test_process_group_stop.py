"""lib/subprocess_runner.py's process-group stop, and the engines held to it (#1508).

A group's id is its leader's pid, safe to signal or probe only while the leader is
unreaped. The real-process tests below hold a leader unreaped the way the engines do
and check the stop against real signals; the rest pin the EPERM rule, the two
member readers, and that no moved engine signals a group itself.
"""

from __future__ import annotations

import ast
import errno
import os
import platform
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _repo_layout import engine_dir  # noqa: E402

ENGINE_DIR = engine_dir(Path(__file__))
sys.path.insert(0, str(ENGINE_DIR / "lib"))

import subprocess_runner as sr  # noqa: E402

# The Python engines moved onto the shared stop. `reconcile_sessions.sh`, whose
# Python is embedded in shell, has its own check below.
MOVED_SITES = ("review_eval.py", "launch_lane.py", "runtime_smoke.py")


def _listed(pid: int) -> bool:
    """Whether `ps` lists `pid`; it lists a zombie until it is reaped."""
    out = subprocess.run(["ps", "-o", "pid=", "-p", str(pid)], capture_output=True, text=True).stdout
    return out.strip() == str(pid)


def _state(pid: int) -> str:
    return subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()


def _gone(pid: int, wait: float = 15.0) -> bool:
    """Exited: no such process, or a zombie only its new parent's reap is owed."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not _listed(pid) or _state(pid).startswith("Z"):
            return True
        time.sleep(0.1)
    return False


def _start(script: str) -> subprocess.Popen:
    return subprocess.Popen(["bash", "-c", script], start_new_session=True)


def _await_exit(process: subprocess.Popen) -> None:
    assert sr.exited_unreaped(process.pid, 15)
    assert _listed(process.pid)  # observed, not reaped


# ------------------------------------------------------------ real processes


def test_a_held_zombie_leader_alone_is_no_live_member(tmp_path) -> None:
    leader = _start("exit 0")
    try:
        _await_exit(leader)
        assert sr.group_has_live_member(leader.pid) is False
    finally:
        leader.wait()


def test_a_member_the_exited_leader_left_behind_is_live(tmp_path) -> None:
    pid_file = tmp_path / "member"
    leader = _start(f"sleep 300 & echo $! > {pid_file}; exit 0")
    try:
        _await_exit(leader)
        assert sr.group_has_live_member(leader.pid) is True
        assert sr.signal_group(leader.pid, signal.SIGKILL) == sr.GROUP_SIGNALLED
        assert sr.wait_group_empty(leader.pid, 15)
        assert _gone(int(pid_file.read_text()))
    finally:
        leader.wait()


# `exit`, which ends the calling thread alone; libc's `_exit` ends the whole process.
SYS_EXIT = {"x86_64": 60, "aarch64": 93}


@pytest.mark.skipif(not sys.platform.startswith("linux") or platform.machine() not in SYS_EXIT,
                    reason="probes Linux's /proc, by syscall number")
def test_a_process_whose_main_thread_exited_is_live_while_another_runs() -> None:
    """The kernel's own answer, not a stub's: such a process reads `Z` and is running (#1591)."""
    leader = subprocess.Popen([sys.executable, "-c", (
        "import ctypes, threading, time\n"
        "threading.Thread(target=time.sleep, args=(300,)).start()\n"
        f"ctypes.CDLL(None).syscall({SYS_EXIT[platform.machine()]}, 0)\n")], start_new_session=True)
    try:
        stat = Path(f"/proc/{leader.pid}/stat")
        deadline = time.monotonic() + 15
        while (state := stat.read_bytes().rpartition(b")")[2].split()[0]) != b"Z":
            assert time.monotonic() < deadline, f"the main thread's exit left the process in state {state!r}"
            time.sleep(0.05)
        assert not sr.exited_unreaped(leader.pid, 0)  # running: it has no exit to wait for
        assert sr.group_has_live_member(leader.pid) is True
        assert sr.stop_group(leader.pid, grace=10) == sr.GroupStop(stopped=True)
    finally:
        leader.kill()
        leader.wait()


def test_the_stop_waits_for_the_group_not_its_leader(tmp_path) -> None:
    """The leader dies on SIGTERM; a descendant ignores it, so only SIGKILL ends it.
    The leader stays unreaped through the stop, and is reaped by the caller after."""
    pid_file = tmp_path / "descendant"
    leader = _start(f"(trap '' TERM; sleep 300 & echo $! > {pid_file}; wait) & wait")
    try:
        deadline = time.monotonic() + 15
        while not pid_file.exists() or not pid_file.read_text().strip():
            assert time.monotonic() < deadline
            time.sleep(0.05)
        started = time.monotonic()
        result = sr.stop_group(leader.pid, grace=1)
        assert result == sr.GroupStop(stopped=True)
        assert time.monotonic() - started >= 1  # SIGTERM's grace ran out first
        assert _listed(leader.pid)
        assert _gone(int(pid_file.read_text()))
    finally:
        leader.wait()
    assert leader.returncode == -signal.SIGTERM


def test_a_group_that_empties_on_sigterm_gets_no_sigkill(tmp_path, monkeypatch) -> None:
    sent: list[int] = []
    killpg = os.killpg

    def recording(pgid: int, signum: int) -> None:
        sent.append(signum)
        killpg(pgid, signum)

    leader = _start("sleep 300")
    monkeypatch.setattr(os, "killpg", recording)
    try:
        assert sr.stop_group(leader.pid, grace=10) == sr.GroupStop(stopped=True)
    finally:
        leader.wait()
    assert signal.SIGKILL not in sent and sent[0] == signal.SIGTERM


# ------------------------------------------------------------ the EPERM rule


def _killpg_answering(monkeypatch, error: type[OSError] | None) -> list[int]:
    sent: list[int] = []

    def answer(_pgid: int, signum: int) -> None:
        sent.append(signum)
        if error is not None:
            raise error(errno.EPERM if error is PermissionError else errno.ESRCH, "refused")

    monkeypatch.setattr(os, "killpg", answer)
    return sent


@pytest.mark.parametrize(("error", "outcome"), [(None, sr.GROUP_SIGNALLED),
                                                (ProcessLookupError, sr.GROUP_GONE),
                                                (PermissionError, sr.GROUP_DENIED)])
def test_signal_group_names_each_answer(monkeypatch, error, outcome) -> None:
    _killpg_answering(monkeypatch, error)
    assert sr.signal_group(424242, signal.SIGTERM) == outcome


def test_a_refusal_with_no_live_member_is_a_stopped_group(monkeypatch) -> None:
    """macOS refuses a group of zombies alone (#1238): nothing is left, and no escalation."""
    sent = _killpg_answering(monkeypatch, PermissionError)
    monkeypatch.setattr(sr, "group_has_live_member", lambda _pgid: False)
    assert sr.stop_group(424242, grace=0.1) == sr.GroupStop(stopped=True)
    assert sent == [signal.SIGTERM]


def test_a_refusal_with_a_live_member_ends_the_stop_denied(monkeypatch) -> None:
    """A member of another owner: the stop does not claim it, and the caller decides."""
    sent = _killpg_answering(monkeypatch, PermissionError)
    monkeypatch.setattr(sr, "group_has_live_member", lambda _pgid: True)
    assert sr.stop_group(424242, grace=0.1) == sr.GroupStop(stopped=False, denied=True)
    assert sent == [signal.SIGTERM]


def test_a_group_that_outlives_sigkill_is_not_stopped(monkeypatch) -> None:
    sent = _killpg_answering(monkeypatch, None)
    monkeypatch.setattr(sr, "group_has_live_member", lambda _pgid: True)
    assert sr.stop_group(424242, grace=0.1) == sr.GroupStop(stopped=False)
    assert sent == [signal.SIGTERM, signal.SIGKILL]


# An observer that says it cannot list the group, and a listing that raises a raw
# OSError (``/proc``'s ``iterdir`` at EMFILE, say), are the same answer to a stop.
UNLISTABLE = ["unavailable", "raw-oserror"]


def _observer_unavailable(monkeypatch, failure: str = "unavailable") -> None:
    def unavailable(pgid):
        if failure == "unavailable":
            raise sr.GroupObserverUnavailable(f"cannot list process group {pgid}")
        raise OSError(errno.EMFILE, f"cannot list process group {pgid}")

    monkeypatch.setattr(sr, "group_has_live_member", unavailable)


@pytest.mark.parametrize("failure", UNLISTABLE)
def test_a_group_that_cannot_be_listed_is_escalated_and_not_claimed_stopped(monkeypatch, failure) -> None:
    """Fail closed: an unanswerable observer counts as a live member (#1516, round 1)."""
    sent = _killpg_answering(monkeypatch, None)
    _observer_unavailable(monkeypatch, failure)
    assert sr.stop_group(424242, grace=0.1) == sr.GroupStop(stopped=False)
    assert sent == [signal.SIGTERM, signal.SIGKILL]


@pytest.mark.parametrize("failure", UNLISTABLE)
def test_a_wait_on_a_group_that_cannot_be_listed_runs_out_its_timeout(monkeypatch, failure) -> None:
    # It neither returns at once nor raises, so a stop's SIGKILL waits for the grace.
    _observer_unavailable(monkeypatch, failure)
    started = time.monotonic()
    assert sr.wait_group_empty(424242, 0.3) is False
    assert time.monotonic() - started >= 0.3


@pytest.mark.parametrize("failure", UNLISTABLE)
def test_a_refusal_that_cannot_be_listed_is_denied_not_stopped(monkeypatch, failure) -> None:
    sent = _killpg_answering(monkeypatch, PermissionError)
    _observer_unavailable(monkeypatch, failure)
    assert sr.stop_group(424242, grace=0.1) == sr.GroupStop(stopped=False, denied=True)
    assert sent == [signal.SIGTERM]


def test_linux_without_proc_is_unavailable_not_a_probe(monkeypatch, tmp_path) -> None:
    """Linux signals a zombie, so a probe would count the held leader live forever."""
    sent = _killpg_answering(monkeypatch, None)
    monkeypatch.setattr(sr, "Path", lambda _path: tmp_path / "no-proc")
    monkeypatch.setattr(sr.sys, "platform", "linux")
    with pytest.raises(sr.GroupObserverUnavailable, match="/proc is not mounted"):
        sr.group_has_live_member(424242)
    assert sent == []


@pytest.mark.parametrize("pgid", [0, 1, -1])
@pytest.mark.parametrize("call", ["signal_group", "group_has_live_member", "stop_group", "wait_group_empty"])
def test_no_group_function_names_the_callers_own_group_or_inits(monkeypatch, call, pgid) -> None:
    """`killpg(0, ...)` signals the caller's own group (#1517); each refuses before any signal."""
    sent = _killpg_answering(monkeypatch, None)
    calls = {
        "signal_group": lambda: sr.signal_group(pgid, signal.SIGTERM),
        "group_has_live_member": lambda: sr.group_has_live_member(pgid),
        "stop_group": lambda: sr.stop_group(pgid, grace=0.1),
        "wait_group_empty": lambda: sr.wait_group_empty(pgid, 0.1),
    }
    with pytest.raises(ValueError, match="not a child's process group"):
        calls[call]()
    assert sent == []


@pytest.mark.parametrize("pgid", [0, 1, -1])
def test_the_proc_reader_refuses_the_callers_own_group_or_inits(tmp_path, monkeypatch, pgid) -> None:
    """Where `/proc` answers (Linux), the member reader never reaches `signal_group`'s
    guard, so its own guard is what refuses; a stubbed `/proc` runs that path on any host."""
    proc = _fake_proc(tmp_path / "proc", {700: b"700 (leader) S 1 700 700 0"})
    monkeypatch.setattr(sr, "Path", lambda _path: proc)
    with pytest.raises(ValueError, match="not a child's process group"):
        sr.group_has_live_member(pgid)


# ------------------------------------------------------------ member readers


# What /proc/self/mountinfo says of a /proc mounted with no hidepid option.
PROC_MOUNT = b"22 26 0:21 / /proc rw,nosuid,nodev,noexec,relatime shared:12 - proc proc rw\n"


def _fake_proc(root: Path, rows: dict[int, bytes], mountinfo: bytes | None = PROC_MOUNT) -> Path:
    (root / "self").mkdir(parents=True)
    (root / "self" / "stat").write_bytes(b"1 (self) S 0 1 1")
    if mountinfo is not None:
        (root / "self" / "mountinfo").write_bytes(
            b"26 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw\n" + mountinfo)
    (root / "sys").mkdir()
    for pid, stat in rows.items():
        (root / str(pid)).mkdir()
        (root / str(pid) / "stat").write_bytes(stat)
    return root


def _zombie(pid: int, pgid: int, threads: int = 1) -> bytes:
    """A zombie's `stat` up to its thread count, its 20th field."""
    return f"{pid} (zombie) Z 1 {pgid} {pgid} 0 -1 0 0 0 0 0 0 0 0 0 20 0 {threads}".encode()


def test_the_proc_reader_counts_live_members_of_the_group_only(tmp_path) -> None:
    proc = _fake_proc(tmp_path / "proc", {
        700: _zombie(700, 700),
        701: b"701 (a ) S 700 (x) R 700 700 700 0",  # a name holding ") " and spaces
        702: b"702 (dead) X 700 700 700 0",
        703: b"703 (other) S 1 703 703 0",
        710: _zombie(710, 710),
    })
    assert sr._proc_has_live_member(proc, 700) is True
    assert sr._proc_has_live_member(proc, 703) is True
    assert sr._proc_has_live_member(proc, 710) is False
    assert sr._proc_has_live_member(proc, 999) is False


def test_a_dead_process_is_no_live_member(tmp_path) -> None:
    """`X`, read where no live member of the group answers first."""
    proc = _fake_proc(tmp_path / "proc", {700: _zombie(700, 700), 702: b"702 (dead) X 700 700 700 0"})
    assert sr._proc_has_live_member(proc, 700) is False


@pytest.mark.parametrize(("threads", "live"), [(0, False), (1, False), (2, True)])
def test_a_zombie_with_threads_still_running_is_live(tmp_path, threads, live) -> None:
    """A leader whose main thread exited reads `Z` while its other threads run (#1591).
    A process that has wholly exited counts itself alone, or nothing once released."""
    proc = _fake_proc(tmp_path / "proc", {700: _zombie(700, 700), 701: _zombie(701, 700, threads)})
    assert sr._proc_has_live_member(proc, 700) is live


@pytest.mark.parametrize("stat", [b"701 (member) Z 1 700 700 0", _zombie(701, 700) + b"x"])
def test_a_zombie_whose_thread_count_cannot_be_read_is_unknown(tmp_path, stat) -> None:
    proc = _fake_proc(tmp_path / "proc", {700: _zombie(700, 700), 701: stat})
    with pytest.raises(sr.GroupObserverUnavailable, match="701"):
        sr._proc_has_live_member(proc, 700)


def test_a_proc_listing_that_fails_is_unavailable_not_a_raw_oserror(tmp_path, monkeypatch) -> None:
    """An `iterdir` that fails (EMFILE, say) did not answer; it says so as the observer's
    own error, which a caller handling only that type catches (#1517)."""
    proc = _fake_proc(tmp_path / "proc", {700: b"700 (leader) S 1 700 700 0"})
    real_iterdir = Path.iterdir

    def failing(self):
        if self == proc:
            raise OSError(errno.EMFILE, "Too many open files")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", failing)
    with pytest.raises(sr.GroupObserverUnavailable, match="Too many open files"):
        sr._proc_has_live_member(proc, 700)
    monkeypatch.setattr(sr, "Path", lambda _path: proc)
    with pytest.raises(sr.GroupObserverUnavailable):
        sr.group_has_live_member(700)


# A /proc mounted hidepid leaves another owner's process unreadable (1, `noaccess`)
# or out of the listing (2, `invisible`; 4, `ptraceable`, which hides what the caller
# cannot ptrace), so nothing read from it shows a group empty (#1520). Older kernels print the number, newer ones the name,
# and either may sit in the mount's or the superblock's options.
@pytest.mark.parametrize("line", [
    b"22 26 0:21 / /proc rw,relatime shared:12 - proc proc rw,hidepid=2\n",
    b"22 26 0:21 / /proc rw,relatime shared:12 - proc proc rw,hidepid=invisible\n",
    b"22 26 0:21 / /proc rw,relatime shared:12 - proc proc rw,hidepid=noaccess,gid=4\n",
    b"22 26 0:21 / /proc rw,relatime shared:12 - proc proc rw,hidepid=1\n",
    b"22 26 0:21 / /proc rw,relatime shared:12 - proc proc rw,hidepid=ptraceable\n",
    b"22 26 0:21 / /proc rw,relatime,hidepid=2 shared:12 - proc proc rw\n",
    # Of several mounts on /proc, the line order does not say which one a path
    # reaches: a mount moved over another keeps its earlier place. So a hidepid line
    # is refused wherever it is listed.
    PROC_MOUNT + b"40 26 0:30 / /proc rw,relatime - proc proc rw,hidepid=2\n",
    b"40 26 0:30 / /proc rw,relatime - proc proc rw,hidepid=2\n" + PROC_MOUNT,
])
def test_a_proc_mounted_hidepid_is_unavailable_not_empty(tmp_path, monkeypatch, line) -> None:
    proc = _fake_proc(tmp_path / "proc", {700: _zombie(700, 700)}, mountinfo=line)
    with pytest.raises(sr.GroupObserverUnavailable, match="hidepid"):
        sr._proc_has_live_member(proc, 700)
    monkeypatch.setattr(sr, "Path", lambda _path: proc)
    assert sr.wait_group_empty(700, 0.2) is False


@pytest.mark.parametrize("line", [
    PROC_MOUNT,
    b"22 26 0:21 / /proc rw,relatime shared:12 - proc proc rw,hidepid=0\n",
    b"22 26 0:21 / /proc rw,relatime shared:12 - proc proc rw,hidepid=off,subset=pid\n",
    # hidepid on a /proc mounted elsewhere says nothing of the one read.
    PROC_MOUNT + b"41 26 0:31 / /srv/proc rw - proc proc rw,hidepid=2\n",
])
def test_a_proc_that_hides_nothing_is_read(tmp_path, line) -> None:
    proc = _fake_proc(tmp_path / "proc", {700: _zombie(700, 700)}, mountinfo=line)
    assert sr._proc_has_live_member(proc, 700) is False


@pytest.mark.parametrize("mountinfo", [None, b"", b"26 1 8:1 / /srv rw - ext4 /dev/sda2 rw\n"])
def test_a_proc_whose_mount_cannot_be_read_is_unavailable(tmp_path, mountinfo) -> None:
    """No mountinfo, or no line for /proc in it: whether hidepid hides members is unknown."""
    proc = _fake_proc(tmp_path / "proc", {700: _zombie(700, 700)}, mountinfo=None)
    if mountinfo is not None:
        (proc / "self" / "mountinfo").write_bytes(mountinfo)
    with pytest.raises(sr.GroupObserverUnavailable):
        sr._proc_has_live_member(proc, 700)


def _stat_reads(monkeypatch, proc: Path, on_read) -> None:
    """Run ``on_read(pid)`` before each read of ``proc/<pid>/stat``; it may raise."""
    real = Path.read_bytes

    def reading(self):
        if self.name == "stat" and self.parent.parent == proc:
            on_read(int(self.parent.name))
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", reading)


@pytest.mark.parametrize("error", [
    PermissionError(errno.EPERM, "Operation not permitted"),
    PermissionError(errno.EACCES, "Permission denied"),
    OSError(errno.EMFILE, "Too many open files"),
    OSError(errno.EIO, "Input/output error"),
])
def test_an_unreadable_stat_is_unknown_not_a_dead_process(tmp_path, monkeypatch, error) -> None:
    """Only ENOENT or ESRCH says an entry exited; any other failed read could hide a
    live member, so the answer is unknown (#1520)."""
    proc = _fake_proc(tmp_path / "proc", {
        700: _zombie(700, 700),
        701: b"701 (member) S 700 700 700 0",
    })

    def refuse(pid: int) -> None:
        if pid == 701:
            raise error

    _stat_reads(monkeypatch, proc, refuse)
    with pytest.raises(sr.GroupObserverUnavailable, match="701"):
        sr._proc_has_live_member(proc, 700)


def test_a_live_member_answers_even_beside_an_unreadable_entry(tmp_path, monkeypatch) -> None:
    proc = _fake_proc(tmp_path / "proc", {
        700: _zombie(700, 700),
        701: b"701 (hidden) S 700 700 700 0",
        702: b"702 (member) S 700 700 700 0",
    })

    def refuse(pid: int) -> None:
        if pid == 701:
            raise PermissionError(errno.EACCES, "Permission denied")

    _stat_reads(monkeypatch, proc, refuse)
    assert sr._proc_has_live_member(proc, 700) is True


# The last case has fields enough but no ')': counted from a missing one, its third
# field would be read as the group.
@pytest.mark.parametrize("stat", [b"", b"701 (truncated", b"701 (short) S", b"701 (x S 700 700 700 0"])
def test_a_stat_that_cannot_be_parsed_is_unknown(tmp_path, stat) -> None:
    proc = _fake_proc(tmp_path / "proc", {700: _zombie(700, 700), 701: stat})
    with pytest.raises(sr.GroupObserverUnavailable, match="701"):
        sr._proc_has_live_member(proc, 700)


@pytest.mark.parametrize("error", [FileNotFoundError, ProcessLookupError])
def test_an_entry_that_exited_during_the_scan_is_not_live(tmp_path, monkeypatch, error) -> None:
    proc = _fake_proc(tmp_path / "proc", {
        700: _zombie(700, 700),
        701: b"701 (member) S 700 700 700 0",
    })

    def exit_701(pid: int) -> None:
        if pid == 701:
            for path in sorted((proc / "701").iterdir()):
                path.unlink()
            (proc / "701").rmdir()
            raise error(errno.ENOENT if error is FileNotFoundError else errno.ESRCH, "gone")

    _stat_reads(monkeypatch, proc, exit_701)
    assert sr._proc_has_live_member(proc, 700) is False


def _fork_then_exit_during_scan(monkeypatch, proc: Path) -> None:
    """Member 701 forks 702 after the listing is taken, then exits before its own
    stat is read: the scan that listed the group sees neither (#1529)."""
    forked = []

    def fork_and_exit(pid: int) -> None:
        if pid == 701 and not forked:
            forked.append(702)
            (proc / "702").mkdir()
            (proc / "702" / "stat").write_bytes(b"702 (child) S 701 700 700 0")
            (proc / "701" / "stat").unlink()
            (proc / "701").rmdir()
            raise FileNotFoundError(errno.ENOENT, "gone")

    _stat_reads(monkeypatch, proc, fork_and_exit)


def test_a_member_forked_during_the_scan_is_found(tmp_path, monkeypatch) -> None:
    proc = _fake_proc(tmp_path / "proc", {
        700: _zombie(700, 700),
        701: b"701 (member) S 700 700 700 0",
    })
    _fork_then_exit_during_scan(monkeypatch, proc)
    assert sr._proc_has_live_member(proc, 700) is True


def _recorded_killpg(monkeypatch) -> list[int]:
    sent: list[int] = []
    monkeypatch.setattr(os, "killpg", lambda _pgid, signum: sent.append(signum))
    return sent


def test_a_member_forked_during_the_scan_does_not_end_the_stop_early(tmp_path, monkeypatch) -> None:
    """The stop reaches SIGKILL, and does not claim the group stopped, while the forked
    member runs (#1529)."""
    proc = _fake_proc(tmp_path / "proc", {
        700: _zombie(700, 700),
        701: b"701 (member) S 700 700 700 0",
    })
    _fork_then_exit_during_scan(monkeypatch, proc)
    monkeypatch.setattr(sr, "Path", lambda _path: proc)
    sent = _recorded_killpg(monkeypatch)
    assert sr.stop_group(700, grace=0.2) == sr.GroupStop(stopped=False)
    assert sent == [signal.SIGTERM, signal.SIGKILL]


def test_a_group_confirmed_empty_ends_the_stop_after_sigterm(tmp_path, monkeypatch) -> None:
    proc = _fake_proc(tmp_path / "proc", {
        700: _zombie(700, 700),
        800: b"800 (other) S 1 800 800 0",
    })
    monkeypatch.setattr(sr, "Path", lambda _path: proc)
    sent = _recorded_killpg(monkeypatch)
    assert sr.stop_group(700, grace=5) == sr.GroupStop(stopped=True)
    assert sent == [signal.SIGTERM]


def test_a_listing_that_never_settles_is_unavailable(tmp_path, monkeypatch) -> None:
    """A new pid in every listing never confirms an empty answer; past the bound the
    observer says it cannot answer rather than call the group empty."""
    proc = _fake_proc(tmp_path / "proc", {700: _zombie(700, 700)})
    real_iterdir = Path.iterdir
    spawned = iter(range(5000, 6000))

    def growing(self):
        if self == proc:
            pid = next(spawned)
            (proc / str(pid)).mkdir()
            (proc / str(pid) / "stat").write_bytes(f"{pid} (busy) S 1 {pid} {pid} 0".encode())
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", growing)
    with pytest.raises(sr.GroupObserverUnavailable, match="settle"):
        sr._proc_has_live_member(proc, 700)


def test_a_listing_with_unrelated_churn_that_settles_answers(tmp_path, monkeypatch) -> None:
    proc = _fake_proc(tmp_path / "proc", {700: _zombie(700, 700)})
    real_iterdir = Path.iterdir
    spawned = iter([5000, 5001])

    def churning(self):
        pid = next(spawned, None) if self == proc else None
        if pid is not None:
            (proc / str(pid)).mkdir()
            (proc / str(pid) / "stat").write_bytes(f"{pid} (busy) S 1 {pid} {pid} 0".encode())
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", churning)
    assert sr._proc_has_live_member(proc, 700) is False


def _ps_listing(monkeypatch, stdout: str, returncode: int = 0) -> None:
    monkeypatch.setattr(sr, "run_result", lambda argv, **_kw: sr.Completed(returncode, stdout, "ps: no"))


@pytest.mark.parametrize(("listing", "live"), [
    ("  700   700 Z\n  701   700 Z+\n  800   800 S\n", False),
    ("  700   700 Z\n  701   700 S+\n", True),
    ("  7000  7000 S\n  700  7001 S\n", False),  # neither row is group 700
])
def test_the_ps_reader_counts_non_zombie_rows_of_the_group(monkeypatch, listing, live) -> None:
    _ps_listing(monkeypatch, listing)
    assert sr._ps_has_live_member(700) is live


def test_a_ps_that_fails_is_unavailable_not_empty(monkeypatch) -> None:
    _ps_listing(monkeypatch, "", returncode=1)
    with pytest.raises(sr.GroupObserverUnavailable):
        sr._ps_has_live_member(700)


@pytest.mark.skipif(Path("/proc/self/stat").is_file(), reason="Linux reads /proc, not the probe")
def test_without_proc_only_a_refused_probe_asks_ps(monkeypatch) -> None:
    asked: list[int] = []
    monkeypatch.setattr(sr, "_ps_has_live_member", lambda pgid: asked.append(pgid) or True)
    for error, live in ((None, True), (ProcessLookupError, False)):
        _killpg_answering(monkeypatch, error)
        assert sr.group_has_live_member(700) is live
    assert asked == []
    _killpg_answering(monkeypatch, PermissionError)
    assert sr.group_has_live_member(700) is True and asked == [700]


# ------------------------------------------------------------ exit observer


@pytest.mark.skipif(not hasattr(select, "kqueue"), reason="no kqueue here")
@pytest.mark.parametrize(("code", "outcome"), [(errno.ESRCH, True), (errno.EPERM, sr.GroupObserverUnavailable)])
def test_a_kqueue_error_event_is_an_exit_only_when_it_says_no_such_process(monkeypatch, code, outcome) -> None:
    class Event:
        flags, data, fflags = select.KQ_EV_ERROR, code, 0

    class Queue:
        def control(self, changes, max_events, timeout):
            return [Event()]

        def close(self):
            pass

    monkeypatch.delattr(os, "waitid", raising=False)
    monkeypatch.setattr(select, "kqueue", Queue)
    if outcome is True:
        assert sr.exited_unreaped(os.getpid(), 1) is True
    else:
        with pytest.raises(outcome):
            sr.exited_unreaped(os.getpid(), 1)


@pytest.mark.skipif(not hasattr(os, "waitid"), reason="no waitid here")
def test_a_waitid_that_fails_is_unavailable_not_a_raw_oserror(monkeypatch) -> None:
    """``os.waitid`` on a pid that is not this process's child raises ECHILD (#1520)."""
    def failing(*_args):
        raise ChildProcessError(errno.ECHILD, "No child processes")

    monkeypatch.setattr(os, "waitid", failing)
    with pytest.raises(sr.GroupObserverUnavailable, match="No child processes"):
        sr.exited_unreaped(4242, 1)


@pytest.mark.skipif(not hasattr(select, "kqueue"), reason="no kqueue here")
@pytest.mark.parametrize("where", ["kqueue", "control"])
def test_a_kqueue_that_fails_is_unavailable_not_a_raw_oserror(monkeypatch, where) -> None:
    class Queue:
        def __init__(self):
            if where == "kqueue":
                raise OSError(errno.EMFILE, "Too many open files")

        def control(self, changes, max_events, timeout):
            raise OSError(errno.ENOMEM, "Cannot allocate memory")

        def close(self):
            pass

    monkeypatch.delattr(os, "waitid", raising=False)
    monkeypatch.setattr(select, "kqueue", Queue)
    with pytest.raises(sr.GroupObserverUnavailable, match="Too many open files|Cannot allocate memory"):
        sr.exited_unreaped(os.getpid(), 1)


# ------------------------------------------- the one killpg, and no os.kill of a group


def _killpg_references(tree: ast.AST) -> list[int]:
    """Lines naming `killpg` in any form: `os.killpg`, an alias of it, an import, or the
    whole string `"killpg"`, which is what `getattr` takes."""
    return [node.lineno for node in ast.walk(tree) if _names(node, "killpg")]


def _names(node: ast.AST, name: str) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == name
            or isinstance(node, ast.Name) and node.id == name
            or isinstance(node, ast.Constant) and node.value == name
            or isinstance(node, ast.ImportFrom) and any(alias.name == name for alias in node.names))


def _kill_references(tree: ast.AST) -> list[tuple[str, str]]:
    """Each mention of a `kill` that may take a pid, as (enclosing function, its
    `ast.unparse` text), in source order.

    `os.kill` signals a group when its pid is 0 or negative, which only a positive
    literal rules out by itself. So every form `_names` matches counts, on any receiver,
    and a star import does, except a call with a positive literal pid and a call with no
    argument at all, which is `Popen.kill`.
    """
    found: list[tuple[str, str]] = []

    def visit(node: ast.AST, function: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.Call) and _names(node.func, "kill"):
            pid = node.args[0] if node.args else None
            one_process = isinstance(pid, ast.Constant) and type(pid.value) is int and pid.value > 0
            if not one_process and (node.args or node.keywords):
                found.append((function, ast.unparse(node)))
            children = [*node.args, *node.keywords]
            if isinstance(node.func, ast.Attribute):
                children.append(node.func.value)
        else:
            star = isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names)
            if star or _names(node, "kill"):
                found.append((function, ast.unparse(node)))
            children = list(ast.iter_child_nodes(node))
        for child in children:
            visit(child, function)

    visit(tree, "")
    return found


# What `_kill_references` returns for each moved engine that has any: a pair for each
# call, in source order. Each pid was read by hand to name a single process:
# - launch_lane.py: the pids `ps` or `/proc` listed for the launch's nonce.
REVIEWED_KILLS = {"launch_lane.py": [("signal_current_lineage", "os.kill(pid, signum)")]}


@pytest.mark.parametrize("site", MOVED_SITES)
def test_a_moved_engine_never_signals_a_group_itself(site) -> None:
    path = ENGINE_DIR / site
    # This file ships with the runner; `review_eval.py` is repo-only, so an
    # adopter's tree lacks it. An absent file calls nothing, so
    # skipping it cannot hide a call.
    if not path.exists():
        pytest.skip(f"{site} is not installed here")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    assert _killpg_references(tree) == [], f"{site} names killpg; stop a group through subprocess_runner"
    assert _kill_references(tree) == REVIEWED_KILLS.get(site, []), \
        f"{site}: each mention of `kill` that may take a pid needs a REVIEWED_KILLS pair, and each pair a mention"


def test_reconcile_sessions_never_names_killpg_or_os_kill() -> None:
    """Its Python is embedded in shell, which `ast` cannot parse, so the whole text is read.

    A text match, not a parse. A comment naming `killpg` fails it too, and so does any
    `os.kill`, whatever its pid. `REVIEWED_KILLS` does not reach it, and it sees neither
    `kill` imported by name nor `getattr(os, "kill")`.
    """
    text = (ENGINE_DIR / "reconcile_sessions.sh").read_text(encoding="utf-8")
    for name in ("killpg", "os.kill"):
        assert name not in text, f"reconcile_sessions.sh names {name}; stop a group through subprocess_runner"


def test_the_runner_calls_killpg_in_signal_group_alone() -> None:
    tree = ast.parse((ENGINE_DIR / "lib" / "subprocess_runner.py").read_text(encoding="utf-8"))
    owners = [node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
              and _killpg_references(node)]
    assert owners == ["signal_group"]
    assert len(_killpg_references(tree)) == 1
    assert _kill_references(tree) == []


@pytest.mark.parametrize("source", [
    "import os\nos.killpg(1, 9)", "from os import killpg\nkillpg(1, 9)", "import os\nk = os.killpg\nk(1, 9)",
    'import os\ngetattr(os, "killpg")(5, 9)', "import os as o\no.killpg(5, 9)",
])
def test_the_guard_sees_each_spelling_of_killpg(source) -> None:
    assert _killpg_references(ast.parse(source))


@pytest.mark.parametrize("source", [
    "os.kill(-5, 9)", "os.kill(0, 9)", "os.kill(pid, 9)", "os.kill(pid=-5, sig=9)", "k = os.kill", "o.kill(-5, 9)",
    "k = o.kill", 'getattr(os, "kill")(-5, 9)', 'os.__dict__["kill"](-5, 9)', "from os import kill",
    "from os import *", "posix.kill(-5, 9)", "kill(-5, 9)", "os.kill(5, os.kill(-5, 9))", "helper(os.kill(-5, 9)).kill()",
])
def test_the_guard_sees_each_spelling_of_a_kill_that_may_name_a_group(source) -> None:
    assert _kill_references(ast.parse(source))


def test_the_guard_passes_a_signal_to_one_process() -> None:
    assert _kill_references(ast.parse("os.kill(5, 9)\nprocess.kill()\nself.process.kill()")) == []
