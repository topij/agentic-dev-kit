"""The reviewer eval runner (#1156), driven by stub lenses so no model is called."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _repo_layout import engine_dir, find_repo_root  # noqa: E402

ENGINE_DIR = engine_dir(Path(__file__))
REPO_ROOT = find_repo_root(ENGINE_DIR)
ENGINE = ENGINE_DIR / "review_eval.py"
DOCTRINE = "docs/agentic-dev-kit/fallback-review-panel.md"
sys.path.insert(0, str(ENGINE_DIR))

import review_eval  # noqa: E402


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout.strip()


def _commit(root: Path, name: str, text: str) -> str:
    (root / name).write_text(text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", name)
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path, safe_tmp_path: Path) -> dict:
    """A fixture repository: a bug commit, a clean commit, and the real doctrine.

    The scratch root is under ``safe_tmp_path``: the runner hands each verifier a
    ``--scratch`` inside it, which ``panel_prompt.py`` holds to a character rule (#1257).
    """
    root = tmp_path / "repo"
    (root / "config").mkdir(parents=True)
    (root / "docs/agentic-dev-kit").mkdir(parents=True)
    (root / "scripts/lib").mkdir(parents=True)
    (root / "scripts/check_record_prose.py").write_text(
        '# /// script\n# requires-python = ">=3.12"\n# dependencies = []\n# ///\n')
    (root / "scripts/lib/kitconfig.py").write_text("# fixture parser\n")
    (root / DOCTRINE).write_text((REPO_ROOT / DOCTRINE).read_text(encoding="utf-8"))
    scratch = safe_tmp_path / "scratch-root"
    scratch.mkdir()
    (root / "config/dev-model.yaml").write_text(
        f"scratch:\n  roots: [{str(scratch)!r}]\n  grace_window: 24h\n  worktree_repos: [{str(root)!r}]\n"
        "vcs:\n  protected_branch: main\n"
        "review:\n  fallback_panel:\n    lenses:\n"
        "      - name: adversarial\n        focus: prove it wrong\n"
        "      - name: correctness\n        focus: ask what it says\n"
    )
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    _git(root, "config", "remote.origin.url", "https://github.com/o/r.git")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    base = _git(root, "rev-parse", "HEAD")
    bug = _commit(root, "bug.py", "def f(x):\n    return x / 0\n    # unreachable\n")
    clean = _commit(root, "notes.md", "a note\n")
    cases = tmp_path / "cases.yaml"
    cases.write_text(
        "schema: review-eval-cases-v1\n"
        "bug_cases:\n"
        f"  - id: divide-by-zero\n    base: {base}\n    head: {bug}\n    source: \"#1\"\n"
        "    findings:\n      - path: bug.py\n        lines: [2, 2]\n        description: divides by zero\n"
        "    confirmed: \"fixture\"\n"
        f"  - id: unconfirmed-case\n    base: {base}\n    head: {bug}\n    source: \"#2\"\n"
        "    findings:\n      - path: bug.py\n        lines: [3, 3]\n        description: dead code\n"
        "    confirmed: \"\"\n"
        "clean_cases:\n"
        f"  - id: a-clean-note\n    base: {bug}\n    head: {clean}\n    source: \"#3\"\n    confirmed: \"\"\n"
    )
    return {"root": root, "cases": cases, "scratch": scratch, "base": base, "bug": bug, "clean": clean}


def _stub(tmp_path: Path, body: str, name: str = "lens.py") -> str:
    """A lens that records where it ran and what it was told, then prints ``body``."""
    path = tmp_path / name
    log = tmp_path / f"{name}.log"
    path.write_text(
        "import subprocess, sys\n"
        "prompt = sys.stdin.read()\n"
        "head = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()\n"
        f"open({str(log)!r}, 'a').write(head + ' ' + str('## Your lens' in prompt or 'adversarial' in prompt) + '\\n')\n"
        f"sys.stdout.write({body!r})\n"
    )
    return f"{sys.executable} {path}"


def _run(repo: dict, command: str, *extra: str, out: Path | None = None) -> subprocess.CompletedProcess:
    args = [sys.executable, str(ENGINE), "--root", str(repo["root"]), "--cases", str(repo["cases"]),
            "--runtime", "claude", "--lens-command", command, "--scratch-root", str(repo["scratch"]), *extra]
    if out is not None:
        args += ["--out", str(out)]
    return subprocess.run(args, capture_output=True, text=True, check=False)


def test_a_cited_bug_is_a_hit_and_clean_findings_are_candidate_false_alarms(repo, tmp_path) -> None:
    command = _stub(tmp_path, "F1 HIGH: bug.py:2 divides by zero\nF2 LOW: notes.md:1 typo\n")
    out = tmp_path / "out"
    proc = _run(repo, command, "--lens", "adversarial", out=out)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert json.loads((out / "result.json").read_text()) == result
    assert result["schema"] == "review-eval-result-v1" and result["runtime"] == "claude"
    assert result["complete"] is True and result["failure"] is None
    assert result["lens_command"] == command
    assert result["kit_revision"] == repo["clean"]
    by_case = {r["case"]: r for r in result["results"]}
    assert by_case["divide-by-zero"]["hit"] is True
    assert by_case["divide-by-zero"]["matched_citations"] == [
        {"finding": 0, "path": "bug.py", "lines": [2, 2], "number": 1}]
    assert by_case["unconfirmed-case"]["hit"] is False
    assert by_case["a-clean-note"]["candidate_false_alarms"] == 2
    assert result["summary"] == {"adversarial": {
        "confirmed_bug_cases": 1, "confirmed_hits": 1, "unconfirmed_bug_cases": 1,
        "unconfirmed_hits": 0, "clean_cases": 1, "candidate_false_alarms": 2}}
    assert (out / "divide-by-zero-adversarial.md").read_text().startswith("F1 HIGH")
    # The lens ran in a tree at each case head, with the rendered prompt on stdin.
    log = (tmp_path / "lens.py.log").read_text().split("\n")
    assert [line.split()[0] for line in log if line] == [repo["bug"], repo["bug"], repo["clean"]]
    assert all(line.endswith("True") for line in log if line)


def test_every_round_is_retired_and_every_tree_removed(repo, tmp_path) -> None:
    proc = _run(repo, _stub(tmp_path, "nothing found\n"))
    assert proc.returncode == 0, proc.stderr
    assert list(repo["scratch"].iterdir()) == []
    assert _git(repo["root"], "worktree", "list").count("\n") == 0
    summary = json.loads(proc.stdout)["summary"]
    assert set(summary) == {"adversarial", "correctness"}
    assert summary["correctness"]["confirmed_hits"] == 0


def test_a_failing_lens_command_is_exit_1_and_still_cleans_up(repo, tmp_path) -> None:
    script = tmp_path / "fail.py"
    script.write_text("import sys\nsys.stdin.read()\nsys.exit(3)\n")
    proc = _run(repo, f"{sys.executable} {script}", "--case", "divide-by-zero", "--lens", "adversarial")
    assert proc.returncode == 1
    assert "exited 3" in proc.stderr
    assert list(repo["scratch"].iterdir()) == []
    assert _git(repo["root"], "worktree", "list").count("\n") == 0


def test_an_empty_report_is_a_failed_case_not_a_clean_one(repo, tmp_path) -> None:
    script = tmp_path / "silent.py"
    script.write_text("import sys\nsys.stdin.read()\nsys.stdout.write('  \\n')\n")
    proc = _run(repo, f"{sys.executable} {script}", "--case", "a-clean-note", "--lens", "adversarial")
    assert proc.returncode == 1 and "printed no report" in proc.stderr
    assert list(repo["scratch"].iterdir()) == []


@pytest.mark.parametrize("edit, message", [
    (lambda t, r: t.replace(r["bug"], r["bug"][:12], 1), "full 40-hex sha"),
    (lambda t, r: t.replace(r["bug"], "f" * 40, 1), "is not a commit"),
    (lambda t, r: t.replace("id: unconfirmed-case", "id: divide-by-zero"), "unique"),
    (lambda t, r: t.replace("lines: [2, 2]", "lines: [3, 2]"), "start <= end"),
    (lambda t, r: t.replace("review-eval-cases-v1", "v0"), "schema"),
])
def test_a_malformed_case_file_is_refused(repo, tmp_path, edit, message) -> None:
    repo["cases"].write_text(edit(repo["cases"].read_text(), repo))
    proc = _run(repo, _stub(tmp_path, ""))
    assert proc.returncode == 2 and message in proc.stderr
    assert list(repo["scratch"].iterdir()) == []


def test_unknown_lenses_and_cases_are_refused(repo, tmp_path) -> None:
    assert "security" in _run(repo, _stub(tmp_path, ""), "--lens", "security").stderr
    assert "no such case" in _run(repo, _stub(tmp_path, ""), "--case", "nope").stderr


def test_the_lens_tree_holds_only_the_case_history_and_a_neutral_branch(repo, tmp_path) -> None:
    """The fix, the clean commit after the bug and the case file are not reachable."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import subprocess, sys\n"
        "prompt = sys.stdin.read()\n"
        "def git(*a):\n"
        "    return subprocess.run(['git', *a], capture_output=True, text=True)\n"
        f"later = git('cat-file', '-e', {repo['clean']!r}).returncode == 0\n"
        "refs = git('for-each-ref').stdout.strip()\n"
        "fetched = git('rev-parse', '-q', '--verify', 'FETCH_HEAD').returncode == 0\n"
        "branch = [l for l in prompt.splitlines() if 'Branch:' in l][0]\n"
        "print(f'later={later} refs={refs!r} fetched={fetched} {branch}')\n"
    )
    proc = _run(repo, f"{sys.executable} {probe}", "--lens", "adversarial", out=tmp_path / "out")
    assert proc.returncode == 0, proc.stderr
    report = (tmp_path / "out" / "divide-by-zero-adversarial.md").read_text()
    assert report.startswith("later=False refs='' fetched=False"), report
    assert "review-eval/case" in report and "divide-by-zero" not in report
    clean = (tmp_path / "out" / "a-clean-note-adversarial.md").read_text()
    assert "review-eval/case" in clean


