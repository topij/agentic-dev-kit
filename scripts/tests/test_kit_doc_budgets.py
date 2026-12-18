"""The kit's own workflow documents stay within their line budgets (step 5a).

`config/kit-doc-budgets.yaml` holds the budgets. It is kit-only: `doc_budgets` in
`config/dev-model.yaml` reaches adopters, where a declined workflow would make the
check exit 2 and a kit upgrade would warn about a file the kit owns.

A full-template copy carries this module and that file. The README's template step
tells it to delete both. Deleting only the budget file fails here rather than
skipping: a skip would let one deleted file turn the guard off in the kit's own
tree, and with it `test_kit_repo_only.py`'s controls, which skip in a tree missing a
manifest-listed file. Only removing this module, a visible test deletion, does.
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
# Every Markdown document step 5a budgets, at any depth under these directories.
COVERED_ROOTS = ("docs/agentic-dev-kit/workflows", "docs/agentic-dev-kit/lite")
# The lite adapters' SKILL.md files are left out on purpose: they are thin bindings
# over the documents above. Any other file under the adapters is covered.
ADAPTERS = "docs/agentic-dev-kit/lite/adapters/"
TEMPLATE_REMEDY = (
    "Outside the kit's own repository, delete it and this test, as the README's "
    "template step says: they budget the kit's documents."
)


def _require_budgets() -> None:
    require_kit_source()
    assert BUDGETS.is_file(), f"{BUDGETS.relative_to(REPO_ROOT)} is missing. {TEMPLATE_REMEDY}"


def _check(root: Path, config: Path) -> subprocess.CompletedProcess[str]:
    """The one invocation both budget tests use: the checker exits 0 when over
    budget unless `--strict` is passed."""
    return subprocess.run(
        [sys.executable, str(CHECKER), "--strict", "--root", str(root), "--config", str(config)],
        capture_output=True, text=True, check=False, timeout=60,
    )


def _covered(rel: str) -> bool:
    if not rel.lower().endswith(".md"):
        return False
    return not (rel.startswith(ADAPTERS) and rel.rsplit("/", 1)[-1] == "SKILL.md")


@pytest.mark.parametrize(
    ("rel", "covered"),
    [
        ("docs/agentic-dev-kit/workflows/x.md", True),
        ("docs/agentic-dev-kit/workflows/x.MD", True),
        ("docs/agentic-dev-kit/lite/adapters/claude/review/SKILL.md", False),
        ("docs/agentic-dev-kit/lite/adapters/claude/review/NOTES.md", True),
        ("docs/agentic-dev-kit/workflows/x.txt", False),
    ],
)
def test_coverage_takes_every_markdown_file_but_the_adapter_skills(rel: str, covered: bool) -> None:
    assert _covered(rel) is covered


def test_the_check_fails_a_document_one_line_over_its_budget(tmp_path: Path) -> None:
    (tmp_path / "doc.md").write_text("one\ntwo\n", encoding="utf-8")
    config = tmp_path / "budgets.yaml"
    config.write_text('doc_budgets:\n  - path: doc.md\n    budget: 1\n    remedy: "shorten it"\n', encoding="utf-8")
    result = _check(tmp_path, config)
    assert result.returncode == 1, f"exit {result.returncode}\n{result.stdout}{result.stderr}"


def test_every_budgeted_workflow_document_is_within_its_budget() -> None:
    _require_budgets()
    result = _check(REPO_ROOT, BUDGETS)
    assert result.returncode == 0, (
        f"exit {result.returncode}: a workflow document grew past its budget in "
        f"{BUDGETS.relative_to(REPO_ROOT)}, or a configured one is missing. {TEMPLATE_REMEDY}\n"
        f"{result.stdout}{result.stderr}"
    )


def test_the_budgeted_documents_are_exactly_the_workflow_documents() -> None:
    _require_budgets()
    configured = {entry["path"] for entry in yaml.safe_load(BUDGETS.read_text(encoding="utf-8"))["doc_budgets"]}
    present = {
        rel
        for root in COVERED_ROOTS
        for path in (REPO_ROOT / root).rglob("*")
        if path.is_file() and _covered(rel := path.relative_to(REPO_ROOT).as_posix())
    }
    # Equality, not inclusion: an empty or stale root list leaves `present` short of
    # `configured` and fails here instead of passing over nothing.
    assert present == configured, (
        f"add at their current length: {sorted(present - configured)}; "
        f"remove, or fix the roots above: {sorted(configured - present)}"
    )
