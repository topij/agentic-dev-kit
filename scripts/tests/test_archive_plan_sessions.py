"""`archive_plan_sessions._recovery_hint`'s Git reads, through the shared runner.

The hint offers a `git show` command only when Git confirms a committed regular
file. These tests pin the runner's part: each read is bounded, runs without an
inherited ``GIT_*`` variable, and any failure gives the fallback, which offers no
command.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

ENGINE_DIR = Path(__file__).resolve().parent.parent
FALLBACK = "No committed Git version could be confirmed"


def _load_archive() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "archive_recovery_runner", ENGINE_DIR / "archive_plan_sessions.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(cwd: Path, *args: str) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True)


def _committed_repo(root: Path, relative: str, text: str) -> Path:
    root.mkdir()
    _git(root, "init", "-q")
    document = root / relative
    document.parent.mkdir(parents=True, exist_ok=True)
    document.write_text(text)
    _git(root, "add", "--", relative)
    _git(root, "-c", "user.name=Archive fixture", "-c", "user.email=archive@example.invalid",
         "-c", "commit.gpgsign=false", "commit", "-qm", "Synthetic baseline")
    return document


def _printed_command(hint: str) -> str:
    commands = [line[4:] for line in hint.splitlines() if line.startswith("    git ")]
    assert len(commands) == 1, hint
    return commands[0]


# Each of these, inherited, made the base's reads answer for the other repository
# or tree, so the hint fell back for a committed handoff. GIT_INDEX_FILE is not
# here: none of the three reads consults the index.
@pytest.mark.parametrize("variable", ["GIT_DIR", "GIT_WORK_TREE", "GIT_OBJECT_DIRECTORY"])
def test_an_inherited_git_variable_does_not_redirect_the_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str,
) -> None:
    archive = _load_archive()
    document = _committed_repo(tmp_path / "target", "docs/handoff.md", "Committed handoff.\n")
    other = _committed_repo(tmp_path / "other", "unrelated.md", "Unrelated.\n")
    value = {"GIT_DIR": other / ".git", "GIT_WORK_TREE": other,
             "GIT_OBJECT_DIRECTORY": other / ".git" / "objects"}[variable]
    monkeypatch.setenv(variable, str(value))

    hint = archive._recovery_hint(document)

    command = _printed_command(hint)
    shown = subprocess.run(
        ["sh", "-c", command], cwd=tmp_path, capture_output=True, check=False,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    )
    assert shown.returncode == 0, shown.stderr
    assert shown.stdout == b"Committed handoff.\n"


def _fake_git(tmp_path: Path, body: str) -> Path:
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    git = bin_dir / "git"
    git.write_text("#!/bin/sh\n" + body)
    git.chmod(0o755)
    return bin_dir


@pytest.mark.parametrize("behaviour", ["hung", "failing", "missing"])
def test_a_git_that_does_not_answer_gives_the_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, behaviour: str,
) -> None:
    archive = _load_archive()
    document = _committed_repo(tmp_path / "target", "docs/handoff.md", "Committed handoff.\n")
    if behaviour == "hung":
        bin_dir = _fake_git(tmp_path, "exec /bin/sleep 30\n")
    elif behaviour == "failing":
        bin_dir = _fake_git(tmp_path, "echo 'fatal: synthetic' >&2\nexit 128\n")
    else:
        bin_dir = tmp_path / "empty-bin"
        bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setattr(archive, "GIT_TIMEOUT", 1)

    started = time.monotonic()
    hint = archive._recovery_hint(document)

    assert time.monotonic() - started < 4
    assert FALLBACK in hint
    assert not any(line.startswith("    git ") for line in hint.splitlines())


def test_each_read_uses_the_module_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = _load_archive()
    document = _committed_repo(tmp_path / "target", "docs/handoff.md", "Committed handoff.\n")
    seen: list[tuple[str, int, dict[str, str] | None]] = []
    real = archive.run_stdout

    def record(argv: list[str], **kwargs: object) -> str:
        env = kwargs.get("env")
        seen.append((" ".join(argv), kwargs["timeout"], None if env is None else dict(env)))
        return real(argv, **kwargs)

    monkeypatch.setattr(archive, "run_stdout", record)
    monkeypatch.setattr(archive, "GIT_TIMEOUT", 7)
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path))

    _printed_command(archive._recovery_hint(document))

    assert [cmd.split(" -C ", 1)[0] for cmd, _, _ in seen] == [
        "git", "git --literal-pathspecs", "git"]
    for _, timeout, env in seen:
        assert timeout == 7
        assert env is not None and env.get("GIT_NO_LAZY_FETCH") == "1"
        assert not {k for k in env if k.startswith("GIT_")} - {"GIT_NO_LAZY_FETCH"}


def test_a_path_holding_a_carriage_return_gives_the_fallback(tmp_path: Path) -> None:
    """Text-mode reads translate the carriage return, so the paths no longer match."""
    archive = _load_archive()
    document = _committed_repo(tmp_path / "target", "docs/hand\roff.md", "Committed handoff.\n")

    hint = archive._recovery_hint(document)

    assert FALLBACK in hint
    assert not any(line.startswith("    git ") for line in hint.splitlines())


def test_the_recovery_hint_bound_is_five_seconds() -> None:
    assert _load_archive().GIT_TIMEOUT == 5


def test_archive_plan_sessions_reports_a_missing_config_instead_of_crashing(tmp_path: Path) -> None:
    """The config-resolution handler must report, not raise.

    Lives with its engine, not in `test_kitconfig.py`, so an adopter that
    declines `archive_plan_sessions.py` drops it with the engine (#1545).

    `archive_plan_sessions.py` listed `yaml.YAMLError` in this handler's `except`
    tuple with no `yaml` import. Python evaluates that tuple only when an
    exception actually arrives, so EVERY failure on this path raised
    `NameError: name 'yaml' is not defined` from inside the handler written to
    report the error cleanly — masking the real cause. Found by the ruff pass
    added alongside this test (F821); nothing in the suite covered it.

    Run from a copied tree with no `config/dev-model.yaml`: the script resolves
    its root at import time, so an in-place run would find the kit's own config
    and never reach the handler.
    """
    (tmp_path / "scripts" / "lib").mkdir(parents=True)
    (tmp_path / ".git").mkdir()
    # Every module the engine imports at load time. `atomic_write` joined this
    # list with #164 — omit it and the copied tree tracebacks on the import
    # rather than reaching the handler under test, which is a false pass waiting
    # to become a false failure.
    #
    # SOURCE is engine-relative, DESTINATION is not, and the asymmetry is the
    # point (#134): the synthetic tree is built at `scripts/` on purpose — it
    # stands in for an adopter on the kit's default layout — while the bytes are
    # read from wherever THIS repo keeps its engines. Reading the source at
    # `REPO_ROOT / "scripts" / …` conflated the two and broke under
    # `paths.engines: scripts/devkit`.
    for rel in (
        "archive_plan_sessions.py",
        "lib/kitconfig.py",
        "lib/atomic_write.py",
        "lib/markdown_fences.py",
        "lib/subprocess_runner.py",
    ):
        (tmp_path / "scripts" / rel).write_bytes((ENGINE_DIR / rel).read_bytes())

    result = subprocess.run(  # noqa: S603
        [sys.executable, str(tmp_path / "scripts" / "archive_plan_sessions.py"), "--dry-run"],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
    )
    assert "NameError" not in result.stderr, result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    assert result.returncode == 2, f"rc={result.returncode}\n{result.stderr}"
    assert "could not resolve configured handoff paths" in result.stderr


@pytest.mark.parametrize("lines, outside", [
    (["<!-- note -->\n", "x\n"], [False, True]),
    (["<!--\n", "<div>\n", "-->\n", "x\n"], [False, False, False, True]),
])
def test_an_html_comment_line_is_not_refused_as_a_raw_tag(lines, outside) -> None:
    """A line that opens a comment is the scanner's, not the raw-HTML refusal's (#1598's F5, A1)."""
    assert _load_archive()._outside_fences(lines) == outside


def test_a_mid_line_comment_opener_hides_no_standing_section() -> None:
    """Only a comment that starts its line counts here (#1598's round-3 F3, M20)."""
    lines = ["a <!-- b\n", "## Session 2026-01-01\n", "-->\n", "## Standing\n"]
    assert _load_archive()._outside_fences(lines) == [True, True, True, True]