def test_the_prompt_pins_the_preflight_checker_at_the_kit_revision(repo, tmp_path) -> None:
    """A historical head predates the checker, so the eval always names its own revision."""
    case = {"base": repo["base"], "head": repo["bug"], "id": "divide-by-zero"}
    args = review_eval.prompt_args(repo["root"], case, "adversarial", "claude", tmp_path, "c" * 40)
    assert args[args.index("--preflight-rev") + 1] == "c" * 40
    assert args[args.index("--branch") + 1] == review_eval.BRANCH


def test_the_prompt_withholds_the_kit_checkout(repo, tmp_path) -> None:
    """A local origin would name the checkout holding the fix commits and the case file."""
    _git(repo["root"], "config", "remote.origin.url", str(repo["root"]))
    probe = tmp_path / "probe.py"
    probe.write_text("import sys\nsys.stdout.write(sys.stdin.read())\n")
    proc = _run(repo, f"{sys.executable} {probe}", "--lens", "adversarial", "--case", "divide-by-zero",
                out=tmp_path / "out")
    assert proc.returncode == 0, proc.stderr
    prompt = (tmp_path / "out" / "divide-by-zero-adversarial.md").read_text()
    assert "- **Repo:** withheld by the reviewer eval" in prompt
    assert str(repo["root"]) not in prompt


def test_an_absolute_citation_is_recorded_by_its_path_in_the_lens_tree() -> None:
    found = review_eval.citations("see /tmp/r/lens-adversarial-abc1234/scripts/x.py:3")
    assert found == [{"path": "scripts/x.py", "lines": [3, 3], "number": None}]


@pytest.mark.parametrize("cited, path", [
    # A `.` segment is dropped and a `..` inside the tree resolved (#1180).
    ("/r/lens-x-abc1234/./bug.py:2", "bug.py"),
    ("/r/lens-x-abc1234/sub/../bug.py:2", "bug.py"),
    ("./scripts/x.py:2", "scripts/x.py"),
    # The last lens-tree segment is the tree, so a nested tree's name is not a path.
    ("/r/lens-a-abc1234/x/lens-b-def5678/bug.py:2", "bug.py"),
    # A path that climbs out of the tree is not a citation of it, relative or absolute.
    ("../kit/bug.py:2", None),
    ("x/../../bug.py:2", None),
    ("/r/lens-x-abc1234/../../bug.py:2", None),
])
def test_a_cited_path_is_normalised_before_it_is_matched(cited, path) -> None:
    found = review_eval.citations(f"see {cited} here")
    assert [c["path"] for c in found] == ([path] if path else [])


def test_the_lens_tree_pattern_takes_the_short_sha_the_runner_names_trees_with() -> None:
    sha = "0123456789abcdef0123456789abcdef01234567"
    named = f"/r/lens-adversarial-{sha[:review_eval.SHORT_SHA]}/bug.py:2"
    assert [c["path"] for c in review_eval.citations(named)] == ["bug.py"]
    for length in (review_eval.SHORT_SHA - 1, review_eval.SHORT_SHA + 1):
        assert review_eval.citations(f"/r/lens-adversarial-{sha[:length]}/bug.py:2") == []


def test_section_matching_stays_linear_on_long_whitespace() -> None:
    import time
    start = time.monotonic()
    review_eval.findings_text("## executed" + " " * 200_000 + "x\n" + "**a" + " " * 200_000 + "\n")
    assert time.monotonic() - start < 5


def test_a_hit_on_an_unconfirmed_case_is_not_a_confirmed_hit(repo, tmp_path) -> None:
    proc = _run(repo, _stub(tmp_path, "F1 LOW: bug.py:3 dead code\n"), "--lens", "adversarial")
    assert proc.returncode == 0, proc.stderr
    summary = json.loads(proc.stdout)["summary"]["adversarial"]
    assert (summary["confirmed_hits"], summary["unconfirmed_hits"]) == (0, 1)


def test_a_repeated_lens_runs_once(repo, tmp_path) -> None:
    proc = _run(repo, _stub(tmp_path, "nothing\n"), "--lens", "adversarial", "--lens", "adversarial",
                "--case", "divide-by-zero")
    assert proc.returncode == 0, proc.stderr
    assert len(json.loads(proc.stdout)["results"]) == 1


def test_nothing_the_lens_started_outlives_it(repo, tmp_path) -> None:
    marker = tmp_path / "late"
    script = tmp_path / "spawn.py"
    script.write_text(
        "import subprocess, sys\nsys.stdin.read()\n"
        f"subprocess.Popen(['sh', '-c', 'sleep 1; touch {marker}'], stdin=subprocess.DEVNULL,\n"
        "                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\nprint('done')\n")
    proc = _run(repo, f"{sys.executable} {script}", "--lens", "adversarial", "--case", "divide-by-zero")
    assert proc.returncode == 0, proc.stderr
    subprocess.run(["sleep", "2"], check=True)
    assert not marker.exists()


