"""The engine-root conftest's ``tmp_path``: what a test run leaves behind (#895, #1279).

Each case runs pytest in a child process over a throwaway engine tree holding the
real conftest, because the subject is what is on disk after the child ended, a
killed child included.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _repo_layout import engine_dir  # noqa: E402

ENGINE_CONFTEST = engine_dir(Path(__file__)) / "conftest.py"

pytestmark = pytest.mark.skipif(
    not ENGINE_CONFTEST.exists(),
    reason=f"the engine-root conftest is not vendored here: {ENGINE_CONFTEST}",
)

OUTCOMES = '''
import pytest

def test_passes(tmp_path):
    (tmp_path / "separate.git" / "objects").mkdir(parents=True)

def test_skips(tmp_path):
    (tmp_path / "file").write_text("x")
    pytest.skip("reason")

def test_fails(tmp_path):
    (tmp_path / "evidence").write_text("kept")
    assert False

@pytest.fixture
def breaks_in_setup(tmp_path):
    (tmp_path / "evidence").write_text("kept")
    raise RuntimeError("setup")

def test_setup_error(breaks_in_setup):
    pass

@pytest.fixture
def breaks_in_teardown(tmp_path):
    (tmp_path / "evidence").write_text("kept")
    yield
    raise RuntimeError("teardown")

def test_teardown_error(breaks_in_teardown):
    pass
'''

HANGS = '''
import time

def test_a_passes(tmp_path):
    (tmp_path / "separate.git" / "objects").mkdir(parents=True)

def test_b_hangs(tmp_path):
    (tmp_path / "started").write_text("x")
    time.sleep(600)
'''


def _command(root: Path, body: str) -> tuple[list[str], dict[str, str], Path]:
    engine = root / "repo" / "scripts"
    (engine / "tests").mkdir(parents=True)
    (root / "repo" / ".git").mkdir()
    shutil.copy2(ENGINE_CONFTEST, engine / "conftest.py")
    (engine / "tests" / "test_planted.py").write_text(body, encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTEST_", "GIT_"))}
    base = root / "basetemp"
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--basetemp={base}", "scripts/tests"]
    return command, env, base


def _left(base: Path) -> list[str]:
    """The per-test directories left; pytest's ``…current`` links are not directories."""
    return sorted(path.name for path in base.iterdir() if path.is_dir() and not path.is_symlink())


def test_only_a_failed_tests_directory_stays(tmp_path: Path) -> None:
    command, env, base = _command(tmp_path, OUTCOMES)
    run = subprocess.run(command, cwd=tmp_path / "repo", env=env, capture_output=True, text=True, timeout=60)
    assert "2 passed, 1 skipped" in run.stdout and "2 errors" in run.stdout, run.stdout + run.stderr
    # A teardown error is reported only after ``tmp_path`` is gone, so it keeps nothing.
    assert _left(base) == ["test_fails0", "test_setup_error0"]
    for name in _left(base):
        assert (base / name / "evidence").read_text(encoding="utf-8") == "kept"


def test_a_killed_run_leaves_only_the_test_it_was_killed_in(tmp_path: Path) -> None:
    command, env, base = _command(tmp_path, HANGS)
    started = base / "test_b_hangs0" / "started"
    child = subprocess.Popen(command, cwd=tmp_path / "repo", env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 60
        while not started.exists():
            assert child.poll() is None, f"the child ended early with {child.returncode}"
            assert time.monotonic() < deadline, "the child never reached its second test"
            time.sleep(0.05)
    finally:
        child.kill()
        child.wait()
    assert child.returncode == -signal.SIGKILL
    assert _left(base) == ["test_b_hangs0"]
