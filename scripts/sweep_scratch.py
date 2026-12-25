#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Report, and on request remove, stale scratch under the configured artifact roots.

Session scratchpads accumulate until the disk fills (#900), and so do
review-lens copies and killed pytest basetemps; a root reaches only what sits
under it, so a copy made directly under the system temp dir is not covered. This engine is the one boundary for clearing a configured root: an allowlistable
command in place of ad-hoc ``rm -rf``.

The roots and the grace window are read from ``config/dev-model.yaml`` under
``scratch:``; nothing about where scratch lives is hardcoded here. Each direct
child of a root is one **entry**, and every entry gets exactly one owner class:

``live-worktree``
    The entry is, contains or sits inside a worktree registered with one of the
    ``scratch.worktree_repos`` (``git worktree list --porcelain``); or it holds a
    ``.git`` file pointing at a git dir that still exists outside the entry — a
    linked worktree of some repository this config does not name; or it holds a
    ``.git`` directory whose ``worktrees/*/gitdir`` names a worktree that still
    exists outside the entry, which removing the entry would orphan; or it holds
    any other git dir outside a ``.git`` directory (a bare repository or a
    ``--separate-git-dir`` target) whose ``worktrees`` records name a worktree
    outside the entry, or that is neither bare nor named by a ``.git`` file inside
    the entry, since such a git dir records nothing about its main work tree; or
    the entry is itself such a git dir, bare or not; or it is,
    holds or sits inside the git dir of a configured repository or an object
    store one borrows from through ``objects/info/alternates``, followed
    transitively. An unreadable ``.git`` file, a nonempty ``.git`` file the engine
    cannot parse, or an unreadable or unparseable ``worktrees`` record also lands
    here: kept, as if live. Empty regular ``.git`` files do not name a dependency.
    An unreadable or quoted ``alternates`` file is an exit 2. A review round retired
    by its receipt is judged with one exception to this class, described under
    review-round retirement below.
``in-grace``
    Something anywhere inside the entry was modified within
    ``scratch.grace_window``. The newest timestamp over the whole tree decides,
    not the top directory's. A timestamp later than now counts as just modified,
    except in a review round retired by its receipt, where it is ignored (``_stamp``).
``stale``
    Neither of the above, and fully scanned.
``unclassified``
    Anything the engine could not fully classify: a symlink entry, an entry that
    is neither a file nor a directory, an unreadable path inside it, an entry that
    is or holds a mount point on another device (a same-device bind mount shares
    ``st_dev`` and is not detected), or an entry that is or holds another
    configured root. Always kept.

Age is the newest of each path's **mtime and ctime** in the entry. A tree
extracted or copied with its original timestamps (``cp -a``, ``rsync -a``,
``tar -x``) keeps its source's mtimes, but the copy's ctime is when it was
written, and ``utime`` cannot set ctime back.

Report mode (the default) changes nothing. ``--apply --older-than <age>`` removes
``stale`` entries whose newest timestamp is at least ``<age>`` old, and nothing else.
Immediately before each removal it re-reads the worktree registrations and
re-scans the entry, and it removes only if the entry is still ``stale``, still old
enough, and is the same inode it classified.

A root is refused, and none of its entries touched, when it is not absolute after
placeholder expansion, is ``/``, contains ``..``, is itself a symlink, has a
symlink anywhere in its path, is not a directory, or is or contains the user's
home directory or one of the ``scratch.worktree_repos``. A root that does not
exist is reported as absent. The root itself is never removed.

"Is or contains" in the root refusal above, and in the registered-worktree,
repository-store and configured-root owner classes, is judged by filesystem
identity (``st_dev``, ``st_ino``) as well as by path string, so a root spelled in
another case on a case-insensitive filesystem is still caught. A path that exists
but cannot be statted counts as contained: the root is refused, or the entry kept.
The ``.git``-pointer checks still compare strings; a case variant there misses, and
a miss keeps the entry.

Known limits, each one a reason to configure only a root whose every child is
disposable:

- An ordinary clone inside an entry that a repository the config does not name
  borrows objects from (a ``--shared`` or ``--reference`` clone elsewhere, whose
  ``objects/info/alternates`` points in) is not detected, and the entry can be
  ``stale``: the borrowed-from clone records nothing, and only the configured
  repositories' alternates are read. The same holds for a ``--separate-git-dir``
  target that is itself named ``.git``.
- A git dir inside an entry that records nothing about its users is removable
  (#1185): a bare repository driven as ``git --git-dir=<it> --work-tree=<elsewhere>``,
  used as an outside clone's remote, or borrowed from through an unconfigured
  repository's ``alternates``; a ``--separate-git-dir`` target given
  ``core.bare = true`` by hand while its work tree outside still points at it; a
  separated git dir whose real work tree is outside but which a copied ``.git``
  file inside the entry also names; and a git dir whose ``worktrees`` record names
  a linked worktree path that does not exist when the sweep runs, because the
  worktree was moved with plain ``mv`` or sits on a volume that is not mounted.
  ``_detached_reason`` lists these with the cases that are kept.
- The other direction costs reclaimed space: a nonempty ``.git`` file that does not
  start with ``gitdir:`` (a test fixture's garbage pointer, say) keeps its whole
  entry, though git refuses to follow it. The reason names the file. A review
  round retired through ``--finish-review-round`` is the exception described
  below.
- A root over some other directory of repositories is refused only when it holds
  the home directory or a configured worktree repo. An idle sibling repository
  with no linked worktree is otherwise judged by age like anything else.
- A ``.git`` file whose git dir sits on an unmounted volume reads as an orphaned
  worktree, and the entry can be ``stale``.
- A registered worktree whose directory remains but whose ``.git`` is gone
  makes the git-dir read fail, which exits 2 and touches nothing until
  ``git worktree prune`` clears the registration.
- ``git worktree list -z`` needs git 2.36 or later. An older git fails the
  registration read, which exits 2 and touches nothing.

Usage (``<engine-dir>`` is ``paths.engines``):

    uv run <engine-dir>/sweep_scratch.py                          # report
    uv run <engine-dir>/sweep_scratch.py --json                   # machine-readable report
    uv run <engine-dir>/sweep_scratch.py --apply --older-than 7d  # remove stale entries
    uv run <engine-dir>/sweep_scratch.py --disk --json           # disk + scratch tripwire
    uv run <engine-dir>/sweep_scratch.py --create-review-round <expanded-root> --head <sha> > <receipt-outside-round>
    uv run <engine-dir>/sweep_scratch.py --finish-review-round <receipt-outside-round>
    uv run <engine-dir>/sweep_scratch.py --finish-review-round <receipt-outside-round> --apply --reviewers-finished

Review-round retirement is a separate ownership-based operation, not an age sweep.
The caller retains the allocation receipt outside the round, terminates or joins
every reviewer and descendant process, records the round's findings on the PR
(reports and mutation logs are discarded with the round), and removes its registered worktrees before attesting ``--reviewers-finished``.
The engine cannot infer process completion or verify a review receipt. It verifies
allocation and directory identity, then exempts ONLY that round from the age gate.
Every filesystem refusal still applies, and so does every repository-dependency
refusal except one that the round's ownership settles (#997): a nonempty ``.git``
file that does not start with ``gitdir:``, which git refuses to follow, names
nothing to protect. An age sweep, which knows no owner, still keeps it. The other
shape a reviewer's suite leaves under an in-round pytest basetemp, a git dir not
beside its own work tree, is judged the same way in any entry: disposable when it
is bare (``core.bare = true``) or when the ``.git`` file naming it sits inside the
entry, and in either case only when none of its ``worktrees`` records names a
worktree outside the entry (#1185). A kept round
exits 1 and must be reported, not silently abandoned or retried with weaker guards.
The caller must not allow concurrent writes during retirement; this is not a
security boundary against a writer with the same filesystem access. An interrupted
retirement may leave a partially removed round. Preserve the external receipt and
report the residual path; a missing or mismatched marker refuses a retry.

Ages are ``<n>s``, ``<n>m``, ``<n>h`` or ``<n>d``.

Exit codes:
    0 — report printed, and no root refused and no removal failed. An entry kept
        because its re-check no longer judged it removable, including a worktree
        re-read that failed mid-apply, is reported as ``kept`` and is not a
        failure.
    1 — a configured root was refused, or a removal was attempted and failed.
    2 — usage or config error, or the worktree registrations could not be read.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import pwd
import re
import shutil
import stat
import string
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from kitconfig import get, load_config, repo_root  # noqa: E402
from subprocess_runner import (  # noqa: E402
    CommandError,
    CommandFailed,
    CommandTimedOut,
    CommandUnavailable,
    run_stdout,
    without_git_environment,
)

LIVE = "live-worktree"
GRACE = "in-grace"
STALE = "stale"
UNCLASSIFIED = "unclassified"

ROUND_MARKER = ".devkit-review-round.json"
ROUND_VERSION = 2  # 2 binds stable_identity; 1 bound (st_dev, st_ino) (#1253)
ROUND_KEYS = {"kind", "version", "id", "head", "root", "path", "root_identity", "identity"}

_AGE_RE = re.compile(r"^(\d+)([smhd])$")
_AGE_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
# Read cap for a `.git` file. A real one is a single `gitdir:` line; anything
# larger is not one, and is treated as unparseable rather than read whole.
_GIT_FILE_MAX = 4096
# Seconds each Git call may run before it is killed. Every call here reads local
# metadata, so a Git still running after this is hung, and the sweep fails closed
# instead of waiting on it. The same value as session_cleanup.git()'s default.
GIT_TIMEOUT = 30


class ConfigError(Exception):
    """A config or usage problem; the CLI exits 2."""


class Refused(Exception):
    """The removal primitive declined a path; the reason is the message."""


def parse_age(text: object, what: str) -> int:
    """``"36h"`` -> 129600. Bare numbers are refused: a unit-less age is ambiguous."""
    match = _AGE_RE.match(str(text).strip()) if isinstance(text, str) else None
    if not match:
        raise ConfigError(f"{what} must look like 30m, 36h or 7d (got {text!r})")
    return int(match.group(1)) * _AGE_UNITS[match.group(2)]


def repo_slug(root: Path) -> str:
    """Claude Code's project-dir naming: every non-alphanumeric char becomes ``-``."""
    return re.sub(r"[^a-zA-Z0-9]", "-", str(root))


# --------------------------------------------------------------------------- #
# config
# --------------------------------------------------------------------------- #


@dataclass
class Settings:
    roots: list[str]
    grace_seconds: int
    repos: list[Path]


def load_settings(config_path: str | Path, *, root: Path | None = None) -> Settings:
    """Read ``scratch.*``. Every key is required: an absent key is a refusal, not a default."""
    root = root or repo_root()
    try:
        config = load_config(config_path)
    except (OSError, ValueError) as exc:
        raise ConfigError(str(exc)) from exc
    try:
        roots = get(config, "scratch.roots")
        grace = get(config, "scratch.grace_window")
        repos = get(config, "scratch.worktree_repos")
    except KeyError as exc:
        raise ConfigError(f"{exc.args[0]} — see the scratch: block in config/dev-model.yaml") from exc
    if not isinstance(roots, list) or not all(isinstance(r, str) and r for r in roots):
        raise ConfigError("scratch.roots must be a list of path strings")
    if not isinstance(repos, list) or not all(isinstance(r, str) and r for r in repos):
        raise ConfigError("scratch.worktree_repos must be a list of path strings")
    if not repos:
        raise ConfigError("scratch.worktree_repos is empty; it must name at least this repo")
    repo_paths = [Path(r) if Path(r).is_absolute() else root / r for r in repos]
    return Settings(
        roots=list(roots),
        grace_seconds=parse_age(grace, "scratch.grace_window"),
        repos=repo_paths,
    )


def expand_root(raw: str, *, root: Path) -> str:
    """Substitute ``{uid}`` and ``{repo_slug}``. Any other placeholder is an error."""
    values = {"uid": str(os.getuid()), "repo_slug": repo_slug(root)}
    try:
        fields = list(string.Formatter().parse(raw))
    except ValueError as exc:
        raise ValueError(f"malformed placeholder in {raw!r} ({exc})") from exc
    for _literal, name, spec, conversion in fields:
        if name is None:
            continue
        if name not in values or spec or conversion:
            raise ValueError(f"unknown or malformed placeholder {{{name}}} in {raw!r}")
    return raw.format_map(values)


def guarded_paths(repos: list[Path]) -> list[str]:
    """Real paths no root may equal or contain: the user's home and each worktree repo.

    A root that holds one of these is a code or home directory, not scratch, and its
    other children are judged by age alone. Only these paths are knowable; a root
    over some other directory of repositories is not detected (see ``scratch:``).
    """
    homes: set[str] = set()
    env_home = os.environ.get("HOME")
    if env_home and os.path.isabs(env_home):
        homes.add(os.path.realpath(env_home))
    with contextlib.suppress(KeyError):  # no passwd entry for this uid
        homes.add(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir))
    return sorted(homes) + [os.path.realpath(r) for r in repos]


def _identity(path: str) -> tuple[int, int]:
    st = os.stat(path)
    return (st.st_dev, st.st_ino)


_UUID_RE = re.compile(r"[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}")


def _volume_uuid(path: str) -> str | None:
    """The UUID of the volume holding ``path``, or None where none is readable.

    macOS renumbers ``st_dev`` across reboots (#1253), and on Data-volume paths
    ``statvfs().f_fsid`` equals it. ``getattrlist(ATTR_VOL_UUID)`` names the
    volume that holds the object, which ``st_dev`` does not: on an APFS
    firmlinked system ``stat("/")`` reports the Data volume's ``st_dev`` while
    ``/`` is the sealed system snapshot with its own UUID, and both spellings of
    a firmlinked path report the Data volume's UUID. A mounted snapshot reports
    its own snapshot UUID, so a snapshot copy does not share the live volume's.
    Measured on 2026-10-27 on macOS 27 with this call, ``os.stat``, ``statfs``
    and ``diskutil info``.
    Linux has no stdlib route to a filesystem UUID, and its ``f_fsid`` is derived
    differently per filesystem, so off macOS this returns None and callers bind
    the device number as before. An all-zero UUID or a failed call is also None.
    """
    if sys.platform != "darwin":
        return None
    import ctypes
    import ctypes.util

    class AttrList(ctypes.Structure):
        _fields_ = [("bitmapcount", ctypes.c_ushort), ("reserved", ctypes.c_ushort),
                    ("commonattr", ctypes.c_uint32), ("volattr", ctypes.c_uint32),
                    ("dirattr", ctypes.c_uint32), ("fileattr", ctypes.c_uint32),
                    ("forkattr", ctypes.c_uint32)]

    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    # ATTR_BIT_MAP_COUNT, ATTR_VOL_INFO | ATTR_VOL_UUID. Common attributes cannot
    # be requested in the same call (EINVAL), so the inode comes from stat.
    request = AttrList(5, 0, 0, 0x80000000 | 0x00040000, 0, 0, 0)
    buffer = ctypes.create_string_buffer(32)
    if libc.getattrlist(os.fsencode(path), ctypes.byref(request), buffer, len(buffer), 0) != 0:
        return None
    return _decode_volume_uuid(buffer.raw[4:20])


def _decode_volume_uuid(raw: bytes) -> str | None:
    """A filesystem without a volume UUID reports sixteen zero bytes: none."""
    return None if raw == bytes(16) else str(uuid.UUID(bytes=raw)).upper()


def stable_identity(path: str) -> list:
    """The identity a durable record binds for ``path``: tagged, boot-stable where possible.

    ``["volume", <UUID>, <inode>]`` where the volume UUID is readable, else
    ``["device", <st_dev>, <inode>]``. The two kinds never compare equal, so a
    record bound to a volume refuses when the UUID becomes unreadable. The UUID
    is read by path between two stats, and a path whose (device, inode) moved
    between them is refused rather than bound to a mixed answer.
    """
    before = _identity(path)
    volume = _volume_uuid(path)
    if _identity(path) != before:
        raise ConfigError(f"filesystem identity changed while it was read: {path}")
    return ["volume", volume, before[1]] if volume else ["device", *before]


def valid_identity(value: object, *, legacy: bool) -> bool:
    """A recorded identity's shape: the legacy ``[st_dev, st_ino]`` pair or a tagged one."""
    if legacy:
        return isinstance(value, list) and len(value) == 2 and all(type(n) is int for n in value)
    if not isinstance(value, list) or len(value) != 3 or type(value[2]) is not int:
        return False
    if value[0] == "volume":
        return isinstance(value[1], str) and _UUID_RE.fullmatch(value[1]) is not None
    return value[0] == "device" and type(value[1]) is int


def bound_identity(stored: list, path: str) -> tuple[int, int] | None:
    """``path``'s live (st_dev, st_ino) if it is still the object ``stored`` names, else None.

    A legacy pair compares the live device and inode, exactly as before; a
    tagged identity compares ``stable_identity``. The live pair is what the
    in-boot guards (``remove_entry``, ``classify``'s mount check) compare.
    """
    live = _identity(path)
    if valid_identity(stored, legacy=True):
        return live if list(live) == stored else None
    if not valid_identity(stored, legacy=False):
        raise ConfigError(f"invalid recorded filesystem identity: {stored!r}")
    return live if stable_identity(path) == stored and _identity(path) == live else None


def _lineage(path: str) -> list[tuple[int, int]]:
    """Identities of an absolute ``path`` and of each of its ancestors up to ``/``."""
    found = [_identity(path)]
    while (parent := os.path.dirname(path)) != path:
        path = parent
        found.append(_identity(path))
    return found


def _holds(outer: str, inner: str) -> bool | None:
    """Whether ``outer`` is ``inner`` or one of its ancestors; ``None`` when unknown.

    Compared as strings and by ``(st_dev, st_ino)``. ``realpath`` keeps the caller's
    case on a case-insensitive filesystem, so ``…/box`` and ``…/Box`` are two strings
    naming one directory (#1000); identity is what they share. A path that does not
    exist holds, and is held by, nothing beyond the string comparison. Any other stat
    failure is ``None``, which every caller treats as held.
    """
    if outer == inner or inner.startswith(outer + os.sep):
        return True
    try:
        return _identity(outer) in _lineage(inner)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return None


def validate_root(path: str, guarded: list[str] | None = None) -> tuple[str, str | None]:
    """``(status, reason)`` where status is ``ok``, ``absent`` or ``refused``."""
    if not os.path.isabs(path):
        return "refused", "not an absolute path"
    trimmed = path.rstrip("/") or "/"
    if trimmed == "/":
        return "refused", "the filesystem root"
    if ".." in trimmed.split("/") or os.path.normpath(trimmed) != trimmed:
        return "refused", "not a normalised path"
    if not os.path.lexists(trimmed):
        return "absent", None
    if os.path.islink(trimmed):
        return "refused", "the root is itself a symlink"
    real = os.path.realpath(trimmed)
    if real != trimmed:
        return "refused", f"a symlink in its path; configure {real} if that is meant"
    if not os.path.isdir(trimmed):
        return "refused", "not a directory"
    for held in guarded or []:
        holds = _holds(trimmed, held)
        if holds is None:
            return "refused", f"cannot stat it or {held}, a home or worktree repository, to compare them"
        if holds:
            return "refused", f"holds {held}, a home or worktree repository"
    return "ok", None


# --------------------------------------------------------------------------- #
# worktree registrations
# --------------------------------------------------------------------------- #


def _git(*args: str) -> str:
    """Git's stdout through the shared runner, killed after ``GIT_TIMEOUT``.

    Run from a git hook, an inherited GIT_DIR or GIT_WORK_TREE would point
    `git -C` at another repository, so Git runs without any ``GIT_*`` variable.
    Raises the runner's ``CommandError`` family; each caller translates it.
    """
    return run_stdout(["git", *args], cwd=None, timeout=GIT_TIMEOUT, env=without_git_environment())


def registered_worktrees(repos: list[Path]) -> list[str]:
    """Real paths of every worktree each repo registers. Any failure raises ConfigError."""
    found: list[str] = []
    for repo in repos:
        try:
            output = _git("-C", str(repo), "worktree", "list", "--porcelain", "-z")
        except CommandUnavailable as exc:
            raise ConfigError(f"cannot run git for {repo}: {exc.__cause__}") from exc
        except CommandFailed as exc:
            raise ConfigError(f"git worktree list failed for {repo}: {exc.stderr or exc.returncode}") from exc
        except CommandTimedOut as exc:
            raise ConfigError(str(exc)) from exc
        # -z: NUL-terminated fields, so a path holding a newline stays whole.
        for line in output.split("\0"):
            if line.startswith("worktree "):
                found.append(os.path.realpath(line[len("worktree "):]))
    if not found:
        raise ConfigError("no worktree registrations read; refusing to classify without them")
    return found


# Hops followed along an alternates chain before the read gives up (and refuses).
_ALTERNATES_MAX = 16


def _git_common_dir(worktree: str) -> str:
    try:
        path = _git("-C", worktree, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    except CommandUnavailable as exc:
        raise ConfigError(f"cannot run git for {worktree}: {exc.__cause__}") from exc
    except CommandTimedOut as exc:
        raise ConfigError(str(exc)) from exc
    except CommandFailed as exc:
        path, detail = "", exc.stderr or exc.returncode
    else:
        # Git exited 0; the runner returns no stderr then, so there is none to quote.
        detail = 0
    if not os.path.isabs(path):
        raise ConfigError(
            f"cannot read the git dir of {worktree}: {detail}"
            " (if its directory or .git was deleted, `git worktree prune` clears the"
            " registration; if its .git names a moved git dir, `git worktree repair`)"
        )
    return os.path.realpath(path)


def _alternates(objects: str) -> list[str]:
    """Object directories ``objects/info/alternates`` borrows from; an unreadable one raises."""
    path = os.path.join(objects, "info", "alternates")
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc.strerror}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise ConfigError(f"{path} is not a regular file")
    try:
        with open(path, "rb") as handle:
            lines = handle.read().split(b"\n")
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc.strerror}") from exc
    found: list[str] = []
    for raw_line in lines:
        # Git separates entries at LF; other whitespace belongs to the path.
        # Only empty entries and lines starting with '#' are skipped: trimming,
        # universal-newline decoding or splitlines() can hide a borrowed store.
        # fsdecode preserves filesystem bytes rather than replacing invalid UTF-8.
        if not raw_line or raw_line.startswith(b"#"):
            continue
        line = os.fsdecode(raw_line)
        if line.startswith('"'):
            # A C-quoted path; not parsed here, so nothing is classified past it.
            raise ConfigError(f"quoted path in {path}; refusing to classify without it")
        if not os.path.isabs(line):
            line = os.path.join(objects, line)
        found.append(os.path.realpath(line))
    return found


def repository_stores(worktrees: list[str]) -> list[str]:
    """Git dirs and borrowed object stores the configured repositories depend on.

    For every registered worktree: its common git dir, and every object directory
    reached through ``objects/info/alternates``, followed transitively. An entry
    holding any of these is kept, because removing it breaks a configured
    repository. A repository the config does not name is not read (see the limits
    in the module docstring). Any failure raises ConfigError.
    """
    stores: list[str] = []
    pending: list[tuple[str, int]] = []
    for worktree in worktrees:
        state = _target_state(worktree)
        if state == "gone":
            # A prunable registration: its directory was deleted. Its common git
            # dir is the one every other worktree of that repository reports.
            # A directory whose `.git` alone is gone is not skipped: a bare
            # repository has no `.git` either, and skipping it would leave the
            # configured repository's git dir and alternates chain unrecorded.
            # That case exits 2 (see the limits above).
            continue
        if state == "unknown":
            raise ConfigError(f"cannot stat the registered worktree {worktree}")
        common = _git_common_dir(worktree)
        if common not in stores:
            stores.append(common)
            pending.append((os.path.join(common, "objects"), 0))
    seen: set[str] = set()
    while pending:
        objects, depth = pending.pop()
        if objects in seen:
            continue
        seen.add(objects)
        for borrowed in _alternates(objects):
            if depth + 1 > _ALTERNATES_MAX:
                raise ConfigError(f"alternates chain from {objects} is deeper than {_ALTERNATES_MAX}")
            if borrowed not in stores:
                stores.append(borrowed)
            pending.append((borrowed, depth + 1))
    return stores


# --------------------------------------------------------------------------- #
# classification
# --------------------------------------------------------------------------- #


@dataclass
class Entry:
    path: str
    owner: str
    size_bytes: int = 0
    age_seconds: int | None = None
    reason: str | None = None
    identity: tuple[int, int] | None = field(default=None, repr=False)


def _overlaps(a: str, b: str) -> bool | None:
    """Either path is or holds the other; ``None`` when that cannot be told (see ``_holds``)."""
    both = (_holds(a, b), _holds(b, a))
    if True in both:
        return True
    return None if None in both else False


def live_worktree_reason(path: str, worktrees: list[str]) -> str | None:
    for wt in worktrees:
        overlap = _overlaps(path, wt)
        if overlap is None:
            return f"cannot stat it or the registered worktree {wt} to compare them"
        if overlap:
            return f"registered worktree {wt}"
    return None


def repository_store_reason(path: str, stores: list[str]) -> str | None:
    for store in stores:
        overlap = _overlaps(path, store)
        if overlap is None:
            return f"cannot stat it or the git dir or object store {store} to compare them"
        if overlap:
            return f"git dir or object store {store} of a configured repository"
    return None


def configured_root_reason(path: str, roots: list[str]) -> str | None:
    # One direction only: an entry that IS or CONTAINS another root. Every entry of
    # a root nested inside this one sits under that root, and is not refused for it.
    for other in roots:
        holds = _holds(path, other)
        if holds is None:
            return f"cannot stat it or the configured root {other} to compare them"
        if holds:
            return f"holds the configured root {other}"
    return None


def grace_reason(age: float, grace_seconds: int) -> str | None:
    if age < grace_seconds:
        return f"modified {format_age(max(0.0, age))} ago, inside the {format_age(grace_seconds)} grace window"
    return None


def _target_state(path: str) -> str:
    """``present``, ``gone`` or ``unknown``. Only a missing path is ``gone``.

    ``os.path.exists`` answers False on a permission error too, which would read
    an unreachable live worktree as an abandoned one.
    """
    try:
        os.stat(path)
    except FileNotFoundError:
        return "gone"
    except (OSError, ValueError):
        return "unknown"
    return "present"


def _linked_gitdir_reason(
    git_file: str, entry: str, *, owned: bool = False, inner: set[str] | None = None
) -> str | None:
    """A ``.git`` file whose git dir exists outside the entry is someone's live worktree.

    ``inner`` collects the git dirs inside the entry that a pointer names. With
    ``owned`` (a retiring review round), a file that does not start with
    ``gitdir:`` is one git refuses to follow, so removing it orphans nothing.
    """
    try:
        with open(git_file, encoding="utf-8", errors="replace") as handle:
            text = handle.read(_GIT_FILE_MAX + 1)
    except OSError as exc:
        return f"unreadable .git file {git_file}: {exc.strerror}"
    # An empty regular file names no Git dependency (uv creates sdists-v9/.git).
    # Nonempty files, including whitespace-only or malformed pointers, still
    # need parsing or protection. Unreadable files stay protected above; symlinks
    # and .git directories keep their separate scan rules. Ignoring this marker
    # does not exempt its siblings or parent from dependency checks.
    if text == "":
        return None
    lines = text.strip().splitlines()
    if len(text) > _GIT_FILE_MAX or len(lines) != 1 or not lines[0].startswith("gitdir:"):
        # Inputs that reach here, and what an owned round does with each:
        # - not starting with `gitdir:` (a fixture's garbage, a whitespace-only
        #   or multi-line file, no prefix at all): exempt. Git follows a .git
        #   file only when it starts with exactly `gitdir: ` and answers
        #   "invalid gitfile format" otherwise (git 2.50.1, probed 2026-10-22),
        #   so none of these is a working link. A single pointer line behind
        #   leading blanks reaches here only when the file is over the read
        #   cap; within the cap the strip above parses it as a pointer, which
        #   keeps it more strictly than git would;
        # - starting with `gitdir:` but over the read cap: kept. Git strips
        #   trailing newlines, so a pointer padded past the cap still reaches
        #   its git dir, which may be outside the round;
        # - starting with `gitdir:` but multi-line within the cap: kept,
        #   conservatively. Git reads the extra lines as part of the path and
        #   answers "not a git repository", so this links nothing.
        # Unreadable files returned above and a pointer whose target cannot be
        # resolved (below) stay protected in an owned round too.
        if owned and not text.startswith("gitdir:"):
            return None
        return f"unparseable .git file {git_file}"
    target = lines[0][len("gitdir:"):].strip()
    if not os.path.isabs(target):
        target = os.path.join(os.path.dirname(git_file), target)
    try:
        target = os.path.realpath(target)
    except (OSError, ValueError):
        return f"unparseable .git file {git_file}"
    if target.startswith(entry + os.sep):
        if inner is not None:
            inner.add(target)
        return None  # a submodule, or a separated git dir, inside the same entry
    state = _target_state(target)
    if state == "unknown":
        return f"cannot stat the git dir {target} named by {git_file}"
    if state == "present":
        return f"linked worktree {os.path.dirname(git_file)} of an unconfigured repository ({target})"
    return None


def _looks_like_git_dir(path: str) -> bool:
    """A git dir by git's own layout test: a ``HEAD`` file, ``objects`` and ``refs``, never followed."""
    try:
        head = os.lstat(os.path.join(path, "HEAD"))
        objects = os.lstat(os.path.join(path, "objects"))
        refs = os.lstat(os.path.join(path, "refs"))
    except OSError:
        return False
    return stat.S_ISREG(head.st_mode) and stat.S_ISDIR(objects.st_mode) and stat.S_ISDIR(refs.st_mode)


def _is_bare(git_dir: str) -> bool:
    """True only when git reads ``core.bare = true`` from the git dir's own config.

    A bare repository has no main work tree, so nothing outside can point at it
    as one. Any failure answers False, which keeps the git dir: a Git that exits
    non-zero (``--get`` exits 1 for an unset key), cannot start, or runs past
    ``GIT_TIMEOUT``. ``--file`` does not follow ``include.path`` and ignores
    GIT_CONFIG_* overrides; stripping GIT_* is defensive, as in the other git calls here.
    """
    config = os.path.join(git_dir, "config")
    try:
        if not stat.S_ISREG(os.lstat(config).st_mode):
            return False  # never read a FIFO or follow a link
        output = _git("config", "--file", config, "--type=bool", "--get", "core.bare")
    except (OSError, CommandError):
        return False
    return output.strip() == "true"


def _detached_reason(git_dir: str, entry: str, inner: set[str]) -> str | None:
    """Whether an entry may be removed with a git dir not beside its own work tree.

    The same rule holds in an unowned entry and in a retiring review round
    (#1185, #997). Inputs that share this shape inside an entry, and what each gets:
    - a bare fixture (``origin.git``) with no worktree records: removed;
    - a bare repository with a linked worktree outside the entry: kept, by its
      ``worktrees`` record;
    - a ``--separate-git-dir`` target whose main work tree is in the entry (the
      ``.git`` file naming it was found inside): removed;
    - a ``--separate-git-dir`` target whose main work tree is outside: kept. Its
      config says ``bare = false`` and records no work tree, so only an
      in-entry pointer can clear it;
    - a decoy: an in-entry ``.git`` file naming a separated git dir whose real
      main work tree is outside: removed. In a round it needs a reviewer to have
      copied or written a pointer; in an unowned entry, copying that work tree's
      ``.git`` file into the entry beside its git dir does it, and nothing rules
      that out;
    - a git dir with no in-entry pointer whose config is missing, unreadable, not
      a regular file or not ``bare = true``: kept. A git dir an in-entry pointer
      names is cleared without reading its config;
    - a bare repository another one borrows from through ``alternates``, one
      driven as ``git --git-dir=<it> --work-tree=<elsewhere>``, one an outside
      clone names as its remote, or a ``--separate-git-dir`` target given
      ``core.bare = true`` by hand while its work tree outside still points at
      it: removed. None leaves a record inside the git dir; the first is the
      limit ordinary clones already carry. In a round each means a reviewer
      wrote outside it; in an unowned entry nothing rules them out, which is why
      a root must hold only disposable children;
    - a git dir whose linked worktree outside was moved with plain ``mv``
      rather than ``git worktree move``, or sits on a volume that is not
      mounted: removed. Its ``worktrees`` record names a path that does not
      exist, which ``_main_repo_reason`` treats as a prunable registration; the
      same holds for an ordinary clone's ``.git``;
    - the git dir of a configured repository, or an object store one borrows
      from: kept earlier, by ``repository_store_reason``.
    The entry itself being a git dir is decided in ``scan`` and stays kept.
    """
    reason = _main_repo_reason(git_dir, entry)
    if reason:
        return reason
    if os.path.realpath(git_dir) in inner or _is_bare(git_dir):
        return None
    return _detached_git_dir(git_dir)


def _detached_git_dir(path: str) -> str:
    return (
        f"{path} is a git dir not beside its own work tree (a bare repository or a "
        "--separate-git-dir target), which a repository outside this entry may depend on"
    )


def _main_repo_reason(git_dir: str, entry: str) -> str | None:
    """A ``.git`` directory whose linked worktrees live outside the entry.

    Removing the entry deletes the git dir those worktrees point back at, so they
    stop being repositories. Reads ``<git_dir>/worktrees/*/gitdir``, each the path
    of one worktree's ``.git`` file.
    """
    records = os.path.join(git_dir, "worktrees")
    try:
        names = sorted(os.listdir(records))
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"unreadable worktree records {records}: {exc.strerror}"
    for name in names:
        gitdir_file = os.path.join(records, name, "gitdir")
        try:
            st = os.lstat(gitdir_file)
        except FileNotFoundError:
            continue  # a half-pruned record names no worktree
        except OSError as exc:
            return f"unreadable worktree record {gitdir_file}: {exc.strerror}"
        if not stat.S_ISREG(st.st_mode):
            # Never open a FIFO or device: the read would block the sweep.
            return f"unparseable worktree record {gitdir_file}"
        try:
            with open(gitdir_file, encoding="utf-8", errors="replace") as handle:
                text = handle.read(_GIT_FILE_MAX + 1)
        except OSError as exc:
            return f"unreadable worktree record {gitdir_file}: {exc.strerror}"
        # Read the record whole (#1265): git writes the worktree's `.git` path
        # verbatim plus one newline, and a path may itself hold a newline, as
        # git's own readers allow. Outer whitespace is stripped as before, so a
        # one-line record reads exactly as it did. Inputs that share this shape,
        # and what each gets:
        # - a one-line record, blanks around it or not: read as before;
        # - a record git wrote for a path holding a newline: read whole, so a
        #   worktree inside the entry no longer keeps it, and one outside still
        #   does;
        # - a record holding a line break (any `str.splitlines` splits on, as
        #   before) whose path does not exist, or cannot be statted, wherever it
        #   points: kept, as unparseable. A hand-made
        #   record (`/outside/wt\nx/.git`) reads whole as a missing path, and
        #   a one-line missing path is cleared as prunable, but before #1265
        #   every multi-line record was kept, and only one naming a path that
        #   exists is released here. Git writes the missing case too, once the
        #   worktree's directory is deleted. Text mode reads a CR inside a path
        #   as LF, so a path holding a CR names a missing path and is kept;
        # - an empty or blank record, or one over the read cap: kept, as before.
        target = text.strip()
        if len(text) > _GIT_FILE_MAX or not target:
            return f"unparseable worktree record {gitdir_file}"
        if not os.path.isabs(target):
            target = os.path.join(os.path.dirname(gitdir_file), target)
        try:
            worktree = os.path.dirname(os.path.realpath(target))
        except (OSError, ValueError):
            return f"unparseable worktree record {gitdir_file}"
        state = _target_state(target)
        if len(target.splitlines()) > 1 and state != "present":
            return f"unparseable worktree record {gitdir_file}"
        if worktree == entry or worktree.startswith(entry + os.sep):
            continue
        if state == "unknown":
            return f"cannot stat the worktree {worktree} named by {gitdir_file}"
        if state == "present":
            return f"repository whose worktree {worktree} lives outside this entry"
    return None


@dataclass
class _Scan:
    size: int = 0
    newest: float = 0.0
    problems: list[str] = field(default_factory=list)
    linked: str | None = None


def _stamp(st: os.stat_result, *, owned: bool = False) -> float:
    """When a path last changed: an mtime restored by ``tar -x`` or ``cp -a`` is
    not, but the ctime of the restoring write is.

    ``owned`` (a review round being retired by its receipt) ignores a time later
    than the clock reads now, which cannot say when anything was written. A round has
    no grace window to outwait, so such a time would keep it until that date arrives.
    What can carry one, and what each still answers:

    - an mtime set ahead with ``utime`` or restored by an archive: ignored. The
      path's ctime, which neither can set, still says when it was written;
    - an mtime or ctime from before the clock was set back: ignored. Nothing says
      when that path was written, and the caller has attested that its processes ended;
    - a write by a process on a filesystem whose clock runs ahead of this host's:
      ignored, though it is a real write. Only the caller's attestation covers it.

    A write that lands after ``classify`` read its ``now`` and before the scan reads
    that path is not ahead of this clock, which is read after the path's ``lstat``, so
    it still keeps the round. That is a narrow window, not a guard against concurrent
    writers: a write after its path was scanned is missed, here and before this rule.

    The age sweep has no such attestation, so there a future time still keeps the entry.
    """
    times = (st.st_mtime, st.st_ctime)
    if owned:
        clock = time.time()
        times = tuple(t for t in times if t <= clock)
    return max(times, default=0.0)


def _usage(st: os.stat_result) -> int:
    blocks = getattr(st, "st_blocks", None)
    return blocks * 512 if blocks is not None else st.st_size


def scan(entry: str, top: os.stat_result, *, owned: bool = False) -> _Scan:
    """Size and newest timestamp over the whole tree, never following a symlink.

    ``owned`` is set only for a review round being retired by its allocation
    receipt; it exempts a ``.git`` file that does not start with ``gitdir:`` (see
    ``_linked_gitdir_reason``) and a timestamp in the future (see ``_stamp``). Detached git dirs are judged by
    ``_detached_reason`` either way.
    """
    result = _Scan(size=_usage(top), newest=_stamp(top, owned=owned))
    if not stat.S_ISDIR(top.st_mode):
        return result
    if _looks_like_git_dir(entry):
        result.linked = _detached_git_dir(entry)  # the entry is itself a git dir
    # Detached git dirs are judged after the walk, once every in-entry `.git`
    # pointer to them has been seen.
    inner: set[str] = set()
    detached: list[str] = []

    def onerror(exc: OSError) -> None:
        result.problems.append(f"unreadable {exc.filename}: {exc.strerror}")

    for dirpath, dirnames, filenames in os.walk(entry, onerror=onerror, followlinks=False):
        for name in list(dirnames) + filenames:
            child = os.path.join(dirpath, name)
            try:
                st = os.lstat(child)
            except OSError as exc:
                result.problems.append(f"unreadable {child}: {exc.strerror}")
                continue
            result.size += _usage(st)
            result.newest = max(result.newest, _stamp(st, owned=owned))
            if st.st_dev != top.st_dev:
                result.problems.append(f"{child} is on another filesystem")
                if name in dirnames:
                    dirnames.remove(name)
            if result.linked is None:
                if name == ".git" and stat.S_ISREG(st.st_mode):
                    result.linked = _linked_gitdir_reason(child, entry, owned=owned, inner=inner)
                elif stat.S_ISDIR(st.st_mode) and name == ".git":
                    # An ordinary clone's git dir may hold worktree records naming
                    # trees elsewhere.
                    result.linked = _main_repo_reason(child, entry)
                elif (
                    stat.S_ISDIR(st.st_mode)
                    and ".git" not in os.path.relpath(child, entry).split(os.sep)
                    and _looks_like_git_dir(child)
                ):
                    # Any other git dir records nothing about who uses it: the main
                    # worktree of a --separate-git-dir repository holds the only
                    # pointer, outside. A git dir inside a `.git` (a submodule's,
                    # under modules/) belongs to the clone around it.
                    detached.append(child)
    for git_dir in detached:
        if result.linked is not None:
            break
        result.linked = _detached_reason(git_dir, entry, inner)
    return result


def classify(
    entry: str,
    *,
    device: int,
    worktrees: list[str],
    roots: list[str],
    grace_seconds: int,
    now: float,
    stores: list[str],
    owned: bool = False,
) -> Entry:
    """One owner class for one direct child of a root. Fails closed to ``unclassified``.

    ``device`` is the root's ``st_dev``: an entry on another one is a mount point.
    """
    try:
        top = os.lstat(entry)
    except OSError as exc:
        return Entry(entry, UNCLASSIFIED, reason=f"cannot stat: {exc.strerror}")
    identity = (top.st_dev, top.st_ino)
    if stat.S_ISLNK(top.st_mode):
        return Entry(entry, UNCLASSIFIED, reason="a symlink; never followed", identity=identity)
    if not (stat.S_ISDIR(top.st_mode) or stat.S_ISREG(top.st_mode)):
        return Entry(entry, UNCLASSIFIED, reason="neither a file nor a directory", identity=identity)
    if top.st_dev != device:
        return Entry(entry, UNCLASSIFIED, reason="a mount point", identity=identity)
    found = scan(entry, top, owned=owned)
    age = max(0, int(now - found.newest))
    reason = configured_root_reason(entry, roots)
    if reason:
        return Entry(entry, UNCLASSIFIED, found.size, age, reason, identity)
    reason = live_worktree_reason(entry, worktrees) or repository_store_reason(entry, stores)
    if reason:
        return Entry(entry, LIVE, found.size, age, reason, identity)
    if found.problems:
        shown = "; ".join(found.problems[:3])
        more = f" (+{len(found.problems) - 3} more)" if len(found.problems) > 3 else ""
        return Entry(entry, UNCLASSIFIED, found.size, age, shown + more, identity)
    if found.linked:
        return Entry(entry, LIVE, found.size, age, found.linked, identity)
    reason = grace_reason(now - found.newest, grace_seconds)
    if reason:
        return Entry(entry, GRACE, found.size, age, reason, identity)
    return Entry(entry, STALE, found.size, age, None, identity)


# --------------------------------------------------------------------------- #
# removal — the last gate, checked against the filesystem rather than the report
# --------------------------------------------------------------------------- #


def remove_entry(entry: str, root: str, identity: tuple[int, int] | None) -> None:
    """Remove one entry directly under ``root``, or raise ``Refused``."""
    name = os.path.basename(entry)
    if entry == root or name in ("", ".", "..") or os.path.dirname(entry) != root:
        raise Refused("not a direct child of its root")
    if os.path.realpath(root) != root or os.path.realpath(os.path.dirname(entry)) != root:
        raise Refused("the root no longer resolves to itself")
    try:
        st = os.lstat(entry)
    except OSError as exc:
        raise Refused(f"cannot stat: {exc.strerror}") from exc
    if stat.S_ISLNK(st.st_mode):
        raise Refused("a symlink; never followed")
    if identity is None or (st.st_dev, st.st_ino) != identity:
        raise Refused("changed since it was classified")
    if stat.S_ISDIR(st.st_mode):
        if not shutil.rmtree.avoids_symlink_attacks:
            raise Refused("this platform's rmtree is not symlink-attack safe")
        shutil.rmtree(entry)
    elif stat.S_ISREG(st.st_mode):
        os.unlink(entry)
    else:
        raise Refused("neither a file nor a directory")


# A round is allocated by the cockpit, not inferred from a directory's name or
# age. Its receipt is retained OUTSIDE the round before any reviewer is launched.
# This is ownership/correlation evidence, not authentication against a writer
# with the cockpit's filesystem access. The caller must finish every reviewer
# and descendant process before asking for immediate retirement.
def _round_root(path: str, settings: Settings, repo: Path) -> list[str]:
    roots = [expand_root(raw, root=repo).rstrip("/") or "/" for raw in settings.roots]
    if path not in roots:
        raise ConfigError("review round root is not an expanded scratch.roots entry")
    status, reason = validate_root(path, guarded_paths(settings.repos))
    if status != "ok":
        raise ConfigError(f"review round root unavailable: {reason or status}")
    # A configured system temp directory would put unrelated users' artifacts
    # under a disposable-root policy. It is not a review namespace.
    if path in {"/tmp", "/private/tmp", os.path.realpath(os.environ.get("TMPDIR", "/tmp"))}:  # nosec B108 - rejects system temp roots
        raise ConfigError("a system temp directory itself is not a review round root")
    for worktree in registered_worktrees(settings.repos):
        # A root may contain a review worktree from another round, but may not
        # sit inside a worktree. Otherwise allocation puts disposable copies in
        # somebody's checkout and can make them part of a later git add.
        if _holds(worktree, path) is not False:
            raise ConfigError(f"review round root is inside a registered worktree: {worktree}")
    return roots


def _read_round_json(path: Path) -> dict:
    """Bounded regular-file read; never block on a FIFO or follow a final link."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > 16384:
            raise ConfigError("review round record must be a small, unaliased regular file")
        raw = os.read(fd, 16385)
    finally:
        os.close(fd)
    try:
        record = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise ConfigError("invalid review round record") from exc
    if not isinstance(record, dict) or set(record) != ROUND_KEYS:
        raise ConfigError("invalid review round record shape")
    return record


def create_review_round(root: str, head: str, settings: Settings, repo: Path) -> dict:
    """Allocate a private, fresh direct child; return its caller-retained receipt."""
    _round_root(root, settings, repo)
    if not isinstance(head, str) or re.fullmatch(r"[0-9a-f]{40}", head) is None:
        raise ConfigError("--head must be the full reviewed commit SHA")
    root_identity = stable_identity(root)
    token = uuid.uuid4().hex
    path = Path(root) / f"review-{token}"
    path.mkdir(mode=0o700)
    record = {
        "kind": "devkit-review-round", "version": ROUND_VERSION, "id": token, "head": head,
        "root": root, "path": str(path), "root_identity": root_identity,
        "identity": stable_identity(str(path)),
    }
    fd = os.open(path / ROUND_MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(record, handle, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    validate_review_round(record, settings, repo, head=head)
    return record


def validate_review_round(record: dict, settings: Settings, repo: Path, *, head: str | None = None,
                          marker_required: bool = True) -> list[str]:
    """Verify allocation identity and namespace; does not attest process liveness."""
    if not isinstance(record, dict) or set(record) != ROUND_KEYS:
        raise ConfigError("invalid review round record shape")
    if (record["kind"] != "devkit-review-round" or type(record["version"]) is not int
            or record["version"] not in (1, ROUND_VERSION) or not isinstance(record["id"], str)
            or re.fullmatch(r"[0-9a-f]{32}", record["id"]) is None
            or not isinstance(record["head"], str) or re.fullmatch(r"[0-9a-f]{40}", record["head"]) is None
            or not isinstance(record["root"], str) or not isinstance(record["path"], str)):
        raise ConfigError("invalid review round record fields")
    # A version 1 receipt binds the legacy (st_dev, st_ino) pair and keeps that
    # exact check; version 2 binds stable_identity's tagged form. Neither
    # version accepts the other's shape.
    legacy = record["version"] == 1
    if not all(valid_identity(record[key], legacy=legacy) for key in ("identity", "root_identity")):
        raise ConfigError("invalid review round filesystem identity")
    roots = _round_root(record["root"], settings, repo)
    path = record["path"]
    if path != str(Path(record["root"]) / f"review-{record['id']}"):
        raise ConfigError("review round path does not match its allocation")
    _round_identities(record)
    if head is not None and record["head"] != head:
        raise ConfigError("review round belongs to another reviewed head")
    marker = Path(path) / ROUND_MARKER
    if (marker_required or os.path.lexists(marker)) and _read_round_json(marker) != record:
        raise ConfigError("review round allocation receipt does not match its marker")
    return roots


def _round_identities(record: dict) -> tuple[tuple[int, int], tuple[int, int]]:
    """The live (st_dev, st_ino) of a receipt's root and round, refusing a replaced one."""
    st = os.lstat(record["path"])
    path = bound_identity(record["identity"], record["path"]) if stat.S_ISDIR(st.st_mode) else None
    # The inode ties this lstat (a directory, not a link) to the object bound
    # above; remove_entry then re-compares the lstat pair right before deletion.
    if path is None or path[1] != st.st_ino:
        raise ConfigError("review round was replaced or is not a directory")
    root = bound_identity(record["root_identity"], record["root"])
    if root is None:
        raise ConfigError("review round root was replaced")
    return root, (st.st_dev, st.st_ino)


def require_review_scratch(path: str, head: str, settings: Settings, repo: Path) -> str:
    """A lens tree is a direct child of a verified allocated review round."""
    if not os.path.isabs(path) or os.path.realpath(path) != path:
        raise ConfigError("review scratch must be an absolute path without aliases")
    parent = Path(path).parent
    record = _read_round_json(parent / ROUND_MARKER)
    validate_review_round(record, settings, repo, head=head)
    if record["path"] != str(parent):
        raise ConfigError("review scratch is not inside its allocated round")
    return str(parent)


def finish_review_round(record: dict, settings: Settings, repo: Path, *, apply: bool = False,
                        reviewers_finished: bool = False, resuming: bool = False,
                        before_remove=None) -> Outcome:
    """Retire only a caller-owned finished round, keeping dependency protections.

    The age exemption applies only to an allocated, identity-matched round whose
    caller attests reviewers and descendant processes have ended. Unowned session
    entries, reused paths, live worktrees, borrowed stores, git dirs something
    outside the round depends on, aliases and unreadable entries are NOT exempt.
    A timestamp in the future is ignored (``_stamp``). A write during retirement is
    not reliably detected, so the attestation is what rules one out.
    A ``.git`` file that does not start with ``gitdir:`` is not protected here
    (#997). Fixture git dirs are not protected in any entry; ``_detached_reason``
    lists what is (#1185).
    """
    if apply and not reviewers_finished:
        raise ConfigError("--apply retirement requires --reviewers-finished after all processes end and findings are recorded")
    # Only session_cleanup's durable, approved removal journal uses resuming.
    # Standalone receipt retirement still requires its in-round marker. Resume
    # tolerates ONLY an absent marker, never a malformed/replaced marker or an
    # identity change; interrupted rmtree can remove that file before the tree.
    roots = validate_review_round(record, settings, repo, marker_required=not resuming)
    worktrees = registered_worktrees(settings.repos)
    stores = repository_stores(worktrees)
    entry = classify(record["path"], device=_round_identities(record)[0][0], worktrees=worktrees,
                     stores=stores, roots=[r for r in roots if r != record["root"]],
                     grace_seconds=0, now=time.time(), owned=True)
    if entry.owner != STALE:
        return Outcome(record["path"], "kept", f"{entry.owner}: {entry.reason}")
    if not apply:
        return Outcome(record["path"], "eligible", "caller must finish processes and record findings before applying")
    # The initial classification is only a survey. Refresh dependencies and the
    # configured roots at act time, just as age-based apply does. This narrows
    # accidental concurrent changes; it does not permit concurrent writers.
    roots = validate_review_round(record, settings, repo, marker_required=not resuming)
    try:
        worktrees = registered_worktrees(settings.repos)
        stores = repository_stores(worktrees)
    except ConfigError as exc:
        return Outcome(record["path"], "kept", str(exc))
    fresh = classify(record["path"], device=_round_identities(record)[0][0], worktrees=worktrees,
                     stores=stores, roots=[r for r in roots if r != record["root"]],
                     grace_seconds=0, now=time.time(), owned=True)
    if fresh.owner != STALE:
        return Outcome(record["path"], "kept", f"now {fresh.owner}: {fresh.reason}")
    validate_review_round(record, settings, repo, marker_required=not resuming)
    live = _round_identities(record)[1]
    if before_remove is not None:
        before_remove()
    remove_entry(record["path"], record["root"], live)
    return Outcome(record["path"], "removed")


# --------------------------------------------------------------------------- #
# report + apply
# --------------------------------------------------------------------------- #


@dataclass
class RootReport:
    root: str
    status: str
    reason: str | None = None
    entries: list[Entry] = field(default_factory=list)
    device: int | None = field(default=None, repr=False)


def survey(settings: Settings, *, root: Path, now: float) -> list[RootReport]:
    guarded = guarded_paths(settings.repos)
    expanded: list[tuple[str, str, str | None]] = []
    for raw in settings.roots:
        try:
            path = expand_root(raw, root=root)
        except ValueError as exc:
            expanded.append((raw, "refused", str(exc)))
            continue
        path = path.rstrip("/") or "/"
        status, reason = validate_root(path, guarded)
        expanded.append((path, status, reason))
    # Every configured root is protected as an entry, refused ones included.
    protected = [path for path, _, _ in expanded if os.path.isabs(path)]
    worktrees = registered_worktrees(settings.repos)
    stores = repository_stores(worktrees)
    reports: list[RootReport] = []
    for path, status, reason in expanded:
        report = RootReport(path, status, reason)
        reports.append(report)
        if status != "ok":
            continue
        others = [r for r in protected if r != path]
        try:
            report.device = os.stat(path).st_dev
            names = sorted(os.listdir(path))
        except OSError as exc:
            report.status, report.reason = "refused", f"cannot list: {exc.strerror}"
            continue
        for name in names:
            report.entries.append(
                classify(
                    os.path.join(path, name),
                    device=report.device,
                    worktrees=worktrees,
                    stores=stores,
                    roots=others,
                    grace_seconds=settings.grace_seconds,
                    now=now,
                )
            )
    return reports


@dataclass
class Outcome:
    path: str
    action: str  # removed | kept | failed
    reason: str | None = None


def apply(
    reports: list[RootReport], settings: Settings, *, older_than: int, now_fn=time.time
) -> list[Outcome]:
    protected = [r.root for r in reports if os.path.isabs(r.root)]
    outcomes: list[Outcome] = []
    for report in reports:
        if report.status != "ok" or report.device is None:
            continue
        others = [r for r in protected if r != report.root]
        for entry in report.entries:
            if entry.owner != STALE or entry.age_seconds is None or entry.age_seconds < older_than:
                continue
            # Re-read everything the decision rests on, as close to the removal as
            # possible: a lane may have registered a worktree or written a file since
            # the report was taken.
            try:
                worktrees = registered_worktrees(settings.repos)
                stores = repository_stores(worktrees)
            except ConfigError as exc:
                outcomes.append(Outcome(entry.path, "kept", str(exc)))
                continue
            fresh = classify(
                entry.path,
                device=report.device,
                worktrees=worktrees,
                stores=stores,
                roots=others,
                grace_seconds=settings.grace_seconds,
                now=now_fn(),
            )
            if fresh.owner != STALE or fresh.age_seconds is None or fresh.age_seconds < older_than:
                outcomes.append(Outcome(entry.path, "kept", f"now {fresh.owner}: {fresh.reason}"))
                continue
            if fresh.identity != entry.identity:
                outcomes.append(Outcome(entry.path, "kept", "replaced since it was classified"))
                continue
            try:
                remove_entry(entry.path, report.root, fresh.identity)
            except Refused as exc:
                outcomes.append(Outcome(entry.path, "failed", f"refused: {exc}"))
            except OSError as exc:
                outcomes.append(Outcome(entry.path, "failed", f"{exc.filename}: {exc.strerror}"))
            else:
                outcomes.append(Outcome(entry.path, "removed"))
    return outcomes


def format_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GiB"  # pragma: no cover


def format_age(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    s = int(seconds)
    days, rest = divmod(s, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days}d{hours:02d}h"
    if hours:
        return f"{hours}h{minutes:02d}m"
    return f"{minutes}m"


def render(reports: list[RootReport], outcomes: list[Outcome] | None) -> str:
    lines: list[str] = []
    for report in reports:
        if report.status != "ok":
            suffix = f": {report.reason}" if report.reason else ""
            lines.append(f"root {report.root} — {report.status}{suffix}")
            continue
        stale = sum(e.size_bytes for e in report.entries if e.owner == STALE)
        lines.append(f"root {report.root} — stale total {format_size(stale)}")
        for e in report.entries:
            note = f"  ({e.reason})" if e.reason else ""
            lines.append(
                f"  {e.owner:<13} {format_size(e.size_bytes):>10} {format_age(e.age_seconds):>7}"
                f"  {os.path.basename(e.path)}{note}"
            )
    for outcome in outcomes or []:
        note = f"  ({outcome.reason})" if outcome.reason else ""
        lines.append(f"{outcome.action} {outcome.path}{note}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--config", default="config/dev-model.yaml", help="config file to read")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--apply", action="store_true", help="remove stale entries")
    parser.add_argument("--older-than", help="with --apply: minimum age of a removed entry")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--create-review-round", metavar="ROOT", help="allocate a round under an expanded configured scratch root; print its JSON receipt")
    modes.add_argument("--finish-review-round", metavar="RECEIPT", type=Path, help="report or retire the exact round named by a caller-retained allocation receipt")
    parser.add_argument("--head", help="with --create-review-round: full reviewed SHA")
    parser.add_argument("--reviewers-finished", action="store_true", help="attest all round processes ended and the round's findings are recorded outside it")
    parser.add_argument("--disk", action="store_true", help="include available disk space for the repository and configured scratch roots")
    args = parser.parse_args(argv)
    round_mode = args.create_review_round is not None or args.finish_review_round is not None
    if not round_mode and args.apply != (args.older_than is not None):
        parser.error("--apply and --older-than go together")
    if round_mode and (args.older_than is not None or args.disk):
        parser.error("round operations do not accept --older-than or --disk")
    if args.create_review_round is not None and (args.apply or args.reviewers_finished or args.head is None):
        parser.error("round allocation requires --head and accepts no removal flags")
    if args.head is not None and args.create_review_round is None:
        parser.error("--head requires --create-review-round")
    if args.reviewers_finished and (args.finish_review_round is None or not args.apply):
        parser.error("--reviewers-finished requires --finish-review-round and --apply")

    root = repo_root()
    try:
        older_than = parse_age(args.older_than, "--older-than") if args.older_than is not None else None
        settings = load_settings(args.config, root=root)
        if args.create_review_round is not None:
            print(json.dumps(create_review_round(args.create_review_round, args.head, settings, root), sort_keys=True))
            return 0
        if args.finish_review_round is not None:
            record = _read_round_json(args.finish_review_round)
            if isinstance(record.get("path"), str) and args.finish_review_round.resolve().is_relative_to(record["path"]):
                raise ConfigError("retain the allocation receipt outside the disposable round")
            outcome = finish_review_round(record, settings, root, apply=args.apply,
                                          reviewers_finished=args.reviewers_finished)
            print(json.dumps(asdict(outcome)))
            return 1 if outcome.action == "kept" else 0
        reports = survey(settings, root=root, now=time.time())
        outcomes = (
            apply(reports, settings, older_than=older_than) if older_than is not None else None
        )
    except (ConfigError, Refused, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    disks = []
    if args.disk:
        for path in dict.fromkeys([str(root), *(r.root for r in reports)]):
            try:
                usage = shutil.disk_usage(path)
                disks.append({"path": path, "total_bytes": usage.total, "free_bytes": usage.free})
            except OSError as exc:
                disks.append({"path": path, "unavailable": str(exc)})
    if args.json:
        payload: dict[str, object] = {
            "roots": [
                {
                    "root": r.root,
                    "status": r.status,
                    "reason": r.reason,
                    "entries": [
                        {k: v for k, v in asdict(e).items() if k != "identity"} for e in r.entries
                    ],
                }
                for r in reports
            ]
        }
        if outcomes is not None:
            payload["outcomes"] = [asdict(o) for o in outcomes]
        if args.disk:
            payload["disk"] = disks
        print(json.dumps(payload, indent=2))
    else:
        for disk in disks:
            print(f"disk {disk['path']}: " + (f"unavailable: {disk['unavailable']}" if "unavailable" in disk
                                             else f"{format_size(disk['free_bytes'])} available"))
        print(render(reports, outcomes))

    refused = any(r.status == "refused" for r in reports)
    failed = any(o.action == "failed" for o in outcomes or [])
    return 1 if refused or failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