def test_a_descendant_that_ignores_sigterm_does_not_outlive_the_lens(tmp_path) -> None:
    """The group is killed with SIGKILL, which a descendant cannot ignore (#1508).

    The descendant, not the leader, ignores SIGTERM: ``proc.kill()`` sends the
    leader SIGKILL whatever the group got. It writes its pid only once its trap is
    set, and the lens waits for that, so SIGTERM never finds it untrapped. It holds
    none of the lens's output, so the run ends normally rather than time out.
    """
    pid_file = tmp_path / "descendant.pid"
    script = tmp_path / "lens.py"
    script.write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        "sys.stdin.read()\n"
        f"pid_file = Path({str(pid_file)!r})\n"
        "subprocess.Popen(['sh', '-c', 'trap \"\" TERM; echo $$ > \"$0\"; while :; do sleep 1; done',\n"
        "                  str(pid_file)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,\n"
        "                 stderr=subprocess.DEVNULL)\n"
        "deadline = time.monotonic() + 10\n"
        "while time.monotonic() < deadline and not (pid_file.exists() and pid_file.read_text().strip()):\n"
        "    time.sleep(0.01)\n"
        "print('done')\n",
        encoding="utf-8")
    done = review_eval._run_lens([sys.executable, str(script)], tmp_path, "finding\n", timeout=30)
    assert done.returncode == 0 and pid_file.read_text().strip(), done.stderr
    pid = int(pid_file.read_text().strip())
    try:
        deadline = time.monotonic() + 5
        state = "?"
        while time.monotonic() < deadline:
            state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True,
                                   text=True).stdout.strip()
            if not state or state.startswith("Z"):
                break
            time.sleep(0.05)
        assert not state or state.startswith("Z"), f"descendant {pid} outlived the lens: {state}"
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def test_a_lens_that_overruns_its_timeout_is_stopped_and_cleaned_up(repo, tmp_path) -> None:
    script = tmp_path / "slow.py"
    # Its child holds the lens's output too, and goes with the group.
    script.write_text("import subprocess, sys, time\nsys.stdin.read()\n"
                      "subprocess.Popen(['sleep', '60'])\ntime.sleep(60)\n")
    proc = _run(repo, f"{sys.executable} {script}", "--lens", "adversarial", "--case", "divide-by-zero",
                "--timeout", "1")
    assert proc.returncode == 1 and "timed out" in proc.stderr and "left its group" not in proc.stderr
    assert list(repo["scratch"].iterdir()) == []


def _kills_recording_leader_state(monkeypatch) -> list[bool]:
    """Record, at each group kill, whether the group's leader was still unreaped.

    Asked of `ps`, which lists a process, a zombie included, until it is reaped; not
    of `os.waitid`, which macOS's Python lacks before 3.13.
    """
    unreaped: list[bool] = []
    kill = review_eval._kill_group

    def recording(pgid: int) -> None:
        listed = subprocess.run(["ps", "-o", "pid=", "-p", str(pgid)], capture_output=True, text=True)
        unreaped.append(listed.stdout.strip() == str(pgid))
        kill(pgid)

    monkeypatch.setattr(review_eval, "_kill_group", recording)
    return unreaped


# Each way `_exited_unreaped` can observe the exit that this platform's Python offers.
EXIT_OBSERVERS = [pytest.param(name, marks=pytest.mark.skipif(not available, reason=f"no {name} here"))
                  for name, available in (("waitid", hasattr(os, "waitid")),
                                          ("kqueue", hasattr(select, "kqueue")))]


def _observe_exit_with(monkeypatch, observer: str) -> None:
    if observer == "kqueue" and hasattr(os, "waitid"):
        monkeypatch.delattr(os, "waitid")


@pytest.mark.parametrize("observer", EXIT_OBSERVERS)
def test_every_group_kill_is_sent_while_the_leader_still_holds_the_group_id(
        monkeypatch, tmp_path, observer) -> None:
    """Once the leader is reaped, its pid, and so the group id, can be reused (#1172)."""
    _observe_exit_with(monkeypatch, observer)
    unreaped = _kills_recording_leader_state(monkeypatch)
    lens = [sys.executable, "-c", "import sys; t = sys.stdin.read(); print(t.upper()); "
            "print('note', file=sys.stderr); sys.exit(3)"]
    done = review_eval._run_lens(lens, tmp_path, "finding\n", timeout=30)
    assert (done.returncode, done.stdout, done.stderr) == (3, "FINDING\n\n", "note\n")
    assert unreaped and all(unreaped)


@pytest.mark.parametrize("observer", EXIT_OBSERVERS)
def test_a_timed_out_lens_is_killed_while_the_leader_still_holds_the_group_id(
        monkeypatch, tmp_path, observer) -> None:
    _observe_exit_with(monkeypatch, observer)
    unreaped = _kills_recording_leader_state(monkeypatch)
    lens = [sys.executable, "-c", "import sys, time; sys.stdin.read(); time.sleep(60)"]
    with pytest.raises(subprocess.TimeoutExpired):
        review_eval._run_lens(lens, tmp_path, "finding\n", timeout=1)
    assert len(unreaped) == 2 and all(unreaped)


@pytest.mark.parametrize("observer", EXIT_OBSERVERS)
def test_a_lens_that_closes_its_output_and_keeps_running_times_out(monkeypatch, tmp_path, observer) -> None:
    """The observer's "not exited yet" answer: closed pipes alone are not a finished run."""
    _observe_exit_with(monkeypatch, observer)
    lens = [sys.executable, "-c", "import os, sys, time; sys.stdin.read(); os.close(1); os.close(2); "
            "time.sleep(60)"]
    with pytest.raises(subprocess.TimeoutExpired):
        review_eval._run_lens(lens, tmp_path, "finding\n", timeout=1)


@pytest.mark.skipif(not hasattr(select, "kqueue"), reason="no kqueue here")
@pytest.mark.parametrize(("code", "outcome"), [(errno.ESRCH, True), (errno.EPERM, review_eval.RunError)])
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
        assert review_eval._exited_unreaped(os.getpid(), 1) is True
    else:
        with pytest.raises(outcome, match="could not watch"):
            review_eval._exited_unreaped(os.getpid(), 1)


def test_a_thread_that_cannot_start_still_stops_and_reaps_the_lens(monkeypatch, tmp_path) -> None:
    unreaped = _kills_recording_leader_state(monkeypatch)
    leaders: list[int] = []
    popen = subprocess.Popen

    def recording_popen(*args, **kwargs):
        proc = popen(*args, **kwargs)
        leaders.append(proc.pid)
        return proc

    def refusing_start(self) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(review_eval.subprocess, "Popen", recording_popen)
    monkeypatch.setattr(review_eval.threading.Thread, "start", refusing_start)
    lens = [sys.executable, "-c", "import sys, time; sys.stdin.read(); time.sleep(60)"]
    with pytest.raises(RuntimeError, match="can't start"):
        review_eval._run_lens(lens, tmp_path, "finding\n", timeout=30)
    assert unreaped == [True]
    listed = subprocess.run(["ps", "-o", "pid=", "-p", str(leaders[0])], capture_output=True, text=True)
    assert listed.stdout.strip() == ""


