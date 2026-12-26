"""Run a command with a timeout and translate failures for engine CLI callers.

``run_stdout`` returns text stdout and raises for a non-zero exit. ``run_result``
(text) and ``run_bytes`` (bytes) return the exit code with the output instead, for
a caller whose answer is the exit code or whose content is bytes.

Every failure is a ``CommandError`` (a ``RuntimeError``), so a caller that only
needs "it did not work" catches one type. A caller that must treat the cases
differently catches the subclass: ``CommandTimedOut``, ``CommandUnavailable``
(the process could not start) or ``CommandFailed`` (it ran and exited non-zero;
raised by ``run_stdout`` only). A caller's own argument errors (a NUL byte in argv,
an empty argv, the wrong stdin type) are not translated, and ``run_stdout`` decodes as
it always has, so output in another encoding raises ``UnicodeDecodeError`` there.

The process-group functions at the end (``signal_group``, ``stop_group``,
``group_has_live_member``, ``exited_unreaped``) are how an engine stops a child it
started in a session of its own; their section says what the caller must hold.
"""

from __future__ import annotations

import errno
import os
import select
import signal
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


class CommandError(RuntimeError):
    """A command did not produce its output."""


class CommandTimedOut(CommandError):
    """The command ran past its timeout and was killed."""


class CommandUnavailable(CommandError):
    """The command could not be started."""


class CommandFailed(CommandError):
    """The command ran and exited non-zero."""

    def __init__(self, message: str, *, returncode: int, stderr: str) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


