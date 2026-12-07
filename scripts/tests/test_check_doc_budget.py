"""`check_doc_budget.py`'s config handling.

These lived in `test_kitconfig.py`, which an adopter installs for the config
overlay guards. An adopter that declines this engine then had tests that ran
it, so they move here, with the engine they need (#1545).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _repo_layout import engine_dir  # noqa: E402

ENGINE_DIR = engine_dir(Path(__file__))


def test_check_doc_budget_handles_a_config_without_doc_budgets(tmp_path):
    """The config reader is fail-loud by design (KeyError with no default), so
    every engine that calls it must catch that too — otherwise a config missing
    an optional-looking section crashes with a traceback instead of the intended
    one-line error and exit 2. Caught post-merge on #16; the gap predated the
    switch to kitconfig (devmodel_config.get was equally fail-loud)."""
    cfg = tmp_path / "dev-model.yaml"
    cfg.write_text("kit:\n  version: 2\npaths:\n  handoff: docs/handoff.md\n", encoding="utf-8")
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(ENGINE_DIR / "check_doc_budget.py"), "--config", str(cfg)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2, result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    assert "doc_budgets" in result.stderr


def _run_doc_budget(tmp_path, config_text, *extra):
    (tmp_path / "AGENTS.md").write_text("one\ntwo\nthree\n", encoding="utf-8")
    cfg = tmp_path / "dev-model.yaml"
    cfg.write_text(config_text, encoding="utf-8")
    return subprocess.run(  # noqa: S603
        [sys.executable, str(ENGINE_DIR / "check_doc_budget.py"), "--root", str(tmp_path), "--config", str(cfg), *extra],
        capture_output=True,
        text=True,
        check=False,
    )


def test_check_doc_budget_accepts_an_entry_without_archive_and_prints_its_remedy(tmp_path):
    """#1176: an instruction file has no history file to sweep into, so its entry
    omits `archive:`. Over budget, the warning is its remedy, not an archive sweep."""
    config = 'doc_budgets:\n  - path: AGENTS.md\n    budget: 2\n    remedy: "fold rules under {budget} lines."\n'
    result = _run_doc_budget(tmp_path, config)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "⚠ AGENTS.md is 3 lines (budget ~2): fold rules under 2 lines."
    assert "archive" not in result.stdout

    # An entry that names an archive keeps the sweep warning beside the archive-less one.
    (tmp_path / "plan.md").write_text("a\nb\nc\n", encoding="utf-8")
    mixed = config + '  - path: plan.md\n    budget: 2\n    archive: history.md\n    remedy: "sweep"\n'
    both = _run_doc_budget(tmp_path, mixed)
    assert both.returncode == 0, both.stderr
    assert "plan.md" in both.stdout and "history.md" in both.stdout
    assert "fold rules under 2 lines" in both.stdout

    strict = _run_doc_budget(tmp_path, config, "--strict")
    assert strict.returncode == 1, strict.stderr

    under = _run_doc_budget(tmp_path, config.replace("budget: 2", "budget: 3"), "--quiet")
    assert under.returncode == 0, under.stderr
    assert under.stdout == ""


def test_check_doc_budget_refuses_an_archive_key_with_no_value(tmp_path):
    """An `archive:` written with no value is a typo; an archive-less entry omits the
    key. Treating the empty value as archive-less would hide a broken narrative entry."""
    for archive in ("archive:", 'archive: ""', 'archive: "  "'):
        config = f'doc_budgets:\n  - path: AGENTS.md\n    budget: 2\n    {archive}\n    remedy: "x"\n'
        result = _run_doc_budget(tmp_path, config)
        assert result.returncode == 2, (archive, result.stdout)
        assert "empty or non-string 'archive'" in result.stderr, archive
    for archive in ("archive: false", "archive: 0"):
        config = f'doc_budgets:\n  - path: AGENTS.md\n    budget: 2\n    {archive}\n    remedy: "x"\n'
        result = _run_doc_budget(tmp_path, config)
        assert result.returncode == 2, (archive, result.stdout)
    for remedy in ("remedy:", 'remedy: ""', 'remedy: "   "', "remedy: 5"):
        config = f"doc_budgets:\n  - path: AGENTS.md\n    budget: 2\n    {remedy}\n"
        result = _run_doc_budget(tmp_path, config)
        assert result.returncode == 2, (remedy, result.stdout)
        assert "empty or non-string 'remedy'" in result.stderr, remedy