def test_without_a_way_to_observe_the_exit_unreaped_the_run_stops_and_the_group_goes(
        monkeypatch, tmp_path) -> None:
    for module, name in ((os, "waitid"), (select, "kqueue")):
        if hasattr(module, name):
            monkeypatch.delattr(module, name)
    unreaped = _kills_recording_leader_state(monkeypatch)
    lens = [sys.executable, "-c", "import sys; sys.stdin.read()"]
    with pytest.raises(review_eval.RunError, match="without reaping"):
        review_eval._run_lens(lens, tmp_path, "finding\n", timeout=30)
    assert unreaped == [True]


def test_a_lens_that_never_reads_its_prompt_still_returns(tmp_path) -> None:
    """A prompt larger than the pipe buffer, left unread, does not hang the runner."""
    lens = [sys.executable, "-c", "print('early')"]
    done = review_eval._run_lens(lens, tmp_path, "x" * 1_000_000, timeout=30)
    assert (done.returncode, done.stdout) == (0, "early\n")


def test_a_lens_that_escapes_its_group_leaves_the_round_unretired(repo, tmp_path, monkeypatch, capsys) -> None:
    """A process that left the group cannot be killed with it: the round is not called finished."""
    script = tmp_path / "escape.py"
    script.write_text(
        "import subprocess, sys, time\nsys.stdin.read()\n"
        "child = subprocess.Popen(['sleep', '60'], start_new_session=True)\n"
        f"open({str(tmp_path / 'escaped.pid')!r}, 'w').write(str(child.pid))\ntime.sleep(60)\n")
    monkeypatch.setattr(review_eval, "DRAIN_SECONDS", 1)
    try:
        code = review_eval.main([
            "--root", str(repo["root"]), "--cases", str(repo["cases"]), "--runtime", "claude",
            "--lens-command", f"{sys.executable} {script}", "--scratch-root", str(repo["scratch"]),
            "--lens", "adversarial", "--case", "divide-by-zero", "--timeout", "1"])
    finally:
        pid = tmp_path / "escaped.pid"
        if pid.exists():
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid.read_text()), signal.SIGKILL)
    assert code == 1
    assert "left its group" in capsys.readouterr().err
    assert len(list(repo["scratch"].iterdir())) == 1


@pytest.mark.parametrize("path", ["notes.md", "scripts/untracked.py"])
def test_a_dirty_kit_checkout_is_refused(repo, tmp_path, path) -> None:
    """kit_revision must name what produced the score, and a lens's focus is read from the tree."""
    (repo["root"] / path).write_text("an uncommitted edit\n")
    out = tmp_path / "out"
    out.mkdir()
    (out / "result.json").write_text('{"complete": true}\n')  # an earlier run's
    proc = _run(repo, _stub(tmp_path, ""), out=out)
    assert proc.returncode == 2 and "uncommitted" in proc.stderr
    assert list(repo["scratch"].iterdir()) == []
    assert not (out / "result.json").exists()


def test_engines_run_from_another_checkout_are_recorded(repo, tmp_path) -> None:
    proc = _run(repo, _stub(tmp_path, "nothing\n"), "--lens", "adversarial", "--case", "divide-by-zero")
    assert proc.returncode == 0, proc.stderr
    engine = json.loads(proc.stdout)["engine_checkout"]
    assert engine["revision"] == _git(REPO_ROOT, "rev-parse", "HEAD")
    assert isinstance(engine["dirty"], bool)


def test_a_run_that_stops_keeps_what_it_scored(repo, tmp_path) -> None:
    script = tmp_path / "late-fail.py"
    script.write_text(
        "import subprocess, sys\nsys.stdin.read()\n"
        "head = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()\n"
        f"print('nothing found')\nsys.exit(3 if head == {repo['clean']!r} else 0)\n")
    out = tmp_path / "out"
    proc = _run(repo, f"{sys.executable} {script}", "--lens", "adversarial", out=out)
    assert proc.returncode == 1 and proc.stdout == ""
    result = json.loads((out / "result.json").read_text())
    assert result["complete"] is False and "exited 3" in result["failure"]
    assert [r["case"] for r in result["results"]] == ["divide-by-zero", "unconfirmed-case"]


def test_a_refused_invocation_still_drops_a_stale_result(repo, tmp_path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "result.json").write_text('{"complete": true}\n')
    proc = _run(repo, _stub(tmp_path, ""), "--lens", "nosuch", out=out)
    assert proc.returncode == 2 and not (out / "result.json").exists()


def test_a_lens_writing_bytes_that_are_not_utf8_is_still_scored(repo, tmp_path) -> None:
    script = tmp_path / "bytes.py"
    script.write_text("import sys\nsys.stdin.read()\nsys.stdout.buffer.write(b'F1 LOW: bug.py:2 \\xff\\xfe\\n')\n")
    proc = _run(repo, f"{sys.executable} {script}", "--lens", "adversarial", "--case", "divide-by-zero")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["results"][0]["hit"] is True


def test_any_error_keeps_what_was_scored(repo, tmp_path, monkeypatch) -> None:
    calls = []
    real = review_eval._isolated_tree

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("disk full")
        return real(*args, **kwargs)

    monkeypatch.setattr(review_eval, "_isolated_tree", flaky)
    out = tmp_path / "out"
    code = review_eval.main([
        "--root", str(repo["root"]), "--cases", str(repo["cases"]), "--runtime", "claude",
        "--lens-command", _stub(tmp_path, "nothing\n"), "--scratch-root", str(repo["scratch"]),
        "--lens", "adversarial", "--out", str(out)])
    assert code == 1
    result = json.loads((out / "result.json").read_text())
    assert result["complete"] is False and "disk full" in result["failure"]
    assert [r["case"] for r in result["results"]] == ["divide-by-zero"]