def without_git_environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return ``environ`` (default: this process's) with every ``GIT_*`` variable dropped.

    A ``GIT_DIR``, ``GIT_WORK_TREE``, ``GIT_INDEX_FILE`` or ``GIT_OBJECT_DIRECTORY``
    inherited from a hook or a calling Git would point ``git -C <path>`` at another
    repository than the one named, so a caller that names its repository by path
    runs Git without them.
    """
    source = os.environ if environ is None else environ
    return {key: value for key, value in source.items() if not key.startswith("GIT_")}


@dataclass(frozen=True)
class Completed:
    """A command that ran to its exit, whatever its exit code.

    ``stdout`` is ``str`` from ``run_result`` and ``bytes`` from ``run_bytes``;
    ``stderr`` is always text, decoded as UTF-8 with replacement. ``returncode`` is
    negative when a signal ended the command (``-9`` for ``SIGKILL``), so a caller
    whose answer is the exit code compares it with the codes it expects rather than
    treating every value but one as the other answer.
    """

    returncode: int
    stdout: str | bytes
    stderr: str


def _run(argv: list[str], *, cwd: Path | None, timeout: int, stdin: str | bytes | None,
         env: Mapping[str, str] | None, text: bool,
         encoding: str | None = None, errors: str | None = None) -> subprocess.CompletedProcess:
    """One ``subprocess.run`` call; a timeout or a failure to start becomes a CommandError.

    On a timeout ``subprocess.run`` kills the direct child and waits for it, as
    before. A process that child started keeps running, in the same process group
    or another; this runner does not reach it.
    """
    command = " ".join(argv)
    # Only a caller that names an encoding passes one, so run_stdout's call stays the
    # base's exactly (callers' tests stub subprocess.run with its keyword arguments).
    decoding = {} if encoding is None else {"encoding": encoding, "errors": errors}
    try:
        return subprocess.run(  # noqa: S603
            argv, cwd=None if cwd is None else str(cwd), timeout=timeout, input=stdin,
            env=None if env is None else dict(env), capture_output=True, text=text,
            check=False, **decoding,
        )
    except subprocess.TimeoutExpired as exc:
        raise CommandTimedOut(f"{command} timed out after {timeout}s") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise CommandUnavailable(f"{command} could not run: {exc}") from exc


def run_result(argv: list[str], *, cwd: Path | None, timeout: int, stdin_text: str | None = None,
               env: Mapping[str, str] | None = None) -> Completed:
    """Run a command with text in and out, and return its exit code, stdout and stderr.

    For a caller whose answer is the exit code (``git merge-base --is-ancestor``,
    ``git ls-files --error-unmatch``). A non-zero exit is returned, not raised. Both
    streams are UTF-8, and bytes that do not decode are replaced, so the exit code is
    always returned. A caller that needs the exact bytes uses ``run_bytes``. A timeout
    raises ``CommandTimedOut`` and a command that cannot start raises
    ``CommandUnavailable``. ``cwd`` and ``env`` are as for ``run_stdout``.
    """
    result = _run(argv, cwd=cwd, timeout=timeout, stdin=stdin_text, env=env, text=True,
                  encoding="utf-8", errors="replace")
    return Completed(result.returncode, result.stdout, result.stderr)


def run_bytes(argv: list[str], *, cwd: Path | None, timeout: int, stdin_bytes: bytes | None = None,
              env: Mapping[str, str] | None = None) -> Completed:
    """Run a command with bytes in and out, and return its exit code and output.

    For a caller that reads or writes content Git stores as bytes (``git show``,
    ``git cat-file blob``, ``git hash-object --stdin``). Exit codes and errors are as
    for ``run_result``; ``stdout`` is the raw bytes and ``stderr`` is decoded as UTF-8
    with replacement, for messages only.
    """
    result = _run(argv, cwd=cwd, timeout=timeout, stdin=stdin_bytes, env=env, text=False)
    return Completed(result.returncode, result.stdout, result.stderr.decode("utf-8", "replace"))


def run_stdout(argv: list[str], *, cwd: Path | None, timeout: int, stdin_text: str | None = None,
               env: Mapping[str, str] | None = None) -> str:
    """Return stdout verbatim, or raise a CommandError naming the command and cause.

    The call is the one this function has always made: text mode in the locale's
    encoding, strict, so output that does not decode raises ``UnicodeDecodeError`` (a
    ``ValueError``) as before, and a caller expecting such output uses ``run_bytes``.
    A non-zero exit, including one a signal caused, raises ``CommandFailed``.
    ``cwd=None`` runs in the current directory; ``env=None`` inherits this process's
    environment.
    """
    result = _run(argv, cwd=cwd, timeout=timeout, stdin=stdin_text, env=env, text=True)
    if result.returncode != 0:
        stderr = result.stderr.strip()
        raise CommandFailed(f"{' '.join(argv)} failed (exit {result.returncode}): {stderr}",
                            returncode=result.returncode, stderr=stderr)
    return result.stdout


# ---------------------------------------------------------------- process groups
#
# A child started with ``start_new_session=True`` leads a process group whose id is
# its pid. That id is only safe to signal, or to probe, while the pid cannot be
# reused, which is while the leader is unreaped: once it is reaped and the group's
# other members have exited, an unrelated process can take the pid and become a
# group of the same id (#1172, #1508). So every function below that names a group
# requires the caller to hold its leader unreaped until the call returns, and to reap
# it (``Popen.wait()``, which keeps ``returncode`` right) only after its last call.
# ``Popen.poll()``, ``communicate()``, ``send_signal()`` and ``kill()`` all reap a
# leader that has exited, so none of them may run first.
#
# ``signal_group`` is this module's one ``os.killpg`` call. The engines moved onto it,
# ``review_eval.py``, ``launch_lane.py``, ``runtime_smoke.py`` and
# ``reconcile_sessions.sh`` (#1508), signal groups only through these functions, and
# tests hold them to that. Which functions each engine calls differs:
# ``reconcile_sessions.sh`` uses ``signal_group`` and ``wait_group_empty``;
# ``review_eval.py`` uses ``signal_group`` and ``exited_unreaped``;
# ``runtime_smoke.py`` uses ``stop_group``, ``signal_group``, ``group_has_live_member``
# and ``exited_unreaped``.
# ``launch_lane.py`` composes its own two legs from ``signal_group``,
# ``exited_unreaped`` and ``wait_group_empty`` rather than call ``stop_group``: its
# EPERM rule waits for an exiting leader (#1238), and it refuses each leg by name.
#
# Every function that names a group refuses a ``pgid`` below 2 with ``ValueError``:
# ``os.killpg(0, ...)`` signals the caller's own group, and group 1 is init's.
#
# An observer that cannot answer (``GroupObserverUnavailable``, which a ``/proc``
# or ``ps`` that cannot show the group empty raises, or a raw ``OSError`` from an
# ``os.killpg`` probe) never ends a stop early: ``stop_group`` and ``wait_group_empty`` count the group as still having a live member, so a wait runs out its timeout and
# the stop escalates and reports ``stopped=False`` rather than raise from a caller's
# cleanup path or claim the group empty.


class GroupObserverUnavailable(CommandError):
    """This platform offers no way to answer what was asked of a process or group."""


# How often a wait below looks again.
GROUP_POLL_SECONDS = 0.05
# Asked which members a group has where there is no /proc. Absolute, so PATH
# cannot choose it.
PS = "/bin/ps"
PS_TIMEOUT = 10
# How many times the /proc reader lists /proc before it calls a group with no live
# member unknown rather than empty (``_proc_has_live_member``).
PROC_LISTINGS = 20

GROUP_SIGNALLED = "signalled"
GROUP_GONE = "gone"
GROUP_DENIED = "denied"


def _require_group(pgid: int) -> None:
    # 0 names the caller's own group to killpg, and 1 is init's; neither is a child's.
    if pgid < 2:
        raise ValueError(f"not a child's process group: {pgid}")


def signal_group(pgid: int, signum: int) -> str:
    """Send ``signum`` (0 probes) to group ``pgid``: ``signalled``, ``gone`` or ``denied``.

    ``gone`` is ``ESRCH``: no process is in the group. ``denied`` is ``EPERM``, which
    names no single cause, so the caller asks ``group_has_live_member`` before acting
    on it. Every input that answers ``EPERM`` while the caller holds the leader:
    - macOS, every member a zombie, the held leader included (#1238): nothing is
      left to stop;
    - a live member this process may not signal (another owner): something is left;
    - Linux never answers ``EPERM`` for a zombie, which it signals as a no-op.
    """
    _require_group(pgid)
    try:
        os.killpg(pgid, signum)
    except ProcessLookupError:
        return GROUP_GONE
    except PermissionError:
        return GROUP_DENIED
    return GROUP_SIGNALLED


def group_has_live_member(pgid: int) -> bool:
    """Whether group ``pgid`` has a member that is still running.

    A process that has wholly exited is a zombie until it is reaped, the held leader
    included, and does not count. Linux signals a zombie without complaint, so there a
    probe cannot tell a held leader from a live member, and this reads each process's
    state and group from ``/proc``. Elsewhere a probe answers first: macOS signals a group with any
    live member and refuses one of zombies alone (``signal_group``); only that
    refusal, which a live member of another owner gives too, is settled by listing
    the group with ``ps``. Raises ``GroupObserverUnavailable``, rather than report a
    group empty that may not be, when ``/proc`` cannot show the group empty
    (``_proc_has_live_member`` names each case), when Linux has no ``/proc`` mounted,
    or when the ``ps`` listing fails. A probe that fails other than ``ESRCH`` or
    ``EPERM`` raises its raw ``OSError``.
    """
    _require_group(pgid)
    proc = Path("/proc")
    if (proc / "self" / "stat").is_file():
        return _proc_has_live_member(proc, pgid)
    if sys.platform.startswith("linux"):
        # Linux signals a zombie, so without /proc a probe would count the held
        # leader as live forever.
        raise GroupObserverUnavailable(f"cannot list process group {pgid}: /proc is not mounted")
    outcome = signal_group(pgid, 0)
    if outcome == GROUP_GONE:
        return False
    if outcome == GROUP_SIGNALLED:
        return True
    return _ps_has_live_member(pgid)


def _proc_has_live_member(proc: Path, pgid: int) -> bool:
    """Whether ``/proc`` shows group ``pgid`` a member that is still running.

    ``True`` as soon as one is read. ``False`` only when ``/proc`` hides no process
    and the group was confirmed empty; otherwise ``GroupObserverUnavailable``:

    - The ``/proc`` listing itself fails (``EMFILE``, ``ENFILE``, ``ENOMEM``,
      ``EACCES``).
    - ``/proc`` is mounted ``hidepid``, or its mount cannot be read (#1520).
      ``hidepid`` leaves another owner's process out of the listing, or unreadable,
      whatever ``gid=`` exempts and even for a caller ptrace would let see it: none of
      that is checked, so such a host fails closed.
    - A ``stat`` that cannot be read or parsed, and no live member was found
      (``_proc_member``).
    - The listing did not settle (#1529). A member can fork after ``/proc`` is listed
      and then exit before its ``stat`` is read, so one scan sees neither it nor its
      child. Each listing is followed by another, and the pids the next one adds are
      read in turn; the group is empty only once a listing adds no pid this call has
      not read. A child forked since the previous listing is in the next one if it is
      alive, and is new there, so it is read. After ``PROC_LISTINGS`` listings that
      each added a pid, the answer is unknown.

    What confirming does not cover, none of it probed: a pid reused between two
    listings counts as read; and a process outside the group that later joins it with
    ``setpgid`` is not looked for again.
    """
    _require_unhidden(proc, pgid)
    read: set[int] = set()
    unknown: list[str] = []
    for listing in range(PROC_LISTINGS):
        added = sorted(_proc_pids(proc, pgid) - read)
        if listing and not added:
            break
        for pid in added:
            read.add(pid)
            member = _proc_member(proc, pid, pgid)
            if member is True:
                return True
            if member is not False:
                unknown.append(member)
    else:
        raise GroupObserverUnavailable(
            f"cannot list process group {pgid}: {proc} did not settle in {PROC_LISTINGS} listings")
    if unknown:
        raise GroupObserverUnavailable(f"cannot list process group {pgid}: {'; '.join(unknown)}")
    return False


def _proc_pids(proc: Path, pgid: int) -> set[int]:
    try:
        entries = list(proc.iterdir())
    except OSError as exc:  # EMFILE, ENFILE, ENOMEM, EACCES: the listing did not answer
        raise GroupObserverUnavailable(f"cannot list process group {pgid}: {proc}: {exc}") from exc
    return {int(entry.name) for entry in entries if entry.name.isdecimal()}


def _proc_member(proc: Path, pid: int, pgid: int) -> bool | str:
    """``True``: a live member of ``pgid``. ``False``: not one. A string: unknown, and why.

    Each answer a ``stat`` read can give:
    - read and parsed, another group's or not a zombie: its group and state decide, a
      dead (``X``) process being no live member;
    - a zombie (``Z``) of the group: its thread count decides. ``stat`` gives the main
      thread's state, so a process whose main thread exited while others run reads
      ``Z`` too, and counts more threads than that one (#1591). The count comes from
      the same read as the state, where a listing of ``task/`` could miss a thread
      started during it;
    - ``ENOENT`` or ``ESRCH``: the process exited during the scan, so it is no live
      member now; a child it forked first is the next listing's (#1529);
    - any other error (``EPERM`` under ``hidepid=1``, ``EACCES``, ``EMFILE``,
      ``ENFILE``, ``ENOMEM``, ``EIO``): unknown, since a live member may be the one
      unread (#1520);
    - read but too short to parse, the empty read included, or a zombie of the group
      with no thread count: unknown, the same way.
    """
    try:
        stat = (proc / str(pid) / "stat").read_bytes()
    except (FileNotFoundError, ProcessLookupError):
        return False
    except OSError as exc:
        return f"{pid}: {exc}"
    # The command name is in parentheses and may hold any byte, ')' and spaces
    # included, so the fields are counted from its last ')'.
    head, paren, rest = stat.rpartition(b")")
    fields = rest.split()
    if not paren or len(fields) < 3:
        return f"{pid}: stat cannot be parsed: {stat[:80]!r}"
    state, group = fields[0], fields[2]
    if group != str(pgid).encode() or state == b"X":
        return False
    if state != b"Z":
        return True
    if len(fields) <= _NUM_THREADS or not fields[_NUM_THREADS].isdigit():
        return f"{pid}: a zombie's stat has no thread count: {stat[:80]!r}"
    return int(fields[_NUM_THREADS]) > 1


# Where ``stat``'s thread count, its 20th field, falls among those after the name.
_NUM_THREADS = 17


# The values a hidepid option shows that hide nothing: old kernels print the number,
# 5.8 and later the name.
_HIDEPID_OFF = (b"0", b"off")


def _require_unhidden(proc: Path, pgid: int) -> None:
    """Refuse a ``proc`` that may hide processes: one where any mount on ``/proc`` is
    ``hidepid``, or whose ``self/mountinfo`` shows no mount on ``/proc``.

    The option may sit in the mount's options or, after the ``-`` separator, the
    superblock's. Every ``/proc`` line is checked, not one chosen as the mount on top:
    ``mountinfo``'s order does not say which mount a path reaches, since a mount moved
    over another keeps its earlier place in the listing. A ``hidepid`` mount covered by
    an unhidden one therefore refuses too, which fails closed on a host that hides
    nothing from the reader.
    The lines looked for are ``/proc``'s, the one directory this reader is given
    outside the tests, which stand another directory in for it; ``mountinfo`` writes
    mount points relative to the reader's root, so a chroot reads ``/proc`` too.
    """
    try:
        lines = (proc / "self" / "mountinfo").read_bytes().splitlines()
    except OSError as exc:
        raise GroupObserverUnavailable(
            f"cannot list process group {pgid}: cannot read {proc}'s mount: {exc}") from exc
    mounts = [fields for fields in (line.split() for line in lines)
              if len(fields) > 4 and fields[4] == b"/proc"]
    if not mounts:
        raise GroupObserverUnavailable(
            f"cannot list process group {pgid}: no mount for /proc in {proc}/self/mountinfo")
    for mount in mounts:
        for field in mount:
            for option in field.split(b","):
                name, _, value = option.partition(b"=")
                if name == b"hidepid" and value not in _HIDEPID_OFF:
                    raise GroupObserverUnavailable(
                        f"cannot list process group {pgid}: {proc} is mounted"
                        f" hidepid={value.decode(errors='replace')}, which can hide a member")


def _ps_has_live_member(pgid: int) -> bool:
    try:
        listed = run_result([PS, "-axo", "pid=,pgid=,stat="], cwd=None, timeout=PS_TIMEOUT)
    except CommandError as exc:
        raise GroupObserverUnavailable(f"cannot list process group {pgid}: {exc}") from exc
    if listed.returncode != 0:
        raise GroupObserverUnavailable(
            f"cannot list process group {pgid}: {PS} exited {listed.returncode}: {listed.stderr.strip()}")
    for line in listed.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[1] == str(pgid) and not fields[2].startswith("Z"):
            return True
    return False


def wait_group_empty(pgid: int, timeout: float) -> bool:
    """Whether group ``pgid`` has no live member within ``timeout`` seconds.

    A group that cannot be listed counts as not empty, so this waits out ``timeout``
    (``_live_or_unknown``).
    """
    deadline = time.monotonic() + timeout
    while _live_or_unknown(pgid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(GROUP_POLL_SECONDS)
    return True


def _live_or_unknown(pgid: int) -> bool:
    """``group_has_live_member``, with a group that cannot be listed counted as live."""
    try:
        return group_has_live_member(pgid)
    # Neither answer is evidence the group is empty, so each counts as live.
    # ``GroupObserverUnavailable`` is a ``/proc`` or ``ps`` that could not show the
    # group empty. The one raw ``OSError`` left is an ``os.killpg`` probe failing other
    # than ESRCH or EPERM, which ``signal_group`` answers itself; ESRCH, the one empty
    # answer, never gets here.
    except (GroupObserverUnavailable, OSError):
        return True


@dataclass(frozen=True)
class GroupStop:
    """What ``stop_group`` found. ``stopped``: no live member is left.

    ``denied``: a signal was refused (``EPERM``) and the group was not shown empty,
    either because a live member remained or because the observer could not answer,
    so the stop ended without escalating; the caller decides whether that is a
    refusal.
    """

    stopped: bool
    denied: bool = False


def stop_group(pgid: int, *, grace: float) -> GroupStop:
    """Stop group ``pgid``: ``SIGTERM``, up to ``grace`` for it to empty, then the same with ``SIGKILL``.

    The group is stopped when no live member is left, not when its leader exits: a
    descendant that ignores ``SIGTERM`` outlives a leader that does not. The caller
    holds the leader unreaped for the whole call (see above) and reaps it after.
    """
    for signum in (signal.SIGTERM, signal.SIGKILL):
        outcome = signal_group(pgid, signum)
        if outcome == GROUP_GONE:
            return GroupStop(stopped=True)
        if outcome == GROUP_DENIED:
            if _live_or_unknown(pgid):
                return GroupStop(stopped=False, denied=True)
            return GroupStop(stopped=True)
        if wait_group_empty(pgid, grace):
            return GroupStop(stopped=True)
    return GroupStop(stopped=False)


def exited_unreaped(pid: int, timeout: float) -> bool:
    """Whether the child ``pid`` exits within ``timeout``, leaving it unreaped.

    ``os.waitid`` with ``WNOWAIT`` where Python has it. macOS lacks it before Python
    3.13, which the engines' floor admits, so there a kqueue ``NOTE_EXIT`` watch. A
    child that already exited, a zombie, cannot be watched: kqueue answers with an
    ``EV_ERROR`` event carrying ``ESRCH``, which is read as the exit. Any other
    error, and an ``OSError`` from ``waitid``, ``kqueue()`` or its ``control`` (ECHILD
    for a pid that is not this process's child, EMFILE, ENOMEM), raises
    ``GroupObserverUnavailable`` rather than pass for an exit or escape as a raw
    ``OSError`` (#1520).
    """
    if hasattr(os, "waitid"):
        deadline = time.monotonic() + timeout
        while True:
            try:
                waited = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
            except OSError as exc:
                raise GroupObserverUnavailable(f"cannot watch process {pid}'s exit: {exc}") from exc
            if waited is not None:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(GROUP_POLL_SECONDS)
    if hasattr(select, "kqueue"):
        try:
            queue = select.kqueue()
            try:
                watch = select.kevent(pid, filter=select.KQ_FILTER_PROC,
                                      flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                      fflags=select.KQ_NOTE_EXIT)
                events = queue.control([watch], 1, timeout)
            finally:
                queue.close()
        except OSError as exc:
            raise GroupObserverUnavailable(f"kqueue could not watch process {pid}'s exit: {exc}") from exc
        if not events:
            return False
        if events[0].flags & select.KQ_EV_ERROR:
            if events[0].data == errno.ESRCH:
                return True
            raise GroupObserverUnavailable(
                f"kqueue could not watch process {pid}'s exit: {os.strerror(events[0].data)}")
        return True  # the watch asks for NOTE_EXIT alone, so any other event is that
    raise GroupObserverUnavailable("this platform offers no way to observe an exit without reaping it")
