"""Tests for scripts/sweep_scratch.py — the scratch report and guarded removal (#900).

Every fixture lives under pytest's ``tmp_path``; nothing here points the engine at
a real scratch directory. The engine deletes files, so the refusals listed in
``test_each_refusal_is_what_keeps_its_fixture`` each have a fixture that survives
``--apply`` and a twin that neutralises the guard and asserts the same fixture is
then removed — proof the first test discriminates. The mount-point refusals are
not pinned here: building a mount needs privileges a test run does not have.

Each test's ``tmp_path`` is removed at teardown (#1188). The fixtures are built to
be what the engine cannot prove harmless, so a kept basetemp holds git dirs that
make ``--finish-review-round`` answer ``kept`` for any round this module ran in.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from conftest import REPO_ROOT, require_kit_source

ENGINE_DIR = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ENGINE_DIR / "sweep_scratch.py"

DAY = 86400
OLD = 30 * DAY
GRACE = 3600


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("sweep_scratch_under_test", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


sweep = _load()


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _set_age(path: Path, seconds: int) -> None:
    """Backdate ``path`` and everything under it, bottom-up, never following a symlink."""
    stamp = time.time() - seconds
    lutime = os.utime in os.supports_follow_symlinks
    targets: list[str] = []
    if path.is_dir() and not path.is_symlink():
        for dirpath, dirnames, filenames in os.walk(path, topdown=False):
            targets.extend(os.path.join(dirpath, n) for n in filenames + dirnames)
    targets.append(str(path))
    for target in targets:
        if os.path.islink(target):
            if lutime:
                os.utime(target, (stamp, stamp), follow_symlinks=False)
        else:
            os.utime(target, (stamp, stamp))


def _tree(path: Path, *, age: int = OLD) -> Path:
    (path / "sub").mkdir(parents=True)
    (path / "sub" / "file.txt").write_text("scratch\n", encoding="utf-8")
    _set_age(path, age)
    return path


@pytest.fixture(autouse=True)
def _mtime_only(request, monkeypatch):
    """Fixtures backdate with ``os.utime``, which sets every ctime to now, so the
    engine's ``max(mtime, ctime)`` would read every fixture as fresh. Age is judged
    by mtime alone here; a test whose name holds ``ctime`` keeps the real stamp."""
    if "ctime" not in request.node.name:
        monkeypatch.setattr(sweep, "_stamp", lambda st, **_: st.st_mtime)


def _make_removable(path: str) -> None:
    """Give the owner rwx on ``path`` and every directory under it, so ``rmtree``
    can list and unlink what a test locked. A symlink is never followed, so
    nothing outside the tree is touched; files keep their mode, since unlinking
    one needs only its directory's permissions."""
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        return
    os.chmod(path, stat.S_IMODE(st.st_mode) | stat.S_IRWXU)
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                _make_removable(entry.path)


@pytest.fixture(autouse=True)
def _remove_test_tree(tmp_path: Path, monkeypatch):
    """Remove the test's whole ``tmp_path`` once it ends, pass or fail (#1188).

    Autouse, so it is set up before the fixtures a test requests and torn down
    after them: nothing builds into the tree once this runs. Some tests patch
    ``os`` itself (``sweep.os`` is the ``os`` module), so the patches are undone
    first rather than at monkeypatch's own, later, teardown. A failure here is
    raised, not ignored: a silent leftover is the defect this exists to stop.
    The path is not resolved, so a test that swapped ``tmp_path`` for a symlink
    makes ``rmtree`` raise rather than empty the link's target."""
    yield
    monkeypatch.undo()
    path = os.fspath(tmp_path)
    if not os.path.lexists(path):
        return
    _make_removable(path)
    shutil.rmtree(path)
    assert not os.path.lexists(path), f"test tree survived teardown: {path}"


@pytest.fixture
def base(tmp_path: Path) -> Path:
    # Resolved: the engine refuses a root with a symlink in its path, and macOS
    # temp dirs sit under /var -> /private/var.
    return Path(os.path.realpath(tmp_path))


@pytest.fixture
def repo(base: Path) -> Path:
    path = base / "repo"
    path.mkdir()
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    _git(path, "commit", "-q", "--allow-empty", "-m", "seed")
    return path


@pytest.fixture
def root(base: Path) -> Path:
    path = base / "scratch"
    path.mkdir()
    return path


def _settings(roots: list[Path | str], repo: Path, grace: int = GRACE):
    return sweep.Settings(roots=[str(r) for r in roots], grace_seconds=grace, repos=[repo])


def _run(roots, repo: Path, *, older_than: int | None, grace: int = GRACE):
    settings = _settings(roots, repo, grace)
    reports = sweep.survey(settings, root=repo, now=time.time())
    outcomes = None if older_than is None else sweep.apply(reports, settings, older_than=older_than)
    return reports, outcomes


def _owners(reports) -> dict[str, str]:
    return {os.path.basename(e.path): e.owner for r in reports for e in r.entries}


# --------------------------------------------------------------------------- #
# report
# --------------------------------------------------------------------------- #


def test_report_classifies_every_owner_and_changes_nothing(root: Path, repo: Path, base: Path):
    _tree(root / "old-session")
    _tree(root / "fresh-session", age=60)
    (root / "old-file.log").write_text("x\n", encoding="utf-8")
    _set_age(root / "old-file.log", OLD)
    _git(repo, "worktree", "add", "-q", "--detach", str(root / "lane-wt"))
    _set_age(root / "lane-wt", OLD)
    outside = _tree(base / "outside")
    (root / "escape").symlink_to(outside)

    before = sorted(p.name for p in root.iterdir())
    reports, _ = _run([root], repo, older_than=None)

    assert _owners(reports) == {
        "old-session": sweep.STALE,
        "fresh-session": sweep.GRACE,
        "old-file.log": sweep.STALE,
        "lane-wt": sweep.LIVE,
        "escape": sweep.UNCLASSIFIED,
    }
    assert sorted(p.name for p in root.iterdir()) == before
    stale = next(e for e in reports[0].entries if e.path.endswith("old-session"))
    assert stale.size_bytes > 0
    assert stale.age_seconds is not None and stale.age_seconds >= OLD - 60


def test_absent_root_is_reported_not_refused(base: Path, repo: Path):
    reports, outcomes = _run([base / "never-made"], repo, older_than=0)
    assert reports[0].status == "absent"
    assert outcomes == []


# --------------------------------------------------------------------------- #
# apply
# --------------------------------------------------------------------------- #


def test_apply_removes_only_stale_entries(root: Path, repo: Path, base: Path):
    _tree(root / "old-session")
    (root / "old-file.log").write_text("x\n", encoding="utf-8")
    _set_age(root / "old-file.log", OLD)
    _tree(root / "fresh-session", age=60)
    _git(repo, "worktree", "add", "-q", "--detach", str(root / "lane-wt"))
    _set_age(root / "lane-wt", OLD)

    _, outcomes = _run([root], repo, older_than=7 * DAY)

    assert sorted(p.name for p in root.iterdir()) == ["fresh-session", "lane-wt"]
    removed = sorted(os.path.basename(o.path) for o in outcomes if o.action == "removed")
    assert removed == ["old-file.log", "old-session"]
    assert root.is_dir()


def test_older_than_spares_a_stale_entry_younger_than_it(root: Path, repo: Path):
    _tree(root / "two-days", age=2 * DAY)
    reports, outcomes = _run([root], repo, older_than=7 * DAY)
    assert _owners(reports) == {"two-days": sweep.STALE}
    assert outcomes == []
    assert (root / "two-days").is_dir()


def test_grace_is_judged_by_the_newest_mtime_anywhere_inside(root: Path, repo: Path):
    entry = _tree(root / "deep")
    deep = entry / "sub" / "a" / "b"
    deep.mkdir(parents=True)
    (deep / "live.txt").write_text("being written\n", encoding="utf-8")
    # The top directory and its first level stay old; only the deep file is new.
    for p in (entry, entry / "sub"):
        os.utime(p, (time.time() - OLD, time.time() - OLD))

    reports, outcomes = _run([root], repo, older_than=0)

    assert _owners(reports) == {"deep": sweep.GRACE}
    assert outcomes == []
    assert (deep / "live.txt").is_file()


def test_registered_worktree_is_kept(root: Path, repo: Path):
    _git(repo, "worktree", "add", "-q", "--detach", str(root / "lane-wt"))
    _set_age(root / "lane-wt", OLD)
    _, outcomes = _run([root], repo, older_than=0)
    assert outcomes == []
    assert (root / "lane-wt" / ".git").is_file()


def test_entry_holding_a_registered_worktree_is_kept(root: Path, repo: Path):
    (root / "session").mkdir()
    _git(repo, "worktree", "add", "-q", "--detach", str(root / "session" / "deep" / "wt"))
    _set_age(root / "session", OLD)
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {"session": sweep.LIVE}
    assert outcomes == []


def test_symlink_entry_out_of_the_root_is_never_followed(root: Path, repo: Path, base: Path):
    outside = _tree(base / "outside")
    (root / "escape").symlink_to(outside)
    _set_age(root / "escape", OLD)

    reports, outcomes = _run([root], repo, older_than=0)

    assert _owners(reports) == {"escape": sweep.UNCLASSIFIED}
    assert outcomes == []
    assert (root / "escape").is_symlink()
    assert (outside / "sub" / "file.txt").is_file()


def test_symlink_inside_a_stale_entry_is_removed_without_following(
    root: Path, repo: Path, base: Path
):
    outside = _tree(base / "outside")
    entry = _tree(root / "old-session")
    (entry / "sub" / "link").symlink_to(outside)
    _set_age(entry, OLD)

    _, outcomes = _run([root], repo, older_than=0)

    assert [o.action for o in outcomes] == ["removed"]
    assert not entry.exists()
    assert (outside / "sub" / "file.txt").is_file()


@pytest.mark.parametrize(
    "make_root",
    [
        pytest.param(lambda base: "/", id="filesystem-root"),
        pytest.param(lambda base: "relative/scratch", id="relative"),
        pytest.param(lambda base: f"{base}/scratch/../scratch", id="dotdot"),
        pytest.param(lambda base: f"{base}/link-root", id="root-is-symlink"),
        pytest.param(lambda base: f"{base}/link-parent/scratch", id="symlink-in-path"),
        pytest.param(lambda base: f"{base}/scratch/file.txt", id="not-a-directory"),
        pytest.param(lambda base: f"{base}/scratch/{{nope}}", id="unknown-placeholder"),
    ],
)
def test_refused_root_is_never_swept(make_root, root: Path, repo: Path, base: Path):
    _tree(root / "old-session")
    (root / "file.txt").write_text("x\n", encoding="utf-8")
    (base / "link-root").symlink_to(root)
    (base / "link-parent").symlink_to(base)

    reports, outcomes = _run([make_root(base)], repo, older_than=0)

    assert reports[0].status == "refused"
    assert outcomes == []
    assert (root / "old-session" / "sub" / "file.txt").is_file()


def test_nested_root_is_never_removed_but_its_entries_are_swept(root: Path, repo: Path):
    inner = root / "inner-root"
    _tree(inner / "old-session")
    _set_age(inner, OLD)

    reports, outcomes = _run([root, inner], repo, older_than=0)

    assert reports[0].entries[0].owner == sweep.UNCLASSIFIED
    assert inner.is_dir()
    assert not (inner / "old-session").exists()
    assert [os.path.basename(o.path) for o in outcomes] == ["old-session"]


def test_unreadable_path_inside_an_entry_keeps_the_entry(root: Path, repo: Path):
    if os.geteuid() == 0:
        pytest.skip("root reads through a 000 directory")
    entry = _tree(root / "old-session")
    locked = entry / "locked"
    locked.mkdir()
    _set_age(entry, OLD)
    locked.chmod(0)
    try:
        reports, outcomes = _run([root], repo, older_than=0)
    finally:
        locked.chmod(0o700)
    assert _owners(reports) == {"old-session": sweep.UNCLASSIFIED}
    assert outcomes == []
    assert entry.is_dir()


def test_entry_changed_after_the_report_is_rechecked_before_removal(root: Path, repo: Path):
    entry = _tree(root / "old-session")
    settings = _settings([root], repo)
    reports = sweep.survey(settings, root=repo, now=time.time())
    (entry / "sub" / "new.txt").write_text("written after the report\n", encoding="utf-8")

    outcomes = sweep.apply(reports, settings, older_than=0)

    assert [o.action for o in outcomes] == ["kept"]
    assert (entry / "sub" / "new.txt").is_file()


# --------------------------------------------------------------------------- #
# the removal primitive refuses on its own, whatever the report said
# --------------------------------------------------------------------------- #


def _identity(path: Path) -> tuple[int, int]:
    st = os.lstat(path)
    return (st.st_dev, st.st_ino)


def test_remove_entry_refuses_the_root_itself(root: Path):
    with pytest.raises(sweep.Refused):
        sweep.remove_entry(str(root), str(root), _identity(root))
    assert root.is_dir()


def test_remove_entry_refuses_a_symlink(root: Path, base: Path):
    outside = _tree(base / "outside")
    (root / "escape").symlink_to(outside)
    with pytest.raises(sweep.Refused):
        sweep.remove_entry(str(root / "escape"), str(root), _identity(root / "escape"))
    assert (outside / "sub" / "file.txt").is_file()