def test_a_round_sweep_keeps_is_a_failed_run(repo, tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(review_eval.sweep_scratch, "finish_review_round",
                        lambda record, *a, **k: review_eval.sweep_scratch.Outcome(record["path"], "kept", "held"))
    code = review_eval.main([
        "--root", str(repo["root"]), "--cases", str(repo["cases"]), "--runtime", "claude",
        "--lens-command", _stub(tmp_path, "nothing\n"), "--scratch-root", str(repo["scratch"]),
        "--lens", "adversarial", "--case", "divide-by-zero"])
    assert code == 1 and "review round kept" in capsys.readouterr().err


@pytest.mark.parametrize("report, count", [
    ("F1 LOW: a.py:1 x\nF2 LOW: b.py:2 y\n", 2),
    # An unnumbered report is counted by its distinct citations, not read as silent.
    ("Finding: x.py:3 bad\n2. y.py:4 bad\nagain x.py:3\n", 2),
    ("nothing found\n", 0),
    # Only a line that opens with F<n> numbers a finding.
    ("F1 LOW: a.py:1 x\nas F1 says, and F2 of the contract\n", 1),
    ("F1 LOW: a.py:1 x\n## Verified clean\nF2 checked b.py:2\n", 1),
    # A body line that opens with another finding's number opens no finding (#1182).
    ("F1 LOW: a.py:1 x\nF3 is the same class, see a.py:1\n", 1),
    ("### F1 — HIGH\n**F2: stale**\n- F3 (low) x\nF4\n1. **F5** y\nF6 and F7 agree\n", 5),
])
def test_clean_case_findings_are_counted_even_unnumbered(report, count) -> None:
    assert review_eval.score_clean(report)["candidate_false_alarms"] == count


@pytest.mark.parametrize("report, hit", [
    ("see bug.py:1-2", True),
    # A citation as wide as a file is not a finding.
    ("see bug.py:1-99999", False),
    ("see src/bug.py:2", True),
    ("see bug.py:3", False),
    ("see other.py:2", False),
    ("bug.py line 2, no citation", False),
    ("see bug.py:L2", True),
    # Codex cites a file in its tree by absolute path, often as a link target.
    ("[guard](/private/tmp/claude-502/-Users-x-kit/review-1/lens-adversarial-abc1234/bug.py:2) fails", True),
    ("see /tmp/r/lens-adversarial-abc1234/other.py:2", False),
    # An absolute path outside the lens's tree may be the kit checkout's fixed copy.
    ("see /home/user/agentic-dev-kit/bug.py:2", False),
    ("see /r/lens-adversarial-abc1234/../../bug.py:2", False),
    ("see ../kit/bug.py:2", False),
    # A line the lens checked and cleared is not a finding.
    ("## Verified clean\n- bug.py:2 reviewed, no issue\n\nNo findings.", False),
    ("**What I reviewed**\nbug.py:2\n**F1 (HIGH): divides by zero**\nbug.py:2", True),
    # A finding whose title names a report section is still a finding.
    ("### F1 (LOW): a mutation survives\nbug.py:2", True),
    ("### Finding 1 — Executed check ignored\nbug.py:2", True),
    # A finding listed after the contract's opening section needs no heading of its own.
    ("## What I reviewed\n- bug.py:2 read\n\nF1 HIGH bug.py:2 divides by zero", True),
    ("## What I reviewed\n- bug.py:2 read\n\n- F1: bug.py:2 divides by zero", True),
    ("## What I reviewed\n- bug.py:2 read\n\n1. **F1** bug.py:2 divides by zero", True),
    # A bold lead-in is body text, and a comment in fenced code is not a heading.
    ("**bug.py:2** — divides by zero, executed on every call", True),
    ("**Verified clean:** bug.py:2 cleared", False),
    ("**Executed** pytest at bug.py:2 passes", False),
    ("- **Verified clean:** bug.py:2 cleared", False),
    ("> **Verified clean:** bug.py:2 cleared", False),
    ("__Verified clean:__ bug.py:2 cleared", False),
    ("## Verified clean (what I executed)\n- bug.py:2 fine", False),
    ("### Mutation and verification\n- deleting bug.py:2 fails a test", False),
    # A section name opening a finding's title does not make it a section.
    ("**Mutation of shared state in bug.py:2** — aliasing", True),
    ("**Executed path skips guard** bug.py:2 divides by zero", True),
    # A heading opening with a section name is that section, whatever follows the name.
    ("## Mutation test\n- bug.py:2 cleared", False),
    ("## Executed commands\n- bug.py:2 cleared", False),
    ("## Routes allowed and refused\n- bug.py:2 cleared", False),
    ("**Verified clean — what I checked**\n- bug.py:2 cleared", False),
    # An evidence label inside a finding drops its own line, not the finding.
    ("F1 HIGH divides by zero\n**Executed:** ran it\nbug.py:2 raises ZeroDivisionError", True),
    ("**Verified clean:** a.py:1\n\n**bug.py:2** — divides by zero", True),
    ("### F1\nother.py:1\n```sh\n# mutation executed here\n```\nbug.py:2 divides by zero", True),
    # A backtick in a backtick fence's info string opens no fence, so the heading is one.
    ("``` a`b\n## Verified clean\n- bug.py:2 cleared", False),
    # A fence behind a list marker hides its heading-shaped lines.
    ("- ```\n  ## Verified clean\n  ```\nF1 HIGH bug.py:2 divides by zero", True),
    ("- ```\n  ## Verified clean\n  bug.py:2 fails\n  ```", True),
    # A comment's lines are not headings, and a fence spelled in one opens nothing.
    ("<!--\n## Verified clean\n-->\nbug.py:2 divides by zero", True),
    ("<!--\n```\n-->\n## Verified clean\n- bug.py:2 cleared", False),
    # A fence ending opens a paragraph, so a finding after it leaves the cleared
    # section (#1598's round-3 F3, M17): at a closer, and at a line left of a list
    # item's column after a blank line inside the item's fence.
    ("## Verified clean\n```\nx\n```\nF1 HIGH bug.py:2 divides by zero", True),
    ("## Verified clean\n- ```\n\nF1 HIGH bug.py:2 divides by zero", True),
    # An unclosed comment that starts its line runs to the end: no heading after it.
    ("<!--\n## Verified clean\n- bug.py:2 cleared", True),
    # A `<!--` in the middle of a line hides nothing here (#1598's F5, E3).
    ("note <!-- x\n## Verified clean\n- bug.py:2 cleared", False),
])
def test_a_hit_needs_an_overlapping_citation(report, hit) -> None:
    case = {"findings": [{"path": "bug.py", "lines": [2, 2]}]}
    assert review_eval.score_bug(report, case)["hit"] is hit


def _verifier(tmp_path: Path, body: str) -> str:
    """A verifier that records where it ran and which lens reports it was handed."""
    path = tmp_path / "verifier.py"
    log = tmp_path / "verifier.py.log"
    path.write_text(
        "import subprocess, sys\n"
        "prompt = sys.stdin.read()\n"
        "head = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()\n"
        f"open({str(log)!r}, 'a').write(head + ' ' + prompt.split('Lenses reporting: ')[1].split('\\n')[0].rstrip('.') + '\\n')\n"
        f"sys.stdout.write({body!r})\n"
    )
    return f"{sys.executable} {path}"


def test_a_refuted_finding_is_taken_out_of_the_after_verifier_score(repo, tmp_path) -> None:
    lens = _stub(tmp_path, "F1 HIGH: bug.py:2 divides by zero\nF2 LOW: notes.md:1 typo\n")
    verifier = _verifier(tmp_path, "Reviewed it.\n- **adversarial F1: refuted** — bug.py:2 is fine\n"
                                   "adversarial F2: confirmed — notes.md:1\n")
    out = tmp_path / "out"
    proc = _run(repo, lens, "--lens", "adversarial", "--verifier-command", verifier, out=out)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["verifier_command"] == verifier and result["reports_from"] is None
    by_case = {r["case"]: r for r in result["results"]}
    bug = by_case["divide-by-zero"]
    assert bug["hit"] is True and bug["hit_after_verifier"] is False
    assert bug["verdicts"] == {"F1": "refuted", "F2": "confirmed"}
    assert by_case["a-clean-note"]["candidate_false_alarms_after_verifier"] == 1
    summary = result["summary"]["adversarial"]
    assert summary["confirmed_hits"] == 1 and summary["confirmed_hits_after_verifier"] == 0
    assert summary["candidate_false_alarms"] == 2 and summary["candidate_false_alarms_after_verifier"] == 1
    assert summary["verdicts"] == {"confirmed": 3, "refuted": 3, "unverifiable": 0, "missing": 0}
    assert (out / "divide-by-zero-verifier.md").read_text().startswith("Reviewed it.")
    # The verifier ran once per case, at its head, handed that case's lens reports.
    log = (tmp_path / "verifier.py.log").read_text().split("\n")
    assert [line for line in log if line] == [f"{repo['bug']} adversarial", f"{repo['bug']} adversarial",
                                             f"{repo['clean']} adversarial"]
    assert list(repo["scratch"].iterdir()) == []


def test_reused_reports_are_verified_without_running_the_lenses(repo, tmp_path) -> None:
    lens = _stub(tmp_path, "F1 HIGH: bug.py:2 divides by zero\n")
    first = tmp_path / "first"
    assert _run(repo, lens, "--case", "divide-by-zero", out=first).returncode == 0
    lens_runs = (tmp_path / "lens.py.log").read_text()
    verifier = _verifier(tmp_path, "correctness F1: unverifiable — not checked\n")
    proc = subprocess.run(
        [sys.executable, str(ENGINE), "--root", str(repo["root"]), "--cases", str(repo["cases"]),
         "--runtime", "codex", "--reuse-reports", str(first), "--verifier-command", verifier,
         "--scratch-root", str(repo["scratch"]), "--case", "divide-by-zero"],
        capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "lens.py.log").read_text() == lens_runs
    result = json.loads(proc.stdout)
    assert result["lens_command"] is None and result["runtime"] == "codex"
    assert result["reports_from"] == {"dir": str(first), "run": {
        "runtime": "claude", "lens_command": lens, "kit_revision": repo["clean"], "complete": True}}
    by_lens = {r["lens"]: r for r in result["results"]}
    assert by_lens["adversarial"]["verdicts"] == {"F1": "missing"}
    assert by_lens["adversarial"]["hit_after_verifier"] is True
    assert by_lens["correctness"]["verdicts"] == {"F1": "unverifiable"}
    assert [line for line in (tmp_path / "verifier.py.log").read_text().split("\n") if line] == [
        f"{repo['bug']} adversarial, correctness"]


def test_a_failed_verifier_keeps_the_lens_scores_of_its_case(repo, tmp_path) -> None:
    script = tmp_path / "bad-verifier.py"
    script.write_text("import sys\nsys.stdin.read()\nsys.exit(3)\n")
    out = tmp_path / "out"
    proc = _run(repo, _stub(tmp_path, "F1 HIGH: bug.py:2 divides by zero\n"), "--case", "divide-by-zero",
                "--verifier-command", f"{sys.executable} {script}", out=out)
    assert proc.returncode == 1 and "divide-by-zero verifier: command exited 3" in proc.stderr
    result = json.loads((out / "result.json").read_text())
    assert result["complete"] is False
    assert [(r["lens"], r["hit"], "verdicts" in r) for r in result["results"]] == [
        ("adversarial", True, False), ("correctness", True, False)]
    assert "confirmed_hits_after_verifier" not in result["summary"]["adversarial"]
    assert list(repo["scratch"].iterdir()) == []


def test_reused_reports_must_all_be_there(repo, tmp_path) -> None:
    first = tmp_path / "first"
    first.mkdir()
    (first / "divide-by-zero-adversarial.md").write_text("F1 LOW: bug.py:2\n")
    (first / "divide-by-zero-correctness.md").write_text("  \n")
    base = [sys.executable, str(ENGINE), "--root", str(repo["root"]), "--cases", str(repo["cases"]),
            "--runtime", "claude", "--reuse-reports", str(first), "--scratch-root", str(repo["scratch"]),
            "--case", "divide-by-zero"]
    proc = subprocess.run(base, capture_output=True, text=True, check=False)
    assert proc.returncode == 2 and "divide-by-zero-correctness.md" in proc.stderr
    (first / "result.json").write_text("{}\n")
    proc = subprocess.run([*base, "--out", str(first)], capture_output=True, text=True, check=False)
    assert proc.returncode == 2 and "must not be the --reuse-reports" in proc.stderr
    assert (first / "result.json").exists()
    proc = subprocess.run([*base, "--lens-command", "true"], capture_output=True, text=True, check=False)
    assert proc.returncode == 2 and "not allowed with" in proc.stderr


def test_a_citation_is_attributed_to_the_finding_it_falls_under() -> None:
    report = ("Intro a.py:1\n### F1 HIGH\nsee b.py:2\n\nmore c.py:3\n- F3 LOW e.py:5\n**F2 LOW** d.py:4\n"
              "## Verified clean\nchecked f.py:6\n\nF4 LOW g.py:7\n")
    found = review_eval.citations(report)
    assert [(c["path"], c["number"]) for c in found] == [
        ("a.py", None), ("b.py", 1), ("c.py", 1), ("e.py", 3), ("d.py", 2), ("g.py", 4)]
    # Every number a citation carries is a finding the verdicts are read for.
    assert {c["number"] for c in found} - {None} <= set(review_eval.finding_numbers(report))


@pytest.mark.parametrize("verdict, hit", [("refuted", False), ("unverifiable", True), ("confirmed", True)])
def test_only_a_refuted_verdict_takes_a_hit_out(verdict, hit) -> None:
    entry = {"lens": "adversarial", "kind": "bug", "findings": [1],
             "matched_citations": [{"finding": 0, "path": "a.py", "lines": [1, 1], "number": 1}]}
    review_eval.apply_verdicts(entry, {("adversarial", 1): verdict})
    assert entry["hit_after_verifier"] is hit and entry["verdicts"] == {"F1": verdict}


def test_the_after_verifier_summary_waits_for_every_result_of_a_lens() -> None:
    verified = {"lens": "adversarial", "kind": "bug", "confirmed": True, "hit": True,
                "hit_after_verifier": False, "verdicts": {"F1": "refuted"}}
    unverified = {"lens": "adversarial", "kind": "bug", "confirmed": True, "hit": True}
    summary = review_eval.summarize([verified, unverified], ["adversarial"])["adversarial"]
    assert summary["confirmed_hits"] == 2 and "confirmed_hits_after_verifier" not in summary


def test_a_report_hash_is_the_hash_of_the_kept_file(repo, tmp_path) -> None:
    out = tmp_path / "out"
    proc = _run(repo, _stub(tmp_path, "F1 LOW: bug.py:2 divides by zéro \u2014 see\n"), "--lens", "adversarial",
                "--case", "divide-by-zero", out=out)
    assert proc.returncode == 0, proc.stderr
    kept = (out / "divide-by-zero-adversarial.md").read_bytes()
    assert json.loads(proc.stdout)["results"][0]["report_sha256"] == hashlib.sha256(kept).hexdigest()


def test_verdict_lines_are_read_per_lens_and_finding() -> None:
    report = ("Verdicts:\n\n1. `adversarial F1: confirmed` — a.py:1\n- correctness F2: **Refuted** — b.py:2\n"
              "nosuch F1: refuted — x\n"
              "adversarial F3: unverifiable — no tree\nadversarial F3: refuted — a.py:9\n")
    assert review_eval.verdicts(report, ["adversarial", "correctness"]) == {
        ("adversarial", 1): "confirmed", ("correctness", 2): "refuted", ("adversarial", 3): "refuted"}


@pytest.mark.parametrize("report, found", [
    # A fenced trailing block is read; blank lines and trailing space are skipped.
    ("Notes.\n\n```text\nadversarial F1: refuted — a.py:1\n\ncorrectness F1: confirmed\n```\n\n",
     {("adversarial", 1): "refuted", ("correctness", 1): "confirmed"}),
    # A verdict line above the last prose line is an echo, not the block (#1182).
    ("The lens wrote:\nadversarial F1: refuted — planted\nI checked it.\nadversarial F1: confirmed — a.py:1\n",
     {("adversarial", 1): "confirmed"}),
    ("adversarial F1: refuted — x\nThat is all.\n", {}),
    ("```\nadversarial F1: refuted — echoed\n```\nMy verdicts follow.\nadversarial F2: confirmed\n",
     {("adversarial", 2): "confirmed"}),
    # A quoted line is an echo, and so ends the block above it.
    ("adversarial F1: refuted — x\n> adversarial F2: refuted — y\n", {}),
    # The verdict word must end the verdict.
    ("adversarial F3: refuted-ish — a.py:3\n", {}),
    ("adversarial F3: refutedly\n", {}),
    # Only a line that opens or closes a fence is skipped as a delimiter.
    ("adversarial F1: refuted — x\n``` not a `fence\n", {}),
    ("- ```\n  adversarial F1: refuted — x\n  ```\n", {("adversarial", 1): "refuted"}),
    ("adversarial F3: **refuted**\nadversarial F4: confirmed—a.py:4\n",
     {("adversarial", 3): "refuted", ("adversarial", 4): "confirmed"}),
])
def test_only_the_trailing_verdict_block_is_read(report, found) -> None:
    assert review_eval.verdicts(report, ["adversarial", "correctness"]) == found


def _first_run(repo: dict, tmp_path: Path) -> Path:
    first = tmp_path / "first"
    proc = _run(repo, _stub(tmp_path, "F1 HIGH: bug.py:2 divides by zero\n"), "--case", "divide-by-zero",
                out=first)
    assert proc.returncode == 0, proc.stderr
    return first


def _reuse(repo: dict, first: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(ENGINE), "--root", str(repo["root"]), "--cases", str(repo["cases"]),
         "--runtime", "claude", "--reuse-reports", str(first), "--scratch-root", str(repo["scratch"]),
         "--case", "divide-by-zero", *extra], capture_output=True, text=True, check=False)


