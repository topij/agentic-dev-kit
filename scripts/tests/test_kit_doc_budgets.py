"""The kit's own workflow documents stay within their line budgets (step 5a).

`config/kit-doc-budgets.yaml` holds the budgets. It is kit-only: `doc_budgets` in
`config/dev-model.yaml` reaches adopters, where a declined workflow would make the
check exit 2 and a kit upgrade would warn about a file the kit owns.

A full-template copy carries this file too, and the README's template step tells it
to delete `config/kit-doc-budgets.yaml`, which skips these tests (`kit_repo_only`).
Without that, a kit upgrade that lengthens a workflow would fail them there.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from conftest import REPO_ROOT, require_kit_source

BUDGETS = REPO_ROOT / "config" / "kit-doc-budgets.yaml"
CHECKER = Path(__file__).resolve().parent.parent / "check_doc_budget.py"
# The documents step 5a budgets. The lite adapters' SKILL.md files are left out on
# purpose: they are thin bindings over these.
COVERED = ("docs/agentic-dev-kit/workflows/*.md", "docs/agentic-dev-kit/workflows/*/*.md",
           "docs/agentic-dev-kit/lite/*.md")

pytestmark = pytest.mark.kit_repo_only("config/kit-doc-budgets.yaml")


def test_every_budgeted_workflow_document_is_within_its_budget() -> None:
    require_kit_source()
    result = subprocess.run(
        [sys.executable, str(CHECKER), "--strict", "--root", str(REPO_ROOT), "--config", str(BUDGETS)],
        capture_output=True, text=True, check=False, timeout=60,
    )
    assert result.returncode == 0, (
        f"exit {result.returncode}: a workflow document grew past its budget in "
        f"{BUDGETS.relative_to(REPO_ROOT)}, or a configured one is missing. Outside the "
        "kit's own repository, delete that file: it budgets the kit's documents.\n"
        f"{result.stdout}{result.stderr}"
    )


def test_every_workflow_document_has_a_budget() -> None:
    require_kit_source()
    configured = {entry["path"] for entry in yaml.safe_load(BUDGETS.read_text(encoding="utf-8"))["doc_budgets"]}
    present = {path.relative_to(REPO_ROOT).as_posix() for pattern in COVERED for path in REPO_ROOT.glob(pattern)}
    assert present - configured == set(), (
        f"add these to {BUDGETS.relative_to(REPO_ROOT)} at their current length: {sorted(present - configured)}"
    )