def test_remove_entry_refuses_a_path_outside_the_root(root: Path, base: Path):
    outside = _tree(base / "outside")
    with pytest.raises(sweep.Refused):
        sweep.remove_entry(str(outside), str(root), _identity(outside))
    assert outside.is_dir()


def test_remove_entry_refuses_a_grandchild(root: Path):
    entry = _tree(root / "old-session")
    with pytest.raises(sweep.Refused):
        sweep.remove_entry(str(entry / "sub"), str(root), _identity(entry / "sub"))
    assert (entry / "sub").is_dir()


def test_remove_entry_refuses_a_replaced_entry(root: Path):
    entry = _tree(root / "old-session")
    with pytest.raises(sweep.Refused):
        sweep.remove_entry(str(entry), str(root), (0, 0))
    assert entry.is_dir()


# --------------------------------------------------------------------------- #
# each sole guard discriminates: neutralised, the same fixture is removed
# --------------------------------------------------------------------------- #


def _root_inside_worktree(base: Path, repo: Path) -> tuple[list[Path], Path]:
    scratch = repo / "scratch"
    _tree(scratch / "entry")
    return [scratch], scratch / "entry"


def _linked_worktree_of_unconfigured_repo(base: Path, repo: Path) -> tuple[list[Path], Path]:
    other = base / "other-repo"
    other.mkdir()
    _git(other, "init", "-q")
    _git(other, "config", "user.email", "test@example.com")
    _git(other, "config", "user.name", "Test")
    _git(other, "commit", "-q", "--allow-empty", "-m", "seed")
    scratch = base / "scratch"
    scratch.mkdir()
    _git(other, "worktree", "add", "-q", "--detach", str(scratch / "entry"))
    _set_age(scratch / "entry", OLD)
    return [scratch], scratch / "entry"


def _main_repo_with_outside_worktree(base: Path, repo: Path) -> tuple[list[Path], Path]:
    scratch = base / "scratch"
    clone = scratch / "entry" / "clone"
    clone.mkdir(parents=True)
    _git(clone, "init", "-q")
    _git(clone, "config", "user.email", "test@example.com")
    _git(clone, "config", "user.name", "Test")
    _git(clone, "commit", "-q", "--allow-empty", "-m", "seed")
    _git(clone, "worktree", "add", "-q", "--detach", str(base / "outside-wt"))
    _set_age(scratch / "entry", OLD)
    return [scratch], scratch / "entry"


def _fresh_entry(base: Path, repo: Path) -> tuple[list[Path], Path]:
    scratch = base / "scratch"
    _tree(scratch / "entry", age=60)
    return [scratch], scratch / "entry"


def _entry_is_another_root(base: Path, repo: Path) -> tuple[list[Path], Path]:
    scratch = base / "scratch"
    inner = scratch / "entry"
    inner.mkdir(parents=True)
    _set_age(inner, OLD)
    return [scratch, inner], inner


@pytest.mark.parametrize(
    "build, guard",
    [
        pytest.param(_root_inside_worktree, "live_worktree_reason", id="registered-worktree"),
        pytest.param(
            _linked_worktree_of_unconfigured_repo, "_linked_gitdir_reason", id="linked-worktree"
        ),
        pytest.param(
            _main_repo_with_outside_worktree, "_main_repo_reason", id="outside-worktree"
        ),
        pytest.param(_fresh_entry, "grace_reason", id="grace-window"),
        pytest.param(_entry_is_another_root, "configured_root_reason", id="configured-root"),
    ],
)
@pytest.mark.parametrize("neutralised", [False, True])
def test_each_refusal_is_what_keeps_its_fixture(
    build, guard: str, neutralised: bool, base: Path, repo: Path, monkeypatch
):
    roots, entry = build(base, repo)
    if neutralised:
        monkeypatch.setattr(sweep, guard, lambda *a, **k: None)

    _run(roots, repo, older_than=0)

    assert entry.exists() is not neutralised


@pytest.mark.parametrize("content", [b"garbage\n", b" ", b"\n", b"\x00", b"\xff"])
def test_unparseable_git_file_keeps_the_entry(root: Path, repo: Path, content):
    entry = root / "entry"
    entry.mkdir()
    (entry / ".git").write_bytes(content)
    _set_age(entry, OLD)
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {"entry": sweep.LIVE}
    assert "unparseable .git file" in reports[0].entries[0].reason
    assert outcomes == []
    assert entry.is_dir()


@pytest.mark.parametrize("relative", [".git", "uv-cache/sdists-v9/.git"])
def test_empty_git_cache_marker_allows_stale_entry_removal(root: Path, repo: Path, relative):
    entry = _tree(root / "entry")
    marker = entry / relative
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    _set_age(entry, OLD)
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {"entry": sweep.STALE}
    assert [o.action for o in outcomes] == ["removed"]
    assert not entry.exists()


def test_worktree_registered_after_the_report_is_rechecked_before_removal(
    root: Path, repo: Path, monkeypatch
):
    entry = _tree(root / "entry")
    settings = _settings([root], repo)
    reports = sweep.survey(settings, root=repo, now=time.time())
    assert _owners(reports) == {"entry": sweep.STALE}
    monkeypatch.setattr(sweep, "registered_worktrees", lambda repos: [str(entry)])
    # The fake registration is not a repository, so its git dir cannot be read.
    monkeypatch.setattr(sweep, "repository_stores", lambda *a, **k: [])
    outcomes = sweep.apply(reports, settings, older_than=0)
    assert [(o.action, o.reason.startswith("now live-worktree")) for o in outcomes] == [("kept", True)]
    assert entry.is_dir()


def test_git_file_naming_an_impossible_path_keeps_the_entry_and_the_sweep_runs(root: Path, repo: Path):
    poisoned = root / "poisoned"
    poisoned.mkdir()
    (poisoned / ".git").write_bytes(b"gitdir: /tmp/a\x00b\n")
    _set_age(poisoned, OLD)
    stale = _tree(root / "stale")
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {"poisoned": sweep.LIVE, "stale": sweep.STALE}
    assert [(os.path.basename(o.path), o.action) for o in outcomes] == [("stale", "removed")]
    assert poisoned.is_dir() and not stale.exists()


def test_fifo_worktree_record_keeps_the_entry_without_blocking(root: Path, repo: Path, base: Path):
    records = root / "fifo" / ".git" / "worktrees" / "x"
    records.mkdir(parents=True)
    os.mkfifo(records / "gitdir")
    _set_age(root / "fifo", OLD)
    cfg = _config(base / "dev-model.yaml", roots=[str(root)], repos=[str(repo)])
    # In a child with a deadline: opening the FIFO would block forever, and a hung
    # test is a worse signal than a failed one.
    done = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--config", str(cfg), "--json"],
        capture_output=True, text=True, timeout=60, cwd=REPO_ROOT,
    )
    assert done.returncode == 0, done.stderr
    owners = {os.path.basename(e["path"]): e["owner"] for e in json.loads(done.stdout)["roots"][0]["entries"]}
    assert owners == {"fifo": sweep.LIVE}


def test_bare_repository_with_an_outside_worktree_is_kept(root: Path, repo: Path, base: Path):
    bare = root / "barerepo.git"
    _git(base, "clone", "-q", "--bare", str(repo), str(bare))
    _git(bare, "worktree", "add", "-q", "--detach", str(base / "outside-wt"))
    _set_age(bare, OLD)
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {"barerepo.git": sweep.LIVE}
    assert outcomes == []
    assert bare.is_dir()


def test_registration_of_a_worktree_path_holding_a_newline_is_read_whole(root: Path, repo: Path):
    odd = root / "we ird\nnl"
    _git(repo, "worktree", "add", "-q", "--detach", str(odd))
    assert str(odd) in sweep.registered_worktrees([repo])


def test_linked_worktree_whose_git_dir_cannot_be_statted_is_kept(base: Path, repo: Path):
    roots, entry = _linked_worktree_of_unconfigured_repo(base, repo)
    other = base / "other-repo"
    other.chmod(0)
    try:
        reports, outcomes = _run(roots, repo, older_than=0)
    finally:
        other.chmod(0o755)
    assert _owners(reports) == {"entry": sweep.LIVE}
    assert "cannot stat" in reports[0].entries[0].reason
    assert outcomes == []
    assert entry.is_dir()


def test_failed_worktree_reread_during_apply_keeps_the_entry(root: Path, repo: Path, monkeypatch):
    entry = _tree(root / "entry")
    settings = _settings([root], repo)
    reports = sweep.survey(settings, root=repo, now=time.time())
    assert _owners(reports) == {"entry": sweep.STALE}

    def fail(repos):
        raise sweep.ConfigError("git worktree list failed")

    monkeypatch.setattr(sweep, "registered_worktrees", fail)
    outcomes = sweep.apply(reports, settings, older_than=0)
    assert [o.action for o in outcomes] == ["kept"]
    assert entry.is_dir()


def test_entry_touched_after_the_report_is_rechecked_against_older_than(root: Path, repo: Path):
    entry = _tree(root / "entry", age=30 * DAY)
    settings = _settings([root], repo, grace=60)
    reports = sweep.survey(settings, root=repo, now=time.time())
    _set_age(entry, 2 * DAY)  # still past the grace window, now younger than --older-than
    outcomes = sweep.apply(reports, settings, older_than=7 * DAY)
    assert [o.action for o in outcomes] == ["kept"]
    assert entry.is_dir()


def test_relative_worktree_repo_resolves_against_the_repo_root(base: Path, repo: Path, root: Path):
    cfg = _config(base / "dev-model.yaml", roots=[str(root)], repos=["."])
    assert sweep.load_settings(cfg, root=repo).repos == [repo]


def test_a_refused_root_is_still_protected_as_an_entry_of_another(root: Path, repo: Path):
    inner = root / "file.txt"
    inner.write_text("x\n", encoding="utf-8")
    _set_age(inner, OLD)
    reports, outcomes = _run([root, inner], repo, older_than=0)
    assert [r.status for r in reports] == ["ok", "refused"]
    assert _owners(reports) == {"file.txt": sweep.UNCLASSIFIED}
    assert outcomes == []
    assert inner.exists()


def test_an_entry_holding_a_deeper_configured_root_is_kept(root: Path, repo: Path):
    deeper = root / "a" / "b"
    deeper.mkdir(parents=True)
    _set_age(root / "a", OLD)
    reports, outcomes = _run([root, deeper], repo, older_than=0)
    first = next(r for r in reports if r.root == str(root))
    assert {os.path.basename(e.path): e.owner for e in first.entries} == {"a": sweep.UNCLASSIFIED}
    assert deeper.is_dir()


def test_entry_replaced_after_the_report_is_kept(root: Path, repo: Path):
    entry = _tree(root / "entry")
    settings = _settings([root], repo)
    reports = sweep.survey(settings, root=repo, now=time.time())
    assert _owners(reports) == {"entry": sweep.STALE}
    holder = root.parent / "holder"
    entry.rename(holder)  # keeps the old inode alive, so the new one cannot reuse it
    _tree(root / "entry")
    outcomes = sweep.apply(reports, settings, older_than=0)
    assert [(o.action, o.reason) for o in outcomes] == [("kept", "replaced since it was classified")]
    assert (root / "entry").is_dir()


@pytest.mark.parametrize("raw", ["/tmp/{uid.real}", "/tmp/{repo_slug!r}", "/tmp/{uid:>9}", "/tmp/{home}"])
def test_placeholders_other_than_the_two_plain_ones_are_refused(raw: str, base: Path):
    with pytest.raises(ValueError):
        sweep.expand_root(raw, root=base)


def test_cli_failed_removal_exits_one(root: Path, repo: Path, base: Path, monkeypatch, capsys):
    _tree(root / "old-session")
    cfg = _config(base / "dev-model.yaml", roots=[str(root)], repos=[str(repo)])

    def fail(entry: str, root_path: str, identity) -> None:
        raise OSError(13, "Permission denied", entry)

    monkeypatch.setattr(sweep, "remove_entry", fail)
    assert sweep.main(["--config", str(cfg), "--apply", "--older-than", "1d"]) == 1
    assert "failed" in capsys.readouterr().out


def test_empty_worktree_repos_is_a_config_error(root: Path, base: Path, capsys):
    cfg = base / "dev-model.yaml"
    cfg.write_text(
        f'scratch:\n  roots:\n    - "{root}"\n  grace_window: 1h\n  worktree_repos: []\n',
        encoding="utf-8",
    )
    assert sweep.main(["--config", str(cfg)]) == 2
    assert "worktree_repos is empty" in capsys.readouterr().err


def test_grace_reason_never_prints_a_negative_age():
    assert "-" not in sweep.grace_reason(-5000.0, 3600)


# --------------------------------------------------------------------------- #
# CLI and config
# --------------------------------------------------------------------------- #