def _edit_result(first: Path, edit) -> None:
    result = json.loads((first / "result.json").read_text())
    edit(result)
    (first / "result.json").write_text(json.dumps(result))


@pytest.mark.parametrize("change, message", [
    (lambda first: (first / "result.json").unlink(), "no readable result.json"),
    (lambda first: (first / "result.json").write_text('{"schema": "other"}'), "is not a review-eval-result-v1"),
    # A report edited since the run that scored it.
    (lambda first: (first / "divide-by-zero-adversarial.md").write_text("F1 LOW: notes.md:1\n"),
     "divide-by-zero-adversarial.md (changed since that run scored it)"),
    # A run that stopped before scoring this lens.
    (lambda first: _edit_result(first, lambda r: r.update(
        results=[e for e in r["results"] if e["lens"] != "correctness"], complete=False)),
     "divide-by-zero-correctness.md (not scored by that run)"),
    # Reports scored at another head of the same case id.
    (lambda first: _edit_result(first, lambda r: [e.update(head="0" * 40) for e in r["results"]]),
     "(scored at head 000000000000"),
    # A run from before results recorded the head is matched by the case file's hash.
    (lambda first: _edit_result(first, lambda r: [r.update(cases_sha256="0" * 64)]
                                + [e.pop("head") for e in r["results"]]),
     "(that run read a different case file)"),
])
def test_reused_reports_must_be_the_runs_own(repo, tmp_path, change, message) -> None:
    first = _first_run(repo, tmp_path)
    change(first)
    proc = _reuse(repo, first)
    assert proc.returncode == 2 and message in proc.stderr, proc.stderr
    assert list(repo["scratch"].iterdir()) == []


def test_a_run_without_recorded_heads_is_reused_on_the_same_case_file(repo, tmp_path) -> None:
    first = _first_run(repo, tmp_path)
    _edit_result(first, lambda r: [e.pop("head") for e in r["results"]])
    proc = _reuse(repo, first, "--out", str(tmp_path / "second"))
    assert proc.returncode == 0, proc.stderr
    second = tmp_path / "second"
    for name in ("divide-by-zero-adversarial.md", "divide-by-zero-correctness.md"):
        assert (second / name).read_bytes() == (first / name).read_bytes()
    hashes = {r["lens"]: r["report_sha256"] for r in json.loads(proc.stdout)["results"]}
    assert hashes["adversarial"] == hashlib.sha256((first / "divide-by-zero-adversarial.md").read_bytes()).hexdigest()


def test_a_citation_under_no_finding_number_is_never_taken_out() -> None:
    entry = {"lens": "adversarial", "kind": "bug", "findings": [1],
             "matched_citations": [{"finding": 0, "path": "a.py", "lines": [1, 1], "number": None}]}
    review_eval.apply_verdicts(entry, {("adversarial", 1): "refuted"})
    assert entry["hit_after_verifier"] is True
    clean = {"lens": "adversarial", "kind": "clean", "findings": [], "candidate_false_alarms": 2}
    review_eval.apply_verdicts(clean, {("adversarial", 1): "refuted"})
    assert clean["candidate_false_alarms_after_verifier"] == 2 and clean["verdicts"] == {}


def test_the_shipped_case_set_names_the_issues_the_ticket_requires() -> None:
    """#1156's acceptance: at least #19, #23 and #95, each with a confirmation."""
    data = review_eval.load_config(REPO_ROOT / review_eval.CASES)
    sources = {case["source"]: case for case in data["bug_cases"]}
    for issue in ("#19", "#23", "#95"):
        assert issue in sources and sources[issue]["confirmed"].strip(), issue
        for finding in sources[issue]["findings"]:
            assert finding["path"] and finding["lines"][0] <= finding["lines"][1]


def test_git_reads_the_named_repository_despite_an_inherited_git_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_git` runs through the shared runner without inherited `GIT_*` variables."""
    clean = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    repos = {}
    for name in ("named", "other"):
        root = tmp_path / name
        root.mkdir()
        for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q",
                                      "--allow-empty", "-m", name]):
            subprocess.run(["git", *args], cwd=root, env=clean, check=True, capture_output=True)
        repos[name] = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, env=clean, check=True,
                                     capture_output=True, text=True).stdout.strip()
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "other" / ".git"))
    assert review_eval._git(tmp_path / "named", "rev-parse", "HEAD") == repos["named"]


def test_a_git_call_that_overruns_its_timeout_is_a_run_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "git").write_text("#!/bin/sh\nexec sleep 30\n", encoding="utf-8")
    (shim / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(review_eval.RunError, match=r"git status timed out after 1s"):
        review_eval._git(tmp_path, "status", timeout=1)


def test_a_failed_git_call_keeps_its_message(tmp_path: Path) -> None:
    with pytest.raises(review_eval.RunError, match=r"^git rev-parse --verify absent failed: .+"):
        review_eval._git(tmp_path, "rev-parse", "--verify", "absent")


def test_a_failed_engine_keeps_its_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(review_eval, "ENGINE_DIR", tmp_path)
    (tmp_path / "broken.py").write_text("import sys\nsys.exit('rendering failed')\n", encoding="utf-8")
    with pytest.raises(review_eval.RunError, match=r"^broken\.py --a b failed: rendering failed$"):
        review_eval._run_engine("broken.py", ["--a", "b", "--c"], tmp_path)


def test_commit_exists_reads_the_named_repository_despite_an_inherited_git_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_commit_exists` reads the exit code through `run_result`, with `_git`'s environment."""
    clean = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    heads = {}
    for name in ("named", "other"):
        root = tmp_path / name
        root.mkdir()
        for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q",
                                      "--allow-empty", "-m", name]):
            subprocess.run(["git", *args], cwd=root, env=clean, check=True, capture_output=True)
        heads[name] = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, env=clean, check=True,
                                     capture_output=True, text=True).stdout.strip()
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "other" / ".git"))
    assert review_eval._commit_exists(tmp_path / "named", heads["named"])
    assert not review_eval._commit_exists(tmp_path / "named", heads["other"])