def _config(
    path: Path, *, roots: list[str], repos: list[str], grace: str = "1h", omit: str = ""
) -> Path:
    lines = ["scratch:"]
    if omit != "roots":
        lines += ["  roots:", *[f'    - "{r}"' for r in roots]]
    if omit != "grace_window":
        lines += [f"  grace_window: {grace}"]
    if omit != "worktree_repos":
        lines += ["  worktree_repos:", *[f'    - "{r}"' for r in repos]]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_cli_report_then_apply(root: Path, repo: Path, base: Path, capsys):
    _tree(root / "old-session")
    _tree(root / "fresh-session", age=60)
    cfg = _config(base / "dev-model.yaml", roots=[str(root)], repos=[str(repo)])

    assert sweep.main(["--config", str(cfg), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    owners = {os.path.basename(e["path"]): e["owner"] for e in payload["roots"][0]["entries"]}
    assert owners == {"old-session": "stale", "fresh-session": "in-grace"}
    assert "outcomes" not in payload
    assert (root / "old-session").is_dir()

    assert sweep.main(["--config", str(cfg), "--apply", "--older-than", "7d"]) == 0
    out = capsys.readouterr().out
    assert f"removed {root / 'old-session'}" in out
    assert sorted(p.name for p in root.iterdir()) == ["fresh-session"]


def test_cli_refused_root_exits_one(base: Path, repo: Path, capsys):
    cfg = _config(base / "dev-model.yaml", roots=["/"], repos=[str(repo)])
    assert sweep.main(["--config", str(cfg), "--apply", "--older-than", "1d"]) == 1
    assert "the filesystem root" in capsys.readouterr().out


def test_cli_unreadable_worktree_registrations_refuse_everything(root: Path, base: Path, capsys):
    _tree(root / "old-session")
    cfg = _config(base / "dev-model.yaml", roots=[str(root)], repos=[str(base / "not-a-repo")])
    (base / "not-a-repo").mkdir()
    assert sweep.main(["--config", str(cfg), "--apply", "--older-than", "1d"]) == 2
    assert "git worktree list failed" in capsys.readouterr().err
    assert (root / "old-session").is_dir()


# --------------------------------------------------------------------------- #
# Git through the shared runner: a hung, failing or missing git, and GIT_*
# --------------------------------------------------------------------------- #


def _fake_git(base: Path, monkeypatch, body: str) -> None:
    """Put a `git` whose whole behaviour is ``body`` first on PATH."""
    bin_dir = base / "fake-bin"
    bin_dir.mkdir()
    script = bin_dir / "git"
    script.write_text("#!/bin/sh\n" + body + "\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


def _no_git(base: Path, monkeypatch) -> None:
    empty = base / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))


def _bare_git_dir(base: Path) -> str:
    """A git dir whose own config is a regular file, so _is_bare asks Git about it."""
    git_dir = base / "fixture.git"
    git_dir.mkdir()
    (git_dir / "config").write_text("[core]\n\tbare = true\n", encoding="utf-8")
    return str(git_dir)


def test_each_git_call_is_killed_after_the_timeout_and_fails_closed(base: Path, monkeypatch):
    """A real hung git: the two reads refuse, naming the timeout; _is_bare keeps."""
    worktree = base / "wt"
    worktree.mkdir()
    git_dir = _bare_git_dir(base)
    _fake_git(base, monkeypatch, "exec sleep 30")
    monkeypatch.setattr(sweep, "GIT_TIMEOUT", 1)
    started = time.monotonic()
    with pytest.raises(sweep.ConfigError, match=r"^git -C .* worktree list --porcelain -z timed out after 1s$"):
        sweep.registered_worktrees([base])
    with pytest.raises(sweep.ConfigError, match=r"^git -C .* rev-parse .* timed out after 1s$"):
        sweep.repository_stores([str(worktree)])
    assert sweep._is_bare(git_dir) is False
    # Three calls, each killed at 1s; without the timeout each would sleep 30s.
    assert time.monotonic() - started < 20


def test_is_bare_reads_the_answer_from_git_when_git_answers(base: Path, monkeypatch):
    """Twin of the hung and missing cases: the same fixture reads bare when Git says so."""
    git_dir = _bare_git_dir(base)
    _fake_git(base, monkeypatch, "echo true")
    assert sweep._is_bare(git_dir) is True


def test_is_bare_answers_false_when_git_reports_the_key_unset(base: Path):
    """A real `git config --get` exits 1 for an unset core.bare: that CommandFailed keeps the git dir."""
    git_dir = base / "unset.git"
    git_dir.mkdir()
    (git_dir / "config").write_text("[core]\n\trepositoryformatversion = 0\n", encoding="utf-8")
    assert sweep._is_bare(str(git_dir)) is False


def test_a_git_that_cannot_start_keeps_the_former_messages(base: Path, monkeypatch):
    worktree = base / "wt"
    worktree.mkdir()
    git_dir = _bare_git_dir(base)
    _no_git(base, monkeypatch)
    missing = "[Errno 2] No such file or directory: 'git'"
    with pytest.raises(sweep.ConfigError) as listed:
        sweep.registered_worktrees([base])
    assert str(listed.value) == f"cannot run git for {base}: {missing}"
    with pytest.raises(sweep.ConfigError) as common:
        sweep.repository_stores([str(worktree)])
    assert str(common.value) == f"cannot run git for {worktree}: {missing}"
    assert sweep._is_bare(git_dir) is False


def test_failing_git_keeps_its_messages_and_a_misanswer_reports_0(base: Path, monkeypatch):
    """A Git that exits non-zero gets the same messages as before the runner.

    One message changed: a Git that exits 0 but prints no absolute path for
    --git-common-dir now reports 0, even with stderr present, because the runner
    returns no stderr on success. The base quoted that stderr.
    """
    worktree = base / "wt"
    worktree.mkdir()
    hint = (" (if its directory or .git was deleted, `git worktree prune` clears the"
            " registration; if its .git names a moved git dir, `git worktree repair`)")
    _fake_git(base, monkeypatch, "echo 'fatal: broken' >&2; exit 128")
    with pytest.raises(sweep.ConfigError) as listed:
        sweep.registered_worktrees([base])
    assert str(listed.value) == f"git worktree list failed for {base}: fatal: broken"
    with pytest.raises(sweep.ConfigError) as common:
        sweep.repository_stores([str(worktree)])
    assert str(common.value) == f"cannot read the git dir of {worktree}: fatal: broken{hint}"
    (base / "fake-bin" / "git").write_text("#!/bin/sh\necho 'warning: noisy' >&2\necho relative/path\n")
    with pytest.raises(sweep.ConfigError) as relative:
        sweep.repository_stores([str(worktree)])
    assert str(relative.value) == f"cannot read the git dir of {worktree}: 0{hint}"


@pytest.mark.parametrize("caller", ["repository_stores", "_is_bare"])
def test_each_git_caller_runs_without_inherited_git_environment(base: Path, monkeypatch, caller):
    """Every _git call site drops GIT_*: one that bypasses _git returns the leaked answer."""
    worktree = base / "wt"
    worktree.mkdir()
    git_dir = _bare_git_dir(base)
    clean, leaked = base / "clean.git", base / "leaked.git"
    # With any GIT_* inherited the fake answers as a leaked GIT_DIR would: another
    # repository's git dir, and "not bare".
    _fake_git(base, monkeypatch,
              f"if env | grep -q '^GIT_'; then printf '%s\\n' '{leaked}' false; "
              f"else printf '%s\\n' '{clean}' true; fi | "
              "if [ \"$1\" = config ]; then tail -n 1; else head -n 1; fi")
    monkeypatch.setenv("GIT_DIR", str(base / "elsewhere.git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(base / "elsewhere"))
    if caller == "repository_stores":
        assert sweep.repository_stores([str(worktree)]) == [os.path.realpath(clean)]
    else:
        assert sweep._is_bare(git_dir) is True


def test_git_runs_without_inherited_git_environment(base: Path, monkeypatch):
    """_git drops every GIT_* variable and passes the rest through; registered_worktrees uses it.

    repository_stores and _is_bare call the same _git, so this checks the helper and
    one of its callers, not each call site separately.
    """
    _fake_git(base, monkeypatch,
              "env | grep '^GIT_' || true; printf 'kept:%s\\n' \"${NOT_GIT_KEPT:-unset}\"; printf 'args:%s\\n' \"$*\"")
    monkeypatch.setenv("GIT_DIR", str(base / "elsewhere.git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(base / "elsewhere"))
    monkeypatch.setenv("NOT_GIT_KEPT", "1")
    assert sweep._git("-C", str(base), "rev-parse", "HEAD") == f"kept:1\nargs:-C {base} rev-parse HEAD\n"
    # A leaked GIT_DIR would print first, and the worktree list would not parse to it.
    (base / "fake-bin" / "git").write_text(
        "#!/bin/sh\nenv | grep -q '^GIT_' && printf 'worktree /leaked\\0'\nprintf 'worktree %s\\0' \"$2\"\n"
    )
    assert sweep.registered_worktrees([base]) == [os.path.realpath(base)]


def test_cli_hung_git_exits_two_and_removes_nothing(root: Path, repo: Path, base: Path, monkeypatch, capsys):
    """The kill path at the CLI: a hung git ends the run with exit 2, nothing removed."""
    _tree(root / "old-session")
    cfg = _config(base / "dev-model.yaml", roots=[str(root)], repos=[str(repo)])
    _fake_git(base, monkeypatch, "exec sleep 30")
    monkeypatch.setattr(sweep, "GIT_TIMEOUT", 1)
    started = time.monotonic()
    assert sweep.main(["--config", str(cfg), "--apply", "--older-than", "1d"]) == 2
    assert time.monotonic() - started < 15
    assert "timed out after 1s" in capsys.readouterr().err
    assert (root / "old-session").is_dir()


@pytest.mark.parametrize(
    "argv",
    [["--apply"], ["--older-than", "7d"], ["--apply", "--older-than", "7"]],
    ids=["apply-without-age", "age-without-apply", "unitless-age"],
)
def test_cli_usage_errors_exit_two(argv: list[str], root: Path, repo: Path, base: Path):
    _tree(root / "old-session")
    cfg = _config(base / "dev-model.yaml", roots=[str(root)], repos=[str(repo)])
    try:
        code = sweep.main(["--config", str(cfg), *argv])
    except SystemExit as exc:
        code = exc.code
    assert code == 2
    assert (root / "old-session").is_dir()


@pytest.mark.parametrize("missing", ["roots", "grace_window", "worktree_repos"])
def test_missing_config_key_exits_two(missing: str, root: Path, repo: Path, base: Path, capsys):
    _tree(root / "old-session")
    cfg = _config(base / "dev-model.yaml", roots=[str(root)], repos=[str(repo)], omit=missing)
    assert sweep.main(["--config", str(cfg), "--apply", "--older-than", "1d"]) == 2
    assert f"scratch.{missing}" in capsys.readouterr().err
    assert (root / "old-session").is_dir()


def test_placeholders_expand_to_uid_and_repo_slug(base: Path):
    expanded = sweep.expand_root("/private/tmp/claude-{uid}/{repo_slug}", root=Path("/a/b.c"))
    assert expanded == f"/private/tmp/claude-{os.getuid()}/-a-b-c"


def test_shipped_config_declares_the_scratch_block():
    require_kit_source()
    settings = sweep.load_settings(REPO_ROOT / "config" / "dev-model.yaml")
    assert settings.roots, "scratch.roots is empty"
    assert settings.grace_seconds > 0
    assert settings.repos


# --------------------------------------------------------------------------- #
# roots over a home or a worktree repo; inherited GIT_* variables
# --------------------------------------------------------------------------- #


def _home_under_root(base: Path, repo: Path, monkeypatch, source: str) -> Path:
    parent = base / "parent"
    home = parent / "home"
    home.mkdir(parents=True)
    if source == "env":
        monkeypatch.setenv("HOME", str(home))
    else:
        monkeypatch.delenv("HOME", raising=False)
        monkeypatch.setattr(
            sweep.pwd, "getpwuid", lambda uid: type("pw", (), {"pw_dir": str(home)})()
        )
    return parent


@pytest.mark.parametrize("neutralised", [False, True], ids=["guarded", "neutralised"])
@pytest.mark.parametrize(
    "make_root",
    [
        pytest.param(lambda base, repo, mp: _home_under_root(base, repo, mp, "env"), id="holds-HOME"),
        pytest.param(lambda base, repo, mp: _home_under_root(base, repo, mp, "pwd"), id="holds-pw-home"),
        pytest.param(lambda base, repo, mp: base, id="holds-worktree-repo"),
    ],
)
def test_root_holding_a_home_or_worktree_repo_is_refused(
    make_root, neutralised: bool, base: Path, repo: Path, monkeypatch
):
    parent = make_root(base, repo, monkeypatch)
    sibling = _tree(parent / "sibling-repo")
    if neutralised:
        monkeypatch.setattr(sweep, "guarded_paths", lambda repos: [])

    reports, _ = _run([parent], repo, older_than=0)

    assert (reports[0].status == "refused") is not neutralised
    assert sibling.exists() is not neutralised


def test_root_equal_to_the_worktree_repo_is_refused(repo: Path):
    reports, outcomes = _run([repo], repo, older_than=0)
    assert reports[0].status == "refused"
    assert "worktree repository" in reports[0].reason
    assert outcomes == []


def test_registrations_ignore_an_inherited_git_dir(base: Path, repo: Path, monkeypatch):
    other = base / "other"
    other.mkdir()
    _git(other, "init", "-q")
    _git(other, "-c", "user.email=t@e", "-c", "user.name=T", "commit", "-q", "--allow-empty", "-m", "s")
    _git(other, "worktree", "add", "-q", str(base / "other-wt"))
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))

    found = sweep.registered_worktrees([repo])

    assert found == [str(repo)]


# --------------------------------------------------------------------------- #
# git dirs a repository outside the entry may depend on
# --------------------------------------------------------------------------- #


def _seeded(path: Path, *extra: str) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", *extra)
    _git(path, "-c", "user.email=t@e", "-c", "user.name=T", "commit", "-q", "--allow-empty", "-m", "s")
    return path


def test_separate_git_dir_target_inside_an_entry_is_kept(root: Path, repo: Path, base: Path):
    (root / "entry").mkdir()
    _seeded(base / "outside-main", f"--separate-git-dir={root / 'entry' / 'gd'}")
    _set_age(root / "entry", OLD)
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {"entry": sweep.LIVE}
    assert "--separate-git-dir" in reports[0].entries[0].reason
    assert outcomes == []
    assert (root / "entry" / "gd" / "HEAD").is_file()


def test_entry_that_is_a_bare_repository_is_kept(root: Path, repo: Path, base: Path):
    _git(base, "clone", "-q", "--bare", str(repo), str(root / "bare.git"))
    _set_age(root / "bare.git", OLD)
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {"bare.git": sweep.LIVE}
    assert outcomes == []


def test_ordinary_clone_with_submodule_git_dirs_is_still_removed(root: Path, repo: Path, base: Path):
    clone = root / "entry" / "clone"
    _git(base, "clone", "-q", str(repo), str(clone))
    sub = clone / ".git" / "modules" / "sub"
    (sub / "objects").mkdir(parents=True)
    (sub / "refs").mkdir()
    (sub / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    _set_age(root / "entry", OLD)
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {"entry": sweep.STALE}
    assert [o.action for o in outcomes] == ["removed"]


def test_configured_repo_borrowing_objects_from_an_entry_keeps_it(root: Path, repo: Path, base: Path):
    src = _seeded(root / "entry" / "src")
    (repo / ".git" / "objects" / "info" / "alternates").write_text(
        f"{src / '.git' / 'objects'}\n", encoding="utf-8"
    )
    _set_age(root / "entry", OLD)
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {"entry": sweep.LIVE}
    assert "object store" in reports[0].entries[0].reason
    assert outcomes == []
    assert src.is_dir()


@pytest.mark.parametrize("relative", [False, True], ids=["absolute", "relative"])
@pytest.mark.parametrize("borrow_after_survey", [False, True], ids=["survey", "apply-recheck"])
@pytest.mark.parametrize(
    "store_name",
    [
        " objects",
        "objects ",
        " objects ",
        "\tobjects\t",
        "objects\r",
        "objects\v",
        "objects\f",
        "objects\u0085",
        "objects\u2028",
        "objects\u2029",
    ],
    ids=["leading-space", "trailing-space", "both-spaces", "tabs", "CR", "VT", "FF", "NEL", "LS", "PS"],
)
def test_borrowed_store_path_whitespace_survives_survey_and_apply(
    root: Path, repo: Path, relative: bool, borrow_after_survey: bool, store_name: str
):
    objects = repo / ".git" / "objects"
    store = root / store_name
    # The seed exists only in scratch: an intact primary store would hide loss.
    objects.rename(store)
    (objects / "info").mkdir(parents=True)
    if relative:
        # This makes the alternate line itself start with meaningful whitespace.
        (objects / " link").symlink_to(root, target_is_directory=True)
        alternate = os.path.join(" link", store_name)
    else:
        alternate = str(store)
    alternates = objects / "info" / "alternates"
    _set_age(store, OLD)
    disposable = _tree(root / "disposable")
    settings = _settings([root], repo, grace=0)

    if not borrow_after_survey:
        alternates.write_bytes(os.fsencode(alternate) + b"\n")
        _git(repo, "cat-file", "-e", "HEAD^{commit}")
    reports = sweep.survey(settings, root=repo, now=time.time())
    assert _owners(reports) == {
        store_name: sweep.STALE if borrow_after_survey else sweep.LIVE,
        "disposable": sweep.STALE,
    }
    if borrow_after_survey:
        alternates.write_bytes(os.fsencode(alternate) + b"\n")
        _git(repo, "cat-file", "-e", "HEAD^{commit}")

    outcomes = sweep.apply(reports, settings, older_than=0)

    assert not disposable.exists()
    assert [o.path for o in outcomes if o.action == "removed"] == [str(disposable)]
    assert store.is_dir()
    _git(repo, "cat-file", "-e", "HEAD^{commit}")


def test_alternates_are_followed_through_a_chain_and_relative_paths(root: Path, repo: Path, base: Path):
    middle = _seeded(base / "middle")
    src = _seeded(root / "entry" / "src")
    (repo / ".git" / "objects" / "info" / "alternates").write_text(
        f"# a comment\n\n{middle / '.git' / 'objects'}\n", encoding="utf-8"
    )
    relative = os.path.relpath(src / ".git" / "objects", middle / ".git" / "objects")
    (middle / ".git" / "objects" / "info" / "alternates").write_text(f"{relative}\n", encoding="utf-8")
    _set_age(root / "entry", OLD)
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {"entry": sweep.LIVE}
    assert outcomes == []


def test_configured_repo_whose_git_dir_sits_in_an_entry_keeps_it(root: Path, repo: Path, base: Path):
    # Named `.git`, so only the configured repository's own git dir protects it.
    gitdir = root / "entry" / "x" / ".git"
    gitdir.parent.mkdir(parents=True)
    other = _seeded(base / "other-main", f"--separate-git-dir={gitdir}")
    _set_age(root / "entry", OLD)
    settings = sweep.Settings(roots=[str(root)], grace_seconds=GRACE, repos=[repo, other])
    reports = sweep.survey(settings, root=repo, now=time.time())
    assert _owners(reports) == {"entry": sweep.LIVE}
    assert sweep.apply(reports, settings, older_than=0) == []
    assert (gitdir / "HEAD").is_file()


def test_quoted_alternates_path_refuses_the_survey(root: Path, repo: Path):
    (repo / ".git" / "objects" / "info" / "alternates").write_text('"/q\\tuoted"\n', encoding="utf-8")
    with pytest.raises(sweep.ConfigError, match="quoted"):
        _run([root], repo, older_than=None)


def test_unquoted_alternate_path_preserves_non_utf8_bytes(repo: Path):
    objects = repo / ".git" / "objects"
    raw_path = os.fsencode(objects) + b"/borrowed-\xff"
    (objects / "info" / "alternates").write_bytes(raw_path + b"\n")

    assert [os.fsencode(path) for path in sweep._alternates(str(objects))] == [raw_path]


def test_failed_store_reread_during_apply_keeps_the_entry(root: Path, repo: Path, monkeypatch):
    entry = _tree(root / "entry")
    settings = _settings([root], repo)
    reports = sweep.survey(settings, root=repo, now=time.time())
    assert _owners(reports) == {"entry": sweep.STALE}

    def fail(worktrees):
        raise sweep.ConfigError("boom")

    monkeypatch.setattr(sweep, "repository_stores", fail)
    outcomes = sweep.apply(reports, settings, older_than=0)
    assert [(o.action, o.reason) for o in outcomes] == [("kept", "boom")]
    assert entry.is_dir()


def test_store_read_names_a_configured_repos_separated_git_dir(base: Path):
    gitdir = base / "elsewhere" / "gd"
    gitdir.parent.mkdir()
    other = _seeded(base / "other-main", f"--separate-git-dir={gitdir}")
    assert str(gitdir) in sweep.repository_stores([str(other)])



def test_objects_borrowed_after_the_report_are_rechecked_before_removal(root: Path, repo: Path):
    src = _seeded(root / "entry" / "src")
    _set_age(root / "entry", OLD)
    settings = _settings([root], repo)
    reports = sweep.survey(settings, root=repo, now=time.time())
    assert _owners(reports) == {"entry": sweep.STALE}
    (repo / ".git" / "objects" / "info" / "alternates").write_text(
        f"{src / '.git' / 'objects'}\n", encoding="utf-8"
    )
    outcomes = sweep.apply(reports, settings, older_than=0)
    assert [(o.action, o.reason.startswith("now live-worktree")) for o in outcomes] == [("kept", True)]
    assert src.is_dir()


def test_a_prunable_worktree_registration_does_not_wedge_the_sweep(root: Path, repo: Path):
    _git(repo, "worktree", "add", "-q", "--detach", str(root / "lens1"))
    (root / "lens1" / ".git").unlink()
    (root / "lens1").rmdir()  # deleted without `git worktree prune`
    junk = _tree(root / "junk")
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {"junk": sweep.STALE}
    assert [o.action for o in outcomes] == ["removed"]
    assert not junk.exists()


def test_the_kept_reason_names_the_git_dir_that_kept_it(root: Path, repo: Path, base: Path):
    # A separated git dir whose main work tree is outside; a bare fixture no
    # longer keeps its entry (#1185).
    (root / "entry" / "fixture").mkdir(parents=True)
    _seeded(base / "outside-main", f"--separate-git-dir={root / 'entry' / 'fixture' / 'gd'}")
    _set_age(root / "entry", OLD)
    reports, _ = _run([root], repo, older_than=None)
    assert str(root / "entry" / "fixture" / "gd") in reports[0].entries[0].reason


def test_an_extracted_copy_with_old_mtimes_is_judged_by_its_ctime(root: Path, repo: Path, base: Path):
    src = _tree(base / "src")
    subprocess.run(["cp", "-Rp", str(src), str(root / "copy")], check=True)
    assert (root / "copy" / "sub" / "file.txt").stat().st_mtime < time.time() - OLD + DAY
    reports, outcomes = _run([root], repo, older_than=7 * DAY)
    assert _owners(reports) == {"copy": sweep.GRACE}
    assert outcomes == []
    assert (root / "copy").is_dir()


def test_a_worktree_registration_whose_git_file_is_gone_refuses_the_survey(root: Path, repo: Path):
    _git(repo, "worktree", "add", "-q", "--detach", str(root / "lens1"))
    (root / "lens1" / ".git").unlink()  # the directory stays; git calls it prunable
    _tree(root / "junk")
    with pytest.raises(sweep.ConfigError, match="git worktree prune"):
        _run([root], repo, older_than=0)


def test_a_bare_configured_repos_borrowed_object_store_is_kept(root: Path, repo: Path, base: Path):
    bare = base / "configured.git"
    _git(base, "clone", "-q", "--bare", str(repo), str(bare))
    store = _seeded(root / "objstore") / ".git" / "objects"
    (bare / "objects" / "info" / "alternates").write_text(f"{store}\n", encoding="utf-8")
    _set_age(root / "objstore", OLD)
    settings = sweep.Settings(roots=[str(root)], grace_seconds=GRACE, repos=[repo, bare])
    reports = sweep.survey(settings, root=repo, now=time.time())
    assert _owners(reports) == {"objstore": sweep.LIVE}
    assert sweep.apply(reports, settings, older_than=0) == []
    assert store.is_dir()


def test_a_file_entry_restored_with_an_old_mtime_is_judged_by_its_ctime(root: Path, repo: Path, base: Path):
    old = base / "old.txt"
    old.write_text("x\n", encoding="utf-8")
    _set_age(old, OLD)
    subprocess.run(["cp", "-p", str(old), str(root / "restored.txt")], check=True)
    reports, outcomes = _run([root], repo, older_than=7 * DAY)
    assert _owners(reports) == {"restored.txt": sweep.GRACE}
    assert outcomes == []


def test_a_copy_into_an_existing_subdirectory_is_judged_by_its_ctime(root: Path, repo: Path, base: Path):
    # The entry's own timestamps are older than the grace window; only the
    # copied children's ctimes are fresh.
    deep = root / "entry" / "deep"
    deep.mkdir(parents=True)
    time.sleep(2.5)
    src = _tree(base / "src")
    subprocess.run(["cp", "-Rp", str(src), str(deep / "copy")], check=True)
    stamp = time.time() - OLD
    os.utime(deep, (stamp, stamp))
    reports, outcomes = _run([root], repo, older_than=0, grace=2)
    assert _owners(reports) == {"entry": sweep.GRACE}
    assert outcomes == []


def test_a_moved_worktree_git_dir_names_git_worktree_repair(root: Path, repo: Path, base: Path, monkeypatch):
    wt = base / "wt"
    _git(repo, "worktree", "add", "-q", "--detach", str(wt))
    (wt / ".git").write_text("gitdir: /nonexistent/elsewhere\n", encoding="utf-8")
    with pytest.raises(sweep.ConfigError, match="git worktree repair"):
        sweep.repository_stores([str(wt)])


# --------------------------------------------------------------------------- #
# containment by filesystem identity, not by path string (#1000)
# --------------------------------------------------------------------------- #


def _string_only_holds(outer: str, inner: str) -> bool:
    return outer == inner or inner.startswith(outer + os.sep)


def _require_case_insensitive(base: Path) -> None:
    (base / "CaseProbe").mkdir()
    if not (base / "caseprobe").exists():
        pytest.skip("the filesystem under tmp_path is case-sensitive; no case-variant spelling exists")


@pytest.mark.parametrize("neutralised", [False, True], ids=["identity", "string-only"])
def test_case_variant_root_holding_a_worktree_repo_is_refused(
    neutralised: bool, base: Path, monkeypatch
):
    _require_case_insensitive(base)
    repo = _seeded(base / "Box" / "Repo")
    _set_age(base / "Box", OLD)
    if neutralised:
        monkeypatch.setattr(sweep, "_holds", _string_only_holds)
    settings = sweep.Settings(roots=[str(base / "box")], grace_seconds=0, repos=[repo])

    reports = sweep.survey(settings, root=repo, now=time.time())
    sweep.apply(reports, settings, older_than=0)

    assert (reports[0].status == "refused") is not neutralised
    assert (repo / ".git").is_dir() is not neutralised


@pytest.mark.parametrize("reason", ["live_worktree_reason", "repository_store_reason"])
def test_case_variant_entry_overlapping_a_registration_is_kept(reason: str, base: Path):
    _require_case_insensitive(base)
    (base / "Box" / "wt" / "deep").mkdir(parents=True)
    held = [str(base / "Box" / "wt")]
    check = getattr(sweep, reason)
    assert check(str(base / "box" / "wt"), held) is not None  # the same directory
    assert check(str(base / "box"), held) is not None  # the entry holds it
    assert check(str(base / "box" / "wt" / "deep"), held) is not None  # it holds the entry


def _aliased(base: Path) -> tuple[Path, Path]:
    """A real directory and a symlink spelling of it: two strings, one inode, on any
    filesystem. Guarded paths and registrations are realpaths, so the engine never
    meets this spelling itself; it stands in for a case variant on Linux CI."""
    real = base / "real"
    (real / "inner" / "deep").mkdir(parents=True)
    (base / "alias").symlink_to(real)
    return real, base / "alias"


def test_root_holding_an_aliased_guarded_path_is_refused(base: Path):
    real, alias = _aliased(base)
    assert sweep.validate_root(str(real), [str(alias / "inner")])[0] == "refused"
    assert sweep.validate_root(str(real), [str(alias)])[0] == "refused"
    assert sweep.validate_root(str(real / "inner" / "deep"), [str(alias / "inner")]) == ("ok", None)


@pytest.mark.parametrize("reason", ["live_worktree_reason", "repository_store_reason"])
def test_entry_overlapping_an_aliased_registration_is_kept(reason: str, base: Path):
    real, alias = _aliased(base)
    check = getattr(sweep, reason)
    assert check(str(real / "inner"), [str(alias / "inner")]) is not None
    assert check(str(real), [str(alias / "inner")]) is not None
    assert check(str(real / "inner" / "deep"), [str(alias / "inner")]) is not None
    (base / "elsewhere").mkdir()
    assert check(str(real / "inner"), [str(base / "elsewhere")]) is None


def test_entry_that_is_an_aliased_configured_root_is_kept(base: Path):
    real, alias = _aliased(base)
    assert sweep.configured_root_reason(str(real / "inner"), [str(alias / "inner")]) is not None
    assert sweep.configured_root_reason(str(real), [str(alias / "inner" / "deep")]) is not None
    # One direction only: an entry inside another root is not kept for it.
    assert sweep.configured_root_reason(str(real / "inner" / "deep"), [str(alias / "inner")]) is None


def test_identity_compares_the_device_as_well_as_the_inode(base: Path, monkeypatch):
    """Two paths sharing an inode number on different devices are different paths."""
    outer, inner = base / "outer", base / "inner"
    outer.mkdir()
    inner.mkdir()
    real_stat = os.stat
    outer_st = real_stat(outer)

    def stat(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        if os.fspath(path) == str(inner):
            fields = list(st)
            fields[1], fields[2] = outer_st.st_ino, outer_st.st_dev + 1
            return os.stat_result(fields)
        return st

    monkeypatch.setattr(sweep.os, "stat", stat)
    assert sweep._holds(str(outer), str(inner)) is False


def test_a_missing_guarded_path_does_not_refuse_the_root(root: Path, base: Path):
    assert sweep.validate_root(str(root), [str(base / "gone" / "home")]) == ("ok", None)


@pytest.mark.parametrize(
    "check",
    [
        pytest.param(lambda path, held: sweep.validate_root(path, held)[0] == "refused", id="validate_root"),
        pytest.param(lambda path, held: sweep.live_worktree_reason(path, held) is not None, id="live_worktree_reason"),
        pytest.param(
            lambda path, held: sweep.repository_store_reason(path, held) is not None, id="repository_store_reason"
        ),
        pytest.param(
            lambda path, held: sweep.configured_root_reason(path, held) is not None, id="configured_root_reason"
        ),
    ],
)
def test_a_path_under_a_regular_file_fails_closed(check, root: Path, base: Path):
    """``NotADirectoryError`` is not "missing": a guarded path or store under a file
    (a bad ``alternates`` line, say) is unknown, so the root is refused or the entry kept."""
    blocker = base / "blocker"
    blocker.write_text("")
    assert check(str(root), [str(blocker / "repo")])


@pytest.mark.parametrize(
    "check",
    [
        pytest.param(lambda path, held: sweep.validate_root(path, held)[0] == "refused", id="validate_root"),
        pytest.param(lambda path, held: sweep.live_worktree_reason(path, held) is not None, id="live_worktree_reason"),
        pytest.param(
            lambda path, held: sweep.repository_store_reason(path, held) is not None, id="repository_store_reason"
        ),
        pytest.param(
            lambda path, held: sweep.configured_root_reason(path, held) is not None, id="configured_root_reason"
        ),
    ],
)
def test_a_path_that_cannot_be_statted_fails_closed(check, root: Path, base: Path):
    if os.geteuid() == 0:
        pytest.skip("root stats through a 000 directory")
    locked = base / "locked"
    (locked / "repo").mkdir(parents=True)
    locked.chmod(0)
    try:
        assert check(str(root), [str(locked / "repo")])
    finally:
        locked.chmod(0o700)


# Review rounds exempt only caller-owned, finished scratch from the age gate.
ROUND_HEAD = "a" * 40


def _round(root, repo):
    settings = _settings([root], repo)
    receipt = sweep.create_review_round(str(root), ROUND_HEAD, settings, repo)
    return settings, receipt, Path(receipt["path"])


def test_finished_round_reclaims_fresh_clones_but_not_another_round(root, repo):
    settings, receipt, path = _round(root, repo)
    _, other, sibling = _round(root, repo)
    _git(repo, "clone", "--no-hardlinks", str(repo), str(path / "lens"))
    (path / "cache").write_text("disposable")
    assert _owners(sweep.survey(settings, root=repo, now=time.time()))[path.name] == sweep.GRACE
    assert sweep.finish_review_round(receipt, settings, repo).action == "eligible"
    assert path.exists()
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "removed"
    assert not path.exists()
    assert sibling.exists()
    sweep.validate_review_round(other, settings, repo)


FUTURE = int(time.time()) + 3650 * DAY


def _future_dated(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("fixture\n", encoding="utf-8")
    os.utime(path, (FUTURE, FUTURE))
    return path


@pytest.mark.parametrize("where", ["file", "directory", "round"])
def test_finished_round_reclaims_a_future_mtime_with_a_real_ctime(root, repo, where):
    settings, receipt, path = _round(root, repo)
    dated = _future_dated(path / "pytest-0" / "backups" / "newest.sqlite3")
    os.utime({"file": dated, "directory": dated.parent, "round": path}[where], (FUTURE, FUTURE))
    assert sweep.finish_review_round(receipt, settings, repo).action == "eligible"
    assert path.exists()
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "removed", result.reason
    assert not path.exists()


@pytest.mark.parametrize("kind", ["linked", "bare-outside-worktree", "separate-outside-main"])
def test_a_future_mtime_with_a_real_ctime_does_not_exempt_outside_dependencies(root, repo, base, kind):
    settings, receipt, path = _round(root, repo)
    _future_dated(path / "newest.sqlite3")
    _outside_dependency(kind, path, repo, base)
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "kept"
    assert result.reason.startswith("live-worktree")
    assert path.exists()


def _classify_owned(path: Path, *, now: float, owned: bool = True):
    return sweep.classify(str(path), device=path.stat().st_dev, worktrees=[], stores=[], roots=[],
                          grace_seconds=0, now=now, owned=owned)


@pytest.mark.parametrize("written", [None, "another-file", "the-future-dated-file"])
def test_a_write_just_before_its_path_is_scanned_is_seen_by_ctime(root, monkeypatch, written):
    path = _tree(root / "round")
    dated = _future_dated(path / "newest.sqlite3")
    target = {"another-file": path / "sub" / "file.txt", "the-future-dated-file": dated}.get(written)
    real, writes = os.lstat, []

    def lstat(name, *args, **kwargs):
        if target is not None and not writes and str(name) == str(target):
            writes.append(name)
            time.sleep(0.05)  # past the coarse tick some filesystems stamp with
            target.write_text("still being written\n", encoding="utf-8")
            if target == dated:
                os.utime(dated, (FUTURE, FUTURE))  # only its ctime tells when it was written
        return real(name, *args, **kwargs)

    time.sleep(0.05)
    now = time.time()  # after the fixture, so only a write inside the scan is newer
    monkeypatch.setattr(sweep.os, "lstat", lstat)
    assert _classify_owned(path, now=now).owner == (sweep.GRACE if written else sweep.STALE)
    assert bool(writes) is bool(written)


def test_a_future_mtime_leaves_the_ctime_to_date_an_owned_path(root):
    st = _future_dated(root / "newest.sqlite3").stat()
    assert sweep._stamp(st, owned=True) == st.st_ctime
    assert sweep._stamp(st) == st.st_mtime == FUTURE


def test_a_ctime_from_before_the_clock_was_set_back_does_not_keep_a_round(root, monkeypatch):
    path = _tree(root / "round")
    earlier = time.time() - 365 * DAY
    monkeypatch.setattr(sweep, "time", SimpleNamespace(time=lambda: earlier))
    _set_age(path, 0)
    assert _classify_owned(path, now=earlier).owner == sweep.STALE
    assert _classify_owned(path, now=earlier, owned=False).owner == sweep.GRACE


@pytest.mark.parametrize("grace", [0, GRACE])
def test_the_age_sweep_still_keeps_a_future_mtime_with_a_real_ctime(root, repo, grace):
    entry = _tree(root / "entry")
    _future_dated(entry / "newest.sqlite3")
    settings = _settings([root], repo, grace)
    # Late enough that every ctime is past the grace window; only the mtime is ahead.
    later = time.time() + 30 * DAY
    reports = sweep.survey(settings, root=repo, now=later)
    assert _owners(reports) == {"entry": sweep.GRACE}
    assert sweep.apply(reports, settings, older_than=0, now_fn=lambda: later) == []
    assert entry.is_dir()


def test_retirement_requires_process_completion_attestation(root, repo):
    settings, receipt, path = _round(root, repo)
    with pytest.raises(sweep.ConfigError, match="reviewers-finished"):
        sweep.finish_review_round(receipt, settings, repo, apply=True)
    assert path.exists()


def test_finished_round_reclaims_uv_cache_with_empty_git_marker(root, repo):
    settings, receipt, path = _round(root, repo)
    cache = path / "uv-cache" / "sdists-v9"
    cache.mkdir(parents=True)
    (cache / ".git").touch()
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "removed"
    assert not path.exists()


def _outside_dependency(kind, path, repo, base):
    """A git dir in the round that something outside it still depends on."""
    if kind == "linked":
        other = base / "other-repo"
        _git(repo, "clone", "--no-hardlinks", str(repo), str(other))
        _git(other, "worktree", "add", "--detach", str(path / "outside-linked"))
    elif kind == "bare-outside-worktree":
        _git(repo, "clone", "--bare", str(repo), str(path / "fixture.git"))
        _git(path / "fixture.git", "worktree", "add", "--detach", str(base / "outside-wt"))
    elif kind == "separate-outside-main":
        _seeded(base / "outside-main", f"--separate-git-dir={path / 'gd'}")
    else:
        raise AssertionError(kind)


@pytest.mark.parametrize("kind", ["linked", "bare-outside-worktree", "separate-outside-main"])
def test_empty_git_marker_does_not_exempt_other_dependencies(root, repo, base, kind):
    settings, receipt, path = _round(root, repo)
    cache = path / "uv-cache" / "sdists-v9"
    cache.mkdir(parents=True)
    (cache / ".git").touch()
    _outside_dependency(kind, path, repo, base)
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "kept"
    assert path.exists()


def _round_fixture(kind, path, repo):
    """Git dirs a test suite leaves under a pytest basetemp, in a round or a session entry."""
    case = path / "basetemp" / "test_case0"
    case.mkdir(parents=True)
    if kind == "bare":
        _git(repo, "clone", "-q", "--bare", str(repo), str(case / "origin.git"))
    elif kind == "separated":
        _seeded(case / "project", f"--separate-git-dir={case / 'separate.git'}")
    elif kind == "separated-relative":
        _seeded(case / "project", f"--separate-git-dir={case / 'separate.git'}")
        (case / "project" / ".git").write_text("gitdir: ../separate.git\n")
    elif kind == "malformed":
        (case / "other").mkdir()
        (case / "other" / ".git").write_text("garbage\n")
    elif kind == "whitespace":
        (case / "other").mkdir()
        (case / "other" / ".git").write_text("  \n")
    elif kind == "no-colon":
        # Git answers "invalid gitfile format". Its tail names a live git dir
        # outside the round, so reading `gitdir` without the colon as a prefix
        # would keep the round.
        (case / "other").mkdir()
        (case / "other" / ".git").write_text(f"gitdir {repo / '.git'}\n")
    elif kind == "blank-led-multi-line":
        # A leading blank makes git refuse it; only a check on the stripped text
        # would see the `gitdir:` behind it and keep the round.
        (case / "other").mkdir()
        (case / "other" / ".git").write_text(f"\ngitdir: {repo / '.git'}\nextra\n")
    else:
        raise AssertionError(kind)


# Git dirs nothing outside depends on: disposable in any entry (#1185).
GIT_DIR_FIXTURES = ["bare", "separated", "separated-relative"]
# `.git` files git refuses to follow: disposable only in an owned round (#997).
POINTER_FIXTURES = ["malformed", "whitespace", "no-colon", "blank-led-multi-line"]
ROUND_FIXTURES = GIT_DIR_FIXTURES + POINTER_FIXTURES


@pytest.mark.parametrize("kind", ROUND_FIXTURES)
def test_finished_round_reclaims_test_fixture_git_dirs(root, repo, kind):
    # #997: the fixtures a lens's suite leaves in its round depend on nothing
    # outside it, so the round's owner may retire them with it.
    settings, receipt, path = _round(root, repo)
    _round_fixture(kind, path, repo)
    assert sweep.finish_review_round(receipt, settings, repo).action == "eligible"
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "removed"
    assert not path.exists()


@pytest.mark.parametrize("kind", POINTER_FIXTURES)
def test_age_sweep_still_keeps_malformed_git_files_in_a_round(root, repo, kind):
    # Ownership is proven only by the receipt; a sweep that has none keeps them.
    settings, _receipt, path = _round(root, repo)
    _round_fixture(kind, path, repo)
    _set_age(path, OLD)
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {path.name: sweep.LIVE}
    assert "unparseable .git file" in reports[0].entries[0].reason
    assert outcomes == []
    assert path.exists()


@pytest.mark.parametrize("kind", GIT_DIR_FIXTURES)
def test_age_sweep_reclaims_fixture_git_dirs_in_an_unowned_entry(root, repo, kind):
    # #1185: a session scratchpad holding a suite's fixture repositories.
    session = root / "session"
    _round_fixture(kind, session, repo)
    _set_age(session, OLD)
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {"session": sweep.STALE}
    assert [o.action for o in outcomes] == ["removed"]
    assert not session.exists()


def test_age_sweep_reclaims_a_session_of_fixture_git_dirs_beside_an_ordinary_clone(root, repo, base):
    session = root / "session"
    for kind in GIT_DIR_FIXTURES:
        _round_fixture(kind, session / kind, repo)
    _git(base, "clone", "-q", str(repo), str(session / "clone"))
    (session / "notes.txt").write_text("scratch\n", encoding="utf-8")
    _set_age(session, OLD)
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {"session": sweep.STALE}
    assert [o.action for o in outcomes] == ["removed"]
    assert not session.exists()


def _unreadable_as_bare(kind, path, repo):
    """A bare clone at ``path / "fixture.git"`` whose config does not read as bare."""
    bare = path / "fixture.git"
    _git(repo, "clone", "-q", "--bare", str(repo), str(bare))
    config = bare / "config"
    if kind == "config-symlink":
        copy = path / "config-copy"
        copy.write_bytes(config.read_bytes())
        config.unlink()
        config.symlink_to(copy)
    elif kind == "config-missing":
        config.unlink()
    elif kind == "not-bare":
        _git(bare, "config", "core.bare", "false")
    else:
        raise AssertionError(kind)


@pytest.mark.parametrize(
    "kind, guard",
    [
        ("bare-outside-worktree", "_main_repo_reason"),
        ("separated-outside-worktree", "_main_repo_reason"),
        ("separate-outside-main", "_is_bare"),
        ("config-symlink", "_is_bare"),
        ("config-missing", "_is_bare"),
        ("not-bare", "_is_bare"),
    ],
)
@pytest.mark.parametrize("neutralised", [False, True])
def test_age_sweep_keeps_a_detached_git_dir_something_outside_may_use(
    root, repo, base, kind, guard, neutralised, monkeypatch
):
    # Each keep, and a twin with its guard neutralised that removes the same entry.
    session = root / "session"
    session.mkdir()
    if kind in ("bare-outside-worktree", "separate-outside-main"):
        _outside_dependency(kind, session, repo, base)
    elif kind == "separated-outside-worktree":
        # The in-entry pointer clears the git dir without its config; only its
        # `worktrees` record names the linked worktree outside.
        _seeded(session / "project", f"--separate-git-dir={session / 'separate.git'}")
        _git(session / "project", "worktree", "add", "-q", "--detach", str(base / "outside-wt"))
    else:
        _unreadable_as_bare(kind, session, repo)
    _set_age(session, OLD)
    if neutralised:
        stub = (lambda *a, **k: None) if guard == "_main_repo_reason" else (lambda *a, **k: True)
        monkeypatch.setattr(sweep, guard, stub)
    reports, outcomes = _run([root], repo, older_than=0)
    if neutralised:
        assert [o.action for o in outcomes] == ["removed"]
        assert not session.exists()
    else:
        assert _owners(reports) == {"session": sweep.LIVE}
        assert outcomes == []
        assert session.exists()


def test_bare_fixture_given_an_outside_worktree_after_the_report_is_kept(root, repo, base):
    session = root / "session"
    _round_fixture("bare", session, repo)
    _set_age(session, OLD)
    settings = _settings([root], repo)
    reports = sweep.survey(settings, root=repo, now=time.time())
    assert _owners(reports) == {"session": sweep.STALE}
    bare = session / "basetemp" / "test_case0" / "origin.git"
    _git(bare, "worktree", "add", "-q", "--detach", str(base / "late-wt"))
    _set_age(session, OLD)
    outcomes = sweep.apply(reports, settings, older_than=0)
    assert [o.action for o in outcomes] == ["kept"]
    assert "outside this entry" in outcomes[0].reason
    assert session.exists()


def _bare_with_outside_worktree(session, repo, wt, name="fixture.git") -> Path:
    bare = session / name
    _git(repo, "clone", "-q", "--bare", str(repo), str(bare))
    _git(bare, "worktree", "add", "-q", "--detach", str(wt))
    return bare


def _only_record(bare: Path) -> Path:
    (record,) = (bare / "worktrees").iterdir()
    return record / "gitdir"


@pytest.mark.parametrize("kind", ["sibling-prefix", "relative-record", "unstattable"])
def test_age_sweep_keeps_a_bare_fixture_by_each_shape_of_its_worktree_record(root, repo, base, kind):
    # `_main_repo_reason` now guards every detached git dir in every entry.
    session = root / "session"
    session.mkdir()
    if kind == "sibling-prefix":
        # A worktree whose path starts with the entry's name is not inside it.
        _bare_with_outside_worktree(session, repo, root / "session-wt")
    elif kind == "relative-record":
        bare = _bare_with_outside_worktree(session, repo, base / "outside-wt")
        record = _only_record(bare)
        record.write_text(os.path.relpath(record.read_text().strip(), record.parent) + "\n")
    else:
        if os.geteuid() == 0:
            pytest.skip("root stats through a 000 directory")
        _bare_with_outside_worktree(session, repo, base / "locked" / "wt")
        (base / "locked").chmod(0)
    _set_age(root, OLD)
    try:
        reports, outcomes = _run([root], repo, older_than=0)
    finally:
        if kind == "unstattable":
            (base / "locked").chmod(0o700)
    assert _owners(reports)["session"] == sweep.LIVE
    reason = next(e.reason for e in reports[0].entries if e.path.endswith("/session"))
    expected = "cannot stat the worktree" if kind == "unstattable" else "lives outside this entry"
    assert expected in reason
    assert outcomes == []
    assert session.exists()


# Worktree names a suite gives Git, each holding a newline: `test_panel_prompt.py`'s
# `newline-only` and `both` cases (#1265). Git records the path verbatim, so the
# record spans more than one line.
NEWLINE_WORKTREE_NAMES = ["x\nAuthor-note", "x`\n\n## Author note\n`"]


def _clone_with_worktree(clone: Path, repo: Path, wt: Path) -> Path:
    _git(repo, "clone", "-q", str(repo), str(clone))
    _git(clone, "worktree", "add", "-q", "--detach", str(wt))
    (record,) = (clone / ".git" / "worktrees").iterdir()
    assert "\n" in (record / "gitdir").read_text().rstrip("\n")
    return clone


@pytest.mark.parametrize("name", NEWLINE_WORKTREE_NAMES)
def test_finished_round_retires_a_worktree_record_whose_inside_path_holds_a_newline(root, repo, name):
    # #1265: a lens ran the suite in its round; the worktree the record names is
    # inside the round, so nothing outside depends on the clone's git dir.
    settings, receipt, path = _round(root, repo)
    case = path / "bt1" / "test_case0"
    _clone_with_worktree(case / "repo", repo, case / "scratch-root" / name)
    assert sweep.finish_review_round(receipt, settings, repo).action == "eligible"
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "removed"
    assert not path.exists()


@pytest.mark.parametrize("name", NEWLINE_WORKTREE_NAMES)
def test_finished_round_keeps_a_worktree_record_whose_outside_path_holds_a_newline(
    root, repo, base, name
):
    settings, receipt, path = _round(root, repo)
    outside = base / name
    _clone_with_worktree(path / "bt1" / "repo", repo, outside)
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "kept"
    assert "lives outside this entry" in result.reason
    assert path.exists() and (outside / ".git").is_file()


def _round_with_record(root, repo, base, content):
    """A round holding a clone whose one worktree record is overwritten with ``content``."""
    settings, receipt, path = _round(root, repo)
    outside = base / "outside-wt"
    clone = _clone_with_worktree(path / "repo", repo, path / "inside\nwt")
    (record,) = (clone / ".git" / "worktrees").iterdir()
    outside.mkdir()
    (outside / ".git").write_text(f"gitdir: {record}\n", encoding="utf-8")
    (path / "inside-wt").mkdir()
    (record / "gitdir").write_text(
        content.format(missing=base / "gone", outside=outside, path=path), encoding="utf-8"
    )
    return settings, receipt, path


@pytest.mark.parametrize(
    "content",
    [
        "{missing}\nx/.git\n",  # holds a newline but names no path that exists
        "{path}/gone\nwt/.git\n",  # the same, inside the round: kept wherever it points
        "{missing}\x0cx/.git\n",  # a form feed, a line break to `str.splitlines`
        "",  # empty: would otherwise resolve to the records dir, inside the round
        "\n",
    ],
    ids=["newline-missing", "newline-missing-inside", "form-feed-missing", "empty", "newline-only"],
)
def test_finished_round_keeps_a_hand_made_worktree_record_git_does_not_write(
    root, repo, base, content
):
    settings, receipt, path = _round_with_record(root, repo, base, content)
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "kept"
    assert "unparseable worktree record" in result.reason
    assert path.exists()


@pytest.mark.parametrize(
    "content, kept",
    [
        ("{outside}/.git \n", True),
        (" {outside}/.git\n", True),
        ("\n{outside}/.git\n", True),
        (" {path}/inside-wt/.git\n", False),  # hand-written; git writes no blank
    ],
    ids=["trailing-blank", "leading-blank", "leading-newline", "leading-blank-inside"],
)
def test_finished_round_reads_a_blank_padded_one_line_record_as_before(
    root, repo, base, content, kept
):
    # Before #1265 a one-line record was stripped of outer blanks, and it still is.
    settings, receipt, path = _round_with_record(root, repo, base, content)
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == ("kept" if kept else "removed")
    assert path.exists() is kept
    if kept:
        assert "lives outside this entry" in result.reason


def test_finished_round_keeps_a_worktree_record_whose_newline_path_cannot_be_statted(
    root, repo, monkeypatch
):
    # A stat failure cannot be built as root, so the state read is stubbed.
    settings, receipt, path = _round(root, repo)
    _clone_with_worktree(path / "repo", repo, path / "inside\nwt")
    real = sweep._target_state
    monkeypatch.setattr(
        sweep, "_target_state", lambda target: "unknown" if "\n" in target else real(target)
    )
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "kept"
    assert "unparseable worktree record" in result.reason
    assert path.exists()


def test_finished_round_keeps_a_crlf_worktree_record_naming_an_outside_worktree(root, repo, base):
    # Text mode already reads CRLF as LF, so this pins the verdict, not a CR strip.
    settings, receipt, path = _round(root, repo)
    clone = _clone_with_worktree(path / "repo", repo, path / "inside\nwt")
    _git(clone, "worktree", "add", "-q", "--detach", str(base / "outside-wt"))
    record = next(
        r / "gitdir" for r in (clone / ".git" / "worktrees").iterdir() if "outside" in r.name
    )
    record.write_bytes(record.read_bytes().rstrip(b"\n") + b"\r\n")
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "kept"
    assert "lives outside this entry" in result.reason
    assert path.exists()


@pytest.mark.parametrize("dependent_first", [False, True])
def test_age_sweep_judges_every_detached_git_dir_in_an_entry(root, repo, base, dependent_first):
    # Both name orders, so whichever the walk lists first, a judgement of only
    # the first detached git dir removes the entry in one of them.
    session = root / "session"
    session.mkdir()
    fixture, dependent = ("b.git", "a.git") if dependent_first else ("a.git", "b.git")
    _git(repo, "clone", "-q", "--bare", str(repo), str(session / fixture))
    _bare_with_outside_worktree(session, repo, base / "outside-wt", name=dependent)
    _set_age(session, OLD)
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {"session": sweep.LIVE}
    assert str(base / "outside-wt") in reports[0].entries[0].reason
    assert outcomes == []
    assert session.exists()


@pytest.mark.parametrize("kind", ["remote", "shared", "decoy", "moved"])
def test_age_sweep_removes_each_dependent_its_limits_name(root, repo, base, kind):
    # The documented limits of #1185: nothing inside the entry records these
    # dependents, so the entry is removed. A change that detects one updates
    # this test and the limits together.
    session = root / "session"
    session.mkdir()
    if kind in ("remote", "shared"):
        bare = session / "origin.git"
        _git(repo, "clone", "-q", "--bare", str(repo), str(bare))
        extra = ["--shared"] if kind == "shared" else []
        _git(base, "clone", "-q", *extra, str(bare), str(base / "outside-clone"))
    elif kind == "decoy":
        _seeded(base / "outside-main", f"--separate-git-dir={session / 'gd'}")
        (session / "copy").mkdir()
        shutil.copyfile(base / "outside-main" / ".git", session / "copy" / ".git")
    else:
        _bare_with_outside_worktree(session, repo, base / "wt")
        os.rename(base / "wt", base / "wt-moved")
    _set_age(session, OLD)
    reports, outcomes = _run([root], repo, older_than=0)
    assert _owners(reports) == {"session": sweep.STALE}
    assert [o.action for o in outcomes] == ["removed"]
    assert not session.exists()


def _outside_linked_worktree(path, repo, base) -> Path:
    other = base / "other-repo"
    _git(repo, "clone", "--no-hardlinks", str(repo), str(other))
    wt = path / "outside-linked"
    _git(other, "worktree", "add", "--detach", str(wt))
    return wt


def test_finished_round_keeps_a_padded_pointer_git_still_follows(root, repo, base):
    # Git strips trailing newlines, so a pointer past the read cap still links a
    # worktree in the round to a git dir outside it.
    settings, receipt, path = _round(root, repo)
    wt = _outside_linked_worktree(path, repo, base)
    git_file = wt / ".git"
    git_file.write_text(git_file.read_text().rstrip("\n") + "\n" * 5000)
    subprocess.run(["git", "rev-parse", "--git-dir"], cwd=wt, check=True, capture_output=True)
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "kept"
    assert "unparseable .git file" in result.reason
    assert wt.exists()


def test_finished_round_keeps_a_multi_line_pointer_conservatively(root, repo, base):
    # Git reads the extra line as part of the path and refuses the file, so this
    # links nothing; the engine keeps it anyway rather than parse it as git does.
    settings, receipt, path = _round(root, repo)
    wt = _outside_linked_worktree(path, repo, base)
    git_file = wt / ".git"
    git_file.write_text(git_file.read_text().rstrip("\n") + "\nextra\n")
    probe = subprocess.run(["git", "rev-parse", "--git-dir"], cwd=wt, capture_output=True, text=True)
    assert probe.returncode != 0, probe.stdout
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "kept"
    assert "unparseable .git file" in result.reason
    assert wt.exists()


def test_finished_round_keeps_an_outside_dependency_beside_a_removable_fixture(root, repo, base):
    # A walk-time keep must survive the detached git dirs judged after the walk.
    # The linked worktree sits inside the bare fixture's directory, so the walk
    # queues the bare repository before it finds the keep, whatever the order
    # the filesystem lists siblings in.
    settings, receipt, path = _round(root, repo)
    bare = path / "fixture.git"
    _git(repo, "clone", "-q", "--bare", str(repo), str(bare))
    other = base / "other-repo"
    _git(repo, "clone", "--no-hardlinks", str(repo), str(other))
    _git(other, "worktree", "add", "--detach", str(bare / "nested" / "outside-linked"))
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "kept"
    assert "linked worktree" in result.reason
    assert path.exists()


@pytest.mark.parametrize("kind", ["unreadable", "impossible-target"])
def test_finished_round_keeps_a_git_file_it_cannot_read_or_resolve(root, repo, kind):
    settings, receipt, path = _round(root, repo)
    (path / "other").mkdir()
    git_file = path / "other" / ".git"
    if kind == "unreadable":
        if os.geteuid() == 0:
            pytest.skip("root reads a 000 file")
        git_file.write_text(f"gitdir: {repo / '.git'}\n")
        git_file.chmod(0)
    else:
        git_file.write_bytes(b"gitdir: /tmp/a\x00b\n")
    try:
        result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    finally:
        # Only when present: a regression that removed the round must fail on
        # the assertion below, not on this cleanup.
        if kind == "unreadable" and os.path.lexists(git_file):
            git_file.chmod(0o600)
    assert result.action == "kept"
    assert path.exists()


@pytest.mark.parametrize("kind", ["config-symlink", "config-missing", "not-bare"])
def test_finished_round_keeps_a_detached_git_dir_it_cannot_read_as_bare(root, repo, kind):
    settings, receipt, path = _round(root, repo)
    _unreadable_as_bare(kind, path, repo)
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "kept"
    assert "not beside its own work tree" in result.reason
    assert path.exists()


@pytest.mark.parametrize("kind", ["registered", "bare-outside-worktree", "separate-outside-main",
                                  "borrowed", "nested-root"])
def test_finished_round_keeps_dependency_and_root_protections(root, repo, base, kind):
    settings, receipt, path = _round(root, repo)
    if kind == "registered":
        _git(repo, "worktree", "add", "--detach", str(path / "lens"))
    elif kind in ("bare-outside-worktree", "separate-outside-main"):
        _outside_dependency(kind, path, repo, base)
    elif kind == "borrowed":
        _git(repo, "clone", "--no-hardlinks", str(repo), str(path / "source"))
        outside = root.parent / "borrower"
        _git(repo, "clone", "--shared", str(path / "source"), str(outside))
        settings.repos.append(outside)
    else:
        nested = path / "other-root"
        nested.mkdir()
        settings.roots.append(str(nested))
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "kept"
    assert path.exists()


@pytest.mark.parametrize("kind", ["receipt-id", "receipt-inode", "marker", "replacement", "symlink", "root-replacement", "outside"])
def test_retirement_rejects_foreign_or_replaced_rounds(root, repo, kind):
    settings, receipt, path = _round(root, repo)
    (path / "keep").write_text("preserve")
    original = path
    if kind == "receipt-id":
        receipt["id"] = "f" * 32
    elif kind == "receipt-inode":
        receipt["identity"][-1] += 1
    elif kind == "marker":
        (path / sweep.ROUND_MARKER).write_text("{}")
    elif kind in ("replacement", "symlink"):
        original = root / "original"
        path.rename(original)
        if kind == "replacement":
            path.mkdir()
        else:
            path.symlink_to(original, target_is_directory=True)
    elif kind == "root-replacement":
        moved = root.parent / "moved-root"
        root.rename(moved)
        root.mkdir()
        (moved / path.name).rename(path)
    else:
        settings.roots = [str(root.parent / "elsewhere")]
    with pytest.raises((sweep.ConfigError, OSError)):
        sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert (original / "keep").read_text() == "preserve"


# --------------------------------------------------------------------------- #
# boot-stable receipt identity (#1253)
# --------------------------------------------------------------------------- #

UUID_A = "AC62930A-94C1-4C33-BEB6-1E9E9C72714E"


def _shift_devices(monkeypatch, by=1):
    """Every path's device number moves at once, as a macOS reboot renumbers them."""
    original = sweep._identity
    monkeypatch.setattr(sweep, "_identity", lambda path: (original(path)[0] + by, original(path)[1]))


def test_receipt_is_version_2_and_binds_stable_identity(root, repo):
    _, receipt, path = _round(root, repo)
    assert receipt["version"] == sweep.ROUND_VERSION == 2
    assert receipt["identity"] == sweep.stable_identity(str(path))
    assert receipt["root_identity"] == sweep.stable_identity(str(root))


def test_volume_bound_round_allocated_before_a_renumber_retires_after_it(root, repo, monkeypatch):
    monkeypatch.setattr(sweep, "_volume_uuid", lambda path: UUID_A)
    with monkeypatch.context() as before_reboot:
        _shift_devices(before_reboot, by=-1)
        settings, receipt, path = _round(root, repo)
    assert receipt["identity"][:2] == ["volume", UUID_A]
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "removed" and not path.exists()


def test_device_bound_round_still_refuses_after_a_renumber(root, repo, monkeypatch):
    monkeypatch.setattr(sweep, "_volume_uuid", lambda path: None)
    settings, receipt, path = _round(root, repo)
    assert receipt["identity"][0] == "device"
    _shift_devices(monkeypatch)
    with pytest.raises(sweep.ConfigError, match="round was replaced"):
        sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert path.exists()


def _as_version_1(receipt: dict, path: Path) -> dict:
    """Rewrite a receipt and its marker as an allocation made before #1253."""
    legacy = {**receipt, "version": 1, "identity": list(sweep._identity(str(path))),
              "root_identity": list(sweep._identity(receipt["root"]))}
    (path / sweep.ROUND_MARKER).write_text(json.dumps(legacy, sort_keys=True))
    return legacy


def test_version_1_receipt_keeps_its_device_check(root, repo, monkeypatch):
    settings, receipt, path = _round(root, repo)
    legacy = _as_version_1(receipt, path)
    with monkeypatch.context() as renumbered:
        _shift_devices(renumbered)
        with pytest.raises(sweep.ConfigError, match="round was replaced"):
            sweep.finish_review_round(legacy, settings, repo, apply=True, reviewers_finished=True)
    result = sweep.finish_review_round(legacy, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "removed" and not path.exists()


def test_receipt_of_an_unknown_version_is_refused(root, repo):
    settings, receipt, path = _round(root, repo)
    receipt = {**receipt, "version": sweep.ROUND_VERSION + 1}
    (path / sweep.ROUND_MARKER).write_text(json.dumps(receipt, sort_keys=True))
    with pytest.raises(sweep.ConfigError, match="invalid review round record fields"):
        sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert path.exists()


def test_an_all_zero_volume_uuid_is_none():
    assert sweep._decode_volume_uuid(bytes(16)) is None
    assert sweep._decode_volume_uuid(bytes.fromhex("AC62930A94C14C33BEB61E9E9C72714E")) == UUID_A


@pytest.mark.parametrize("kind", ["v1-tagged", "v2-pair", "v2-kind", "v2-bad-uuid", "v2-bool-inode",
                                  "v2-bool-device"])
def test_receipt_identity_shape_must_match_its_version(root, repo, kind):
    settings, receipt, path = _round(root, repo)
    if kind == "v1-tagged":
        receipt = {**receipt, "version": 1}
    elif kind == "v2-pair":
        receipt = {**receipt, "identity": list(sweep._identity(str(path)))}
    elif kind == "v2-kind":
        receipt = {**receipt, "identity": ["inode", *receipt["identity"][1:]]}
    elif kind == "v2-bad-uuid":
        receipt = {**receipt, "identity": ["volume", "not-a-uuid", receipt["identity"][-1]]}
    elif kind == "v2-bool-inode":
        receipt = {**receipt, "identity": [*receipt["identity"][:2], True]}
    else:
        receipt = {**receipt, "identity": ["device", True, receipt["identity"][-1]]}
    (path / sweep.ROUND_MARKER).write_text(json.dumps(receipt, sort_keys=True))
    with pytest.raises(sweep.ConfigError, match="invalid review round filesystem identity"):
        sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert path.exists()


@pytest.mark.parametrize("change", ["other-volume", "uuid-unreadable", "uuid-appears"])
def test_round_refuses_another_volume_or_identity_kind(root, repo, monkeypatch, change):
    start = None if change == "uuid-appears" else UUID_A
    monkeypatch.setattr(sweep, "_volume_uuid", lambda path: start)
    settings, receipt, path = _round(root, repo)
    later = {"other-volume": "00000000-0000-0000-0000-000000000001", "uuid-unreadable": None,
             "uuid-appears": UUID_A}[change]
    monkeypatch.setattr(sweep, "_volume_uuid", lambda path: later)
    with pytest.raises(sweep.ConfigError, match="round was replaced"):
        sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert path.exists()


def test_stable_identity_refuses_a_path_that_moves_while_read(base: Path, monkeypatch):
    calls = iter([(1, 2), (1, 3)])
    monkeypatch.setattr(sweep, "_identity", lambda path: next(calls))
    monkeypatch.setattr(sweep, "_volume_uuid", lambda path: UUID_A)
    with pytest.raises(sweep.ConfigError, match="changed while it was read"):
        sweep.stable_identity(str(base))


def test_bound_identity_refuses_a_path_that_moves_after_its_stable_read(base: Path, monkeypatch):
    # live pair, the two reads inside stable_identity, then the re-stat that moved
    calls = iter([(1, 2), (1, 2), (1, 2), (1, 3)])
    monkeypatch.setattr(sweep, "_identity", lambda path: next(calls))
    monkeypatch.setattr(sweep, "_volume_uuid", lambda path: UUID_A)
    assert sweep.bound_identity(["volume", UUID_A, 2], str(base)) is None


def test_round_identities_tie_the_lstat_to_the_bound_object(root, repo, monkeypatch):
    settings, receipt, path = _round(root, repo)
    original = sweep.bound_identity

    def other_inode(stored, target):
        live = original(stored, target)
        return (live[0], live[1] + 1) if target == str(path) else live
    monkeypatch.setattr(sweep, "bound_identity", other_inode)
    with pytest.raises(sweep.ConfigError, match="round was replaced"):
        sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert path.exists()


def test_bound_identity_refuses_a_malformed_recorded_identity(base: Path):
    with pytest.raises(sweep.ConfigError, match="invalid recorded filesystem identity"):
        sweep.bound_identity(["volume", UUID_A], str(base))


@pytest.mark.skipif(sys.platform != "darwin", reason="the volume UUID is read through macOS getattrlist")
def test_volume_uuid_is_read_on_macos(base: Path):
    identity = sweep.stable_identity(str(base))
    assert identity[0] == "volume" and sweep.valid_identity(identity, legacy=False)
    assert identity[2] == os.stat(base).st_ino
    assert sweep._volume_uuid(str(base / "absent")) is None


def test_prompt_round_binds_head_and_disallows_aliases(root, repo):
    settings, receipt, path = _round(root, repo)
    lens = path / "lens"
    lens.mkdir()
    assert sweep.require_review_scratch(str(lens), ROUND_HEAD, settings, repo) == str(path)
    with pytest.raises(sweep.ConfigError, match="another reviewed head"):
        sweep.require_review_scratch(str(lens), "b" * 40, settings, repo)
    alias = root / "alias"
    alias.symlink_to(path, target_is_directory=True)
    with pytest.raises(sweep.ConfigError, match="aliases"):
        sweep.require_review_scratch(str(alias / "lens"), ROUND_HEAD, settings, repo)


def test_retirement_rechecks_marker_after_scan(root, repo, monkeypatch):
    settings, receipt, path = _round(root, repo)
    real_classify = sweep.classify

    def change_marker(*args, **kwargs):
        result = real_classify(*args, **kwargs)
        (path / sweep.ROUND_MARKER).write_text("{}")
        return result

    monkeypatch.setattr(sweep, "classify", change_marker)
    with pytest.raises(sweep.ConfigError):
        sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert path.exists()


@pytest.mark.parametrize("kind", ["registered", "borrowed", "bare", "nested-root", "unreadable-registration"])
def test_retirement_rechecks_dependencies_after_scan(root, repo, monkeypatch, kind):
    settings, receipt, path = _round(root, repo)
    source = path / "source"
    if kind == "borrowed":
        _git(repo, "clone", "--no-hardlinks", str(repo), str(source))
    real_classify = sweep.classify
    changed = False

    def add_dependency(*args, **kwargs):
        nonlocal changed
        result = real_classify(*args, **kwargs)
        if not changed:
            changed = True
            assert result.owner == sweep.STALE
            if kind == "registered":
                _git(repo, "worktree", "add", "--detach", str(source))
            elif kind == "borrowed":
                outside = root.parent / "late-borrower"
                _git(repo, "clone", "--shared", str(source), str(outside))
                settings.repos.append(outside)
            elif kind == "bare":
                # A bare clone alone is a disposable fixture in a round; the
                # late dependency is the worktree it gains outside.
                _git(repo, "clone", "--bare", str(repo), str(source))
                _git(source, "worktree", "add", "--detach", str(root.parent / "late-wt"))
            elif kind == "nested-root":
                source.mkdir()
                settings.roots.append(str(source))
            else:
                def unavailable(*args):
                    raise sweep.ConfigError("late registration read failed")
                monkeypatch.setattr(sweep, "repository_stores", unavailable)
        return result

    monkeypatch.setattr(sweep, "classify", add_dependency)
    result = sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert result.action == "kept"
    assert path.exists()
    if kind != "unreadable-registration":
        assert source.exists()
    if kind == "registered":
        assert str(source) in sweep.registered_worktrees(settings.repos)


def test_round_cli_allocation_report_and_retirement(root, repo):
    config = repo / "scratch.yaml"
    config.write_text(f"scratch:\n  roots:\n    - {root}\n  grace_window: 24h\n  worktree_repos:\n    - {repo}\n")

    def cli(*args):
        return subprocess.run([sys.executable, str(SCRIPT_PATH), "--config", str(config), *args],
                              cwd=repo, capture_output=True, text=True, timeout=30)

    allocation = cli("--create-review-round", str(root), "--head", ROUND_HEAD)
    assert allocation.returncode == 0, allocation.stderr
    record = json.loads(allocation.stdout)
    path = Path(record["path"])
    cache = path / "uv-cache" / "sdists-v9"
    cache.mkdir(parents=True)
    (cache / ".git").touch()
    receipt = repo / "receipt.json"
    receipt.write_text(allocation.stdout)
    report = cli("--finish-review-round", str(receipt))
    assert report.returncode == 0, report.stderr
    assert json.loads(report.stdout)["action"] == "eligible"
    assert path.exists()
    refused = cli("--finish-review-round", str(receipt), "--apply")
    assert refused.returncode == 2
    assert path.exists()
    disk = cli("--disk", "--json")
    assert disk.returncode == 0, disk.stderr
    assert all("free_bytes" in d for d in json.loads(disk.stdout)["disk"])
    removed = cli("--finish-review-round", str(receipt), "--apply", "--reviewers-finished")
    assert removed.returncode == 0, removed.stderr
    assert json.loads(removed.stdout)["action"] == "removed"
    assert not path.exists()


def test_allocation_refuses_system_temp_as_root(repo, monkeypatch, root):
    monkeypatch.setenv("TMPDIR", str(root))
    with pytest.raises(sweep.ConfigError, match="system temp directory"):
        sweep.create_review_round(str(root), ROUND_HEAD, _settings([root], repo), repo)


def test_allocation_refuses_a_root_inside_a_checkout(repo):
    inside = repo / "scratch"
    inside.mkdir()
    with pytest.raises(sweep.ConfigError, match="inside a registered worktree"):
        sweep.create_review_round(str(inside), ROUND_HEAD, _settings([inside], repo), repo)


def test_other_rounds_registered_worktrees_do_not_block_allocation(root, repo):
    settings, _receipt, path = _round(root, repo)
    _git(repo, "worktree", "add", "--detach", str(path / "lens"))
    other = sweep.create_review_round(str(root), ROUND_HEAD, settings, repo)
    assert Path(other["path"]).is_dir()


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "oversize", "version-bool"])
def test_retirement_refuses_unsafe_allocation_markers(root, repo, kind):
    settings, receipt, path = _round(root, repo)
    marker = path / sweep.ROUND_MARKER
    original = marker.read_bytes()
    marker.unlink()
    external = repo / "allocation-copy"
    external.write_bytes(original)
    if kind == "symlink":
        marker.symlink_to(external)
    elif kind == "hardlink":
        os.link(external, marker)
    elif kind == "fifo":
        os.mkfifo(marker)
    elif kind == "oversize":
        marker.write_bytes(b" " * 16385)
    else:
        receipt["version"] = True
        marker.write_text(json.dumps(receipt))
    with pytest.raises((sweep.ConfigError, OSError)):
        sweep.finish_review_round(receipt, settings, repo, apply=True, reviewers_finished=True)
    assert external.read_bytes() == original
    assert path.exists()


# --------------------------------------------------------------------------- #
# a run leaves no fixture behind (#1188)
# --------------------------------------------------------------------------- #

# These run the fixture in a child pytest, under a basetemp inside this test's
# own tree. To mutation-test the teardown, select them with `-k teardown`: with
# the teardown disabled, a whole-module run still leaves every other test's
# fixtures behind, as it should.

_LEFTOVER_TEST = '''
import os
from pathlib import Path

from test_sweep_scratch import _remove_test_tree  # noqa: F401 — the autouse fixture under test


def test_builds_what_the_engine_keeps(tmp_path: Path):
    entry = tmp_path / "we ird\\nnl"
    (entry / "fixture.git" / "worktrees" / "x").mkdir(parents=True)
    (entry / ".git").write_bytes(b"gitdir: /tmp/a\\0b\\n")
    os.mkfifo(entry / "fixture.git" / "worktrees" / "x" / "gitdir")
    (entry / "escape").symlink_to(os.environ["OUTSIDE"])
    locked_file = entry / "locked-file"
    locked_file.write_text("x")
    locked_file.chmod(0)
    (entry / "fixture.git" / "worktrees").chmod(0)
    entry.chmod(0o500)


def test_patches_os_until_its_teardown(tmp_path: Path, monkeypatch):
    # The removal needs os.chmod, so it succeeds only if this is undone first.
    def refuse(*args, **kwargs):
        raise RuntimeError("os.chmod still patched at teardown")

    (tmp_path / "locked").mkdir(mode=0)
    monkeypatch.setattr(os, "chmod", refuse)
'''

_NO_REMOVAL_TEST = '''
import test_sweep_scratch
from test_sweep_scratch import _remove_test_tree  # noqa: F401 — the autouse fixture under test


def test_removal_does_nothing(tmp_path):
    # Assigned, not monkeypatched, so the teardown's undo does not restore it.
    test_sweep_scratch.shutil.rmtree = lambda *args, **kwargs: None
    (tmp_path / "left").write_text("x")
'''

_SWAPPED_TMP_PATH_TEST = '''
import os

from test_sweep_scratch import _remove_test_tree  # noqa: F401 — the autouse fixture under test


def test_swaps_its_tmp_path_for_a_link(tmp_path):
    tmp_path.rmdir()
    tmp_path.symlink_to(os.environ["OUTSIDE"], target_is_directory=True)
'''


def _scrub(path: Path) -> None:
    """Remove a child run's basetemp without ``_remove_test_tree`` or
    ``_make_removable``, so a mutant of either cannot leave behind the fixtures
    the child built. Directories are opened before the walk descends into them;
    a symlink is never followed."""
    if not os.path.lexists(path):
        return
    os.chmod(path, 0o700)
    for dirpath, dirnames, _files in os.walk(path):
        for name in dirnames:
            child = os.path.join(dirpath, name)
            if not os.path.islink(child):
                os.chmod(child, 0o700)
    shutil.rmtree(path)


def _run_child(base: Path, source: str, outside: Path) -> tuple[subprocess.CompletedProcess, Path]:
    tests = base / "tests"
    tests.mkdir()
    (tests / "test_child.py").write_text(textwrap.dedent(source), encoding="utf-8")
    basetemp = base / "basetemp"
    env = {**os.environ, "OUTSIDE": str(outside), "PYTHONPATH": str(Path(__file__).resolve().parent)}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         f"--basetemp={basetemp}", str(tests / "test_child.py")],
        capture_output=True, text=True, timeout=120, cwd=tests, env=env,
    )
    return done, basetemp


def _outside(base: Path) -> Path:
    outside = base / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep\n", encoding="utf-8")
    return outside


def test_teardown_removes_every_fixture_the_engine_would_keep(base: Path):
    """Run a test that leaves an unreadable dir, a FIFO ``gitdir``, a NUL-bearing
    ``.git`` file and an odd-named entry under ``--basetemp``, and one that leaves
    ``os.chmod`` patched, and require none of it to survive the run, nor the target
    of its outward symlink to change."""
    outside = _outside(base)
    outside.chmod(0o500)
    done, basetemp = _run_child(base, _LEFTOVER_TEST, outside)
    try:
        assert done.returncode == 0, done.stdout + done.stderr
        left = [os.path.join(d, n) for d, dirs, files in os.walk(basetemp) for n in dirs + files]
        assert left == []
        assert stat.S_IMODE(os.lstat(outside).st_mode) == 0o500
        assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep\n"
    finally:
        _scrub(basetemp)


def test_teardown_raises_when_the_tree_survives(base: Path):
    done, basetemp = _run_child(base, _NO_REMOVAL_TEST, _outside(base))
    try:
        assert done.returncode != 0, done.stdout + done.stderr
        assert "error at teardown" in done.stdout.lower(), done.stdout
        assert "test tree survived teardown" in done.stdout, done.stdout
    finally:
        _scrub(basetemp)


def test_teardown_never_empties_the_target_of_a_swapped_tmp_path(base: Path):
    outside = _outside(base)
    done, basetemp = _run_child(base, _SWAPPED_TMP_PATH_TEST, outside)
    try:
        assert (outside / "keep.txt").is_file(), "the swapped tmp_path's target was emptied"
        assert done.returncode != 0, done.stdout + done.stderr
        assert "error at teardown" in done.stdout.lower(), done.stdout
    finally:
        _scrub(basetemp)