def test_the_isolated_tree_fetch_is_bounded_by_fetch_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def recording_git(root, *args, timeout=review_eval.GIT_TIMEOUT):
        calls.append((args[0], timeout))
        if args[0] == "fetch":
            raise review_eval.RunError("stop after the fetch")
        return ""

    monkeypatch.setattr(review_eval, "_git", recording_git)
    with pytest.raises(review_eval.RunError, match="stop after the fetch"):
        review_eval._isolated_tree(tmp_path, tmp_path / "tree", {"base": "b" * 40, "head": "c" * 40}, "d" * 40)
    assert calls == [("init", review_eval.GIT_TIMEOUT), ("fetch", review_eval.FETCH_TIMEOUT)]
    assert review_eval.FETCH_TIMEOUT > review_eval.GIT_TIMEOUT


def test_an_engine_render_is_bounded_by_engine_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def recording_run_stdout(argv, *, cwd, timeout, **_kwargs):
        seen["timeout"] = timeout
        return "rendered"

    monkeypatch.setattr(review_eval, "run_stdout", recording_run_stdout)
    assert review_eval._run_engine("panel_prompt.py", ["--lens", "x"], tmp_path) == "rendered"
    assert seen == {"timeout": review_eval.ENGINE_TIMEOUT}


def test_a_commit_check_git_cannot_answer_is_a_case_file_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A timed-out `cat-file -e` is not read as a missing commit, and it is bounded by `GIT_TIMEOUT`."""
    from subprocess_runner import CommandTimedOut

    seen = {}

    def timed_out(argv, *, cwd, timeout, **_kwargs):
        seen["timeout"] = timeout
        raise CommandTimedOut("git cat-file timed out after 30s")

    monkeypatch.setattr(review_eval, "run_result", timed_out)
    with pytest.raises(review_eval.EvalError, match=r"^could not check a+ in .*: git cat-file timed out after 30s$"):
        review_eval._commit_exists(tmp_path, "a" * 40)
    assert seen == {"timeout": review_eval.GIT_TIMEOUT}


def test_an_engine_that_times_out_is_a_run_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from subprocess_runner import CommandTimedOut

    def timed_out(*_args, **_kwargs):
        raise CommandTimedOut("panel_prompt.py timed out after 120s")

    monkeypatch.setattr(review_eval, "run_stdout", timed_out)
    with pytest.raises(review_eval.RunError, match=r"timed out after 120s"):
        review_eval._run_engine("panel_prompt.py", ["--lens", "x"], tmp_path)


def test_the_isolated_tree_blobs_land_in_the_tree_despite_an_inherited_git_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The preflight checker's blobs are read from `root` and written into `tree`.

    Under an inherited `GIT_DIR` naming another repository, the old calls read and
    wrote there instead, so the case tree lacked the blobs its prompt pins.
    """
    clean = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}

    def git(cwd: Path, *args: str, data: bytes | None = None) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@e", *args], cwd=cwd, env=clean,
                              input=data, check=True, capture_output=True).stdout.decode().strip()

    root = tmp_path / "root"
    engines = root / "scripts"
    (engines / "lib").mkdir(parents=True)
    (root / "config").mkdir()
    (root / "config" / "dev-model.yaml").write_text("paths:\n  engines: scripts\n", encoding="utf-8")
    (engines / "lib" / "kitconfig.py").write_text("# kitconfig at the kit revision\n", encoding="utf-8")
    (engines / "check_record_prose.py").write_text("# checker at the kit revision\n", encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "kit")
    kit_rev = git(root, "rev-parse", "HEAD")
    want = {name: git(root, "rev-parse", f"{kit_rev}:{name}")
            for name in ("scripts/lib/kitconfig.py", "scripts/check_record_prose.py")}
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    tree = tmp_path / "tree"

    def fake_git(where, *args, timeout=review_eval.GIT_TIMEOUT):
        # The real init, so `tree` is a repository; the fetch and checkout are
        # another test's subject.
        if args[0] == "init":
            git(where, "init", "-q")
        return str(where / ".git") if args[:2] == ("rev-parse", "--absolute-git-dir") else ""

    monkeypatch.setattr(review_eval, "_git", fake_git)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    review_eval._isolated_tree(root, tree, {"base": "b" * 40, "head": "c" * 40}, kit_rev)
    for oid in want.values():
        assert git(tree, "cat-file", "-t", oid) == "blob"
        assert subprocess.run(["git", "cat-file", "-e", oid], cwd=other, env=clean,
                              capture_output=True).returncode != 0


@pytest.mark.parametrize("failing", ["cat-file", "hash-object"])
def test_a_blob_copy_git_cannot_answer_is_a_run_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """Both blob-copy calls are bounded by GIT_TIMEOUT, and a timeout in either is a
    run error."""
    from subprocess_runner import CommandTimedOut, Completed

    seen = []

    def timed_out(argv, *, cwd, timeout, **_kwargs):
        seen.append((argv[1], timeout))
        if argv[1] == failing:
            raise CommandTimedOut(f"git {failing} timed out after 30s")
        return Completed(0, b"blob bytes", "")

    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "dev-model.yaml").write_text("paths:\n  engines: scripts\n", encoding="utf-8")
    tree = tmp_path / "tree"
    monkeypatch.setattr(review_eval, "_git", lambda where, *args, **_k: str(tree / ".git")
                        if args[:2] == ("rev-parse", "--absolute-git-dir") else "")
    monkeypatch.setattr(review_eval, "run_bytes", timed_out)
    with pytest.raises(review_eval.RunError, match=rf"^git {failing} timed out after 30s$"):
        review_eval._isolated_tree(tmp_path, tree, {"base": "b" * 40, "head": "c" * 40}, "d" * 40)
    calls = ["cat-file"] if failing == "cat-file" else ["cat-file", "hash-object"]
    assert seen == [(name, review_eval.GIT_TIMEOUT) for name in calls]


@pytest.mark.parametrize("failing", ["cat-file", "hash-object"])
def test_a_blob_copy_git_refuses_is_a_run_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    from subprocess_runner import Completed

    def git_answer(argv, *, cwd, timeout, **_kwargs):
        if argv[1] == failing:
            return Completed(128, b"", "fatal: refused")
        return Completed(0, b"blob bytes", "")

    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "dev-model.yaml").write_text("paths:\n  engines: scripts\n", encoding="utf-8")
    tree = tmp_path / "tree"
    monkeypatch.setattr(review_eval, "_git", lambda where, *args, **_k: str(tree / ".git")
                        if args[:2] == ("rev-parse", "--absolute-git-dir") else "")
    monkeypatch.setattr(review_eval, "run_bytes", git_answer)
    expected = {"cat-file": r"^scripts/lib/kitconfig\.py at d{12}: fatal: refused$",
                "hash-object": r"^could not store scripts/lib/kitconfig\.py in the case tree: fatal: refused$"}[failing]
    with pytest.raises(review_eval.RunError, match=expected):
        review_eval._isolated_tree(tmp_path, tree, {"base": "b" * 40, "head": "c" * 40}, "d" * 40)
