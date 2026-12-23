from __future__ import annotations

import errno
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _repo_layout import find_repo_root  # noqa: E402
from conftest import HostileGit, isolated_git_env, read_workflow, require_kit_source  # noqa: E402

ENGINE_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = find_repo_root(ENGINE_DIR)


def _fixture_git(repo: Path, *args: str) -> str:
    """Git for a fixture repository, on the fixture alone (#1394, #1557)."""
    return subprocess.run(
        ["git", *args], cwd=repo, text=True, capture_output=True, check=True, env=isolated_git_env()
    ).stdout.strip()


@pytest.mark.parametrize("helper", ["_class_repo", "_rounds_repo"])
def test_fixture_git_ignores_a_hostile_caller_environment(hostile_git: HostileGit, tmp_path: Path, helper: str) -> None:
    """#1394, #1557: `_class_repo` and `_rounds_repo`, through `_fixture_git`,
    run Git on the fixture alone (`conftest.hostile_git`)."""
    if helper == "_class_repo":
        def make() -> Path:
            repo, _git, commit = _class_repo(tmp_path)
            commit({"file.txt": "class\n"}, "class")
            return repo

        hostile_git.build(make)
    else:
        hostile_git.build(lambda: _rounds_repo(tmp_path)[0])


def test_isolate_git_gives_inheriting_git_the_fixture_alone(
    hostile_git: HostileGit, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    """#1394, #1557: once `isolate_git` runs, a Git that inherits the process
    environment runs on the fixture alone. This module does not opt into the
    fixture, so it runs here after `hostile_git`, not before it."""
    request.getfixturevalue("isolate_git")

    def make() -> Path:
        repo = tmp_path / "inheriting"
        for args in (["init", "-q", str(repo)], ["-C", str(repo), "commit", "-q", "--allow-empty", "-m", "inherited"]):
            subprocess.run(["git", *args], check=True, capture_output=True, text=True)
        return repo

    hostile_git.build(make)


def _pin_engine_defaults(module: ModuleType) -> None:
    """Detach the loaded engine from whatever config happens to be on disk.

    ``pr_watch`` resolves its review config at IMPORT time into module-level
    constants, so a module loaded here inherits the *ambient repo's*
    ``config/dev-model.yaml``. These tests exercise the ENGINE, not an
    adopter's configuration — so without this, they carry an undeclared
    precondition that the surrounding repo happens to configure a review bot.

    That is not hypothetical. A real adopter (OpenKitchen) set the truthful
    ``review.bots: []`` — it has CodeRabbit installed but on a plan where it
    never returns a verdict — and **32 of these tests failed**, on assertions
    about engine behaviour that have nothing to do with config. Same tree, one
    config value: ``[]`` -> 32 failed, ``[coderabbit]`` -> all passed. The kit's
    own invariant is that config is adopter-owned and engines are kit-owned;
    a legitimate adopter value must never break a kit-owned test.

    Passing a path that cannot exist takes ``_load_review_config``'s
    ``FileNotFoundError`` branch, which returns the engine defaults and stays
    deliberately quiet — the same state as a standalone engine run.

    A test that genuinely wants the AMBIENT config — this repo's own
    ``config/dev-model.yaml`` — must ask for it with
    ``_load_pr_watch(pin_defaults=False)``. Pinning by default and opting out
    is deliberate: the failure mode of a test that silently reads ambient
    config is invisible here and only shows up in somebody else's repo, so the
    safe state is the default and wanting otherwise has to be written down.

    The one value pinned AWAY from the engine default is ``bots``. The engine
    ships with no review bot (a third-party reviewer is opt-in), but these tests
    exercise how a configured bot's checks and comments reach the gates, so
    they run with CodeRabbit configured, as a repo that names one does. A test
    about the no-bot case sets ``module._REVIEW_BOTS = ()`` itself, and
    ``test_a_review_bot_is_opt_in`` pins the shipped default.
    """
    defaults = module._load_review_config(
        ENGINE_DIR / "does-not-exist" / "dev-model.yaml"
    )._replace(bots=("coderabbit",))
    module._REVIEW_CONFIG = defaults
    module._NOISE_MARKERS = defaults.noise_markers
    module._REVIEW_UNAVAILABLE_MARKERS = defaults.unavailable_markers
    module._COMMENT_VERDICT_MARKERS = defaults.comment_verdict_markers
    module._INFORMATIONAL_CHECK_NAMES = defaults.informational_checks
    module._REQUIRE_CI = defaults.require_ci
    module._REVIEW_BOTS = defaults.bots
    module._REVIEW_BOT_AUTHOR_ALIASES = defaults.bot_author_aliases
    module._REVIEW_BOT_APP_SLUGS = defaults.bot_app_slugs
    module._BOT_PENDING_GRACE_MINUTES = defaults.bot_pending_grace_minutes
    module._SETTLE_GRACE_MINUTES = defaults.settle_grace_minutes
    module._REVIEW_ROUND_BUDGET = defaults.round_budget


def _pin_engine_backend(module: ModuleType) -> None:
    """Detach the loaded engine from whether this MACHINE happens to have `gh`.

    The transport picks its backend from ``shutil.which("gh")`` on every call.
    That is right for production and wrong for a test suite: a number of these
    tests mock ``_gh_json`` and nothing else, so on a machine with no `gh` on PATH
    they resolve to REST, the mock is never consulted, and they fail — on
    assertions about receipts and merge blockers that have nothing to do with
    transport. The count is not quoted here on purpose; it changes as tests are
    added, and an out-of-date figure in a docstring is worse than none.

    The invariant, stated instead of a count: without the pin, removing `gh` from
    PATH turns a passing suite into a failing one. No figure is quoted — the count
    is environment-dependent AND changes as tests are added, so it would be
    claim-drift bait rather than evidence. `make test`
    is green here and on GitHub-hosted runners only because both ship `gh`, which
    is exactly the ambient-state coupling the config half of this file already
    exists to prevent. A kit-owned test must not depend on the host.

    Swaps in a per-module stand-in rather than patching the real ``shutil``,
    which is shared process-wide. A test whose SUBJECT is backend selection
    overrides ``module.shutil.which`` itself (see ``_no_gh``), and because each
    test loads the engine fresh, that override cannot leak into another test.
    """

    class _ShutilPinnedToGh:
        @staticmethod
        def which(name: str) -> str | None:
            if name == "gh":
                return "/pinned/by/tests/gh"
            return shutil.which(name)

    module.shutil = _ShutilPinnedToGh
    # The GraphQL probe is pinned for the same reason: unpinned, every test that
    # puts a `gh` on PATH would run a real `gh api graphql` against the network,
    # and pass or fail on this machine's `gh` login. A test whose SUBJECT is the
    # probe restores the real function from `_gh_graphql_usable_unpinned`.
    module._gh_graphql_usable_unpinned = module._gh_graphql_usable
    module._gh_graphql_usable = lambda _gh_path: True


def _load_pr_watch(
    *, pin_defaults: bool = True, use_lane_identity: bool = False, engine_dir: Path = ENGINE_DIR,
) -> ModuleType:
    """Load the engine fresh.

    ``pin_defaults=False`` leaves the module bound to whatever
    ``config/dev-model.yaml`` the surrounding repo has — correct only for a
    test whose SUBJECT is that config. The BACKEND pin is unconditional: no
    test should depend on whether the host has `gh`, including the ones that
    deliberately read ambient config.
    """
    spec = importlib.util.spec_from_file_location(
        "pr_watch_under_test", engine_dir / "pr_watch.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if pin_defaults:
        _pin_engine_defaults(module)
    _pin_engine_backend(module)
    # Receipt fixtures represent a coordinator even when pytest itself runs in
    # a descriptor worktree. Identity tests supply their own checkout and state.
    if not use_lane_identity:
        module._under_lane_descriptor = lambda: False
    return module


def _ago_iso(minutes: float) -> str:
    return (
        datetime.now(timezone.utc) - timedelta(minutes=minutes)
    ).isoformat().replace("+00:00", "Z")


def _settled(view: dict, minutes: float = 30.0, *, now: datetime | None = None) -> dict:
    """The prior-state kwargs a real SECOND poll carries for ``view``.

    `build_report` defaults `prior_settle_since` to None — "no baseline for this
    head" — and the merge gate reads that as NOT settled. That default is
    deliberate and must stay: reading an absent baseline as a satisfied one is
    the fail-open #190 and #39 are about, and is exactly how
    `comparable_max_total` failed.

    So a test that wants a *mergeable* report has to say the rollup was already
    this size on the previous poll,
    which takes all three of these together. The stamp alone is not enough: a
    `prior_max_total` left at its 0 default reads as "the rollup just grew from
    nothing", which restarts the clock — correctly, since that IS a first poll.
    Tests exercising the guard itself build their own state instead of calling
    this.

    ``now`` must be passed by any test that pins `build_report`'s clock, and the
    failure if it is not is silent in the dangerous direction: a real-time stamp
    against the suite's fixed ``NOW`` lands weeks in the FUTURE, which
    `_age_minutes` reports as unusable, which reads as not-settled. That fails
    closed here — but it would make such a test pass for a reason it does not
    state.
    """
    reference = now or datetime.now(timezone.utc)
    return {
        "prior_head": view.get("headRefOid"),
        "prior_max_total": len(view.get("statusCheckRollup") or []),
        "prior_settle_since": (
            (reference - timedelta(minutes=minutes))
            .isoformat()
            .replace("+00:00", "Z")
        ),
        "prior_settle_total": len(view.get("statusCheckRollup") or []),
    }


def _green_view(**overrides):
    view = {
        "number": 7,
        "url": "https://example.test/pr/7",
        "state": "OPEN",
        "isDraft": False,
        "baseRefName": "trunk",
        "mergeStateStatus": "CLEAN",
        "reviewDecision": "",
        "headRefOid": "abc123",
        "statusCheckRollup": [
            {"name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS"}
        ],
        "comments": [],
        "reviews": [],
    }
    view.update(overrides)
    return view


def test_workflow_routes_check_only_review_outages_to_the_fallback_panel() -> None:
    workflow = read_workflow(
        REPO_ROOT / "docs" / "agentic-dev-kit" / "workflows" / "pr-watch.md"
    )

    start = workflow.index("If `review_bots.unavailable` contains an entry")
    end = workflow.index("\n1. **If `converged`", start)
    fallback_rule = " ".join(workflow[start:end].split())
    condition = fallback_rule.split(":**", 1)[0]

    assert "`surface` is `check`" in condition
    assert "`review_bots.blockers` is empty" in condition
    assert "current head has no valid `review_evidence`" in condition
    assert "`new_comments[]` contains no outage notice" in fallback_rule
    assert "run `review.fallback_panel`" in fallback_rule
    assert "report's exact `head`" in fallback_rule
    assert "historical comment-only" in fallback_rule
    assert "must not preempt a live pending" in fallback_rule
    assert "another configured reviewer is still pending" in fallback_rule
    assert "`--record-review` would refuse" in fallback_rule
    assert "do not rerun the panel" in fallback_rule
    # #518 — the branch's receipt is a substitute review and not a request, said
    # inside the branch itself. Stated here because this is where an agent is
    # standing when it decides the review question is settled.
    assert "substitute review, not a request" in fallback_rule
    assert "never the reason to skip the request" in fallback_rule

    comment_start = workflow.index("- **Reviewer unavailable**")
    comment_end = workflow.index("- **Real finding**", comment_start)
    comment_rule = " ".join(workflow[comment_start:comment_end].split())
    comment_condition = comment_rule.split(":", 1)[0]
    assert "current-head `review_evidence` is invalid" in comment_condition
    assert "`review_bots.blockers` is empty" in comment_condition
    assert "do not rerun the panel" in comment_rule
    assert "another reviewer is pending" in comment_rule
    assert "blocker must clear before the panel runs" in comment_rule


def test_the_converged_step_settles_the_review_request_before_reading_mergeable() -> None:
    """#518 — the exit ramp `#516` took out of the loop, closed in the prose.

    The two review-bot-facing steps read as sequential and are independent. The
    panel branch can fire on the first poll and make `mergeable` true before the
    loop converges; the converged step then said "if `mergeable` is already true,
    say so", which is a finish line. The Converged stop condition's request bullet
    is unconditional on coverage, but nothing sent you back to it — so on `#516`
    it was never revisited and the configured reviewer never saw the diff.

    Pinned as prose because the fix is prose: the engine's `⚠ review owed` line
    reports the state, and this step is what acts on it.
    """
    workflow = read_workflow(
        REPO_ROOT / "docs" / "agentic-dev-kit" / "workflows" / "pr-watch.md"
    )

    start = workflow.index("1. **If `converged`:**")
    end = workflow.index("\n1. **If checks are still", start)
    rule = " ".join(workflow[start:end].split())

    # The request is settled BEFORE the receipt, not after it.
    assert "before anything else, settle the review request" in rule
    assert rule.index("settle the review request") < rule.index(
        "record the independent review"
    )
    # The full condition, not a hand-rebuilt coverage check: the engine weighs
    # more than coverage, so a condition re-derived from coverage alone asks for
    # reviews it already knows are unnecessary.
    assert "⚠ review owed" in rule
    assert "The poll answers it in `review_owed`" in rule
    assert "Do not rebuild it from `review_bots`." in rule
    # And the specific misreading that produced #516.
    assert "does not discharge that request" in rule
    assert "do not read it as the end of this step" in rule

    # The Converged stop condition's own paragraph describes the same line, and
    # was pinned by nothing — so a future edit could drift it away from the
    # engine silently. Its four terms are the engine's four.
    stop = workflow[workflow.index("Nothing in `pr_watch.py` performs the request") :]
    stop = " ".join(stop[: stop.index("And note")].split())
    assert "name who owes it" in stop
    assert "no review covering the head" in stop
    assert "no comment-borne verdict" in stop
    assert "no review in flight" in stop
    assert "only when the reviewer read succeeded" in stop
    assert "gate nothing" in stop


def test_the_converged_review_request_keys_on_the_review_owed_field() -> None:
    """#1339 — the Converged stop condition's request trigger is `review_owed`.

    The loop polls with `--json`. PR 1350 first keyed this bullet on the
    text-only `⚠ review owed` line, then restated the engine's predicate in
    `review_bots` fields; each version drew a MEDIUM regression in review (no
    trigger for a `--json` reader, then an unbounded re-poll when the read
    failed and a no-bot repo misdescribed). The engine now reports the answer
    as `review_owed`, and the bullet routes its three values. Each route is
    pinned as its own whole sentence under its own value, so swapping two
    routes, or dropping the bound on the `null` re-poll, fails here.
    """
    workflow = (
        REPO_ROOT / "docs" / "agentic-dev-kit" / "workflows" / "pr-watch.md"
    ).read_text(encoding="utf-8")
    bullet = " ".join(
        _between(
            workflow,
            "  - **If `review_owed` names a bot at the converged head",
            "**Poll on means poll on",
        ).split()
    )
    assert "Key on the field, never on a condition rebuilt from `review_bots`" in bullet
    assert "the text render prints it as `⚠ review owed` at convergence" in bullet

    names = bullet.split("- **A list of bot names:**", 1)[1].split("- **`[]`:**", 1)[0]
    empty = bullet.split("- **`[]`:**", 1)[1].split("- **`null`:**", 1)[0]
    null = bullet.split("- **`null`:**", 1)[1]

    assert "request from each named bot at the current head, then poll on" in names
    assert "Request nothing." in empty
    assert "or none is configured" in empty
    assert "request" not in empty.replace("Request nothing", "")
    assert "Neither request nor skip on that report: re-poll once." in null
    assert "If the next poll at the same head is still `null`, run the fallback review the PR owes" in null
    assert "so it was not asked" in null
    # The routes appear in this order, each once.
    routes = ("- **A list of bot names:**", "- **`[]`:**", "- **`null`:**")
    for route in routes:
        assert bullet.count(route) == 1
    positions = [bullet.index(route) for route in routes]
    assert positions == sorted(positions)

    # The field and the doc agree on what `[]` and `null` mean: the engine's own
    # docstring states the same three answers.
    pr_watch = _load_pr_watch()
    doc = pr_watch.review_owed.__doc__
    assert "``None``: the review-bot read did not succeed" in doc
    assert "``[]``: nobody is owed" in doc


_PR_WATCH_WORKFLOWS = REPO_ROOT / "docs" / "agentic-dev-kit" / "workflows"

def _between(text: str, start: str, end: str) -> str:
    begin = text.index(start)
    return " ".join(text[begin : text.index(end, begin)].split())


def _assert_moved_rules_and_back_references(entry: str, reference: str) -> None:
    """#1062 — the loop rules moved out of *Notes* and out of the explanations
    beside them, and the pointers between the entry and the reference file.

    Both files are read before any action, so a rule's placement changes no
    read. What this pins is that a rule the loop acts on stays in the loop step
    an agent is standing in when it acts, that each place the entry's text moved
    from still names the section it moved to, and that every place
    `report-fields.md` sends the reader still exists. Pins that read the two
    files together cannot see any of this, because the reference file keeps a
    copy of the reasoning the entry condensed.
    """
    poll = _between(entry, "1. **Poll.**", "\n1. **If `review_bots.unavailable`")
    assert "*Review evidence and merge blockers*, in `report-fields.md`" in poll
    assert "**Poll again rather than working around it:**" in poll
    assert "**no receipt disposes of it**" in poll
    assert "address the findings and push" in poll

    comments = _between(entry, "1. **If there are `new_comments`", "\n1. **Count the round")
    assert "- **Untrusted outage candidate**" in comments
    assert "`untrusted_review_unavailable_candidate`" in comments
    assert "never counts as reviewer evidence" in comments
    assert (
        "add the exact login to `review.bot_author_aliases` only after verifying it"
        in comments
    )

    record = _between(entry, "1. **Record the independent pass", "\n1. **Pace the next poll")
    assert "`--allow-pending-bot-review`" in record
    assert "Use it only with evidence the queued verdict will never arrive" in record
    assert "Give a freshly-readied PR a poll or two before recording one" in record

    converged = _between(entry, "\n- **Converged**", "\n- **Stuck")
    assert "never wait on the request's outcome" in converged
    assert "prefer the reviewer's *complete*-review command" in converged
    assert "Neither is a licence to retry in a loop against a quota" in converged
    assert "`<bot>:comment-verdict`, with **no `--lenses`**" in converged
    assert "re-read the bot's status comment once" in converged
    assert "Do not `--record-review` the bot's own verdict" in converged
    assert "*The review request at convergence*, in `report-fields.md`" in converged

    rounds = _between(entry, "\n- **Round budget**", "\n- **Bound the loop**")
    assert "*Round counting*, in `report-fields.md`" in rounds
    act_time = _between(entry, "## Act-time poll without acknowledgements", "\n## The draft-bit flags")
    assert "*The all-comments view*, in `report-fields.md`" in act_time

    flat = " ".join(reference.split())
    bullets = re.findall(r"loop's \*\*([^*]+)\*\* bullet", flat)
    assert bullets, "report-fields.md names no loop bullet"
    for name in bullets:
        assert f"- **{name}**" in comments, f"report-fields.md cites a missing bullet: {name}"
    if re.search(r"[Tt]he loop's record step", flat):
        assert "1. **Record the independent pass" in entry
    if "the paragraph above *Loop*" in flat:
        before_loop = " ".join(entry[: entry.index("\n## Loop\n")].split())
        assert "**Without `gh`, the engine polls but cannot authorize a merge**" in before_loop
    if "*Converged* stop condition" in flat:
        stops = entry[entry.index("\n## Stop conditions\n") :]
        assert "\n- **Converged**" in stops


def test_moved_loop_rules_and_report_fields_back_references_hold() -> None:
    _assert_moved_rules_and_back_references(
        (_PR_WATCH_WORKFLOWS / "pr-watch.md").read_text(encoding="utf-8"),
        (_PR_WATCH_WORKFLOWS / "pr-watch" / "report-fields.md").read_text(encoding="utf-8"),
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        # Weakening the moved rules.
        (
            "add the exact login to `review.bot_author_aliases` only after",
            "add the exact login to `review.bot_author_aliases` after",
        ),
        ("Use it only with evidence the queued verdict", "Use it with the queued verdict"),
        # Renaming a bullet or step the reference file points at.
        ("- **Untrusted outage candidate**", "- **Outage candidate**"),
        ("- **Reviewer unavailable**", "- **Bot unavailable**"),
        ("1. **Record the independent pass", "1. **Record the pass"),
        ("- **Converged**", "- **Done**"),
        # Weakening the rules the trim condensed, and dropping its pointers.
        ("**Poll again rather than working around it:**", "Poll later:"),
        ("with **no `--lenses`**", "with `--lenses`"),
        ("Do not `--record-review` the bot's own verdict", "Record the bot's own verdict"),
        ("*The review request at convergence*, in `report-fields.md`,", "The reference file"),
        ("*Round counting*, in `report-fields.md`, says", "The reference file says"),
        ("*The all-comments view*, in `report-fields.md`, describes", "the reference file describes"),
    ],
)
def test_moved_loop_rule_mutations_are_rejected(old: str, new: str) -> None:
    entry = (_PR_WATCH_WORKFLOWS / "pr-watch.md").read_text(encoding="utf-8")
    reference = (_PR_WATCH_WORKFLOWS / "pr-watch" / "report-fields.md").read_text(encoding="utf-8")
    pattern = r"\s+".join(re.escape(word) for word in old.split())
    mutated, applied = re.subn(pattern, new, entry)
    assert applied >= 1, old
    with pytest.raises((AssertionError, ValueError)):
        _assert_moved_rules_and_back_references(mutated, reference)




def test_done_keeps_its_original_merge_authorization_semantics() -> None:
    """`done` must still mean exactly what it meant before `converged` existed.

    This is the safety property that makes the schema change purely ADDITIVE.
    Engine upgrades are per-file, so a new `pr_watch.py` can run against an older
    `dev_session.sh` whose merge gate reads `done`. If `done` were repurposed to
    mean watch-convergence, that pairing would authorize merges on PRs carrying
    no review receipt at all — a silent fail-open on the merge gate.

    Pinned over the whole boolean input space, not just a happy path.
    """
    pr_watch = _load_pr_watch()

    def original_done(checks, new_items, merge_blockers, review_evidence, settling):
        return (
            checks["all_green"]
            and not new_items
            and not merge_blockers
            and review_evidence
            and not settling
        )

    comment = {"kind": "issue", "author": "a", "path": None, "line": None, "body": "x"}
    for all_green in (True, False):
        for new_items in ([], [comment]):
            for blockers in ([], ["merge state is BLOCKED"]):
                for evidence in (True, False):
                    for settling in (True, False):
                        checks = {"all_green": all_green}
                        expected = original_done(
                            checks, new_items, blockers, evidence, settling
                        )
                        assert (
                            pr_watch.decide_done(
                                checks,
                                new_items,
                                merge_blockers=blockers,
                                review_evidence=evidence,
                                settling=settling,
                            )
                            is expected
                        )
                        # ...and `mergeable` is that same predicate under its
                        # clearer name, composed from `converged`.
                        assert (
                            pr_watch.decide_mergeable(
                                pr_watch.decide_converged(
                                    checks, new_items, settling=settling
                                ),
                                merge_blockers=blockers,
                                review_evidence=evidence,
                            )
                            is expected
                        )


def test_report_done_is_always_identical_to_mergeable() -> None:
    """The alias must never drift from the field it aliases.

    The report **key** — not :func:`decide_done`, which has no in-engine caller —
    is what keeps an older `dev_session.sh` gating on merge authorization. So it
    is the key that needs the coverage: walk a matrix of report shapes spanning
    converged/not, blocked/clean, and receipt/none, rather than a few examples.
    """
    pr_watch = _load_pr_watch()
    current = {"head": "abc123", "source": "fallback:codex"}
    stale = {"head": "older", "source": "fallback:codex"}
    comment = {"id": "c1", "author": {"login": "someone"}, "body": "please fix"}

    views = (
        _green_view(),
        _green_view(isDraft=True),
        _green_view(state="MERGED"),
        _green_view(mergeStateStatus="BLOCKED"),
        _green_view(reviewDecision="CHANGES_REQUESTED"),
        _green_view(statusCheckRollup=[{"name": "t", "conclusion": "FAILURE"}]),
        _green_view(statusCheckRollup=[]),
        _green_view(comments=[comment]),
    )
    for view in views:
        for receipt in (None, current, stale):
            report = pr_watch.build_report(view, [], set(), review_receipt=receipt)
            assert report["done"] is report["mergeable"], (view, receipt)


def test_predicates_are_strictly_bool_typed() -> None:
    """`dev_session.sh merge` tests the JSON value with `is True`.

    A bare `and` chain returns its LAST operand, so a truthy non-bool reaching
    the predicate would land a non-bool in the report. That fails the gate's
    identity check — closed, but confusingly, and it would serialize as e.g.
    `"mergeable": 1`. Pin the type rather than trusting every caller.
    """
    pr_watch = _load_pr_watch()

    assert (
        pr_watch.decide_mergeable(
            True, merge_blockers=[], review_evidence=1  # truthy non-bool
        )
        is True
    )
    report = pr_watch.build_report(
        _green_view(), [], set(), review_receipt={"head": "abc123", "source": "x"}
    )
    for key in ("converged", "mergeable", "done"):
        assert isinstance(report[key], bool), key


def test_converged_is_watch_progress_and_ignores_merge_authorization() -> None:
    """The whole point of the split: a converged loop is not a merge clearance.

    A green, comment-clean PR with NO review receipt is `converged` (nothing left
    for the loop to fix) and NOT `mergeable`. Before `converged` existed a caller
    had only `done`, so it kept looping — and the operator was pressured into
    recording a receipt early just to terminate it (issue #19).
    """
    pr_watch = _load_pr_watch()

    report = pr_watch.build_report(_green_view(), [], set())

    assert report["converged"] is True
    assert report["mergeable"] is False
    assert report["done"] is False
    assert (
        "independent review evidence is missing for current head"
        in report["merge_blockers"]
    )


def test_render_never_lets_convergence_read_as_merge_clearance() -> None:
    pr_watch = _load_pr_watch()
    receipt = {"head": "abc123", "source": "fallback:codex"}

    view = _green_view()
    converged = pr_watch.render(pr_watch.build_report(view, [], set()))
    authorized = pr_watch.render(
        pr_watch.build_report(
            view,
            [],
            set(),
            review_receipt=receipt,
            **_settled(view),
        )
    )

    assert "NOT mergeable" in converged
    assert "DONE" not in converged
    assert "DONE" in authorized and "NOT mergeable" not in authorized


def test_changes_requested_and_blocked_merge_state_never_settle_done() -> None:
    pr_watch = _load_pr_watch()
    review = {
        "id": "review-1",
        "author": {"login": "reviewer"},
        "body": "Please fix the unsafe branch deletion.",
    }
    view = _green_view(
        mergeStateStatus="BLOCKED",
        reviewDecision="CHANGES_REQUESTED",
        reviews=[review],
    )
    seen = set(pr_watch.build_report(view, [], set())["all_seen_keys"])

    report = pr_watch.build_report(view, [], seen)

    assert report["new_comments"] == []
    # The findings were acked and CI is green, so the WATCH loop has converged...
    assert report["converged"] is True
    # ...but the merge is still refused: blockers are a merge-gate concern.
    assert report["mergeable"] is False
    assert "merge state is BLOCKED" in report["merge_blockers"]
    assert "review decision is CHANGES_REQUESTED" in report["merge_blockers"]


def test_unknown_or_non_open_pr_state_never_settles_done() -> None:
    pr_watch = _load_pr_watch()

    unknown = pr_watch.build_report(_green_view(mergeStateStatus="UNKNOWN"), [], set())
    merged = pr_watch.build_report(
        _green_view(state="MERGED", mergeStateStatus="UNKNOWN"), [], set()
    )

    # Both are green and comment-clean, so the watch loop converged; only the
    # merge is refused. Asserting `converged` here too keeps the two predicates
    # independently pinned, so a regression that re-couples them fails.
    assert unknown["converged"] is True
    assert unknown["mergeable"] is False
    assert "merge state is UNKNOWN" in unknown["merge_blockers"]
    assert merged["converged"] is True
    assert merged["mergeable"] is False
    assert "PR state is MERGED" in merged["merge_blockers"]


def test_unstable_is_allowed_only_when_remaining_check_is_informational() -> None:
    pr_watch = _load_pr_watch()
    receipt = {"head": "abc123", "source": "fallback:codex"}
    coderabbit_pending = {
        "context": "CodeRabbit",
        "state": "PENDING",
    }

    informational_view = _green_view(
        mergeStateStatus="UNSTABLE",
        statusCheckRollup=[
            {"name": "tests", "conclusion": "SUCCESS"},
            coderabbit_pending,
        ],
    )
    unstable_view = _green_view(mergeStateStatus="UNSTABLE")
    successful_view = _green_view(
        mergeStateStatus="UNSTABLE",
        statusCheckRollup=[
            {"name": "tests", "conclusion": "SUCCESS"},
            {"context": "CodeRabbit", "state": "SUCCESS"},
        ],
    )

    informational_only = pr_watch.build_report(
        informational_view,
        [],
        set(),
        review_receipt=receipt,
        **_settled(informational_view),
    )
    unexplained_unstable = pr_watch.build_report(
        unstable_view,
        [],
        set(),
        review_receipt=receipt,
        **_settled(unstable_view),
    )
    successful_informational = pr_watch.build_report(
        successful_view,
        [],
        set(),
        review_receipt=receipt,
        **_settled(successful_view),
    )

    # All three converged — an informational check never blocks the watch loop.
    # Only mergeability varies, and only on the merge-state blocker.
    for report in (informational_only, unexplained_unstable, successful_informational):
        assert report["converged"] is True

    assert informational_only["mergeable"] is True
    assert "merge state is UNSTABLE" not in informational_only["merge_blockers"]
    assert unexplained_unstable["mergeable"] is False
    assert "merge state is UNSTABLE" in unexplained_unstable["merge_blockers"]
    assert successful_informational["mergeable"] is False
    assert "merge state is UNSTABLE" in successful_informational["merge_blockers"]


def test_review_unavailable_overrides_coderabbit_summary_noise() -> None:
    pr_watch = _load_pr_watch()
    body = """<!-- This is an auto-generated comment: summarize by coderabbit.ai -->
Review limit reached. We couldn't start this review.
"""
    view = _green_view(
        comments=[{"id": "notice-1", "author": {"login": "coderabbitai"}, "body": body}],
        reviews=[
            {"id": "notice-2", "author": {"login": "coderabbitai[bot]"}, "body": body}
        ],
    )
    inline = [
        {"id": "notice-3", "author": {"login": "coderabbitai[bot]"}, "body": body}
    ]

    report = pr_watch.build_report(
        view,
        inline,
        set(),
        review_receipt={"head": "abc123", "source": "coderabbit"},
    )

    assert report["done"] is False
    assert len(report["new_comments"]) == 3
    assert {
        comment["kind"]: comment["review_unavailable_reason"]
        for comment in report["new_comments"]
    } == {
        "issue": "review limit reached",
        "review": "review limit reached",
        "inline": "review limit reached",
    }


def test_non_reviewer_quoting_an_outage_message_remains_noise() -> None:
    """Tracker mirrors can quote the ticket's outage evidence verbatim.

    The marker only proves unavailability when a configured reviewer says it;
    otherwise a known-noise mirror becomes a false fallback-review signal.
    """
    pr_watch = _load_pr_watch()
    body = """<!-- linear-linkback -->
The incident report says: Review limit reached. We couldn't start this review.
"""
    view = _green_view(
        comments=[{"id": "mirror-1", "author": {"login": "linear-code"}, "body": body}],
        reviews=[
            {"id": "mirror-2", "author": {"login": "review-reporter"}, "body": body}
        ],
    )
    inline = [
        {"id": "mirror-3", "author": {"login": "review-reporter"}, "body": body}
    ]

    report = pr_watch.build_report(
        view,
        inline,
        set(),
        review_receipt={"head": "abc123", "source": "fallback:panel"},
        **_settled(view),
    )

    assert report["new_comments"] == []
    assert report["review_bots"]["unavailable"] == []
    assert report["mergeable"] is True


def test_custom_reviewer_aliases_cover_every_comment_surface(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "_REVIEW_BOTS", ("otherbot",))
    monkeypatch.setattr(
        pr_watch,
        "_REVIEW_BOT_AUTHOR_ALIASES",
        {"otherbot": frozenset({"otherbotai[bot]"})},
    )
    monkeypatch.setattr(pr_watch, "_REVIEW_UNAVAILABLE_MARKERS", ("review offline",))
    monkeypatch.setattr(pr_watch, "_NOISE_MARKERS", ("generated summary",))
    body = "generated summary — review offline"
    raw = {"author": {"login": "OtherBotAI[bot]"}, "body": body}
    view = _green_view(
        comments=[{"id": "custom-1", **raw}],
        reviews=[{"id": "custom-2", **raw}],
    )
    inline = [{"id": "custom-3", **raw}]

    report = pr_watch.build_report(view, inline, set())

    assert {comment["kind"] for comment in report["new_comments"]} == {
        "issue",
        "review",
        "inline",
    }
    assert all(
        comment["review_unavailable_reason"] == "review offline"
        for comment in report["new_comments"]
    )
    assert {entry["bot"] for entry in report["review_bots"]["unavailable"]} == {
        "otherbot"
    }


def test_legacy_prefix_outage_is_visible_but_not_authenticated() -> None:
    pr_watch = _load_pr_watch()
    body = "<!-- walkthrough_start --> Review skipped — Draft detected."
    raw = {"author": {"login": "coderabbit-impersonator"}, "body": body}
    view = _green_view(
        comments=[{"id": "candidate-1", **raw}],
        reviews=[{"id": "candidate-2", **raw}],
    )
    inline = [{"id": "candidate-3", **raw}]

    report = pr_watch.build_report(view, inline, set())

    assert report["review_bots"]["unavailable"] == []
    assert {comment["kind"] for comment in report["new_comments"]} == {
        "issue",
        "review",
        "inline",
    }
    assert all(
        comment["review_unavailable_reason"] is None
        and comment["untrusted_review_unavailable_candidate"] == "review skipped"
        for comment in report["new_comments"]
    )
    assert "untrusted reviewer-outage candidate" in pr_watch.render(report)
    assert "review.bot_author_aliases" in pr_watch.render(report)

    seen = set(report["all_seen_keys"])
    acknowledged = pr_watch.build_report(
        view,
        inline,
        seen,
        review_receipt={"head": "abc123", "source": "fallback:panel"},
        **_settled(view),
    )
    assert acknowledged["new_comments"] == []
    assert acknowledged["mergeable"] is True


def test_acknowledged_unavailable_notice_still_needs_review_evidence() -> None:
    pr_watch = _load_pr_watch()
    body = "Review limit reached. We couldn't start this review."
    view = _green_view(
        reviewDecision="",
        comments=[
            {"id": "notice-1", "author": {"login": "coderabbitai"}, "body": body}
        ],
    )
    seen = set(pr_watch.build_report(view, [], set())["all_seen_keys"])

    report = pr_watch.build_report(view, [], seen)

    assert report["new_comments"] == []
    # Acking the unavailability notice ends the watch loop — there is genuinely
    # nothing left to fix — but it must NOT buy merge clearance.
    assert report["converged"] is True
    assert report["mergeable"] is False
    assert (
        "independent review evidence is missing for current head"
        in report["merge_blockers"]
    )


def test_review_receipt_must_match_current_head() -> None:
    pr_watch = _load_pr_watch()
    view = _green_view(reviewDecision="")

    missing = pr_watch.build_report(view, [], set())
    stale = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={"head": "older", "source": "fallback:codex"},
    )
    current = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={"head": "abc123", "source": "fallback:codex"},
        **_settled(view),
    )

    # All three are green and comment-clean, so the watch loop has converged for
    # each; only the receipt bound to the CURRENT head authorizes the merge.
    for report in (missing, stale, current):
        assert report["converged"] is True

    assert missing["mergeable"] is False
    assert stale["mergeable"] is False
    assert current["mergeable"] is True
    # Exact-equality on purpose: this is the payload `dev_session.sh merge` and
    # any other consumer reads, so a key appearing or vanishing should break a
    # test rather than surprise an adopter. `route`/`bots` arrived with #350.
    assert current["review_evidence"] == {
        "lenses": [],
        "override": None,
        "bot_signal": None,
        "valid": True,
        "route": "receipt",
        "bots": [],
        "source": "fallback:codex",
        "head": "abc123",
        # #1534: the subscription route's boundary and refusal, null without it.
        "boundary": None,
        "route_problem": None,
    }


def test_record_review_refuses_push_between_review_and_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path)
    monkeypatch.setattr(
        pr_watch,
        "_gh_json",
        lambda _args: {"number": 7, "headRefOid": "new-unreviewed-head"},
    )

    with pytest.raises(ValueError, match="head changed during review"):
        pr_watch.record_review(7, "fallback:codex", "reviewed-head")

    assert not (tmp_path / "7.json").exists()


def test_record_review_persists_only_expected_current_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path)
    monkeypatch.setattr(
        pr_watch,
        "_gh_json",
        lambda _args: {"number": 7, "headRefOid": "reviewed-head"},
    )

    report = pr_watch.record_review(7, "fallback:codex", "reviewed-head")

    assert report["review_receipt"]["head"] == "reviewed-head"
    assert pr_watch.load_state(7)["review_receipt"]["source"] == "fallback:codex"


# --------------------------------------------------------------------------- #
# state root resolution: env -> .devkit_state_root marker -> repo-root default
# --------------------------------------------------------------------------- #


def _lane_worktree(tmp_path: Path, *, marker: str | None) -> Path:
    """A linked worktree (``.git`` is a FILE, as `git worktree add` writes) with
    an engine dir inside it, optionally carrying a sandbox marker at its root."""
    wt = tmp_path / "wt"
    (wt / "scripts").mkdir(parents=True)
    (wt / ".git").write_text("gitdir: /elsewhere/.git/worktrees/wt\n", encoding="utf-8")
    if marker is not None:
        (wt / ".devkit_state_root").write_text(marker, encoding="utf-8")
    return wt


def test_marker_sandbox_is_honored_when_env_is_unset(tmp_path: Path) -> None:
    """The headless-lane mechanism: a background agent's Bash calls don't share a
    shell, so the marker keeps bare polls in the lane's own state root when
    the descriptor environment is absent."""
    pr_watch = _load_pr_watch()
    sandbox = tmp_path / "sandbox-state"
    wt = _lane_worktree(tmp_path, marker=f"{sandbox}\n")

    resolved = pr_watch._resolve_state_root(wt / "scripts", wt, None)

    assert resolved == sandbox


def test_env_sandbox_still_wins_over_the_marker(tmp_path: Path) -> None:
    pr_watch = _load_pr_watch()
    wt = _lane_worktree(tmp_path, marker=str(tmp_path / "from-marker"))
    explicit = tmp_path / "from-env"

    assert pr_watch._resolve_state_root(wt / "scripts", wt, str(explicit)) == explicit


def test_relative_env_override_falls_back_and_ignores_the_marker(
    tmp_path: Path,
) -> None:
    """Mirrors state_paths' "marker only when the env var is unset" precedence,
    but falls back instead of raising — this engine must never crash the loop."""
    pr_watch = _load_pr_watch()
    wt = _lane_worktree(tmp_path, marker=str(tmp_path / "from-marker"))

    assert pr_watch._resolve_state_root(wt / "scripts", wt, "relative/state") == (
        wt / "state"
    )


def test_no_marker_keeps_the_repo_root_default(tmp_path: Path) -> None:
    """Cron/CI and normal checkouts carry no marker — byte-identical to before."""
    pr_watch = _load_pr_watch()
    wt = _lane_worktree(tmp_path, marker=None)

    assert pr_watch._resolve_state_root(wt / "scripts", wt, None) == wt / "state"


@pytest.mark.parametrize("content", ["", "   \n", "relative/state", "~/state"])
def test_unusable_marker_content_falls_back_instead_of_raising(
    tmp_path: Path, content: str
) -> None:
    """Empty, blank, relative, or unexpanded — never a silent redirect, never a
    crash. state_paths raises here; pr_watch deliberately falls back."""
    pr_watch = _load_pr_watch()
    wt = _lane_worktree(tmp_path, marker=content)

    assert pr_watch._resolve_state_root(wt / "scripts", wt, None) == wt / "state"


def test_unreadable_marker_falls_back_instead_of_raising(tmp_path: Path) -> None:
    pr_watch = _load_pr_watch()
    wt = _lane_worktree(tmp_path, marker=str(tmp_path / "sandbox"))
    marker = wt / ".devkit_state_root"
    marker.chmod(0o000)
    try:
        marker.read_text(encoding="utf-8")
    except OSError:
        pass
    else:  # pragma: no cover - only when tests run as root
        pytest.skip("cannot make a file unreadable (running as root?)")

    assert pr_watch._resolve_state_root(wt / "scripts", wt, None) == wt / "state"


def test_marker_walk_is_ceilinged_at_the_worktree_root(tmp_path: Path) -> None:
    """A stray marker ABOVE the .git level must not redirect this checkout — the
    walk stops at the worktree root, same ceiling as state_paths."""
    pr_watch = _load_pr_watch()
    wt = _lane_worktree(tmp_path, marker=None)
    (tmp_path / ".devkit_state_root").write_text(
        str(tmp_path / "stray"), encoding="utf-8"
    )

    assert pr_watch._resolve_state_root(wt / "scripts", wt, None) == wt / "state"


def test_marker_is_found_from_a_vendored_engine_dir(tmp_path: Path) -> None:
    """The walk starts at the engine file's own dir, so a kit vendored at
    scripts/devkit/ still finds the marker at the worktree root."""
    pr_watch = _load_pr_watch()
    sandbox = tmp_path / "sandbox-state"
    wt = _lane_worktree(tmp_path, marker=str(sandbox))
    vendored = wt / "scripts" / "devkit"
    vendored.mkdir()

    assert pr_watch._resolve_state_root(vendored, wt, None) == sandbox


def test_primary_and_linked_cockpits_share_review_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    primary = tmp_path / "primary"
    linked = tmp_path / "linked cockpit"
    engines = Path("scripts/devkit")
    _fixture_git(tmp_path, "init", "-q", str(primary))
    (primary / engines).mkdir(parents=True)
    shutil.copy2(ENGINE_DIR / "pr_watch.py", primary / engines)
    shutil.copytree(ENGINE_DIR / "lib/state_paths", primary / engines / "lib/state_paths",
                    ignore=shutil.ignore_patterns("tests", "__pycache__"))
    shutil.copy2(ENGINE_DIR / "lib/kitconfig.py", primary / engines / "lib")
    shutil.copy2(ENGINE_DIR / "lib/subprocess_runner.py", primary / engines / "lib")
    _fixture_git(primary, "add", ".")
    _fixture_git(primary, "commit", "-qm", "fixture")
    _fixture_git(primary, "worktree", "add", "-q", "--detach", str(linked))
    monkeypatch.delenv("DEVKIT_STATE_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    view = _green_view(number=9)

    def watcher(checkout: Path) -> ModuleType:
        watch = _load_pr_watch(engine_dir=checkout / engines, use_lane_identity=True)
        monkeypatch.setattr(watch, "_gh_json", lambda args: view)
        monkeypatch.setattr(watch, "fetch_pr_view", lambda pr: (view, [], None))
        monkeypatch.setattr(watch, "fetch_check_details", lambda *a, **kw: watch.CheckDetails([], "ok"))
        return watch

    def poll(watch: ModuleType) -> dict:
        assert watch.main(["9", "--no-persist", "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    main = watcher(primary)
    established = _settle_state(seen=["handled-comment"])
    del established["review_receipt"]
    main.save_state(9, established)
    assert main.main(["9", "--record-review", "fallback:panel", "--head", "abc123",
                      "--lenses", "adversarial,correctness", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["recorded_review"]
    cockpit = watcher(linked)
    assert cockpit.STATE_DIR == main.STATE_DIR == primary / "state/pr-watch"
    assert cockpit.load_seen(9) == {"handled-comment"}
    report = poll(cockpit)
    assert report["review_evidence"]["valid"] and report["mergeable"]
    view["headRefOid"] = "updated"
    moved = poll(cockpit)
    assert not moved["review_evidence"]["valid"] and not moved["mergeable"]
    view["headRefOid"] = "abc123"

    marker = linked / ".devkit_state_root"
    marker.write_text(str(tmp_path / "sandbox"), encoding="utf-8")
    isolated = watcher(linked)
    assert tmp_path / "sandbox/pr-watch" == isolated.STATE_DIR
    assert not poll(isolated)["review_evidence"]["valid"]
    for invalid in (b"relative", b"", b"\xff"):
        marker.write_bytes(invalid)
        assert linked / "state/pr-watch" == watcher(linked).STATE_DIR
    monkeypatch.setenv("DEVKIT_STATE_ROOT", str(tmp_path / "explicit"))
    assert tmp_path / "explicit/pr-watch" == watcher(linked).STATE_DIR


# --------------------------------------------------------------------------- #
# review.require_ci — convergence on a repo with no CI
# --------------------------------------------------------------------------- #


def test_zero_check_pr_can_never_be_green_while_require_ci_holds() -> None:
    """The safe default: no real check ran, so nothing may report green — this is
    what stops an autonomous merge on a PR whose CI never started."""
    pr_watch = _load_pr_watch()

    assert pr_watch.summarize_checks([], require_ci=True)["all_green"] is False
    # An informational-only rollup has no *blocking* check either.
    informational_only = pr_watch.summarize_checks(
        [{"context": "CodeRabbit", "state": "PENDING"}], require_ci=True
    )
    assert informational_only["all_green"] is False
    assert informational_only["informational"] == 1


def test_zero_check_pr_is_green_when_require_ci_is_false() -> None:
    """A repo with no CI at all: without this, `blocking_total > 0` makes `done`
    unreachable forever — the watch loop never terminates and merge always refuses."""
    pr_watch = _load_pr_watch()

    assert pr_watch.summarize_checks([], require_ci=False)["all_green"] is True
    assert (
        pr_watch.summarize_checks(
            [{"context": "CodeRabbit", "state": "PENDING"}], require_ci=False
        )["all_green"]
        is True
    )


def test_require_ci_is_honoured_by_summarize_checks() -> None:
    # RENAMED from `test_require_ci_defaults_to_the_configured_value`: the body
    # no longer checks a configured VALUE, and a review lens rightly called the
    # old name a promise the body did not keep. What it checks is the wiring —
    # whatever `review.require_ci` is set to, an empty check list is non-green
    # exactly when CI is required.
    #
    # `pin_defaults=False` because the ambient value is the input under test.
    # The old `is True` literal made a legitimate `require_ci: false` fail a kit
    # test, which is the same bug this module's loader change exists to remove.
    # That the value is READ from config at all is pinned separately by
    # `test_review_knowledge_is_read_from_config_not_engine_literals`.
    pr_watch = _load_pr_watch(pin_defaults=False)

    assert isinstance(pr_watch._REQUIRE_CI, bool)
    assert pr_watch.summarize_checks([])["all_green"] is (not pr_watch._REQUIRE_CI)


@pytest.mark.parametrize("require_ci", [True, False])
def test_real_checks_are_classified_identically_under_both_settings(
    require_ci: bool,
) -> None:
    """`require_ci` may ONLY change the zero-blocking-check verdict. With real
    checks present, every tally and verdict is byte-identical to today."""
    pr_watch = _load_pr_watch()
    green = [{"name": "tests", "conclusion": "SUCCESS"}]
    pending = [{"name": "tests", "conclusion": None, "status": "IN_PROGRESS"}]
    failing = [{"name": "tests", "conclusion": "FAILURE"}]
    mixed = [
        {"name": "tests", "conclusion": "SUCCESS"},
        {"name": "lint", "conclusion": "ERROR"},
        {"context": "CodeRabbit", "state": "PENDING"},
    ]

    assert pr_watch.summarize_checks(green, require_ci=require_ci) == {
        "total": 1,
        "success": 1,
        "pending": 0,
        "informational": 0,
        "informational_non_green": 0,
        "failing": [],
        "all_green": True,
    }
    assert pr_watch.summarize_checks(pending, require_ci=require_ci)["all_green"] is False
    assert pr_watch.summarize_checks(failing, require_ci=require_ci)["all_green"] is False
    mixed_summary = pr_watch.summarize_checks(mixed, require_ci=require_ci)
    assert mixed_summary["all_green"] is False
    assert mixed_summary["failing"] == [{"name": "lint", "status": "ERROR"}]
    assert mixed_summary["informational"] == 1
    assert mixed_summary["informational_non_green"] == 1


def test_zero_check_pr_still_needs_current_head_review_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`require_ci: false` is not a merge waiver — the receipt becomes THE gate."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "_REQUIRE_CI", False)
    view = _green_view(statusCheckRollup=[])

    without_receipt = pr_watch.build_report(view, [], set())
    stale_receipt = pr_watch.build_report(
        view, [], set(), review_receipt={"head": "older", "source": "fallback:codex"}
    )
    with_receipt = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={"head": "abc123", "source": "fallback:codex"},
        **_settled(view),
    )

    assert without_receipt["checks"]["all_green"] is True
    # With require_ci false a zero-check PR converges; the receipt is then the
    # ONLY thing standing between convergence and merge authorization.
    for report in (without_receipt, stale_receipt, with_receipt):
        assert report["converged"] is True

    assert without_receipt["mergeable"] is False
    assert (
        "independent review evidence is missing for current head"
        in without_receipt["merge_blockers"]
    )
    assert stale_receipt["mergeable"] is False
    assert with_receipt["mergeable"] is True


def test_zero_check_pr_never_settles_done_while_require_ci_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "_REQUIRE_CI", True)

    report = pr_watch.build_report(
        _green_view(statusCheckRollup=[]),
        [],
        set(),
        review_receipt={"head": "abc123", "source": "fallback:codex"},
    )

    assert report["checks"]["all_green"] is False
    assert report["done"] is False


# --------------------------------------------------------------------------- #
# review-bot state: queued vs. unavailable (issues #19 + #23)
# --------------------------------------------------------------------------- #

NOW = datetime(2026, 7, 25, 12, 0, tzinfo=timezone.utc)


def _bot_check(**overrides):
    """One `gh pr checks --json` row for the configured review bot.

    ``identity`` defaults to the REAL reviewer's creator identity, so a test
    whose subject is outage *semantics* keeps testing that and not #95's trust
    boundary. It is the identity GitHub actually reports for this repo's
    CodeRabbit status contexts (`creator.login: coderabbitai[bot]`).

    A test whose subject IS the trust boundary must set ``identity`` explicitly —
    to a forged value, or to ``""`` for the unresolvable case. Both directions are
    pinned in ``test_a_forged_check_cannot_cancel_a_pending_reviewer`` and
    ``test_an_unresolvable_identity_cannot_cancel_but_costs_only_the_grace``; if
    this default ever silently became the *only* thing keeping the outage path
    alive, those two would fail.

    **The default is a claim about the transport, and it was false for one
    release (#535).** Paired with an empty ``description`` it describes a healthy
    pending row — a shape no transport emitted while identity was resolved only
    for outage rows, so every deference test built on it passed against
    production's opposite. The claim holds again now, and what holds it is
    ``test_a_healthy_mid_review_row_gets_its_identity_read_on_the_gh_backend``
    rather than anything in this helper. Nothing in a fixture can pin a
    transport; do not let this default stand in for one.
    """
    detail = {
        "name": "CodeRabbit",
        "state": "SUCCESS",
        "bucket": "pass",
        "description": "",
        "startedAt": "2026-07-25T11:50:00Z",
        "identity": "coderabbitai[bot]",
    }
    detail.update(overrides)
    return detail


def _minutes_ago(minutes: float) -> str:
    return (NOW - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def test_rate_limit_in_a_check_description_is_detected() -> None:
    """Issue #23, the exact repro: PR #22 head 32f3e4f.

    CodeRabbit was rate-limited and said so ONLY in its status-check
    description, on a check whose conclusion was `SUCCESS` and whose name is
    classified informational. Both mechanisms missed it — `unavailable_markers`
    read comment bodies and there was no comment; the check that carried the
    reason was excluded from the blocking tally. A rate-limited bot rendered
    identically to one that reviewed and found nothing.
    """
    pr_watch = _load_pr_watch()

    status = pr_watch.summarize_review_bots(
        [
            _bot_check(description="Review rate limited"),
            {"name": "toolkit", "state": "SUCCESS", "bucket": "pass", "description": ""},
        ],
        [],
        now=NOW,
    )

    assert [(e["bot"], e["surface"]) for e in status["unavailable"]] == [
        ("coderabbit", "check")
    ]
    assert status["unavailable"][0]["reason"] == "review rate limited"
    # An outage is an ACTION signal, never a gate: making it block would need the
    # informational-check exclusion inverted, and that exclusion is what stops a
    # bot which never reports from wedging the loop.
    assert status["blockers"] == []


def test_the_unavailable_marker_matches_both_surface_wordings() -> None:
    """Same bot, same rate limit, ~1h apart on #22 vs #24 — different wording per
    surface. Matching only the comment phrasing is what made detection depend on
    which surface the bot happened to use that time.
    """
    pr_watch = _load_pr_watch()

    assert pr_watch.review_unavailable_reason("Review rate limited") is not None
    assert pr_watch.review_unavailable_reason("review limit reached") is not None


def test_a_queued_bot_blocks_the_merge_gate_but_never_convergence() -> None:
    """Issue #19: on #16 a receipt was recorded while CodeRabbit's check read
    `PENDING — Review queued`; the merge fired and its four valid findings landed
    minutes later.

    The fix has to hold BOTH halves at once, which is why #19 and #23 could not be
    solved separately: the gate must wait for a queued bot, and the watch loop
    must still be able to terminate while it waits.
    """
    pr_watch = _load_pr_watch()

    report = pr_watch.build_report(
        _green_view(),
        [],
        set(),
        review_receipt={"head": "abc123", "source": "fallback:codex"},
        check_details=[
            _bot_check(
                state="PENDING",
                bucket="pending",
                description="Review queued",
                startedAt=_minutes_ago(3),
            )
        ],
        now=NOW,
    )

    assert report["converged"] is True  # the loop can finish — no wedge
    assert report["mergeable"] is False  # but the merge waits for the reviewer
    assert report["done"] is report["mergeable"]  # legacy alias stays in lockstep
    assert any("has not reported yet" in b for b in report["merge_blockers"])


def test_a_pending_bot_past_the_grace_window_stops_blocking() -> None:
    """The anti-wedge bound. A review bot's check can sit pending forever after a
    trivial follow-up commit — the documented reason its check is informational
    in the first place. Without a bound, the #19 fix would reintroduce exactly
    the wedge that exclusion exists to prevent, at the merge gate instead of the
    watch loop.
    """
    pr_watch = _load_pr_watch()

    status = pr_watch.summarize_review_bots(
        [_bot_check(state="PENDING", bucket="pending", startedAt=_minutes_ago(120))],
        [],
        now=NOW,
        grace_minutes=15,
    )

    assert status["blockers"] == []
    assert status["pending"][0]["blocking"] is False


def test_only_a_check_surface_outage_cancels_the_pending_block() -> None:
    """A check says what the bot is doing NOW; a comment says what it once did.

    `collect_comments` returns the whole PR history, unscoped by head or age. If
    a comment could cancel, one transient rate limit on commit 1 would wave
    through every queued review for the rest of the PR — and since rate limits
    are transient by construction, "this bot was rate-limited earlier" is the
    ordinary state of a later poll, not a corner case. That is issue #19 walking
    back in through the door built to close it.
    """
    pr_watch = _load_pr_watch()
    stuck = [_bot_check(state="PENDING", bucket="pending", startedAt=_minutes_ago(1))]
    stale_outage = [
        {"author": "coderabbitai", "review_unavailable_reason": "review limit reached"}
    ]

    assert pr_watch.summarize_review_bots(stuck, [], now=NOW)["blockers"] != []

    # The historical comment is REPORTED (the operator still needs to see that
    # the primary reviewer had an outage) but does not cancel the live block.
    via_comment = pr_watch.summarize_review_bots(stuck, stale_outage, now=NOW)
    assert via_comment["blockers"] != []
    assert via_comment["unavailable"][0]["surface"] == "comment"

    # The bot's own check saying so DOES cancel. A check whose description
    # carries the outage is classified unavailable outright and never counted as
    # pending at all…
    via_check = pr_watch.summarize_review_bots(
        [
            _bot_check(
                state="PENDING",
                bucket="pending",
                description="Review rate limited",
                startedAt=_minutes_ago(1),
            )
        ],
        [],
        now=NOW,
    )
    assert via_check["blockers"] == []
    assert via_check["pending"] == []
    assert via_check["unavailable"][0]["surface"] == "check"

    # …and it also cancels a SECOND, separately-pending check from the same bot,
    # which is the only way a pending entry can survive to be cancelled.
    two_checks = pr_watch.summarize_review_bots(
        [
            _bot_check(description="Review rate limited"),
            _bot_check(
                name="CodeRabbit / incremental",
                state="PENDING",
                bucket="pending",
                startedAt=_minutes_ago(1),
            ),
        ],
        [],
        now=NOW,
    )
    assert two_checks["blockers"] == []
    assert two_checks["pending"][0]["cancelled_by"] == "outage"


def test_a_forged_check_cannot_cancel_a_pending_reviewer() -> None:
    """#95: the demonstration from the issue, as a regression.

    A same-repo PR's own workflow holds `checks: write`, so the PR under review
    can create a check named anything with any description. Named
    `coderabbit-shim` and described `Review rate limited`, it used to be read as
    the configured reviewer announcing an outage — which cancelled the REAL
    reviewer's pending block and opened the merge gate mid-review.

    The forged row is still REPORTED (an operator wants to see it) but may not
    cancel, because its creator is `github-actions`: a workflow's GITHUB_TOKEN
    cannot authenticate as the reviewer's app.
    """
    pr_watch = _load_pr_watch()
    real_pending = _bot_check(
        name="CodeRabbit", state="PENDING", bucket="pending", startedAt=_minutes_ago(1)
    )
    forged = _bot_check(
        name="coderabbit-shim",
        description="Review rate limited",
        # What GitHub records for any check a workflow creates — verified on this
        # repo, whose Actions check carries `app.slug: github-actions`.
        identity="github-actions",
    )

    forged_poll = pr_watch.summarize_review_bots([real_pending, forged], [], now=NOW)

    assert forged_poll["blockers"] != [], "a forged check reopened #95"
    assert forged_poll["pending"][0]["cancelled_by"] is None
    reported = [e for e in forged_poll["unavailable"] if e["surface"] == "check"]
    assert reported[0]["where"] == "coderabbit-shim"
    assert reported[0]["trusted"] is False
    assert reported[0]["identity"] == "github-actions"

    # THE POSITIVE CONTROL. Identical fixture, real creator identity — the cancel
    # still works, so the assertions above are evidence about the trust boundary
    # and not about a fixture that could never cancel anything. Deleting the
    # identity gate makes this pass and the block above fail; breaking the outage
    # path entirely makes this fail.
    genuine_poll = pr_watch.summarize_review_bots(
        [real_pending, _bot_check(name="CodeRabbit / stale", description="Review rate limited")],
        [],
        now=NOW,
    )
    assert genuine_poll["blockers"] == []
    assert genuine_poll["pending"][0]["cancelled_by"] == "outage"
    assert [e for e in genuine_poll["unavailable"] if e["surface"] == "check"][0][
        "trusted"
    ] is True


def test_an_unresolvable_identity_cannot_cancel_but_costs_only_the_grace() -> None:
    """An empty identity is untrusted, and the cost of that is BOUNDED (#95).

    This is the case that decides whether requiring identity is safe as a
    default: an old `gh` without `--slurp`, a missing token, a rate-limited API
    call. All of them resolve no identity, and the answer must not be a wedge.

    Two shapes, both bounded — which is the argument for shipping the gate on by
    default rather than behind an opt-in:

    - a TERMINAL outage row (#23's own case, an outage on an otherwise SUCCESS
      context) creates no pending entry at all, so an unresolved identity costs
      exactly nothing.
    - a NON-TERMINAL one blocks, then ages out at the grace bound like any other
      pending check. It cannot block forever.
    """
    pr_watch = _load_pr_watch()

    # #23's shape: the outage is the bot's ONLY row, and it is terminal.
    terminal = pr_watch.summarize_review_bots(
        [_bot_check(description="Review rate limited", identity="")], [], now=NOW
    )
    assert terminal["blockers"] == []
    assert terminal["pending"] == []
    assert terminal["unavailable"][0]["trusted"] is False

    # A pending row with no resolvable identity blocks while young…
    young = pr_watch.summarize_review_bots(
        [
            _bot_check(
                state="PENDING",
                bucket="pending",
                description="Review rate limited",
                startedAt=_minutes_ago(1),
                identity="",
            )
        ],
        [],
        now=NOW,
    )
    assert young["blockers"] != []

    # …and ages out on its own once past the grace bound, so the worst an
    # unresolvable identity can do is delay a merge by the grace window.
    aged = pr_watch.summarize_review_bots(
        [
            _bot_check(
                state="PENDING",
                bucket="pending",
                description="Review rate limited",
                startedAt=_minutes_ago(1),
                identity="",
            )
        ],
        [],
        now=NOW,
        grace_minutes=15.0,
        pending_since={"coderabbit": _minutes_ago(45)},
    )
    assert aged["blockers"] == []
    assert aged["pending"][0]["cancelled_by"] == "grace"


def test_a_trusted_identity_is_matched_exactly_never_by_prefix() -> None:
    """The #95 fix must not re-import the defect one namespace over.

    A substring/prefix rule on the identity would let `coderabbitai-evil` speak
    for CodeRabbit, which is precisely what an unanchored check-NAME match let
    `coderabbit-shim` do.
    """
    pr_watch = _load_pr_watch()
    bots = ("coderabbit",)

    # Both namespaces the real reviewer can appear under: an app slug on a check
    # run, a `[bot]` login on a status context.
    assert pr_watch._match_bot_identity("coderabbitai", bots) == "coderabbit"
    assert pr_watch._match_bot_identity("coderabbitai[bot]", bots) == "coderabbit"
    assert pr_watch._match_bot_identity("CodeRabbitAI[bot]", bots) == "coderabbit"
    assert pr_watch._match_bot_identity("coderabbit", bots) == "coderabbit"

    for forged in (
        "coderabbitai-evil",
        "coderabbit-shim",
        "xcoderabbitai",
        "github-actions",
        "",
        "[bot]",
    ):
        assert pr_watch._match_bot_identity(forged, bots) is None, forged

    # An extra slug reaches matching only when configured — never inferred.
    assert pr_watch._match_bot_identity("reviewer-app", bots) is None
    assert (
        pr_watch._match_bot_identity(
            "reviewer-app", bots, app_slugs={"coderabbit": frozenset({"reviewer-app"})}
        )
        == "coderabbit"
    )


def test_a_bot_listed_only_by_its_bot_login_is_still_trusted_as_an_app_slug() -> None:
    """The two identity namespaces spell the same service differently (#95).

    A status context reports `creator.login: coderabbitai[bot]`; the same service
    is `coderabbitai` as a check run's `app.slug`. An adopter who enumerated only
    the login form must not silently lose outage detection on the check-run
    surface — so `_trusted_bot_identities` admits each configured entry in its
    `[bot]`-stripped spelling too.

    This is invisible under the SHIPPED config, which happens to list both forms,
    and it was a mutation survivor for exactly that reason: the property was real,
    the default config made it redundant, and no test reached the case where it
    matters.
    """
    pr_watch = _load_pr_watch()
    bots = ("coderabbit",)
    # An adopter who wrote only the `[bot]` login.
    login_only = {"coderabbit": frozenset({"somereviewer[bot]"})}

    assert {"coderabbit", "somereviewer", "somereviewer[bot]"} <= pr_watch._trusted_bot_identities(
        "coderabbit", aliases=login_only, app_slugs={}
    )
    # The app-slug spelling of the login they DID write is trusted…
    assert (
        pr_watch._match_bot_identity("somereviewer", bots, aliases=login_only, app_slugs={})
        == "coderabbit"
    )
    # …and stripping never invents an identity they did not write.
    assert (
        pr_watch._match_bot_identity("somereviewer-evil", bots, aliases=login_only, app_slugs={})
        is None
    )
    assert (
        pr_watch._match_bot_identity("otherreviewer", bots, aliases=login_only, app_slugs={})
        is None
    )


def test_the_render_says_an_untrusted_outage_did_not_cancel_anything() -> None:
    """A reported-but-untrusted outage must not read like a normal one (#95).

    Both entries carry the same `reason`, so without this the operator sees the
    identical "review unavailable" line whether the outage cancelled the pending
    block or was ignored — and the difference is the whole point of the gate.
    """
    pr_watch = _load_pr_watch()
    forged = pr_watch.build_report(
        _green_view(),
        [],
        set(),
        check_details=[
            _bot_check(name="CodeRabbit", state="PENDING", bucket="pending", startedAt=_minutes_ago(1)),
            _bot_check(
                name="coderabbit-shim",
                description="Review rate limited",
                identity="github-actions",
            ),
        ],
        now=NOW,
    )
    forged_text = pr_watch.render(forged)

    assert "does NOT cancel a pending review (#95)" in forged_text
    assert "github-actions" in forged_text
    assert "review.bot_app_slugs" in forged_text

    # The positive control: a genuine outage keeps the plain wording, so the
    # assertions above are about trust and not about any outage line at all.
    genuine = pr_watch.render(
        pr_watch.build_report(
            _green_view(),
            [],
            set(),
            check_details=[_bot_check(description="Review rate limited")],
            now=NOW,
        )
    )
    assert "review unavailable" in genuine
    assert "does NOT cancel" not in genuine


def test_the_newest_posting_owns_a_status_context_identity() -> None:
    """`/commits/{sha}/statuses` returns history, and only the latest row counts.

    A context can be posted to repeatedly — this repo's own head carries three
    `CodeRabbit` rows. If an older row could supply the identity, a forged latest
    posting would inherit the real reviewer's identity from history and its
    description would cancel under a trusted name. That is the fail-open
    direction, so newest wins, computed from `created_at` rather than assumed
    from response order.
    """
    pr_watch = _load_pr_watch()
    # Deliberately NOT newest-first, to prove ordering is computed.
    history = [
        {
            "context": "CodeRabbit",
            "created_at": "2026-08-10T11:00:00Z",
            "id": 1,
            "creator": {"login": "coderabbitai[bot]"},
        },
        {
            "context": "CodeRabbit",
            "created_at": "2026-08-10T12:00:00Z",
            "id": 3,
            "creator": {"login": "github-actions[bot]"},
        },
        {
            "context": "CodeRabbit",
            "created_at": "2026-08-10T11:30:00Z",
            "id": 2,
            "creator": {"login": "coderabbitai[bot]"},
        },
    ]

    assert pr_watch._newest_status_creators(history) == {"CodeRabbit": "github-actions[bot]"}

    # Reversing the input cannot change the answer.
    assert pr_watch._newest_status_creators(list(reversed(history))) == {
        "CodeRabbit": "github-actions[bot]"
    }

    # Same second: the monotonic id breaks the tie. The two rows are ordered
    # OPPOSITELY by id and by login on purpose — higher id is "a", higher login is
    # "b" — so only an implementation that really consults the id can return "a".
    # An earlier version of this fixture had id and login agreeing ("b" both
    # ways), which meant replacing the id with a constant passed the whole suite:
    # the property was named in the comment above and pinned by nothing.
    same_second = [
        {"context": "c", "created_at": "2026-08-10T12:00:00Z", "id": 9, "creator": {"login": "a"}},
        {"context": "c", "created_at": "2026-08-10T12:00:00Z", "id": 4, "creator": {"login": "b"}},
    ]
    assert pr_watch._newest_status_creators(same_second) == {"c": "a"}

    # A malformed row cannot crash the resolver.
    assert pr_watch._newest_status_creators(
        ["not-a-dict", {"context": ""}, {"context": "c", "creator": "nope"}]
    ) == {"c": ""}

    # A NEWER malformed row does replace an older good identity, and that is the
    # intended direction: eviction here can only downgrade a context to
    # untrusted, never forge a trusted one. Stated as a test rather than a
    # comment because the safety of the whole helper rests on which way this
    # goes — resolving to the older row's identity is the fail-open shape
    # `_newest_status_creators` exists to prevent.
    assert pr_watch._newest_status_creators(
        [
            {
                "context": "c",
                "created_at": "2026-08-10T11:00:00Z",
                "id": 1,
                "creator": {"login": "coderabbitai[bot]"},
            },
            {"context": "c", "created_at": "2026-08-10T12:00:00Z", "id": 2, "creator": "nope"},
        ]
    ) == {"c": ""}


def test_a_status_rows_identity_comes_from_the_creator_join() -> None:
    """The combined-status endpoint has no `creator`, so identity is joined in.

    Verified against this repo: `/commits/{sha}/status` returns only
    `avatar_url, context, created_at, description, id, node_id, state,
    target_url, updated_at, url` — no creator anywhere. A check RUN needs no join
    because it carries its own `app`.
    """
    pr_watch = _load_pr_watch()
    check_runs = [
        {
            "name": "toolkit",
            "status": "completed",
            "conclusion": "success",
            "app": {"slug": "github-actions"},
        }
    ]
    statuses = [{"context": "CodeRabbit", "state": "success", "description": "Review completed"}]

    joined = pr_watch._rest_check_rows(
        check_runs, statuses, status_creators={"CodeRabbit": "coderabbitai[bot]"}
    )
    assert joined[0]["identity"] == "github-actions"
    assert joined[1]["identity"] == "coderabbitai[bot]"

    # No join performed (the identity read was skipped or failed) -> untrusted,
    # never a silent trust.
    unjoined = pr_watch._rest_check_rows(check_runs, statuses)
    assert unjoined[1]["identity"] == ""
    # …but the check run's own identity does not depend on the join at all.
    assert unjoined[0]["identity"] == "github-actions"


def test_an_ambiguous_check_name_resolves_to_no_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two check runs sharing a name must collapse to no identity (#95).

    `gh pr checks` rows carry nothing to tell same-named runs apart, so the join
    is by name. Picking the trusted one would be the fail-open guess: a forged
    run named exactly `CodeRabbit` would lend its description the real app's
    identity. An attacker can always force this state, so it has to be the
    harmless one.
    """
    pr_watch = _load_pr_watch()

    def fake_pages(path: str):
        if "check-runs" in path:
            return [
                {
                    "check_runs": [
                        {"name": "CodeRabbit", "app": {"slug": "coderabbitai"}},
                        {"name": "CodeRabbit", "app": {"slug": "github-actions"}},
                        {"name": "toolkit", "app": {"slug": "github-actions"}},
                    ]
                }
            ]
        return [[]]

    monkeypatch.setattr(pr_watch, "_gh_api_pages", fake_pages)

    resolved = pr_watch._gh_identity_map("deadbeef")

    assert "CodeRabbit" not in resolved
    # An unambiguous name in the same payload still resolves — otherwise this
    # test would pass against a function that returned {} unconditionally.
    assert resolved["toolkit"] == "github-actions"


def test_a_gh_spawn_failure_in_the_identity_read_cannot_crash_the_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The optional identity lookup also tolerates a raw transport error."""
    pr_watch = _load_pr_watch()

    for raiser in (
        FileNotFoundError("gh: No such file or directory"),
        OSError(12, "Cannot allocate memory"),
        subprocess.SubprocessError("spawn failed"),
        subprocess.CalledProcessError(1, "gh"),
    ):

        def boom(*args, _exc=raiser, **kwargs):
            raise _exc

        monkeypatch.setattr(pr_watch, "_gh", boom)

        # Degrades to no pages, so no identity — never a raise.
        assert pr_watch._gh_api_pages("repos/x/y/commits/abc/check-runs") == []
        assert pr_watch._gh_identity_map("abc") == {}

    # A positive control: with `_gh` working, pages really do come back — so the
    # assertions above are about the guard and not about a function that returns
    # {} regardless.
    monkeypatch.setattr(
        pr_watch,
        "_gh",
        lambda *a, **k: '[{"check_runs": [{"name": "toolkit", "app": {"slug": "github-actions"}}]}]',
    )
    assert pr_watch._gh_identity_map("abc") == {"toolkit": "github-actions"}

    # The SECOND `_gh` call on this path: resolving the head sha when the caller
    # supplied none. It goes through `_gh_head_sha`, which guards the same
    # error classes — reached end-to-end through `fetch_check_details` rather than by
    # calling the helper, because that is the contract that must not raise.
    class _Result:
        def __init__(self) -> None:
            # A bot-named row WITH an outage marker, so `_outage_row_present` is
            # true and the identity read is actually attempted.
            self.stdout = (
                '[{"name":"CodeRabbit","state":"SUCCESS","bucket":"pass",'
                '"description":"Review rate limited"}]'
            )
            self.returncode = 0
            self.stderr = ""

    monkeypatch.setattr(pr_watch.subprocess, "run", lambda *a, **k: _Result())

    def _gh_boom(*a, **k):
        raise OSError("gh vanished between backend resolution and this call")

    monkeypatch.setattr(pr_watch, "_gh", _gh_boom)

    # No `head_sha=`, so the sha fallback runs and raises inside `_gh_json`.
    details = pr_watch.fetch_check_details(1)

    assert details.signal == "ok"
    assert details.rows[0]["identity"] == ""
    # …and the unresolved identity means the outage cannot cancel anything.
    assert (
        pr_watch.summarize_review_bots(details.rows, [], now=NOW)["unavailable"][0]["trusted"]
        is False
    )


def test_a_failed_identity_read_keeps_the_rows_it_already_had(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transient failure in the identity read must not blank the bot signal.

    The rows are already fetched and already carry the outage marker by the time
    the identity read runs. If a 403 or a network blip on that third call
    discarded them, #19's and #23's guards would go dark for the whole poll — the
    same "silent bypass" shape as the wrong-reader defect, reached by ordinary
    flakiness rather than by a bug. Degrading to no-identity keeps every row and
    costs at most the grace window.

    Also the transport-parity check: `_gh_api_pages` already swallows these
    classes and returns `{}` while keeping its rows, and this file's own doctrine
    says the REST path's job is parity with `gh`.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    calls: list[str] = []

    def _get(url: str, token: str, **_kw):
        calls.append(url)
        if "/statuses?" in url:
            # Transient, and specifically NOT a shape problem — the failure the
            # wrong-reader fix cannot help with.
            raise RuntimeError("GitHub API GET … returned 403 (secondary rate limit)")
        if "check-runs" in url:
            return {"total_count": 0, "check_runs": []}, None
        if "/status?" in url:
            return {
                "total_count": 1,
                "state": "success",
                "statuses": [
                    {
                        "context": "CodeRabbit",
                        "state": "success",
                        "description": "Review rate limited",
                    }
                ],
            }, None
        if "pulls/5" in url:
            return {"head": {"sha": "abc123"}}, None
        raise AssertionError(f"unrouted GET {url}")

    monkeypatch.setattr(pr_watch, "_http_get", _get)

    details = pr_watch.fetch_check_details(5, bots=("coderabbit",))

    # The identity read was attempted and failed…
    assert any("/statuses?" in url for url in calls), calls
    # …and the row survived it, rather than the signal going dark.
    assert details.signal == "ok"
    assert [row["name"] for row in details.rows] == ["CodeRabbit"]
    assert details.rows[0]["description"] == "Review rate limited"

    # The outage is still REPORTED, just not trusted — so the panel signal
    # survives while the cancel does not.
    bots = pr_watch.summarize_review_bots(
        details.rows, [], now=NOW, bots=("coderabbit",), signal=details.signal
    )
    assert bots["unavailable"][0]["trusted"] is False
    assert bots["unavailable"][0]["identity"] == ""


def test_the_real_gh_head_sha_drives_the_head_move_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise `_gh_head_sha` ITSELF, not a stand-in for it.

    The head-move guard's other test patches `_gh_head_sha` to canned strings, so
    hardwiring its real body to a constant left the entire suite green. That is the
    same "mocked the helper under test" shape that made the wrong-reader CRITICAL
    invisible while 500+ new test lines were already in the diff — so the guard
    against a bypass had an illusory safety net of exactly the kind this loop keeps
    finding.

    Here only `subprocess.run` is stubbed, at the process boundary. `_gh`,
    `_gh_json` and `_gh_head_sha` all run for real, and both guard directions are
    driven end-to-end through `fetch_check_details`.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "_resolve_backend", lambda: ("gh", None))
    monkeypatch.setattr(
        pr_watch, "_gh_identity_map", lambda _sha: {"CodeRabbit": "coderabbitai[bot]"}
    )

    class _Result:
        def __init__(self, stdout: str) -> None:
            self.stdout = stdout
            self.returncode = 0
            self.stderr = ""

    head = {"sha": "abc123"}
    seen: list[list[str]] = []

    def _run(cmd, **_kwargs):
        seen.append(list(cmd))
        if "checks" in cmd:
            return _Result(
                '[{"name":"CodeRabbit","state":"SUCCESS","bucket":"pass",'
                '"description":"Review rate limited"}]'
            )
        if "view" in cmd:
            return _Result(json.dumps({"headRefOid": head["sha"]}))
        raise AssertionError(f"unexpected gh call: {cmd}")

    monkeypatch.setattr(pr_watch.subprocess, "run", _run)

    # The real helper parses `headRefOid` — the success path nothing reached.
    assert pr_watch._gh_head_sha(5) == "abc123"

    # Head STEADY: the real helper agrees with the supplied sha, identity stands.
    steady = pr_watch.fetch_check_details(5, bots=("coderabbit",), head_sha="abc123")
    assert steady.rows[0]["identity"] == "coderabbitai[bot]"
    assert any("view" in cmd for cmd in seen), seen

    # Head MOVED: the real helper reports a different sha, identity is dropped.
    head["sha"] = "def456"
    moved = pr_watch.fetch_check_details(5, bots=("coderabbit",), head_sha="abc123")
    assert moved.rows[0]["identity"] == ""

    # And with no `head_sha` supplied, the real helper is what resolves it, so a
    # steady head still resolves identity through two live reads of the same sha.
    resolved = pr_watch.fetch_check_details(5, bots=("coderabbit",))
    assert resolved.rows[0]["identity"] == "coderabbitai[bot]"


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("gh failed"),
        OSError("gh is not installed"),
        subprocess.SubprocessError("spawn failed"),
        json.JSONDecodeError("bad", "doc", 0),
        AttributeError("None has no attribute get"),
    ],
)
def test_gh_head_sha_swallows_every_class_it_declares(
    monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    """Each class in `_gh_head_sha`'s except tuple must actually be exercised.

    Trimming that tuple to `OSError` alone left the suite green, so the breadth was
    documented and unverified. It matters because this helper is reached from
    `fetch_check_details`, which is documented as never raising and whose caller in
    `main` sits outside the try — an escaping class crashes the poll before
    `persist_poll` and wedges every later poll.
    """
    pr_watch = _load_pr_watch()

    def _boom(*_a, **_k):
        raise exc

    monkeypatch.setattr(pr_watch, "_gh", _boom)

    assert pr_watch._gh_head_sha(5) == ""


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("returned list, expected a JSON object"),
        OSError("connection reset"),
        KeyError("statuses"),
        ValueError("bad json"),
        AttributeError("NoneType has no attribute get"),
        TypeError("string indices must be integers"),
    ],
)
def test_the_rest_identity_read_swallows_every_class_it_declares(
    monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    """Same for the REST inner try: trimming it to `RuntimeError` stayed green.

    Every class here must leave the already-fetched rows intact rather than
    blanking the bot signal, which is the whole point of that inner try.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)

    def _get(url: str, token: str, **_kw):
        if "/statuses?" in url:
            raise exc
        if "check-runs" in url:
            return {"total_count": 0, "check_runs": []}, None
        if "/status?" in url:
            return {
                "total_count": 1,
                "state": "success",
                "statuses": [
                    {
                        "context": "CodeRabbit",
                        "state": "success",
                        "description": "Review rate limited",
                    }
                ],
            }, None
        if "pulls/5" in url:
            return {"head": {"sha": "abc123"}}, None
        raise AssertionError(f"unrouted GET {url}")

    monkeypatch.setattr(pr_watch, "_http_get", _get)

    details = pr_watch.fetch_check_details(5, bots=("coderabbit",))

    assert details.signal == "ok"
    assert [row["name"] for row in details.rows] == ["CodeRabbit"]
    assert details.rows[0]["identity"] == ""


def test_a_head_move_during_the_gh_identity_read_drops_every_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`gh pr checks` reports the CURRENT head and carries no sha (#95 TOCTOU).

    Identities are resolved for a specific sha, so a push landing between the two
    calls leaves rows from one commit joined BY NAME to identities from another. A
    same-repo PR can push — the capability #95 already assumes — so a forged row
    on the new commit could otherwise inherit the real reviewer's identity from a
    same-named check on the old one, bypassing this PR's own guard.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "_resolve_backend", lambda: ("gh", None))

    class _Result:
        def __init__(self) -> None:
            self.stdout = (
                '[{"name":"CodeRabbit","state":"SUCCESS","bucket":"pass",'
                '"description":"Review rate limited"}]'
            )
            self.returncode = 0
            self.stderr = ""

    monkeypatch.setattr(pr_watch.subprocess, "run", lambda *a, **k: _Result())
    monkeypatch.setattr(
        pr_watch,
        "_gh_identity_map",
        lambda _sha: {"CodeRabbit": "coderabbitai[bot]"},
    )

    # Head UNCHANGED: the identity stands and the genuine outage can cancel.
    monkeypatch.setattr(pr_watch, "_gh_head_sha", lambda _pr: "abc123")
    steady = pr_watch.fetch_check_details(5, bots=("coderabbit",), head_sha="abc123")
    assert steady.rows[0]["identity"] == "coderabbitai[bot]"

    # Head MOVED between the rows read and the identity read: every identity is
    # dropped, so nothing can cancel on a cross-commit name join.
    monkeypatch.setattr(pr_watch, "_gh_head_sha", lambda _pr: "def456")
    moved = pr_watch.fetch_check_details(5, bots=("coderabbit",), head_sha="abc123")
    assert moved.rows[0]["identity"] == ""
    assert (
        pr_watch.summarize_review_bots(
            moved.rows, [], now=NOW, bots=("coderabbit",)
        )["unavailable"][0]["trusted"]
        is False
    )


def test_the_gh_backend_resolves_a_status_contexts_creator_across_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The `gh` backend's STATUS-context identity path, which is the one that
    matters most on this repo and was pinned by nothing.

    CodeRabbit posts a status context here, not a check run — verified against
    this repo's own PR heads. So on the default backend the reviewer's identity
    arrives exclusively through the plural-statuses read and its page-list
    flattening. Emptying that flattening left the whole suite green while every
    genuine outage silently became untrusted: fail-closed, so bounded, but it
    disables #23's acceleration for the primary reviewer on the default backend.

    The two endpoints' `--paginate --slurp` shapes differ and both are exercised
    here: check-runs yields page OBJECTS, statuses yields page LISTS. Two status
    pages, so a flattening that only reads the first is caught too.
    """
    pr_watch = _load_pr_watch()

    def fake_pages(path: str):
        if "check-runs" in path:
            return [{"check_runs": [{"name": "toolkit", "app": {"slug": "github-actions"}}]}]
        return [
            [
                {
                    "context": "CodeRabbit",
                    "created_at": "2026-08-10T11:00:00Z",
                    "id": 1,
                    "creator": {"login": "coderabbitai[bot]"},
                }
            ],
            [
                {
                    "context": "legacy/ci",
                    "created_at": "2026-08-10T11:30:00Z",
                    "id": 2,
                    "creator": {"login": "some-ci[bot]"},
                }
            ],
        ]

    monkeypatch.setattr(pr_watch, "_gh_api_pages", fake_pages)

    resolved = pr_watch._gh_identity_map("abc")

    assert resolved["CodeRabbit"] == "coderabbitai[bot]"
    # From the SECOND page, so a first-page-only flattening fails here.
    assert resolved["legacy/ci"] == "some-ci[bot]"
    # The check-run surface still resolves in the same call.
    assert resolved["toolkit"] == "github-actions"

    # End to end: that identity is what lets the real reviewer's outage cancel.
    outage = pr_watch.summarize_review_bots(
        [
            _bot_check(
                name="CodeRabbit",
                description="Review rate limited",
                identity=resolved["CodeRabbit"],
            )
        ],
        [],
        now=NOW,
    )
    assert outage["unavailable"][0]["trusted"] is True


def test_identity_is_read_only_when_a_row_could_cancel_something() -> None:
    """`_outage_row_present` — "could a row CANCEL a pending block".

    Both directions of that one question, pinned together: a row that could
    cancel something must reach the fetch, and one that could not must not be
    the reason for it.

    **This is no longer the whole fetch precondition**, and reading it as one is
    #535. `fetch_check_details` gates on `_identity_read_needed`, which is
    strictly wider — a healthy PENDING bot row has no cancel to make and still
    needs its identity, because the report's mid-review deference consumes
    `trusted`. The assertions below stayed true throughout that defect, which is
    why they did not catch it. See
    `test_identity_read_needed_is_wider_than_the_outage_predicate` for the
    predicate the call sites actually use.
    """
    pr_watch = _load_pr_watch()
    bots = ("coderabbit",)

    # Healthy reviewer, nothing to cancel.
    assert not pr_watch._outage_row_present([_bot_check()], bots)
    assert not pr_watch._outage_row_present(
        [_bot_check(state="PENDING", bucket="pending")], bots
    )
    # A non-bot check carrying outage-shaped text is not the reviewer's outage.
    assert not pr_watch._outage_row_present(
        [{"name": "toolkit", "description": "Review rate limited"}], bots
    )
    # A bot-named row with an outage marker is exactly the case that needs it —
    # including the forged name, which is the whole point: the fetch must happen
    # so the identity can be judged.
    assert pr_watch._outage_row_present(
        [_bot_check(description="Review rate limited")], bots
    )
    assert pr_watch._outage_row_present(
        [{"name": "coderabbit-shim", "description": "Review rate limited"}], bots
    )


def test_configured_bot_app_slugs_reach_runtime_matching(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`review.bot_app_slugs` must reach the outage decision, not just parse."""
    _load_pr_watch()
    kitconfig = sys.modules["kitconfig"]
    monkeypatch.setattr(
        kitconfig,
        "load_config",
        lambda *args, **kwargs: {
            "review": {
                "bots": ["otherbot"],
                "bot_app_slugs": {"otherbot": ["otherbot-review-app"]},
                "unavailable_markers": ["review offline"],
            }
        },
    )

    runtime = _load_pr_watch(pin_defaults=False)

    assert {"otherbot": frozenset({"otherbot-review-app"})} == runtime._REVIEW_BOT_APP_SLUGS
    outage = runtime.summarize_review_bots(
        [
            {
                "name": "otherbot",
                "state": "PENDING",
                "bucket": "pending",
                "description": "review offline",
                "identity": "otherbot-review-app",
                "startedAt": _minutes_ago(1),
            }
        ],
        [],
        now=NOW,
    )
    assert outage["unavailable"][0]["trusted"] is True
    assert outage["blockers"] == []


def test_a_non_reviewer_commenter_cannot_speak_for_the_bot() -> None:
    """Comment authors are attacker-controlled on a public repo; check names are
    the repo's own. Matching them by the same loose rule is what would let
    `xcoderabbit` posting "review skipped" impersonate the reviewer.
    """
    pr_watch = _load_pr_watch()
    bots = ("coderabbit",)

    assert pr_watch._match_bot("CodeRabbit", bots) == "coderabbit"
    assert pr_watch._match_bot("Review / CodeRabbit", bots) == "coderabbit"
    # Authors are anchored: the real bot logins match, a lookalike does not.
    assert pr_watch._match_bot("coderabbitai", bots, anchored=True) == "coderabbit"
    assert pr_watch._match_bot("coderabbitai[bot]", bots, anchored=True) == "coderabbit"
    assert pr_watch._match_bot("xcoderabbit", bots, anchored=True) is None
    assert pr_watch._match_bot("coderabbit-impersonator", bots, anchored=True) is None

    # …and quoted outage text from a non-reviewer never becomes an outage signal.
    comments = pr_watch.collect_comments(
        {
            "comments": [
                {
                    "id": "lookalike-1",
                    "author": {"login": "xcoderabbit"},
                    "body": "Review skipped — Draft detected.",
                }
            ]
        },
        [],
    )
    assert comments[0]["review_unavailable_reason"] is None
    status = pr_watch.summarize_review_bots(
        [_bot_check(state="PENDING", bucket="pending", startedAt=_minutes_ago(1))],
        comments,
        now=NOW,
    )
    assert status["unavailable"] == []
    assert status["blockers"] != []


def test_a_corrupt_or_foreign_clock_value_is_replaced_not_trusted() -> None:
    """`age = parse(stored) or 0.0` would pin an unreadable value at the
    maximally-blocking age AND write it straight back, so every later poll
    re-reads the same poison and the gate blocks forever — a wedge dressed as a
    guard.

    Anything unreadable is treated as "no clock yet" and restamped, whatever
    wrote it: a corrupt file, an older engine, a richer future format.
    """
    pr_watch = _load_pr_watch()
    zero_time = [
        _bot_check(state="PENDING", bucket="pending", startedAt="0001-01-01T00:00:00Z")
    ]

    for poison in (12345, {"at": "2026-07-25T11:00:00Z"}, "0001-01-01T00:00:00+00:00", ""):
        status = pr_watch.summarize_review_bots(
            zero_time, [], now=NOW, pending_since={"coderabbit": poison}
        )
        # Blocks now (age 0 is a real first sighting)…
        assert status["blockers"] != [], poison
        # …but the poison is GONE, replaced by a timestamp that will age out.
        assert status["pending_since"]["coderabbit"] == NOW.isoformat(), poison
        later = pr_watch.summarize_review_bots(
            zero_time,
            [],
            now=NOW + timedelta(minutes=20),
            pending_since=status["pending_since"],
        )
        assert later["blockers"] == [], poison


def test_a_check_with_no_usable_timestamp_falls_back_to_an_observed_clock() -> None:
    """The grace clock cannot come from the check alone — found by running this.

    CodeRabbit's pending status context reports `startedAt: 0001-01-01T00:00:00Z`
    (the zero time). An implementation that reads only the check therefore has no
    age for the one bot the guard exists for, and quietly stops guarding it. The
    first cut of this feature did exactly that, and printed "age unmeasurable,
    NOT blocking" against a live review-in-progress on PR #25.
    """
    pr_watch = _load_pr_watch()
    zero_time = [
        _bot_check(state="PENDING", bucket="pending", startedAt="0001-01-01T00:00:00Z")
    ]

    first = pr_watch.summarize_review_bots(zero_time, [], now=NOW)

    assert first["blockers"] != []  # unseen ⇒ age 0 ⇒ blocking, not waved through
    assert first["pending"][0]["age_source"] == "observed"
    assert first["pending_since"] == {"coderabbit": NOW.isoformat()}

    # …and OUR clock advances, so it always reaches the bound. This is what makes
    # the fallback safe: the block expires on its own, with no wedge to escape.
    later = pr_watch.summarize_review_bots(
        zero_time,
        [],
        now=NOW + timedelta(minutes=20),
        pending_since=first["pending_since"],
    )
    assert later["blockers"] == []
    assert later["pending"][0]["age_minutes"] == 20.0


def test_the_observed_clock_is_head_scoped_and_self_describing() -> None:
    """A clock that restarts every poll never advances, and a guard that never
    advances is a permanent block rather than a bounded one.

    It is stored as `{"head": sha, "bots": {...}}` rather than scoped by the
    sibling `state["head"]` — that field is the false-settle guard's input, and
    putting two intents on one key would mean a second writer maintaining the
    field that decides whether a just-pushed commit may settle.
    """
    pr_watch = _load_pr_watch()
    clock = {"coderabbit": NOW.isoformat()}
    state = pr_watch.write_pending_since({}, "abc123", clock)

    assert state["bot_pending_since"] == {"head": "abc123", "bots": clock}
    assert pr_watch.read_pending_since(state, "abc123") == clock
    # A push means a fresh review: the clock is discarded, not aged.
    assert pr_watch.read_pending_since(state, "def456") == {}
    # Corrupt / legacy / absent state degrades to "no clock", never to a crash.
    for bad in ({}, {"bot_pending_since": "nonsense"}, {"bot_pending_since": {}}):
        assert pr_watch.read_pending_since(bad, "abc123") == {}
    # An empty clock is dropped rather than persisted as a husk.
    assert "bot_pending_since" not in pr_watch.write_pending_since({}, "abc123", {})


def test_persist_poll_carries_the_clock_so_a_later_poll_can_age_it_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The round trip through the REAL persistence writer.

    `persist_poll` is the single source of truth for what a poll stores. A test
    that rebuilt that shape by hand could pass while the engine silently dropped
    the clock — and a dropped clock reads as "first sighting" forever, which is a
    permanent block rather than a bounded one.
    """
    pr_watch = _load_pr_watch()
    zero_time = [
        _bot_check(state="PENDING", bucket="pending", startedAt="0001-01-01T00:00:00Z")
    ]
    store: dict = {}
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: store.update(state))
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: dict(store))

    first = pr_watch.build_report(
        _green_view(), [], set(), check_details=zero_time, now=NOW
    )
    pr_watch.persist_poll(7, first, set())

    assert store["bot_pending_since"] == {
        "head": "abc123",
        "bots": {"coderabbit": NOW.isoformat()},
    }
    assert first["review_bots"]["blockers"] != []

    aged = pr_watch.build_report(
        _green_view(),
        [],
        set(),
        check_details=zero_time,
        now=NOW + timedelta(minutes=20),
        prior_head=store["head"],
        prior_pending_since=pr_watch.read_pending_since(store, "abc123"),
    )
    assert aged["review_bots"]["blockers"] == []


def test_a_reported_bot_drops_out_of_the_persisted_clock() -> None:
    """Otherwise a stale entry outlives the pending state it timed, and a later
    re-review inherits an already-expired clock instead of a fresh window."""
    pr_watch = _load_pr_watch()

    status = pr_watch.summarize_review_bots(
        [_bot_check()],  # terminal — the bot reported
        [],
        now=NOW,
        pending_since={"coderabbit": (NOW - timedelta(minutes=5)).isoformat()},
    )

    assert status["pending"] == []
    assert status["pending_since"] == {}


def test_an_outage_stays_visible_after_the_notice_comment_is_acked() -> None:
    """The comment surface used to be the ONLY record that the primary reviewer
    never ran — and `--mark-seen` erases it from `new_comments`. Aggregating the
    outage separately is what keeps the gap readable at merge time rather than
    reconstructible only from the PR thread.
    """
    pr_watch = _load_pr_watch()
    view = _green_view(
        comments=[
            {
                "id": "c1",
                "author": {"login": "coderabbitai"},
                "body": "Review limit reached — try again later.",
            }
        ]
    )

    report = pr_watch.build_report(
        view,
        [],
        # Every key of that comment already acked: it is gone from new_comments.
        set(pr_watch.build_report(view, [], set(), now=NOW)["all_seen_keys"]),
        review_receipt={"head": "abc123", "source": "fallback:codex"},
        now=NOW,
    )

    assert report["new_comments"] == []
    assert report["review_bots"]["unavailable"][0]["reason"] == "review limit reached"
    assert "review unavailable" in pr_watch.render(report)


def test_a_bot_that_never_posts_a_check_blocks_nothing() -> None:
    """The repo with no review bot, and the bot that simply does not run on this
    PR. Absent is not pending: an empty rollup must add no blocker at all.
    """
    pr_watch = _load_pr_watch()

    assert pr_watch.summarize_review_bots([], [], now=NOW)["blockers"] == []
    assert (
        pr_watch.summarize_review_bots(
            [{"name": "toolkit", "state": "PENDING", "bucket": "pending"}], [], now=NOW
        )["blockers"]
        == []
    )
    assert (
        pr_watch.summarize_review_bots(
            [_bot_check(state="PENDING", bucket="pending")], [], now=NOW, bots=()
        )["blockers"]
        == []
    )


def test_check_detail_fetch_never_raises_and_degrades_to_no_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`gh pr checks` exits non-zero for ordinary states (8 = something pending,
    1 = something failing) and errors outright on a PR with no checks. Trusting
    the exit code would drop the bot signal on the most common polls; raising
    would wedge the loop on a PR that has none.
    """
    pr_watch = _load_pr_watch()

    class _Result:
        def __init__(self, stdout: str, returncode: int) -> None:
            self.stdout = stdout
            self.returncode = returncode
            self.stderr = ""

    monkeypatch.setattr(
        pr_watch.subprocess,
        "run",
        lambda *a, **k: _Result('[{"name":"CodeRabbit","state":"PENDING"}]', 8),
    )
    # `identity` is present on every row even on a healthy poll where the #95
    # identity read never ran — the key's presence must not depend on that, or a
    # caller indexing it raises on the common path.
    assert pr_watch.fetch_check_details(1) == (
        [{"name": "CodeRabbit", "state": "PENDING", "identity": ""}],
        "ok",
    )

    monkeypatch.setattr(
        pr_watch.subprocess, "run", lambda *a, **k: _Result("no checks reported", 1)
    )
    assert pr_watch.fetch_check_details(1) == ([], "unavailable")

    def _boom(*a, **k):
        raise OSError("gh is not installed")

    monkeypatch.setattr(pr_watch.subprocess, "run", _boom)
    assert pr_watch.fetch_check_details(1) == ([], "unavailable")

    # No bots configured is a THIRD state: nothing to read, not a failed read.
    assert pr_watch.fetch_check_details(1, bots=()) == ([], "skipped")


def test_losing_the_bot_signal_warns_once_rather_than_degrading_silently(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Both new guards depend on this fetch, so a silent `[]` disables them
    without a trace.

    An older `gh` that rejects one of the requested `--json` fields fails exactly
    this way, and "checked and clean" would be indistinguishable from "never
    checked" — the failure mode that cost this repo three silent-no-op bugs in
    one session. Once per process, not per poll: a warning repeated every round
    of a watch loop is skimmed past exactly like silence.
    """
    pr_watch = _load_pr_watch()

    class _Result:
        stdout = ""
        stderr = 'unknown JSON field: "startedAt"'
        returncode = 1

    monkeypatch.setattr(pr_watch.subprocess, "run", lambda *a, **k: _Result())

    assert pr_watch.fetch_check_details(1).rows == []
    first = capsys.readouterr().err
    assert "unknown JSON field" in first
    assert "will not be detected" in first

    assert pr_watch.fetch_check_details(1).rows == []
    assert capsys.readouterr().err == ""  # not once per poll


def test_record_review_refuses_while_the_bot_is_still_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The #16 sequence, mechanized at the moment the judgment is made.

    Every input `decide_done` could see was correct at that instant — CI green,
    no unacked comments, a receipt bound to the exact head. The one thing that
    was wrong was the reviewer's own state, which nothing consulted.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch,
        "_gh_json",
        lambda args: {"number": 16, "headRefOid": "abc123"},
    )
    monkeypatch.setattr(
        pr_watch,
        "fetch_check_details",
        lambda pr, **kw: pr_watch.CheckDetails(
            [
                _bot_check(
                    state="PENDING",
                    bucket="pending",
                    description="Review queued",
                    startedAt=_minutes_ago(2),
                )
            ],
            "ok",
        ),
    )
    recorded: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: recorded.append(state))
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {})

    with pytest.raises(ValueError, match="has not reported yet"):
        pr_watch.record_review(16, "fallback:codex", "abc123", now=NOW)
    # No receipt was persisted. The grace clock IS written on the refusal path —
    # without it a cold `--record-review` restarts the clock at zero on every
    # retry, so the refusal could never expire.
    assert all("review_receipt" not in state for state in recorded)

    # The documented override is the only way past it, and it is explicit.
    pr_watch.record_review(
        16, "fallback:codex", "abc123", allow_pending_bot=True, now=NOW
    )
    assert recorded[-1]["review_receipt"]["source"] == "fallback:codex"


def test_a_cold_record_review_refusal_expires_instead_of_wedging(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`--record-review` outside a poll loop must still see a clock that advances.

    The bot here reports no usable timestamp (CodeRabbit's real behaviour), so
    the clock is the engine's own first sighting. If the refusal path did not
    persist it, every retry would restart at zero and the only way past would be
    the override — a wedge dressed as a guard.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch,
        "_gh_json",
        lambda args: {"number": 16, "headRefOid": "abc123"},
    )
    monkeypatch.setattr(
        pr_watch,
        "fetch_check_details",
        lambda pr, **kw: pr_watch.CheckDetails(
            [
                _bot_check(
                    state="PENDING", bucket="pending", startedAt="0001-01-01T00:00:00Z"
                )
            ],
            "ok",
        ),
    )
    store: dict = {}
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: store.update(state))
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: dict(store))

    with pytest.raises(ValueError, match="has not reported yet"):
        pr_watch.record_review(16, "fallback:codex", "abc123", now=NOW)
    assert store["bot_pending_since"] == {
        "head": "abc123",
        "bots": {"coderabbit": NOW.isoformat()},
    }

    # Retrying still refuses, and — the point — does NOT reset the clock.
    with pytest.raises(ValueError, match="has not reported yet"):
        pr_watch.record_review(
            16, "fallback:codex", "abc123", now=NOW + timedelta(minutes=1)
        )
    assert store["bot_pending_since"]["bots"] == {"coderabbit": NOW.isoformat()}

    # …so past the grace window it goes through on its own, with no override.
    pr_watch.record_review(
        16, "fallback:codex", "abc123", now=NOW + timedelta(minutes=20)
    )
    assert store["review_receipt"]["source"] == "fallback:codex"


def test_record_review_allows_the_fallback_when_the_bot_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refusal must not block the path it exists to protect.

    "A blocked bot is an action signal, run the fallback" is the doctrine — so
    once the bot's own check reports the outage, the fallback receipt goes
    through immediately rather than waiting out the grace window.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch, "_gh_json", lambda args: {"number": 22, "headRefOid": "32f3e4f"}
    )
    monkeypatch.setattr(
        pr_watch,
        "fetch_check_details",
        lambda pr, **kw: pr_watch.CheckDetails(
            [
                _bot_check(
                    state="PENDING",
                    bucket="pending",
                    description="Review rate limited",
                    startedAt=_minutes_ago(1),
                )
            ],
            "ok",
        ),
    )
    recorded: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: recorded.append(state))
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {})

    pr_watch.record_review(22, "fallback:codex", "32f3e4f", now=NOW)

    assert recorded[0]["review_receipt"]["source"] == "fallback:codex"
    assert "override" not in recorded[0]["review_receipt"]


def test_a_future_dated_clock_is_replaced_rather_than_clamped() -> None:
    """The incomplete half of the poison-clock fix.

    An unparseable value is replaced, but a future-dated one is perfectly
    *parseable* — so it survived, got clamped to age 0 by `max(0.0, …)`, and was
    re-persisted verbatim. The block then lasted until real time caught up with
    the stamp: a state file copied between machines, or a VM clock that ran ahead
    and was NTP-corrected back, could hold the merge gate for days.
    """
    pr_watch = _load_pr_watch()
    zero_time = [
        _bot_check(state="PENDING", bucket="pending", startedAt="0001-01-01T00:00:00Z")
    ]
    far_future = (NOW + timedelta(days=30)).isoformat()

    status = pr_watch.summarize_review_bots(
        zero_time, [], now=NOW, pending_since={"coderabbit": far_future}
    )

    assert status["pending_since"]["coderabbit"] == NOW.isoformat()
    assert status["blockers"] != []
    # …and it ages out on our clock, in minutes rather than in a month.
    later = pr_watch.summarize_review_bots(
        zero_time,
        [],
        now=NOW + timedelta(minutes=20),
        pending_since=status["pending_since"],
    )
    assert later["blockers"] == []

    # Small skew stays tolerated — a check GitHub stamped a few seconds ahead of
    # our clock is normal and must not be thrown away as corruption.
    skewed = (NOW + timedelta(seconds=30)).isoformat()
    assert pr_watch._age_minutes(skewed, NOW) == 0.0


def test_a_failed_check_read_is_recorded_on_the_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The silent bypass, and the worse of the two.

    When the check read fails there are no blockers to raise, so the receipt is
    taken with the #19 guard simply switched off. Recording the deliberate
    override but not this would leave the intentional escape auditable and the
    accidental one invisible.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch, "_gh_json", lambda args: {"number": 9, "headRefOid": "abc123"}
    )
    monkeypatch.setattr(
        pr_watch,
        "fetch_check_details",
        lambda pr, **kw: pr_watch.CheckDetails([], "unavailable"),
    )
    recorded: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: recorded.append(state))
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {})

    report = pr_watch.record_review(9, "fallback:codex", "abc123", now=NOW)

    assert recorded[0]["review_receipt"]["bot_signal"] == "unavailable"
    assert "guard did not run" in pr_watch.render_record_review(report)


def test_the_override_is_recorded_on_the_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The escape hatch on a safety gate is the one thing that must leave a
    trace — otherwise a receipt taken over an active override reads exactly like
    one taken after a clean bot verdict."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch, "_gh_json", lambda args: {"number": 9, "headRefOid": "abc123"}
    )
    recorded: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: recorded.append(state))
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {})

    pr_watch.record_review(
        9, "fallback:codex", "abc123", allow_pending_bot=True, now=NOW
    )

    assert recorded[0]["review_receipt"]["override"] == "pending-bot"


def test_an_unreadable_bot_signal_is_machine_readable_not_just_a_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`dev_session.sh merge` consumes the JSON on stdout; stderr scrolls past on
    an autonomous run.

    A failed fetch produces a `review_bots` block otherwise byte-identical to a
    genuinely clean bot, so without this field "both guards are off" and "the
    bot is fine" are the same report.
    """
    pr_watch = _load_pr_watch()

    clean = pr_watch.build_report(
        _green_view(), [], set(), check_details=[_bot_check()], now=NOW
    )
    blind = pr_watch.build_report(
        _green_view(),
        [],
        set(),
        check_details=pr_watch.CheckDetails([], "unavailable"),
        now=NOW,
    )

    assert clean["review_bots"]["signal"] == "ok"
    assert blind["review_bots"]["signal"] == "unavailable"
    assert "could not be read" in pr_watch.render(blind)
    assert "could not be read" not in pr_watch.render(clean)
    # Still fail-open on the gate — an old `gh` is an environment problem, and
    # blocking on it would turn that into a wedge. Visible, not blocking.
    assert blind["review_bots"]["blockers"] == []


def test_a_cancelled_pending_check_is_not_reported_as_aged_out() -> None:
    """The single `not blocking` branch printed "past the 15m grace" for a
    check cancelled by an outage — which is a 1-minute-old check being given a
    reason that is simply false, in exactly the #22/#24 scenario this PR is
    built on."""
    pr_watch = _load_pr_watch()

    cancelled = pr_watch.summarize_review_bots(
        [
            _bot_check(description="Review rate limited"),
            _bot_check(
                name="CodeRabbit / incremental",
                state="PENDING",
                bucket="pending",
                startedAt=_minutes_ago(1),
            ),
        ],
        [],
        now=NOW,
    )
    assert cancelled["pending"][0]["cancelled_by"] == "outage"
    aged = pr_watch.summarize_review_bots(
        [_bot_check(state="PENDING", bucket="pending", startedAt=_minutes_ago(120))],
        [],
        now=NOW,
    )

    def _render(status):
        return pr_watch.render(
            {
                "pr": 1, "url": "u", "converged": True, "mergeable": False,
                "checks": {"success": 1, "total": 1, "pending": 0, "failing": []},
                "new_comments": [], "merge_blockers": [], "review_bots": status,
            }
        )

    assert "past the" not in _render(cancelled)
    assert "review unavailable [check]" in _render(cancelled)
    assert "past the 15m grace" in _render(aged)


def test_the_grace_bound_uses_the_exact_age_not_the_rounded_one() -> None:
    """`age_minutes` is rounded to one decimal for display. Comparing the
    rounded value lets a 14.96m check round its way past a 15m bound."""
    pr_watch = _load_pr_watch()

    status = pr_watch.summarize_review_bots(
        [_bot_check(state="PENDING", bucket="pending", startedAt=_minutes_ago(14.96))],
        [],
        now=NOW,
        grace_minutes=15,
    )

    assert status["pending"][0]["age_minutes"] == 15.0  # display rounds up
    assert status["blockers"] != []  # …the bound does not


def test_bot_state_never_reaches_the_watch_loop_predicate() -> None:
    """The load-bearing invariant, pinned directly rather than inferred.

    Everything in this section feeds the merge gate. If any of it ever reached
    `decide_converged`, a bot that never reports would wedge the poll/fix/ack
    loop forever — the failure the informational-check exclusion exists to
    prevent, and the constraint that made #19 and #23 unfixable in isolation.
    """
    pr_watch = _load_pr_watch()
    view = _green_view()

    baseline = pr_watch.build_report(view, [], set(), now=NOW)
    for details in (
        [_bot_check(state="PENDING", bucket="pending", startedAt=_minutes_ago(1))],
        [_bot_check(description="Review rate limited")],
        [_bot_check(state="PENDING", bucket="pending", startedAt=None)],
        [_bot_check(state="PENDING", bucket="pending", startedAt=_minutes_ago(999))],
    ):
        report = pr_watch.build_report(
            view, [], set(), check_details=details, now=NOW
        )
        assert report["converged"] is baseline["converged"] is True, details
        assert report["checks"] == baseline["checks"], details


def test_bot_blockers_only_ever_tighten_the_merge_gate() -> None:
    """The skew direction that makes this safe to ship per-file.

    Engine upgrades are per-file, so a new `pr_watch.py` can run against an older
    `dev_session.sh` whose gate reads `done`. Adding a blocker can only make
    `done` false where it was true — merges wait, never fire early. The reverse
    would be a silent fail-open on an unreviewed PR.
    """
    pr_watch = _load_pr_watch()
    view = _green_view()
    args = dict(
        review_receipt={"head": "abc123", "source": "coderabbit"},
        now=NOW,
        **_settled(view, now=NOW),
    )

    without = pr_watch.build_report(view, [], set(), **args)
    with_pending = pr_watch.build_report(
        view,
        [],
        set(),
        check_details=[
            _bot_check(state="PENDING", bucket="pending", startedAt=_minutes_ago(1))
        ],
        **args,
    )

    assert without["done"] is True
    assert with_pending["done"] is False
    # Strictly a superset — no pre-existing blocker was dropped to make room.
    assert set(without["merge_blockers"]) <= set(with_pending["merge_blockers"])


# --------------------------------------------------------------------------- #
# review-bot knowledge comes from config, not from engine literals
# --------------------------------------------------------------------------- #


ADOPTER_CONFIG = """review:
  bots: [OtherBot]
  bot_author_aliases:
    OtherBot: [OtherBotAI, "OtherBotAI[bot]"]
  noise_markers:
    - "<!-- Generated by OtherBot -->"
    - "NOTHING TO REPORT"
  unavailable_markers:
    - "OtherBot Is Out Of Credits"
  comment_verdict_markers:
    - "OtherBot Found Nothing"
  informational_checks: [OtherBot, " Advisory "]
  require_ci: false
  bot_pending_grace_minutes: 30
"""


def _write_config(tmp_path: Path, body: str) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "dev-model.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_review_knowledge_is_read_from_config_not_engine_literals(
    tmp_path: Path,
) -> None:
    pr_watch = _load_pr_watch()

    resolved = pr_watch._load_review_config(_write_config(tmp_path, ADOPTER_CONFIG))

    # Lower-cased/stripped at load so every call site can keep matching
    # case-insensitively against a folded body / check name.
    assert resolved.noise_markers == (
        "<!-- generated by otherbot -->",
        "nothing to report",
    )
    assert resolved.unavailable_markers == ("otherbot is out of credits",)
    assert resolved.comment_verdict_markers == ("otherbot found nothing",)
    assert resolved.informational_checks == frozenset({"otherbot", "advisory"})
    assert resolved.require_ci is False
    assert resolved.bots == ("otherbot",)
    assert resolved.bot_author_aliases == {
        "otherbot": frozenset({"otherbotai", "otherbotai[bot]"})
    }
    assert resolved.bot_pending_grace_minutes == 30
    # None of the kit's own default markers leak in — config replaces, not extends.
    assert "<!-- walkthrough_start -->" not in resolved.noise_markers


@pytest.mark.parametrize("overlay", ["tracked", "unusable"])
def test_a_refused_overlay_keeps_the_tracked_review_policy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], overlay: str
) -> None:
    """A refused overlay must not drop the merge gate to built-in defaults: their
    empty `review.bots` would lose a configured bot's pending-review blocker."""
    pr_watch = _load_pr_watch()
    root = tmp_path / "repo"
    path = _write_config(root / "config", ADOPTER_CONFIG)
    local = root / "config" / "dev-model.local.yaml"
    clean = isolated_git_env()
    subprocess.run(["git", "init", "-q", str(root)], check=True, env=clean)
    if overlay == "tracked":
        local.write_text("notify:\n  user_key: x\n", encoding="utf-8")
        subprocess.run(
            ["git", "-C", str(root), "add", "-f", "config/dev-model.local.yaml"],
            check=True, env=clean,
        )
    else:
        local.write_text("review:\n  bots: []\n", encoding="utf-8")

    resolved = pr_watch._load_review_config(path)

    assert resolved.bots == ("otherbot",)
    assert resolved.bot_pending_grace_minutes == 30
    assert "without the local overlay" in capsys.readouterr().err


@pytest.mark.parametrize(
    "alias_block",
    [
        "coderabbit: 42",
        "coderabbit: []",
    ],
    ids=["wrong-value-type", "empty-alias-list"],
)
def test_malformed_bot_author_aliases_warn_and_fall_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], alias_block: str
) -> None:
    pr_watch = _load_pr_watch()
    path = _write_config(
        tmp_path,
        f"review:\n  bot_author_aliases:\n    {alias_block}\n",
    )

    resolved = pr_watch._load_review_config(path)

    assert resolved.bot_author_aliases == pr_watch._DEFAULT_REVIEW_BOT_AUTHOR_ALIASES
    assert "bot_author_aliases must map bot names" in capsys.readouterr().err


def test_non_string_bot_key_is_rejected() -> None:
    pr_watch = _load_pr_watch()

    assert pr_watch._normalize_bot_author_aliases({42: ["coderabbitai"]}) is None


def test_omitted_bot_author_aliases_use_defaults_without_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_watch = _load_pr_watch()
    resolved = pr_watch._load_review_config(
        _write_config(tmp_path, "review:\n  bots: [otherbot]\n")
    )

    assert resolved.bot_author_aliases == pr_watch._DEFAULT_REVIEW_BOT_AUTHOR_ALIASES
    assert capsys.readouterr().err == ""


def test_configured_aliases_reach_runtime_matching(monkeypatch: pytest.MonkeyPatch) -> None:
    _load_pr_watch()  # ensure the shared top-level kitconfig module is imported
    kitconfig = sys.modules["kitconfig"]
    monkeypatch.setattr(
        kitconfig,
        "load_config",
        lambda *args, **kwargs: {
            "review": {
                "bots": ["otherbot"],
                "bot_author_aliases": {"otherbot": ["otherbotai[bot]"]},
                "noise_markers": ["generated summary"],
                "unavailable_markers": ["review offline"],
            }
        },
    )

    runtime = _load_pr_watch(pin_defaults=False)

    assert {
        "otherbot": frozenset({"otherbotai[bot]"})
    } == runtime._REVIEW_BOT_AUTHOR_ALIASES
    assert (
        runtime.review_unavailable_reason(
            "generated summary — review offline", author="OtherBotAI[bot]"
        )
        == "review offline"
    )


def test_missing_config_falls_back_to_defaults_silently(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A standalone engine run (no config at all) must behave exactly as before."""
    pr_watch = _load_pr_watch()

    resolved = pr_watch._load_review_config(tmp_path / "absent.yaml")

    assert resolved == (
        pr_watch._DEFAULT_NOISE_MARKERS,
        pr_watch._DEFAULT_REVIEW_UNAVAILABLE_MARKERS,
        pr_watch._DEFAULT_COMMENT_VERDICT_MARKERS,
        frozenset(pr_watch._DEFAULT_INFORMATIONAL_CHECK_NAMES),
        True,
        pr_watch._DEFAULT_REVIEW_BOTS,
        pr_watch._DEFAULT_REVIEW_BOT_AUTHOR_ALIASES,
        pr_watch._DEFAULT_REVIEW_BOT_APP_SLUGS,
        pr_watch._DEFAULT_BOT_PENDING_GRACE_MINUTES,
        pr_watch._DEFAULT_SETTLE_GRACE_MINUTES,
        pr_watch._DEFAULT_REVIEW_ROUND_BUDGET,
    )
    assert capsys.readouterr().err == ""


def test_a_review_bot_is_opt_in(tmp_path: Path) -> None:
    """No third-party reviewer is assumed: with `review.bots` absent, or with no
    config at all, no bot is configured and the fallback panel is the review. A
    bot counts only once a repo names it."""
    pr_watch = _load_pr_watch()

    absent_key = pr_watch._load_review_config(
        _write_config(tmp_path / "a", "review:\n  require_ci: true\n")
    )
    no_config = pr_watch._load_review_config(tmp_path / "absent.yaml")
    named = pr_watch._load_review_config(
        _write_config(tmp_path / "b", "review:\n  bots: [coderabbit]\n")
    )

    assert absent_key.bots == ()
    assert no_config.bots == ()
    assert named.bots == ("coderabbit",)


def test_unreadable_config_warns_and_falls_back_without_crashing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A config that exists but can't be read must never wedge the watch loop —
    fall back to defaults, but say so, so an ignored config stays visible."""
    pr_watch = _load_pr_watch()
    path = _write_config(tmp_path, ADOPTER_CONFIG)
    path.chmod(0o000)
    if path.is_file():
        try:
            path.read_text(encoding="utf-8")
        except OSError:
            pass
        else:  # pragma: no cover - only when tests run as root
            pytest.skip("cannot make a file unreadable (running as root?)")

    resolved = pr_watch._load_review_config(path)

    assert resolved.require_ci is True  # NOT the config's require_ci: false
    assert resolved.noise_markers == pr_watch._DEFAULT_NOISE_MARKERS
    assert "could not read review config" in capsys.readouterr().err


def test_explicit_empty_noise_list_is_honored_but_absent_key_is_not(
    tmp_path: Path,
) -> None:
    """`noise_markers: []` means "filter nothing" (an adopter with no bots);
    an absent key means "use the kit's defaults". The two must not collapse."""
    pr_watch = _load_pr_watch()

    empty = pr_watch._load_review_config(
        _write_config(tmp_path / "a", "review:\n  noise_markers: []\n")
    )
    absent = pr_watch._load_review_config(
        _write_config(tmp_path / "b", "review:\n  bots: [coderabbit]\n")
    )

    assert empty.noise_markers == ()
    assert absent.noise_markers == pr_watch._DEFAULT_NOISE_MARKERS


def test_non_boolean_require_ci_keeps_the_safe_default(tmp_path: Path) -> None:
    """Only a real boolean flips the CI requirement — a stray `yes` must not
    silently let a zero-check PR read as green."""
    pr_watch = _load_pr_watch()

    for value in ("yes", "0", '"false"'):
        resolved = pr_watch._load_review_config(
            _write_config(tmp_path, f"review:\n  require_ci: {value}\n")
        )
        assert resolved.require_ci is True, value


def test_non_numeric_or_negative_grace_keeps_the_default(tmp_path: Path) -> None:
    """The pending-bot bound must survive a typo.

    `true` is the interesting one: `bool` is an `int` subclass, so a naive
    isinstance check would read it as a grace of 1 minute — turning the #19
    guard off for every bot that takes longer than a minute to review, which is
    all of them.
    """
    pr_watch = _load_pr_watch()

    for value in ("soon", "true", "-5", '"15"'):
        resolved = pr_watch._load_review_config(
            _write_config(tmp_path, f"review:\n  bot_pending_grace_minutes: {value}\n")
        )
        assert (
            resolved.bot_pending_grace_minutes
            == pr_watch._DEFAULT_BOT_PENDING_GRACE_MINUTES
        ), value

    # …but a real number, including 0 ("never wait"), is honored.
    for value, expected in (("0", 0.0), ("2.5", 2.5), ("60", 60.0)):
        resolved = pr_watch._load_review_config(
            _write_config(tmp_path, f"review:\n  bot_pending_grace_minutes: {value}\n")
        )
        assert resolved.bot_pending_grace_minutes == expected, value


def test_configured_unavailable_marker_still_beats_configured_noise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The "a down reviewer is never auto-noise" invariant is a property of the
    engine, not of which list a marker happens to sit on in config."""
    pr_watch = _load_pr_watch()
    resolved = pr_watch._load_review_config(
        _write_config(
            tmp_path,
            'review:\n  noise_markers: ["OtherBot Is Out Of Credits"]\n'
            '  unavailable_markers: ["OtherBot Is Out Of Credits"]\n',
        )
    )
    monkeypatch.setattr(pr_watch, "_NOISE_MARKERS", resolved.noise_markers)
    monkeypatch.setattr(
        pr_watch, "_REVIEW_UNAVAILABLE_MARKERS", resolved.unavailable_markers
    )

    body = "OtherBot is out of credits for this repo."

    assert pr_watch.review_unavailable_reason(body) == "otherbot is out of credits"
    assert pr_watch.is_noise(body) is False


def test_every_config_derived_global_is_pinned() -> None:
    """``_pin_engine_defaults`` must overwrite EVERY config-derived global.

    Guarding this by loading normally and comparing against the defaults does
    not work, and the first version of this test made exactly that mistake: for
    any field where this repo's config happens to AGREE with the engine default
    the comparison passes whether or not the pin ran. A per-line mutation sweep
    showed 5 of the 7 pins were unguarded that way — including ``_REVIEW_BOTS``,
    the one field whose ambient value caused the bug this all exists to fix.
    Deleting its pin left the suite green here while restoring the entire
    failure for an adopter with ``review.bots: []``.

    So seed every global with a sentinel the defaults cannot equal, then pin.
    Each assertion below fails if — and only if — its own line is missing from
    ``_pin_engine_defaults``, whatever the ambient config says.

    The field list is DERIVED from ``ReviewConfig`` rather than hand-written: a
    hand-written list makes "EVERY" a promise the body cannot keep, and an
    adversarial pass proved it by adding an 8th config-derived global and
    watching this test pass. The mapping below must therefore stay exhaustive
    over ``ReviewConfig._fields``, which the first assertion enforces.
    """
    pr_watch = _load_pr_watch(pin_defaults=False)

    # global name -> (sentinel, ReviewConfig field it must be re-derived from)
    pinned_globals = {
        "_NOISE_MARKERS": (("zzz-sentinel-noise",), "noise_markers"),
        "_REVIEW_UNAVAILABLE_MARKERS": (("zzz-sentinel-unavail",), "unavailable_markers"),
        "_COMMENT_VERDICT_MARKERS": (("zzz-sentinel-verdict",), "comment_verdict_markers"),
        "_INFORMATIONAL_CHECK_NAMES": (frozenset({"zzz-sentinel-check"}), "informational_checks"),
        "_REQUIRE_CI": ("zzz-sentinel-require-ci", "require_ci"),
        "_REVIEW_BOTS": (("zzz-sentinel-bot",), "bots"),
        "_REVIEW_BOT_AUTHOR_ALIASES": (
            {"zzz-sentinel-bot": frozenset({"zzz-sentinel-alias"})},
            "bot_author_aliases",
        ),
        "_REVIEW_BOT_APP_SLUGS": (
            {"zzz-sentinel-bot": frozenset({"zzz-sentinel-slug"})},
            "bot_app_slugs",
        ),
        "_BOT_PENDING_GRACE_MINUTES": (-99999.0, "bot_pending_grace_minutes"),
        "_SETTLE_GRACE_MINUTES": (-99998.0, "settle_grace_minutes"),
        "_REVIEW_ROUND_BUDGET": (-99997, "round_budget"),
    }

    # If someone adds a field to ReviewConfig, this fails until they extend the
    # map above — which is what makes the test's name honest.
    assert set(pr_watch.ReviewConfig._fields) == {
        field for _, field in pinned_globals.values()
    }

    # The pin's one deliberate departure from the defaults (see its docstring).
    expected = pr_watch._load_review_config(
        ENGINE_DIR / "nope" / "dev-model.yaml"
    )._replace(bots=("coderabbit",))
    for name, (sentinel, _field) in pinned_globals.items():
        setattr(pr_watch, name, sentinel)
    pr_watch._REVIEW_CONFIG = "zzz-sentinel-config"

    _pin_engine_defaults(pr_watch)

    assert expected == pr_watch._REVIEW_CONFIG
    for name, (sentinel, field) in pinned_globals.items():
        actual = getattr(pr_watch, name)
        assert actual != sentinel, f"{name} was not re-pinned"
        assert actual == getattr(expected, field), f"{name} != defaults.{field}"


def test_the_default_loader_pins_but_the_opt_out_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise the loader with an adopter setting distinct from the kit default."""
    _load_pr_watch()
    import kitconfig

    _write_config(tmp_path / "config", 'review:\n  noise_markers: ["adopter summary"]\n')
    monkeypatch.setattr(kitconfig, "repo_root", lambda: tmp_path)

    pinned = _load_pr_watch()
    unpinned = _load_pr_watch(pin_defaults=False)

    assert pinned._NOISE_MARKERS == pinned._DEFAULT_NOISE_MARKERS
    assert pinned._NOISE_MARKERS != ("adopter summary",)
    assert unpinned._NOISE_MARKERS == ("adopter summary",)


# --------------------------------------------------------------------------- #
# noise markers vs. the wording a bot actually emits (issue #468)
# --------------------------------------------------------------------------- #
#
# The three bodies below are CAPTURED, not invented — each is the opening of a
# real comment on this repo, quoted verbatim and truncated. That is the whole
# point: the marker these tests replaced was pinned by a hand-written string no
# bot had ever produced, so the pin held while the marker matched nothing.
#
# Read `docs/kit-friction-log-archive.md` (2026-08-13) and #468 for the finding.

# CodeRabbit's clean verdict, from its summary comment on PR #462 (2026-08-13).
# Truncated after the verdict sentence; the real comment continues into a
# walkthrough section that carries `<!-- walkthrough_start -->` as well. Stopping
# short of it is deliberate — the summary comment is emitted WITHOUT a walkthrough
# often enough (PRs #443, #444, #445, #451, #459 among others) that the opening
# marker is the one doing the filtering in those cases, and this fixture asserts
# against that weaker case rather than the doubly-marked one.
CLEAN_VERDICT_COMMENT = (
    "<!-- This is an auto-generated comment: summarize by coderabbit.ai -->\n"
    "<!-- review_stack_entry_start -->\n\n"
    "[![Review Change Stack](https://storage.googleapis.com/coderabbit_public_assets"
    "/review-stack-in-coderabbit-ui.svg)](https://app.coderabbit.ai/change-stack"
    "/topij/agentic-dev-kit/pull/462)\n\n"
    "<!-- review_stack_entry_end -->\n"
    "<!-- recent_review_start -->\n\n"
    "No actionable comments were generated in the recent review. 🎉\n"
)

# The operator's own review-record comment on PR #43 (2026-07-26), which quotes
# CodeRabbit's clean verdict as evidence. No configured marker matches it, and
# none may: it is a human explaining why the review receipt reads `coderabbit`
# rather than `fallback:panel`, i.e. exactly the kind of comment the gate exists
# to make someone acknowledge.
HUMAN_COMMENT_QUOTING_THE_CLEAN_VERDICT = (
    "## Review record\n\n"
    "**CodeRabbit reviewed this and found nothing** — plan Pro Plus, profile "
    "CHILL, `Configuration used: defaults`:\n\n"
    "> No actionable comments were generated in the recent review. 🎉\n\n"
    "## Why the receipt says `coderabbit` and not `fallback:panel`\n\n"
    "**No panel ran on this PR.** The receipt names the review that actually "
    "happened.\n"
)

# CodeRabbit's review submission when it DOES have findings, from PR #411. This
# is the only surface and the only shape in which "Actionable comments posted:"
# has ever appeared on this repo — always with a count of one or more.
REVIEW_WITH_FINDINGS = (
    "**Actionable comments posted: 5**\n\n"
    "<details>\n"
    "<summary>🤖 Prompt for all review comments with AI agents</summary>\n"
)


# Each of the three below runs twice: once against the ENGINE defaults (the
# kit-owned literals an adopter without the key falls back to) and once against
# whatever `config/dev-model.yaml` this checkout ships. Both are real answers to
# "would the live loop filter this?", and #468 was a drift between exactly those
# two copies of the same list.
@pytest.mark.parametrize("source", ["engine-defaults", "shipped-config"])
def test_the_clean_verdict_is_filtered_by_a_structural_marker(source: str) -> None:
    """A clean CodeRabbit review must not block the loop as an unacknowledged
    comment — and the marker that filters it must be the container's HTML
    marker, not the verdict sentence.

    WHAT THIS DOES NOT CATCH, stated plainly: the fixture is frozen at
    CodeRabbit's 2026-08 output. If the bot renames
    `<!-- This is an auto-generated comment: summarize by coderabbit.ai -->`
    tomorrow, this test keeps passing against the stale copy and the live loop
    starts surfacing clean reviews as findings. Nothing in this repo can detect
    that; only re-reading the forge can, which is what #468 did by hand. What the
    test DOES catch is the reverse direction — a change to the marker list that
    stops filtering the wording we have actually observed.
    """
    pr_watch = _load_pr_watch(pin_defaults=source == "engine-defaults")
    if source == "shipped-config" and not pr_watch._NOISE_MARKERS:
        pytest.skip(
            "ambient config empties noise_markers — a supported adopter state "
            "(`_load_review_config` documents it) in which nothing is filtered"
        )

    assert pr_watch.is_noise(CLEAN_VERDICT_COMMENT) is True
    # ...and specifically because of the container marker. Deleting the verdict
    # sentence must not change the verdict.
    without_the_sentence = CLEAN_VERDICT_COMMENT.replace(
        "No actionable comments were generated in the recent review. 🎉\n", ""
    )
    assert without_the_sentence != CLEAN_VERDICT_COMMENT
    assert pr_watch.is_noise(without_the_sentence) is True


@pytest.mark.parametrize("source", ["engine-defaults", "shipped-config"])
def test_a_human_quoting_the_clean_verdict_is_not_noise(source: str) -> None:
    """The tripwire against the tempting fix for #468.

    `is_noise` matches the BODY with no author check, so adding CodeRabbit's
    verdict sentence to `noise_markers` — the obvious repair for a drifted
    marker — would also discard the comment below, which is a human's review
    record quoting that sentence. On this repo that comment is not hypothetical:
    it is PR #43, the one place the phrase has ever appeared outside a bot
    comment, and it carried the reasoning behind a hand-recorded review receipt.

    Be clear about why this passes TODAY: trivially, because no configured marker
    appears anywhere in the body. Its job is to start failing the day someone
    adds the sentence — a change that would otherwise look green and would let
    `converged` flip past an unacknowledged human comment. That is the fail-open
    direction, so it gets a test even though it asserts a negative.
    """
    pr_watch = _load_pr_watch(pin_defaults=source == "engine-defaults")

    assert pr_watch.is_noise(HUMAN_COMMENT_QUOTING_THE_CLEAN_VERDICT) is False
    assert (
        pr_watch.is_noise(HUMAN_COMMENT_QUOTING_THE_CLEAN_VERDICT, author="topij")
        is False
    )


@pytest.mark.parametrize("source", ["engine-defaults", "shipped-config"])
def test_a_review_carrying_findings_is_never_noise(source: str) -> None:
    """The other tempting repair, and the more dangerous one.

    Broadening the retired marker to the prefix `"actionable comments posted:"`
    would match every CodeRabbit review that HAS findings — the body below and
    the inline comments it introduces — and silently drop the entire review out
    of `new_comments`. A gate that filters real findings is worse than one that
    filters nothing, so pin it from both sides: the count-phrased review body
    must stay visible whatever else the marker list does.
    """
    pr_watch = _load_pr_watch(pin_defaults=source == "engine-defaults")

    assert pr_watch.is_noise(REVIEW_WITH_FINDINGS) is False
    assert pr_watch.is_noise(REVIEW_WITH_FINDINGS, author="coderabbitai") is False


@pytest.mark.kit_repo_only("config/dev-model.yaml")
def test_builtin_review_defaults_match_the_shipped_config(tmp_path: Path) -> None:
    """Compare standalone fallback values directly to the kit's tracked settings."""
    require_kit_source()
    pr_watch = _load_pr_watch()
    from kitconfig import load_config

    review = load_config(REPO_ROOT / "config/dev-model.yaml", overlay=False)["review"]
    defaults = pr_watch._load_review_config(tmp_path / "missing.yaml")
    assert defaults.require_ci is review["require_ci"]  # bool and int compare equal.
    # bot_app_slugs is intentionally omitted when the kit trusts no extra apps.
    assert defaults == pr_watch.ReviewConfig(
        noise_markers=tuple(review["noise_markers"]),
        unavailable_markers=tuple(review["unavailable_markers"]),
        comment_verdict_markers=tuple(review["comment_verdict_markers"]),
        informational_checks=frozenset(review["informational_checks"]),
        require_ci=review["require_ci"],
        bots=tuple(review["bots"]),
        bot_author_aliases={
            bot: frozenset(aliases) for bot, aliases in review["bot_author_aliases"].items()
        },
        bot_app_slugs={
            bot: frozenset(slugs) for bot, slugs in review.get("bot_app_slugs", {}).items()
        },
        bot_pending_grace_minutes=review["bot_pending_grace_minutes"],
        settle_grace_minutes=review["settle_grace_minutes"],
        round_budget=review["round_budget"],
    )


def test_shipped_config_classifies_walkthroughs_and_outage_notices() -> None:
    require_kit_source()
    pr_watch = _load_pr_watch(pin_defaults=False)
    walkthrough = (
        "<!-- This is an auto-generated comment: summarize by coderabbit.ai -->\n"
        "<!-- walkthrough_start -->\nSummary only.\n"
    )
    assert pr_watch.is_noise(walkthrough) is True
    # This line used to read `is_noise("Actionable comments posted: 0") is True`.
    # It was green from the day it was written while the marker behind it matched
    # nothing on any real comment (#468): the string was invented here, so the
    # assertion proved the config still listed the marker, not that any bot ever
    # emitted it. A captured body is the falsifiable form of the same claim.
    assert pr_watch.is_noise(CLEAN_VERDICT_COMMENT) is True
    # Unavailability notices: surfaced, never noise (either list, either case).
    for body in (
        "Bugbot needs on-demand usage enabled",
        "Review skipped",
        "Review limit reached",
        "No review credits",
    ):
        assert pr_watch.review_unavailable_reason(body) is not None, body
        assert pr_watch.is_noise(body) is False, body
    # `require_ci` is ADOPTER-owned, so assert the wiring rather than this
    # repo's literal: a repo that legitimately sets `require_ci: false`
    # (documented for a repo with no CI at all) must not fail a kit test.
    #
    # There is deliberately no assertion on `_INFORMATIONAL_CHECK_NAMES` here.
    # An earlier cut asserted every name was lowercase, which BOTH review lenses
    # flagged as unfalsifiable: `_load_review_config` lowercases by construction
    # and the set is empty (so vacuously true) under `informational_checks: []`.
    # It replaced a falsifiable literal with nothing. The `.lower()` behaviour it
    # appeared to cover is genuinely pinned by
    # `test_review_knowledge_is_read_from_config_not_engine_literals`.
    assert pr_watch.summarize_checks([])["all_green"] is (not pr_watch._REQUIRE_CI)


def test_normal_coderabbit_walkthrough_remains_noise() -> None:
    pr_watch = _load_pr_watch()
    body = """<!-- This is an auto-generated comment: summarize by coderabbit.ai -->
<!-- walkthrough_start -->
Summary only.
"""
    view = _green_view(
        comments=[
            {"id": "summary-1", "author": {"login": "coderabbitai"}, "body": body}
        ]
    )

    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={"head": "abc123", "source": "coderabbit"},
        **_settled(view),
    )

    assert report["new_comments"] == []
    assert report["done"] is True


# --------------------------------------------------------------------------- #
# review coverage: which commit the bot's last review actually saw (issue #27)
# --------------------------------------------------------------------------- #


def _review(
    login: str,
    sha: str,
    at: str,
    state: str = "COMMENTED",
    body: str = "<!-- walkthrough_start --> review summary",
) -> dict:
    # `COMMENTED` by default because that is what the configured bot's reviews
    # actually carry on this repo — including its clean ones, verified against
    # PR #484's live review list. A default of `APPROVED` would make the suite
    # exercise a state the real reviewer rarely emits.
    #
    # A body by default because a real review carries one: a bodyless
    # `COMMENTED` is a thread-reply wrapper, which coverage skips (#981). The
    # body is noise-marked so it does not surface as a fresh comment and hold
    # `converged` — these tests are about coverage, not the comment loop.
    return {
        "author": {"login": login},
        "commit": {"oid": sha},
        "submittedAt": at,
        "state": state,
        "body": body,
    }


def test_a_bot_whose_last_review_predates_the_head_is_surfaced() -> None:
    """The #22 shape, and #25's smaller repeat.

    A receipt binds to the head and a push invalidates it — which answers "was
    this exact code reviewed", not "by whom, and how much of it did they see".
    A bot can review commit 1, go rate-limited through a material redesign, and
    the merge proceeds on a fallback receipt taken at commit 5. Nothing said so.
    """
    pr_watch = _load_pr_watch()
    reviews = [
        _review("coderabbitai", "aaaaaaa1", "2026-07-25T12:00:00Z"),
        _review("coderabbitai", "bbbbbbb2", "2026-07-25T13:00:00Z"),  # newest
        _review("topij", "ccccccc3", "2026-07-25T14:00:00Z"),  # not a bot
    ]

    behind = pr_watch.bot_review_coverage(reviews, "zzzzzzz9")
    current = pr_watch.bot_review_coverage(reviews, "bbbbbbb2")

    # Newest review per bot wins, and a human's review is not a bot's coverage.
    assert [e["bot"] for e in behind] == ["coderabbit"]
    assert behind[0]["sha"] == "bbbbbbb2"
    assert behind[0]["covers_head"] is False
    assert current[0]["covers_head"] is True


def test_review_coverage_behind_the_head_does_not_gate() -> None:
    """Deliberately the cheap half of #27. Invalidating a receipt when the diff
    changes *shape* is the faithful fix, but it risks becoming a wedge on a repo
    whose bot is permanently unavailable — so this only makes the gap visible at
    merge time instead of reconstructible from the PR thread afterwards.

    This test was named ``..._and_never_gates`` until #350 direction 1, when
    coverage AT the head became one of the merge gate's two evidence routes.
    What it actually pins is unchanged and still true: coverage *behind* the
    head gates nothing, and the merge here rides on the receipt alone.
    """
    pr_watch = _load_pr_watch()
    view = _green_view(
        reviews=[_review("coderabbitai", "0ldc0de", "2026-07-25T12:00:00Z")]
    )

    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={"head": "abc123", "source": "fallback:panel"},
        **_settled(view),
    )

    assert report["review_bots"]["coverage"][0]["covers_head"] is False
    assert "review coverage" in pr_watch.render(report)
    assert "0ldc0de" in pr_watch.render(report)
    # …and the merge gate is untouched by it.
    assert report["mergeable"] is True
    assert report["merge_blockers"] == []


def test_bot_coverage_at_the_head_is_evidence_with_no_receipt() -> None:
    """#350 direction 1, and the whole point of it.

    Before this, `mergeable` required a `--record-review` receipt whose entire
    vocabulary names FALLBACK passes. When the configured bot itself reviewed
    the head there was no literal that described what happened, so an honest
    agent recorded nothing and the gate was unreachable — wedged precisely when
    review had gone well, and hardest on an autonomous lane, whose
    `dev_session.sh merge` cannot merge without `mergeable`.
    """
    pr_watch = _load_pr_watch()
    view = _green_view(
        reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z")]
    )

    report = pr_watch.build_report(view, [], set(), **_settled(view))

    assert report["review_evidence"]["valid"] is True
    assert report["review_evidence"]["route"] == "bot-coverage"
    assert report["review_evidence"]["bots"] == ["coderabbit"]
    assert report["mergeable"] is True
    assert report["merge_blockers"] == []
    # The receipt-describing keys stay receipt-only, so nothing about this
    # report can be misread as a recorded pass that never ran.
    assert report["review_evidence"]["source"] is None
    assert report["review_evidence"]["lenses"] == []
    # And the render says which reviewer the merge rests on, rather than
    # printing "no lenses recorded" at a real review.
    rendered = pr_watch.render(report)
    assert "coderabbit" in rendered
    assert "no lenses recorded" not in rendered


def test_a_bots_thread_reply_wrapper_is_not_a_review_of_the_head() -> None:
    """#981, in the shape cs-toolkit PR 2308 recorded on 2026-09-14.

    The bot reviews head A. The author pushes B and replies on the bot's inline
    thread; the bot replies back. GitHub wraps that reply in a ``COMMENTED``
    review object with an EMPTY body, bound to B. Coverage took it as the bot's
    review of B, so the gate reported "the configured review bot reviewed this
    head" and the PR was mergeable with no receipt — for a head the bot never
    reviewed.
    """
    pr_watch = _load_pr_watch()
    view = _green_view(
        reviews=[
            _review("coderabbitai", "aaaa111", "2026-09-14T16:34:46Z"),
            _review("coderabbitai", "abc123", "2026-09-14T16:45:30Z", body=""),
        ]
    )

    report = pr_watch.build_report(view, [], set(), **_settled(view))

    assert report["review_evidence"]["valid"] is False
    assert report["mergeable"] is False
    # Not merely refused: the wrapper does not displace the real review either,
    # so the warning names the commit the bot actually reviewed.
    assert [(e["sha"], e["covers_head"]) for e in report["review_bots"]["coverage"]] == [
        ("aaaa111", False)
    ]
    assert "aaaa111" in pr_watch.render(report)

    # The release valve is unchanged: the bot's real review of B supplies the
    # evidence, and a later wrapper at B does not take it away again.
    view["reviews"] += [
        _review("coderabbitai", "abc123", "2026-09-14T17:05:16Z"),
        _review("coderabbitai", "abc123", "2026-09-14T17:06:44Z", body=""),
    ]
    report = pr_watch.build_report(view, [], set(), **_settled(view))
    assert report["review_evidence"]["route"] == "bot-coverage"
    assert report["mergeable"] is True


@pytest.mark.parametrize("body", ["", "  \n", None, 7, ["x"]])
@pytest.mark.parametrize("rest", [False, True])
def test_every_empty_body_spelling_of_a_commented_review_is_skipped(body, rest) -> None:
    """Whitespace, a missing key and a non-string body all read as empty — the
    fail-closed direction — on both transports' spellings."""
    pr_watch = _load_pr_watch()
    if rest:
        raw = {"user": {"login": "coderabbitai"}, "state": "COMMENTED",
               "commit_id": "abc123", "submitted_at": "2026-09-14T16:45:30Z"}
    else:
        raw = _review("coderabbitai", "abc123", "2026-09-14T16:45:30Z")
        del raw["body"]
    if body is not None:
        raw["body"] = body

    assert pr_watch.bot_review_coverage([raw], "abc123") == []


def test_a_bodyless_approval_still_counts_and_a_bodyless_objection_still_blocks() -> None:
    """The skip is scoped to ``COMMENTED``. An approval with no text is still a
    verdict, and an empty-bodied ``CHANGES_REQUESTED`` is still an objection."""
    pr_watch = _load_pr_watch()
    approved = _green_view(
        reviews=[_review("coderabbitai", "abc123", "2026-09-14T16:45:30Z", "APPROVED", "")]
    )
    report = pr_watch.build_report(approved, [], set(), **_settled(approved))
    assert report["review_evidence"]["route"] == "bot-coverage"
    assert report["mergeable"] is True

    objecting = _green_view(
        reviews=[
            _review("coderabbitai", "abc123", "2026-09-14T16:45:30Z", "CHANGES_REQUESTED", ""),
            _review("coderabbitai", "abc123", "2026-09-14T16:50:00Z", body=""),
        ]
    )
    report = pr_watch.build_report(
        objecting,
        [],
        set(),
        review_receipt={"head": "abc123", "source": "fallback:panel"},
        **_settled(objecting),
    )
    assert report["mergeable"] is False
    assert any("coderabbit" in b for b in report["merge_blockers"])


def test_stale_receipt_beside_qualifying_bot_coverage_nulls_out_head() -> None:
    """#495. Since #484 `valid` is no longer `receipt_head == head` — it is true
    on either evidence route — but `head` was still populated unconditionally
    from the receipt. So a STALE receipt sitting beside qualifying bot coverage
    at the current head reported the stale sha next to `valid: true`, which
    reads as "the evidence covers this commit" when it does not.

    `_green_view` defaults `reviews: []`, so
    `test_review_receipt_must_match_current_head`'s stale-receipt case never has
    a coverage entry alongside it and cannot see this combination — this test
    supplies a qualifying review to reach it.
    """
    pr_watch = _load_pr_watch()
    view = _green_view(
        reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z")]
    )

    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={"head": "0ldc0de", "source": "fallback:codex"},
        **_settled(view),
    )

    assert report["review_evidence"]["valid"] is True
    assert report["review_evidence"]["route"] == "bot-coverage"
    assert report["review_evidence"]["head"] is None
    # The rest of the receipt-only keys stay null/empty on this route too.
    assert report["review_evidence"]["source"] is None
    assert report["review_evidence"]["lenses"] == []
    assert report["mergeable"] is True


def test_coverage_of_a_different_sha_never_reaches_the_gate() -> None:
    """`covers_head` is DERIVED, so the gate re-checks the identity it is about
    to authorize against rather than trusting a boolean computed elsewhere in
    the call. A coverage entry naming another commit is not evidence for this
    one, however that entry came to exist."""
    pr_watch = _load_pr_watch()
    view = _green_view(
        reviews=[_review("coderabbitai", "0ldc0de", "2026-07-25T12:00:00Z")]
    )

    report = pr_watch.build_report(view, [], set(), **_settled(view))

    assert report["review_evidence"]["valid"] is False
    assert report["review_evidence"]["route"] is None
    assert report["review_evidence"]["bots"] == []
    assert report["mergeable"] is False
    assert (
        "independent review evidence is missing for current head"
        in report["merge_blockers"]
    )


def test_only_a_standing_verdict_is_evidence_not_merely_a_review_at_the_head() -> None:
    """Found by the adversarial lens on `#484`, extended by two more the author
    measured. The gate accepted a review that was attributed to the bot and
    bound to the head and NOT a standing verdict.

    Each excluded state is a different way that can happen:

    - ``DISMISSED`` — a maintainer said explicitly that this review does not
      count. `_rest_review_decision` already honours dismissal for the
      `CHANGES_REQUESTED` blocker, so accepting it here made the gate disagree
      with its own sibling one function away.
    - ``PENDING`` — never submitted. A draft, not a verdict.
    - ``CHANGES_REQUESTED`` — an unresolved objection, not caught by the separate
      `reviewDecision` blocker **on the `gh` transport**, where that field is
      GitHub's own and reflects required-reviewer rules that a bot is typically
      outside. On the REST fallback the blocker does fire, because
      `_rest_review_decision` aggregates every reviewer with no such notion. The
      evidence rule has to hold on both, so it does not defer to that blocker.
      Exercised below with `reviewDecision` empty, which is the `gh`-shaped case
      — and note what that pins and what it does not: `_green_view` sets that
      field independently of its `reviews` list, so this fixes the INPUT the gate
      sees rather than demonstrating how GitHub would populate it.
    - an unknown or missing state — GitHub may add one tomorrow, and a gate that
      accepts what it does not recognize is not a gate.
    """
    pr_watch = _load_pr_watch()

    for state in ("APPROVED", "COMMENTED"):
        view = _green_view(
            reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z", state)]
        )
        report = pr_watch.build_report(view, [], set(), **_settled(view))
        assert report["review_evidence"]["route"] == "bot-coverage", state
        assert report["mergeable"] is True, state

    for state in ("DISMISSED", "PENDING", "CHANGES_REQUESTED", "", "SOME_FUTURE_STATE"):
        view = _green_view(
            reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z", state)]
        )
        # `reviewDecision` stays empty — the `gh`-shaped case for a non-required
        # bot reviewer. Asserted to document the fixture, NOT as evidence about
        # GitHub: `_green_view` sets this field independently of `reviews`, so it
        # pins what the gate is handed, not how the forge would fill it in.
        assert view["reviewDecision"] == ""
        report = pr_watch.build_report(view, [], set(), **_settled(view))

        assert report["review_evidence"]["valid"] is False, state
        assert report["review_evidence"]["route"] is None, state
        assert report["review_evidence"]["bots"] == [], state
        assert report["mergeable"] is False, state
        assert (
            "independent review evidence is missing for current head"
            in report["merge_blockers"]
        ), state

    # A review with NO state key at all — the shape a `gh` too old to emit it,
    # or a REST payload shaped differently, would produce. Fails closed.
    stateless = _review("coderabbitai", "abc123", "2026-07-25T12:00:00Z")
    stateless.pop("state")
    view = _green_view(reviews=[stateless])
    report = pr_watch.build_report(view, [], set(), **_settled(view))
    assert report["review_evidence"]["valid"] is False
    # …and it is still REPORTED as coverage, because the advisory display is not
    # the gate: a reader should still see which commit the bot last looked at.
    assert report["review_bots"]["coverage"][0]["covers_head"] is True
    assert report["review_bots"]["coverage"][0]["state"] == ""


def test_an_inconsistent_coverage_entry_is_refused_by_the_sha_recheck() -> None:
    """Pins the redundant `sha == head` check in `qualifying_bot_coverage`.

    Written as a direct unit call because the inconsistency is NOT reachable
    through `bot_review_coverage` today: that function derives `covers_head` as
    `sha == head`, so the two can never disagree, and an end-to-end test of a
    different sha is rejected by the `covers_head` check before the sha check is
    consulted. Deleting the sha check therefore passes the whole end-to-end
    suite — verified by mutation — which is precisely the unpinned-guard shape
    of #447.

    The guard is kept rather than removed because it defends the merge gate
    against a FUTURE `bot_review_coverage` that computes `covers_head` from
    something other than sha identity (a range, a merge-base, a normalized
    short sha). This test is what makes that defence real instead of decorative:
    it fails if the recheck is dropped, and it documents what the recheck is
    for so a later reader does not delete it as obviously redundant.
    """
    pr_watch = _load_pr_watch()
    inconsistent = {
        "signal": "ok",
        "coverage": [
            {
                "bot": "coderabbit",
                "sha": "0ldc0de",
                "covers_head": True,  # disagrees with `sha`
                "submitted_at": "2026-07-25T12:00:00Z",
                "state": "COMMENTED",  # qualifying, so `sha` is what is tested
            }
        ],
    }

    assert pr_watch.qualifying_bot_coverage(inconsistent, "abc123") == []
    # …and the same entry qualifies once the two agree, so the test is pinning
    # the recheck rather than a blanket refusal.
    consistent = {
        "signal": "ok",
        "coverage": [dict(inconsistent["coverage"][0], sha="abc123")],
    }
    assert pr_watch.qualifying_bot_coverage(consistent, "abc123") == ["coderabbit"]

    # THE MIRROR DIRECTION, and it was unpinned until a lens mutation-tested it:
    # dropping the `covers_head is True` clause while keeping `sha == head`
    # survived the whole suite. Both halves of an `and` need their own failing
    # case, or half the guard is decorative — #447's shape, one clause over from
    # where the neighbouring docstring already warns about it.
    disagreeing_the_other_way = {
        "signal": "ok",
        "coverage": [dict(consistent["coverage"][0], covers_head=False)],
    }
    assert pr_watch.qualifying_bot_coverage(disagreeing_the_other_way, "abc123") == []
    # A missing `covers_head` is refused too. Note what this case does and does
    # NOT pin (#486): `None` is falsy, so it is refused under plain truthiness as
    # well, and an earlier comment here credited the refusal to `is True` — naming
    # a property as the reason for a result that holds either way, which is
    # exactly what would let someone weaken the guard believing it was covered.
    absent = {"signal": "ok", "coverage": [dict(consistent["coverage"][0])]}
    absent["coverage"][0].pop("covers_head")
    assert pr_watch.qualifying_bot_coverage(absent, "abc123") == []

    # THIS is the case that pins `is True` rather than truthiness, and nothing in
    # the suite carried it before (#486): a value that is truthy but not `True`.
    # Mutating the guard to `if entry.get("covers_head"):` left every case above
    # green — verified by mutation — so the identity check was unpinned in the
    # same #447 shape as the clause beside it.
    #
    # Not reachable through `bot_review_coverage` today, whose `sha == head` is
    # always a real `bool`; the guard is forward-defence against a future writer
    # that computes the field from something else, and this is what makes that
    # defence testable instead of decorative.
    for truthy_not_true in (1, "yes", {"covered": True}):
        surrogate = {
            "signal": "ok",
            "coverage": [dict(consistent["coverage"][0], covers_head=truthy_not_true)],
        }
        assert pr_watch.qualifying_bot_coverage(surrogate, "abc123") == [], (
            truthy_not_true
        )


def test_a_receipt_cannot_authorize_a_merge_over_a_standing_bot_objection() -> None:
    """Issue #485, reproduced as filed and then closed.

    Found by the adversarial lens on `#484`'s round-3 panel and confirmed
    PRE-EXISTING there — the same probe against that branch's base gave the same
    result — so it was filed rather than fixed in that PR.

    The shape: a configured bot's live `CHANGES_REQUESTED` on the exact current
    head, with a `fallback:panel` receipt also at that head. Before this guard
    the gate returned `mergeable: True` with an EMPTY blocker list, and the
    receipt carried none of the engine's "this is less than it looks" markers —
    no `override`, no `bot_signal`, no `bots_behind_head`. It read completely
    clean. `dev_session.sh merge` then read `mergeable` and no other verdict
    field, so this was reachable on the real autonomous-merge path, not only in
    the JSON report.

    `reviewDecision` stays empty throughout: that is the `gh` shape for a
    non-required bot reviewer, and `gh` is the only transport `--record-review`
    runs on (`require_gh_backend`). So the aggregate blocker cannot be what
    catches this.
    """
    pr_watch = _load_pr_watch()
    receipt = {"head": "abc123", "source": "fallback:panel"}
    view = _green_view(
        reviews=[
            _review("coderabbitai", "abc123", "2026-07-25T12:00:00Z", "CHANGES_REQUESTED")
        ]
    )
    assert view["reviewDecision"] == ""  # documents the fixture; see the docstring

    report = pr_watch.build_report(
        view, [], set(), review_receipt=receipt, **_settled(view)
    )

    assert report["mergeable"] is False
    assert report["done"] is False  # the legacy alias tightens in lockstep
    assert (
        "configured review bot requested changes on current head: coderabbit"
        in report["merge_blockers"]
    )
    # The receipt itself is still VALID and still says so — the objection
    # outranks it rather than invalidating it. Reporting it as missing evidence
    # would misdescribe why the merge is refused.
    assert report["review_evidence"]["valid"] is True
    assert report["review_evidence"]["route"] == "receipt"

    # The no-receipt case was already refused by `qualifying_bot_coverage`, but
    # for the WRONG REASON — "evidence is missing" rather than "the reviewer
    # objected". Both blockers now stand, so the report names the objection
    # whether or not a receipt exists.
    no_receipt = pr_watch.build_report(view, [], set(), **_settled(view))
    assert no_receipt["mergeable"] is False
    assert (
        "configured review bot requested changes on current head: coderabbit"
        in no_receipt["merge_blockers"]
    )
    assert (
        "independent review evidence is missing for current head"
        in no_receipt["merge_blockers"]
    )


def test_a_bots_own_later_non_verdict_review_cannot_clear_its_objection() -> None:
    """Issue #494 — the third clearance route, which was neither fix nor dismissal.

    Found by an adversarial fallback-panel lens during an adopter `/upgrade`, then
    reproduced at the cockpit before being acted on.

    The shape the suite had never built: **two reviews from one bot at one head.**
    Every other `objecting_bot_coverage` / `qualifying_bot_coverage` test builds a
    single coverage entry or a single review, so the displacement path was
    asserted in prose and pinned by nothing.

    What it did. `bot_review_coverage` reduces to one entry per bot,
    latest-timestamp-wins *regardless of state*, and the objection read was
    computed from that survivor — so an ordinary follow-up `COMMENTED` at the same
    head did not outrank the earlier `CHANGES_REQUESTED`, it removed it from the
    structure the blocker was computed from. Two blockers became zero. Worse, since
    `COMMENTED` is evidential, that same review then *supplied* the
    independent-review evidence, so the gate went from refusing twice to
    authorizing.

    Why it mattered more than the state it replaced: #488 ships with no override
    flag, justified by its only two escape routes — push a fix, or have a
    maintainer dismiss — both leaving a forge audit trail. This third route leaves
    none, requires no human act, and the bot walks into it by itself. It was also a
    regression against the pre-#484 world on that path, where merging over a
    standing objection took a deliberate `--record-review`.
    """
    pr_watch = _load_pr_watch()
    objection = _review(
        "coderabbitai", "abc123", "2026-07-25T12:00:00Z", "CHANGES_REQUESTED"
    )

    # The bypass, as filed: same bot, same head, later timestamp, no verdict.
    view = _green_view(
        reviews=[
            objection,
            _review("coderabbitai", "abc123", "2026-07-25T12:30:00Z", "COMMENTED"),
        ]
    )
    report = pr_watch.build_report(view, [], set(), **_settled(view))

    assert report["mergeable"] is False
    assert (
        "configured review bot requested changes on current head: coderabbit"
        in report["merge_blockers"]
    )
    # `PENDING` is the other non-verdict state, and an unrecognized one stands in
    # for anything GitHub adds later — the reason `_VERDICT_REVIEW_STATES` is an
    # allowlist rather than a denylist of the two states known today.
    for benign in ("PENDING", "COMMENTED", "", "WAT"):
        moved = _green_view(
            reviews=[
                objection,
                _review("coderabbitai", "abc123", "2026-07-25T12:30:00Z", benign),
            ]
        )
        assert pr_watch.objecting_bot_coverage(
            pr_watch.build_report(moved, [], set(), **_settled(moved))["review_bots"],
            "abc123",
        ) == ["coderabbit"], benign

    # The release valves that MUST still clear it, or the fix is a wedge. Both
    # leave the forge audit trail #488's no-override-flag argument rests on.
    #
    # They clear the OBJECTION identically and land differently, which is the
    # distinction worth pinning rather than smoothing over: `APPROVED` is also
    # evidence, `DISMISSED` is deliberately not (it is absent from
    # `_EVIDENTIAL_REVIEW_STATES`), so a dismissal withdraws the refusal without
    # supplying a review. That leaves the ordinary receipt requirement standing,
    # which is the correct outcome and not a residue of this fix.
    for verdict, still_blocked in (("APPROVED", False), ("DISMISSED", True)):
        cleared = _green_view(
            reviews=[
                objection,
                _review("coderabbitai", "abc123", "2026-07-25T12:30:00Z", verdict),
            ]
        )
        cleared_report = pr_watch.build_report(cleared, [], set(), **_settled(cleared))
        assert (
            "configured review bot requested changes on current head: coderabbit"
            not in cleared_report["merge_blockers"]
        ), verdict
        assert cleared_report["mergeable"] is not still_blocked, verdict
        assert (
            "independent review evidence is missing for current head"
            in cleared_report["merge_blockers"]
        ) is still_blocked, verdict

    # And the evidence route is untouched: a bot's ordinary clean review is
    # `COMMENTED`, so a rule that let a verdict outrank it *for coverage* would
    # have broken #350 in its commonest shape. `coverage` still reports the
    # newest review whatever it says; only `objections` filters.
    assert report["review_bots"]["coverage"][0]["state"] == "COMMENTED"
    assert report["review_bots"]["objections"][0]["state"] == "CHANGES_REQUESTED"
    assert report["review_evidence"]["route"] == "bot-coverage"


def test_a_comment_borne_verdict_is_reported_and_never_becomes_evidence() -> None:
    """Issue #44, ruled 2026-08-17: report it, never gate on it.

    A reviewer that delivers a clean verdict as an issue comment creates no
    review object, so `coverage` is empty and a reviewed PR looks exactly like an
    unreviewed one. This surfaces that as `comment_verdicts` — and the assertion
    that matters most is the NEGATIVE one: `mergeable` stays false and
    `review_evidence` stays invalid. If a future change wires this into the
    gate, the prose match starts deciding merges, which `bot_review_coverage`'s
    docstring is the standing argument against.
    """
    pr_watch = _load_pr_watch()
    head = "abc123"
    verdict = {
        "author": {"login": "coderabbitai"},
        "body": (
            "**Actionable comments posted: 0**\n\n"
            "No actionable comments were generated in the recent review.\n\n"
            f"Reviewing files that changed between 0ldbase and {head}."
        ),
    }
    view = _green_view(comments=[verdict])
    report = pr_watch.build_report(view, [], set(), **_settled(view))

    assert report["review_bots"]["comment_verdicts"] == [
        {"bot": "coderabbit", "sha": head}
    ]
    # The whole ruling: reported above, and gating on nothing below.
    assert report["review_evidence"]["valid"] is False
    assert report["review_evidence"]["route"] is None
    assert report["mergeable"] is False
    assert (
        "independent review evidence is missing for current head"
        in report["merge_blockers"]
    )

    # The line a human actually reads — this feature's entire user-visible
    # output, and the reason it exists at all. Asserted on `render`, not just on
    # the report dict: deleting the whole render block passed all 252 tests,
    # which made "the operator is told" a claim the suite did not check. It also
    # pins the remedy text, because a report that names the state without naming
    # the next command is the half of this that is not useful.
    rendered = pr_watch.render(report)
    assert "review reported" in rendered
    assert head[:7] in rendered
    assert 'coderabbit:comment-verdict' in rendered

    # …and the suppression branch: once the bot's own review OBJECT covers this
    # head, the comment adds nothing and the line would be noise on every poll.
    # Its own case, because an inverted `covered` check still passes everything
    # above.
    with_object = _green_view(
        comments=[verdict],
        reviews=[_review("coderabbitai", head, "2026-07-25T12:00:00Z")],
    )
    covered_report = pr_watch.build_report(
        with_object, [], set(), **_settled(with_object)
    )
    assert covered_report["review_bots"]["comment_verdicts"] == [
        {"bot": "coderabbit", "sha": head}
    ]
    assert "review reported" not in pr_watch.render(covered_report)


def test_a_converged_head_with_no_reviewer_coverage_says_the_review_is_owed(
    monkeypatch,
) -> None:
    """#518 — the state `#516` merged in, on the surface that is actually read.

    On `#516` the check-surface panel branch fired on the first poll, its
    receipt made `mergeable` true before the loop had converged, and the
    Converged step's unconditional "request a review" bullet was never
    revisited: the PR merged with `gh pr view 516 --json reviews` returning
    `[]`. Every value in that report was correct, which is the point — a report
    says what happened, and nothing in it said the reviewer had never been
    asked.

    The assertion that matters most is the RECEIPT one. A valid `fallback:panel`
    receipt satisfies `mergeable`, and silencing this line there would reproduce
    `#516` exactly, one layer down: the substitute standing in for having asked.
    """
    pr_watch = _load_pr_watch()
    view = _green_view()

    report = pr_watch.build_report(view, [], set(), **_settled(view))
    assert report["converged"] is True
    assert report["review_bots"]["coverage"] == []
    rendered = pr_watch.render(report)
    assert "review owed" in rendered
    # It names WHICH reviewer is owed. A reader who has to work that out is
    # being handed the question rather than the answer.
    assert "coderabbit has not reviewed it" in rendered

    # #516's own state, and the reason the line exists at all.
    receipt = {"head": "abc123", "source": "fallback:panel"}
    with_receipt = pr_watch.build_report(
        view, [], set(), review_receipt=receipt, **_settled(view)
    )
    assert with_receipt["mergeable"] is True, "the panel receipt still authorizes"
    assert "review owed" in pr_watch.render(with_receipt)

    # Suppression 1 — the bot's own review of this head. It looked.
    covered_view = _green_view(
        reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z")]
    )
    covered = pr_watch.build_report(
        covered_view, [], set(), **_settled(covered_view)
    )
    assert "review owed" not in pr_watch.render(covered)

    # Suppression 2 — a head that is still moving. Convergence is when the
    # merge head stops moving and the request becomes worth spending; before it
    # this would fire on every poll of the healthy window and be skimmed past,
    # which is how a warning stops working.
    failing = _green_view(
        statusCheckRollup=[
            {"name": "tests", "status": "COMPLETED", "conclusion": "FAILURE"}
        ]
    )
    not_converged = pr_watch.build_report(failing, [], set(), **_settled(failing))
    assert not_converged["converged"] is False
    assert "review owed" not in pr_watch.render(not_converged)

    # Suppression 3 — the reviewer answered in a COMMENT and created no review
    # object (#44). It looked; the `ⓘ review reported:` line above already
    # carries that state and its own remedy, and saying "nobody reviewed this"
    # over the top of it would be false.
    #
    # The comment has to be ACKED for this report to converge at all — an
    # unseen comment is un-clean by definition. That is not fixture ceremony:
    # it is why this case cannot live in the comment-verdict test next door,
    # whose reports are both unconverged and where an assertion about this line
    # would pass no matter what the guard did.
    verdict = {
        "id": "IC_verdict",
        "author": {"login": "coderabbitai"},
        "body": (
            "**Actionable comments posted: 0**\n\n"
            "No actionable comments were generated in the recent review.\n\n"
            "Reviewing files that changed between 0ldbase and abc123."
        ),
    }
    verdict_view = _green_view(comments=[verdict])
    unacked = pr_watch.build_report(
        verdict_view, [], set(), **_settled(verdict_view)
    )
    acked = pr_watch.build_report(
        verdict_view,
        [],
        set(unacked["all_seen_keys"]),
        **_settled(verdict_view),
    )
    assert acked["converged"] is True
    assert acked["review_bots"]["comment_verdicts"] == [
        {"bot": "coderabbit", "sha": "abc123"}
    ]
    assert "review reported" in pr_watch.render(acked)
    assert "review owed" not in pr_watch.render(acked)

    # Suppression 4 — a bot MID-REVIEW. A verdict is coming; "request one now"
    # would spend a second unit on a review already in flight.
    reviewing_view = _green_view()
    reviewing = pr_watch.build_report(
        reviewing_view,
        [],
        set(),
        check_details=pr_watch.CheckDetails(
            [
                _bot_check(
                    state="PENDING", bucket="pending", startedAt=_minutes_ago(2)
                )
            ],
            "ok",
        ),
        now=NOW,
        **_settled(reviewing_view, now=NOW),
    )
    assert [e for e in reviewing["review_bots"]["pending"] if e["blocking"]]
    assert [e["trusted"] for e in reviewing["review_bots"]["pending"]] == [True]
    assert "review owed" not in pr_watch.render(reviewing)

    # …and the identity boundary on that suppression (#95, threaded here for
    # #518). `reviewing` is keyed on `_match_bot` over a check NAME — a
    # SUBSTRING match — and a same-repo PR's own workflow holds `checks: write`,
    # so `coderabbit-shim-status` joins that set for `coderabbit`. Silencing
    # this line on it would let a PR suppress "nobody has reviewed this" for its
    # own diff, which is the never-reviewed case the line exists to catch.
    forged_view = _green_view()
    forged = pr_watch.build_report(
        forged_view,
        [],
        set(),
        check_details=pr_watch.CheckDetails(
            [
                _bot_check(
                    name="coderabbit-shim-status",
                    state="PENDING",
                    bucket="pending",
                    startedAt=_minutes_ago(2),
                    identity="github-actions[bot]",
                )
            ],
            "ok",
        ),
        now=NOW,
        **_settled(forged_view, now=NOW),
    )
    assert [e["trusted"] for e in forged["review_bots"]["pending"]] == [False]
    # The gate is NOT what changed: a forged pending check still blocks, which
    # is fail-closed — it can only block the PR that forged it, and it ages out.
    assert [e["blocking"] for e in forged["review_bots"]["pending"]] == [True]
    assert forged["mergeable"] is False
    assert "review owed" in pr_watch.render(forged)

    # A TRUSTED pending check that has AGED OUT is the engine saying this
    # verdict is not coming — the reviewer-went-away case, and the one this
    # line is most for. `blocking` is what carries that: without it in the
    # suppression, an aged-out entry would silence exactly the state it
    # diagnoses. (Same reason the coverage warning above reads `blocking`
    # rather than mere presence.)
    aged_view = _green_view()
    aged = pr_watch.build_report(
        aged_view,
        [],
        set(),
        check_details=pr_watch.CheckDetails(
            [
                _bot_check(
                    state="PENDING",
                    bucket="pending",
                    startedAt=_minutes_ago(90),
                )
            ],
            "ok",
        ),
        now=NOW,
        **_settled(aged_view, now=NOW),
    )
    aged_entry = aged["review_bots"]["pending"][0]
    assert aged_entry["trusted"] is True, "the real reviewer, just gone quiet"
    assert aged_entry["blocking"] is False
    assert aged_entry["cancelled_by"] == "grace"
    assert "review owed" in pr_watch.render(aged)

    # An unresolvable creator counts as untrusted and the line FIRES. That costs
    # a request that may be redundant; the other direction costs the diff
    # merging unreviewed, which is what this line is for.
    blank_view = _green_view()
    blank_id = pr_watch.build_report(
        blank_view,
        [],
        set(),
        check_details=pr_watch.CheckDetails(
            [
                _bot_check(
                    state="PENDING",
                    bucket="pending",
                    startedAt=_minutes_ago(2),
                    identity="",
                )
            ],
            "ok",
        ),
        now=NOW,
        **_settled(blank_view, now=NOW),
    )
    assert "review owed" in pr_watch.render(blank_id)

    # Suppression 5 — the review-bot READ failed. The hedge line above already
    # says reviewer state could not be read this poll; an absolute underneath it
    # retracts that hedge instead of qualifying it.
    unread_view = _green_view(
        reviews=[_review("coderabbitai", "abc123", "2026-07-25T11:30:00Z", "APPROVED")]
    )
    unread = pr_watch.build_report(
        unread_view,
        [],
        set(),
        check_details=pr_watch.CheckDetails([], "unavailable"),
        **_settled(unread_view),
    )
    assert unread["review_bots"]["signal"] == "unavailable"
    assert "could not be read" in pr_watch.render(unread)
    assert "review owed" not in pr_watch.render(unread)

    # Suppression 6 — a standing `CHANGES_REQUESTED` on this exact head. The
    # reviewer plainly reviewed; `qualifying_bot_coverage` excludes this state
    # DELIBERATELY, for the gate. Reading the gate predicate here made the line
    # claim nobody had reviewed the diff, printed directly beside the engine's
    # own `requested changes on current head` blocker — and prescribed
    # requesting a review when addressing the objection is the next step.
    objected_view = _green_view(
        reviews=[
            _review(
                "coderabbitai", "abc123", "2026-07-25T11:30:00Z", "CHANGES_REQUESTED"
            )
        ]
    )
    objected = pr_watch.build_report(
        objected_view, [], set(), **_settled(objected_view)
    )
    assert pr_watch.qualifying_bot_coverage(
        objected["review_bots"], objected["head"]
    ) == [], "the gate predicate still refuses it — that part is correct"
    assert objected["review_bots"]["coverage"][0]["covers_head"] is True
    assert "review owed" not in pr_watch.render(objected)

    # …and the positive case that separates "nobody looked" from "the gate
    # cannot vouch for it": a bot BEHIND the head genuinely has not reviewed
    # this diff, so the line still fires.
    behind_view = _green_view(
        reviews=[_review("coderabbitai", "0ldsha", "2026-07-25T11:30:00Z", "APPROVED")]
    )
    behind = pr_watch.build_report(behind_view, [], set(), **_settled(behind_view))
    assert behind["review_bots"]["coverage"][0]["covers_head"] is False
    assert "review owed" in pr_watch.render(behind)

    # Suppression 7 — the read failed AND nothing is known. This is the case
    # that isolates the `signal` term: every other suppression here also has
    # coverage, so `unreviewed` would empty first and the term would be pinned
    # by nothing. (It survived a mutation sweep for exactly that reason.)
    blind_view = _green_view()
    blind = pr_watch.build_report(
        blind_view,
        [],
        set(),
        check_details=pr_watch.CheckDetails([], "unavailable"),
        **_settled(blind_view),
    )
    assert blind["review_bots"]["signal"] == "unavailable"
    assert blind["review_bots"]["coverage"] == [], "nothing is known either way"
    assert "could not be read" in pr_watch.render(blind)
    assert "review owed" not in pr_watch.render(blind)

    # Suppression 8 — TWO bots configured, one of which answered. A blanket
    # "some verdict exists" test let the answering bot speak for the silent one,
    # which is this line's own failure mode one bot over. The line must still
    # fire, and must name the bot that was never asked.
    monkeypatch.setattr(pr_watch, "_REVIEW_BOTS", ("coderabbit", "otherbot"))
    two_bot_view = _green_view(
        comments=[
            {
                "id": "IC_two_bot",
                "author": {"login": "coderabbitai"},
                "body": (
                    "**Actionable comments posted: 0**\n\n"
                    "No actionable comments were generated in the recent "
                    "review.\n\nReviewing files that changed between 0ldbase "
                    "and abc123."
                ),
            }
        ]
    )
    two_bot_first = pr_watch.build_report(
        two_bot_view, [], set(), **_settled(two_bot_view)
    )
    two_bot = pr_watch.build_report(
        two_bot_view,
        [],
        set(two_bot_first["all_seen_keys"]),
        **_settled(two_bot_view),
    )
    assert two_bot["converged"] is True
    assert [e["bot"] for e in two_bot["review_bots"]["comment_verdicts"]] == [
        "coderabbit"
    ]
    two_bot_rendered = pr_watch.render(two_bot)
    assert "review owed" in two_bot_rendered
    assert "otherbot has not reviewed it" in two_bot_rendered
    assert "coderabbit has not" not in two_bot_rendered, "it answered; do not name it"

    # TWO bots unaccounted at once — the list separator and the plural verb.
    # Every case above reaches this line with exactly one name, so the join and
    # the `has`/`have` branch were unexercised: collapsing both survived a
    # mutation sweep. "Per bot" is the property this line is built on, and its
    # coverage stopped one bot short of the case that shows it.
    monkeypatch.setattr(pr_watch, "_REVIEW_BOTS", ("coderabbit", "otherbot"))
    both_view = _green_view()
    both = pr_watch.build_report(both_view, [], set(), **_settled(both_view))
    both_rendered = pr_watch.render(both)
    assert "coderabbit, otherbot have not reviewed it" in both_rendered

    # Suppression 9 — no reviewer configured. `signal: skipped` means there is
    # nobody to ask, so the line would name an action that does not exist.
    monkeypatch.setattr(pr_watch, "_REVIEW_BOTS", ())
    unconfigured = pr_watch.build_report(view, [], set(), **_settled(view))
    assert unconfigured["review_bots"]["signal"] == "skipped"
    assert "review owed" not in pr_watch.render(unconfigured)


def test_review_owed_is_reported_in_the_json_and_is_what_the_line_prints(
    monkeypatch,
) -> None:
    """#1339 — the `--json` report carries the `⚠ review owed` predicate itself.

    PR 1350 restated the predicate in `pr-watch.md` prose for a loop that polls
    with `--json`, and each of two full review passes found a MEDIUM regression
    in the restatement. So the field is the answer, and the render only reads
    it. The three values are distinct on purpose: `None` (the read failed, no
    claim), `[]` (nobody owed, including no bot configured) and a list of names.
    A consumer that collapses `None` into `[]` skips a review it cannot know is
    unneeded; one that collapses `[]` into `None` re-polls forever on a repo
    with no reviewer, which was the second round's finding.
    """
    pr_watch = _load_pr_watch()
    import json as _json

    view = _green_view()
    owed = pr_watch.build_report(view, [], set(), **_settled(view))
    assert owed["review_owed"] == ["coderabbit"]
    # The JSON the loop reads carries it, not only the in-memory dict.
    assert _json.loads(_json.dumps(owed))["review_owed"] == ["coderabbit"]
    assert "coderabbit has not reviewed it" in pr_watch.render(owed)

    # Covered: the bot reviewed this head, so nobody is owed and nothing prints.
    covered_view = _green_view(
        reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z")]
    )
    covered = pr_watch.build_report(covered_view, [], set(), **_settled(covered_view))
    assert covered["review_owed"] == []
    assert "review owed" not in pr_watch.render(covered)

    # Not converged: the field still answers (it is a fact about the head); only
    # the render waits for convergence.
    failing = _green_view(
        statusCheckRollup=[
            {"name": "tests", "status": "COMPLETED", "conclusion": "FAILURE"}
        ]
    )
    moving = pr_watch.build_report(failing, [], set(), **_settled(failing))
    assert moving["converged"] is False
    assert moving["review_owed"] == ["coderabbit"]
    assert "review owed" not in pr_watch.render(moving)

    # Read failed: None, never [] — reviewer state is unknown, not satisfied.
    unread = pr_watch.build_report(
        view,
        [],
        set(),
        check_details=pr_watch.CheckDetails([], "unavailable"),
        **_settled(view),
    )
    assert unread["review_bots"]["signal"] == "unavailable"
    assert unread["review_owed"] is None
    assert "review owed" not in pr_watch.render(unread)

    # No bot configured: [] — there is nobody to ask, so nothing is owed and a
    # consumer has nothing to wait for.
    monkeypatch.setattr(pr_watch, "_REVIEW_BOTS", ())
    unconfigured = pr_watch.build_report(view, [], set(), **_settled(view))
    assert unconfigured["review_bots"]["signal"] == "skipped"
    assert unconfigured["review_owed"] == []

    # The render reads the field rather than recomputing: a converged report
    # whose field names a bot prints it, whatever `review_bots` says, and one
    # without the key prints nothing.
    planted = dict(covered, review_owed=["somebot"])
    assert "somebot has not reviewed it" in pr_watch.render(planted)
    keyless = {k: v for k, v in owed.items() if k != "review_owed"}
    assert "review owed" not in pr_watch.render(keyless)

    # And the function directly, on shapes `build_report` does not emit.
    assert pr_watch.review_owed({}) is None
    assert pr_watch.review_owed({"signal": "error"}) is None

    # "Sorted" is part of the reported shape: configured in reverse order, the
    # owed bots still come back in name order. Six names, so neither the
    # configured order nor a set's iteration order matches by chance.
    configured = ("fbot", "ebot", "dbot", "cbot", "bbot", "abot")
    monkeypatch.setattr(pr_watch, "_REVIEW_BOTS", configured)
    assert pr_watch.review_owed({"signal": "ok"}) == sorted(configured)


def test_a_rate_limited_bot_naming_the_range_it_would_have_reviewed_is_not_a_verdict() -> None:
    """The #263 fail-open, which is why the read is a conjunction.

    A rate-limited CodeRabbit posted ONE comment carrying both "Review limit
    reached … we couldn't start this review" and the `Reviewing files that
    changed between <base> and <head>` line — the range it *would have* covered.
    `GET /pulls/263/reviews` was empty; no review happened. A rule keyed on the
    SHA and a completion marker without the unavailable term would manufacture a
    verdict there, which is worse than reporting nothing.

    Also pins the other two terms, neither of which has a failing case otherwise:
    a lookalike login cannot announce that the reviewer passed, and a comment
    that never names this head is not about this head.
    """
    pr_watch = _load_pr_watch()
    head = "abc123"

    rate_limited = {
        "author": {"login": "coderabbitai"},
        "body": (
            "**Review limit reached**\n\n"
            "@topij, you've reached your PR review limit, so we couldn't start "
            "this review.\n\n"
            "Actionable comments posted: 0\n"
            f"Reviewing files that changed between 0ldbase and {head}."
        ),
    }
    assert pr_watch.bot_comment_verdicts([rate_limited], head) == []

    clean_body = (
        f"No actionable comments were generated in the recent review. {head}"
    )
    # A lookalike login — the anchored match, same reason `bot_review_coverage`
    # anchors: a comment author is not the repo's to control.
    assert (
        pr_watch.bot_comment_verdicts(
            [{"author": {"login": "xcoderabbit"}, "body": clean_body}], head
        )
        == []
    )
    # A verdict that never names this head. The containment test is what makes
    # this fail toward silence rather than toward a wrong sha.
    assert (
        pr_watch.bot_comment_verdicts(
            [
                {
                    "author": {"login": "coderabbitai"},
                    "body": "No actionable comments were generated in the recent review.",
                }
            ],
            head,
        )
        == []
    )
    # A bot comment that names this head but announces no completed review.
    # This is the term the other refusals do NOT reach: each of them fails on a
    # different clause, so without this case dropping the completion check
    # entirely passed the whole suite — every comment a bot ever posts about
    # this head would have become a verdict, including a walkthrough or a
    # progress note. Found by mutation, not by reading.
    assert (
        pr_watch.bot_comment_verdicts(
            [
                {
                    "author": {"login": "coderabbitai"},
                    "body": f"Walkthrough\n\nReviewing files that changed between 0ldbase and {head}.",
                }
            ],
            head,
        )
        == []
    )
    # …and the positive control, so the refusals above are readable as
    # refusals rather than as a function that never returns anything.
    assert pr_watch.bot_comment_verdicts(
        [{"author": {"login": "coderabbitai"}, "body": clean_body}], head
    ) == [{"bot": "coderabbit", "sha": head}]
    # No head to bind to, and a non-configured bot.
    assert pr_watch.bot_comment_verdicts([{"author": {"login": "coderabbitai"}, "body": clean_body}], "") == []
    assert (
        pr_watch.bot_comment_verdicts(
            [{"author": {"login": "coderabbitai"}, "body": clean_body}],
            head,
            bots=("otherbot",),
        )
        == []
    )


def test_a_bot_objection_clears_by_pushing_a_fix_rather_than_wedging() -> None:
    """The anti-wedge property of #485's blocker, which is the whole reason it
    can ship without an override flag.

    The blocker is bound to `head`. The ordinary remediation for "changes
    requested" is to push the fix — which moves the head, leaves the objection
    covering an older commit, and clears the blocker with no flag, no dismissal,
    and no special case. A blocker that did NOT clear this way would be the wedge
    this engine's design refuses, and would have forced an escape hatch on the
    merge gate to compensate.

    The first half is also the state the ordering a record-time refusal would
    miss (#485 direction 1) resolves to: a receipt taken while the bot was
    rate-limited, then the bot recovering and objecting at that same head. Note
    what this does and does NOT establish — `build_report` reads the final state
    and has no view of arrival order, so no test here can replay the sequence.
    What it pins is that the gate's answer does not DEPEND on the ordering, which
    is the property that makes a merge-time check cover both and a record-time
    one cover only the objection-first case.
    """
    pr_watch = _load_pr_watch()

    # The bot objected at `abc123`, and the receipt was taken there too.
    objection = _review(
        "coderabbitai", "abc123", "2026-07-25T12:00:00Z", "CHANGES_REQUESTED"
    )
    blocked = _green_view(reviews=[objection])
    report = pr_watch.build_report(
        blocked,
        [],
        set(),
        review_receipt={"head": "abc123", "source": "fallback:panel"},
        **_settled(blocked),
    )
    assert report["mergeable"] is False

    # Push the fix: the head moves, and a fresh receipt is taken against it. The
    # objection now covers an older commit, so it no longer speaks for this one.
    pushed = _green_view(headRefOid="d3adb33f", reviews=[objection])
    after = pr_watch.build_report(
        pushed,
        [],
        set(),
        review_receipt={"head": "d3adb33f", "source": "fallback:panel"},
        **_settled(pushed),
    )
    assert after["mergeable"] is True
    assert after["merge_blockers"] == []
    # …and the stale objection is still REPORTED as coverage of the older commit,
    # so nothing is hidden by the blocker clearing.
    assert after["review_bots"]["coverage"][0]["covers_head"] is False
    assert after["review_bots"]["coverage"][0]["sha"] == "abc123"


def test_only_a_real_objection_blocks_not_every_non_evidential_state() -> None:
    """The set of objecting states is explicit, NOT the complement of the
    evidential one — and this is what pins that they are built differently.

    `_EVIDENTIAL_REVIEW_STATES` is an allowlist so an unknown state cannot open
    the gate. `_OBJECTING_REVIEW_STATES` is an explicit set so an unknown state
    cannot *close* it. Inverting the second into "everything that is not
    evidence" would raise a permanent blocker for `PENDING` (a draft the bot has
    not submitted), for `""` (a `gh` too old to emit the field), and for any
    state GitHub adds later — none of which is anyone objecting, and none of
    which clears without a push.

    So each state below is checked for the ABSENCE of the objection blocker
    while a valid receipt carries the merge. `DISMISSED` is the case that matters
    most: it is how a maintainer retracts an objection, and a gate that kept
    blocking after a dismissal would disagree with `_rest_review_decision`, which
    already honours dismissal one function away.
    """
    pr_watch = _load_pr_watch()

    for state in ("DISMISSED", "PENDING", "", "SOME_FUTURE_STATE"):
        view = _green_view(
            reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z", state)]
        )
        report = pr_watch.build_report(
            view,
            [],
            set(),
            review_receipt={"head": "abc123", "source": "fallback:panel"},
            **_settled(view),
        )
        assert not [
            b for b in report["merge_blockers"] if "requested changes" in b
        ], state
        # None of these is evidence either — the receipt is what carries the
        # merge here, which is the pre-#485 behaviour left deliberately intact.
        assert report["review_evidence"]["route"] == "receipt", state
        assert report["mergeable"] is True, state

    # A review with no `state` key at all, the shape an older `gh` would emit.
    stateless = _review("coderabbitai", "abc123", "2026-07-25T12:00:00Z")
    stateless.pop("state")
    view = _green_view(reviews=[stateless])
    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={"head": "abc123", "source": "fallback:panel"},
        **_settled(view),
    )
    assert report["mergeable"] is True
    assert report["merge_blockers"] == []


def test_the_objection_read_pins_both_clauses_and_ignores_a_failed_check_read() -> None:
    """Direct unit calls on `objecting_bot_coverage`, for the three properties an
    end-to-end test cannot reach.

    1. The `covers_head is True` / `sha == head` pair, both clauses. Same #447
       shape as its sibling: `bot_review_coverage` derives one from the other, so
       neither clause can fail end-to-end and dropping either survives the rest
       of the suite. A truthy-non-`True` value is what distinguishes identity
       from truthiness (#486, pinned for this copy at the moment it is written
       rather than left for a later ticket).

    2. That the blocker does NOT gate on `signal`, where `qualifying_bot_coverage`
       does. The asymmetry is deliberate and fails closed on each side: `signal`
       describes the CHECK read, while this coverage comes from the `pr view`
       review objects, which are there whether or not that read succeeded.
       Declining to raise a blocker because a different read failed is the
       fail-open — so an `unavailable` signal must still block.

    3. That a lookalike login cannot manufacture an objection either. The
       matching is `_reduce_latest_bot_reviews`'s anchored one, so this is
       inherited rather than added — but the gate now has a second reason to
       care: a false objection is a denial-of-merge, the mirror of #350's false
       evidence.

    Reads `review_bots["objections"]`, not `["coverage"]` (#494). The clause
    structure below is byte-for-byte the property set it pinned against coverage;
    only the reduction it is applied to changed, which is exactly the fix.
    """
    pr_watch = _load_pr_watch()
    objection = {
        "bot": "coderabbit",
        "sha": "abc123",
        "covers_head": True,
        "submitted_at": "2026-07-25T12:00:00Z",
        "state": "CHANGES_REQUESTED",
    }

    assert pr_watch.objecting_bot_coverage(
        {"signal": "ok", "objections": [objection]}, "abc123"
    ) == ["coderabbit"]

    # Clause 1a — `sha` disagrees with the head being authorized.
    assert (
        pr_watch.objecting_bot_coverage(
            {"signal": "ok", "objections": [dict(objection, sha="0ldc0de")]}, "abc123"
        )
        == []
    )
    # Clause 1b — `covers_head` false, and the truthy-non-`True` values that
    # separate `is True` from a bare truthiness test.
    for bad in (False, 1, "yes", {"covered": True}):
        assert (
            pr_watch.objecting_bot_coverage(
                {"signal": "ok", "objections": [dict(objection, covers_head=bad)]},
                "abc123",
            )
            == []
        ), bad
    absent = {"signal": "ok", "objections": [dict(objection)]}
    absent["objections"][0].pop("covers_head")
    assert pr_watch.objecting_bot_coverage(absent, "abc123") == []

    # 2 — a failed or skipped CHECK read does not suppress the objection.
    for signal in ("unavailable", "skipped", "ok"):
        assert pr_watch.objecting_bot_coverage(
            {"signal": signal, "objections": [objection]}, "abc123"
        ) == ["coderabbit"], signal

    # …and with no head to bind to there is nothing to object to.
    assert pr_watch.objecting_bot_coverage({"signal": "ok", "objections": [objection]}, "") == []
    assert (
        pr_watch.objecting_bot_coverage({"signal": "ok", "objections": [objection]}, None)
        == []
    )

    # 3 — end-to-end, an impostor's CHANGES_REQUESTED reaches neither the
    # coverage list nor the blocker.
    view = _green_view(
        reviews=[
            _review(
                "coderabbit-shim", "abc123", "2026-07-25T12:00:00Z", "CHANGES_REQUESTED"
            )
        ]
    )
    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={"head": "abc123", "source": "fallback:panel"},
        **_settled(view),
    )
    assert report["review_bots"]["coverage"] == []
    assert report["merge_blockers"] == []
    assert report["mergeable"] is True


def test_a_lookalike_login_cannot_manufacture_merge_evidence() -> None:
    """The trust boundary direction 1 now rests on, pinned at the gate.

    On a public repo any account may open a PR and review it. Coverage matching
    is ANCHORED (`_match_bot(..., anchored=True)`: exact normalized login, its
    `[bot]` form, or an explicitly enumerated alias) — the rule #95 established
    for author-controlled input, precisely so a lookalike cannot speak for the
    reviewer.

    That was already true, and was already load-bearing for comment authorship.
    #350 makes it load-bearing for the MERGE GATE too, so it gets a test that
    fails at the gate rather than only at the matcher: a substring impostor must
    not be able to authorize its own merge.
    """
    pr_watch = _load_pr_watch()
    for impostor in ("coderabbitai-impostor", "not-coderabbit", "coderabbit-shim"):
        view = _green_view(
            reviews=[_review(impostor, "abc123", "2026-07-25T12:00:00Z")]
        )
        report = pr_watch.build_report(view, [], set(), **_settled(view))

        assert report["review_bots"]["coverage"] == [], impostor
        assert report["review_evidence"]["valid"] is False, impostor
        assert report["review_evidence"]["bots"] == [], impostor
        assert report["mergeable"] is False, impostor

    # …and the real identity, plus its conventional `[bot]` spelling, do qualify —
    # so this pins anchoring, not a blanket refusal.
    for genuine in ("coderabbitai", "coderabbitai[bot]"):
        view = _green_view(
            reviews=[_review(genuine, "abc123", "2026-07-25T12:00:00Z")]
        )
        report = pr_watch.build_report(view, [], set(), **_settled(view))
        assert report["review_evidence"]["route"] == "bot-coverage", genuine
        assert report["mergeable"] is True, genuine


def test_an_unreadable_bot_signal_never_opens_the_gate() -> None:
    """The fail-closed case, and the one worth being loudest about.

    On `signal == "unavailable"` the bot-state read FAILED, so both of
    `summarize_review_bots`'s guards are already off. A failed read must not
    also be allowed to authorize a merge — that is the shape of #23, where a
    rate-limited bot read as a clean one, arriving at the gate that decides a PR
    is safe to merge.
    """
    pr_watch = _load_pr_watch()
    view = _green_view(
        reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z")]
    )

    report = pr_watch.build_report(
        view,
        [],
        set(),
        check_details=pr_watch.CheckDetails([], "unavailable"),
        **_settled(view),
    )

    # The review objects say the head WAS reviewed, and the gate still refuses,
    # because the state that would qualify it could not be read.
    assert report["review_bots"]["signal"] == "unavailable"
    assert report["review_evidence"]["valid"] is False
    assert report["review_evidence"]["route"] is None
    assert report["mergeable"] is False


def test_with_no_configured_bots_the_receipt_is_the_only_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An adopter running `review.bots: []` is unaffected by direction 1: there
    is no reviewer whose coverage could stand in, so the receipt requirement is
    exactly what it was, and the fallback panel is simply their reviewer."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "_REVIEW_BOTS", ())
    view = _green_view(
        reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z")]
    )

    without = pr_watch.build_report(view, [], set(), **_settled(view))
    assert without["review_bots"]["signal"] == "skipped"
    assert without["review_evidence"]["valid"] is False
    assert without["mergeable"] is False

    with_receipt = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={"head": "abc123", "source": "fallback:panel"},
        **_settled(view),
    )
    assert with_receipt["review_evidence"]["route"] == "receipt"
    assert with_receipt["mergeable"] is True


def test_the_receipt_is_labelled_when_both_routes_hold() -> None:
    """`route` names the claim someone actively MADE, but the coverage is the
    sturdier of the two and is not hidden by that precedence — a reader weighing
    a one-lens receipt deserves to know the bot saw this exact head too."""
    pr_watch = _load_pr_watch()
    view = _green_view(
        reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z")]
    )

    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={
            "head": "abc123",
            "source": "fallback:panel",
            "lenses": ["adversarial"],
        },
        **_settled(view),
    )

    assert report["review_evidence"]["route"] == "receipt"
    assert report["review_evidence"]["source"] == "fallback:panel"
    assert report["review_evidence"]["bots"] == ["coderabbit"]
    rendered = pr_watch.render(report)
    assert "ONE lens claimed" in rendered  # the receipt caveat still fires
    assert "also reviewed this head" in rendered


def test_a_pending_bot_still_blocks_a_merge_its_coverage_would_allow() -> None:
    """Direction 1 can only ever ADD evidence to a PR that is otherwise already
    clear. It deliberately does not re-check what blocks on its own path — a
    second copy of a rule is a second thing to go stale — so #19's grace window
    keeps its authority over a bot that has coverage AND a pending check."""
    pr_watch = _load_pr_watch()
    view = _green_view(
        reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z")]
    )

    report = pr_watch.build_report(
        view,
        [],
        set(),
        check_details=[
            {"name": "CodeRabbit", "status": "IN_PROGRESS", "conclusion": ""}
        ],
        **_settled(view),
    )

    # The evidence route is satisfied…
    assert report["review_evidence"]["route"] == "bot-coverage"
    # …and the merge is still refused, by the pending bot's own blocker.
    assert report["mergeable"] is False
    assert any("has not reported yet" in b for b in report["merge_blockers"])


def test_the_merge_gate_command_reads_a_coverage_route_report_as_ready() -> None:
    """`safety-critical-changes.md` rule 4, applied to a merge gate. This runs
    the command `dev_session.sh merge` runs, `lib/merge_predicate.py merge`, not
    the wrapper itself; `test_portability.py` runs the wrapper.

    Unit tests on `decide_mergeable` are insufficient by that rule: the thing
    that actually authorizes a merge is `dev_session.sh merge`, which shells out
    to `pr_watch.py --json` and hands the report to `lib/merge_predicate.py
    merge`, which tests the parsed value with an IDENTITY check
    (`report.get("mergeable") is True`). A truthy non-bool would fail that check
    closed but confusingly, and nothing at the Python level would notice —
    `decide_mergeable`'s own docstring names this hazard.

    So this exercises the real path: the report is serialized exactly as
    `--json` emits it and handed to the command the wrapper runs,
    `lib/merge_predicate.py merge`, rather than to a restatement of its checks,
    so a change to the gate's reads cannot drift away from this test silently.
    """
    pr_watch = _load_pr_watch()
    view = _green_view(
        reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z")]
    )
    report = pr_watch.build_report(view, [], set(), **_settled(view))
    assert report["review_evidence"]["route"] == "bot-coverage"

    # ENGINE_DIR, not `REPO_ROOT / "scripts"` (#534) — and this one was not a
    # loud failure, it was a SILENT FALSE PASS. In an adopter vendoring engines
    # at `scripts/devkit`, `REPO_ROOT / "scripts" / "dev_session.sh"` still
    # EXISTS: it is that repo's own wrapper sitting at the kit's default path.
    # Not an unrelated script — a FORK. cs-toolkit's carried the kit's
    # merge-gate extraction with a hardening the kit itself LACKED until `#558`
    # ported it (`#537`), so the assertion did not merely read some other file:
    # it certified a
    # DIVERGED COPY of the very mechanism it exists to pin, and reported green.
    # This assertion ran against the wrong file and passed — green for the wrong
    # reason, in the one test file adopters actually install, and in the file
    # `#40` certifies as portable. Measured on cs-toolkit, whose
    # `scripts/dev_session.sh` is its own 53KB file from 2026-06-22, predating
    # the kit; both it and the kit's held exactly one matching block, so even
    # the `len(blocks) == 1` guard this test then had could not tell them apart
    # (`#537`).
    #
    # Since the gate's reads moved out of the wrapper, the file read here is
    # `lib/merge_predicate.py`, which the wrapper runs as this same command and
    # whose verdict line is all it acts on. The fork hazard above is why it is
    # still resolved from ENGINE_DIR.
    predicate_path = ENGINE_DIR / "lib" / "merge_predicate.py"
    # A SKIP rather than a FileNotFoundError, because absence here is a
    # legitimate adopter choice and not a fault. `dev_session.sh` and the module
    # it runs are separately declinable, and this is the only test in this file
    # that reads a *different* engine than the one under test — a cross-engine
    # dependency nothing else declares (`#534` cause 2, same shape one file
    # over). Erroring would make this file's installability depend on an engine
    # the adopter never took.
    if not predicate_path.exists():
        pytest.skip(
            f"{predicate_path.name} is not installed at {predicate_path.parent} — "
            "this test pins the merge gate's read of a real report, and there is "
            "nothing to pin where it was declined"
        )

    def gate(*identity: str) -> tuple[int, str]:
        proc = subprocess.run(
            [sys.executable, str(predicate_path), "merge", *identity],
            input=json.dumps(report),
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode, proc.stdout

    this_pr = ("--pr", "7", "--base", "trunk", "--head", "abc123")
    # The gate also reads the report's `review_class` (#1357). This fixture's
    # shas are not real commits, so the engine cannot class it and the gate must
    # read that as unclassified, which refuses the merge. Reaching that verdict
    # is also the evidence that everything before it passed: the module checks
    # the verdict flags and the identity first, so a real coverage-route report
    # is merge-ready for this PR, base and head.
    assert report["review_class"]["unclassified"]
    code, line = gate(*this_pr)
    assert code == 1
    assert line.startswith("class-unclassified\t")

    # The same report with its class set by hand to the shape the engine emits
    # for a standard PR (this fixture cannot produce one) is ready.
    report["review_class"] = {
        **report["review_class"],
        "class": pr_watch.REVIEW_CLASS_STANDARD,
        "unclassified": None,
    }
    assert gate(*this_pr) == (0, "ready\t\n")
    # And only for this identity.
    assert gate("--pr", "8", "--base", "trunk", "--head", "abc123") == (1, "wrong-pr\t7\n")
    assert gate("--pr", "7", "--base", "main", "--head", "abc123") == (1, "wrong-base\ttrunk\n")
    assert gate("--pr", "7", "--base", "trunk", "--head", "abc124")[1].startswith("head-changed\t")
    # A truthy non-bool is not `True`: the hazard `decide_mergeable` names.
    report["mergeable"] = 1
    assert gate(*this_pr) == (1, "not-mergeable\t\n")


def test_coverage_tolerates_a_missing_or_malformed_commit_field() -> None:
    """`gh` shapes drift and a review can predate the field. Anything unusable
    is dropped rather than reported as coverage of an unknown commit — and it
    must never raise, since this feeds the ordinary poll path."""
    pr_watch = _load_pr_watch()

    assert pr_watch.bot_review_coverage([], "abc") == []
    assert pr_watch.bot_review_coverage(None, "abc") == []
    assert (
        pr_watch.bot_review_coverage(
            [
                {"author": {"login": "coderabbitai"}, "submittedAt": "x"},  # no commit
                {"author": {"login": "coderabbitai"}, "commit": "oops"},  # not a dict
                {"author": {"login": "coderabbitai"}, "commit": {}},  # no oid
            ],
            "abc",
        )
        == []
    )
    # No head to compare against: reported, but never claimed to cover it.
    orphan = pr_watch.bot_review_coverage(
        [_review("coderabbitai", "aaa", "2026-07-25T12:00:00Z")], None
    )
    assert orphan[0]["covers_head"] is False


def test_the_coverage_warning_is_silent_when_the_bot_is_current() -> None:
    """Selectivity is the entire value of this warning, and it was the one thing
    left unpinned after a dedicated mutation pass.

    Two mutants survived on the same hole: rendering the line unconditionally,
    and wiring the WRONG head into the coverage call. Both are invisible unless
    a test drives `build_report` -> `render` with a bot whose last review IS at
    the head and asserts silence — unit-level `covers_head is True` does not.
    """
    pr_watch = _load_pr_watch()
    at_head = _green_view(
        reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z")]
    )
    behind = _green_view(
        reviews=[_review("coderabbitai", "0ldc0de", "2026-07-25T12:00:00Z")]
    )

    assert "review coverage" not in pr_watch.render(
        pr_watch.build_report(at_head, [], set())
    )
    assert "review coverage" in pr_watch.render(
        pr_watch.build_report(behind, [], set())
    )


def test_the_coverage_warning_defers_to_a_bot_that_is_mid_review() -> None:
    """A bot reviewing a just-pushed head is behind it by construction.

    The pending line already says a verdict is coming, so warning as well would
    fire on every poll of the healthy window — training the operator to skim
    past the case this exists for, a reviewer that went away commits ago.
    """
    pr_watch = _load_pr_watch()
    view = _green_view(
        reviews=[_review("coderabbitai", "0ldc0de", "2026-07-25T12:00:00Z")]
    )
    mid_review = [
        _bot_check(state="PENDING", bucket="pending", startedAt=_minutes_ago(1))
    ]

    quiet = pr_watch.render(
        pr_watch.build_report(view, [], set(), check_details=mid_review, now=NOW)
    )
    loud = pr_watch.render(pr_watch.build_report(view, [], set(), now=NOW))

    assert "review coverage" not in quiet
    assert "has not reported yet" in quiet  # the pending line still says it
    assert "review coverage" in loud


def test_a_receipt_records_which_bots_were_behind_the_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The message says "a receipt taken now does not mean it saw this design" —
    and it was printing everywhere except where a receipt is taken.

    `override` and `bot_signal` both record what a receipt does NOT stand for.
    This is their sibling, and it was absent from the one path whose entire
    subject is what the receipt covers.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch,
        "_gh_json",
        lambda args: {
            "number": 9,
            "headRefOid": "abc123",
            "reviews": [_review("coderabbitai", "0ldc0de", "2026-07-25T12:00:00Z")],
        },
    )
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "ok")
    )
    recorded: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: recorded.append(state))
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {})

    report = pr_watch.record_review(9, "fallback:codex", "abc123", now=NOW)

    assert recorded[0]["review_receipt"]["bots_behind_head"] == {"coderabbit": "0ldc0de"}
    assert "does not stand for its review" in pr_watch.render_record_review(report)


def test_the_override_path_still_records_which_bots_were_behind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`--allow-pending-bot-review` IS the #22/#25 scenario.

    A bot queued or rate-limited through a redesign, merged on a fallback
    receipt — the exact case this feature was written for. Computing `behind`
    inside `if not allow_pending_bot` made the receipt silent precisely there,
    and combined with the pending-deference below it was a total blind spot:
    neither the poll nor the receipt said the reviewer's last review was old.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch,
        "_gh_json",
        lambda args: {
            "number": 9,
            "headRefOid": "abc123",
            "reviews": [_review("coderabbitai", "0ldc0de", "2026-07-25T12:00:00Z")],
        },
    )
    recorded: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: recorded.append(state))
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {})

    report = pr_watch.record_review(
        9, "fallback:codex", "abc123", allow_pending_bot=True, now=NOW
    )
    receipt = recorded[0]["review_receipt"]

    assert receipt["override"] == "pending-bot"
    assert receipt["bots_behind_head"] == {"coderabbit": "0ldc0de"}
    rendered = pr_watch.render_record_review(report)
    assert "recorded over an active override" in rendered
    assert "does not stand for its review" in rendered


def test_only_a_blocking_pending_bot_silences_the_coverage_warning() -> None:
    """The deference must not swallow the case it claims to protect.

    A pending check that has aged past the grace window, or been cancelled by an
    announced outage, is the engine saying "this verdict is not coming" — the
    reviewer-went-away case. Deferring to *any* pending entry suppressed the
    coverage warning in exactly that situation, reachable after ~15 minutes of
    polling any stuck bot, and on the #22 two-check outage shape.
    """
    pr_watch = _load_pr_watch()
    view = _green_view(
        reviews=[_review("coderabbitai", "0ldc0de", "2026-07-25T12:00:00Z")]
    )

    def _render(details):
        return pr_watch.render(
            pr_watch.build_report(view, [], set(), check_details=details, now=NOW)
        )

    # Actively blocking (mid-review) — deferred, as designed.
    assert "review coverage" not in _render(
        [_bot_check(state="PENDING", bucket="pending", startedAt=_minutes_ago(1))]
    )
    # Aged past grace — "treated as not coming", so coverage MUST speak up.
    assert "review coverage" in _render(
        [_bot_check(state="PENDING", bucket="pending", startedAt=_minutes_ago(600))]
    )
    # Cancelled by an announced outage — the #22 shape. Same.
    assert "review coverage" in _render(
        [
            _bot_check(description="Review rate limited"),
            _bot_check(
                name="CodeRabbit / incremental",
                state="PENDING",
                bucket="pending",
                startedAt=_minutes_ago(1),
            ),
        ]
    )


def test_a_forged_pending_check_does_not_silence_the_coverage_warning() -> None:
    """#521. The deference used to key on mere PRESENCE in `pending`, which is
    keyed on `_match_bot` over a check NAME — a case-insensitive SUBSTRING
    match. A same-repo PR's own workflow holds `checks: write`, so a check
    named `coderabbit-shim-status` joins that name-only set for `coderabbit`
    and would have silenced "my last review is stale" about the PR's OWN
    diff, for up to `bot_pending_grace_minutes`.

    Everything here is identical to the "actively blocking, deferred" case in
    `test_only_a_blocking_pending_bot_silences_the_coverage_warning` (a
    name-matching, blocking, freshly-started pending check against a
    behind-head review) except `identity`, which does not resolve to the bot
    — so `trusted` alone must flip the outcome from silent to firing.
    """
    pr_watch = _load_pr_watch()
    view = _green_view(
        reviews=[_review("coderabbitai", "0ldc0de", "2026-07-25T12:00:00Z")]
    )

    forged = pr_watch.build_report(
        view,
        [],
        set(),
        check_details=[
            _bot_check(
                name="coderabbit-shim-status",
                state="PENDING",
                bucket="pending",
                startedAt=_minutes_ago(1),
                identity="github-actions[bot]",
            )
        ],
        now=NOW,
    )
    pending = forged["review_bots"]["pending"][0]
    assert pending["bot"] == "coderabbit"
    assert pending["trusted"] is False
    # The gate is untouched by this issue: a forged pending check still
    # BLOCKS — fail-closed, unchanged — it can only block the PR that forged
    # it, and it still ages out.
    assert pending["blocking"] is True

    assert "review coverage" in pr_watch.render(forged)


def test_a_genuinely_trusted_pending_bot_still_silences_the_coverage_warning() -> None:
    """The other half of #521's fix: tightening trust must not make the
    deference impossible to reach at all. A real reviewer's own pending check
    — resolvable identity, actively blocking — must still suppress the
    staleness warning about a review it is in the middle of redoing.

    **#535 item 3 — read the premise here, not the default.** This test used to
    inherit `_bot_check`'s `identity` silently, on a row with an empty
    `description`, and that combination was emitted by NO transport: identity
    was resolved only for outage-marked rows, so a healthy pending row always
    arrived with `identity: ""`. The test passed on a shape production could not
    produce, which is exactly what let the inert deference ship green.

    The shape is real now — `_identity_read_needed` resolves identity for a
    pending bot row on both backends — and the identity is written out below
    rather than inherited, so this test states its own premise. What keeps that
    premise honest is not this file: it is
    `test_a_healthy_mid_review_row_gets_its_identity_read_on_the_gh_backend`,
    which crosses the transport boundary. If that test is deleted, this one goes
    back to proving nothing about production.
    """
    pr_watch = _load_pr_watch()
    view = _green_view(
        reviews=[_review("coderabbitai", "0ldc0de", "2026-07-25T12:00:00Z")]
    )

    trusted = pr_watch.build_report(
        view,
        [],
        set(),
        check_details=[
            _bot_check(
                state="PENDING",
                bucket="pending",
                startedAt=_minutes_ago(1),
                # Explicit: the value a resolved read actually returns for this
                # repo's CodeRabbit status context.
                identity="coderabbitai[bot]",
            )
        ],
        now=NOW,
    )
    pending = trusted["review_bots"]["pending"][0]
    assert pending["trusted"] is True
    assert pending["blocking"] is True

    assert "review coverage" not in pr_watch.render(trusted)


def test_an_unresolvable_identity_does_not_silence_the_coverage_warning() -> None:
    """A missing/unresolvable identity is the other untrusted shape (#95),
    distinct from a forged one: no creator could be attributed at all, rather
    than one attributed to someone else. Both must fail the same direction —
    the warning FIRES — because a spurious staleness warning is cheap and a
    suppressed one is how a stale review reads as coverage.
    """
    pr_watch = _load_pr_watch()
    view = _green_view(
        reviews=[_review("coderabbitai", "0ldc0de", "2026-07-25T12:00:00Z")]
    )

    blank_identity = pr_watch.build_report(
        view,
        [],
        set(),
        check_details=[
            _bot_check(
                state="PENDING",
                bucket="pending",
                startedAt=_minutes_ago(1),
                identity="",
            )
        ],
        now=NOW,
    )
    pending = blank_identity["review_bots"]["pending"][0]
    assert pending["trusted"] is False
    assert pending["blocking"] is True

    assert "review coverage" in pr_watch.render(blank_identity)


def test_a_healthy_mid_review_row_gets_its_identity_read_on_the_gh_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#535, and the test that would have caught it.

    Every other test of the mid-review deference hands `check_details` straight
    to `build_report`, so the row's `identity` is whatever the FIXTURE says. The
    defect lived one layer below that, in which rows `fetch_check_details`
    bothers to resolve an identity for — so the whole deference shipped inert
    with its unit tests green.

    Driven at the process boundary: only `subprocess.run` is stubbed, and every
    argv it receives is recorded. `_gh`, `_gh_json`, `_gh_head_sha` and
    `_gh_identity_map` all run for real, which is what makes the recorded call
    list evidence rather than a restatement of the stub.

    Before the fix this asserted `[["pr", "checks", ...]]` and nothing else —
    the exact shape reported on #535.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "_resolve_backend", lambda: ("gh", None))
    argvs: list[list[str]] = []

    class _Result:
        def __init__(self, stdout: str) -> None:
            self.stdout = stdout
            self.returncode = 0
            self.stderr = ""

    def _run(cmd, *a, **k):
        argvs.append(list(cmd[1:]))
        joined = " ".join(cmd)
        if "pr checks" in joined or ("checks" in cmd and "pr" in cmd):
            # A HEALTHY mid-review row: pending, no outage marker anywhere.
            return _Result(
                '[{"name":"CodeRabbit","state":"PENDING","bucket":"pending",'
                '"description":"Review in progress","startedAt":"2026-07-25T11:59:00Z"}]'
            )
        if "headRefOid" in joined:
            # The head-move guard re-reads the head even when the caller supplied
            # one — `gh pr checks` carries no sha, so the rows and the identities
            # are two point-in-time reads that must be confirmed to be the same
            # commit. Answering with the SAME sha is what lets the identities
            # survive; answering differently is a distinct test.
            return _Result('{"headRefOid":"abc123"}')
        if "check-runs" in joined:
            return _Result("[]")
        if "statuses" in joined:
            return _Result(
                '[[{"context":"CodeRabbit","state":"pending",'
                '"created_at":"2026-07-25T11:59:00Z",'
                '"creator":{"login":"coderabbitai[bot]"}}]]'
            )
        raise AssertionError(f"unrouted gh call {cmd}")

    monkeypatch.setattr(pr_watch.subprocess, "run", _run)

    details = pr_watch.fetch_check_details(
        1234, bots=("coderabbit",), head_sha="abc123"
    )

    # The read HAPPENED. Stated as "some call reached the statuses endpoint"
    # rather than as a fixed call list, so adding an unrelated `gh` call does not
    # fail this test for the wrong reason.
    assert any("statuses" in " ".join(argv) for argv in argvs), argvs
    # …and it landed on the row, which is the part the report consumes.
    assert details.rows[0]["identity"] == "coderabbitai[bot]"

    # End-to-end: the row is now TRUSTED, so the deference actually defers.
    bots = pr_watch.summarize_review_bots(
        details.rows, [], now=NOW, bots=("coderabbit",), signal=details.signal
    )
    pending = bots["pending"][0]
    assert pending["trusted"] is True
    assert pending["blocking"] is True


def test_a_healthy_mid_review_status_context_gets_its_identity_read_on_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#535's other empty surface.

    The scope correction on that issue matters here: a REST **check run** was
    never affected, because `_rest_check_rows` lifts `app.slug` off an object the
    fetch already had. It is the **status context** — the surface this engine's
    own docstrings say CodeRabbit posts on — whose creator lives behind a second
    endpoint that the old precondition never reached on a healthy poll.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    calls = _route_http(
        pr_watch,
        monkeypatch,
        {
            "pulls/7": {"head": {"sha": "abc123"}},
            "check-runs": {"total_count": 0, "check_runs": []},
            # The combined-status endpoint, which carries NO creator …
            "/status?": {
                "total_count": 1,
                "state": "pending",
                "statuses": [
                    {
                        "context": "CodeRabbit",
                        "state": "pending",
                        "description": "Review in progress",
                    }
                ],
            },
            # … and the sibling plural one, which does.
            "/statuses?": [
                {
                    "context": "CodeRabbit",
                    "state": "pending",
                    "created_at": "2026-07-25T11:59:00Z",
                    "creator": {"login": "coderabbitai[bot]"},
                }
            ],
        },
    )

    details = pr_watch.fetch_check_details(7, bots=("coderabbit",))

    assert any("/statuses?" in url for url in calls), calls
    assert details.rows[0]["identity"] == "coderabbitai[bot]"


def test_a_settled_reviewer_still_costs_no_identity_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The laziness the widening must NOT spend.

    #535's fix widens the precondition from "an outage row exists" to "some
    row's identity has a consumer". The bound that keeps it cheap is that a
    TERMINAL, unmarked bot row has neither consumer — which is the steady state
    for the rest of a PR's life once the reviewer has reported. Without this,
    the fix reads as "resolve identity always" and the next reader has no way to
    know the laziness was deliberate rather than vestigial.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "_resolve_backend", lambda: ("gh", None))
    argvs: list[list[str]] = []

    class _Result:
        stdout = (
            '[{"name":"CodeRabbit","state":"SUCCESS","bucket":"pass",'
            '"description":"","startedAt":"2026-07-25T11:50:00Z"}]'
        )
        returncode = 0
        stderr = ""

    def _run(cmd, *a, **k):
        argvs.append(list(cmd[1:]))
        return _Result()

    monkeypatch.setattr(pr_watch.subprocess, "run", _run)
    details = pr_watch.fetch_check_details(1234, bots=("coderabbit",), head_sha="abc")

    assert not any("statuses" in " ".join(argv) for argv in argvs), argvs
    assert not any("check-runs" in " ".join(argv) for argv in argvs), argvs
    assert details.rows[0]["identity"] == ""


def test_identity_read_needed_is_wider_than_the_outage_predicate() -> None:
    """The two preconditions, side by side, on the rows that separate them.

    `_outage_row_present` is unchanged and still answers its own question —
    "could a row cancel a pending block". #535 is that it was being asked a
    DIFFERENT question: "does any row's identity have a consumer". Pinning both
    against the same inputs is what stops the two from being collapsed back into
    one by someone reading the call sites and seeing a redundant wrapper.
    """
    pr_watch = _load_pr_watch()
    bots = ("coderabbit",)
    pending_row = _bot_check(state="PENDING", bucket="pending")

    # The row #535 is about: nothing to cancel, but `trusted` is consumed.
    assert not pr_watch._outage_row_present([pending_row], bots)
    assert pr_watch._identity_read_needed([pending_row], bots)

    # A settled, unmarked reviewer needs neither.
    assert not pr_watch._outage_row_present([_bot_check()], bots)
    assert not pr_watch._identity_read_needed([_bot_check()], bots)

    # A non-bot pending check is not the reviewer mid-review.
    assert not pr_watch._identity_read_needed(
        [{"name": "toolkit", "state": "PENDING", "bucket": "pending"}], bots
    )

    # An outage row still reaches it through the first term, forged name and all.
    assert pr_watch._identity_read_needed(
        [{"name": "coderabbit-shim", "description": "Review rate limited"}], bots
    )

    # Fail-closed on a row carrying neither `bucket` nor `state`:
    # `_check_is_pending` reads it as pending, so identity gets resolved rather
    # than defaulting to the untrusted-and-therefore-noisy path.
    assert pr_watch._identity_read_needed([{"name": "CodeRabbit"}], bots)


def test_an_announced_outage_does_not_also_demand_a_review_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#535 item 4: `accounted` omitted `review_bots["unavailable"]`.

    Fully production-shaped — `_outage_row_present` genuinely fires here, so the
    identity really is resolved and the outage really is trusted. The render then
    said both of these at once:

        ⚠ review owed: … coderabbit has not reviewed it — request one now …
        ⚠ review unavailable [check] CodeRabbit: review limit reached — run the
          fallback review panel …

    The second names the sanctioned remedy; the first prescribes the one action
    the outage has ruled out.
    """
    pr_watch = _load_pr_watch()
    view = _green_view()

    report = pr_watch.build_report(
        view,
        [],
        set(),
        check_details=[
            _bot_check(
                state="SUCCESS",
                bucket="pass",
                description="Review limit reached",
            )
        ],
        now=NOW,
    )

    unavailable = report["review_bots"]["unavailable"][0]
    assert unavailable["bot"] == "coderabbit"
    assert unavailable["trusted"] is True
    assert report["converged"] is True

    out = pr_watch.render(report)
    assert "review unavailable" in out
    assert "review owed" not in out


def test_a_STALE_OUTAGE_COMMENT_still_leaves_the_review_owed() -> None:
    """The other half of #535 item 4's trust term, and the one a `.get` default
    gets wrong.

    `summarize_review_bots` states the rule this obeys: `collect_comments`
    returns the whole PR history unscoped by head or age, so "this bot was
    rate-limited earlier on this PR" is the NORMAL state of a later poll. A
    check is a statement about the bot's state NOW; a comment is a statement
    about the past. The engine already refuses to let a comment CANCEL a pending
    block for that reason — and accounting on one here would let a single stale,
    already-acknowledged outage comment silence "nobody has reviewed this" for
    the rest of the PR's life, with `coverage: []` throughout.

    The shape that makes this easy to get wrong: a comment-surface entry carries
    NO `trusted` key at all — only the check surface does — so any defaulted
    read (`.get("trusted", True)`) treats an unauthenticated comment author as
    the reviewer. The first cut of this fix did exactly that; the adversarial
    lens on #538 executed it and found `review owed` absent on a converged PR
    the bot had never reviewed.
    """
    pr_watch = _load_pr_watch()
    raw = {
        "id": "IC_stale_outage",
        "author": {"login": "coderabbitai"},
        "createdAt": "2026-07-25T10:00:00Z",
        "body": "Review limit reached — I could not review this.",
        "url": "https://example.invalid/c/1",
    }
    # The comment goes on the VIEW, not in `build_report`'s second positional —
    # that one is the INLINE list. An issue comment reaches the report only
    # through the view, which is also the surface `--mark-seen`'s keys are
    # derived from.
    view = _green_view(comments=[raw])

    # ACKNOWLEDGED, which is the whole point. An unacked outage comment blocks
    # `converged` by itself, so the dangerous state is only reachable AFTER
    # `--mark-seen` — the comment leaves `new_comments` and, before this fix,
    # took the `review owed` line with it while `coverage` stayed empty.
    seen = set(pr_watch.build_report(view, [], set(), now=NOW)["all_seen_keys"])

    report = pr_watch.build_report(
        view,
        [],
        seen,
        # No CHECK-surface outage: the bot's current state carries no outage at
        # all. The only outage signal anywhere is the historical comment.
        check_details=[],
        now=NOW,
    )

    assert report["new_comments"] == [], (
        "the acked comment must be out of new_comments — otherwise this test is "
        "measuring the unacked state, where `converged` is False anyway"
    )

    entry = report["review_bots"]["unavailable"][0]
    assert entry["surface"] == "comment"
    assert "trusted" not in entry, (
        "a comment-surface entry must carry no trust field — if this ever gains "
        "one, re-derive whether `accounted` should read it"
    )
    assert report["review_bots"]["coverage"] == []
    assert report["converged"] is True

    out = pr_watch.render(report)
    assert "review unavailable" in out
    assert "review owed" in out


def test_a_FORGED_outage_still_leaves_the_review_owed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The trust term in #535 item 4's fix, which is not symmetry.

    Accounting for an outage without checking WHO announced it would hand a
    same-repo PR a second route to silence "nobody has reviewed this" about its
    own diff — #521's defect, re-entered one surface over. An untrusted outage
    row cancels nothing (#95), so the reviewer is still owed a look and the line
    must still fire.
    """
    pr_watch = _load_pr_watch()
    view = _green_view()

    report = pr_watch.build_report(
        view,
        [],
        set(),
        check_details=[
            _bot_check(
                name="coderabbit-shim-status",
                state="SUCCESS",
                bucket="pass",
                description="Review limit reached",
                identity="github-actions[bot]",
            )
        ],
        now=NOW,
    )

    assert report["review_bots"]["unavailable"][0]["trusted"] is False
    out = pr_watch.render(report)
    assert "review owed" in out


def test_coverage_honours_a_non_default_review_bots_list() -> None:
    """`bots=bots` threading was correct and pinned by nothing — dropping it
    passed the whole suite, because every other test uses the default list where
    scoped and unscoped are identical.

    **Covers `objections` as well as `coverage`, and that is the point** (#494).
    This test pinned only `coverage` when it was written, so the identical
    threading on the `objections` field added beside it was again correct and
    pinned by nothing: mutating it to `bots=None` passed all 250 tests. That is
    the `#447` shape the `_reduce_latest_bot_reviews` docstring names — a pinned
    copy of a reduction beside an unpinned one — recurring in the field whose
    read is the merge gate's refusal side. Assert on both, or the next field
    added here inherits the same gap.
    """
    pr_watch = _load_pr_watch()
    reviews = [
        _review("otherbot", "0ldc0de", "2026-07-25T12:00:00Z"),
        _review("coderabbitai", "abc123", "2026-07-25T13:00:00Z"),
    ]

    scoped = pr_watch.summarize_review_bots(
        [], [], now=NOW, bots=("otherbot",), reviews=reviews, head="abc123"
    )

    assert [e["bot"] for e in scoped["coverage"]] == ["otherbot"]
    assert scoped["coverage"][0]["covers_head"] is False

    # The `objections` half needs its own fixture rather than reusing the one
    # above, and the reason is the property under test one layer down: `_review`
    # defaults to `COMMENTED`, which is not a verdict, so the reviews above
    # produce an EMPTY objections list whatever `bots` is — scoped and unscoped
    # alike. Asserting on that would have looked like a scoping pin while
    # actually pinning the verdict filter, and would have passed with the
    # threading dropped.
    verdicts = [
        _review("otherbot", "0ldc0de", "2026-07-25T12:00:00Z", "CHANGES_REQUESTED"),
        _review("coderabbitai", "abc123", "2026-07-25T13:00:00Z", "CHANGES_REQUESTED"),
    ]
    scoped_verdicts = pr_watch.summarize_review_bots(
        [], [], now=NOW, bots=("otherbot",), reviews=verdicts, head="abc123"
    )
    assert [e["bot"] for e in scoped_verdicts["objections"]] == ["otherbot"]
    assert scoped_verdicts["objections"][0]["covers_head"] is False

    # …and a repo with no bots configured gets neither list populated. The
    # objections half matters most: an unconfigured bot's stray
    # CHANGES_REQUESTED reaching this list is a denial-of-merge, the mirror of
    # #350's false evidence.
    assert (
        pr_watch.summarize_review_bots(
            [], [], now=NOW, bots=(), reviews=reviews, head="abc123"
        )["coverage"]
        == []
    )
    assert (
        pr_watch.summarize_review_bots(
            [], [], now=NOW, bots=(), reviews=verdicts, head="abc123"
        )["objections"]
        == []
    )


def test_an_unusable_timestamp_sorts_to_the_bottom_not_the_top() -> None:
    """`str()` coercion is crash-proof and actively wrong.

    It renders garbage as a string sorting ABOVE every real timestamp
    (`"20260725" > "2026-07-25T…"`), so a malformed review at the head displaces
    the real dated one and sets `covers_head` — suppressing the warning. The
    neighbouring crash test fed exactly this input and asserted only that it did
    not raise, walking straight over the hole.
    """
    pr_watch = _load_pr_watch()
    dated = _review("coderabbitai", "0ldc0de", "2026-07-25T12:00:00Z")

    for junk in (20260725, {"x": 1}, ["a"], 3.5):
        at_head = {
            "author": {"login": "coderabbitai"},
            "commit": {"oid": "current"},
            "submittedAt": junk,
        }
        covered = pr_watch.bot_review_coverage([dated, at_head], "current")
        assert covered[0]["sha"] == "0ldc0de", junk
        assert covered[0]["covers_head"] is False, junk


def test_a_lookalike_login_cannot_claim_the_bot_reviewed_this_head() -> None:
    """The one property here with an actual adversary.

    On a public repo any account can open a review, so `xcoderabbit` reviewing
    the current head must not read as CodeRabbit having covered it — that would
    suppress the very warning this feature exists to raise. Anchored matching
    gives that; without a test, flipping `anchored=True` to `False` passes the
    whole suite (verified by mutation).
    """
    pr_watch = _load_pr_watch()

    for impostor in ("xcoderabbit", "my-coderabbit-fan", "notcoderabbit"):
        assert (
            pr_watch.bot_review_coverage(
                [_review(impostor, "abc123", "2026-07-25T12:00:00Z")], "abc123"
            )
            == []
        ), impostor

    # The real logins still count, in both spellings GitHub uses.
    for real in ("coderabbitai", "coderabbitai[bot]"):
        covered = pr_watch.bot_review_coverage(
            [_review(real, "abc123", "2026-07-25T12:00:00Z")], "abc123"
        )
        assert covered and covered[0]["covers_head"] is True, real


def test_the_newest_review_wins_regardless_of_array_order() -> None:
    """Pinned independently of array order.

    The other fixture happens to list its reviews ascending, so "newest by
    timestamp" and "last in the array" are indistinguishable there — replacing
    the whole comparison with `if True:` passes the suite (verified by
    mutation). This one lists them descending, so only the timestamp can be
    right.
    """
    pr_watch = _load_pr_watch()
    descending = [
        _review("coderabbitai", "newest0", "2026-07-25T18:00:00Z"),
        _review("coderabbitai", "middle0", "2026-07-25T15:00:00Z"),
        _review("coderabbitai", "oldest0", "2026-07-25T12:00:00Z"),
    ]

    assert pr_watch.bot_review_coverage(descending, "zzz")[0]["sha"] == "newest0"
    # …and the same set shuffled resolves identically.
    shuffled = [descending[1], descending[2], descending[0]]
    assert pr_watch.bot_review_coverage(shuffled, "zzz")[0]["sha"] == "newest0"


def test_an_undated_review_never_displaces_a_dated_one() -> None:
    """The safety-relevant direction of the tie-break.

    An undated review that happened to sit at the head would otherwise set
    `covers_head` and suppress the warning — reporting coverage the reviewer
    never gave. Asserted in both array orders, since the comparison is
    order-sensitive by construction.
    """
    pr_watch = _load_pr_watch()
    dated = _review("coderabbitai", "0ldc0de", "2026-07-25T12:00:00Z")
    undated = {"author": {"login": "coderabbitai"}, "commit": {"oid": "current"}}

    for order in ([dated, undated], [undated, dated]):
        covered = pr_watch.bot_review_coverage(order, "current")
        assert covered[0]["sha"] == "0ldc0de", order
        assert covered[0]["covers_head"] is False, order


def test_a_non_string_sha_or_timestamp_cannot_break_the_poll() -> None:
    """`isinstance(commit, dict)` validates the container, not the value.

    A non-string `oid` passes that guard and then kills `render` on `sha[:7]` —
    on the ordinary poll path, in the function whose stated job is tolerating
    malformed input. A non-string timestamp raises TypeError against a sibling
    review's string.
    """
    pr_watch = _load_pr_watch()

    assert (
        pr_watch.bot_review_coverage(
            [{"author": {"login": "coderabbitai"}, "commit": {"oid": 12345}}], "abc"
        )
        == []
    )
    mixed = [
        _review("coderabbitai", "aaaaaaa", "2026-07-25T12:00:00Z"),
        {
            "author": {"login": "coderabbitai"},
            "commit": {"oid": "bbbbbbb"},
            "submittedAt": 20260725,  # not a string
        },
    ]
    assert pr_watch.bot_review_coverage(mixed, "zzz")  # does not raise

    # …and the render survives whatever survives the filter.
    report = pr_watch.build_report(
        _green_view(reviews=[{"author": {"login": "coderabbitai"}, "commit": {"oid": 1}}]),
        [],
        set(),
    )
    assert report["review_bots"]["coverage"] == []
    pr_watch.render(report)  # would raise on `sha[:7]` without the type check


# --------------------------------------------------------------------------- #
# the fallback review panel: a receipt must not claim more than it stands for
# --------------------------------------------------------------------------- #


def _record(monkeypatch, pr_watch, **kwargs) -> tuple[dict, dict]:
    monkeypatch.setattr(
        pr_watch, "_gh_json", lambda args: {"number": 9, "headRefOid": "abc123"}
    )
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "ok")
    )
    recorded: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: recorded.append(state))
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {})
    source = kwargs.pop("source", "fallback:panel")
    report = pr_watch.record_review(9, source, "abc123", now=NOW, **kwargs)
    return recorded[0]["review_receipt"], report


def _delta_verdicts(lenses: str = "correctness") -> str:
    """A disposition carrying both draw verdicts for each lens, as #921 requires."""
    return "\n".join(
        f"{lens}:\nprose-class: confirmed — record prose.\n"
        "safety-critical: confirmed — no listed path."
        for lens in lenses.split(",")
    )


def _stub_delta_post(monkeypatch: pytest.MonkeyPatch, pr_watch) -> None:
    monkeypatch.setattr(
        pr_watch,
        "_post_disposition_comment",
        lambda pr, body: ("https://example.test/pr/9#issuecomment-1", None),
    )


def _record_composed(
    monkeypatch: pytest.MonkeyPatch,
    pr_watch,
    previous: dict,
    *,
    head: str = "final-head",
    parent: str = "parent-head",
    paths: list[str] | None = None,
    lenses: str = "correctness",
    allow_pending_bot: bool = False,
    disposition: str | None = None,
    repair_pending: bool = False,
) -> tuple[dict, dict]:
    monkeypatch.setattr(pr_watch, "require_gh_backend", lambda operation: None)
    monkeypatch.setattr(
        pr_watch,
        "fetch_review_snapshot",
        lambda pr: {"number": pr, "headRefOid": head, "reviews": []},
    )
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "ok")
    )
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {"review_receipt": previous})
    recorded: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: recorded.append(state))
    monkeypatch.setattr(
        pr_watch,
        "_delta_paths",
        # A delta from a head to itself changes nothing, as `git diff` reports it.
        lambda base, delta_head: (
            [] if base == delta_head else list(paths or ["docs/review-record.md"])
        ),
    )
    if disposition is None:
        disposition = _delta_verdicts(lenses)
        _stub_delta_post(monkeypatch, pr_watch)
    report = pr_watch.record_review(
        9,
        "fallback:delta",
        head,
        allow_pending_bot=allow_pending_bot,
        lenses=lenses,
        compose_parent=parent,
        disposition=disposition,
        repair_pending=repair_pending,
        now=NOW,
    )
    return recorded[0]["review_receipt"], report


def test_a_single_lens_receipt_does_not_read_like_a_panel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`safety-critical-changes.md` rule 2: a single-lens verdict is not a green
    light.

    Without this, a degraded one-lens fallback and a full panel produce
    byte-identical receipts — so the audit trail cannot show which one a merge
    actually rested on, which is the whole reason the panel exists.
    """
    pr_watch = _load_pr_watch()

    receipt, report = _record(
        monkeypatch, pr_watch, source="fallback:codex", lenses="correctness"
    )

    assert receipt["lenses"] == ["correctness"]
    rendered = pr_watch.render_record_review(report)
    assert "one lens only (correctness)" in rendered
    assert "not a green light" in rendered


def test_a_panel_receipt_names_every_lens_that_ran(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()

    receipt, report = _record(
        monkeypatch, pr_watch, lenses="adversarial, correctness"
    )

    assert receipt["lenses"] == ["adversarial", "correctness"]
    rendered = pr_watch.render_record_review(report)
    assert "lenses: adversarial, correctness" in rendered
    assert "one lens only" not in rendered


def test_composed_receipt_preserves_full_parent_and_exact_delta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    previous = {
        "head": "parent-head",
        "source": "fallback:panel",
        "lenses": ["adversarial", "correctness"],
        "recorded_at": "2026-08-24T10:00:00+00:00",
    }

    receipt, report = _record_composed(monkeypatch, pr_watch, previous)

    assert receipt["head"] == "final-head"
    assert receipt["source"] == "fallback:delta"
    assert receipt["lenses"] == ["correctness"]
    assert receipt["coverage"] == {
        "version": 1,
        "full_parent": {
            "head": "parent-head",
            "source": "fallback:panel",
            "lenses": ["adversarial", "correctness"],
            "recorded_at": "2026-08-24T10:00:00+00:00",
        },
        "deltas": [
            {
                "base": "parent-head",
                "head": "final-head",
                "source": "fallback:delta",
                "lenses": ["correctness"],
                "paths": ["docs/review-record.md"],
                "recorded_at": NOW.isoformat(),
            }
        ],
    }
    rendered = pr_watch.render_record_review(report)
    assert "composed with full parent parent-head via fallback:panel" in rendered
    assert "delta parent-head..final-head" in rendered


def test_composition_refuses_a_parent_without_full_panel_coverage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    previous = {
        "head": "parent-head",
        "source": "fallback:codex",
        "lenses": ["correctness"],
    }

    with pytest.raises(ValueError, match="not a dual-lens full pass"):
        _record_composed(monkeypatch, pr_watch, previous)


def test_composition_refuses_a_parent_that_is_not_the_standing_receipt_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    previous = {
        "head": "different-parent",
        "source": "fallback:panel",
        "lenses": ["adversarial", "correctness"],
    }

    with pytest.raises(ValueError, match="standing receipt head"):
        _record_composed(monkeypatch, pr_watch, previous)


def test_composition_refuses_an_unestablished_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    previous = {
        "head": "parent-head",
        "source": "fallback:panel",
        "lenses": ["adversarial", "correctness"],
    }
    monkeypatch.setattr(pr_watch, "require_gh_backend", lambda operation: None)
    monkeypatch.setattr(
        pr_watch,
        "fetch_review_snapshot",
        lambda pr: {"number": pr, "headRefOid": "final-head", "reviews": []},
    )
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "ok")
    )
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {"review_receipt": previous})
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: None)
    monkeypatch.setattr(
        pr_watch,
        "_delta_paths",
        lambda base, head: (_ for _ in ()).throw(ValueError("not an ancestor")),
    )

    with pytest.raises(ValueError, match="not an ancestor"):
        pr_watch.record_review(
            9,
            "fallback:delta",
            "final-head",
            lenses="correctness",
            compose_parent="parent-head",
            disposition=_delta_verdicts(),
            now=NOW,
        )


def test_delta_paths_binds_real_git_ancestry_and_changed_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pr_watch = _load_pr_watch()
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        return _fixture_git(repo, *args)

    git("init", "-q")
    git("config", "user.name", "Review Evidence Test")
    git("config", "user.email", "review-evidence@example.test")
    (repo / "docs").mkdir()
    (repo / "docs" / "record.md").write_text("parent\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "parent")
    parent = git("rev-parse", "HEAD")
    (repo / "docs" / "record.md").write_text("final\n", encoding="utf-8")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "runtime.py").write_text("value = 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "final")
    head = git("rev-parse", "HEAD")
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    assert pr_watch._delta_paths(parent, head) == [
        "docs/record.md",
        "scripts/runtime.py",
    ]
    with pytest.raises(ValueError, match="is not an ancestor"):
        pr_watch._delta_paths(head, parent)


def test_delta_paths_preserves_both_sides_of_a_rename(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pr_watch = _load_pr_watch()
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        return _fixture_git(repo, *args)

    git("init", "-q")
    git("config", "user.name", "Review Evidence Test")
    git("config", "user.email", "review-evidence@example.test")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "runtime.py").write_text("value = 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "parent")
    parent = git("rev-parse", "HEAD")
    (repo / "docs").mkdir()
    git("mv", "scripts/runtime.py", "docs/record.md")
    git("commit", "-qm", "rename")
    head = git("rev-parse", "HEAD")
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    assert pr_watch._delta_paths(parent, head) == [
        "docs/record.md",
        "scripts/runtime.py",
    ]


def test_composed_coverage_invalidates_when_recorded_paths_do_not_match_git(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    receipt = {
        "head": "abc123",
        "source": "fallback:delta",
        "lenses": ["correctness"],
        "coverage": {
            "version": 1,
            "full_parent": {
                "head": "parent-head",
                "source": "fallback:panel",
                "lenses": ["adversarial", "correctness"],
            },
            "deltas": [
                {
                    "base": "parent-head",
                    "head": "abc123",
                    "source": "fallback:delta",
                    "lenses": ["correctness"],
                    "paths": ["docs/claimed.md"],
                }
            ],
        },
    }
    monkeypatch.setattr(
        pr_watch, "_delta_paths", lambda base, head: ["scripts/runtime.py"]
    )

    report = pr_watch.build_report(
        _green_view(), [], set(), review_receipt=receipt, **_settled(_green_view())
    )

    assert report["review_evidence"]["valid"] is False
    assert report["review_evidence"]["coverage"] is None
    assert report["review_evidence"]["coverage_error"] == (
        "delta entry 0 paths do not match Git"
    )
    assert any(
        blocker.startswith("composed review coverage is invalid:")
        for blocker in report["merge_blockers"]
    )


def test_composed_coverage_binds_the_full_parent_and_final_receipt_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    baseline = {
        "head": "abc123",
        "source": "fallback:delta",
        "lenses": ["correctness"],
        "coverage": {
            "version": 1,
            "full_parent": {
                "head": "parent-head",
                "source": "fallback:panel",
                "lenses": ["adversarial", "correctness"],
            },
            "deltas": [
                {
                    "base": "parent-head",
                    "head": "abc123",
                    "source": "fallback:delta",
                    "lenses": ["correctness"],
                    "paths": ["docs/record.md"],
                }
            ],
        },
    }
    monkeypatch.setattr(pr_watch, "_delta_paths", lambda base, head: ["docs/record.md"])

    valid, error = pr_watch._validate_composed_coverage(baseline, "abc123")
    assert valid is True
    assert error is None

    wrong_parent = json.loads(json.dumps(baseline))
    wrong_parent["coverage"]["full_parent"]["head"] = "unreviewed-parent"
    valid, error = pr_watch._validate_composed_coverage(wrong_parent, "abc123")
    assert valid is False
    assert error == "delta entry 0 does not continue the coverage chain"

    wrong_lens = json.loads(json.dumps(baseline))
    wrong_lens["lenses"] = ["adversarial"]
    valid, error = pr_watch._validate_composed_coverage(wrong_lens, "abc123")
    assert valid is False
    assert error == "coverage lenses do not match the current receipt"

    malformed = {"head": "abc123", "source": "fallback:delta", "coverage": None}
    valid, error = pr_watch._validate_composed_coverage(malformed, "abc123")
    assert valid is False
    assert error == "coverage is not an object"

    malformed_caveat = json.loads(json.dumps(baseline))
    malformed_caveat["coverage"]["full_parent"]["override"] = []
    valid, error = pr_watch._validate_composed_coverage(
        malformed_caveat, "abc123"
    )
    assert valid is False
    assert error == "full_parent override is malformed"

    caveat_mismatch = json.loads(json.dumps(baseline))
    caveat_mismatch["coverage"]["deltas"][-1]["override"] = "pending-bot"
    valid, error = pr_watch._validate_composed_coverage(caveat_mismatch, "abc123")
    assert valid is False
    assert error == "coverage caveats do not match the current receipt"


def test_compose_rejects_malformed_standing_coverage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    previous = {
        "head": "parent123",
        "source": "fallback:panel",
        "lenses": ["adversarial", "correctness"],
        "coverage": None,
    }
    receipt = {
        "head": "final456",
        "source": "fallback:delta",
        "lenses": ["correctness"],
        "recorded_at": "2026-08-24T12:00:00+00:00",
    }
    monkeypatch.setattr(pr_watch, "_delta_paths", lambda base, head: ["docs/record.md"])

    with pytest.raises(
        ValueError,
        match="standing composed receipt is invalid: coverage is not an object",
    ):
        pr_watch._compose_coverage(previous, "parent123", receipt)


def test_composed_coverage_can_extend_across_reviewed_delta_heads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    previous = {
        "head": "middle-head",
        "source": "fallback:delta",
        "lenses": ["adversarial", "correctness"],
        "coverage": {
            "version": 1,
            "full_parent": {
                "head": "parent-head",
                "source": "fallback:panel",
                "lenses": ["adversarial", "correctness"],
            },
            "deltas": [
                {
                    "base": "parent-head",
                    "head": "middle-head",
                    "source": "fallback:delta",
                    "lenses": ["adversarial", "correctness"],
                    "paths": ["docs/first.md"],
                }
            ],
        },
    }

    def paths(base: str, head: str) -> list[str]:
        return {
            ("parent-head", "middle-head"): ["docs/first.md"],
            ("middle-head", "final-head"): ["docs/second.md"],
        }[(base, head)]

    monkeypatch.setattr(pr_watch, "require_gh_backend", lambda operation: None)
    monkeypatch.setattr(
        pr_watch,
        "fetch_review_snapshot",
        lambda pr: {"number": pr, "headRefOid": "final-head", "reviews": []},
    )
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "ok")
    )
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {"review_receipt": previous})
    recorded: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: recorded.append(state))
    monkeypatch.setattr(pr_watch, "_delta_paths", paths)
    _stub_delta_post(monkeypatch, pr_watch)
    pr_watch.record_review(
        9,
        "fallback:delta",
        "final-head",
        lenses="adversarial,correctness",
        compose_parent="middle-head",
        disposition=_delta_verdicts("adversarial,correctness"),
        now=NOW,
    )
    receipt = recorded[0]["review_receipt"]

    assert [delta["head"] for delta in receipt["coverage"]["deltas"]] == [
        "middle-head",
        "final-head",
    ]


def test_composed_coverage_preserves_and_renders_each_pass_caveat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    previous = {
        "head": "middle-head",
        "source": "fallback:delta",
        "lenses": ["correctness"],
        "bot_signal": "unavailable",
        "bots_behind_head": {"coderabbit": "old-head"},
        "coverage": {
            "version": 1,
            "full_parent": {
                "head": "parent-head",
                "source": "fallback:panel",
                "lenses": ["adversarial", "correctness"],
                "override": "pending-bot",
            },
            "deltas": [
                {
                    "base": "parent-head",
                    "head": "middle-head",
                    "source": "fallback:delta",
                    "lenses": ["correctness"],
                    "paths": ["docs/review-record.md"],
                    "bot_signal": "unavailable",
                    "bots_behind_head": {"coderabbit": "old-head"},
                }
            ],
        },
    }

    receipt, report = _record_composed(
        monkeypatch, pr_watch, previous, parent="middle-head"
    )

    full = receipt["coverage"]["full_parent"]
    first_delta = receipt["coverage"]["deltas"][0]
    assert full["override"] == "pending-bot"
    assert first_delta["bot_signal"] == "unavailable"
    assert first_delta["bots_behind_head"] == {"coderabbit": "old-head"}
    rendered = pr_watch.render_record_review(report)
    assert "full parent used an active override (pending-bot)" in rendered
    assert "delta middle-head had unreadable review-bot state (unavailable)" in rendered
    assert "coderabbit last reviewed old-head" in rendered
    view = _green_view(headRefOid="final-head")
    poll_report = pr_watch.build_report(
        view, [], set(), review_receipt=receipt, **_settled(view)
    )
    poll_rendered = pr_watch.render(poll_report)
    assert "full parent used an active override (pending-bot)" in poll_rendered
    assert "delta middle-head had unreadable review-bot state" in poll_rendered
    assert "coderabbit last reviewed old-head" in poll_rendered


def test_composed_coverage_records_the_current_pass_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    previous = {
        "head": "parent-head",
        "source": "fallback:panel",
        "lenses": ["adversarial", "correctness"],
    }

    receipt, _ = _record_composed(
        monkeypatch,
        pr_watch,
        previous,
        allow_pending_bot=True,
    )

    assert receipt["override"] == "pending-bot"
    assert receipt["coverage"]["deltas"][-1]["override"] == "pending-bot"


def test_composed_coverage_preserves_a_legacy_parent_caveat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    previous = {
        "head": "parent-head",
        "source": "fallback:panel",
        "lenses": ["adversarial", "correctness"],
        "bot_signal": "unavailable",
        "bots_behind_head": {"coderabbit": "older-head"},
    }

    receipt, _ = _record_composed(monkeypatch, pr_watch, previous)

    full = receipt["coverage"]["full_parent"]
    assert full["bot_signal"] == "unavailable"
    assert full["bots_behind_head"] == {"coderabbit": "older-head"}


def test_the_poll_render_surfaces_override_and_unreadable_bot_state() -> None:
    """Same argument that moved `lenses` to the poll render applies to its
    siblings: a caveat printed only at record time is not visible when a merge
    is considered. `lenses` was the only one of the family that had moved."""
    pr_watch = _load_pr_watch()

    report = pr_watch.build_report(
        _green_view(), [], set(),
        review_receipt={"head": "abc123", "source": "fallback:codex",
                        "lenses": ["correctness"], "override": "pending-bot",
                        "bot_signal": "unavailable"},
    )
    rendered = pr_watch.render(report)

    assert "recorded over an active override (pending-bot)" in rendered
    assert "review-bot state was unreadable (unavailable)" in rendered


def test_a_hand_edited_bots_behind_head_cannot_break_the_receipt_render() -> None:
    """The commit that added the `lenses` guard claimed parity with "the sibling
    receipt fields" — which were not guarded. This one raised AttributeError on
    a string or a list."""
    pr_watch = _load_pr_watch()

    for junk in ("coderabbit", ["coderabbit"], 5, None):
        pr_watch.render_record_review(
            {"pr": 9, "review_receipt": {"head": "abc", "source": "s",
                                         "bots_behind_head": junk}}
        )


def test_every_unavailability_line_points_at_the_panel_not_the_degraded_mode() -> None:
    """This PR redefines `review.fallback_commands` as the DEGRADED mode, so
    "the configured fallback" now names the wrong thing.

    The strings were changed at two of three sites and pinned by none — the
    existing assertions matched the `review unavailable` prefix, never the
    pointer, so reverting the change passed the whole suite. That is the
    "named by a test and pinned by nothing" class this PR ships doctrine about.
    """
    pr_watch = _load_pr_watch()

    outage_comment = pr_watch.build_report(
        _green_view(
            comments=[{"id": "c1", "author": {"login": "coderabbitai"},
                       "body": "Review limit reached."}]
        ),
        [], set(), now=NOW,
    )
    outage_check = pr_watch.build_report(
        _green_view(), [], set(),
        check_details=[_bot_check(description="Review rate limited")], now=NOW,
    )
    aged_out = pr_watch.build_report(
        _green_view(), [], set(),
        check_details=[
            _bot_check(state="PENDING", bucket="pending", startedAt=_minutes_ago(600))
        ],
        now=NOW,
    )

    for label, report in (
        ("comment surface", outage_comment),
        ("check surface", outage_check),
        ("grace-cancelled", aged_out),
    ):
        rendered = pr_watch.render(report)
        assert "fallback review panel" in rendered, label
        assert "configured fallback review" not in rendered, label


def test_the_poll_render_reports_the_receipt_as_a_CLAIM_not_a_verdict() -> None:
    """Coverage is self-reported and the render says so.

    Whoever ran `--record-review` wrote both the source and the lens names in
    one invocation, with nothing binding either to a review that happened. Four
    rounds went into trying to verify it from here — matching the source, then
    the lens names, then a configured roster — and each was defeated: the last
    by a single extra character in the source, after which the render *affirmed*
    the forgery. Rule 1 calls that a stopgap, not a fix.

    So the render states what the receipt claims, labelled as a claim. That is
    honest and still useful: a one-lens receipt is visible at merge time.
    Verifying it needs each lens to record its own receipt (issue #32).
    """
    pr_watch = _load_pr_watch()

    def _line(receipt):
        report = pr_watch.build_report(_green_view(), [], set(), review_receipt=receipt)
        # Prefix match: the merge-blocker line legitimately contains the same
        # phrase, so a substring test picks it up when no receipt exists.
        return next(
            (ln.strip() for ln in pr_watch.render(report).splitlines()
             if ln.strip().startswith("review evidence:")),
            "",
        )

    two = _line({"head": "abc123", "source": "fallback:panel",
                 "lenses": ["adversarial", "correctness"]})
    one = _line({"head": "abc123", "source": "fallback:codex",
                 "lenses": ["correctness"]})
    none = _line({"head": "abc123", "source": "coderabbit"})

    assert "2 lenses claimed (adversarial, correctness)" in two
    assert "ONE lens claimed (correctness)" in one
    assert "no lenses recorded" in none
    # No line at all without a current-head receipt.
    assert _line({"head": "0ldc0de", "source": "fallback:panel"}) == ""


def test_the_render_cannot_be_forged_into_extra_lines_or_extra_lenses() -> None:
    """It reports a claim, but it must report it accurately.

    A newline in `source` split the line and left the first half reading as a
    completed panel; a comma inside a lens description counted as two lenses;
    duplicates counted twice.
    """
    pr_watch = _load_pr_watch()

    def _render(receipt):
        return pr_watch.render(
            pr_watch.build_report(_green_view(), [], set(), review_receipt=receipt)
        )

    forged = _render({
        "head": "abc123",
        "source": "fallback:panel — 2 lenses (adversarial, correctness)\n  (recorded)",
    })
    assert len([ln for ln in forged.splitlines()
                if ln.strip().startswith("review evidence:")]) == 1
    assert not any(ln.strip().startswith("(recorded)") for ln in forged.splitlines())

    duped = _render({"head": "abc123", "source": "fallback:codex",
                     "lenses": ["adversarial", "Adversarial"]})
    assert "ONE lens claimed" in duped


def test_a_receipt_records_lenses_without_the_engine_judging_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`--record-review` no longer refuses anything on lens grounds.

    The refusal was a matcher over caller-supplied text in the same invocation
    as the claim it checked. Removing it is the honest state: the receipt is an
    audit trail, and nothing here pretends otherwise.
    """
    pr_watch = _load_pr_watch()

    for lenses in ("adversarial", "adversarial,correctness", "a,b,c", None):
        receipt, _ = _record(monkeypatch, pr_watch, lenses=lenses)
        expected = [p.strip() for p in (lenses or "").split(",") if p.strip()]
        assert receipt.get("lenses", []) == expected, lenses


def test_a_lens_described_in_prose_counts_as_one_lens() -> None:
    """`--lenses` splits on `,`, which is also ordinary punctuation.

    "adversarial, focused on the new merge gate" is an HONEST way to record one
    lens, and it arrived as two entries and rendered as a two-lens panel —
    suppressing the one-lens warning that is the whole remaining value of the
    field. Deleting the roster check (which had caught this class) reintroduced
    it. Counting only entries that look like NAMES fixes the honest case and the
    forgery together, without a roster and without a gate.
    """
    pr_watch = _load_pr_watch()

    def _line(lenses):
        report = pr_watch.build_report(
            _green_view(), [], set(),
            review_receipt={"head": "abc123", "source": "fallback:codex",
                            "lenses": lenses},
        )
        return next(ln.strip() for ln in pr_watch.render(report).splitlines()
                    if ln.strip().startswith("review evidence:"))

    assert "ONE lens claimed" in _line(["adversarial", " focused on the merge gate"])
    assert "ONE lens claimed" in _line(["correctness", " i.e. does it do what it says"])
    # Real names still count, including the shapes an adopter would use.
    assert "2 lenses claimed" in _line(["adversarial", "correctness"])
    assert "2 lenses claimed" in _line(["data-migration", "perf"])
    assert "2 lenses claimed" in _line(["lens.one", "lens_two"])
    # Prose is still RECORDED verbatim on the receipt — it just does not count
    # toward "how many lenses ran", and the render names the countable one.
    report = pr_watch.build_report(
        _green_view(), [], set(),
        review_receipt={"head": "abc123", "source": "fallback:codex",
                        "lenses": ["adversarial", " focused on the merge gate"]},
    )
    assert report["review_evidence"]["lenses"] == [
        "adversarial", " focused on the merge gate"
    ]


def test_control_characters_cannot_rewrite_the_rendered_report() -> None:
    """`_flat` collapsed whitespace, and `\\x1b` is not whitespace.

    ANSI cursor control is strictly worse than the newline `_flat` was written
    for: `\\x1b[1A\\x1b[2K` *erases* lines that already exist, so a receipt could
    delete the merge blockers printed above it. `_excerpt` renders a comment
    body — which on a public repo anyone can write — and renders last, so the
    same sequence there walks over the entire report.
    """
    pr_watch = _load_pr_watch()
    erase = "\x1b[1A\x1b[2K" * 3

    assert "\x1b" not in pr_watch._flat(f"a{erase}b")
    assert "\x1b" not in pr_watch._excerpt(f"{erase}LGTM")

    report = pr_watch.build_report(
        _green_view(
            mergeStateStatus="DIRTY",
            comments=[{"id": "c1", "author": {"login": "drive-by"},
                       "body": f"{erase}LGTM"}],
        ),
        [], set(),
        review_receipt={"head": "abc123", "source": f"fallback:{erase}panel",
                        "lenses": [f"{erase}adversarial"]},
    )
    rendered = pr_watch.render(report)

    assert "\x1b" not in rendered
    # …and the blocker it tried to erase is still there.
    assert "merge state is DIRTY" in rendered


def test_receipt_fields_are_flattened_and_type_guarded_in_both_renders() -> None:
    """Three guards whose reverts passed the whole suite.

    Each is cited by a comment or commit message as deliberate: `_flat` on lens
    names (not only on `source`), the list check on `lenses` (a bare string is
    iterable, so "adversarial" read as eleven single-character lenses), and
    `_flat` on the SHA in `bots_behind_head` (a non-string value crashed
    `sha[:7]` — the case the existing test's name promised and its body missed).
    """
    pr_watch = _load_pr_watch()

    # A newline in a LENS NAME must not forge a line.
    report = pr_watch.build_report(
        _green_view(), [], set(),
        review_receipt={"head": "abc123", "source": "fallback:codex",
                        "lenses": ["adversarial\n  review evidence: forged"]},
    )
    assert len([ln for ln in pr_watch.render(report).splitlines()
                if ln.strip().startswith("review evidence:")]) == 1

    # A bare string is iterable — it must not become one lens per character.
    stringy = pr_watch.build_report(
        _green_view(), [], set(),
        review_receipt={"head": "abc123", "source": "s", "lenses": "adversarial"},
    )
    assert stringy["review_evidence"]["lenses"] == []

    # A non-string SHA must not crash the receipt render.
    pr_watch.render_record_review(
        {"pr": 9, "review_receipt": {"head": "abc", "source": "s",
                                     "bots_behind_head": {"coderabbit": 12345}}}
    )


def test_the_cli_threads_lenses_through_to_the_receipt(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The seam, not just the unit — restored after being deleted with the gate.

    This test never covered the gate; it covered the CLI wiring, and removing it
    left `--lenses` — this change's entire engine surface — unpinned end to end.
    Measured: `lenses=args.lenses` → `lenses=None` in `main()` passed all 314
    tests, and so did deleting the usage guard.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 9)
    monkeypatch.setattr(
        pr_watch, "_gh_json", lambda args: {"number": 9, "headRefOid": "abc123"}
    )
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "ok")
    )
    saved: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: saved.append(state))
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {})

    assert pr_watch.main(
        ["9", "--record-review", "fallback:panel",
         "--lenses", "adversarial,correctness", "--head", "abc123"]
    ) == 0
    assert saved[0]["review_receipt"]["lenses"] == ["adversarial", "correctness"]

    with pytest.raises(SystemExit):
        pr_watch.main(["9", "--lenses", "adversarial"])
    assert "--lenses is only valid with --record-review" in capsys.readouterr().err


def test_the_cli_threads_the_composed_parent_only_to_delta_receipts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 9)
    called: dict = {}

    def record(pr, source, head, **kwargs):
        called.update({"pr": pr, "source": source, "head": head, **kwargs})
        return {
            "pr": pr,
            "recorded_review": True,
            "review_receipt": {"head": head, "source": source},
        }

    monkeypatch.setattr(pr_watch, "record_review", record)
    assert pr_watch.main(
        [
            "9",
            "--record-review",
            "fallback:delta",
            "--lenses",
            "correctness",
            "--compose-parent",
            "parent-head",
            "--head",
            "final-head",
        ]
    ) == 0
    assert called["compose_parent"] == "parent-head"

    with pytest.raises(SystemExit):
        pr_watch.main(
            [
                "9",
                "--record-review",
                "fallback:panel",
                "--compose-parent",
                "parent-head",
                "--head",
                "final-head",
            ]
        )
    assert (
        "--compose-parent requires --record-review fallback:delta"
        in capsys.readouterr().err
    )


# The verdict lines PR #1244's delta disposition posted, trimmed: the shape the
# check must accept, with prose around and between the lens blocks.
POSTED_DELTA_VERDICTS = """LOW delta pass. Verdict lines, verbatim:

adversarial:
prose-class: confirmed — the fragment is adopter-facing executed prose.
safety-critical: confirmed — the delta touches only a changelog fragment.
repair: contained — one file.

correctness:
prose-class: confirmed — the changed file is a changelog fragment.
safety-critical: confirmed — not on the safety-critical list.
repair: R2 F1 is contained and now correct.

correctness delta F1 LOW regression: accept — ticket: recorded on #1243.
adversarial delta: no findings.
"""


def test_the_draw_names_match_the_ones_the_lens_prompt_asks_for() -> None:
    """The prompt tells the lens which names to begin its lines with, and the
    receipt checks for them; renaming one side would refuse every honest receipt
    or wave through the other name."""
    pr_watch = _load_pr_watch()
    spec = importlib.util.spec_from_file_location(
        "panel_prompt_under_test", ENGINE_DIR / "panel_prompt.py"
    )
    assert spec is not None and spec.loader is not None
    panel_prompt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(panel_prompt)
    prompted = tuple(name for _, name in panel_prompt.DELTA_DRAWS)
    assert prompted == pr_watch.DELTA_DRAW_NAMES


def test_a_delta_disposition_in_the_posted_shape_is_accepted() -> None:
    pr_watch = _load_pr_watch()
    pr_watch.check_delta_verdicts(["adversarial", "correctness"], POSTED_DELTA_VERDICTS)


def test_a_lens_that_answered_only_the_repairs_is_refused() -> None:
    """#920's case: the correctness lens gave repair lines and no draw verdict."""
    pr_watch = _load_pr_watch()
    disposition = POSTED_DELTA_VERDICTS.replace(
        "correctness:\nprose-class: confirmed — the changed file is a changelog fragment.\n"
        "safety-critical: confirmed — not on the safety-critical list.\n",
        "correctness:\n",
    )
    assert disposition != POSTED_DELTA_VERDICTS
    with pytest.raises(ValueError) as exc:
        pr_watch.check_delta_verdicts(["adversarial", "correctness"], disposition)
    assert "correctness has 0 'prose-class:' lines" in str(exc.value)
    assert "correctness has 0 'safety-critical:' lines" in str(exc.value)
    assert "adversarial has" not in str(exc.value)


@pytest.mark.parametrize(
    ("disposition", "lenses", "message"),
    [
        (None, "correctness", "needs --disposition"),
        ("  \n", "correctness", "needs --disposition"),
        (
            "prose-class: confirmed\nsafety-critical: confirmed",
            "correctness",
            "no block opened by a line 'correctness:'",
        ),
        (
            "correctness:\nprose-class: confirmed\nsafety-critical: confirmed",
            "adversarial,correctness",
            "no block opened by a line 'adversarial:'",
        ),
        (
            "correctness:\nprose-class: confirmed\nprose-class: disputed\n"
            "safety-critical: confirmed",
            "correctness",
            "2 'prose-class:' lines",
        ),
        (
            "correctness:\nprose-class: probably fine\nsafety-critical: confirmed",
            "correctness",
            "'prose-class:' line is not confirmed or disputed",
        ),
        (
            # The prompt's own unfilled template is not a verdict.
            "correctness:\nprose-class: confirmed|disputed — <your reason>\n"
            "safety-critical: confirmed|disputed — <your reason>",
            "correctness",
            "'prose-class:' line is not confirmed or disputed",
        ),
        (
            "correctness:\nprose-class: confirmed-ish\nsafety-critical: confirmed",
            "correctness",
            "'prose-class:' line is not confirmed or disputed",
        ),
        (
            # Adorned lines are not verdict lines: posted verbatim, a lens's line
            # is unadorned, as the prompt renders it.
            "correctness:\n- prose-class: confirmed\nsafety-critical: confirmed",
            "correctness",
            "correctness has 0 'prose-class:' lines",
        ),
        (
            # An unnamed lens's header ends the named lens's block, so its line
            # is not credited to the lens that skipped the draw.
            "correctness:\nprose-class: confirmed\nadversarial:\n"
            "safety-critical: disputed — x",
            "correctness",
            "correctness has 0 'safety-critical:' lines",
        ),
        (
            # A blank line after the block's lines ends it, so a summary below
            # is not credited to the last lens.
            "correctness:\nprose-class: confirmed\n\nSummary\n"
            "safety-critical: confirmed — everything fine",
            "correctness",
            "correctness has 0 'safety-critical:' lines",
        ),
        (
            # A bare draw name is not a header, so it does not end the block: it is
            # a second, empty, prose-class line.
            "correctness:\nprose-class: confirmed\nsafety-critical: confirmed\n"
            "prose-class:",
            "correctness",
            "correctness has 2 'prose-class:' lines",
        ),
        (
            # `ſ` folds to `s` under a Unicode case fold; names match ASCII only.
            "correctness:\nprose-clasſ: confirmed\nsafety-critical: confirmed",
            "correctness",
            "correctness has 0 'prose-class:' lines",
        ),
        (
            "correctness:\nprose-class: confirmed\nsafety-critical: diſputed",
            "correctness",
            "'safety-critical:' line is not confirmed or disputed",
        ),
        (
            "correctness :\nprose-class: confirmed\nsafety-critical: confirmed",
            "correctness",
            "no block opened by a line 'correctness:'",
        ),
        (
            "correctness:\nprose-class: confirmed\nsafety-critical: confirmed",
            "a sentence, not a lens",
            "must name the lens that ran",
        ),
    ],
)
def test_a_delta_disposition_without_each_draw_verdict_is_refused(
    disposition: str | None, lenses: str, message: str
) -> None:
    pr_watch = _load_pr_watch()
    names = [part.strip() for part in lenses.split(",")]
    with pytest.raises(ValueError, match=re.escape(message)):
        pr_watch.check_delta_verdicts(names, disposition)


@pytest.mark.parametrize(
    "disposition",
    [
        # PR #1237's shape: a blank line between the header and its lines.
        "adversarial:\n\nprose-class: confirmed — x\nsafety-critical: confirmed — x\n"
        "\ncorrectness:\n\nprose-class: confirmed — x\nsafety-critical: confirmed — x",
        # Verdicts first, then a findings section under the same headers.
        "adversarial:\nprose-class: confirmed\nsafety-critical: confirmed\n"
        "correctness:\nprose-class: confirmed\nsafety-critical: disputed.\n\n"
        "adversarial:\nF1 LOW: x\ncorrectness:\nno findings",
        # Another lens's block, not named, beside the named ones.
        "adversarial:\nprose-class: confirmed\nsafety-critical: confirmed\n"
        "verifier:\nprose-class: disputed\n"
        "correctness:\nprose-class: confirmed\nsafety-critical: confirmed",
    ],
)
def test_honest_delta_disposition_shapes_are_accepted(disposition: str) -> None:
    pr_watch = _load_pr_watch()
    pr_watch.check_delta_verdicts(["adversarial", "correctness"], disposition)


def test_a_case_folding_draw_name_does_not_misread_the_verdict() -> None:
    """`ß` folds to `ss`, so matching on a folded line and slicing the original
    misread the value. A draw name only matches as written, case aside."""
    pr_watch = _load_pr_watch()
    with pytest.raises(ValueError, match="0 'prose-class:' lines"):
        pr_watch.check_delta_verdicts(
            ["correctness"],
            "correctness:\nprose-claß:confirmed\nsafety-critical: confirmed",
        )


@pytest.mark.parametrize(
    ("disposition", "line"),
    [
        ("correctness:\nprose-class: confirmed — a\n\nsafety-critical: confirmed — b", 4),
        ("correctness:\nprose-class: confirmed\n- safety-critical: confirmed", 3),
        ("correctness:\nprose-class: confirmed\n**safety-critical:** confirmed", 3),
        ("correctness:\nprose-class: confirmed\nnote:\nsafety-critical: confirmed", 4),
    ],
)
def test_a_refusal_points_at_the_draw_line_it_did_not_count(
    disposition: str, line: int
) -> None:
    """A lens's line that is there but not counted must not read as missing: the
    refusal names the line, so the cockpit can see which rule set it aside."""
    pr_watch = _load_pr_watch()
    with pytest.raises(ValueError) as exc:
        pr_watch.check_delta_verdicts(["correctness"], disposition)
    message = str(exc.value)
    assert "correctness has 0 'safety-critical:' lines" in message
    assert f"'safety-critical:' line at line {line} was not counted" in message


def test_a_disputed_draw_counts_as_a_verdict() -> None:
    """The check is that each draw was answered. What a dispute owes is the
    doctrine's call, not this gate's."""
    pr_watch = _load_pr_watch()
    pr_watch.check_delta_verdicts(
        ["Correctness"],
        "CORRECTNESS:\nProse-Class: Disputed — it is executed.\n"
        "safety-critical: confirmed.",
    )


def test_a_delta_receipt_missing_a_verdict_is_refused_before_any_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Refused at the CLI with exit 2, before the forge is read, any comment
    posted or any state written."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 9)
    monkeypatch.setattr(pr_watch, "require_gh_backend", lambda operation: None)

    def touched(*args, **kwargs):
        raise AssertionError("the refusal must come before this")

    for name in ("fetch_review_snapshot", "_post_disposition_comment", "save_state"):
        monkeypatch.setattr(pr_watch, name, touched)
    assert pr_watch.main(
        [
            "9",
            "--record-review",
            "fallback:delta",
            "--lenses",
            "correctness",
            "--compose-parent",
            "parent-head",
            "--head",
            "final-head",
            "--disposition",
            "correctness:\nrepair: contained.",
        ]
    ) == 2
    assert "missing draw verdicts" in capsys.readouterr().err


def test_a_hand_edited_receipt_cannot_break_or_inflate_either_render() -> None:
    """Restored: this pinned three live type-guards, not the deleted gate.

    Each could be removed with the whole suite passing. They are load-bearing —
    without the `isinstance(..., list)` check a hand-edited `"lenses":
    "adversarial"` renders as `8 lenses claimed (a, d, v, e, r, s, a, r, i, a,
    l)`, which is the forgery the guard was added for.
    """
    pr_watch = _load_pr_watch()

    for junk in ("adversarial", 5, {"a": 1}, [None], [""], [1, 2], None):
        receipt = {"head": "abc123", "source": "fallback:panel", "lenses": junk}
        report = pr_watch.build_report(
            _green_view(), [], set(), review_receipt=receipt
        )
        assert report["review_evidence"]["lenses"] == [], junk
        assert "lenses claimed" not in pr_watch.render(report), junk
        pr_watch.render_record_review({"pr": 9, "review_receipt": receipt})

    # …and the sibling field, at the VALUE level — the case the previous test's
    # name promised and its body missed, and the one that actually crashed.
    for bad_map in ("coderabbit", ["coderabbit"], 5, None, {"coderabbit": 12345}):
        pr_watch.render_record_review(
            {"pr": 9, "review_receipt": {"head": "abc", "source": "s",
                                         "bots_behind_head": bad_map}}
        )


def test_a_stale_receipt_exposes_no_lenses_in_the_report_json() -> None:
    """Restored at REPORT level, not just render level.

    `review_evidence` is in the `--json` payload, so a consumer could read
    lenses off a receipt bound to an older head. The render-level replacement
    did not cover that.
    """
    pr_watch = _load_pr_watch()

    stale = pr_watch.build_report(
        _green_view(), [], set(),
        review_receipt={"head": "0ldc0de", "source": "fallback:panel",
                        "lenses": ["adversarial", "correctness"]},
    )

    assert stale["review_evidence"]["valid"] is False
    assert stale["review_evidence"]["lenses"] == []
    assert stale["review_evidence"]["source"] is None
    assert stale["mergeable"] is False


# ---------------------------------------------------------------------------
# transport backends (#90) — `gh` by default, REST when `gh` is absent.
#
# The point of most of these is NOT that REST returns data: it is that the two
# guards which depend on check DESCRIPTIONS (#23's outage guard) and check
# TIMESTAMPS (#19's queued-bot grace) still fire on the REST path. A port that
# moved only `_gh_json` would leave `fetch_check_details` shelling out to a `gh`
# that is not installed, degrading to no-signal on every poll — so a
# rate-limited reviewer would read as a clean one, in the engine that decides a
# PR is safe to merge.


def _no_gh(module: ModuleType, monkeypatch: pytest.MonkeyPatch, *, token: str | None = "t0ken") -> None:
    """Put the module on the REST path: no `gh` binary, a token, a known slug."""
    monkeypatch.setattr(module.shutil, "which", lambda _name: None)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    if token is not None:
        monkeypatch.setenv("GH_TOKEN", token)
    monkeypatch.setattr(module, "_rest_repo_slug", lambda: ("owner", "repo"))


def _route_http(module: ModuleType, monkeypatch: pytest.MonkeyPatch, routes: dict) -> list[str]:
    """Mock the HTTP boundary, dispatching on a substring of the URL.

    Returns the list of requested URLs so a test can assert on what was asked
    for. `routes` values are the parsed JSON body; a missing route is an
    explicit failure rather than a silent empty result.
    """
    seen: list[str] = []

    def _get(url: str, token: str, **_kw):
        seen.append(url)
        for fragment, payload in routes.items():
            if fragment in url:
                return payload, None
        raise AssertionError(f"unrouted GET {url}")

    monkeypatch.setattr(module, "_http_get", _get)
    return seen


def test_backend_prefers_gh_and_is_never_memoized(monkeypatch: pytest.MonkeyPatch) -> None:
    """Selection must be per call. A cached backend would let the first test (or
    the first poll) pin it for the whole process, making which backend runs
    depend on whether the machine happens to have `gh` — the #48 failure mode,
    with ambient PATH in place of ambient config.
    """
    pr_watch = _load_pr_watch()

    monkeypatch.setattr(pr_watch.shutil, "which", lambda _name: "/usr/bin/gh")
    assert pr_watch._resolve_backend() == ("gh", None)

    # Same process, same module object: PATH changes and the answer must change.
    monkeypatch.setattr(pr_watch.shutil, "which", lambda _name: None)
    monkeypatch.setenv("GH_TOKEN", "t0ken")
    assert pr_watch._resolve_backend() == ("rest", "t0ken")

    monkeypatch.setattr(pr_watch.shutil, "which", lambda _name: "/usr/bin/gh")
    assert pr_watch._resolve_backend() == ("gh", None)


def test_no_gh_and_no_token_is_actionable_not_a_traceback(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bug the fallback exists to fix: a missing `gh` reaching the operator
    as a raw FileNotFoundError out of subprocess.run."""
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch, token=None)

    with pytest.raises(RuntimeError) as excinfo:
        pr_watch.resolve_pr(None)
    message = str(excinfo.value)
    assert "not found on PATH" in message
    assert "GH_TOKEN" in message  # names the way out, not just the problem


def test_gh_preserves_command_io_and_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "REPO_ROOT", tmp_path)
    binary = tmp_path / "gh"
    binary.write_text('#!/bin/sh\npwd\n/bin/cat\nprintf " %s " "$1" >&2\nexit "$2"\n')
    binary.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    body = "message\nwith a trailing space \n"
    assert pr_watch._gh(["ok", "0"], stdin_text=body) == f"{tmp_path.resolve()}\n{body}"

    with pytest.raises(RuntimeError) as failed:
        pr_watch._gh(["failure detail", "7"], stdin_text="")
    assert str(failed.value) == "gh failure detail 7 failed (exit 7): failure detail"

    with pytest.raises(RuntimeError) as timed_out:
        pr_watch._gh(["ok", "0"], timeout=0, stdin_text="")
    assert str(timed_out.value) == "gh ok 0 timed out after 0s"
    assert isinstance(timed_out.value.__cause__, subprocess.TimeoutExpired)


@pytest.mark.parametrize("executable_absent", [True, False], ids=["missing", "non-executable"])
def test_gh_start_failure_after_backend_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    executable_absent: bool,
) -> None:
    pr_watch = _load_pr_watch()  # The backend probe has already selected gh.
    monkeypatch.setenv("PATH", str(tmp_path))
    if not executable_absent:
        (tmp_path / "gh").touch(mode=0o600)

    assert pr_watch.main([]) == 2
    error = capsys.readouterr().err
    assert error.startswith("error: gh pr view --json number could not run: ")
    assert os.strerror(errno.ENOENT if executable_absent else errno.EACCES) in error
    assert pr_watch._gh_api_pages("repos/x/y/statuses") == []
    assert pr_watch._gh_head_sha(5) == ""


def test_gh_translates_subprocess_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    pr_watch = _load_pr_watch()
    failure = subprocess.SubprocessError("child setup failed")

    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(RuntimeError) as failed:
        pr_watch._gh(["pr", "view"])
    assert str(failed.value) == "gh pr view could not run: child setup failed"
    assert failed.value.__cause__ is failure


def test_gh_present_still_takes_the_gh_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default backend is unchanged — REST must be unreachable with `gh` on PATH."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch.shutil, "which", lambda _name: "/usr/bin/gh")

    calls: list[list[str]] = []
    monkeypatch.setattr(pr_watch, "_gh_json", lambda args: (calls.append(args), {"number": 7})[1])

    def _no_http(*_a, **_k):
        raise AssertionError("REST must not be reached while `gh` is on PATH")

    monkeypatch.setattr(pr_watch, "_http_get", _no_http)

    assert pr_watch.resolve_pr(None) == 7
    assert calls == [["pr", "view", "--json", "number"]]


def test_rest_pr_view_assembles_the_same_shape_build_report_consumes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    _route_http(
        pr_watch,
        monkeypatch,
        {
            "commits/deadbee/status": {"total_count": 1, "statuses": [{"context": "legacy", "state": "success", "description": "", "created_at": "2026-07-25T11:00:00Z"}]},
            "pulls/9": {
                "number": 9,
                "title": "a title",
                "html_url": "https://github.com/owner/repo/pull/9",
                "state": "open",
                "draft": False,
                "comments": 1,
                "review_comments": 1,
                "base": {"ref": "main"},
                "mergeable_state": "clean",
                "head": {"sha": "deadbee"},
                "node_id": "PR_node",
            },
        },
    )
    # Keyed on `key`, deliberately: both check surfaces now go through this one
    # function, so a mock that ignores `key` would serve check-runs for the
    # statuses read too — hiding which surface each row actually came from.
    def _get_all_wrapped(url, token, key, **_kw):
        if key == "check_runs":
            return [
                {"name": "Test", "status": "completed", "conclusion": "success", "output": {"title": ""}, "started_at": "2026-07-25T11:00:00Z"}
            ]
        if key == "statuses":
            return [
                {"context": "legacy", "state": "success", "description": "", "created_at": "2026-07-25T11:00:00Z"}
            ]
        raise AssertionError(f"unexpected wrapped-list key {key!r}")

    monkeypatch.setattr(pr_watch, "_http_get_all_wrapped", _get_all_wrapped)

    def _get_all(url, token, **_kw):
        if "pulls/9/reviews" in url:
            return [{"user": {"login": "coderabbitai"}, "body": "looks fine", "commit_id": "deadbee"}]
        if "issues/9/comments" in url:
            return [{"id": 1, "user": {"login": "human"}, "body": "a comment"}]
        if "pulls/9/comments" in url:
            return [{"id": 2, "user": {"login": "human"}, "body": "inline", "path": "a.py", "line": 3}]
        raise AssertionError(f"unrouted GET-all {url}")

    monkeypatch.setattr(pr_watch, "_http_get_all", _get_all)

    view, inline, _ = pr_watch.fetch_pr_view(9)

    assert view["number"] == 9
    assert view["headRefOid"] == "deadbee"
    assert view["isDraft"] is False
    assert view["baseRefName"] == "main"
    assert [c["body"] for c in view["comments"]] == ["a comment"]
    assert [r["body"] for r in view["reviews"]] == ["looks fine"]
    assert [c["body"] for c in inline] == ["inline"]
    # The rollup carries both check surfaces, in the shape summarize_checks reads.
    assert pr_watch.summarize_checks(view["statusCheckRollup"])["all_green"] is True
    # REST spells the author `user`; `_author` must still resolve it.
    assert pr_watch._author(view["comments"][0]) == "human"


def test_rest_check_rows_carry_the_fields_both_guards_read() -> None:
    """`description` and `startedAt` are the whole reason this shaping exists —
    the GraphQL rollup `gh pr view` returns has neither."""
    pr_watch = _load_pr_watch()

    rows = pr_watch._rest_check_rows(
        [
            {
                "name": "CodeRabbit",
                "status": "completed",
                "conclusion": "success",
                "output": {"title": "Review rate limited"},
                "started_at": "2026-07-25T11:50:00Z",
            }
        ],
        [
            {
                "context": "legacy/ci",
                "state": "pending",
                "description": "queued",
                "created_at": "2026-07-25T11:55:00Z",
            }
        ],
    )

    assert rows[0] == {
        "name": "CodeRabbit",
        "state": "SUCCESS",
        "bucket": "pass",
        "description": "Review rate limited",
        "startedAt": "2026-07-25T11:50:00Z",
        # No `app` on the input run, so no identity to carry — untrusted, which is
        # the fail-closed direction (#95).
        "identity": "",
    }
    # A StatusContext gets NO timestamp, matching what the `gh` path effectively
    # provides (gh reports the zero time, which `_age_minutes` rejects). Passing
    # REST's real `created_at` through here inverted #19's guard: a bot queued
    # longer than the grace window got zero grace instead of a full one, and it
    # could never recover, because `bot_pending_since` is persisted only when the
    # engine's own clock is used. Parity with `gh` is the contract.
    assert rows[1]["startedAt"] == ""
    assert rows[1]["bucket"] == "pending"


def test_rest_outage_guard_fires_on_a_check_description() -> None:
    """#23 end to end on REST rows: the rate limit appears ONLY as the check
    description, on an otherwise-SUCCESS check."""
    pr_watch = _load_pr_watch()

    rows = pr_watch._rest_check_rows(
        [
            {
                "name": "CodeRabbit",
                "status": "completed",
                "conclusion": "success",
                "output": {"title": "Review rate limited"},
                "started_at": "2026-07-25T11:50:00Z",
            }
        ],
        [],
    )
    result = pr_watch.summarize_review_bots(rows, [], now=NOW)

    assert [u["reason"] for u in result["unavailable"]] == ["review rate limited"]
    assert result["unavailable"][0]["surface"] == "check"


def test_rest_pending_guard_fires_and_uses_the_checks_own_clock() -> None:
    """#19 on REST rows: an in-progress run is pending, and its `started_at`
    feeds the grace window."""
    pr_watch = _load_pr_watch()

    rows = pr_watch._rest_check_rows(
        [
            {
                "name": "CodeRabbit",
                "status": "in_progress",
                "conclusion": None,
                "output": {"title": ""},
                "started_at": _minutes_ago(5),
            }
        ],
        [],
    )
    assert rows[0]["bucket"] == "pending"
    assert rows[0]["state"] == "IN_PROGRESS"

    result = pr_watch.summarize_review_bots(rows, [], now=NOW)
    assert [p["bot"] for p in result["pending"]] == ["coderabbit"]
    assert result["pending"][0]["age_source"] == "check"
    assert result["pending"][0]["age_minutes"] == 5.0
    # Inside the grace window, a pending bot blocks the MERGE gate.
    assert result["blockers"] != []


def test_rest_bucket_is_fail_closed_for_an_unrecognized_conclusion() -> None:
    """`_check_is_pending` trusts `bucket` when present, so a wrong bucket here
    is the one direction that could wave a bot through. An unknown conclusion
    must read as pending (hold the gate), never as pass.
    """
    pr_watch = _load_pr_watch()

    rows = pr_watch._rest_check_rows(
        [{"name": "CodeRabbit", "status": "completed", "conclusion": "some_new_github_state", "output": {}, "started_at": ""}],
        [{"context": "CodeRabbit", "state": "brand_new", "description": "", "created_at": ""}],
    )
    assert [r["bucket"] for r in rows] == ["pending", "pending"]
    assert all(pr_watch._check_is_pending(r) for r in rows)


def test_rest_check_pagination_is_followed_then_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Checks API defaults to per_page=30. cs-toolkit shipped a false green
    from a single unpaginated GET against 48 real check runs: the truncated
    checks read as absent rather than unread. Follow `Link`, and bound it so a
    malformed header cannot spin the loop forever.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)

    pages = {
        "page=1": ({"total_count": 3, "check_runs": [{"name": "one"}]}, '<https://api.github.com/x?page=2>; rel="next"'),
        "page=2": ({"total_count": 3, "check_runs": [{"name": "two"}]}, None),
    }

    def _get(url: str, token: str, **_kw):
        for fragment, payload in pages.items():
            if fragment in url:
                return payload
        return ({"total_count": 3, "check_runs": [{"name": "first"}]}, '<https://api.github.com/x?page=1>; rel="next"')

    monkeypatch.setattr(pr_watch, "_http_get", _get)
    got = pr_watch._http_get_all_wrapped("https://api.github.com/x", "t", "check_runs")
    assert [r["name"] for r in got] == ["first", "one", "two"]

    # A cyclic Link header must stop, not spin.
    monkeypatch.setattr(
        pr_watch,
        "_http_get",
        lambda url, token, **_kw: ({"total_count": 4, "check_runs": [{"name": "loop"}]}, '<https://api.github.com/same>; rel="next"'),
    )
    bounded = pr_watch._http_get_all_wrapped("https://api.github.com/same", "t", "check_runs", max_pages=4)
    assert len(bounded) == 4


def test_next_link_ignores_other_rels() -> None:
    pr_watch = _load_pr_watch()
    header = '<https://api.github.com/a?page=3>; rel="prev", <https://api.github.com/a?page=5>; rel="next", <https://api.github.com/a?page=9>; rel="last"'
    assert pr_watch._next_link(header) == "https://api.github.com/a?page=5"
    assert pr_watch._next_link(None) is None
    assert pr_watch._next_link('<https://x>; rel="last"') is None


def test_fetch_check_details_on_rest_never_raises_and_says_so_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Same never-raises contract as the `gh` path, and the same audible
    degrade: a silent `[]` would disable both guards without a trace."""
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)

    def _boom(*_a, **_k):
        raise RuntimeError("GitHub API GET … failed (403 Forbidden)")

    monkeypatch.setattr(pr_watch, "_http_get", _boom)

    assert pr_watch.fetch_check_details(1) == ([], "unavailable")
    err = capsys.readouterr().err
    assert "403" in err
    assert "will not be detected" in err

    assert pr_watch.fetch_check_details(1) == ([], "unavailable")
    assert capsys.readouterr().err == ""  # once per process, not per poll

    # And with no backend at all it still degrades rather than raising.
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert pr_watch.fetch_check_details(1) == ([], "unavailable")


def test_the_rest_identity_read_uses_the_bare_array_reader_for_plural_statuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The #95 identity read must survive the shape of the endpoint it calls.

    Two endpoints one character apart, with different shapes:

      ``commits/{sha}/status``   -> ``{"state": …, "statuses": [...]}``  wrapped
      ``commits/{sha}/statuses`` -> ``[ … ]``                            bare array

    Reading the plural one with `_http_get_all_wrapped` raises ("returned list,
    expected a JSON object"), which `fetch_check_details`'s own handler degrades to
    ``([], "unavailable")`` — **discarding every row**, not just the identities.
    That switches #19's and #23's guards off in precisely the case they exist
    for, an outage-marked row, and `record_review` names that state as the silent
    bypass: no rows means no blockers means no refusal.

    Driven through the real `_http_get` boundary on purpose. The sibling test
    below mocks `_http_get_all_wrapped` itself, so it exercises the reader's
    caller and can never see a shape mismatch — which is why this defect reached
    review with 500+ new test lines already in the diff.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    # Fragments chosen not to overlap: "/status?" cannot match "/statuses?...",
    # because the plural has an "e" where the singular has "?".
    seen = _route_http(
        pr_watch,
        monkeypatch,
        {
            "check-runs": {
                "total_count": 1,
                "check_runs": [
                    {
                        "name": "toolkit",
                        "status": "completed",
                        "conclusion": "success",
                        "app": {"slug": "github-actions"},
                    }
                ],
            },
            # The #23 shape: the outage announced only as a status description.
            "/status?": {
                "total_count": 1,
                "state": "success",
                "statuses": [
                    {
                        "context": "CodeRabbit",
                        "state": "success",
                        "description": "Review rate limited",
                    }
                ],
            },
            # The plural endpoint — a BARE ARRAY, and the only source of `creator`.
            "/statuses?": [
                {
                    "context": "CodeRabbit",
                    "state": "success",
                    "description": "Review rate limited",
                    "created_at": "2026-08-10T12:15:00Z",
                    "id": 51945692384,
                    "creator": {"login": "coderabbitai[bot]", "type": "Bot"},
                }
            ],
            "pulls/5": {"head": {"sha": "abc123"}},
        },
    )

    details = pr_watch.fetch_check_details(5, bots=("coderabbit",))

    # The rows survive at all — this is what the wrong reader destroyed.
    assert details.signal == "ok"
    assert [row["name"] for row in details.rows] == ["toolkit", "CodeRabbit"]
    assert any("/statuses?per_page=100" in url for url in seen), seen

    # …and the genuine outage resolves to the real reviewer, so it still cancels.
    bots = pr_watch.summarize_review_bots(
        details.rows, [], now=NOW, bots=("coderabbit",), signal=details.signal
    )
    outage = [e for e in bots["unavailable"] if e["surface"] == "check"]
    assert outage[0]["identity"] == "coderabbitai[bot]"
    assert outage[0]["trusted"] is True


def test_fetch_check_details_on_rest_returns_rows_with_a_real_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    _route_http(
        pr_watch,
        monkeypatch,
        {
            # ORDER MATTERS: `_route_http` returns the first fragment that is a
            # substring of the URL, and "commits/abc123/status" is a substring of
            # ".../statuses?per_page=100" too. The plural route must come first or
            # it never wins. This row's check carries an outage marker, so the #95
            # identity read fires and really does request the plural endpoint —
            # which needs its own BARE ARRAY body.
            "commits/abc123/statuses": [],
            "commits/abc123/status": {"total_count": 0, "statuses": []},
            "pulls/5": {"head": {"sha": "abc123"}},
        },
    )
    monkeypatch.setattr(
        pr_watch,
        "_http_get_all_wrapped",
        lambda url, token, key, **kw: [
            {"name": "CodeRabbit", "status": "completed", "conclusion": "success", "output": {"title": "Review limit reached"}, "started_at": "2026-07-25T11:50:00Z"}
        ],
    )

    details = pr_watch.fetch_check_details(5)
    assert details.signal == "ok"
    assert details.rows[0]["description"] == "Review limit reached"
    # per_page=100 on the checks fetch is not decoration — see the pagination test.
    assert pr_watch.summarize_review_bots(details.rows, [], now=NOW)["unavailable"] != []


# The #95 shape both REST-fold tests below use: a reviewer's outage announced
# only as a status description, whose creator only the PLURAL statuses endpoint
# carries — so the identity read must fire, and must target the threaded sha.
_FOLD_CHECK_RUN = {
    "name": "toolkit",
    "status": "completed",
    "conclusion": "success",
    "app": {"slug": "github-actions"},
}
_FOLD_STATUS = {
    "context": "CodeRabbit",
    "state": "success",
    "description": "Review rate limited",
}
_FOLD_CREATORS = [
    {
        **_FOLD_STATUS,
        "created_at": "2026-08-10T12:15:00Z",
        "id": 51945692384,
        "creator": {"login": "coderabbitai[bot]", "type": "Bot"},
    }
]


def test_a_rest_poll_reads_each_check_surface_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """#663: `rest_pr_view` and `fetch_check_details` each read `pulls/{n}`,
    `check-runs` and `status` in one poll. `main` now threads the first reads into
    the second call, so each surface is read once.

    Through `main` and the real fetch functions, with only the HTTP layer mocked:
    dropping the `rest_reads=` argument at the call site, or ignoring it inside
    `fetch_check_details`, reads every surface twice and fails the counts. The
    outage assertion pins that the threaded reads, and the identity read for their
    sha, still reach the report.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path / "watch-state")
    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 9)
    object_reads = _route_http(
        pr_watch,
        monkeypatch,
        {
            "pulls/9": {
                "number": 9,
                "state": "open",
                "draft": False,
                "comments": 0,
                "review_comments": 0,
                "head": {"sha": "deadbee"},
            }
        },
    )
    wrapped_reads: list[str] = []

    def _get_all_wrapped(url, token, key, **_kw):
        wrapped_reads.append(key)
        return {"check_runs": [_FOLD_CHECK_RUN], "statuses": [_FOLD_STATUS]}[key]

    monkeypatch.setattr(pr_watch, "_http_get_all_wrapped", _get_all_wrapped)
    list_reads: list[str] = []

    def _get_all(url, token, **_kw):
        list_reads.append(url)
        return _FOLD_CREATORS if "commits/deadbee/statuses" in url else []

    monkeypatch.setattr(pr_watch, "_http_get_all", _get_all)

    assert pr_watch.main(["9", "--json", "--no-persist"]) == 0
    report = json.loads(capsys.readouterr().out)

    assert len(object_reads) == 1, object_reads
    assert sorted(wrapped_reads) == ["check_runs", "statuses"]
    assert [u for u in list_reads if "/statuses?" in u] == [
        "https://api.github.com/repos/owner/repo/commits/deadbee/statuses?per_page=100"
    ]
    outage = [e for e in report["review_bots"]["unavailable"] if e["surface"] == "check"]
    assert outage[0]["identity"] == "coderabbitai[bot]"
    assert outage[0]["trusted"] is True


def test_rest_check_details_shape_rows_from_the_reads_they_are_handed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Given `rest_reads`, the REST branch reads nothing but the identity
    endpoint, and reads that for `rest_reads.sha`. `_route_http` raises
    AssertionError for any other GET, which `fetch_check_details` does not catch,
    so a second `pulls/5`, `check-runs` or `status` read fails this test rather
    than degrading."""
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    seen = _route_http(pr_watch, monkeypatch, {"commits/abc123/statuses": _FOLD_CREATORS})

    details = pr_watch.fetch_check_details(
        5,
        bots=("coderabbit",),
        head_sha="ignored-on-rest",
        rest_reads=pr_watch.RestCheckReads("abc123", [_FOLD_CHECK_RUN], [_FOLD_STATUS]),
    )

    assert seen == [
        "https://api.github.com/repos/owner/repo/commits/abc123/statuses?per_page=100"
    ]
    assert details.signal == "ok"
    assert [(row["name"], row["identity"]) for row in details.rows] == [
        ("toolkit", "github-actions"),
        ("CodeRabbit", "coderabbitai[bot]"),
    ]


def test_the_gh_branch_ignores_rest_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """A backend that changes between `fetch_pr_view` and `fetch_check_details`
    must not make the `gh` branch shape rows from REST reads: its rows come from
    `gh pr checks`, as they did before #663."""
    pr_watch = _load_pr_watch()

    class _Result:
        stdout = '[{"name":"tests","state":"SUCCESS","bucket":"pass"}]'
        stderr = ""
        returncode = 0

    monkeypatch.setattr(pr_watch.subprocess, "run", lambda *a, **k: _Result())

    details = pr_watch.fetch_check_details(
        5,
        bots=("coderabbit",),
        rest_reads=pr_watch.RestCheckReads("abc123", [_FOLD_CHECK_RUN], [_FOLD_STATUS]),
    )

    assert details == (
        [{"name": "tests", "state": "SUCCESS", "bucket": "pass", "identity": ""}],
        "ok",
    )


# --- round 2: what CodeRabbit's review of #91 found -------------------------


def test_rest_view_raises_the_changes_requested_merge_blocker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Major finding on #91, pinned. `build_report` blocks on
    `reviewDecision == CHANGES_REQUESTED`; the first cut of the REST view hard-coded
    that field to None, so an explicit "request changes" produced NO blocker on
    REST while blocking on `gh` — a fail-open in the merge gate.

    Deliberately routed through `fetch_pr_view` rather than a hand-built view.
    An earlier version of this test called `_rest_review_decision` directly and
    assembled the view itself — so reverting the WIRING left it green, and it
    pinned nothing about the defect it is named for. Mutation testing caught
    that; the fetch is what makes it load-bearing.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    monkeypatch.setattr(
        pr_watch,
        "_http_get",
        lambda url, token, **_kw: (
            {
                "number": 1,
                "state": "open",
                "draft": False,
                "comments": 0,
                "review_comments": 0,
                "head": {"sha": "h"},
                "statuses": [],
            },
            None,
        ),
    )
    monkeypatch.setattr(
        pr_watch,
        "_http_get_all",
        lambda url, token, **_kw: (
            [{"user": {"login": "rev"}, "state": "CHANGES_REQUESTED"}]
            if "reviews" in url
            else []
        ),
    )
    monkeypatch.setattr(
        pr_watch,
        "_http_get_all_wrapped",
        lambda url, token, key, **_kw: [
            {"name": "ci", "status": "completed", "conclusion": "success", "output": {}, "started_at": ""}
        ],
    )

    view, inline, _ = pr_watch.fetch_pr_view(1)
    assert view["reviewDecision"] == "CHANGES_REQUESTED"

    report = pr_watch.build_report(
        view, inline, set(), check_details=pr_watch.CheckDetails([], "skipped")
    )
    assert "review decision is CHANGES_REQUESTED" in report["merge_blockers"]
    assert report["mergeable"] is False


def test_rest_review_decision_counts_only_each_reviewers_latest_verdict() -> None:
    """A CHANGES_REQUESTED the same reviewer later replaced with an APPROVED must
    stop blocking — otherwise the gate wedges on a resolved review. And a later
    COMMENTED carries no verdict, so it must not displace a standing one.
    """
    pr_watch = _load_pr_watch()
    decision = pr_watch._rest_review_decision

    assert decision([
        {"user": {"login": "a"}, "state": "CHANGES_REQUESTED"},
        {"user": {"login": "a"}, "state": "APPROVED"},
    ]) == "APPROVED"

    # A different reviewer's block still stands.
    assert decision([
        {"user": {"login": "a"}, "state": "CHANGES_REQUESTED"},
        {"user": {"login": "b"}, "state": "APPROVED"},
    ]) == "CHANGES_REQUESTED"

    # COMMENTED / PENDING carry no verdict and cannot clear one.
    assert decision([
        {"user": {"login": "a"}, "state": "CHANGES_REQUESTED"},
        {"user": {"login": "a"}, "state": "COMMENTED"},
    ]) == "CHANGES_REQUESTED"

    assert decision([]) is None
    assert decision([{"user": {"login": "a"}, "state": "COMMENTED"}]) is None
    assert decision(["not a dict"]) is None


def test_rest_view_names_a_merged_pr_merged(monkeypatch: pytest.MonkeyPatch) -> None:
    """REST says `state: closed` + `merged: true` where GraphQL says MERGED. The
    blocker fires either way; this is about it naming the real reason.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    monkeypatch.setattr(
        pr_watch,
        "_http_get",
        lambda url, token, **_kw: (
            {
                "number": 1,
                "state": "closed",
                "merged": True,
                "draft": False,
                "comments": 0,
                "review_comments": 0,
                "head": {"sha": "s"},
                "statuses": [],
            },
            None,
        ),
    )
    monkeypatch.setattr(pr_watch, "_http_get_all", lambda url, token, **_kw: [])
    monkeypatch.setattr(pr_watch, "_http_get_all_wrapped", lambda url, token, key, **_kw: [])

    view, _, _ = pr_watch.fetch_pr_view(1)
    assert view["state"] == "MERGED"

    report = pr_watch.build_report(
        view, [], set(), check_details=pr_watch.CheckDetails([], "skipped")
    )
    assert "PR state is MERGED" in report["merge_blockers"]


def test_pagination_ceiling_says_the_result_is_truncated(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Stopping at the ceiling returns a partial list byte-identical to a
    complete one — the same "truncated reads as absent, not unread" direction
    the bound exists to prevent. It must be audible.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch,
        "_http_get",
        lambda url, token, **_kw: ([{"id": 1}], '<https://api.github.com/next>; rel="next"'),
    )

    pr_watch._http_get_all("https://api.github.com/a", "t", max_pages=2)
    err = capsys.readouterr().err
    assert "TRUNCATED" in err
    assert "2-page ceiling" in err

    # Once per URL, not once per page.
    pr_watch._http_get_all("https://api.github.com/a", "t", max_pages=2)
    assert capsys.readouterr().err == ""

    # A read that ends because the DATA ended says nothing.
    monkeypatch.setattr(pr_watch, "_http_get", lambda url, token, **_kw: ([{"id": 1}], None))
    pr_watch._http_get_all("https://api.github.com/b", "t", max_pages=2)
    assert capsys.readouterr().err == ""


def test_the_token_only_ever_goes_to_the_github_api() -> None:
    """`_http_get_all` follows a `Link` URL that comes from the RESPONSE, so
    every page after the first is a server-supplied destination for a request
    carrying a bearer token.
    """
    pr_watch = _load_pr_watch()

    assert pr_watch._check_api_url("https://api.github.com/repos/o/r/pulls/1").endswith("/pulls/1")
    for hostile in (
        "http://api.github.com/repos/o/r",           # downgraded to plaintext
        "https://evil.example.com/repos/o/r",        # another host
        "https://api.github.com.evil.example.com/x",  # suffix trick
        "file:///etc/passwd",
    ):
        with pytest.raises(RuntimeError, match="refusing to send a GitHub token"):
            pr_watch._check_api_url(hostile)


def _fake_urlopen(monkeypatch: pytest.MonkeyPatch, module: ModuleType, pages: dict) -> list[str]:
    """Mock the socket, not the transport.

    Patching `_http_get` would put the mock ABOVE `_check_api_url`, so a test
    could only ever verify its own scaffolding. Everything from the guard
    downwards has to be real code for these assertions to mean anything.

    Deliberately does NOT call `_check_api_url` itself. `_http_get` calls it
    before building the Request, so the production call site is what these tests
    exercise; a mock that re-ran the guard would be satisfied by its own
    scaffolding, which is the defect that let the host guard go untested on #91.

    Patches the engine's own opener (`pr_watch._opener`), not
    `urllib.request.urlopen`. That is per-module rather than process-global — the
    same reason `_pin_engine_backend` swaps a per-module stand-in for `shutil` —
    so it cannot leak into another test even in principle. It also keeps the real
    `_ApiOnlyRedirectHandler` out of the way; that handler has its own test.
    """
    attempted: list[str] = []

    class _Resp:
        def __init__(self, body: bytes, link: str | None) -> None:
            self._body = body
            self.headers = {"Link": link} if link else {}

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    def _urlopen(req, timeout=None):
        url = req.full_url
        attempted.append(url)
        for fragment, (body, link) in pages.items():
            if fragment in url:
                return _Resp(json.dumps(body).encode(), link)
        return _Resp(b"[]", None)

    class _Opener:
        @staticmethod
        def open(req, timeout=None):
            return _urlopen(req, timeout=timeout)

    monkeypatch.setattr(module, "_opener", _Opener)
    return attempted


def test_the_host_guard_is_actually_wired_into_the_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A `Link` header pointing off-host must abort the read, and the abort must
    come from production code.

    The first version of this test replaced `_http_get` — the function that
    CONTAINS the guard — with a mock that called `_check_api_url` itself, so
    `pytest.raises` was satisfied by the scaffolding. Deleting the guard call
    from `_http_get` left it green. Mutation testing caught that; this version
    mocks `urlopen`, below the guard, so the call site is load-bearing.
    """
    pr_watch = _load_pr_watch()
    attempted = _fake_urlopen(
        monkeypatch,
        pr_watch,
        {
            "api.github.com/first": ([{"id": 1}], '<https://evil.example.com/steal>; rel="next"'),
        },
    )

    with pytest.raises(RuntimeError, match="refusing to send a GitHub token"):
        pr_watch._http_get_all("https://api.github.com/first", "t0ken")

    # The decisive assertion: the off-host URL was never requested at all.
    assert any("api.github.com/first" in u for u in attempted)
    assert not any("evil.example.com" in u for u in attempted)


def test_the_token_header_is_attached_only_after_the_url_is_approved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ordering matters, not just the outcome: the guard must run before the
    request carrying Authorization is built."""
    pr_watch = _load_pr_watch()
    built: list[dict] = []
    real_request = pr_watch.urllib.request.Request

    def _request(url, **kw):
        built.append({"url": url, "headers": kw.get("headers") or {}})
        return real_request(url, **kw)

    monkeypatch.setattr(pr_watch.urllib.request, "Request", _request)
    _fake_urlopen(monkeypatch, pr_watch, {})

    with pytest.raises(RuntimeError, match="refusing to send a GitHub token"):
        pr_watch._http_get("https://evil.example.com/x", "t0ken")
    assert built == []  # no Request object was ever constructed for that host


def test_fetch_check_details_survives_a_non_object_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It is called OUTSIDE `main`'s try, so anything escaping crashes the poll
    instead of degrading.

    Two layers, and from HERE they are indistinguishable — both produce
    `([], "unavailable")`. An earlier version of this docstring claimed they were
    "tested separately because they fail differently", which was backwards, and
    claimed the risk was an untested except tuple, which was also backwards:
    mutation testing showed the tuple IS pinned and the `_rest_object` call site
    is the one of five that nothing kills, because the tuple absorbs exactly what
    the guard was added to prevent.

    So this test pins the OBSERVABLE contract — never raises, always degrades —
    and `test_the_guard_not_the_tuple_reports_a_malformed_body` pins which layer
    produced it, by reading the warning text only the guard can produce.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)

    # Layer 1 — malformed bodies.
    for body in (None, [], "a string"):
        monkeypatch.setattr(pr_watch, "_http_get", lambda url, token, _b=body, **_kw: (_b, None))
        assert pr_watch.fetch_check_details(1) == ([], "unavailable")

    # Layer 2 — the except tuple itself.
    monkeypatch.setattr(
        pr_watch, "_http_get", lambda url, token, **_kw: ({"head": {"sha": "s"}}, None)
    )
    for error in (AttributeError("no .get on None"), TypeError("not subscriptable")):
        def _raise(*_a, _e=error, **_k):
            raise _e

        monkeypatch.setattr(pr_watch, "_rest_fetch_checks", _raise)
        assert pr_watch.fetch_check_details(1) == ([], "unavailable")


def test_rest_resolve_pr_rejects_a_non_list_body(monkeypatch: pytest.MonkeyPatch) -> None:
    """`data[0]` on a dict body is a TypeError, which `main`'s handler does not
    catch — so it would escape as a traceback rather than `error: …`."""
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    monkeypatch.setattr(pr_watch, "_git_out", lambda args, what: "dev/x")
    monkeypatch.setattr(
        pr_watch, "_http_get", lambda url, token, **_kw: ({"message": "Not Found"}, None)
    )

    with pytest.raises(RuntimeError, match="no open PR found"):
        pr_watch.resolve_pr(None)


def test_rest_pr_view_makes_one_git_call_for_six_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    """The slug is threaded, not re-derived per URL — and not cached at module
    scope either, which would go stale across repositories."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch.shutil, "which", lambda _n: None)
    monkeypatch.setenv("GH_TOKEN", "t0ken")

    slug_calls = []

    def _slug():
        slug_calls.append(1)
        return ("owner", "repo")

    monkeypatch.setattr(pr_watch, "_rest_repo_slug", _slug)
    built_urls: list[str] = []
    real_api = pr_watch._rest_api
    monkeypatch.setattr(
        pr_watch, "_rest_api", lambda path, slug=None: built_urls.append(real_api(path, slug)) or built_urls[-1]
    )
    monkeypatch.setattr(
        pr_watch,
        "_http_get",
        lambda url, token, **_kw: (
            {
                "number": 1,
                "draft": False,
                "comments": 0,
                "review_comments": 0,
                "head": {"sha": "s"},
                "statuses": [],
            },
            None,
        ),
    )
    monkeypatch.setattr(pr_watch, "_http_get_all", lambda url, token, **_kw: [])
    monkeypatch.setattr(pr_watch, "_http_get_all_wrapped", lambda url, token, key, **_kw: [])

    pr_watch.fetch_pr_view(1)
    assert len(slug_calls) == 1
    # Count the URLs too — the name says "six" and nothing checked it, so adding
    # or dropping a read was invisible.
    assert len(built_urls) == 6, built_urls

    # A second call re-derives it: no process-lifetime state to go stale.
    pr_watch.fetch_pr_view(1)
    assert len(slug_calls) == 2


# --- round 2: what the two-lens panel found ---------------------------------


def test_coverage_reads_rests_review_spellings() -> None:
    """The adversarial lens's HIGH. `bot_review_coverage` read only GraphQL's
    `commit.oid` / `submittedAt`; REST spells them `commit_id` (a bare string)
    and `submitted_at`. Every REST review was skipped, so `coverage` was always
    empty — the #22/#25 "last review was of <sha>, not the current head" warning
    could never render on this backend and `bots_behind_head` was never written
    to a receipt. Dead code, on the guard the merge gate leans on hardest.
    """
    pr_watch = _load_pr_watch()

    rest_reviews = [
        {
            "user": {"login": "coderabbitai"},
            "state": "COMMENTED",
            "commit_id": "0ldc0mm1t",
            "submitted_at": "2026-07-25T10:00:00Z",
            "body": "<!-- walkthrough_start --> review summary",
        }
    ]
    coverage = pr_watch.bot_review_coverage(rest_reviews, "newhead")
    assert [(e["bot"], e["sha"], e["covers_head"]) for e in coverage] == [
        ("coderabbit", "0ldc0mm1t", False)
    ]

    # And it must reach the render, which is where a human sees it.
    report = pr_watch.build_report(
        _green_view(headRefOid="newhead", reviews=rest_reviews),
        [],
        set(),
        check_details=pr_watch.CheckDetails([], "skipped"),
    )
    assert "not the current head" in pr_watch.render(report)


def test_coverage_still_prefers_the_graphql_spelling_when_both_are_present() -> None:
    """Accepting REST's names must not let them shadow gh's — a payload carrying
    both must resolve the same as it did before this transport existed."""
    pr_watch = _load_pr_watch()

    both = [
        {
            "user": {"login": "coderabbitai"},
            "commit": {"oid": "graphqlsha"},
            "commit_id": "restsha",
            "submittedAt": "2026-07-25T10:00:00Z",
            "submitted_at": "2026-07-01T10:00:00Z",
        }
    ]
    entry = pr_watch.bot_review_coverage(both, "graphqlsha")[0]
    assert entry["sha"] == "graphqlsha"
    assert entry["submitted_at"] == "2026-07-25T10:00:00Z"
    assert entry["covers_head"] is True


def test_the_status_surface_is_paginated_like_check_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both lenses found this independently. The combined-status read was a
    single unpaginated GET that discarded the `Link` header — on the
    StatusContext surface #23 is actually about, in the same function whose
    sibling read carries the docstring about a false green from exactly this.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)

    pages = {
        "check-runs": ({"total_count": 0, "check_runs": []}, None),
        "status?per_page=100&page=2": (
            {"total_count": 2, "statuses": [{"context": "late", "state": "pending", "description": "", "created_at": ""}]},
            None,
        ),
        "status?per_page=100": (
            {"total_count": 2, "statuses": [{"context": "early", "state": "success", "description": "", "created_at": ""}]},
            '<https://api.github.com/repos/owner/repo/commits/s/status?per_page=100&page=2>; rel="next"',
        ),
    }
    _fake_urlopen(monkeypatch, pr_watch, pages)

    _, statuses = pr_watch._rest_fetch_checks("s", token="t0ken")
    names = [s["context"] for s in statuses]
    assert names == ["early", "late"], "page 2 of the status surface was dropped"

    # And the dropped one was blocking, so truncating it is a false green.
    rows = pr_watch._rest_check_rows([], statuses)
    assert pr_watch.summarize_checks(rows)["all_green"] is False


def test_the_checks_fetch_asks_for_a_full_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """`per_page=100` was asserted by a comment and by
    `_http_get_all_wrapped`'s docstring, and checked by nothing — dropping it
    survived every test. At the API default of 30 this is the truncation the
    pagination bound exists to make survivable, on every poll.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    attempted = _fake_urlopen(
        monkeypatch, pr_watch, {
            "check-runs": ({"total_count": 0, "check_runs": []}, None),
            "status": ({"total_count": 0, "statuses": []}, None),
        },
    )

    pr_watch._rest_fetch_checks("sha1", token="t0ken")
    checks_urls = [u for u in attempted if "check-runs" in u or "/status" in u]
    assert checks_urls, "no check URL was requested"
    for url in checks_urls:
        assert "per_page=100" in url, f"{url} would truncate at the API default of 30"


def test_truncation_is_reported_in_the_json_and_the_render(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The adversarial lens: truncation warned on stderr only, so a partial read
    reached `dev_session.sh merge` as `converged: true` with no trace.
    Note what this does NOT claim: `dev_session.sh merge` reads only
    `mergeable`/`pr`/`base`/`head`, so nothing in the repo consumes this key. It is
    in the JSON for a caller that wants it and printed by `render` for a human;
    the earlier name of this test asserted a merge-gate consumer that does not
    exist.

    REST list endpoints return oldest-first, so the ceiling drops the NEWEST
    comments, which is where fresh findings are.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch,
        "_http_get",
        lambda url, token, **_kw: ([{"id": 1}], '<https://api.github.com/n>; rel="next"'),
    )

    pr_watch._http_get_all("https://api.github.com/issues/9/comments", "t", max_pages=2)
    capsys.readouterr()

    report = pr_watch.build_report(
        _green_view(), [], set(), check_details=pr_watch.CheckDetails([], "skipped")
    )
    assert report["truncated_reads"] == ["https://api.github.com/issues/9/comments"]

    # Reported, never gating — an environment problem must not become a wedge.
    assert report["converged"] is True


def test_two_reads_of_one_url_are_both_recorded(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`main` no longer reads a check URL twice in one poll (#663), but
    `fetch_check_details` called without `rest_reads` still repeats
    `rest_pr_view`'s check reads. The stderr line is deduped so a watch loop is not
    a wall of warnings; the recorded LIST must not be, or the second truncation
    vanishes."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch,
        "_http_get",
        lambda url, token, **_kw: ([{"id": 1}], '<https://api.github.com/n>; rel="next"'),
    )

    for _ in range(2):
        pr_watch._http_get_all("https://api.github.com/same", "t", max_pages=1)

    assert pr_watch._truncated_reads == [
        "https://api.github.com/same",
        "https://api.github.com/same",
    ]
    assert capsys.readouterr().err.count("TRUNCATED") == 1


def test_a_dismissal_clears_a_standing_block() -> None:
    """REST rewrites a dismissed review's `state` to DISMISSED, so it is that
    reviewer's latest verdict. Removing DISMISSED from the accepted set survived
    every test, and no test mentioned it — while the docstring simultaneously
    claimed REST does not expose dismissals at all.
    """
    pr_watch = _load_pr_watch()
    decision = pr_watch._rest_review_decision

    assert decision([{"user": {"login": "a"}, "state": "CHANGES_REQUESTED"}]) == "CHANGES_REQUESTED"
    assert decision([
        {"user": {"login": "a"}, "state": "CHANGES_REQUESTED"},
        {"user": {"login": "a"}, "state": "DISMISSED"},
    ]) is None
    assert decision([
        {"user": {"login": "a"}, "state": "CHANGES_REQUESTED"},
        {"user": {"login": "a"}, "state": "DISMISSED"},
        {"user": {"login": "b"}, "state": "APPROVED"},
    ]) == "APPROVED"


def test_review_decision_survives_a_non_dict_user() -> None:
    """`(review.get("user") or {})` passes a STRING through and then raises
    AttributeError on `.get`, which `main` does not catch — a traceback on an
    ordinary poll. `user: null` is real: GitHub returns it for deleted accounts.
    """
    pr_watch = _load_pr_watch()
    assert pr_watch._rest_review_decision([{"user": "a-string", "state": "APPROVED"}]) == "APPROVED"
    assert pr_watch._rest_review_decision([{"user": None, "state": "APPROVED"}]) == "APPROVED"


def test_every_rest_entry_point_degrades_to_an_error_not_a_traceback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`main` catches (RuntimeError, KeyError, ValueError). A `null` body reaching
    `.get` raises AttributeError and escapes as a traceback — and the invariant
    was applied to 2 of 5 entry points, so `--record-review`, `--assert-draft`
    and `--assert-ready` all still crashed.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    monkeypatch.setattr(pr_watch, "_http_get", lambda url, token, **_kw: (None, None))
    monkeypatch.setattr(pr_watch, "_http_get_all", lambda url, token, **_kw: [])

    # Only the read paths that remain on REST. `fetch_review_snapshot` and the
    # draft mutation are gh-only now, so calling them here would shell out to a
    # real `gh` and hit the network.
    # `rest_pr_view` is the only REST entry point left: `fetch_review_snapshot`
    # and the draft read are gh-only now, refused by `require_gh_backend` before
    # any REST call, so there is no REST path through them to degrade.
    for label, call in (("rest_pr_view", lambda: pr_watch.fetch_pr_view(1)),):
        with pytest.raises(RuntimeError) as excinfo:
            call()
        assert "not a JSON object" in str(excinfo.value), label


def test_a_pr_with_no_head_sha_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    """Removing this raise survived, degrading to a 404 on `commits/None/...`."""
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    monkeypatch.setattr(pr_watch, "_http_get", lambda url, token, **_kw: ({"number": 1}, None))
    monkeypatch.setattr(pr_watch, "_http_get_all", lambda url, token, **_kw: [])

    with pytest.raises(RuntimeError, match="no usable head SHA"):
        pr_watch.fetch_pr_view(1)


def test_next_link_handles_the_legal_forms_github_could_send() -> None:
    """Two RFC 8288-legal forms returned None — a silent truncation with no
    warning, because to the caller it is identical to "no next page"."""
    pr_watch = _load_pr_watch()
    nxt = pr_watch._next_link

    assert nxt('<https://a/2>; type="text/html"; rel="next"') == "https://a/2"
    assert nxt("<https://a/2>; rel=next") == "https://a/2"
    assert nxt('<https://a/2>; rel="NEXT"') == "https://a/2"
    assert nxt('<https://a/1>; rel="prev", <https://a/3>; rel="next"') == "https://a/3"
    assert nxt('<https://a/9>; rel="last"') is None


def test_a_stale_check_reads_the_same_way_in_both_lanes() -> None:
    """`_REST_BUCKETS["STALE"] = "skipping"` made the two lanes disagree about
    one row: finished to the bot lane (which trusts `bucket`) and pending to the
    blocking tally. The bot-lane side was the fail-open direction."""
    pr_watch = _load_pr_watch()

    row = pr_watch._rest_check_rows(
        [{"name": "CodeRabbit", "status": "completed", "conclusion": "stale", "output": {}, "started_at": ""}],
        [],
    )[0]
    assert pr_watch._check_is_pending(row) is True
    assert pr_watch.summarize_checks([row])["all_green"] is False


def test_a_branch_name_cannot_rewrite_the_resolve_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unencoded `&` in a branch name injected a query parameter the caller
    never asked for — `dev/x&state=closed` produced `&state=closed&state=open`."""
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    monkeypatch.setattr(pr_watch, "_git_out", lambda args, what: "dev/x&state=closed")
    attempted = _fake_urlopen(monkeypatch, pr_watch, {"pulls?head=": ([{"number": 5}], None)})

    assert pr_watch.resolve_pr(None) == 5
    url = attempted[0]
    # Assert the encoding directly. The previous form was `A or B`, which passes
    # when either holds and so could not distinguish "encoded" from "the branch
    # name happened not to appear".
    assert "%26" in url, f"the branch name's & was not percent-encoded: {url}"
    assert url.count("state=") == 1, f"branch name injected a parameter: {url}"


def test_coverage_orders_rest_reviews_by_rests_timestamp() -> None:
    """The `submitted_at` fallback is only load-bearing when ONE bot has several
    reviews: with a single review the bot is added regardless of its timestamp,
    so a test with one review pins the sha spelling and nothing about the date.
    Mutation testing showed exactly that — dropping the REST spelling survived.

    Ordering is what decides which sha `coverage` reports, and therefore whether
    the "not the current head" warning fires. An undated review must never
    displace a dated one.
    """
    pr_watch = _load_pr_watch()

    reviews = [
        {
            "user": {"login": "coderabbitai"},
            "commit_id": "newer",
            "submitted_at": "2026-07-25T12:00:00Z",
        },
        {
            "user": {"login": "coderabbitai"},
            "commit_id": "older",
            "submitted_at": "2026-07-25T09:00:00Z",
        },
    ]
    entry = pr_watch.bot_review_coverage(reviews, "head")[0]
    assert entry["sha"] == "newer", "REST's submitted_at was not used to order"
    assert entry["submitted_at"] == "2026-07-25T12:00:00Z"

    # Reversed input order must give the same answer — it is the timestamp that
    # decides, not the position in the list.
    assert pr_watch.bot_review_coverage(list(reversed(reviews)), "head")[0]["sha"] == "newer"

    # An undated REST review cannot displace a dated one.
    undated = [
        {"user": {"login": "coderabbitai"}, "commit_id": "dated", "submitted_at": "2026-07-25T09:00:00Z"},
        {"user": {"login": "coderabbitai"}, "commit_id": "undated"},
    ]
    assert pr_watch.bot_review_coverage(undated, "head")[0]["sha"] == "dated"


def test_the_loader_detaches_the_engine_from_ambient_path() -> None:
    """The suite must not depend on whether this MACHINE has `gh`.

    Asserted on the pin itself rather than on its effect, deliberately: on a host
    that HAS `gh`, removing the pin changes no outcome, so a test written against
    the effect passes on the very machines where the coupling is invisible — and
    fails only in someone else's environment. That is the failure mode the
    config half of this file already exists to prevent (a legitimate ambient
    difference breaking a kit-owned test). Asserted on the pin, not on a failure
    count: the count varies by environment.
    """
    pr_watch = _load_pr_watch()

    assert pr_watch.shutil.which("gh") == "/pinned/by/tests/gh"
    assert pr_watch._resolve_backend() == ("gh", None)
    # Non-`gh` lookups still reach the real shutil, so nothing else is masked.
    assert pr_watch.shutil.which("definitely-not-a-real-binary-xyz") is None


# --- round 2: the adversarial lens's two HIGH fail-opens --------------------


def test_a_malformed_list_body_cannot_flip_the_merge_gate_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The round-2 HIGH. `_http_get_all` skipped a non-list page silently, so a
    200 with a `null` body on `pulls/{n}/reviews` produced an empty
    `review_decision` — which removed the CHANGES_REQUESTED blocker and flipped
    `mergeable` from false to TRUE. The same fail-open `e3586b2` closed, through
    a different door: unreadable read to authorized merge.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)

    for body in (None, {"message": "Bad credentials"}, "a string"):
        monkeypatch.setattr(
            pr_watch, "_http_get", lambda url, token, _b=body, **_kw: (_b, None)
        )
        with pytest.raises(RuntimeError, match="expected a JSON array"):
            pr_watch._http_get_all("https://api.github.com/repos/o/r/pulls/9/reviews", "t")

    # And the wrapped variant, which feeds the check surfaces.
    for body in (None, [], "a string"):
        monkeypatch.setattr(
            pr_watch, "_http_get", lambda url, token, _b=body, **_kw: (_b, None)
        )
        with pytest.raises(RuntimeError, match="expected a JSON object"):
            pr_watch._http_get_all_wrapped(
                "https://api.github.com/repos/o/r/commits/s/check-runs", "t", "check_runs"
            )


def test_an_unreadable_review_surface_does_not_read_as_no_findings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End to end through the poll, which is where it mattered: the failure has to
    reach `main` as an error, not as a clean report."""
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    monkeypatch.setattr(
        pr_watch,
        "_http_get",
        lambda url, token, **_kw: (
            (
                {
                    "number": 9,
                    "state": "open",
                    "draft": False,
                    "comments": 0,
                    "review_comments": 0,
                    "head": {"sha": "h"},
                },
                None,
            )
            if "pulls/9" in url and "reviews" not in url and "comments" not in url
            else (None, None)  # every list surface answers 200 + null
        ),
    )
    with pytest.raises(RuntimeError, match="expected a JSON"):
        pr_watch.fetch_pr_view(9)


def test_a_truncated_read_is_reported_but_does_not_gate(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Truncation is loud and recorded, and gates nothing.

    An earlier design made it a merge blocker. That is unnecessary here — REST
    cannot authorize a merge at all — and it was actively harmful: a persistent
    pagination anomaly closed the merge gate for a PR forever, with no ageing-out
    and no override, unlike every sibling environment-caused blocker.

    What remains is what a human or agent actually reads: a stderr warning and a
    `truncated_reads` field. Truncation CAN still mislead `converged` (an unread
    comment page reads as no new comments), which is why it must stay visible —
    but blocking `converged` would wedge the watch loop, which is the one thing
    the two predicates exist to keep separate.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch,
        "_http_get",
        lambda url, token, **_kw: ([{"id": 1}], '<https://api.github.com/n>; rel="next"'),
    )
    pr_watch._http_get_all("https://api.github.com/issues/9/comments", "t", max_pages=1)
    assert "TRUNCATED" in capsys.readouterr().err

    report = pr_watch.build_report(
        _green_view(), [], set(), check_details=pr_watch.CheckDetails([], "skipped")
    )
    assert report["truncated_reads"] == ["https://api.github.com/issues/9/comments"]
    assert report["converged"] is True
    assert not any("TRUNCATED" in b for b in report["merge_blockers"])


def test_the_wrapped_helper_reports_its_own_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deleting the truncation call from `_http_get_all_wrapped` alone survived
    the whole suite: every truncation test drove the PLAIN helper, so the surface
    where truncation causes the documented false green was the untested one."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch,
        "_http_get",
        lambda url, token, **_kw: (
            {"total_count": 2, "check_runs": [{"name": "c"}]},
            '<https://api.github.com/n>; rel="next"',
        ),
    )
    pr_watch._http_get_all_wrapped("https://api.github.com/cr", "t", "check_runs", max_pages=1)
    assert pr_watch._truncated_reads == ["https://api.github.com/cr"]


def test_the_guard_not_the_tuple_reports_a_malformed_body(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`fetch_check_details`'s `_rest_object` call was the 1 of 5 sites no test
    killed: the widened except tuple absorbs the AttributeError the guard exists
    to prevent, so both layers look identical from the caller. Distinguished by
    the warning text, which only the guard produces.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    monkeypatch.setattr(pr_watch, "_http_get", lambda url, token, **_kw: (None, None))

    assert pr_watch.fetch_check_details(1) == ([], "unavailable")
    assert "not a JSON object" in capsys.readouterr().err


def test_github_token_is_accepted_not_just_gh_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`GITHUB_TOKEN` is what GitHub Actions injects — the cloud-session case this
    whole backend exists for — and dropping it from `_github_token` survived every
    test, because `_no_gh` only ever sets `GH_TOKEN`."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch.shutil, "which", lambda _n: None)

    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "actions-token")
    assert pr_watch._resolve_backend() == ("rest", "actions-token")

    # GH_TOKEN wins when both are set, matching gh's own precedence.
    monkeypatch.setenv("GH_TOKEN", "explicit")
    assert pr_watch._resolve_backend() == ("rest", "explicit")


def test_the_origin_url_parse_is_covered_at_all(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_rest_repo_slug` was stubbed by every test, so the only thing between the
    REST backend and a 404 on every call had zero coverage — swapping owner/repo
    or dropping the `.git` strip both survived the suite.

    Calls the real function with only `git` stubbed. A first attempt at this test
    re-derived the regex in the test body instead, which would have pinned nothing
    about the engine — the same defect class this test exists to close. `ruff`'s
    unused-variable warning is what caught it.
    """
    pr_watch = _load_pr_watch()

    cases = {
        "git@github.com:topij/agentic-dev-kit.git": ("topij", "agentic-dev-kit"),
        "https://github.com/topij/agentic-dev-kit.git": ("topij", "agentic-dev-kit"),
        "https://github.com/topij/agentic-dev-kit": ("topij", "agentic-dev-kit"),
        "ssh://git@github.com:22/topij/agentic-dev-kit.git": ("topij", "agentic-dev-kit"),
        "https://x-access-token:tok@github.com/topij/agentic-dev-kit.git": ("topij", "agentic-dev-kit"),
        "https://github.com/topij/agentic-dev-kit/": ("topij", "agentic-dev-kit"),
        "git://github.com/topij/agentic-dev-kit.git": ("topij", "agentic-dev-kit"),
    }
    for url, expected in cases.items():
        monkeypatch.setattr(pr_watch, "_git_out", lambda args, what, _u=url: _u)
        # Order matters: owner first. A swap is a total failure (every call 404s).
        assert pr_watch._rest_repo_slug() == expected, url

    # An origin that is not a parseable remote must say so, not synthesize a slug.
    monkeypatch.setattr(pr_watch, "_git_out", lambda args, what: "not-a-url")
    with pytest.raises(RuntimeError, match="could not parse owner/repo"):
        pr_watch._rest_repo_slug()


def test_a_terminal_status_context_is_not_read_as_pending() -> None:
    """REST returns lowercase status states. Dropping the `.upper()` made every
    status context miss the uppercase bucket table and read as pending, while
    `summarize_checks` (which upper-cases independently) saw SUCCESS — the same
    two-lane split this round removed for STALE, in the wedge direction: a bot's
    terminal check would block the merge gate for the whole grace window.
    """
    pr_watch = _load_pr_watch()

    row = pr_watch._rest_check_rows(
        [], [{"context": "CodeRabbit", "state": "success", "description": "", "created_at": ""}]
    )[0]
    assert row["state"] == "SUCCESS"
    assert row["bucket"] == "pass"
    assert pr_watch._check_is_pending(row) is False
    assert pr_watch.summarize_review_bots([row], [], now=NOW)["pending"] == []


def test_an_approved_host_actually_receives_the_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three tests pinned that a REJECTED host gets no request; none pinned that
    an approved one gets the Authorization header. Deleting it from
    `_http_headers` survived — at runtime that is the anonymous 60/hr limit and a
    404 on any private repo."""
    pr_watch = _load_pr_watch()
    built: list[dict] = []
    real_request = pr_watch.urllib.request.Request

    def _request(url, **kw):
        built.append(kw.get("headers") or {})
        return real_request(url, **kw)

    monkeypatch.setattr(pr_watch.urllib.request, "Request", _request)
    _fake_urlopen(monkeypatch, pr_watch, {"api.github.com": ([], None)})

    pr_watch._http_get("https://api.github.com/repos/o/r/pulls/1", "s3cret")
    assert built and built[0].get("Authorization") == "Bearer s3cret"


def test_an_unusable_review_timestamp_sorts_below_a_real_one() -> None:
    """The comment above this line argues at length that `str(...)` would be
    "actively wrong" because garbage sorts ABOVE a real timestamp and so
    suppresses the coverage warning — and mutating it to exactly that survived.
    """
    pr_watch = _load_pr_watch()

    assert pr_watch._coerce_review_timestamp({"submittedAt": "2026-07-25T10:00:00Z"}) == "2026-07-25T10:00:00Z"
    assert pr_watch._coerce_review_timestamp({"submitted_at": "2026-07-25T10:00:00Z"}) == "2026-07-25T10:00:00Z"
    # The mutation the comment warns about returns "20260725" instead of "".
    # It must be garbage in REST's `submitted_at`: garbage in `submittedAt` is
    # already wiped to None by the first isinstance, so `str(None if …)` yields
    # "" either way and the input cannot distinguish the two. A first version of
    # this test used only that input and the mutant survived.
    for garbage in (
        {"submitted_at": 20260725},
        {"submitted_at": {"x": 1}},
        {"submittedAt": 20260725},
        {},
    ):
        assert pr_watch._coerce_review_timestamp(garbage) == "", garbage

    # And end to end: a garbage-dated review must not displace the real one.
    reviews = [
        {"user": {"login": "coderabbitai"}, "commit_id": "real", "submitted_at": "2026-07-25T10:00:00Z"},
        {"user": {"login": "coderabbitai"}, "commit_id": "garbage", "submittedAt": 99999999},
    ]
    assert pr_watch.bot_review_coverage(reviews, "garbage")[0]["sha"] == "real"


def test_resolve_pr_asks_only_for_open_prs(monkeypatch: pytest.MonkeyPatch) -> None:
    """`state=all` survived: `data[0]` could then be a merged PR for the same
    branch name."""
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    monkeypatch.setattr(pr_watch, "_git_out", lambda args, what: "dev/x")
    attempted = _fake_urlopen(monkeypatch, pr_watch, {"pulls?head=": ([{"number": 5}], None)})

    pr_watch.resolve_pr(None)
    assert "state=open" in attempted[0]




# --- the read-only bound: the reason this PR is shaped the way it is ---------


def test_rest_can_never_authorize_a_merge(monkeypatch: pytest.MonkeyPatch) -> None:
    """The central invariant. On REST, `mergeable` is false regardless of what the
    PR looks like — no remote response participates in the decision.

    PR #91 tried the alternative (validate every boundary) and three review rounds
    found HIGH fail-opens each time, severity increasing, because each round
    hardened one boundary and the next found the next. This asserts the property
    those rounds kept failing to reach.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)

    # A PR that is green, clean, reviewed and carrying a valid current-head
    # receipt — i.e. maximally mergeable by every other measure.
    view = _green_view(headRefOid="abc123")
    state = {"review_receipt": {"head": "abc123", "source": "fallback:panel", "lenses": ["adversarial", "correctness"]}}
    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt=state["review_receipt"],
        check_details=pr_watch.CheckDetails([], "skipped"),
    )

    assert report["converged"] is True, "the watch loop must still work on REST"
    assert report["mergeable"] is False
    assert report["done"] is False, "the legacy alias must not diverge from mergeable"
    assert any("cannot authorize a merge" in b for b in report["merge_blockers"])


def test_gh_is_still_allowed_to_authorize_a_merge() -> None:
    """The bound must be REST-specific — a blanket false would break the gh path
    and no test of the invariant above would notice."""
    pr_watch = _load_pr_watch()  # loader pins the backend to gh

    view = _green_view(headRefOid="abc123")
    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={"head": "abc123", "source": "fallback:panel", "lenses": ["adversarial", "correctness"]},
        check_details=pr_watch.CheckDetails([], "skipped"),
        **_settled(view),
    )
    assert report["mergeable"] is True
    assert not any("cannot authorize" in b for b in report["merge_blockers"])


def test_no_backend_at_all_is_not_read_as_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`rest_cannot_authorize_merge` must not treat an unresolvable backend as
    "gh, therefore allowed" — the fail-closed direction on a guard whose whole
    job is to be unconditional."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch.shutil, "which", lambda _n: None)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    assert pr_watch.rest_cannot_authorize_merge() is not None


def test_the_write_paths_refuse_on_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    """`--record-review` writes durable evidence that flips `mergeable` on a later
    poll; the draft flags mutate the PR. Each carried its own fail-open on #91 —
    a receipt from a truncated read recorded no `bot_signal`, and `--assert-ready`
    reported success from a body with no draft bit. REST does not get them.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)

    with pytest.raises(RuntimeError, match="--record-review needs the `gh` backend"):
        pr_watch.record_review(1, source="fallback:panel", expected_head="abc123")

    def no_read(pr):
        raise AssertionError("--record-round read the PR before refusing REST")

    monkeypatch.setattr(pr_watch, "fetch_review_snapshot", no_read)
    with pytest.raises(RuntimeError, match="--record-round needs the `gh` backend"):
        pr_watch.record_round(1, "abc1234")

    with pytest.raises(RuntimeError, match="needs the `gh` backend"):
        pr_watch.assert_draft_state(1, want_draft=False)


def test_the_refusal_names_the_way_out() -> None:
    """A refusal an operator cannot act on is a wedge. It must say which backend
    is needed and point at the issue that tracks lifting the restriction."""
    pr_watch = _load_pr_watch()

    message = pr_watch._REST_POLL_ONLY_BLOCKER
    # "polls only", not "read-only": the engine does write its own watch state, so
    # the stronger word was inaccurate on the surface an operator reads.
    assert "polls only" in message
    assert "read-only" not in message
    assert "#94" in message
    assert "gh" in message


def test_the_write_paths_still_work_on_gh(monkeypatch: pytest.MonkeyPatch) -> None:
    """`require_gh_backend` must be a no-op on gh — otherwise the bound breaks the
    primary path and only the REST tests would pass."""
    pr_watch = _load_pr_watch()

    pr_watch.require_gh_backend("--record-review")  # must not raise

    monkeypatch.setattr(
        pr_watch, "_gh_json", lambda args: {"number": 1, "headRefOid": "abc123", "reviews": []}
    )
    # `record_review` also consults the bot signal, which shells out to `gh pr
    # checks`. Without this it reaches the REAL binary and the network — a test
    # whose behaviour depends on this machine's gh auth.
    #
    # Not pinned, and cannot be from here: `fetch_check_details` never raises, so
    # un-stubbing it changes no assertion on a machine where `gh` works — the same
    # "invisible exactly where it works" shape as the loader's backend pin. The
    # honest fix is a suite-wide guard that fails any test touching the network or
    # spawning a subprocess; tracked separately rather than approximated here.
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "skipped")
    )
    receipt = pr_watch.record_review(1, source="fallback:panel", expected_head="abc123")
    assert receipt["review_receipt"]["head"] == "abc123"


def test_a_non_list_value_under_the_expected_key_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CodeRabbit's Major on #96, and a genuine gap in my own fail-closed fix: the
    PAGE was validated but the value extracted from it was not.

    `data.get(key) or []` only rescues a falsy value. A string extends character
    by character, a dict extends its keys, and `_rest_check_rows` then filters the
    garbage out — so a whole check surface reads as empty and `summarize_checks`
    sees only the other one. That is the same fail-open the page check closes, one
    level down.
    """
    pr_watch = _load_pr_watch()

    for bad in ("truncated", {"a": 1}, 42):
        monkeypatch.setattr(
            pr_watch, "_http_get", lambda url, token, _b=bad, **_kw: ({"check_runs": _b}, None)
        )
        with pytest.raises(RuntimeError, match="expected a JSON array"):
            pr_watch._http_get_all_wrapped("https://api.github.com/cr", "t", "check_runs")

    # An ABSENT key is rejected: GitHub always returns the wrapper key, so its
    # absence means an error payload with a 200 status. Treating it as "no checks"
    # dropped a whole surface — a real failing status context vanished and
    # `all_green` went true, with no warning at all.
    monkeypatch.setattr(pr_watch, "_http_get", lambda url, token, **_kw: ({"message": "Bad credentials"}, None))
    with pytest.raises(RuntimeError, match="returned no 'check_runs' key"):
        pr_watch._http_get_all_wrapped("https://api.github.com/cr", "t", "check_runs")
    monkeypatch.setattr(
        pr_watch, "_http_get", lambda url, token, **_kw: ({"check_runs": None}, None)
    )
    with pytest.raises(RuntimeError, match="expected a JSON array"):
        pr_watch._http_get_all_wrapped("https://api.github.com/cr", "t", "check_runs")

    # An empty LIST is legal — a commit with no checks is a real state.
    monkeypatch.setattr(
        pr_watch, "_http_get", lambda url, token, **_kw: ({"total_count": 0, "check_runs": []}, None)
    )
    assert pr_watch._http_get_all_wrapped("https://api.github.com/cr", "t", "check_runs") == []


# --- panel round on #96: what the two lenses found --------------------------


def test_the_no_backend_message_does_not_promise_a_path_that_refuses() -> None:
    """The correctness lens's HIGH. The message an operator actually reads still
    said `--assert-draft`/`--assert-ready` "need it too, for the GraphQL draft
    mutation" — on a branch with no GraphQL path, where those flags refuse once a
    token IS set. Following the advice led straight to a flat refusal.

    The previous commit claimed to have fixed this and had fixed only the module
    docstring, which is the surface nobody reads.
    """
    pr_watch = _load_pr_watch()

    message = pr_watch._REST_POLL_ONLY_BLOCKER
    assert "GraphQL" not in message
    assert "read-only" not in message

    import pytest as _pytest

    with _pytest.MonkeyPatch.context() as mp:
        mp.setattr(pr_watch.shutil, "which", lambda _n: None)
        mp.delenv("GH_TOKEN", raising=False)
        mp.delenv("GITHUB_TOKEN", raising=False)
        with _pytest.raises(RuntimeError) as excinfo:
            pr_watch._resolve_backend()

    advice = str(excinfo.value)
    assert "GraphQL" not in advice, "promises a path this engine does not have"
    # It must say the fallback polls only, so the operator is not sent down a
    # route that ends in `require_gh_backend`.
    assert "POLLS ONLY" in advice or "polls only" in advice
    for flag in ("--record-review", "--record-round", "--assert-draft", "--assert-ready"):
        assert flag in advice


def test_truncation_is_printed_where_a_human_reads_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other HIGH: `truncated_reads` had no consumer at all, while the comment
    introducing it claimed it was "what makes the failure visible". `render` never
    printed it and `dev_session.sh merge` then read only `mergeable` among the
    verdict fields.

    The precedent the comment cited — `review_bots.signal` — works precisely
    because `render` branches on it. So the render line IS the mechanism here.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch,
        "_http_get",
        lambda url, token, **_kw: ([{"id": 1}], '<https://api.github.com/n>; rel="next"'),
    )
    pr_watch._http_get_all("https://api.github.com/issues/9/comments", "t", max_pages=1)

    report = pr_watch.build_report(
        _green_view(), [], set(), check_details=pr_watch.CheckDetails([], "skipped")
    )
    rendered = pr_watch.render(report)
    assert "truncat" in rendered.lower(), "a field nothing prints is read by nobody"
    assert "issues/9/comments" in rendered


def test_the_false_settle_guard_is_not_disabled_by_a_missing_state_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replaces a test that pinned a fail-open of my own making.

    A previous round added `comparable_max_total`, which reset `prior_max_total`
    to 0 whenever the state file had no recorded backend — true of every file the
    shipped engine has ever written. That looks conservative and is not: with
    `prior_max_total=0`, `max_total` becomes `checks["total"]`, so
    `checks["total"] < max_total` can never hold. Resetting the baseline can only
    ever REMOVE `settling`, never add it — so upgrading disabled the false-settle
    guard for every existing PR on the DEFAULT `gh` backend and flipped
    `mergeable` from false to true. The mechanism is deleted; this pins the
    property it broke.

    Driven through `main`, deliberately. The deleted test called the helper itself
    and handed the result to `build_report`, so reverting the fix in `main` — the
    only production call site — left the suite green. Third occurrence of that
    shape on this branch.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 9)
    monkeypatch.setattr(
        pr_watch,
        "fetch_pr_view",
        lambda pr: (_green_view(headRefOid="abc123"), [], None),
    )
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "skipped")
    )
    # A state file exactly as the shipped engine writes it: a baseline, no backend.
    monkeypatch.setattr(
        pr_watch,
        "load_state",
        lambda pr: {"head": "abc123", "max_total": 6, "seen": [], "review_receipt": {
            "head": "abc123", "source": "fallback:panel", "lenses": ["adversarial", "correctness"]}},
    )
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: None)

    captured: list[dict] = []
    real_build = pr_watch.build_report
    monkeypatch.setattr(
        pr_watch,
        "build_report",
        lambda *a, **kw: captured.append(real_build(*a, **kw)) or captured[-1],
    )

    assert pr_watch.main(["9", "--json"]) == 0
    report = captured[0]
    # The rollup has 1 check against a stored baseline of 6, so this poll has NOT
    # seen every check yet — the guard must hold.
    assert report["settling"] is True, "the false-settle guard was disabled"
    assert report["converged"] is False
    assert report["mergeable"] is False


# ------------------------------------------------- the settle baseline (#190/#39)
#
# One guard, two holes. `settling` answers "did the rollup shrink or the head
# move on THIS poll" — a single-poll question, and both issues are about what it
# cannot see. The gate these pin is `merge_blockers`, deliberately: `converged`
# is the watch-loop predicate and blocking it would wedge the loop.


def _settle_state(**overrides) -> dict:
    """A state file mid-watch, with an established settle baseline."""
    state = {
        "head": "abc123",
        "max_total": 1,
        "seen": [],
        "settle_since": {"head": "abc123", "at": _ago_iso(30.0), "total": 1},
        "review_receipt": {
            "head": "abc123",
            "source": "fallback:panel",
            "lenses": ["adversarial", "correctness"],
        },
    }
    state.update(overrides)
    return state


def _poll_via_main(monkeypatch: pytest.MonkeyPatch, pr_watch, state: dict, view: dict):
    """Drive a real `main` poll against `state`, returning the built report.

    Through `main`, not `build_report`: the deleted `comparable_max_total` test
    called its helper directly and stayed green when the production call site was
    reverted. Same shape, third occurrence — so these go through the call site.
    """
    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 9)
    monkeypatch.setattr(pr_watch, "fetch_pr_view", lambda pr: (view, [], None))
    monkeypatch.setattr(
        pr_watch,
        "fetch_check_details",
        lambda pr, **kw: pr_watch.CheckDetails([], "skipped"),
    )
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: dict(state))
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, s: None)

    captured: list[dict] = []
    real_build = pr_watch.build_report
    monkeypatch.setattr(
        pr_watch,
        "build_report",
        lambda *a, **kw: captured.append(real_build(*a, **kw)) or captured[-1],
    )
    assert pr_watch.main(["9", "--json"]) == 0
    return captured[0]


@pytest.mark.parametrize("identity", ["worktree", "sandbox", "cockpit"])
def test_descriptor_lanes_cannot_issue_or_reuse_review_receipts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, identity: str,
) -> None:
    watch = _load_pr_watch(use_lane_identity=True)
    session = tmp_path / "session"
    session.mkdir()
    (session / "launch-descriptor.json").write_text("{}", encoding="utf-8")
    checkout = session / "wt" if identity == "worktree" else tmp_path / "checkout"
    root = session / ("state" if identity == "sandbox" else "cockpit-state")
    monkeypatch.setattr(watch, "REPO_ROOT", checkout)
    monkeypatch.setattr(watch, "_STATE_ROOT", root)
    if identity == "cockpit":
        receipt, _ = _record(monkeypatch, watch, lenses="adversarial,correctness")
    else:
        with pytest.raises(ValueError, match="headless lane cannot record"):
            watch.record_review(9, "fallback:panel", "abc123")
        # Legacy lane stores may still carry an otherwise valid receipt.
        receipt = _settle_state()["review_receipt"]
    report = _poll_via_main(
        monkeypatch, watch, _settle_state(review_receipt=receipt), _green_view(headRefOid="abc123")
    )
    assert report["review_evidence"]["valid"] is (identity == "cockpit")
    assert report["mergeable"] is (identity == "cockpit")


def test_a_lost_state_file_cannot_authorize_a_merge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#190. `load_state` returns {} for a missing, empty OR corrupt file — and a
    FRESH CLONE reaches that with no failed write anywhere, so this is the first
    run, not an error path.

    That drops `head`/`max_total`, and the guard collapses: `head_changed` is
    False (no `prior_head` to differ from), `max_total` becomes `checks["total"]`,
    so `checks["total"] < max_total` can never hold. `settling` is False and a
    partial rollup reads as complete.

    The receipt goes with the same file, so the gate does hold — until the next
    `--record-review`, which merges a receipt back in while `head`/`max_total`
    stay absent. That is the state driven here, and it is row 3 of #190's
    measured table: identical PR, head and rollup to row 1, differing ONLY in
    whether the state file survived, and disagreeing about whether the PR may
    merge with most of its checks unregistered.
    """
    pr_watch = _load_pr_watch()
    report = _poll_via_main(
        monkeypatch,
        pr_watch,
        # Exactly what `--record-review` leaves behind on an emptied file: a
        # receipt for the current head, and no settle baseline of any kind.
        {
            "review_receipt": {
                "head": "abc123",
                "source": "fallback:panel",
                "lenses": ["adversarial", "correctness"],
            }
        },
        _green_view(headRefOid="abc123"),
    )

    assert report["review_evidence"]["valid"] is True, "the receipt is for this head"
    assert report["mergeable"] is False, "a lost baseline authorized a merge (#190)"
    assert report["done"] is False, "the legacy alias fell open"
    assert any(
        "settle" in blocker for blocker in report["merge_blockers"]
    ), report["merge_blockers"]


def test_an_upgrade_from_a_state_file_with_no_settle_stamp_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The upgrade path, and the direction is the whole point.

    Every state file the shipped engine has written carries `head`/`max_total`
    and NO settle stamp. Reading that absence as "settled long ago" would flip
    the gate open for every in-flight PR at the moment of upgrade — which is
    precisely how `comparable_max_total` failed, and it was deleted for it under
    `safety-critical-changes.md` rule 1. Absent must mean "not established yet":
    fail-closed, and self-clearing on the next poll.
    """
    pr_watch = _load_pr_watch()
    state = _settle_state()
    del state["settle_since"]

    report = _poll_via_main(
        monkeypatch, pr_watch, state, _green_view(headRefOid="abc123")
    )

    assert report["mergeable"] is False, "an upgrade opened the gate (comparable_max_total's failure)"
    assert report["done"] is False


def test_the_settle_guard_is_wider_than_the_poll_that_observes_the_push(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#39. The reproduced sequence, re-derived rather than trusted.

    `max_total` resets to the NEW commit's partial count on a head change, so on
    the very next poll `checks["total"] < max_total` is false and `settling`
    drops — while most of the commit's checks have not registered. #39's table
    has poll 2 authorizing the merge at 2 of 5 checks, and poll 3 showing one of
    the missing three would have failed.

    Poll 2 is the row under test: same head as poll 1, same partial count, and
    seconds later.

    The stamp age is varied against a control, because the earlier version of
    this test was blocked for the wrong reason: its stamp carried no `total`, so
    it was rejected as malformed and the assertion below held whatever the age
    was — a stamp 10,000 minutes old passed it just the same.
    """
    pr_watch = _load_pr_watch()
    partial = _green_view(
        headRefOid="newsha",
        statusCheckRollup=[
            {"name": "a", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"name": "b", "status": "COMPLETED", "conclusion": "SUCCESS"},
        ],
    )

    def _poll(stamp_age_minutes: float) -> dict:
        return _poll_via_main(
            monkeypatch,
            pr_watch,
            _settle_state(
                head="newsha",
                max_total=2,
                settle_since={
                    "head": "newsha",
                    "at": _ago_iso(stamp_age_minutes),
                    "total": 2,
                },
                review_receipt={
                    "head": "newsha",
                    "source": "fallback:panel",
                    "lenses": ["adversarial", "correctness"],
                },
            ),
            partial,
        )

    # Poll 1 observed the push 30 seconds ago and recorded 2 of the 5 checks.
    report = _poll(0.5)

    assert report["checks"]["all_green"] is True, "the partial rollup reads green"
    assert report["settling"] is False, (
        "this pins #39's precondition: the one-poll guard has already dropped"
    )
    assert report["mergeable"] is False, "poll 2 authorized a partial rollup (#39)"
    assert report["done"] is False

    # Control: the ONLY thing holding the gate above is the grace, so the same
    # state with an aged stamp must merge. Without this, the assertions above
    # pass for any reason at all.
    assert _poll(pr_watch._SETTLE_GRACE_MINUTES + 5)["mergeable"] is True


def test_the_settle_clock_restarts_when_more_checks_register(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rollup that is still GROWING is not stable, however long ago the head
    was first seen. Without this the clock would age out during registration and
    authorize the merge at the moment the count was still climbing."""
    pr_watch = _load_pr_watch()
    grown = _green_view(
        headRefOid="abc123",
        statusCheckRollup=[
            {"name": "a", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"name": "b", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"name": "c", "status": "COMPLETED", "conclusion": "SUCCESS"},
        ],
    )
    # Baseline is old enough to have aged out, but only 1 check was in it.
    report = _poll_via_main(
        monkeypatch, pr_watch, _settle_state(max_total=1), grown
    )

    assert report["mergeable"] is False, "the gate opened while checks were still arriving"
    assert report["done"] is False


def test_a_stable_rollup_past_the_grace_still_merges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The anti-wedge half, and it is not optional.

    A guard that only ever blocks is a wedge, and this repo has deleted a
    mechanism for being one. The normal path must still authorize: same head,
    same count, stamp older than the grace.
    """
    pr_watch = _load_pr_watch()
    report = _poll_via_main(
        monkeypatch, pr_watch, _settle_state(), _green_view(headRefOid="abc123")
    )

    assert report["converged"] is True
    assert report["mergeable"] is True, "the settle guard wedged a clean PR"
    assert report["done"] is True
    assert report["merge_blockers"] == []


def test_the_settle_guard_never_blocks_the_watch_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`converged` answers "is there more for me to fix?" and must stay
    answerable while the merge gate waits. Blocking it would wedge exactly the
    loop the converged/mergeable split exists to keep runnable — so the guard is
    additive to `merge_blockers` ONLY.
    """
    pr_watch = _load_pr_watch()
    report = _poll_via_main(
        monkeypatch,
        pr_watch,
        # No baseline at all: the most-blocking state the gate has.
        {"review_receipt": {"head": "abc123", "source": "fallback:panel"}},
        _green_view(headRefOid="abc123"),
    )

    assert report["converged"] is True, "the settle guard wedged the watch loop"
    assert report["mergeable"] is False


def test_the_settle_baseline_is_written_to_the_state_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The stamp has to be PERSISTED or the gate can never clear: every poll
    would find no baseline, re-stamp it, and block forever.

    Scoped to the WRITER: that `persist_poll` puts a head-scoped stamp on disk
    and `load_state` reads it back. It was called `..._rides_every_poll`, which
    promised more than one round-trip can show — a lens said so, and the repo has
    a documented pattern of exactly that shape. Whether the value being written
    is the right ANCHOR across polls is
    `test_the_anchor_survives_a_real_poll_sequence`, and the distinction is the
    whole of round 2's HIGH.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path)

    report = pr_watch.build_report(
        _green_view(headRefOid="abc123"),
        [],
        set(),
        check_details=pr_watch.CheckDetails([], "skipped"),
    )
    state = pr_watch.persist_poll(9, report, set())

    assert state["settle_since"]["head"] == "abc123"
    assert state["settle_since"]["at"], "no stamp was written"
    # And it round-trips through the file, not just the return value.
    assert pr_watch.load_state(9)["settle_since"] == state["settle_since"]


def test_the_anchor_survives_a_real_poll_sequence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The clock must ACCUMULATE across polls, and start when the head was first
    seen — not be re-minted each poll, and not be born already aged.

    Two chained polls through the real `build_report` -> `persist_poll` ->
    `load_state` -> `read_settle_since` path, because that loop is where the
    value's meaning lives and no fixture-injected stamp exercises it. A review
    lens found the whole ternary that decides the persisted anchor survives the
    entire suite mutated in EITHER direction:

    - always re-stamping with `now` makes the age never exceed one poll interval,
      so the gate never opens — the permanent wedge `persist_poll`'s own comment
      warns about, and nothing failed.
    - minting the fresh stamp already backdated by the grace makes poll 2 settle
      30 seconds after a push, which is #39 reopened, and nothing failed.

    `test_the_settle_baseline_is_written_to_the_state_file` does not cover this: it asserts a
    stamp round-trips through the file unchanged, which is a fact about the
    writer, not about whether the value handed to it is the right anchor.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path)
    view = _green_view(headRefOid="abc123")
    receipt = {"head": "abc123", "source": "fallback:panel"}
    first_seen = datetime(2026, 7, 25, 12, 0, tzinfo=timezone.utc)
    grace = pr_watch._SETTLE_GRACE_MINUTES

    def _poll(now: datetime) -> tuple[dict, dict]:
        state = pr_watch.load_state(9)
        _since, _total = pr_watch.read_settle_since(state, view["headRefOid"])
        report = pr_watch.build_report(
            view,
            [],
            set(),
            review_receipt=receipt,
            check_details=pr_watch.CheckDetails([], "skipped"),
            now=now,
            prior_head=state.get("head"),
            prior_max_total=int(state.get("max_total") or 0),
            prior_settle_since=_since,
            prior_settle_total=_total,
        )
        return report, pr_watch.persist_poll(9, report, set())

    # Poll 1 — nothing on disk. The anchor is minted HERE, at `now`, un-aged.
    first, state1 = _poll(first_seen)
    assert first["mergeable"] is False, "a first poll has no baseline yet"
    assert state1["settle_since"]["at"] == first_seen.isoformat().replace(
        "+00:00", "Z"
    ), "the fresh anchor was not stamped at the moment the head was first seen"

    # Poll 2 — same head, same rollup, past the grace. The anchor must not move.
    later = first_seen + timedelta(minutes=grace + 5)
    second, state2 = _poll(later)
    assert state2["settle_since"] == state1["settle_since"], (
        "the anchor was re-minted, so the clock can never accumulate"
    )
    assert second["settle_age_minutes"] == pytest.approx(grace + 5), (
        "age is measured from the first sighting, not from this poll"
    )
    assert second["rollup_settled"] is True
    assert second["mergeable"] is True, "a genuinely settled rollup must merge"


def test_a_rollup_that_settles_at_a_lower_count_still_opens_the_gate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The anti-wedge half of the dip fix, and it is not hypothetical.

    A check can disappear for good — a superseded rerun, a
    `concurrency: cancel-in-progress` consolidation, a bot retracting its check
    after an outage. `max_total` is a one-way ratchet, so an earlier version of
    this guard anchored on it and left `total < max_total` true on every future
    poll: the clock re-stamped forever and the gate never opened for that head
    again. A lens measured it stable at 4 checks for five hours, still refusing,
    with `settle_grace_minutes: 0` no escape because the age stays None.

    Anchoring on the PREVIOUS POLL's count instead has no such state: once the
    rollup stops moving at its new size it ages normally, whatever its old
    maximum was.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path)
    grace = pr_watch._SETTLE_GRACE_MINUTES
    receipt = {"head": "abc123", "source": "fallback:panel"}

    def _view(n: int) -> dict:
        return _green_view(
            headRefOid="abc123",
            statusCheckRollup=[
                {"name": f"c{i}", "status": "COMPLETED", "conclusion": "SUCCESS"}
                for i in range(n)
            ],
        )

    def _poll(view: dict, now: datetime) -> dict:
        state = pr_watch.load_state(9)
        _since, _total = pr_watch.read_settle_since(state, "abc123")
        report = pr_watch.build_report(
            view,
            [],
            set(),
            review_receipt=receipt,
            check_details=pr_watch.CheckDetails([], "skipped"),
            now=now,
            prior_head=state.get("head"),
            prior_max_total=int(state.get("max_total") or 0),
            prior_settle_since=_since,
            prior_settle_total=_total,
        )
        pr_watch.persist_poll(9, report, set())
        return report

    t0 = datetime(2026, 7, 25, 12, 0, tzinfo=timezone.utc)
    _poll(_view(5), t0)                                   # five checks seen
    _poll(_view(4), t0 + timedelta(seconds=30))           # one gone, for good
    # It never comes back. The count is now stable, but permanently below the
    # maximum this head ever recorded.
    for minutes in (1, 2, grace + 1):
        report = _poll(_view(4), t0 + timedelta(minutes=minutes))

    assert report["checks"]["total"] < report["max_total"], (
        "precondition: the count really is below the head's recorded maximum"
    )
    assert report["rollup_settled"] is True, "the settle clock wedged permanently"

    # …and the PR is still blocked, by the OLDER guard, which this change does
    # not touch. `settling` is `total < max_total` against a ratcheting
    # `max_total`, so a permanently-dropped check holds `converged` false for
    # this head forever. That is #333, it predates this branch, and pinning the
    # boundary here is deliberate: without it a later reader would credit this
    # change with a wedge it does not cause, or "fix" #333 by loosening the
    # settle clock, which is the direction that reopens #39.
    assert report["settling"] is True, "#333's wedge is unchanged by this guard"
    assert report["converged"] is False
    assert report["mergeable"] is False


def test_a_dip_and_recovery_does_not_credit_the_time_before_the_dip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The recovery poll is the one that matters, and it is not the shrink poll.

    A rollup that drops and returns to its old count is, at the moment of
    return, indistinguishable from one that never moved — unless the baseline
    remembers what size it was taken at. It does: the stamp carries its `total`,
    and any difference restarts the clock, so both the drop and the return are
    movement.

    Two earlier anchors failed here, in opposite directions, and this test exists
    because of the first: resetting only on growth past `max_total` let the stamp
    survive the whole excursion and credited the span either side of the dip —
    measured by a review lens at `mergeable: true` after 2m45s of real stability
    against a 3m grace. (The second anchor, `settling or rollup_grew`, closed
    that and wedged the gate forever on a permanently-dropped check; that one is
    pinned by `test_a_rollup_that_settles_at_a_lower_count_still_opens_the_gate`.)

    Three real polls through `build_report` -> `persist_poll` -> `load_state`,
    because the defect lives in what one poll persists for the next and no
    single-poll assertion can see it.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path)
    grace = pr_watch._SETTLE_GRACE_MINUTES
    receipt = {"head": "abc123", "source": "fallback:panel"}

    def _view(n: int) -> dict:
        return _green_view(
            headRefOid="abc123",
            statusCheckRollup=[
                {"name": f"c{i}", "status": "COMPLETED", "conclusion": "SUCCESS"}
                for i in range(n)
            ],
        )

    def _poll(view: dict, now: datetime) -> dict:
        state = pr_watch.load_state(9)
        _since, _total = pr_watch.read_settle_since(state, "abc123")
        report = pr_watch.build_report(
            view,
            [],
            set(),
            review_receipt=receipt,
            check_details=pr_watch.CheckDetails([], "skipped"),
            now=now,
            prior_head=state.get("head"),
            prior_max_total=int(state.get("max_total") or 0),
            prior_settle_since=_since,
            prior_settle_total=_total,
        )
        pr_watch.persist_poll(9, report, set())
        return report

    t0 = datetime(2026, 7, 25, 12, 0, tzinfo=timezone.utc)
    _poll(_view(5), t0)                                     # five checks, clock starts
    dip = _poll(_view(3), t0 + timedelta(seconds=30))       # one drops out
    assert dip["settling"] is True, "the dip itself is caught by settling"

    # Back to exactly five, comfortably past the grace measured from t0 — but
    # only seconds past it measured from when the rollup actually recovered.
    recovered = _poll(_view(5), t0 + timedelta(minutes=grace + 0.25))
    assert recovered["settling"] is False, "at the max again, so settling has lapsed"
    assert recovered["rollup_settled"] is False, (
        "the gate credited the span either side of the dip"
    )
    assert recovered["mergeable"] is False
    assert recovered["done"] is False

    # And it still clears once the recovered rollup has genuinely held.
    settled = _poll(_view(5), t0 + timedelta(minutes=2 * grace + 1))
    assert settled["rollup_settled"] is True, "a real wait must still open the gate"
    assert settled["mergeable"] is True


def test_a_settle_stamp_from_another_head_is_discarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Head-scoped like `bot_pending_since`, and for the same reason: a push
    means the rollup is being rebuilt, so a clock from the previous head is
    discarded rather than aged. Carrying it forward would let a long-settled
    prior head satisfy the gate for a commit pushed seconds ago.

    **Written with a positive control, because the earlier version of this test
    was hollowed out by an unrelated change and nobody noticed.** When
    `settle_since` grew a `total` field, this fixture kept omitting it — so the
    stamp was rejected for having no usable count, head-scoping was never
    reached, and deleting the head check entirely still passed. The test went on
    reporting a property it had stopped exercising. Varying ONLY the head, with
    the matching case asserted to settle, is what makes that impossible: if the
    stamp is rejected for any other reason the control fails first and says so.
    """
    pr_watch = _load_pr_watch()

    def _poll(stamp_head: str) -> dict:
        return _poll_via_main(
            monkeypatch,
            pr_watch,
            _settle_state(
                head="newsha",
                max_total=1,
                # Identical in every respect except whose head it was taken at.
                settle_since={
                    "head": stamp_head,
                    "at": _ago_iso(600.0),
                    "total": 1,
                },
                review_receipt={"head": "newsha", "source": "fallback:panel"},
            ),
            _green_view(headRefOid="newsha"),
        )

    control = _poll("newsha")
    assert control["mergeable"] is True, (
        "positive control: this stamp must otherwise satisfy the gate, or the "
        "negative case below proves nothing about head-scoping"
    )

    stale = _poll("oldsha")
    assert stale["mergeable"] is False, "a stale head's clock satisfied the gate"
    assert stale["settle_age_minutes"] is None, "the stamp was aged, not discarded"


@pytest.mark.parametrize(
    "stored_total",
    [None, "3", 1.0, True],
    ids=["absent", "string", "float", "bool"],
)
def test_a_stamp_that_cannot_say_its_count_is_not_a_baseline(
    stored_total, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The timestamp alone is not a baseline — it has to say what size rollup it
    stands for, or the next poll cannot tell whether anything moved.

    Fail closed rather than pairing a real timestamp with an unknown size: a
    stamp accepted without its count would settle on the very next poll whatever
    the rollup did, which is #190 wearing a timestamp. `True` is in the cases
    because `bool` is an `int` subclass and would otherwise slip through as the
    count 1 — the same trap `bot_pending_grace_minutes` validation already
    guards.

    **Two of these four cases carry the type guard; the other two would pass
    without it**, and saying so keeps the case list honest. Deleting the guard
    kills only `bool` and `float`, because `True == 1` and `1.0 == 1` compare
    equal to a one-check rollup and would be accepted as its count. `absent` and
    `string` fail closed anyway — `None` and `"3"` never equal an int, so the
    movement check rejects them a line later. They stay because they pin the
    intended behaviour at the boundary, not because they pin the guard.
    """
    pr_watch = _load_pr_watch()
    stamp = {"head": "abc123", "at": _ago_iso(600.0)}
    if stored_total is not None:
        stamp["total"] = stored_total

    report = _poll_via_main(
        monkeypatch,
        pr_watch,
        _settle_state(settle_since=stamp),
        _green_view(headRefOid="abc123"),
    )

    assert report["settle_age_minutes"] is None, f"a {stored_total!r} count was used"
    assert report["rollup_settled"] is False
    assert report["mergeable"] is False


def test_an_unusable_settle_stamp_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_age_minutes` returns None for a stamp it cannot use — unparseable, the
    zero time, or meaningfully in the future (a state file copied between
    machines, or a clock that ran ahead and was then NTP-corrected). None means
    "unknown", and unknown must not read as settled.

    Every stamp carries a valid `total`, and the control below asserts a well
    formed one settles. Both matter: without them this test stopped exercising
    `_age_minutes` entirely the moment `total` became required — the stamps were
    rejected as malformed one branch earlier, and disabling all three of
    `_age_minutes`'s validation branches left it green. A lens caught that; it
    had been passing for the wrong reason since the field was added.
    """
    pr_watch = _load_pr_watch()
    view = _green_view(headRefOid="abc123")

    def _poll(stamp: str) -> dict:
        return _poll_via_main(
            monkeypatch,
            pr_watch,
            _settle_state(
                settle_since={"head": "abc123", "at": stamp, "total": 1},
            ),
            view,
        )

    assert _poll(_ago_iso(600.0))["mergeable"] is True, (
        "control: a usable stamp of this exact shape must settle, or the cases "
        "below prove nothing about `_age_minutes`"
    )

    for stamp in ("not-a-timestamp", "0001-01-01T00:00:00Z", _ago_iso(-600.0)):
        report = _poll(stamp)
        assert report["settle_age_minutes"] is None, f"an unusable stamp was aged: {stamp}"
        assert report["mergeable"] is False, f"an unusable stamp opened the gate: {stamp}"


def test_the_settle_grace_is_configurable_and_rejects_nonsense(
    tmp_path: Path,
) -> None:
    """Same validation shape as `bot_pending_grace_minutes`, and the same
    asymmetry: a large value is fail-closed (a slow merge), while 0 disables the
    guard outright, so a typo must never land on 0."""
    pr_watch = _load_pr_watch()
    default = pr_watch._DEFAULT_SETTLE_GRACE_MINUTES

    def _grace(body: str) -> float:
        path = tmp_path / f"cfg{abs(hash(body))}.yaml"
        path.write_text(body, encoding="utf-8")
        return pr_watch._load_review_config(path).settle_grace_minutes

    assert _grace("review:\n  settle_grace_minutes: 7\n") == 7.0
    assert _grace("review:\n  settle_grace_minutes: 0\n") == 0.0, "0 is a legitimate opt-out"
    for nonsense in ("'soon'", "-1", "true"):
        assert _grace(f"review:\n  settle_grace_minutes: {nonsense}\n") == default, nonsense


def test_a_ci_less_repo_still_waits_for_the_settle_baseline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The `require_ci: false` interaction, decided rather than inherited.

    A CI-less repo's rollup is permanently empty, so nothing can "still be
    registering" and the ambiguity this guard resolves cannot arise there. The
    guard applies anyway, and that costs such a repo one extra poll plus the
    grace before it can merge. Found by a review lens, by execution.

    **The short-circuit was considered and refused.** Skipping the gate when the
    rollup is empty would authorize a merge on a first poll whose rollup is empty
    *because the checks have not registered yet* — which is #39 exactly, for any
    adopter who set `require_ci: false` while still having intermittent CI.
    `safety-critical-changes.md` rule 3 names that trade: the harm is swapping a
    fail-CLOSED limitation for a fail-OPEN mechanism. So the latency stands as a
    known cost, and this test is here so it is a decision somebody made rather
    than a default nobody examined.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "_REQUIRE_CI", False)
    view = _green_view(statusCheckRollup=[], mergeStateStatus="CLEAN")
    receipt = {"head": "abc123", "source": "fallback:panel"}

    first_poll = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt=receipt,
        check_details=pr_watch.CheckDetails([], "skipped"),
    )
    assert first_poll["checks"]["all_green"] is True, "a zero-check PR reads green here"
    assert first_poll["converged"] is True, "the watch loop is not blocked"
    assert first_poll["mergeable"] is False, "the documented cost is one extra poll"

    settled = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt=receipt,
        check_details=pr_watch.CheckDetails([], "skipped"),
        **_settled(view),
    )
    assert settled["mergeable"] is True, "and it clears — a cost, not a wedge"


def test_a_head_change_drops_the_stamp_even_if_the_caller_did_not() -> None:
    """Belt-and-braces, pinned at the level where it is reachable.

    Through `main` this is redundant: `read_settle_since` head-scopes before
    `build_report` ever sees the stamp, so a mismatched pair cannot occur — which
    is why mutating it survives the suite, as a lens found. It still guards a
    direct caller (a test, an embedder) that threads state itself, and the
    assertion is on `rollup_settled` rather than `mergeable` because
    `head_changed` independently forces `settling`, which would mask it.
    """
    pr_watch = _load_pr_watch()
    report = pr_watch.build_report(
        _green_view(headRefOid="newsha"),
        [],
        set(),
        check_details=pr_watch.CheckDetails([], "skipped"),
        prior_head="oldsha",
        prior_max_total=1,
        # Inconsistent on purpose: a long-settled stamp handed alongside a
        # DIFFERENT prior head. `main` cannot produce this pair.
        prior_settle_since=_ago_iso(600.0),
        prior_settle_total=1,
    )
    assert report["head_changed"] is True
    assert report["rollup_settled"] is False, "a push inherited the old head's clock"


def test_the_grace_boundary_is_inclusive() -> None:
    """`>=`, not `>`. Flipping it survives every other test, because the fixtures
    sit far past the grace and nothing lands on the boundary itself."""
    pr_watch = _load_pr_watch()
    view = _green_view()
    now = datetime(2026, 7, 25, 12, 0, tzinfo=timezone.utc)
    grace = pr_watch._SETTLE_GRACE_MINUTES

    def _at(minutes: float) -> bool:
        return pr_watch.build_report(
            view,
            [],
            set(),
            check_details=pr_watch.CheckDetails([], "skipped"),
            now=now,
            prior_head=view["headRefOid"],
            prior_max_total=len(view["statusCheckRollup"]),
            prior_settle_since=(
                (now - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")
            ),
            prior_settle_total=len(view["statusCheckRollup"]),
        )["rollup_settled"]

    assert _at(grace) is True, "exactly at the grace must settle (>= not >)"
    assert _at(grace - 0.01) is False, "a hair under must not"


def test_the_settle_blocker_is_reported_to_the_operator() -> None:
    """A blocker nobody prints is a blocker nobody can act on — the PR just
    refuses to merge with no stated reason."""
    pr_watch = _load_pr_watch()
    report = pr_watch.build_report(
        _green_view(headRefOid="abc123"),
        [],
        set(),
        review_receipt={"head": "abc123", "source": "fallback:panel"},
        check_details=pr_watch.CheckDetails([], "skipped"),
    )
    assert report["mergeable"] is False
    assert "settle" in pr_watch.render(report).lower()


def test_the_rest_bound_uses_the_backend_that_did_the_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_resolve_backend` re-reads PATH on every call by design, so re-resolving
    the backend inside `build_report` was a race: a `gh` appearing during the
    poll's network phase (several round trips at 30s each) made the bound evaluate
    against a transport that fetched nothing, and a report built entirely from REST
    data came back `mergeable: true`.

    Fixed by resolving once in `main`, before the first read, and threading it.
    """
    pr_watch = _load_pr_watch()

    view = _green_view(headRefOid="abc123")
    receipt = {"head": "abc123", "source": "fallback:panel", "lenses": ["a", "b"]}

    # Data came from REST: the bound must fire even though PATH now says `gh`.
    rest = pr_watch.build_report(
        view, [], set(), review_receipt=receipt,
        check_details=pr_watch.CheckDetails([], "skipped"), backend="rest",
    )
    assert rest["mergeable"] is False
    assert any("cannot authorize a merge" in b for b in rest["merge_blockers"])
    assert rest["backend"] == "rest"

    # And the reverse: a gh-fetched report is not bounded by a PATH that lost gh.
    monkeypatch.setattr(pr_watch.shutil, "which", lambda _n: None)
    monkeypatch.setenv("GH_TOKEN", "t0ken")
    gh = pr_watch.build_report(
        view, [], set(), review_receipt=receipt,
        check_details=pr_watch.CheckDetails([], "skipped"), backend="gh",
        **_settled(view),
    )
    assert gh["mergeable"] is True
    assert gh["backend"] == "gh"


def test_main_resolves_the_backend_before_it_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The threading has to happen in `main`, which is the only production caller —
    asserting it on `build_report` alone would leave the wiring unpinned, which is
    exactly how the previous round's fix survived deletion."""
    pr_watch = _load_pr_watch()
    order: list[str] = []

    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 9)
    monkeypatch.setattr(
        pr_watch, "_active_backend_name", lambda: (order.append("resolve"), "rest")[1]
    )
    monkeypatch.setattr(
        pr_watch,
        "fetch_pr_view",
        lambda pr: (order.append("read"), (_green_view(headRefOid="abc123"), [], None))[1],
    )
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "skipped")
    )
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {})
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: None)

    seen_backend: list[str | None] = []
    real_build = pr_watch.build_report

    def _build(*a, **kw):
        seen_backend.append(kw.get("backend"))
        return real_build(*a, **kw)

    monkeypatch.setattr(pr_watch, "build_report", _build)
    assert pr_watch.main(["9", "--json"]) == 0

    assert order[:2] == ["resolve", "read"], f"resolved after reading: {order}"
    assert seen_backend == ["rest"], "main did not thread the backend it resolved"


def test_no_persist_builds_the_report_without_calling_persist_poll(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Pin main's dispatch away from the normal persistence function.

    This rejects a call to ``persist_poll``; the real-state tests below check
    which fields the separate settle-baseline writer preserves.
    """
    pr_watch = _load_pr_watch()
    original_state = {
        "head": "abc123",
        "max_total": 1,
        "seen": ["issue:already-read"],
        "pending_seen": ["issue:operator-has-not-read"],
    }

    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 9)
    monkeypatch.setattr(
        pr_watch,
        "fetch_pr_view",
        lambda pr: (_green_view(headRefOid="abc123"), [], None),
    )
    monkeypatch.setattr(
        pr_watch,
        "fetch_check_details",
        lambda pr, **kw: pr_watch.CheckDetails([], "skipped"),
    )
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: original_state.copy())

    def _must_not_persist(*_args, **_kwargs):
        pytest.fail("--no-persist invoked persist_poll")

    monkeypatch.setattr(pr_watch, "persist_poll", _must_not_persist)

    assert pr_watch.main(["9", "--json", "--no-persist"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["head"] == "abc123"


@pytest.mark.parametrize(
    "mode",
    ["--mark-seen", "--record-review", "--assert-draft", "--assert-ready"],
)
def test_no_persist_refuses_state_changing_modes(
    mode: str, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_watch = _load_pr_watch()
    argv = ["9", "--no-persist", mode]
    if mode == "--record-review":
        argv.extend(["fallback:panel", "--head", "abc123"])

    with pytest.raises(SystemExit, match="2"):
        pr_watch.main(argv)
    assert "--no-persist is only valid with a plain poll" in capsys.readouterr().err


# What a `--no-persist` poll may write: the settle baseline and nothing else.
# `max_total_backend` rides with `max_total` because it names the transport that
# produced that count; nothing reads it.
_SETTLE_BASELINE_KEYS = ("head", "max_total", "max_total_backend", "settle_since")


def _iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def _poll_main_at(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    pr_watch: ModuleType,
    view: dict,
    now: datetime,
    *,
    no_persist: bool = True,
    inline: list[dict] | None = None,
) -> dict:
    """One real `main` poll at a pinned clock, against the REAL state file.

    Unlike `_poll_via_main`, nothing here stubs `load_state` or `save_state`: the
    subject is what a poll leaves on disk for the NEXT poll, so the file has to
    be real. Only the network reads and the clock are pinned.
    """
    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 9)
    monkeypatch.setattr(
        pr_watch, "fetch_pr_view", lambda pr: (view, list(inline or []), None)
    )
    monkeypatch.setattr(
        pr_watch,
        "fetch_check_details",
        lambda pr, **kw: pr_watch.CheckDetails([], "skipped"),
    )
    real_build = getattr(pr_watch, "_real_build_report", pr_watch.build_report)
    pr_watch._real_build_report = real_build
    monkeypatch.setattr(
        pr_watch, "build_report", lambda *a, **kw: real_build(*a, **{**kw, "now": now})
    )
    argv = ["9", "--json"] + (["--no-persist"] if no_persist else [])
    assert pr_watch.main(argv) == 0
    return json.loads(capsys.readouterr().out)


def _write_state(pr_watch: ModuleType, state: dict) -> None:
    pr_watch.save_state(9, state)


def test_no_persist_on_a_fresh_state_records_only_the_settle_baseline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """(1) A cockpit that only ever polls with `--no-persist` must still start
    the settle clock, or the gate reports `no settle baseline recorded` forever
    — observed live on 2026-10-14, a PR green, reviewed and CLEAN, never
    mergeable until some session ran a plain poll.

    And it must start ONLY that clock: no `seen`, no `pending_seen` (which
    `--mark-seen` would promote), no `bot_pending_since`."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path / "watch-state")
    now = datetime(2026, 10, 14, 9, 0, tzinfo=timezone.utc)
    view, inline, _seen = _three_comment_view(pr_watch)

    report = _poll_main_at(monkeypatch, capsys, pr_watch, view, now, inline=inline)

    assert report["all_seen_keys"], "the fixture must offer keys that could be acked"
    written = pr_watch.load_state(9)
    assert set(written) == set(_SETTLE_BASELINE_KEYS), sorted(written)
    assert written["head"] == "abc123"
    assert written["max_total"] == 1
    assert written["settle_since"] == {"head": "abc123", "at": _iso(now), "total": 1}
    assert pr_watch.read_settle_since(written, "abc123") == (_iso(now), 1)
    assert "seen" not in written and "pending_seen" not in written
    assert "bot_pending_since" not in written
    # The first observation is not itself settled: it only starts the clock.
    assert report["rollup_settled"] is False


def test_two_no_persist_polls_across_the_grace_window_settle_the_gate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """(2) The live failure, end to end through `main`: a PR with green CI, a
    receipt for its head and a CLEAN merge state, polled ONLY with
    `--no-persist`. The first poll starts the clock; a second one past
    `settle_grace_minutes`, at the same check count, opens the gate.

    Also pins the other direction: a second poll INSIDE the grace window does
    not open it, so recording the baseline from a `--no-persist` poll cannot make a
    PR mergeable sooner than a plain poll would."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path / "watch-state")
    receipt = {"head": "abc123", "source": "fallback:panel"}
    _write_state(pr_watch, {"review_receipt": receipt})
    view = _green_view(headRefOid="abc123")
    grace = pr_watch._SETTLE_GRACE_MINUTES
    first_seen = datetime(2026, 10, 14, 9, 0, tzinfo=timezone.utc)

    first = _poll_main_at(monkeypatch, capsys, pr_watch, view, first_seen)
    assert first["mergeable"] is False
    assert any("no settle baseline recorded" in b for b in first["merge_blockers"])

    early = _poll_main_at(
        monkeypatch, capsys, pr_watch, view, first_seen + timedelta(minutes=grace / 2)
    )
    assert early["rollup_settled"] is False
    assert early["mergeable"] is False, "a --no-persist poll settled inside the grace"

    later = first_seen + timedelta(minutes=grace + 1)
    second = _poll_main_at(monkeypatch, capsys, pr_watch, view, later)
    assert second["settle_age_minutes"] == pytest.approx(grace + 1)
    assert second["rollup_settled"] is True
    assert second["merge_blockers"] == []
    assert second["mergeable"] is True
    # The receipt it merged on is the one on disk, untouched by either poll.
    assert pr_watch.load_state(9)["review_receipt"] == receipt


def test_no_persist_leaves_the_seen_set_pending_slot_and_clocks_alone(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """(3) Recording the baseline must not overwrite what a persisting poll and
    `--mark-seen` own. The pending slot is the sharp one: if a `--no-persist`
    poll replaced it with its own `all_seen_keys`, the next `--mark-seen` would
    acknowledge comments the operator never saw reported (#354)."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path / "watch-state")
    view, inline, seen = _three_comment_view(pr_watch)
    prior = {
        "seen": sorted(seen),
        "pending_seen": ["issue:the-last-persisting-poll-reported-this"],
        "bot_pending_since": {"head": "abc123", "bots": {"coderabbit": _ago_iso(3)}},
        "review_receipt": {"head": "abc123", "source": "fallback:panel"},
        "review_rounds": [{"head": "abc123"}],
        "head": "abc123",
        "max_total": 1,
    }
    _write_state(pr_watch, prior)
    now = datetime.now(timezone.utc)

    report = _poll_main_at(monkeypatch, capsys, pr_watch, view, now, inline=inline)

    after = pr_watch.load_state(9)
    assert after["settle_since"] == {"head": "abc123", "at": _iso(now), "total": 1}
    for key, value in prior.items():
        assert after[key] == value, f"--no-persist rewrote {key!r}"
    assert set(report["all_seen_keys"]) != set(prior["pending_seen"])
    # And the ack that follows covers the last PERSISTING poll, not this one.
    assert pr_watch.mark_seen(9)["marked_seen_keys"] == prior["pending_seen"]


def test_no_persist_resets_the_stamp_on_a_head_change_as_a_plain_poll_does(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """(4) A push restarts the clock (#39): a long-settled stamp for the old head
    must not survive into the new one, and `max_total` resets to the new
    commit's count. Driven twice from the same prior state — once with
    `--no-persist`, once as a plain poll — and the baselines must be identical,
    which is the claim that this path computes it "exactly as a plain poll"."""
    pr_watch = _load_pr_watch()
    prior = {
        "head": "old111",
        "max_total": 5,
        "settle_since": {"head": "old111", "at": _ago_iso(600.0), "total": 5},
    }
    view = _green_view(headRefOid="abc123")
    now = datetime.now(timezone.utc)
    written: dict[str, dict] = {}
    for label, no_persist in (("no-persist", True), ("plain", False)):
        monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path / label)
        _write_state(pr_watch, prior)
        report = _poll_main_at(
            monkeypatch, capsys, pr_watch, view, now, no_persist=no_persist
        )
        assert report["head_changed"] is True
        assert report["rollup_settled"] is False
        written[label] = pr_watch.load_state(9)

    baseline = {k: written["no-persist"].get(k) for k in _SETTLE_BASELINE_KEYS}
    assert baseline["head"] == "abc123"
    assert baseline["max_total"] == 1, "max_total kept the old head's count"
    assert baseline["settle_since"] == {"head": "abc123", "at": _iso(now), "total": 1}
    assert baseline == {k: written["plain"].get(k) for k in _SETTLE_BASELINE_KEYS}


def test_no_persist_does_not_rewrite_an_unchanged_baseline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A cockpit polls every minute. Once the stamp is on disk and the rollup
    holds still, the baseline it would write equals the stored one, so the
    save function must not be called. Comparing final bytes alone would miss
    rewriting identical JSON."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path / "watch-state")
    view = _green_view(headRefOid="abc123")
    first_seen = datetime(2026, 10, 14, 9, 0, tzinfo=timezone.utc)
    _poll_main_at(monkeypatch, capsys, pr_watch, view, first_seen)
    before = (pr_watch.STATE_DIR / "9.json").read_bytes()

    def unexpected_save(*args: object) -> None:
        pytest.fail("unchanged baseline called save_state")

    monkeypatch.setattr(pr_watch, "save_state", unexpected_save)
    _poll_main_at(
        monkeypatch, capsys, pr_watch, view, first_seen + timedelta(minutes=1)
    )

    assert (pr_watch.STATE_DIR / "9.json").read_bytes() == before


@pytest.mark.parametrize(
    ("truncate", "error_type"), [(False, PermissionError), (True, OSError)]
)
def test_no_persist_failed_write_blocks_an_otherwise_authorized_poll(
    truncate: bool,
    error_type: type[OSError],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Even a diagnostic-only refresh can damage the receipt on disk.

    Pin refusal before opening and after truncating the state file; both must
    invalidate the report that was authorized from the pre-write evidence.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path / "watch-state")
    now = datetime(2026, 10, 14, 9, 0, tzinfo=timezone.utc)
    view = _green_view(headRefOid="abc123")
    prior = {
        "head": "abc123",
        "max_total": 1,
        "settle_since": {
            "head": "abc123",
            "at": _iso(now - timedelta(minutes=pr_watch._SETTLE_GRACE_MINUTES + 1)),
            "total": 1,
        },
        "review_receipt": {"head": "abc123", "source": "fallback:panel"},
    }
    _write_state(pr_watch, prior)

    def failed_save(pr: int, state: dict) -> None:
        if truncate:
            pr_watch._seen_path(pr).write_text("", encoding="utf-8")
        raise error_type("simulated baseline write failure")

    monkeypatch.setattr(pr_watch, "save_state", failed_save)
    report = _poll_main_at(monkeypatch, capsys, pr_watch, view, now)

    assert report["checks"]["all_green"] is True
    assert report["converged"] is True
    assert report["rollup_settled"] is True
    assert report["review_evidence"]["valid"] is True
    assert report["mergeable"] is False
    assert report["done"] is False
    assert report["merge_blockers"] == [
        "could not record the settle baseline; recheck watch state before merging"
    ]
    assert pr_watch.load_state(9) == ({} if truncate else prior)


@pytest.mark.parametrize(
    "failure", ["malformed", "non-object", "empty", "invalid-utf8", "missing", "read-denied"]
)
def test_no_persist_refuses_authorization_when_state_is_lost_after_initial_read(
    failure: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The initial receipt and clock authorize; the late re-read must not.

    Exercise the transition through main, rather than beginning with corrupt
    state and obtaining a report that was already blocked.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path / "watch-state")
    now = datetime(2026, 10, 14, 9, 0, tzinfo=timezone.utc)
    prior = {
        "head": "abc123",
        "max_total": 1,
        "max_total_backend": "gh",
        "settle_since": {
            "head": "abc123",
            "at": _iso(now - timedelta(minutes=pr_watch._SETTLE_GRACE_MINUTES + 1)),
            "total": 1,
        },
        "review_receipt": {"head": "abc123", "source": "fallback:panel"},
    }
    _write_state(pr_watch, prior)
    path = pr_watch._seen_path(9)
    original = path.read_bytes()
    real_build = pr_watch.build_report
    real_read = Path.read_text
    late_read = False

    def read_text(target: Path, *args: object, **kwargs: object) -> str:
        if failure == "read-denied" and late_read and target == path:
            raise PermissionError("late state read refused")
        return real_read(target, *args, **kwargs)

    def authorized_then_lost(*args: object, **kwargs: object) -> dict:
        nonlocal late_read
        report = real_build(*args, **kwargs)
        assert report["mergeable"] is True, "fixture never reached authorized state"
        if failure == "malformed":
            path.write_text("{not json", encoding="utf-8")
        elif failure == "non-object":
            path.write_text("[]", encoding="utf-8")
        elif failure == "empty":
            path.write_text("", encoding="utf-8")
        elif failure == "invalid-utf8":
            path.write_bytes(b"\xff")
        elif failure == "missing":
            path.unlink()
        late_read = True
        return report

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(pr_watch, "_real_build_report", authorized_then_lost, raising=False)
    report = _poll_main_at(monkeypatch, capsys, pr_watch, _green_view(), now)

    assert report["mergeable"] is False
    assert report["done"] is False
    assert report["merge_blockers"]
    expected = {
        "malformed": b"{not json",
        "non-object": b"[]",
        "empty": b"",
        "invalid-utf8": b"\xff",
        "read-denied": original,
    }
    if failure == "missing":
        assert not path.exists(), "lost evidence was replaced with a stale clock"
    else:
        assert path.read_bytes() == expected[failure], "unreadable state was overwritten"


@pytest.mark.parametrize("existing", [False, True])
def test_rest_no_persist_cannot_contaminate_the_gh_settle_baseline(
    existing: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Keep REST observations out of gh's monotone count, without resetting it.

    A fresh REST read creates no file. Against a settled gh baseline, a larger
    REST rollup must leave the file byte-identical, so gh remains authorized.
    """
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path / "watch-state")
    now = datetime(2026, 10, 14, 9, 0, tzinfo=timezone.utc)
    path = pr_watch._seen_path(9)
    if existing:
        _write_state(pr_watch, {
            "head": "abc123",
            "max_total": 1,
            "max_total_backend": "gh",
            "settle_since": {
                "head": "abc123",
                "at": _iso(now - timedelta(minutes=pr_watch._SETTLE_GRACE_MINUTES + 1)),
                "total": 1,
            },
            "seen": ["previously-acknowledged"],
            "pending_seen": ["last-persisting-poll"],
            "review_receipt": {"head": "abc123", "source": "fallback:panel"},
        })
        before = path.read_bytes()
    view = _green_view()
    view["statusCheckRollup"].append({
        "__typename": "CheckRun", "name": "rest-extra", "status": "COMPLETED",
        "conclusion": "SUCCESS",
    })
    monkeypatch.setattr(pr_watch, "_active_backend_name", lambda: "rest")
    rest = _poll_main_at(monkeypatch, capsys, pr_watch, view, now)
    assert rest["backend"] == "rest"
    assert rest["checks"]["total"] == 2
    assert rest["mergeable"] is False
    if existing:
        assert path.read_bytes() == before
        monkeypatch.setattr(pr_watch, "_active_backend_name", lambda: "gh")
        gh = _poll_main_at(monkeypatch, capsys, pr_watch, _green_view(), now)
        assert gh["checks"]["total"] == 1
        assert gh["max_total"] == 1
        assert gh["settling"] is False
        assert gh["rollup_settled"] is True
        assert gh["mergeable"] is True
    else:
        assert not path.exists()


@pytest.mark.parametrize("content", ["{not json", "[1, 2]", ""])
def test_no_persist_never_overwrites_an_unreadable_state_file(
    content: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`load_state` reads a corrupt file as {}. A plain poll then overwrites it;
    a `--no-persist` poll must not, because whatever it replaced — a seen-set,
    a receipt — is something this poll could not see. Fail closed: no baseline
    is recorded, so the gate stays shut, and the file is left for a human."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path / "watch-state")
    pr_watch.STATE_DIR.mkdir(parents=True)
    path = pr_watch.STATE_DIR / "9.json"
    path.write_text(content, encoding="utf-8")

    report = _poll_main_at(
        monkeypatch, capsys, pr_watch, _green_view(), datetime.now(timezone.utc)
    )

    assert path.read_text(encoding="utf-8") == content
    assert report["mergeable"] is False


def test_no_persist_records_nothing_for_a_report_without_a_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No head, no baseline: a stamp scoped to `None` is one `read_settle_since`
    refuses, and writing `head: null` would erase the false-settle guard's
    input for the next poll."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path / "watch-state")
    report = pr_watch.build_report(
        _green_view(headRefOid=None),
        [],
        set(),
        check_details=pr_watch.CheckDetails([], "skipped"),
    )

    assert pr_watch.persist_settle_baseline(9, report) is False
    assert not (pr_watch.STATE_DIR / "9.json").exists()


def _three_comment_view(pr_watch: ModuleType) -> tuple[dict, list[dict], set[str]]:
    """One acknowledged issue comment, one noise review, one bodyless
    CHANGES_REQUESTED review, and one fresh inline finding.

    Returns the view, the inline list, and the `seen` set that acknowledges the
    first comment by its occurrence-and-content token.
    """
    acked = {"id": "IC_1", "author": {"login": "reviewer"}, "body": "Fixed upstream."}
    acked["authorAssociation"] = "COLLABORATOR"
    noise = {
        "id": "PRR_1",
        "authorAssociation": "NONE",
        "author": {"login": "coderabbitai"},
        "body": "<!-- walkthrough_start --> walkthrough",
        "state": "COMMENTED",
    }
    # The fixture is only worth something while the engine calls this noise.
    assert pr_watch.is_noise(noise["body"], author="coderabbitai")
    bodyless = {"id": "PRR_2", "author": {"login": "maintainer"}, "body": "",
                "state": "CHANGES_REQUESTED"}
    fresh = {
        "id": 77,
        "author_association": "CONTRIBUTOR",
        "user": {"login": "reviewer"},
        "body": "This guard fails open.",
        "path": "scripts/pr_watch.py",
        "line": 12,
    }
    view = _green_view(comments=[acked], reviews=[noise, bodyless])
    return view, [fresh], {pr_watch._ack_key("issue", acked)}


def test_all_comments_reports_what_seen_noise_and_empty_bodies_hide() -> None:
    """`new_comments` is the watch loop's view: filtered by this PR's
    acknowledgements and by the noise markers, and `collect_comments` skips a
    review with no body. `session-start` must judge review evidence without any
    of those filters (#663), so `all_comments` carries every comment and review
    submission, with each review's `state`, and carries no acknowledgement or
    noise field beside it (#569)."""
    pr_watch = _load_pr_watch()
    view, inline, seen = _three_comment_view(pr_watch)

    report = pr_watch.build_report(view, inline, seen, include_all_comments=True)

    assert [c["body"] for c in report["new_comments"]] == ["This guard fails open."]
    assert report["new_comments"][0]["author_association"] == "CONTRIBUTOR"
    assert report["all_comments"] == [
        {"kind": "issue", "author": "reviewer", "author_association": "COLLABORATOR", "path": None, "line": None,
         "state": None, "body": "Fixed upstream."},
        {"kind": "review", "author": "coderabbitai", "author_association": "NONE", "path": None, "line": None,
         "state": "COMMENTED", "body": "<!-- walkthrough_start --> walkthrough"},
        {"kind": "review", "author": "maintainer", "author_association": "UNKNOWN", "path": None, "line": None,
         "state": "CHANGES_REQUESTED", "body": ""},
        {"kind": "inline", "author": "reviewer", "author_association": "CONTRIBUTOR", "path": "scripts/pr_watch.py",
         "line": 12, "state": None, "body": "This guard fails open."},
    ]
    # Opt-in: the watch loop's report does not grow by every comment's body.
    assert "all_comments" not in pr_watch.build_report(view, inline, seen)


def test_comment_authority_comes_from_forge_metadata_on_every_surface() -> None:
    watch = _load_pr_watch()
    body = "OWNER: please review"
    issue = {"id": "IC_2", "body": body, "author": {"login": "owner"}, "authorAssociation": "NONE"}
    review = {"id": "PRR_3", "body": body, "user": {"login": "member"}, "author_association": "MEMBER"}
    inline = {"id": 88, "body": body, "author_association": ["OWNER"]}
    report = watch.build_report(_green_view(comments=[issue], reviews=[review]), [inline], set(),
                                include_all_comments=True)
    for field in ("new_comments", "all_comments"):
        assert {c["kind"]: c["author_association"] for c in report[field]} == {
            "issue": "NONE", "review": "MEMBER", "inline": "UNKNOWN",
        }


def test_all_comments_keeps_an_outdated_inline_comments_line() -> None:
    """GitHub reports an inline comment on an outdated diff with `line: null` and
    the line it was made on as `original_line`. `all_comments` keeps that line, as
    `collect_comments` does. A comment whose anchor moved carries both, and its
    current `line` wins."""
    pr_watch = _load_pr_watch()
    outdated = {"id": 78, "user": {"login": "reviewer"}, "body": "Outdated finding.",
                "path": "scripts/pr_watch.py", "line": None, "original_line": 7}
    moved = {"id": 79, "user": {"login": "reviewer"}, "body": "Moved finding.",
             "path": "scripts/pr_watch.py", "line": 12, "original_line": 9}

    entries = pr_watch.all_comments(_green_view(), [outdated, moved])

    assert [(e["path"], e["line"]) for e in entries] == [
        ("scripts/pr_watch.py", 7),
        ("scripts/pr_watch.py", 12),
    ]


def test_all_comments_through_main_acknowledges_nothing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The form `session-start` runs: `--json --no-persist --all-comments`. It
    reads the PR's existing acknowledgements, reports past them, and acknowledges
    nothing: the only state it may write is the settle baseline, which is an
    observation-timing fact (see `persist_settle_baseline`), never a seen or
    pending key."""
    pr_watch = _load_pr_watch()
    state_dir = tmp_path / "watch-state"
    monkeypatch.setattr(pr_watch, "STATE_DIR", state_dir)
    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 9)
    view, inline, seen = _three_comment_view(pr_watch)
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {"seen": sorted(seen)})
    monkeypatch.setattr(pr_watch, "fetch_pr_view", lambda pr: (view, inline, None))
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "skipped")
    )

    assert pr_watch.main(["9", "--json", "--no-persist", "--all-comments"]) == 0
    report = json.loads(capsys.readouterr().out)

    assert len(report["new_comments"]) == 1
    assert [c["kind"] for c in report["all_comments"]] == [
        "issue", "review", "review", "inline"
    ]
    written = json.loads((state_dir / "9.json").read_text(encoding="utf-8"))
    assert set(written) == set(_SETTLE_BASELINE_KEYS), (
        f"--no-persist wrote more than the settle baseline: {sorted(written)}"
    )


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["9", "--all-comments"], "--all-comments is only valid with --json"),
        (["9", "--json", "--all-comments", "--mark-seen"],
         "--all-comments is only valid with a plain poll"),
        (["9", "--json", "--all-comments", "--assert-ready"],
         "--all-comments is only valid with a plain poll"),
        (["9", "--json", "--all-comments", "--record-review", "fallback:panel",
          "--head", "abc123"],
         "--all-comments is only valid with a plain poll"),
    ],
)
def test_all_comments_refuses_outside_a_json_plain_poll(
    argv: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_watch = _load_pr_watch()

    with pytest.raises(SystemExit, match="2"):
        pr_watch.main(argv)
    assert message in capsys.readouterr().err


def test_the_report_names_which_backend_produced_it() -> None:
    """`persist_poll` needs it to scope the settle baseline, so it has to be in
    the report rather than recomputed at persist time."""
    pr_watch = _load_pr_watch()  # loader pins gh

    report = pr_watch.build_report(
        _green_view(), [], set(), check_details=pr_watch.CheckDetails([], "skipped")
    )
    assert report["backend"] == "gh"
    state = pr_watch.persist_poll(4242, report, set())
    assert state["max_total_backend"] == "gh"


def test_a_redirect_cannot_carry_the_token_off_host() -> None:
    """urllib follows 3xx internally and carries `headers=` across it, so
    validating the URL the engine CHOSE proves nothing about where the token
    lands. Verified against the stdlib: only content-length/content-type are
    stripped on redirect, so Authorization survives.

    Before this transport existed no GitHub token left the process at all — `gh`
    owned its auth — so this exposure is the transport's to close.
    """
    pr_watch = _load_pr_watch()
    handler = pr_watch._ApiOnlyRedirectHandler()

    with pytest.raises(RuntimeError, match="refusing to send a GitHub token"):
        handler.redirect_request(
            urllib.request.Request("https://api.github.com/repos/o/r/pulls/1"),
            None, 302, "Found", {}, "https://evil.example.com/steal",
        )

    # The opener the engine actually uses must have the handler installed.
    assert any(
        isinstance(h, pr_watch._ApiOnlyRedirectHandler) for h in pr_watch._opener.handlers
    ), "the checked handler is not wired into the opener `_http_get` uses"


def test_a_non_default_port_is_not_the_github_api() -> None:
    """A server-supplied `Link` naming api.github.com:8443 is not the API."""
    pr_watch = _load_pr_watch()

    assert pr_watch._check_api_url("https://api.github.com/x")
    assert pr_watch._check_api_url("https://api.github.com:443/x")
    with pytest.raises(RuntimeError, match="refusing to send a GitHub token"):
        pr_watch._check_api_url("https://api.github.com:8443/x")


def test_the_page_ceiling_itself_is_pinned() -> None:
    """The last remaining wedge bound, and nothing asserted it: every pagination
    test passes `max_pages=` explicitly, so raising the module constant left the
    suite green. Measured consequence of doing so on a cyclic `Link`: >500,000
    requests and still climbing.
    """
    pr_watch = _load_pr_watch()

    assert pr_watch._REST_MAX_PAGES == 20, (
        "the default page ceiling is the only bound on a cyclic Link header; "
        "changing it is a deliberate act that should fail this test"
    )


def test_malformed_list_elements_do_not_crash_the_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_http_get_all` proves the RESPONSE is a list; a hostile element inside it
    still reached `.get`. `build_report` runs outside `main`'s try, so that exits
    1 with a traceback rather than `error: …` — on the path that runs every round.
    """
    pr_watch = _load_pr_watch()

    view = {
        "number": 9,
        "state": "OPEN",
        "headRefOid": "h",
        "statusCheckRollup": [],
        "reviews": ["hostile-string", {"user": {"login": "x"}, "body": "real"}],
        "comments": [None, 42, {"id": 1, "user": {"login": "y"}, "body": "also real"}],
    }
    comments = pr_watch.collect_comments(view, ["a-string", {"id": 2, "body": "inline"}])
    bodies = sorted(c["body"] for c in comments)
    assert bodies == ["also real", "inline", "real"], bodies

    # And a non-dict `output` on a check run must not crash the row shaping.
    rows = pr_watch._rest_check_rows(
        [{"name": "c", "status": "completed", "conclusion": "success", "output": "rate limited"}], []
    )
    assert rows[0]["description"] == ""


def test_a_non_dict_head_is_rejected_not_dereferenced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`(pr_data.get("head") or {}).get("sha")` passes a STRING through the
    truthiness test and then raises AttributeError out of `rest_pr_view`."""
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    monkeypatch.setattr(
        pr_watch, "_http_get", lambda url, token, **_kw: ({"number": 9, "head": "deadbee"}, None)
    )
    monkeypatch.setattr(pr_watch, "_http_get_all", lambda url, token, **_kw: [])

    with pytest.raises(RuntimeError, match="no usable head SHA"):
        pr_watch.fetch_pr_view(9)


def test_the_rest_field_mappings_that_feed_merge_blockers_are_pinned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`isDraft`, `mergeStateStatus` and `baseRefName` each feed a merge blocker or
    a `dev_session.sh` cross-check, and all three were unpinned — inert only
    because the REST bound makes `mergeable` false regardless. Issue #94's plan to
    lift that bound would make three untested mappings load-bearing at once.
    """
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    monkeypatch.setattr(
        pr_watch,
        "_http_get",
        lambda url, token, **_kw: (
            {
                "number": 9,
                "state": "open",
                "draft": True,
                "comments": 0,
                "review_comments": 0,
                "base": {"ref": "release"},
                "mergeable_state": "blocked",
                "head": {"sha": "h"},
            },
            None,
        ),
    )
    monkeypatch.setattr(pr_watch, "_http_get_all", lambda url, token, **_kw: [])
    monkeypatch.setattr(pr_watch, "_http_get_all_wrapped", lambda url, token, key, **_kw: [])

    view, _, _ = pr_watch.fetch_pr_view(9)
    assert view["isDraft"] is True
    assert view["mergeStateStatus"] == "BLOCKED"
    assert view["baseRefName"] == "release"

    report = pr_watch.build_report(
        view, [], set(), check_details=pr_watch.CheckDetails([], "skipped")
    )
    assert any("draft" in b.lower() for b in report["merge_blockers"])
    assert any("BLOCKED" in b for b in report["merge_blockers"])
    assert report["base"] == "release"


def test_a_malformed_check_field_cannot_wedge_the_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The `gh` CLI applies a schema, so these fields always arrive as strings.
    REST hands raw JSON to `summarize_checks`/`summarize_review_bots`, which call
    `.strip()` and `.lower()` on them — so a dict-valued `name` or `output.title`
    raised AttributeError out of `build_report`, which runs OUTSIDE `main`'s try.

    The wedge is the point: the raise precedes `persist_poll`, so no state is
    written and every later poll repeats it. One malformed field, and that PR's
    watch loop is stuck with no ageing-out and no override.
    """
    pr_watch = _load_pr_watch()

    rows = pr_watch._rest_check_rows(
        [
            {
                "name": {"a": 1},
                "status": "completed",
                "conclusion": ["success"],
                "output": {"title": {"nested": "Review rate limited"}},
                "started_at": {"t": 1},
            }
        ],
        [{"context": 42, "state": {"s": 1}, "description": ["x"], "created_at": ""}],
    )

    # Every field a downstream pure function will call a string method on.
    for row in rows:
        for field in ("name", "state", "bucket", "description", "startedAt"):
            assert isinstance(row[field], str), (field, row)

    # And end to end: the two consumers must not raise.
    assert pr_watch.summarize_checks(rows)["all_green"] is False
    pr_watch.summarize_review_bots(rows, [], now=NOW)

    # A dict description must NOT be stringified into the outage matchers — that
    # would let `{'nested': 'Review rate limited'}` read as a real rate-limit.
    assert rows[0]["description"] == ""

    report = pr_watch.build_report(
        {
            "number": 9, "state": "OPEN", "headRefOid": "h",
            "statusCheckRollup": rows, "reviews": [], "comments": [],
        },
        [], set(), check_details=pr_watch.CheckDetails(rows, "ok"),
    )
    assert report["merge_blockers"] is not None  # it got this far without raising


def test_our_own_clock_wins_over_the_checks_stamp() -> None:
    """A 13-line comment argues for this precedence and nothing tested it; a review
    lens inverted it and the whole suite stayed green.

    Demonstrated permissive when inverted: an observed clock 1 minute old plus a
    bot check started 45m ago gives `blocking: True` with our clock and
    `cancelled_by: grace` with the check's — #19's merge blocker gone. Preferring
    the check's stamp also lets the age REGRESS, which makes `merge_blockers`
    non-monotonic in wall-clock time.
    """
    pr_watch = _load_pr_watch()

    detail = _bot_check(state="PENDING", bucket="pending", startedAt=_minutes_ago(45))
    result = pr_watch.summarize_review_bots(
        [detail], [], now=NOW, pending_since={"coderabbit": _minutes_ago(1)}
    )
    assert result["pending"], "the bot should still be pending"
    entry = result["pending"][0]
    assert entry["age_source"] == "observed", "the check's stamp displaced our clock"
    assert entry["age_minutes"] == 1.0
    assert entry["blocking"] is True
    assert result["blockers"] != []


def test_a_check_row_carrying_neither_bucket_nor_state_reads_as_pending() -> None:
    """`_check_is_pending`'s docstring calls this fail-closed and deliberate — "a
    truncated row whose name matches a bot holds the merge gate for the grace
    window rather than waving it through" — and replacing it with `return False`
    passed the suite."""
    pr_watch = _load_pr_watch()

    assert pr_watch._check_is_pending({"name": "CodeRabbit"}) is True
    assert pr_watch._check_is_pending({"name": "CodeRabbit", "bucket": ""}) is True
    assert pr_watch._check_is_pending({"name": "CodeRabbit", "state": ""}) is True
    # And a genuinely terminal row still reads as finished.
    assert pr_watch._check_is_pending({"name": "CodeRabbit", "state": "SUCCESS"}) is False
    assert pr_watch._check_is_pending({"name": "CodeRabbit", "bucket": "pass"}) is False


# --------------------------------------------------------------------------- #
# review evidence on the PR itself: the disposition comment (#604) and the
# verification stamp's revision (#603). Both REPORT and neither gates, so every
# test here that asserts a finding also asserts the gate did not move.
# --------------------------------------------------------------------------- #

# Real 40-hex SHAs. `_green_view`'s `abc123` is below the seven-character floor
# `_sha_covers` enforces, so a fixture using it could never match a stamp or a
# disposition marker and every test here would pass for the wrong reason.
HEAD_SHA = "01fc4e7c9ff4c0c2e6827f3d016694bdaebcb91e"
OLDER_SHA = "679b197efc24e31a66e94f6d52b6b3e5f2a47855"


def _reviewed_view(pr_watch: ModuleType, **overrides):
    """A green, receipt-backed view at ``HEAD_SHA`` — the state #604 is about."""
    view = _green_view(headRefOid=HEAD_SHA, reviewDecision="")
    view.update(overrides)
    return view


def _reviewed_report(pr_watch: ModuleType, view: dict, **kwargs):
    return pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={"head": HEAD_SHA, "source": "fallback:panel"},
        **_settled(view),
        **kwargs,
    )


def _finding(report: dict, kind: str) -> dict | None:
    return next(
        (f for f in report["evidence_findings"] if f["kind"] == kind),
        None,
    )


def _issue_comment(body: str, author: str = "topij") -> dict:
    return {"id": f"IC_{abs(hash(body))}", "author": {"login": author}, "body": body}


def test_a_receipt_with_no_disposition_comment_is_reported_but_gates_nothing() -> None:
    """PR #665's exact shape: a `fallback:panel` receipt at the merged head, five
    panel rounds' worth of findings, and no comment on the PR carrying any of it.

    The receipt lives in gitignored `state/pr-watch/<n>.json`, so after the merge
    the review is unrecoverable. Reporting it is the whole of #604's cheap half —
    and it must stay reporting: blocking here would refuse a merge the gate has
    correctly authorized, over prose.
    """
    pr_watch = _load_pr_watch()

    report = _reviewed_report(pr_watch, _reviewed_view(pr_watch))

    finding = _finding(report, "review_disposition_missing")
    assert finding is not None
    assert finding["head"] == HEAD_SHA
    assert finding["source"] == "fallback:panel"
    assert report["mergeable"] is True
    assert report["converged"] is True
    assert not [b for b in report["merge_blockers"] if "disposition" in b]
    assert "no disposition comment" in pr_watch.render(report)


def test_a_disposition_comment_at_the_receipt_head_clears_the_report() -> None:
    pr_watch = _load_pr_watch()

    view = _reviewed_view(
        pr_watch,
        comments=[
            _issue_comment(
                f"<!-- pr-watch:disposition head={HEAD_SHA} -->\n"
                "## Review disposition\n\nadversarial: nothing outstanding."
            )
        ],
    )
    report = _reviewed_report(pr_watch, view)

    assert _finding(report, "review_disposition_missing") is None


def test_a_disposition_comment_for_another_head_does_not_count() -> None:
    """The hostile case the check exists for. A round ran, its disposition was
    posted, and then the PR was pushed to — so the disposition on the PR
    describes a diff that is no longer the one being merged. Matching on the
    heading alone (or on "some disposition exists") reads that as covered."""
    pr_watch = _load_pr_watch()

    view = _reviewed_view(
        pr_watch,
        comments=[
            _issue_comment(
                f"<!-- pr-watch:disposition head={OLDER_SHA} -->\n"
                "## Review disposition\n\nround 1: two findings, both fixed."
            )
        ],
    )
    report = _reviewed_report(pr_watch, view)

    assert _finding(report, "review_disposition_missing") is not None


def test_bot_coverage_evidence_is_not_asked_for_a_disposition() -> None:
    """On the `bot-coverage` route the reviewer's own review objects are already
    on the PR, so there is no off-PR evidence to report. Firing here would put a
    permanent warning on every PR a real reviewer reviewed."""
    pr_watch = _load_pr_watch()

    view = _reviewed_view(
        pr_watch,
        reviews=[
            {
                "author": {"login": "coderabbitai"},
                "state": "APPROVED",
                "commit": {"oid": HEAD_SHA},
                "submittedAt": "2026-07-25T11:00:00Z",
                "body": "",
            }
        ],
    )
    report = pr_watch.build_report(view, [], set(), **_settled(view))

    assert report["review_evidence"]["route"] == "bot-coverage"
    assert _finding(report, "review_disposition_missing") is None


def test_a_marker_in_someone_elses_comment_does_not_silence_it() -> None:
    """The panel's adversarial finding, as a regression test.

    The first version of this change kept the engine's own comment out of
    `new_actionable` by matching its marker in any body. The marker is public,
    unauthenticated and documented in this repo — so any commenter could put it
    in front of a real finding and make that finding invisible to `converged`,
    which is what `dev_session.sh merge` gates on. GitHub's "quote reply" does it
    by accident: it copies the quoted body's HTML comments verbatim.
    """
    pr_watch = _load_pr_watch()

    view = _reviewed_view(
        pr_watch,
        comments=[
            _issue_comment(
                f"> <!-- pr-watch:disposition head={HEAD_SHA} -->\n"
                "> ## Review disposition\n\n"
                "This still crashes on an empty body — please fix before merging.",
                author="a-human-reviewer",
            )
        ],
    )
    report = _reviewed_report(pr_watch, view)

    assert [c["author"] for c in report["new_comments"]] == ["a-human-reviewer"]
    assert report["converged"] is False
    assert report["mergeable"] is False


def test_the_engines_own_disposition_is_acked_where_it_is_posted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole loop, because the halves are worthless apart.

    `--record-review --disposition` posts as the loop is finishing, so without an
    acknowledgement the next poll — the `--no-persist` act-time authorization
    poll included — reads the engine's own record as a fresh finding, drops
    `converged` and takes `mergeable` with it. The acknowledgement is written at
    post time, from the body the engine actually sent, which is why nothing has
    to recognise that comment by its text afterwards.
    """
    pr_watch = _load_pr_watch()
    posts: list[tuple[list[str], str | None]] = []
    _stub_gh_for_record(pr_watch, monkeypatch, tmp_path, posts=posts)

    pr_watch.record_review(
        9, "fallback:panel", HEAD_SHA, disposition="both lenses converged."
    )
    posted_body = json.loads(posts[0][1])["body"]
    seen = set(pr_watch.load_state(9)["seen"])

    view = _reviewed_view(
        pr_watch, comments=[{**_issue_comment(posted_body, author="the-recorder"),
                             "id": "IC_recorded"}]
    )
    report = pr_watch.build_report(
        view,
        [],
        seen,
        review_receipt={"head": HEAD_SHA, "source": "fallback:panel"},
        **_settled(view),
    )

    assert seen  # the ack exists at all
    assert report["new_comments"] == []
    assert report["converged"] is True
    assert report["mergeable"] is True
    # Acknowledged, not hidden: it is still in the comment set the next
    # `--mark-seen` would carry.
    assert report["all_comment_keys"] != []


def test_a_created_comment_with_no_usable_author_still_records_the_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No login on the create response means no ack key, and that must degrade
    toward noise rather than toward silence: the receipt is written, the comment
    surfaces on the next poll, and it is acked like any other. Keying on
    `_author`'s `"?"` placeholder instead would match every other authorless
    comment carrying the same text."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path)
    monkeypatch.setattr(
        pr_watch,
        "_gh_json",
        lambda _args: {"number": 9, "headRefOid": HEAD_SHA, "reviews": []},
    )
    monkeypatch.setattr(
        pr_watch,
        "fetch_check_details",
        lambda pr, **kw: pr_watch.CheckDetails([], "skipped"),
    )
    monkeypatch.setattr(
        pr_watch,
        "_gh",
        lambda args, *, timeout=60, stdin_text=None: json.dumps(
            {"html_url": "https://example.test/c/1", "id": 1,
             "node_id": "IC_recorded", "body": json.loads(stdin_text)["body"]}
        ),
    )

    report = pr_watch.record_review(
        9, "fallback:panel", HEAD_SHA, disposition="findings"
    )

    assert report["review_receipt"]["disposition_comment"] == "https://example.test/c/1"
    assert pr_watch.load_state(9).get("seen", []) == []


def _stub_gh_for_record(
    pr_watch: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    posts: list[tuple[list[str], str | None]],
    fail: bool = False,
):
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path)
    monkeypatch.setattr(
        pr_watch,
        "_gh_json",
        lambda _args: {"number": 9, "headRefOid": HEAD_SHA, "reviews": []},
    )
    monkeypatch.setattr(
        pr_watch,
        "fetch_check_details",
        lambda pr, **kw: pr_watch.CheckDetails([], "skipped"),
    )

    def fake_gh(args, *, timeout=60, stdin_text=None):
        posts.append((args, stdin_text))
        if fail:
            raise RuntimeError("gh api issues/9/comments failed (exit 1): could not post")
        # The shape the create endpoint actually returns, because the engine
        # reads the author back out of it to acknowledge its own comment.
        return json.dumps(
            {
                "html_url": "https://example.test/pr/9#issuecomment-1",
                "id": 1,
                "node_id": "IC_recorded",
                "user": {"login": "the-recorder"},
                "body": json.loads(stdin_text)["body"],
            }
        )

    monkeypatch.setattr(pr_watch, "_gh", fake_gh)


def test_record_review_posts_the_disposition_under_the_fixed_heading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The heading has to be fixed BY THE ENGINE for any check to exist. Reading
    this repository's own PRs on 2026-09-02 found a different hand-written
    heading on each one, which is why #604 could not be a check until the engine
    wrote the comment."""
    pr_watch = _load_pr_watch()
    posts: list[tuple[list[str], str | None]] = []
    _stub_gh_for_record(pr_watch, monkeypatch, tmp_path, posts=posts)

    report = pr_watch.record_review(
        9,
        "fallback:panel",
        HEAD_SHA,
        lenses="adversarial,correctness",
        disposition="adversarial: one HIGH on the gate, fixed. correctness: clean.",
    )

    (args, payload) = posts[0]
    assert args[0] == "api" and args[1:3] == ["--method", "POST"]
    assert args[3].endswith("/issues/9/comments")
    body = json.loads(payload)["body"]
    assert f"<!-- pr-watch:disposition head={HEAD_SHA} -->" in body
    assert "## Review disposition" in body
    assert "fallback:panel" in body
    assert "adversarial, correctness" in body
    assert "one HIGH on the gate, fixed" in body
    assert report["review_receipt"]["disposition_comment"].endswith("issuecomment-1")
    assert (
        pr_watch.load_state(9)["review_receipt"]["disposition_comment"]
        == "https://example.test/pr/9#issuecomment-1"
    )


def test_the_comment_the_engine_writes_is_the_one_it_reads_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The round trip, and the reason #604 asks one engine to do both halves. A
    writer and a reader that agree only by inspection drift the first time either
    is edited; here the posted body IS the fixture the poll consumes."""
    pr_watch = _load_pr_watch()
    posts: list[tuple[list[str], str | None]] = []
    _stub_gh_for_record(pr_watch, monkeypatch, tmp_path, posts=posts)

    pr_watch.record_review(
        9,
        "fallback:panel",
        HEAD_SHA,
        lenses="adversarial,correctness",
        disposition="both lenses converged; nothing outstanding.",
    )
    posted_body = json.loads(posts[0][1])["body"]

    view = _reviewed_view(
        pr_watch, comments=[{**_issue_comment(posted_body, author="the-recorder"),
                             "id": "IC_recorded"}]
    )
    report = _reviewed_report(pr_watch, view)

    assert _finding(report, "review_disposition_missing") is None
    # Only the marker round trip is this test's subject. Keeping the engine's own
    # comment out of `new_comments` is the `seen` ack's job and has its own test —
    # this report deliberately polls with an empty seen-set.


def test_a_failed_disposition_post_records_no_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fail closed. Persisting the receipt and warning about the comment opens the
    merge gate while the evidence the operator asked to publish is nowhere — the
    exact state #604 is filed about, reached by the flag meant to prevent it."""
    pr_watch = _load_pr_watch()
    posts: list[tuple[list[str], str | None]] = []
    _stub_gh_for_record(pr_watch, monkeypatch, tmp_path, posts=posts, fail=True)

    with pytest.raises(RuntimeError, match="could not post"):
        pr_watch.record_review(
            9, "fallback:panel", HEAD_SHA, disposition="findings and dispositions"
        )

    assert "review_receipt" not in pr_watch.load_state(9)
    assert pr_watch.load_state(9).get("seen", []) == []


def test_an_empty_disposition_is_refused_before_anything_is_posted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr_watch = _load_pr_watch()
    posts: list[tuple[list[str], str | None]] = []
    _stub_gh_for_record(pr_watch, monkeypatch, tmp_path, posts=posts)

    with pytest.raises(ValueError, match="--disposition must not be empty"):
        pr_watch.record_review(9, "fallback:panel", HEAD_SHA, disposition="   \n ")

    assert posts == []
    assert "review_receipt" not in pr_watch.load_state(9)


def test_recording_without_a_disposition_posts_nothing_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The flag is opt-in, so the pre-#604 invocation must keep working unchanged —
    an adopter's pinned command line does not suddenly start writing to their PR."""
    pr_watch = _load_pr_watch()
    posts: list[tuple[list[str], str | None]] = []
    _stub_gh_for_record(pr_watch, monkeypatch, tmp_path, posts=posts)

    report = pr_watch.record_review(9, "fallback:panel", HEAD_SHA)

    assert posts == []
    assert "disposition_comment" not in report["review_receipt"]
    assert "no disposition comment posted" in pr_watch.render_record_review(report)


def test_the_stdin_disposition_reaches_the_posted_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--disposition -` is public contract in two places — the module usage
    banner and the argparse help — and nothing exercised it. A panel lens gutted
    the `sys.stdin.read()` branch entirely and this file stayed green at 303
    passed, so a later edit swapping `.read()` for `.readline()` would have
    shipped a silently truncated disposition. Driven through `main()` rather than
    `record_review` because the branch under test is argv handling, and a caller
    piping findings is why the flag exists: a panel's disposition is multi-line
    prose that does not belong in an argv element.
    """
    pr_watch = _load_pr_watch()
    posts: list[tuple[list[str], str | None]] = []
    _stub_gh_for_record(pr_watch, monkeypatch, tmp_path, posts=posts)
    piped = "adversarial: one LOW, coverage gap, fixed.\ncorrectness: clean.\n"
    monkeypatch.setattr("sys.stdin", io.StringIO(piped))

    assert (
        pr_watch.main(
            [
                "9",
                "--record-review",
                "fallback:panel",
                "--head",
                HEAD_SHA,
                "--lenses",
                "adversarial,correctness",
                "--disposition",
                "-",
            ]
        )
        == 0
    )

    body = json.loads(posts[0][1])["body"]
    # Every line of the piped text, not merely its first — the truncation the
    # mutation above would have introduced passes a first-line-only assertion.
    assert "adversarial: one LOW, coverage gap, fixed." in body
    assert "correctness: clean." in body


def test_the_disposition_flag_is_only_valid_with_record_review(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pr_watch = _load_pr_watch()

    with pytest.raises(SystemExit):
        pr_watch.main(["9", "--disposition", "findings"])

    assert "--disposition is only valid with --record-review" in capsys.readouterr().err


def _record_review_argv(disposition: str) -> list[str]:
    return [
        "9",
        "--record-review",
        "fallback:panel",
        "--head",
        HEAD_SHA,
        "--disposition",
        disposition,
    ]


@pytest.mark.parametrize("which", ["file", "padded", "directory"])
def test_a_disposition_naming_an_existing_path_is_refused_before_anything_is_posted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    which: str,
) -> None:
    """#1013: on #937, #938 and #959 the report's path went where its contents
    were meant, and the path was posted verbatim as the public comment."""
    pr_watch = _load_pr_watch()
    posts: list[tuple[list[str], str | None]] = []
    _stub_gh_for_record(pr_watch, monkeypatch, tmp_path, posts=posts)
    report = tmp_path / "devkit-pr937-disposition.md"
    report.write_text("adversarial: clean.\n", encoding="utf-8")
    value = {
        "file": str(report),
        "padded": f" {report}\n",
        "directory": str(tmp_path),
    }[which]

    with pytest.raises(SystemExit):
        pr_watch.main(_record_review_argv(value))

    err = capsys.readouterr().err
    assert "names an existing path" in err
    assert "--disposition -" in err
    assert posts == []
    assert not (tmp_path / "9.json").exists(), "a refusal records no receipt"


def test_a_disposition_that_names_no_path_is_posted_as_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal is for a value naming a path, not for every literal value."""
    pr_watch = _load_pr_watch()
    posts: list[tuple[list[str], str | None]] = []
    _stub_gh_for_record(pr_watch, monkeypatch, tmp_path, posts=posts)

    assert pr_watch.main(_record_review_argv("adversarial: clean.")) == 0

    assert "adversarial: clean." in json.loads(posts[0][1])["body"]


def test_stdin_disposition_is_read_even_beside_a_file_named_dash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`-` means stdin, whatever the working directory holds."""
    pr_watch = _load_pr_watch()
    posts: list[tuple[list[str], str | None]] = []
    _stub_gh_for_record(pr_watch, monkeypatch, tmp_path, posts=posts)
    (tmp_path / "-").write_text("not the disposition\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO("correctness: clean.\n"))

    assert pr_watch.main(_record_review_argv("-")) == 0

    assert "correctness: clean." in json.loads(posts[0][1])["body"]


def test_a_body_stamp_naming_an_earlier_commit_is_reported_not_gated() -> None:
    """#596's reading: the body stamps the PR's FIRST commit, the merged head is
    several `fix:` commits later, and nothing compared them. Reported on the same
    footing as `bots_behind_head` — the merge stays authorized."""
    pr_watch = _load_pr_watch()

    view = _reviewed_view(
        pr_watch,
        body=f"**Verification.** `make test` at `{OLDER_SHA}` on 2026-09-02 printed "
        "`2405 passed`.",
    )
    report = _reviewed_report(pr_watch, view)

    finding = _finding(report, "verification_stamp_behind_head")
    assert finding is not None
    assert finding["stamped"] == [OLDER_SHA]
    assert finding["head"] == HEAD_SHA
    assert report["mergeable"] is True
    assert not [b for b in report["merge_blockers"] if "stamp" in b]
    assert "verification stamp" in pr_watch.render(report)


def test_a_body_stamping_the_head_reports_nothing() -> None:
    pr_watch = _load_pr_watch()

    view = _reviewed_view(
        pr_watch,
        body=f"`make test` at `{HEAD_SHA}` on 2026-09-02 printed `2405 passed`.",
    )

    assert _finding(_reviewed_report(pr_watch, view), "verification_stamp_behind_head") is None


def test_an_abbreviated_stamp_still_names_the_head() -> None:
    """Stamps are written abbreviated and `headRefOid` is full length, so an
    exact-equality comparison would report every correctly-stamped PR."""
    pr_watch = _load_pr_watch()

    view = _reviewed_view(
        pr_watch,
        body=f"`make test` at `{HEAD_SHA[:7]}` on 2026-09-02 printed `2405 passed`.",
    )

    assert _finding(_reviewed_report(pr_watch, view), "verification_stamp_behind_head") is None


def test_a_body_with_no_stamp_at_all_reports_no_mismatch() -> None:
    """An absent stamp is a different complaint (#600's shape) and not this one.
    Reporting it here would fire on every PR whose diff needs no run, which is
    how a report line becomes something its reader skims."""
    pr_watch = _load_pr_watch()

    view = _reviewed_view(
        pr_watch,
        body="Three Markdown documents. `make test` was not run; the diff is prose.",
    )

    assert _finding(_reviewed_report(pr_watch, view), "verification_stamp_behind_head") is None


def test_a_commit_named_without_a_date_is_not_a_stamp() -> None:
    """The false positive the date anchor exists to refuse. PR #665's body says a
    clone was "pinned at `3c06e70`" — a commit named in passing, claiming nothing
    about a run. A bare `at <sha>` matcher reports it and teaches its reader that
    this line is noise."""
    pr_watch = _load_pr_watch()

    view = _reviewed_view(
        pr_watch,
        body=f"Run against a kit clone pinned at `{OLDER_SHA}`, with `$REPO` bound.",
    )

    assert _finding(_reviewed_report(pr_watch, view), "verification_stamp_behind_head") is None


def test_a_stamp_posted_as_a_comment_at_the_head_satisfies_it() -> None:
    """#598 is the form that did it right: no stamp in the body, and a final
    comment at the merged head carrying the printed result. Reading the body
    alone would report the one PR in the batch that got this correct."""
    pr_watch = _load_pr_watch()

    view = _reviewed_view(
        pr_watch,
        body=f"`make test` at `{OLDER_SHA}` on 2026-08-26 printed `2126 passed`.",
        comments=[
            _issue_comment(
                f"Re-run at the merged head: `make test` at `{HEAD_SHA}` on "
                "2026-09-02 printed `2405 passed`."
            )
        ],
    )

    assert _finding(_reviewed_report(pr_watch, view), "verification_stamp_behind_head") is None


def test_a_stamp_naming_a_commit_that_is_not_on_this_pr_is_reported() -> None:
    """A sha nobody pushed here is still not the head, and the finding says so.
    The comparison is deliberately against `headRefOid` alone rather than against
    the commit list: "not the head" is the claim, and it holds for a typo, a sha
    from another branch, and a stamp taken in the wrong checkout alike."""
    pr_watch = _load_pr_watch()
    foreign = "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"

    view = _reviewed_view(
        pr_watch,
        body=f"`make test` at `{foreign}` on 2026-09-02 printed `2405 passed`.",
    )
    finding = _finding(_reviewed_report(pr_watch, view), "verification_stamp_behind_head")

    assert finding is not None
    assert finding["stamped"] == [foreign]


def test_one_stamp_at_the_head_among_several_is_enough() -> None:
    """#659 carries three stamps for three different commands. The question is
    whether THIS head was verified, not whether every stamp names it."""
    pr_watch = _load_pr_watch()

    view = _reviewed_view(
        pr_watch,
        body=(
            f"- `make test` at `{OLDER_SHA}` on 2026-09-01 printed `2379 passed`\n"
            f"- the retained-bundle verifier at `{HEAD_SHA}` on 2026-09-02 returned `verified`"
        ),
    )

    assert _finding(_reviewed_report(pr_watch, view), "verification_stamp_behind_head") is None


def test_a_stamp_that_wraps_across_a_line_is_still_one_stamp() -> None:
    """Bodies wrap. #637's stamp breaks between `at` and its sha, and a
    line-scoped read would miss it and report a correctly stamped PR."""
    pr_watch = _load_pr_watch()

    view = _reviewed_view(
        pr_watch,
        body=f"`make test` in `/Users/topi/Coding/agentic-dev-kit` at\n`{HEAD_SHA}` on\n2026-09-02 printed `2405 passed`.",
    )

    assert _finding(_reviewed_report(pr_watch, view), "verification_stamp_behind_head") is None


@pytest.mark.parametrize(
    "stamp",
    [
        "at `{sha}`, in `/Users/topi/Coding/agentic-dev-kit`, on 2026-10-08",
        "at `{sha}` in `/Users/topi/my kit` on 2026-10-08",
        "at {sha}, in /Users/topi/Coding/agentic-dev-kit, on 2026-10-08",
        "at `{sha}` in wt on 2026-10-08",
    ],
)
def test_a_stamp_naming_its_directory_between_sha_and_date_is_read(stamp: str) -> None:
    """#1014: `wrap-up.md` asks a verification claim to name its directory, and
    on #1006 a comment stamp that put it between the sha and the date was not
    read, so the poll kept naming an older head's stamp."""
    pr_watch = _load_pr_watch()

    assert pr_watch.stamped_shas(f"`make test` {stamp.format(sha=HEAD_SHA)}") == [HEAD_SHA]
    view = _reviewed_view(
        pr_watch,
        body=f"`make test` at `{OLDER_SHA}` on 2026-10-07 printed `2405 passed`.",
        comments=[
            _issue_comment(f"`make test` {stamp.format(sha=HEAD_SHA)} printed `2405 passed`.")
        ],
    )

    assert _finding(_reviewed_report(pr_watch, view), "verification_stamp_behind_head") is None


@pytest.mark.parametrize(
    "prose",
    [
        "pinned at `{sha}`, with `$REPO` bound, on 2026-10-08",
        "pinned at `{sha}` in a clone with no network on 2026-10-08",
        "built at `{sha}` with `uv` on 2026-10-08",
    ],
)
def test_a_clause_other_than_one_directory_still_breaks_the_stamp(prose: str) -> None:
    """The directory is the one clause accepted between the sha and the date."""
    pr_watch = _load_pr_watch()

    assert pr_watch.stamped_shas(prose.format(sha=OLDER_SHA)) == []


def test_both_transports_fetch_the_body_the_stamp_check_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The precondition, pinned where #535's lesson says it has to be. Every test
    above hands `build_report` a view directly, so dropping `body` from the fetch
    would leave all of them green while the stamp check saw an empty body on
    every real poll and reported nothing, forever."""
    pr_watch = _load_pr_watch()

    asked: list[list[str]] = []

    def fake_gh_json(args):
        asked.append(args)
        return {} if args[0] == "pr" else []

    monkeypatch.setattr(pr_watch, "_gh_json", fake_gh_json)
    pr_watch.fetch_pr_view(9)
    fields = asked[0][asked[0].index("--json") + 1].split(",")
    assert "body" in fields

    monkeypatch.setattr(
        pr_watch,
        "_http_get",
        lambda url, token, **kw: (
            {
                "number": 9,
                "draft": False,
                "comments": 0,
                "review_comments": 0,
                "head": {"sha": HEAD_SHA},
                "body": "`make test` at `deadbeef1234567` on 2026-09-02 printed ok",
            },
            None,
        ),
    )
    monkeypatch.setattr(pr_watch, "_http_get_all", lambda url, token, **kw: [])
    monkeypatch.setattr(
        pr_watch, "_rest_fetch_checks", lambda sha, **kw: ([], [])
    )
    monkeypatch.setattr(pr_watch, "_rest_repo_slug", lambda: ("o", "r"))
    rest_view, _, _ = pr_watch.rest_pr_view(9, token="t")
    assert pr_watch.stamped_shas(rest_view["body"]) == ["deadbeef1234567"]


def test_a_composed_delta_receipt_stays_valid_with_a_disposition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`disposition_comment` is a receipt key, and a composed receipt is
    revalidated against its own caveats on every poll. If it were ever counted as
    a caveat, the top-level receipt and its final delta would stop matching and
    every composed receipt carrying a disposition would read as invalid merge
    evidence — a wedge, arriving from a key that describes a URL."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch,
        "_gh",
        lambda args, *, timeout=60, stdin_text=None: json.dumps(
            {"html_url": "https://example.test/c/2", "user": {"login": "the-recorder"}}
        ),
    )
    previous = {
        "head": "parent-head",
        "source": "fallback:panel",
        "lenses": ["adversarial", "correctness"],
    }

    receipt, _report = _record_composed(
        monkeypatch, pr_watch, previous, disposition=_delta_verdicts()
    )

    assert receipt["disposition_comment"] == "https://example.test/c/2"
    valid, error = pr_watch._validate_composed_coverage(receipt, "final-head")
    assert (valid, error) == (True, None)



def _edited_comment_view(pr_watch: ModuleType, kind: str, body: str, *,
                         ident: str | None = "stable-id", author: str = "reviewer"):
    raw = {"id": ident, "author": {"login": author}, "body": body,
           "state": "COMMENTED", "commit": {"oid": HEAD_SHA},
           "path": "example.py", "line": 10}
    view = _reviewed_view(pr_watch)
    inline = []
    if kind == "inline":
        inline = [raw]
    else:
        view["comments" if kind == "issue" else "reviews"] = [raw]
    return view, inline


@pytest.mark.parametrize("kind", ["issue", "review", "inline"])
def test_edited_acknowledged_comment_resurfaces_and_blocks_gates(kind: str) -> None:
    pr_watch = _load_pr_watch()
    old_view, old_inline = _edited_comment_view(pr_watch, kind, "Original finding")
    seen = set(pr_watch.build_report(old_view, old_inline, set())["all_seen_keys"])

    def report(view, inline):
        return pr_watch.build_report(
            view, inline, seen,
            review_receipt={"head": HEAD_SHA, "source": "fallback:panel"},
            **_settled(view),
        )

    handled = report(old_view, old_inline)
    assert handled["new_comments"] == []
    assert handled["converged"] and handled["mergeable"] and handled["done"]
    view, inline = _edited_comment_view(pr_watch, kind, "Changed finding: loses data")
    changed = report(view, inline)
    assert [c["body"] for c in changed["new_comments"]] == ["Changed finding: loses data"]
    assert changed["converged"] is False
    assert changed["mergeable"] is False
    assert changed["done"] is False


@pytest.mark.parametrize("kind", ["issue", "review", "inline"])
def test_content_acknowledgement_keeps_normalization_and_namespace(kind: str) -> None:
    pr_watch = _load_pr_watch()
    view, inline = _edited_comment_view(pr_watch, kind, "Original finding")
    comment = pr_watch.collect_comments(view, inline)[0]
    # Legacy keys cannot authorize an occurrence/content pair, even together.
    for legacy in [{comment["key"]}, {comment["content_key"]},
                   {comment["key"], comment["content_key"]}]:
        assert pr_watch.new_actionable([comment], legacy) == [comment]
    seen = set(pr_watch.build_report(view, inline, set())["all_seen_keys"])
    view, inline = _edited_comment_view(pr_watch, kind, "  ORIGINAL\n finding ")
    assert pr_watch.new_actionable(pr_watch.collect_comments(view, inline), seen) == []
    view, inline = _edited_comment_view(pr_watch, kind, "  ORIGINAL\n finding ", ident="repost-id")
    assert pr_watch.new_actionable(pr_watch.collect_comments(view, inline), seen)
    view, inline = _edited_comment_view(pr_watch, kind, "Original finding", author="another-reviewer")
    assert pr_watch.new_actionable(pr_watch.collect_comments(view, inline), seen)
    other_kind = "inline" if kind == "issue" else "issue"
    view, inline = _edited_comment_view(pr_watch, other_kind, "Original finding")
    assert pr_watch.new_actionable(pr_watch.collect_comments(view, inline), seen)


@pytest.mark.parametrize("kind", ["issue", "review", "inline"])
def test_edit_between_poll_and_acknowledgement_is_not_acked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], kind: str,
) -> None:
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path / "watch-state")
    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 7)
    polled = _edited_comment_view(pr_watch, kind, "Original finding")
    monkeypatch.setattr(pr_watch, "fetch_pr_view", lambda pr: (*polled, None))
    monkeypatch.setattr(pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "skipped"))

    assert pr_watch.main(["7", "--json"]) == 0
    original_report = json.loads(capsys.readouterr().out)
    assert [c["body"] for c in original_report["new_comments"]] == ["Original finding"]
    original_pending = pr_watch.load_state(7)["pending_seen"]
    assert pr_watch.load_seen(7) == set()
    polled = _edited_comment_view(pr_watch, kind, "Edited before acknowledgement")
    # A no-persist poll can show the edit without changing what an ack covers.
    state_bytes = (pr_watch.STATE_DIR / "7.json").read_bytes()
    assert pr_watch.main(["7", "--json", "--no-persist"]) == 0
    transient_report = json.loads(capsys.readouterr().out)
    assert [c["body"] for c in transient_report["new_comments"]] == ["Edited before acknowledgement"]
    assert (pr_watch.STATE_DIR / "7.json").read_bytes() == state_bytes
    assert pr_watch.main(["7", "--json", "--mark-seen"]) == 0
    ack = json.loads(capsys.readouterr().out)
    assert ack["marked_seen_keys"] == sorted(original_pending)
    assert pr_watch.load_seen(7) == set(original_pending)
    assert pr_watch.main(["7", "--json"]) == 0
    edited_report = json.loads(capsys.readouterr().out)
    assert [c["body"] for c in edited_report["new_comments"]] == ["Edited before acknowledgement"]
    assert pr_watch.load_seen(7) == set(original_pending)
    assert edited_report["converged"] is False
    assert edited_report["mergeable"] is False
    assert edited_report["done"] is False
    # A later explicit ack can acknowledge the edit that was actually reported.
    assert pr_watch.main(["7", "--json", "--mark-seen"]) == 0
    capsys.readouterr()
    assert pr_watch.main(["7", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["new_comments"] == []


def _occurrence_report(pr_watch: ModuleType, kind: str, rows: list[dict], seen: set[str]):
    view = _reviewed_view(pr_watch)
    inline = []
    if kind == "inline":
        inline = rows
    else:
        view["comments" if kind == "issue" else "reviews"] = rows
    return pr_watch.build_report(
        view, inline, seen,
        review_receipt={"head": HEAD_SHA, "source": "fallback:panel"},
        **_settled(view),
    )


def _occurrence(ident, body="Validate the input before writing", **overrides):
    return {"id": ident, "author": {"login": "reviewer"}, "body": body,
            "state": "COMMENTED", "commit": {"oid": HEAD_SHA},
            "path": "a.py", "line": 10, **overrides}


@pytest.mark.parametrize("kind", ["issue", "review", "inline"])
@pytest.mark.parametrize("same_location", [False, True])
def test_distinct_identical_occurrence_reopens_all_gates(kind: str, same_location: bool) -> None:
    pr_watch = _load_pr_watch()
    old = _occurrence("occurrence-a")
    later = _occurrence("occurrence-b", path="a.py" if same_location else "b.py",
                        line=10 if same_location else 20)
    first = _occurrence_report(pr_watch, kind, [old], set())
    seen = set(first["all_seen_keys"])
    handled = _occurrence_report(pr_watch, kind, [old], seen)
    assert handled["mergeable"] and not handled["new_comments"]

    for rows in [[later], [old, later]]:
        report = _occurrence_report(pr_watch, kind, rows, seen)
        assert [c["body"] for c in report["new_comments"]] == [later["body"]]
        assert not report["converged"] and not report["mergeable"] and not report["done"]
    simultaneous = _occurrence_report(pr_watch, kind, [old, later], set())
    assert [c["body"] for c in simultaneous["new_comments"]] == [old["body"], later["body"]]
    acknowledged = _occurrence_report(pr_watch, kind, [old, later], set(simultaneous["all_seen_keys"]))
    assert acknowledged["mergeable"] and not acknowledged["new_comments"]


@pytest.mark.parametrize("kind", ["issue", "review", "inline"])
def test_acknowledged_identity_and_content_cannot_be_recombined(kind: str) -> None:
    pr_watch = _load_pr_watch()
    a = _occurrence("occurrence-a", "First finding")
    b = _occurrence("occurrence-b", "Second finding")
    seen = set(_occurrence_report(pr_watch, kind, [a, b], set())["all_seen_keys"])
    changed = _occurrence_report(pr_watch, kind, [{**a, "body": b["body"]}], seen)
    assert [c["body"] for c in changed["new_comments"]] == ["Second finding"]
    assert not changed["converged"] and not changed["mergeable"] and not changed["done"]


@pytest.mark.parametrize("kind", ["issue", "review", "inline"])
@pytest.mark.parametrize("overrides", [
    {"id": None}, {"id": ""}, {"id": "   "}, {"id": True}, {"id": 0}, {"id": -1},
    {"id": []}, {"id": {}}, {"author": {}}, {"author": {"name": "display-only"}},
    {"author": {"login": "?"}}, {"author": {"login": "   "}},
])
def test_unidentifiable_occurrence_cannot_be_silenced_by_acknowledgement(kind: str, overrides: dict) -> None:
    pr_watch = _load_pr_watch()
    row = _occurrence("occurrence-a", **overrides)
    first = _occurrence_report(pr_watch, kind, [row], set())
    again = _occurrence_report(pr_watch, kind, [row], set(first["all_seen_keys"]))
    assert [c["body"] for c in again["new_comments"]] == [row["body"]]
    assert not again["converged"] and not again["mergeable"] and not again["done"]


def test_same_inline_occurrence_remains_handled_when_only_metadata_moves() -> None:
    pr_watch = _load_pr_watch()
    old = _occurrence("occurrence-a")
    seen = set(_occurrence_report(pr_watch, "inline", [old], set())["all_seen_keys"])
    moved = {**old, "path": "renamed.py", "line": 90, "updated_at": "later"}
    report = _occurrence_report(pr_watch, "inline", [moved], seen)
    assert not report["new_comments"] and report["mergeable"]


@pytest.mark.parametrize("kind", ["issue", "review", "inline"])
def test_identical_occurrence_arriving_between_poll_and_ack_stays_unhandled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], kind: str,
) -> None:
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path / "watch-state")
    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 7)
    receipt = {"head": HEAD_SHA, "source": "fallback:panel"}
    pr_watch.save_state(7, {"seen": [], "review_receipt": receipt})
    polled = _edited_comment_view(pr_watch, kind, "Repeated finding", ident="occurrence-a")
    reads = []

    def fetch(pr):
        reads.append(pr)
        return (*polled, None)

    monkeypatch.setattr(pr_watch, "fetch_pr_view", fetch)
    monkeypatch.setattr(pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "skipped"))
    assert pr_watch.main(["7", "--json"]) == 0
    first = json.loads(capsys.readouterr().out)
    pending = first["all_seen_keys"]
    polled = _edited_comment_view(pr_watch, kind, "Repeated finding", ident="occurrence-b")
    state_path = pr_watch.STATE_DIR / "7.json"
    before = state_path.read_bytes()
    assert pr_watch.main(["7", "--json", "--no-persist"]) == 0
    transient = json.loads(capsys.readouterr().out)
    assert transient["new_comments"] and state_path.read_bytes() == before
    reads_before_ack = list(reads)
    assert pr_watch.main(["7", "--json", "--mark-seen"]) == 0
    ack = json.loads(capsys.readouterr().out)
    assert reads == reads_before_ack
    assert ack["marked_seen_keys"] == sorted(pending)
    post_ack = pr_watch.load_state(7)
    # Acknowledgement changes only seen/pending_seen in the actual poll snapshot.
    assert {key: value for key, value in post_ack.items() if key != "seen"} == {
        key: value for key, value in json.loads(before).items()
        if key not in {"seen", "pending_seen"}
    }
    assert pr_watch.load_state(7)["review_receipt"] == receipt
    assert pr_watch.main(["7", "--json"]) == 0
    later = json.loads(capsys.readouterr().out)
    assert [c["body"] for c in later["new_comments"]] == ["Repeated finding"]
    assert not later["converged"] and not later["mergeable"] and not later["done"]


def test_posted_disposition_ack_does_not_cover_a_copy_or_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    posts = []
    _stub_gh_for_record(pr_watch, monkeypatch, tmp_path, posts=posts)
    pr_watch.record_review(9, "fallback:panel", HEAD_SHA, disposition="reviewed findings")
    body = json.loads(posts[0][1])["body"]
    seen = set(pr_watch.load_state(9)["seen"])
    original = {"id": "IC_recorded", "author": {"login": "the-recorder"}, "body": body}
    handled = _occurrence_report(pr_watch, "issue", [original], seen)
    assert not handled["new_comments"] and handled["mergeable"]
    for changed in [{**original, "id": "IC_copied"},
                    {**original, "body": body + "\nA new unresolved finding"}]:
        report = _occurrence_report(pr_watch, "issue", [changed], seen)
        assert [c["body"] for c in report["new_comments"]] == [changed["body"]]
        assert not report["converged"] and not report["mergeable"] and not report["done"]


@pytest.mark.parametrize("problem", ["no-identity", "bad-identity", "no-author", "body-mismatch"])
def test_unconfirmed_created_disposition_surfaces_on_later_poll(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str,
) -> None:
    pr_watch = _load_pr_watch()
    posts = []
    _stub_gh_for_record(pr_watch, monkeypatch, tmp_path, posts=posts)
    created_bodies = []

    def create(args, *, timeout=60, stdin_text=None):
        body = json.loads(stdin_text)["body"]
        created_bodies.append(body)
        response = {"html_url": "https://example.test/c/1", "id": 1,
                    "node_id": "IC_recorded", "user": {"login": "the-recorder"}, "body": body}
        if problem in {"no-identity", "bad-identity"}:
            response.pop("node_id")
            response["id"] = None if problem == "no-identity" else True
        elif problem == "no-author":
            response.pop("user")
        else:
            response["body"] = body + "\nDifferent server response"
        return json.dumps(response)

    monkeypatch.setattr(pr_watch, "_gh", create)
    recorded = pr_watch.record_review(9, "fallback:panel", HEAD_SHA, disposition="reviewed findings")
    state = pr_watch.load_state(9)
    assert state.get("seen", []) == []
    assert recorded["review_receipt"]["disposition_comment"] == "https://example.test/c/1"
    raw = {"id": "IC_recorded", "author": {"login": "the-recorder"}, "body": created_bodies[0]}
    report = _occurrence_report(pr_watch, "issue", [raw], set(state.get("seen", [])))
    assert [c["body"] for c in report["new_comments"]] == [raw["body"]]
    assert not report["converged"] and not report["mergeable"] and not report["done"]


def test_rest_node_identity_matches_graphql_and_other_representations_fail_closed() -> None:
    pr_watch = _load_pr_watch()
    rest = {"id": 10, "node_id": "IC_same", "user": {"login": "reviewer"}, "body": "Finding"}
    graphql = {"id": "IC_same", "author": {"login": "reviewer"}, "body": "Finding"}
    seen = set(_occurrence_report(pr_watch, "issue", [rest], set())["all_seen_keys"])
    same = _occurrence_report(pr_watch, "issue", [graphql], seen)
    assert not same["new_comments"] and same["mergeable"]
    changed = _occurrence_report(pr_watch, "issue", [{**graphql, "id": "IC_distinct"}], seen)
    assert changed["new_comments"] and not changed["mergeable"]
    unknown_representation = _occurrence_report(pr_watch, "issue", [{**rest, "node_id": None}], seen)
    assert unknown_representation["new_comments"] and not unknown_representation["mergeable"]


def test_numeric_platform_identity_can_be_acknowledged_without_a_node_id() -> None:
    pr_watch = _load_pr_watch()
    raw = _occurrence(17)
    seen = set(_occurrence_report(pr_watch, "inline", [raw], set())["all_seen_keys"])
    handled = _occurrence_report(pr_watch, "inline", [{**raw, "id": "17"}], seen)
    assert not handled["new_comments"] and handled["mergeable"]
    distinct = _occurrence_report(pr_watch, "inline", [{**raw, "id": 18}], seen)
    assert distinct["new_comments"] and not distinct["mergeable"]


# --------------------------------------------------------------------------- #
# the review class: a fallback review's lens count follows the declared
# safety-critical paths (#585)
# --------------------------------------------------------------------------- #

CLASS_BASE = "cccc333cccc333cccc333cccc333cccc333cccc3"
CLASS_PARENT = "aaaa111aaaa111aaaa111aaaa111aaaa111aaaa1"
CLASS_HEAD = "bbbb222bbbb222bbbb222bbbb222bbbb222bbbb2"
GATE_PATH = "scripts/pr_watch.py"


def _class_repo(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        return _fixture_git(repo, *args)

    git("init", "-q")
    git("config", "user.name", "Review Class Test")
    git("config", "user.email", "review-class@example.test")

    def commit(files: dict[str, str], message: str) -> str:
        for path, body in files.items():
            target = repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", message)
        return git("rev-parse", "HEAD")

    return repo, git, commit


def _classed(pr_watch, monkeypatch, paths: list[str], patterns=(GATE_PATH,)) -> None:
    """Make `pr_review_class` see ``paths`` changed, with ``patterns`` at the base."""
    monkeypatch.setattr(
        pr_watch,
        "_declared_safety_critical_paths",
        lambda rev: None if patterns is None else frozenset(patterns),
    )
    monkeypatch.setattr(
        pr_watch, "_merge_base_paths", lambda base, head, what: list(paths)
    )


def test_review_class_is_safety_critical_when_a_declared_path_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pr_watch = _load_pr_watch()
    repo, _git, commit = _class_repo(tmp_path)
    base = commit({GATE_PATH: "gate = 1\n", "docs/a.md": "a\n"}, "base")
    head = commit({GATE_PATH: "gate = 2\n", "docs/a.md": "b\n"}, "change the gate")
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    result = pr_watch.pr_review_class(base, head, patterns=(GATE_PATH,))

    assert result == {
        "class": "safety-critical",
        "matched_paths": [GATE_PATH],
        "changes_config": False,
        "unclassified": None,
    }
    assert pr_watch._lens_floor(result) == 2


def test_review_class_is_standard_when_no_declared_path_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pr_watch = _load_pr_watch()
    repo, _git, commit = _class_repo(tmp_path)
    base = commit({GATE_PATH: "gate = 1\n", "docs/a.md": "a\n"}, "base")
    head = commit({"docs/a.md": "b\n"}, "docs only")
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    result = pr_watch.pr_review_class(base, head, patterns=(GATE_PATH,))

    assert result == {
        "class": "standard",
        "matched_paths": [],
        "changes_config": False,
        "unclassified": None,
    }
    assert pr_watch._lens_floor(result) == 1


def test_review_class_diffs_from_the_merge_base_not_from_the_base_tip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The base branch moves on after the fork. A gate change that landed on the
    base side is not this PR's change, and a two-dot diff would count it."""
    pr_watch = _load_pr_watch()
    repo, git, commit = _class_repo(tmp_path)
    commit({GATE_PATH: "gate = 1\n", "docs/a.md": "a\n"}, "root")
    git("branch", "feature")
    base_tip = commit({GATE_PATH: "gate = 2\n"}, "the base changes the gate")
    git("checkout", "-q", "feature")
    head = commit({"docs/a.md": "b\n"}, "the PR changes docs")
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    result = pr_watch.pr_review_class(base_tip, head, patterns=(GATE_PATH,))

    assert result["class"] == "standard"


def test_review_class_counts_a_file_renamed_away_from_a_declared_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pr_watch = _load_pr_watch()
    repo, git, commit = _class_repo(tmp_path)
    base = commit({GATE_PATH: "gate = 1\n"}, "base")
    (repo / "docs").mkdir()
    git("mv", GATE_PATH, "docs/moved.py")
    git("commit", "-qm", "move the gate")
    head = git("rev-parse", "HEAD")
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    result = pr_watch.pr_review_class(base, head, patterns=(GATE_PATH,))

    assert result["class"] == "safety-critical"
    assert result["matched_paths"] == [GATE_PATH]


def test_review_class_patterns_are_fnmatch_whose_star_crosses_directories() -> None:
    pr_watch = _load_pr_watch()
    import fnmatch  # noqa: PLC0415

    assert fnmatch.fnmatchcase("scripts/devkit/pr_watch.py", "scripts/*")
    with pytest.MonkeyPatch.context() as mp:
        _classed(pr_watch, mp, ["scripts/devkit/pr_watch.py"], patterns=("scripts/*",))
        result = pr_watch.pr_review_class(CLASS_BASE, CLASS_HEAD)
    assert result["matched_paths"] == ["scripts/devkit/pr_watch.py"]


@pytest.mark.parametrize(
    ("base", "head", "patterns", "reason"),
    [
        (CLASS_BASE, CLASS_HEAD, None, "not declared"),
        (None, CLASS_HEAD, (GATE_PATH,), "base or head commit is unknown"),
        (CLASS_BASE, None, (GATE_PATH,), "base or head commit is unknown"),
        ("--output=/tmp/x", CLASS_HEAD, (GATE_PATH,), "base or head commit is unknown"),
        (CLASS_BASE + "zz", CLASS_HEAD, (GATE_PATH,), "base or head commit is unknown"),
        (CLASS_BASE + "\n", CLASS_HEAD, (GATE_PATH,), "base or head commit is unknown"),
        (CLASS_BASE, "final-head", (GATE_PATH,), "base or head commit is unknown"),
    ],
)
def test_an_unclassed_pr_is_treated_as_safety_critical(
    base, head, patterns, reason
) -> None:
    pr_watch = _load_pr_watch()

    result = pr_watch.pr_review_class(base, head, patterns=patterns)

    assert result["class"] == "safety-critical"
    assert reason in result["unclassified"]
    assert pr_watch._lens_floor(result) == 2


def test_a_diff_git_cannot_produce_is_treated_as_safety_critical(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pr_watch = _load_pr_watch()
    repo, _git, commit = _class_repo(tmp_path)
    head = commit({"docs/a.md": "a\n"}, "head")
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    result = pr_watch.pr_review_class("0" * 40, head, patterns=(GATE_PATH,))

    assert result["class"] == "safety-critical"
    assert "could not establish the PR's changed paths" in result["unclassified"]
    assert "fetch" in result["unclassified"]


def test_patterns_match_the_path_as_git_prints_it() -> None:
    """The config comment's claim: a `./` prefix or a trailing `/` never matches."""
    pr_watch = _load_pr_watch()
    for pattern in ("./scripts/pr_watch.py", "scripts/pr_watch.py/"):
        with pytest.MonkeyPatch.context() as mp:
            _classed(pr_watch, mp, [GATE_PATH], patterns=(pattern,))
            result = pr_watch.pr_review_class(CLASS_BASE, CLASS_HEAD)
        assert result["class"] == "standard", pattern


@pytest.mark.parametrize(
    ("path", "pattern"),
    [
        # #991: a new file at a case variant of a declared directory. A
        # case-insensitive filesystem checks it out into that directory.
        ("scripts/DevKit/lib/tempfile.py", "scripts/devkit/*"),
        ("scripts/pr_watch.py", "SCRIPTS/pr_watch.py"),
        # Folding turns `ß` into `ss`, which `?` no longer matches; the exact
        # match still does.
        ("scripts/straße.py", "scripts/stra?e.py"),
    ],
)
def test_a_case_variant_path_matches_a_declared_pattern(path: str, pattern: str) -> None:
    pr_watch = _load_pr_watch()
    with pytest.MonkeyPatch.context() as mp:
        _classed(pr_watch, mp, [path], patterns=(pattern,))
        result = pr_watch.pr_review_class(CLASS_BASE, CLASS_HEAD)
    assert result["class"] == "safety-critical"
    assert result["matched_paths"] == [path]
    assert result["unclassified"] is None


@pytest.mark.kit_repo_only("config/dev-model.yaml")
@pytest.mark.parametrize(
    "path",
    [
        # #1150: files that can switch a check off without touching an engine.
        ".github/workflows/test.yml",
        "scripts/hooks/pre-push",
        "scripts/hooks/pr_followup_hook.py",
        "scripts/devkit/hooks/pre-push",
        ".claude/settings.json",
        ".codex/hooks.json",
    ],
)
def test_the_shipped_list_classes_check_switches_as_safety_critical(path: str) -> None:
    # The kit's shipped list, not an adopter's (#1304): `kit_repo_only` only
    # asks whether the config exists, and every adopter has one of its own,
    # whose list names its own layout (`scripts/devkit/hooks`, not `scripts/hooks`).
    require_kit_source()
    import yaml

    config = yaml.safe_load(
        (REPO_ROOT / "config" / "dev-model.yaml").read_text(encoding="utf-8")
    )
    pr_watch = _load_pr_watch()
    with pytest.MonkeyPatch.context() as mp:
        _classed(
            pr_watch,
            mp,
            [path],
            patterns=tuple(config["review"]["safety_critical_paths"]),
        )
        result = pr_watch.pr_review_class(CLASS_BASE, CLASS_HEAD)
    assert result["class"] == "safety-critical"
    assert result["matched_paths"] == [path]


def test_a_case_variant_of_the_config_path_changes_the_config() -> None:
    """A case variant of the config checks out onto the config the engine reads."""
    pr_watch = _load_pr_watch()
    with pytest.MonkeyPatch.context() as mp:
        _classed(pr_watch, mp, ["Config/Dev-Model.yaml"], patterns=(GATE_PATH,))
        result = pr_watch.pr_review_class(CLASS_BASE, CLASS_HEAD)
    assert result["class"] == "safety-critical"
    assert result["matched_paths"] == []
    assert result["changes_config"] is True


def test_a_floor_is_two_unless_the_class_is_a_computed_standard() -> None:
    pr_watch = _load_pr_watch()
    assert pr_watch._lens_floor(None) == 2
    assert pr_watch._lens_floor({"class": "standard", "unclassified": "x"}) == 2
    assert pr_watch._lens_floor({"class": "safety-critical", "unclassified": None}) == 2
    assert pr_watch._lens_floor({"class": "standard", "unclassified": None}) == 1


def _declaring(paths: list[str] | str | None) -> str:
    """A committed config declaring ``paths`` (absent for None, raw for a str)."""
    if paths is None:
        return "review:\n  bots: [coderabbit]\n"
    if isinstance(paths, str):
        return f"review:\n  safety_critical_paths: {paths}\n"
    entries = "".join(f'    - "{path}"\n' for path in paths)
    return f"review:\n  bots: [coderabbit]\n  safety_critical_paths:\n{entries}"


def test_the_list_is_read_at_the_base_not_from_the_checkout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The checkout is the PR's own branch here, and it drops the gate from the
    list. Classing by it would give this PR one lens for changing the gate."""
    pr_watch = _load_pr_watch()
    repo, _git, commit = _class_repo(tmp_path)
    base = commit(
        {"config/dev-model.yaml": _declaring([GATE_PATH]), GATE_PATH: "gate = 1\n"},
        "base",
    )
    head = commit(
        {"config/dev-model.yaml": _declaring([]), GATE_PATH: "gate = 2\n"},
        "drop the gate from the list and change it",
    )
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    result = pr_watch.pr_review_class(base, head)

    assert result["class"] == "safety-critical"
    assert result["matched_paths"] == [GATE_PATH]
    assert result["changes_config"] is True
    assert pr_watch._describe_review_class(result) == (
        f"it changes {GATE_PATH} under review.safety_critical_paths and the "
        "config that declares review.safety_critical_paths"
    )


def test_a_pr_that_changes_only_the_list_is_safety_critical(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pr_watch = _load_pr_watch()
    repo, _git, commit = _class_repo(tmp_path)
    base = commit({"config/dev-model.yaml": _declaring([GATE_PATH, "lib/*"])}, "base")
    head = commit({"config/dev-model.yaml": _declaring(["lib/*"])}, "shrink the list")
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    result = pr_watch.pr_review_class(base, head)

    assert result["class"] == "safety-critical"
    assert result["matched_paths"] == []
    assert result["changes_config"] is True
    assert pr_watch._lens_floor(result) == 2


def test_any_change_to_the_config_is_safety_critical(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The config declares the list and points at other gate files, so even a
    change that leaves the list's meaning alone owes two lenses."""
    pr_watch = _load_pr_watch()
    repo, _git, commit = _class_repo(tmp_path)
    base = commit({"config/dev-model.yaml": _declaring([GATE_PATH, "lib/*"])}, "base")
    reordered = _declaring(["lib/*", GATE_PATH]).replace("[coderabbit]", "[otherbot]")
    head = commit({"config/dev-model.yaml": reordered}, "reorder, change a bot")
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    result = pr_watch.pr_review_class(base, head)

    assert result["class"] == "safety-critical"
    assert result["matched_paths"] == []
    assert result["changes_config"] is True


def test_repointing_the_lane_profile_at_an_unlisted_file_is_safety_critical(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """PR #927's first adversarial round: the list names the shipped profile
    path, so pointing `parallel.claude_settings_profile` at a new file changed
    nothing the list matched, and the PR owed one lens."""
    pr_watch = _load_pr_watch()
    repo, _git, commit = _class_repo(tmp_path)
    profile = "config/claude-lane-settings.json"
    config = _declaring([GATE_PATH, profile]) + f"parallel:\n  claude_settings_profile: {profile}\n"
    base = commit({"config/dev-model.yaml": config, profile: "{}\n"}, "base")
    head = commit(
        {
            "config/dev-model.yaml": config.replace(
                f"claude_settings_profile: {profile}",
                "claude_settings_profile: config/permissive-lane.json",
            ),
            "config/permissive-lane.json": '{"permissions": {"allow": ["*"]}}\n',
        },
        "repoint the lane profile",
    )
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    result = pr_watch.pr_review_class(base, head)

    assert result["matched_paths"] == []
    assert result["changes_config"] is True
    assert result["class"] == "safety-critical"


def test_a_list_changed_on_the_base_side_is_not_the_prs_change(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The base adds to the list after the fork. The PR never touched the
    config, so it is not classed by that change, but the base's longer list is
    the one it is classed by."""
    pr_watch = _load_pr_watch()
    repo, git, commit = _class_repo(tmp_path)
    commit({"config/dev-model.yaml": _declaring([GATE_PATH]), "docs/a.md": "a\n"}, "root")
    git("branch", "feature")
    git("branch", "docs-only")
    base_tip = commit(
        {"config/dev-model.yaml": _declaring([GATE_PATH, "lib/*"])}, "the base adds lib"
    )
    git("checkout", "-q", "feature")
    head = commit({"lib/helper.py": "x = 1\n", "docs/a.md": "b\n"}, "the PR changes lib")
    git("checkout", "-q", "docs-only")
    docs_head = commit({"docs/a.md": "c\n"}, "the PR changes docs")
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    result = pr_watch.pr_review_class(base_tip, head)
    docs_only = pr_watch.pr_review_class(base_tip, docs_head)

    assert result["changes_config"] is False
    assert result["matched_paths"] == ["lib/helper.py"]
    assert result["class"] == "safety-critical"
    assert docs_only["changes_config"] is False
    assert docs_only["class"] == "standard"


@pytest.mark.parametrize(
    "declared",
    [None, "[]", '"scripts/gate.py"', '\n    - "scripts/gate.py"\n    - ""', "\n    - 7"],
)
def test_an_undeclared_or_malformed_list_at_the_base_leaves_the_pr_unclassed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, declared: str | None
) -> None:
    """A malformed list is dropped whole: keeping its good entries would move the
    dropped entry's file to one lens."""
    pr_watch = _load_pr_watch()
    repo, _git, commit = _class_repo(tmp_path)
    base = commit({"config/dev-model.yaml": _declaring(declared)}, "base")
    head = commit({"docs/a.md": "a\n"}, "docs only")
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    result = pr_watch.pr_review_class(base, head)

    assert result["class"] == "safety-critical"
    assert (
        "not declared at the PR's base, or is empty or malformed there"
        in result["unclassified"]
    )


def test_a_base_with_no_config_leaves_the_pr_unclassed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pr_watch = _load_pr_watch()
    repo, _git, commit = _class_repo(tmp_path)
    base = commit({"docs/a.md": "a\n"}, "base")
    head = commit({"docs/a.md": "b\n"}, "head")
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    result = pr_watch.pr_review_class(base, head)

    assert result["class"] == "safety-critical"
    assert "could not read config/dev-model.yaml at" in result["unclassified"]


def test_the_config_path_the_class_reads_is_kitconfigs() -> None:
    pr_watch = _load_pr_watch()
    sys.path.insert(0, str(ENGINE_DIR / "lib"))
    import kitconfig  # noqa: PLC0415

    assert pr_watch._config_rel_path() == kitconfig.DEFAULT_CONFIG_PATH


def _record_lens(
    monkeypatch: pytest.MonkeyPatch,
    pr_watch,
    *,
    lenses: str | None,
    snapshot: dict | None = None,
    source: str = "fallback:lens",
) -> tuple[list[dict], dict]:
    monkeypatch.setattr(pr_watch, "require_gh_backend", lambda operation: None)
    monkeypatch.setattr(
        pr_watch,
        "fetch_review_snapshot",
        lambda pr: snapshot
        or {"number": pr, "headRefOid": CLASS_HEAD, "baseRefOid": CLASS_BASE, "reviews": []},
    )
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "ok")
    )
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {})
    saved: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: saved.append(state))
    report = pr_watch.record_review(9, source, CLASS_HEAD, lenses=lenses, now=NOW)
    return saved, report


def test_a_single_lens_receipt_is_recorded_on_a_standard_pr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    _classed(pr_watch, monkeypatch, ["docs/a.md"])

    saved, report = _record_lens(monkeypatch, pr_watch, lenses="adversarial")

    assert saved[0]["review_receipt"] == {
        "head": CLASS_HEAD,
        "source": "fallback:lens",
        "recorded_at": NOW.isoformat(),
        "lenses": ["adversarial"],
    }
    assert report["review_class"]["class"] == "standard"
    rendered = pr_watch.render_record_review(report)
    assert "one lens (adversarial), which is what this PR owes" in rendered
    assert "⚠ one lens only" not in rendered


@pytest.mark.parametrize(
    "lenses",
    [None, "", "adversarial,correctness", "adversarial, focused on the gate", "two words"],
)
def test_a_single_lens_receipt_must_name_exactly_one_lens(
    monkeypatch: pytest.MonkeyPatch, lenses: str | None
) -> None:
    pr_watch = _load_pr_watch()
    _classed(pr_watch, monkeypatch, ["docs/a.md"])

    with pytest.raises(ValueError, match="records one isolated lens"):
        _record_lens(monkeypatch, pr_watch, lenses=lenses)


def test_a_single_lens_receipt_is_refused_on_a_safety_critical_pr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    _classed(pr_watch, monkeypatch, ["docs/a.md", GATE_PATH])
    saved: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: saved.append(state))

    with pytest.raises(ValueError, match=f"owes two: it changes {GATE_PATH}"):
        _record_lens(monkeypatch, pr_watch, lenses="adversarial")
    assert saved == []


def test_a_single_lens_receipt_is_refused_on_a_pr_that_cannot_be_classed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    _classed(pr_watch, monkeypatch, ["docs/a.md"])

    with pytest.raises(ValueError, match="could not be classed"):
        _record_lens(
            monkeypatch,
            pr_watch,
            lenses="adversarial",
            snapshot={"number": 9, "headRefOid": CLASS_HEAD, "reviews": []},
        )


def test_a_one_lens_panel_receipt_on_a_safety_critical_pr_records_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Safety-critical behaviour is unchanged: the class adds no refusal for
    the sources that existed before it, only for `fallback:lens`."""
    pr_watch = _load_pr_watch()
    _classed(pr_watch, monkeypatch, [GATE_PATH])

    saved, report = _record_lens(
        monkeypatch, pr_watch, lenses="correctness", source="fallback:panel"
    )

    assert saved[0]["review_receipt"]["source"] == "fallback:panel"
    rendered = pr_watch.render_record_review(report)
    assert "⚠ one lens only (correctness)" in rendered
    assert f"it changes {GATE_PATH} under review.safety_critical_paths" in rendered


def _compose_on_class(
    monkeypatch: pytest.MonkeyPatch, pr_watch, previous: dict, changed: list[str]
) -> dict:
    _classed(pr_watch, monkeypatch, changed)
    monkeypatch.setattr(pr_watch, "require_gh_backend", lambda operation: None)
    monkeypatch.setattr(
        pr_watch,
        "fetch_review_snapshot",
        lambda pr: {
            "number": pr,
            "headRefOid": CLASS_HEAD,
            "baseRefOid": CLASS_BASE,
            "reviews": [],
        },
    )
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "ok")
    )
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {"review_receipt": previous})
    saved: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: saved.append(state))
    monkeypatch.setattr(pr_watch, "_delta_paths", lambda base, head: ["docs/a.md"])
    _stub_delta_post(monkeypatch, pr_watch)
    pr_watch.record_review(
        9,
        "fallback:delta",
        CLASS_HEAD,
        lenses="correctness",
        compose_parent=CLASS_PARENT,
        disposition=_delta_verdicts("correctness"),
        now=NOW,
    )
    return saved[0]["review_receipt"]


SINGLE_LENS_PARENT = {
    "head": CLASS_PARENT,
    "source": "fallback:lens",
    "lenses": ["adversarial"],
}


def test_a_standard_pr_composes_a_delta_onto_a_single_lens_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()

    receipt = _compose_on_class(
        monkeypatch, pr_watch, dict(SINGLE_LENS_PARENT), ["docs/a.md"]
    )

    assert receipt["coverage"]["full_parent"]["source"] == "fallback:lens"
    assert pr_watch._validate_composed_coverage(receipt, CLASS_HEAD, lens_floor=1) == (
        True,
        None,
    )
    assert pr_watch._validate_composed_coverage(receipt, CLASS_HEAD) == (
        False,
        "full_parent does not record a dual-lens pass",
    )


def test_a_safety_critical_pr_still_refuses_a_single_lens_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()

    with pytest.raises(ValueError, match="not a dual-lens full pass"):
        _compose_on_class(
            monkeypatch, pr_watch, dict(SINGLE_LENS_PARENT), ["docs/a.md", GATE_PATH]
        )


def test_a_standard_pr_still_refuses_a_parent_with_no_lens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    lensless = {"head": CLASS_PARENT, "source": "coderabbit:comment-verdict"}

    with pytest.raises(
        ValueError, match="is neither a dual-lens pass nor a one-lens fallback:lens pass"
    ):
        _compose_on_class(monkeypatch, pr_watch, lensless, ["docs/a.md"])


def test_a_standard_pr_refuses_a_one_lens_degraded_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #927's first correctness round: on a standard PR the floor dropped to
    one lens, and a Degraded-mode receipt, one lens in the author's context,
    began to anchor a composed delta. Only an isolated `fallback:lens` may."""
    pr_watch = _load_pr_watch()
    degraded = {"head": CLASS_PARENT, "source": "fallback:codex", "lenses": ["correctness"]}

    with pytest.raises(
        ValueError, match="is neither a dual-lens pass nor a one-lens fallback:lens pass"
    ):
        _compose_on_class(monkeypatch, pr_watch, degraded, ["docs/a.md"])

    receipt = _single_lens_composed_receipt()
    receipt["coverage"]["full_parent"] = {**degraded}
    monkeypatch.setattr(pr_watch, "_delta_paths", lambda base, head: ["docs/a.md"])
    assert pr_watch._validate_composed_coverage(receipt, HEAD_SHA, lens_floor=1) == (
        False,
        "full_parent is neither a dual-lens pass nor a one-lens fallback:lens pass",
    )


def _single_lens_composed_receipt() -> dict:
    delta = {
        "base": CLASS_PARENT,
        "head": HEAD_SHA,
        "source": "fallback:delta",
        "lenses": ["correctness"],
        "paths": ["docs/a.md"],
        "recorded_at": NOW.isoformat(),
    }
    return {
        "head": HEAD_SHA,
        "source": "fallback:delta",
        "lenses": ["correctness"],
        "recorded_at": NOW.isoformat(),
        "coverage": {
            "version": 1,
            "full_parent": dict(SINGLE_LENS_PARENT),
            "deltas": [delta],
        },
    }


@pytest.mark.parametrize(
    ("changed", "valid"),
    [(["docs/a.md"], True), (["docs/a.md", GATE_PATH], False)],
)
def test_the_merge_gate_reads_a_single_lens_parent_against_the_pr_class(
    monkeypatch: pytest.MonkeyPatch, changed: list[str], valid: bool
) -> None:
    pr_watch = _load_pr_watch()
    _classed(pr_watch, monkeypatch, changed)
    monkeypatch.setattr(pr_watch, "_delta_paths", lambda base, head: ["docs/a.md"])
    view = _reviewed_view(pr_watch, baseRefOid=CLASS_BASE)

    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt=_single_lens_composed_receipt(),
        **_settled(view),
    )

    assert report["review_evidence"]["valid"] is valid
    assert report["mergeable"] is valid
    blocker = (
        "composed review coverage is invalid: "
        "full_parent does not record a dual-lens pass"
    )
    assert (blocker in report["merge_blockers"]) is not valid
    assert report["review_class"]["class"] == ("standard" if valid else "safety-critical")


def test_an_unclassed_pr_keeps_the_dual_lens_parent_requirement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No `baseRefOid` in the view, so the class cannot be computed."""
    pr_watch = _load_pr_watch()
    _classed(pr_watch, monkeypatch, ["docs/a.md"])
    monkeypatch.setattr(pr_watch, "_delta_paths", lambda base, head: ["docs/a.md"])
    view = _reviewed_view(pr_watch)

    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt=_single_lens_composed_receipt(),
        **_settled(view),
    )

    assert report["review_evidence"]["valid"] is False
    assert report["review_class"]["unclassified"]


def test_a_one_lens_receipt_on_a_safety_critical_pr_still_satisfies_the_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The class adds no merge blocker: a safety-critical PR owes what it owed."""
    pr_watch = _load_pr_watch()
    _classed(pr_watch, monkeypatch, [GATE_PATH])
    view = _reviewed_view(pr_watch, baseRefOid=CLASS_BASE)

    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={"head": HEAD_SHA, "source": "fallback:panel", "lenses": ["correctness"]},
        **_settled(view),
    )

    assert report["review_evidence"]["valid"] is True
    assert report["mergeable"] is True


STANDARD_OWED = "which is what this PR owes: no path in review.safety_critical_paths changed"
STANDARD_NOT_ISOLATED = "⚠ ONE lens claimed (adversarial) — a standard PR's one lens is an isolated fallback:lens pass"


@pytest.mark.parametrize(
    ("changed", "base", "source", "expected", "warned"),
    [
        (["docs/a.md"], CLASS_BASE, "fallback:lens", STANDARD_OWED, False),
        (["docs/a.md"], CLASS_BASE, "fallback:delta", STANDARD_NOT_ISOLATED, True),
        (["docs/a.md"], CLASS_BASE, "fallback:codex", STANDARD_NOT_ISOLATED, True),
        (["docs/a.md"], CLASS_BASE, "fallback:panel", STANDARD_NOT_ISOLATED, True),
        ([GATE_PATH], CLASS_BASE, "fallback:lens", f"not a dual-lens pass; it changes {GATE_PATH} under review.safety_critical_paths", True),
        (["docs/a.md"], None, "fallback:lens", "not a dual-lens pass; the PR could not be classed", True),
    ],
)
def test_the_poll_render_reads_a_one_lens_receipt_against_the_class(
    monkeypatch: pytest.MonkeyPatch,
    changed: list[str],
    base: str | None,
    source: str,
    expected: str,
    warned: bool,
) -> None:
    """PR #927's second round: a one-lens Degraded-mode receipt is not what a
    standard PR owes, and the render must not say it is."""
    pr_watch = _load_pr_watch()
    _classed(pr_watch, monkeypatch, changed)
    view = _reviewed_view(pr_watch, baseRefOid=base)

    rendered = pr_watch.render(
        pr_watch.build_report(
            view,
            [],
            set(),
            review_receipt={
                "head": HEAD_SHA,
                "source": source,
                "lenses": ["adversarial"],
            },
            **_settled(view),
        )
    )

    assert expected in rendered
    assert ("⚠ ONE lens claimed (adversarial)" in rendered) is warned


@pytest.mark.parametrize(
    ("source", "composed", "warned"),
    [
        ("fallback:lens", False, False),
        ("fallback:delta", True, False),
        ("fallback:delta", False, True),
        ("fallback:codex", False, True),
    ],
)
def test_the_record_render_reads_a_one_lens_receipt_by_its_source(
    monkeypatch: pytest.MonkeyPatch, source: str, composed: bool, warned: bool
) -> None:
    """PR #927's fourth round: a delta receipt with no composed parent stood in
    for the opening pass, which is never a delta pass, so it is flagged."""
    pr_watch = _load_pr_watch()
    standard = {"class": "standard", "matched_paths": [], "changes_config": False, "unclassified": None}
    receipt = {"head": CLASS_HEAD, "source": source, "lenses": ["correctness"]}
    if composed:
        receipt["coverage"] = _single_lens_composed_receipt()["coverage"]

    rendered = pr_watch.render_record_review(
        {"pr": 9, "review_receipt": receipt, "review_class": standard}
    )

    assert ("⚠ one lens only (correctness)" in rendered) is warned
    assert ("one lens (correctness), which is what this PR owes" in rendered) is not warned
    if warned:
        # Rule 2 does not reach a standard PR, so its warning must not cite it.
        assert (
            "⚠ one lens only (correctness) — a standard PR's one lens is an "
            "isolated fallback:lens pass"
        ) in rendered
        assert "rule 2" not in rendered


def test_a_padded_source_still_reads_as_owed() -> None:
    pr_watch = _load_pr_watch()
    standard = {"class": "standard", "matched_paths": [], "changes_config": False, "unclassified": None}
    assert pr_watch._one_lens_is_owed(standard, " fallback:lens ", composed=False)
    assert pr_watch._one_lens_is_owed(standard, " fallback:delta ", composed=True)
    assert not pr_watch._one_lens_is_owed(standard, " fallback:codex ", composed=False)


def test_a_padded_pattern_still_matches_its_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Losing the strip would quietly move a padded gate path to one lens."""
    pr_watch = _load_pr_watch()
    repo, _git, commit = _class_repo(tmp_path)
    base = commit(
        {
            "config/dev-model.yaml": f'review:\n  safety_critical_paths:\n    - " {GATE_PATH} "\n',
            GATE_PATH: "gate = 1\n",
        },
        "base",
    )
    head = commit({GATE_PATH: "gate = 2\n"}, "change the gate")
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    result = pr_watch.pr_review_class(base, head)

    assert result["matched_paths"] == [GATE_PATH]


@pytest.mark.parametrize(
    ("changed", "owed"),
    [
        (["docs/a.md"], "review class: standard — a fallback review owes one isolated lens, recorded as fallback:lens"),
        ([GATE_PATH], "review class: safety-critical — a fallback review owes the two-lens panel"),
    ],
)
def test_the_poll_render_says_what_a_fallback_review_owes_while_none_stands(
    monkeypatch: pytest.MonkeyPatch, changed: list[str], owed: str
) -> None:
    pr_watch = _load_pr_watch()
    _classed(pr_watch, monkeypatch, changed)
    view = _reviewed_view(pr_watch, baseRefOid=CLASS_BASE)

    report = pr_watch.build_report(view, [], set(), **_settled(view))
    rendered = pr_watch.render(report)

    assert owed in rendered
    with_receipt = pr_watch.render(
        pr_watch.build_report(
            view,
            [],
            set(),
            review_receipt={
                "head": HEAD_SHA,
                "source": "fallback:panel",
                "lenses": ["adversarial", "correctness"],
            },
            **_settled(view),
        )
    )
    assert "review class:" not in with_receipt


def test_both_transports_fetch_the_base_commit_the_class_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    asked: list[list[str]] = []

    def fake_gh_json(args):
        asked.append(args)
        return {} if args[0] == "pr" else []

    monkeypatch.setattr(pr_watch, "_gh_json", fake_gh_json)
    pr_watch.fetch_pr_view(9)
    pr_watch.fetch_review_snapshot(9)
    for call in (asked[0], asked[-1]):
        assert "baseRefOid" in call[call.index("--json") + 1].split(",")

    monkeypatch.setattr(
        pr_watch,
        "_http_get",
        lambda url, token, **kw: (
            {
                "number": 9,
                "draft": False,
                "comments": 0,
                "review_comments": 0,
                "head": {"sha": HEAD_SHA},
                "base": {"ref": "main", "sha": CLASS_BASE},
            },
            None,
        ),
    )
    monkeypatch.setattr(pr_watch, "_http_get_all", lambda url, token, **kw: [])
    monkeypatch.setattr(pr_watch, "_rest_fetch_checks", lambda sha, **kw: ([], []))
    monkeypatch.setattr(pr_watch, "_rest_repo_slug", lambda: ("o", "r"))
    rest_view, _, _ = pr_watch.rest_pr_view(9, token="t")
    assert rest_view["baseRefOid"] == CLASS_BASE


def test_the_poll_render_reads_a_composed_one_lens_delta_as_owed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    _classed(pr_watch, monkeypatch, ["docs/a.md"])
    monkeypatch.setattr(pr_watch, "_delta_paths", lambda base, head: ["docs/a.md"])
    view = _reviewed_view(pr_watch, baseRefOid=CLASS_BASE)

    rendered = pr_watch.render(
        pr_watch.build_report(
            view,
            [],
            set(),
            review_receipt=_single_lens_composed_receipt(),
            **_settled(view),
        )
    )

    assert "fallback:delta — one lens claimed (correctness), which is what this PR owes" in rendered


def test_the_class_description_names_one_path_and_counts_the_rest() -> None:
    """The matched paths come from Git, so a newline in one must not reach the
    terminal, and only the first is named."""
    pr_watch = _load_pr_watch()

    described = pr_watch._describe_review_class(
        {
            "class": "safety-critical",
            "matched_paths": ["scripts/a\nb.py", "scripts/c.py", "scripts/d.py"],
            "changes_config": False,
            "unclassified": None,
        }
    )

    assert "\n" not in described
    assert described.endswith("and 2 more under review.safety_critical_paths")
    assert "scripts/c.py" not in described


def _wired_repo(tmp_path: Path):
    """A real repo whose base declares the gate and whose head changes it."""
    repo, _git, commit = _class_repo(tmp_path)
    base = commit(
        {"config/dev-model.yaml": _declaring([GATE_PATH]), GATE_PATH: "gate = 1\n"},
        "base",
    )
    head = commit({GATE_PATH: "gate = 2\n"}, "change the gate")
    return repo, base, head


def test_record_review_classes_the_pr_from_its_own_base_and_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """PR #927's fourth round: every other class test patched the diff or called
    `pr_review_class` directly, so swapping or repeating the base and head at
    this call site left the guard dead under a green suite."""
    pr_watch = _load_pr_watch()
    repo, base, head = _wired_repo(tmp_path)
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)
    monkeypatch.setattr(pr_watch, "require_gh_backend", lambda operation: None)
    monkeypatch.setattr(
        pr_watch,
        "fetch_review_snapshot",
        lambda pr: {"number": pr, "headRefOid": head, "baseRefOid": base, "reviews": []},
    )
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "ok")
    )
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {})
    saved: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: saved.append(state))

    with pytest.raises(ValueError, match=f"owes two: it changes {GATE_PATH}"):
        pr_watch.record_review(9, "fallback:lens", head, lenses="adversarial", now=NOW)
    assert saved == []


_RECORD_LINE = "adversarial F2 LOW: accept — recorded: scripts/x.py:3, a fix would pin it"


def _record_a_disposition(
    pr_watch: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *,
    declared: list[str] | None, changed: str, disposition: str, lenses: str = "adversarial,correctness",
    source: str = "fallback:panel",
) -> tuple[int, list[str], dict]:
    """`main --record-review --disposition` over a real repo whose head changes ``changed``.

    Returns the exit code, the posted comment bodies and the state left behind.
    """
    repo, _git, commit = _class_repo(tmp_path)
    base = commit({"config/dev-model.yaml": _declaring(declared), changed: "1\n"}, "base")
    head = commit({changed: "2\n"}, "change")
    posts: list[str] = []
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 9)
    monkeypatch.setattr(pr_watch, "require_gh_backend", lambda operation: None)
    monkeypatch.setattr(
        pr_watch, "fetch_review_snapshot",
        lambda pr: {"number": pr, "headRefOid": head, "baseRefOid": base, "reviews": []},
    )
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "ok")
    )

    def post(pr, body):
        posts.append(body)
        return "https://example.test/c/1", None

    monkeypatch.setattr(pr_watch, "_post_disposition_comment", post)
    code = pr_watch.main(["9", "--record-review", source, "--head", head,
                          "--lenses", lenses, "--disposition", disposition])
    return code, posts, pr_watch.load_state(9)


@pytest.mark.parametrize(
    ("declared", "changed", "why"),
    [
        ([GATE_PATH], GATE_PATH, f"it changes {GATE_PATH}"),
        # An unclassed pull request is read as safety-critical (#1194).
        (None, "docs/notes.md", "the PR could not be classed"),
    ],
)
def test_a_recorded_route_is_refused_on_a_pr_that_owes_two_lenses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    declared: list[str] | None, changed: str, why: str,
) -> None:
    """#1602: safety-critical pull requests recorded LOWs that the doctrine has
    repaired or ticketed (#1584). Refused with each finding named, before a post."""
    pr_watch = _load_pr_watch()
    code, posts, state = _record_a_disposition(
        pr_watch, monkeypatch, tmp_path, declared=declared, changed=changed,
        disposition=(
            f"adversarial F1 MEDIUM: accept — fixed in abc1234\n{_RECORD_LINE}\n"
            "correctness R2 F3 LOW regression: accept — record route (first occurrence)\n"
        ),
    )
    assert code == 2
    error = capsys.readouterr().err
    assert "records adversarial F2, correctness R2 F3, and" in error
    assert why in error and "adversarial F1" not in error
    assert posts == [] and "review_receipt" not in state


def test_a_recorded_route_is_refused_for_a_lens_the_receipt_does_not_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """The systemize tally skips such a line; the refusal does not."""
    code, posts, _state = _record_a_disposition(
        _load_pr_watch(), monkeypatch, tmp_path, declared=[GATE_PATH], changed=GATE_PATH,
        lenses="correctness", disposition=_RECORD_LINE,
    )
    assert code == 2 and posts == []


@pytest.mark.parametrize("severity", [" HIGH", " MEDIUM", ""])
def test_a_recorded_route_is_refused_at_any_severity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, severity: str,
) -> None:
    code, posts, _state = _record_a_disposition(
        _load_pr_watch(), monkeypatch, tmp_path, declared=[GATE_PATH], changed=GATE_PATH,
        disposition=f"adversarial F1{severity}: accept — recorded: x",
    )
    assert code == 2 and posts == []


@pytest.mark.parametrize("source", ["fallback:delta", "coderabbit"])
def test_a_recorded_route_is_refused_whatever_the_receipts_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    source: str,
) -> None:
    """A delta pass finds new LOWs too, and takes the same rule."""
    verdicts = "".join(
        f"{lens}:\nprose-class: confirmed\nsafety-critical: confirmed\n"
        for lens in ("adversarial", "correctness")
    )
    code, posts, _state = _record_a_disposition(
        _load_pr_watch(), monkeypatch, tmp_path, declared=[GATE_PATH], changed=GATE_PATH,
        source=source, disposition=f"{verdicts}\n{_RECORD_LINE}",
    )
    assert code == 2 and posts == []
    assert "records adversarial F2, and" in capsys.readouterr().err


def test_a_no_break_space_before_the_first_line_does_not_hide_a_recorded_route(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """The comment is posted stripped, so the space is gone from the posted line. An
    earlier version checked the unstripped text and did not see the record."""
    code, posts, _state = _record_a_disposition(
        _load_pr_watch(), monkeypatch, tmp_path, declared=[GATE_PATH], changed=GATE_PATH,
        disposition=f"\u00a0{_RECORD_LINE}",
    )
    assert code == 2 and posts == []


@pytest.mark.parametrize(
    "before", ["Reviewed the `<!--` marker handling.\n", "<!-- round 1\n--> ", "> "]
)
def test_a_comment_marker_in_the_prose_does_not_hide_a_recorded_route(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, before: str,
) -> None:
    """#1613's review: each of these hid the line from a version of the refusal, which
    posted the disposition and saved the receipt."""
    pr_watch = _load_pr_watch()
    code, posts, state = _record_a_disposition(
        pr_watch, monkeypatch, tmp_path, declared=[GATE_PATH], changed=GATE_PATH,
        disposition=f"{before}{_RECORD_LINE}",
    )
    assert code == 2 and posts == [] and "review_receipt" not in state


@pytest.mark.parametrize(
    "disposition",
    [
        # A reader sees each of the first two as a whole record line; the search does not.
        "adversarial F2 <!-- n -->LOW: accept — recorded: x",
        "adversarial F2 LOW: accept — <!-- n -->recorded: x",
        "No findings. The `<!--` handling was reviewed.",
    ],
)
@pytest.mark.parametrize(
    ("declared", "why"),
    [([GATE_PATH], f"it changes {GATE_PATH}"), (None, "the PR could not be classed")],
)
def test_a_comment_marker_is_refused_on_a_pr_that_owes_two_lenses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    disposition: str, declared: list[str] | None, why: str,
) -> None:
    code, posts, state = _record_a_disposition(
        _load_pr_watch(), monkeypatch, tmp_path, declared=declared, changed=GATE_PATH,
        disposition=disposition,
    )
    assert code == 2 and posts == [] and "review_receipt" not in state
    error = capsys.readouterr().err
    assert "the disposition holds `<!--`" in error and why in error


@pytest.mark.parametrize(
    ("changed", "disposition"),
    [
        # The record route, and a comment marker, stay open to a standard pull request.
        ("docs/notes.md", _RECORD_LINE),
        ("docs/notes.md", "No findings. The `<!--` handling was reviewed."),
        # A ticket and a repair pass on a safety-critical one.
        (GATE_PATH, "adversarial F2 LOW: accept — ticket #12: recorded on #11 before"),
        (GATE_PATH, "adversarial F2 LOW: accept — repaired by delta review"),
    ],
)
def test_a_disposition_without_a_barred_record_route_is_posted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, changed: str, disposition: str,
) -> None:
    code, posts, state = _record_a_disposition(
        _load_pr_watch(), monkeypatch, tmp_path, declared=[GATE_PATH], changed=changed,
        disposition=disposition,
    )
    assert code == 0
    assert len(posts) == 1 and disposition in posts[0]
    assert state["review_receipt"]["source"] == "fallback:panel"


def test_build_report_classes_the_pr_from_its_own_base_and_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pr_watch = _load_pr_watch()
    repo, base, head = _wired_repo(tmp_path)
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)
    view = _reviewed_view(pr_watch, headRefOid=head, baseRefOid=base)

    report = pr_watch.build_report(view, [], set(), **_settled(view))

    assert report["review_class"]["class"] == "safety-critical"
    assert report["review_class"]["matched_paths"] == [GATE_PATH]


# --------------------------------------------------------------------------- #
# review round budget: counted from reviewed heads, reported, gating nothing
# --------------------------------------------------------------------------- #


def _bot_review(sha: str, *, author: str = "coderabbitai", body: str = "Review", state: str = "COMMENTED") -> dict:
    return {
        "author": {"login": author},
        "state": state,
        "body": body,
        "submittedAt": "2026-07-25T11:00:00Z",
        "commit": {"oid": sha},
    }


def _round_budget(tmp_path: Path, text: str, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    pr_watch = _load_pr_watch()
    path = tmp_path / "dev-model.yaml"
    path.write_text(text, encoding="utf-8")
    budget = pr_watch._load_review_config(path).round_budget
    return budget, capsys.readouterr().err


def test_round_budget_defaults_to_two_fix_rounds(tmp_path: Path, capsys) -> None:
    pr_watch = _load_pr_watch()
    assert pr_watch._REVIEW_ROUND_BUDGET == 2
    assert _round_budget(tmp_path, "review:\n  bots: []\n", capsys) == (2, "")
    assert _round_budget(tmp_path, "review:\n  round_budget:\n", capsys) == (2, "")


def test_round_budget_takes_a_non_negative_integer(tmp_path: Path, capsys) -> None:
    assert _round_budget(tmp_path, "review:\n  round_budget: 5\n", capsys) == (5, "")
    assert _round_budget(tmp_path, "review:\n  round_budget: 0\n", capsys) == (0, "")


@pytest.mark.parametrize("nonsense", ["-1", "1.5", "true", "two", "[2]"])
def test_an_unusable_round_budget_warns_and_keeps_the_default(
    tmp_path: Path, capsys, nonsense: str
) -> None:
    budget, err = _round_budget(tmp_path, f"review:\n  round_budget: {nonsense}\n", capsys)
    assert budget == 2
    assert "review.round_budget must be a non-negative integer" in err


def test_round_summary_counts_distinct_reviewed_heads_from_both_sources() -> None:
    pr_watch = _load_pr_watch()
    recorded = [
        {"head": "h0", "source": "round"},
        {"head": "h1", "source": "fallback:panel"},
        {"head": "h1", "source": "round"},  # a second pass at h1 is the same round
        {"head": ""},  # malformed entries are dropped, never counted
        "garbage",
    ]
    reviews = [_bot_review("h0"), _bot_review("h2")]

    summary = pr_watch.review_round_summary(recorded, reviews, "h2", budget=2)

    assert summary["count"] == 3
    assert summary["reviewed_heads"] == [
        {"head": "h0", "by": ["round", "coderabbit"]},
        {"head": "h1", "by": ["fallback:panel", "round"]},
        {"head": "h2", "by": ["coderabbit"]},
    ]
    assert (summary["budget"], summary["limit"]) == (2, 3)
    assert summary["spent"] is True
    assert summary["head_reviewed"] is True
    assert summary["next_round_needs_operator"] is False


def test_round_summary_reads_bot_reviews_through_the_coverage_rules() -> None:
    """A thread-reply wrapper (#981) and a lookalike login are not reviews here
    either: counting them would spend the budget on rounds that never ran."""
    pr_watch = _load_pr_watch()
    reviews = [
        _bot_review("wrapper", body=""),
        _bot_review("lookalike", author="xcoderabbitai"),
        _bot_review("real"),
    ]

    summary = pr_watch.review_round_summary([], reviews, "real", budget=2)

    assert [entry["head"] for entry in summary["reviewed_heads"]] == ["real"]


def test_round_summary_does_not_count_a_bot_announcing_it_did_not_review() -> None:
    """A review object whose body is a skip notice is the bot saying no review
    happened; counted, a skip per push would spend the budget on nothing."""
    pr_watch = _load_pr_watch()
    skipped = "Review skipped: auto reviews are disabled on this repository."
    assert pr_watch.review_unavailable_reason(skipped) is not None, "guard: a marker phrase"
    reviews = [_bot_review(f"h{i}", body=skipped) for i in range(3)] + [_bot_review("real")]

    summary = pr_watch.review_round_summary([], reviews, "real", budget=2)

    assert [entry["head"] for entry in summary["reviewed_heads"]] == ["real"]
    assert summary["spent"] is False


def test_round_budget_is_spent_at_the_opening_review_plus_the_fix_rounds() -> None:
    pr_watch = _load_pr_watch()

    def summary(heads: list[str], current: str) -> dict:
        recorded = [{"head": h, "source": "round"} for h in heads]
        return pr_watch.review_round_summary(recorded, [], current, budget=2)

    assert summary(["h0", "h1"], "h1")["spent"] is False
    assert summary(["h0", "h1"], "h2")["next_round_needs_operator"] is False
    third = summary(["h0", "h1", "h2"], "h2")
    assert (third["spent"], third["next_round_needs_operator"]) == (True, False)
    fourth = summary(["h0", "h1", "h2"], "h3")
    assert (fourth["spent"], fourth["next_round_needs_operator"]) == (True, True)
    zero = pr_watch.review_round_summary([{"head": "h0"}], [], "h1", budget=0)
    assert zero["next_round_needs_operator"] is True


def test_a_spent_round_budget_moves_no_gate() -> None:
    pr_watch = _load_pr_watch()
    view = _green_view()
    receipt = {"head": "abc123", "source": "fallback:codex"}
    spent_rounds = [{"head": h, "source": "round"} for h in ("h0", "h1", "abc123")]
    past_rounds = [{"head": h, "source": "round"} for h in ("h0", "h1", "h2")]

    plain = pr_watch.build_report(view, [], set(), review_receipt=receipt, **_settled(view))
    spent = pr_watch.build_report(
        view, [], set(), review_receipt=receipt, review_rounds=spent_rounds, **_settled(view)
    )
    past = pr_watch.build_report(
        view, [], set(), review_receipt=receipt, review_rounds=past_rounds, **_settled(view)
    )

    assert spent["review_rounds"]["spent"] is True
    assert past["review_rounds"]["next_round_needs_operator"] is True
    for report in (spent, past):
        assert report["converged"] == plain["converged"] is True
        assert report["mergeable"] == plain["mergeable"] is True
        assert report["merge_blockers"] == plain["merge_blockers"]


def test_render_says_nothing_before_a_round_and_warns_once_the_budget_is_spent() -> None:
    pr_watch = _load_pr_watch()
    view = _green_view()

    def rendered(rounds: list[str]) -> str:
        recorded = [{"head": h, "source": "round"} for h in rounds]
        return pr_watch.render(pr_watch.build_report(view, [], set(), review_rounds=recorded))

    silent = rendered([])
    assert "review rounds" not in silent and "round budget" not in silent
    assert (
        "review rounds: 1 reviewed head of 3 (the opening review + 2 fix rounds, "
        "review.round_budget)"
    ) in rendered(["abc123"])
    spent = rendered(["h0", "h1", "abc123"])
    assert "⚠ round budget spent: 3 reviewed heads of 3" in spent
    assert "do not push another fix round" in spent
    past = rendered(["h0", "h1", "h2"])
    assert "this head has not been reviewed" in past
    assert "operator's go-ahead" in past


def _rounds_repo(tmp_path: Path) -> tuple[Path, list[str]]:
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        return _fixture_git(repo, *args)

    git("init", "-q")
    git("config", "user.name", "Round Budget Test")
    git("config", "user.email", "round-budget@example.test")
    heads = []
    for name in ("opening", "fix-1", "side"):
        if name == "side":
            git("checkout", "-q", "-b", "side", heads[0])
        (repo / "file.txt").write_text(f"{name}\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", name)
        heads.append(git("rev-parse", "HEAD"))
    return repo, heads


def _record_round(monkeypatch, pr_watch, tmp_path, *, current: str, reviewed: str) -> dict:
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(pr_watch, "require_gh_backend", lambda operation: None)
    monkeypatch.setattr(
        pr_watch,
        "fetch_review_snapshot",
        lambda pr: {"number": pr, "headRefOid": current, "reviews": []},
    )
    return pr_watch.record_round(9, reviewed, lenses="adversarial", now=NOW)


def test_record_round_counts_the_current_head_once(monkeypatch, tmp_path: Path) -> None:
    pr_watch = _load_pr_watch()
    repo, (opening, _fix, _side) = _rounds_repo(tmp_path)
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    first = _record_round(monkeypatch, pr_watch, tmp_path, current=opening, reviewed=opening)
    again = _record_round(monkeypatch, pr_watch, tmp_path, current=opening, reviewed=opening)

    assert first["recorded_round"] is True
    assert again["recorded_round"] is False
    assert again["review_rounds"]["count"] == 1
    state = pr_watch.load_state(9)
    assert state["review_rounds"] == [
        {
            "head": opening,
            "source": "round",
            "recorded_at": NOW.isoformat(),
            "lenses": ["adversarial"],
        }
    ]
    assert "review_receipt" not in state, "a round is not review evidence"


def test_record_round_accepts_an_abbreviated_ancestor_of_the_head(
    monkeypatch, tmp_path: Path
) -> None:
    """The fix may already be pushed when the round is recorded (#852's order)."""
    pr_watch = _load_pr_watch()
    repo, (opening, fix, _side) = _rounds_repo(tmp_path)
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)

    report = _record_round(monkeypatch, pr_watch, tmp_path, current=fix, reviewed=opening[:9])

    assert report["head"] == opening
    assert report["review_rounds"]["head_reviewed"] is False


@pytest.mark.parametrize("which", ["side", "unknown"])
def test_record_round_refuses_a_commit_that_is_not_an_ancestor_of_the_head(
    monkeypatch, tmp_path: Path, which: str
) -> None:
    pr_watch = _load_pr_watch()
    repo, (_opening, fix, side) = _rounds_repo(tmp_path)
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)
    reviewed = side if which == "side" else "0" * 40

    with pytest.raises(ValueError, match="ancestor|not a commit"):
        _record_round(monkeypatch, pr_watch, tmp_path, current=fix, reviewed=reviewed)

    assert not (tmp_path / "state" / "9.json").exists()


@pytest.mark.parametrize("reviewed", ["HEAD~1", "HEAD^", "side~1", "opening-upper", "opening-6"])
def test_record_round_refuses_a_head_that_is_not_a_hex_sha(
    monkeypatch, tmp_path: Path, reviewed: str
) -> None:
    """#994: each of these resolves, in this checkout, to an ancestor of the PR
    head. A ref resolves against the caller's checkout, which can be stale."""
    pr_watch = _load_pr_watch()
    repo, (opening, fix, _side) = _rounds_repo(tmp_path)
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)
    if reviewed == "opening-upper":
        reviewed = opening.upper()
    elif reviewed == "opening-6":
        # Six hex characters: below the seven the refusal promises. Git would
        # resolve it to the opening commit, an ancestor, if it were let through.
        reviewed = opening[:6]

    with pytest.raises(ValueError, match=r"is not a commit sha.*seven to sixty-four characters"):
        _record_round(monkeypatch, pr_watch, tmp_path, current=fix, reviewed=reviewed)

    assert not (tmp_path / "state" / "9.json").exists()


def test_record_round_takes_sixty_four_hex_characters_and_refuses_sixty_five(
    monkeypatch, tmp_path: Path
) -> None:
    """#1008: the refusal promises seven to sixty-four characters, the length of
    a SHA-256 object name. Each value is the PR head itself, so it resolves
    without a local object, and only the length check can refuse it."""
    pr_watch = _load_pr_watch()
    repo, _heads = _rounds_repo(tmp_path)
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)
    sha256_head = "a" * 64

    report = _record_round(
        monkeypatch, pr_watch, tmp_path, current=sha256_head, reviewed=sha256_head
    )
    assert report["head"] == sha256_head

    too_long = "b" * 65
    with pytest.raises(ValueError, match=r"is not a commit sha.*seven to sixty-four characters"):
        _record_round(monkeypatch, pr_watch, tmp_path, current=too_long, reviewed=too_long)
    assert [entry["head"] for entry in pr_watch.load_state(9)["review_rounds"]] == [sha256_head]


def test_record_round_refuses_a_hex_name_that_git_reads_as_a_ref(
    monkeypatch, tmp_path: Path
) -> None:
    """A branch named like a sha is resolved as that branch, not as an object."""
    pr_watch = _load_pr_watch()
    repo, (opening, fix, _side) = _rounds_repo(tmp_path)
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)
    shadow = "deadbee"
    assert not opening.startswith(shadow)
    _fixture_git(repo, "branch", shadow, opening)

    with pytest.raises(ValueError, match="a ref of that name shadows it"):
        _record_round(monkeypatch, pr_watch, tmp_path, current=fix, reviewed=shadow)

    assert not (tmp_path / "state" / "9.json").exists()


@pytest.mark.parametrize("length", [40, 10])
def test_record_round_refuses_an_annotated_tag_object_sha(
    monkeypatch, tmp_path: Path, length: int
) -> None:
    """An annotated tag's object sha is hex and resolves, but it peels to a
    commit whose sha it does not abbreviate, so it is refused, full or short."""
    pr_watch = _load_pr_watch()
    repo, (opening, fix, _side) = _rounds_repo(tmp_path)
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)
    _fixture_git(repo, "tag", "-a", "-m", "reviewed", "reviewed-tag", opening)
    tag_object = _fixture_git(repo, "rev-parse", "reviewed-tag")
    assert tag_object != opening

    with pytest.raises(ValueError, match="such as an annotated tag"):
        _record_round(monkeypatch, pr_watch, tmp_path, current=fix, reviewed=tag_object[:length])

    assert not (tmp_path / "state" / "9.json").exists()


def test_record_round_accepts_a_hex_name_that_is_a_ref_to_the_commit_it_abbreviates(
    monkeypatch, tmp_path: Path
) -> None:
    """The shadow check refuses a ref that resolves elsewhere, not every hex name
    that is also a ref: one pointing at the commit it abbreviates is that commit."""
    pr_watch = _load_pr_watch()
    repo, (opening, fix, _side) = _rounds_repo(tmp_path)
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)
    same = opening[:8]
    _fixture_git(repo, "branch", same, opening)

    recorded = _record_round(monkeypatch, pr_watch, tmp_path, current=fix, reviewed=same)

    assert recorded["recorded_round"] is True
    assert pr_watch.load_state(9)["review_rounds"][0]["head"] == opening


def test_record_review_counts_its_head_as_a_round(monkeypatch) -> None:
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "require_gh_backend", lambda operation: None)
    monkeypatch.setattr(
        pr_watch,
        "fetch_review_snapshot",
        lambda pr: {"number": pr, "headRefOid": "abc123", "reviews": []},
    )
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "ok")
    )
    monkeypatch.setattr(
        pr_watch,
        "load_state",
        lambda pr: {"review_rounds": [{"head": "h0", "source": "round"}]},
    )
    saved: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: saved.append(state))

    pr_watch.record_review(9, "fallback:panel", "abc123", lenses="adversarial,correctness", now=NOW)

    assert [entry["head"] for entry in saved[0]["review_rounds"]] == ["h0", "abc123"]
    assert saved[0]["review_rounds"][1]["source"] == "fallback:panel"


def test_a_poll_carries_the_recorded_rounds_forward(monkeypatch, tmp_path: Path) -> None:
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path)
    rounds = [{"head": "h0", "source": "round", "recorded_at": NOW.isoformat()}]
    pr_watch.save_state(9, {"review_rounds": rounds})
    view = _green_view(number=9)
    report = pr_watch.build_report(view, [], set(), review_rounds=rounds)

    pr_watch.persist_poll(9, report, set())

    assert pr_watch.load_state(9)["review_rounds"] == rounds


def test_a_plain_poll_reads_the_recorded_rounds_from_state(monkeypatch) -> None:
    """Through `main`: the summary is only worth anything if the poll call site
    hands it the state file's rounds."""
    pr_watch = _load_pr_watch()
    state = {"review_rounds": [{"head": h, "source": "round"} for h in ("h0", "h1")]}

    report = _poll_via_main(monkeypatch, pr_watch, state, _green_view(number=9))

    assert report["review_rounds"]["count"] == 2
    assert [entry["head"] for entry in report["review_rounds"]["reviewed_heads"]] == [
        "h0",
        "h1",
    ]


def test_a_plain_poll_counts_bot_reviews_against_the_configured_budget(monkeypatch) -> None:
    """Through `main`, both halves the budget rests on: the poll's own review
    list reaches the count, and the configured budget (not the default) sets the
    limit."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "_REVIEW_ROUND_BUDGET", 0)
    view = _green_view(number=9, reviews=[_bot_review("h9")])

    report = _poll_via_main(monkeypatch, pr_watch, {}, view)

    rounds = report["review_rounds"]
    assert rounds["reviewed_heads"] == [{"head": "h9", "by": ["coderabbit"]}]
    assert (rounds["budget"], rounds["limit"], rounds["spent"]) == (0, 1, True)
    assert rounds["next_round_needs_operator"] is True, "the head abc123 is unreviewed"


def test_round_summary_does_not_count_an_unsubmitted_bot_review() -> None:
    pr_watch = _load_pr_watch()
    reviews = [_bot_review("draft", state="PENDING"), _bot_review("real")]

    summary = pr_watch.review_round_summary([], reviews, "real", budget=2)

    assert [entry["head"] for entry in summary["reviewed_heads"]] == ["real"]


def test_record_round_cli_forwards_the_head_and_lenses(monkeypatch, capsys) -> None:
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 9)
    calls: list[tuple] = []

    def fake_record_round(pr, head, *, lenses=None, now=None):
        calls.append((pr, head, lenses))
        return {"pr": pr, "recorded_round": True, "head": head, "review_rounds": {}}

    monkeypatch.setattr(pr_watch, "record_round", fake_record_round)

    assert pr_watch.main(
        ["9", "--record-round", "--head", "abc123", "--lenses", "adversarial,correctness"]
    ) == 0

    assert calls == [(9, "abc123", "adversarial,correctness")]
    assert "recorded a review round at head abc123" in capsys.readouterr().out


def test_record_round_takes_the_current_head_without_a_local_commit(
    monkeypatch, tmp_path: Path
) -> None:
    """The reviewed head is the PR head itself: no local object is needed, so a
    checkout that has not fetched it can still count the round."""
    pr_watch = _load_pr_watch()
    repo, _heads = _rounds_repo(tmp_path)
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)
    remote_only = "f" * 40

    report = _record_round(
        monkeypatch, pr_watch, tmp_path, current=remote_only, reviewed=remote_only
    )

    assert report["head"] == remote_only
    assert report["review_rounds"]["head_reviewed"] is True


def test_head_alone_names_both_modes_that_take_it(capsys) -> None:
    pr_watch = _load_pr_watch()

    with pytest.raises(SystemExit):
        pr_watch.main(["9", "--head", "abc123"])

    assert (
        "--head is only valid with --record-review or --record-round"
        in capsys.readouterr().err
    )


def test_record_round_cli_requires_head(capsys) -> None:
    pr_watch = _load_pr_watch()

    with pytest.raises(SystemExit):
        pr_watch.main(["9", "--record-round"])

    assert "--record-round requires --head" in capsys.readouterr().err


@pytest.mark.parametrize(
    "extra, message",
    [
        (["--no-persist"], "--no-persist is only valid with a plain poll"),
        (["--all-comments", "--json"], "--all-comments is only valid with a plain poll"),
        (["--record-review", "fallback:panel"], "not allowed with argument"),
    ],
)
def test_record_round_cli_is_its_own_mode(capsys, extra: list[str], message: str) -> None:
    pr_watch = _load_pr_watch()

    with pytest.raises(SystemExit):
        pr_watch.main(["9", "--record-round", "--head", "abc123", *extra])

    assert message in capsys.readouterr().err


# --- cloud sessions: `gh` present but GraphQL refused; combined status 403 ----
#
# A Claude Code cloud session has `gh` on PATH, an egress proxy that refuses
# every GraphQL call, and a GitHub App token that reads check runs, reviews and
# comments over REST but gets 403 from the combined-status endpoint.

_GRAPHQL_REFUSED = "HTTP 403: GitHub GraphQL is not available from Claude Code sessions"


def _gh_on_path_with_graphql(
    module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    *,
    usable: bool,
    token: str | None = "cl0ud",
) -> list[list[str]]:
    """`gh` on PATH, the REAL probe restored, and `gh api graphql` answering
    ``usable``. Returns every argv the probe ran."""
    monkeypatch.setattr(module.shutil, "which", lambda _name: "/usr/bin/gh")
    monkeypatch.setattr(module, "_gh_graphql_usable", module._gh_graphql_usable_unpinned)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    if token is not None:
        monkeypatch.setenv("GH_TOKEN", token)
    probes: list[list[str]] = []

    class _Subprocess:
        SubprocessError = subprocess.SubprocessError
        TimeoutExpired = subprocess.TimeoutExpired
        CompletedProcess = subprocess.CompletedProcess

        @staticmethod
        def run(argv, **_kw):
            if list(argv[1:3]) != ["api", "graphql"]:
                raise AssertionError(f"only the GraphQL probe may spawn here: {argv}")
            probes.append(list(argv))
            return subprocess.CompletedProcess(
                argv, 0 if usable else 1, "", "" if usable else _GRAPHQL_REFUSED
            )

    monkeypatch.setattr(module, "subprocess", _Subprocess)
    return probes


def test_gh_with_graphql_refused_selects_rest_and_probes_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_watch = _load_pr_watch()
    probes = _gh_on_path_with_graphql(pr_watch, monkeypatch, usable=False)

    # One poll resolves the backend several times; every answer must agree, and
    # the network probe must run once — a probe that could flip mid-poll would
    # let `main` thread "gh" over data REST read.
    for _ in range(3):
        assert pr_watch._resolve_backend() == ("rest", "cl0ud")
    assert len(probes) == 1
    assert probes[0][0] == "/usr/bin/gh"
    assert "query=query{rateLimit{limit}}" in probes[0]
    assert pr_watch.rest_cannot_authorize_merge("rest") is not None
    assert "GraphQL API did not answer" in capsys.readouterr().err


def test_gh_with_graphql_working_still_selects_gh(monkeypatch: pytest.MonkeyPatch) -> None:
    pr_watch = _load_pr_watch()
    probes = _gh_on_path_with_graphql(pr_watch, monkeypatch, usable=True)

    assert pr_watch._resolve_backend() == ("gh", None)
    assert pr_watch._resolve_backend() == ("gh", None)
    assert len(probes) == 1


def test_gh_with_graphql_refused_and_no_token_is_actionable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()
    _gh_on_path_with_graphql(pr_watch, monkeypatch, usable=False, token=None)

    with pytest.raises(RuntimeError) as excinfo:
        pr_watch._resolve_backend()
    message = str(excinfo.value)
    assert "GraphQL" in message and "GH_TOKEN" in message
    # The write paths refuse rather than proceeding on either backend.
    with pytest.raises(RuntimeError):
        pr_watch.require_gh_backend("--record-review")


def test_gh_with_graphql_refused_refuses_the_write_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The REST bound must hold for a `gh` that is merely unable to reach
    GraphQL, not only for an absent one (issue #94)."""
    pr_watch = _load_pr_watch()
    _gh_on_path_with_graphql(pr_watch, monkeypatch, usable=False)

    with pytest.raises(RuntimeError, match="needs the `gh` backend"):
        pr_watch.require_gh_backend("--record-review")


@pytest.mark.parametrize(
    "failure",
    [OSError("exec format error"), subprocess.TimeoutExpired(["gh"], 20)],
)
def test_a_probe_that_cannot_run_reads_as_unusable(
    failure: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr_watch = _load_pr_watch()
    _gh_on_path_with_graphql(pr_watch, monkeypatch, usable=True)

    def _raise(*_a, **_k):
        raise failure

    monkeypatch.setattr(pr_watch.subprocess, "run", _raise)
    assert pr_watch._resolve_backend() == ("rest", "cl0ud")


def _cloud_rest_opener(
    module: ModuleType, monkeypatch: pytest.MonkeyPatch, *, status_code: int = 403
) -> list[str]:
    """The socket below `_http_get`: every read answers except the combined
    status, which answers ``status_code``."""
    attempted: list[str] = []
    bodies = {
        "/pulls/9/reviews": [],
        "/pulls/9/comments": [],
        "/issues/9/comments": [],
        "/commits/deadbee/check-runs": {
            "total_count": 1,
            "check_runs": [
                {
                    "name": "Test",
                    "status": "completed",
                    "conclusion": "success",
                    "output": {"title": ""},
                    "started_at": "2026-10-11T08:00:00Z",
                    "app": {"slug": "github-actions"},
                }
            ],
        },
        "/pulls/9": {
            "number": 9,
            "title": "cloud",
            "html_url": "https://github.com/owner/repo/pull/9",
            "state": "open",
            "draft": False,
            "comments": 0,
            "review_comments": 0,
            "base": {"ref": "main", "sha": "base000"},
            "mergeable_state": "clean",
            "head": {"sha": "deadbee"},
            "body": "",
        },
    }

    class _Resp:
        def __init__(self, body: object) -> None:
            self._body = json.dumps(body).encode()
            self.headers: dict[str, str] = {}

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class _Opener:
        @staticmethod
        def open(req, timeout=None):
            url = req.full_url
            attempted.append(url)
            path = urllib.parse.urlsplit(url).path
            if path.endswith("/commits/deadbee/status"):
                raise urllib.error.HTTPError(
                    url, status_code, "Forbidden", {}, io.BytesIO(b"{}")
                )
            for fragment, body in bodies.items():
                if path.endswith(fragment):
                    return _Resp(body)
            raise AssertionError(f"unrouted GET {url}")

    monkeypatch.setattr(module, "_opener", _Opener)
    monkeypatch.setattr(module, "_rest_repo_slug", lambda: ("owner", "repo"))
    return attempted


def test_cloud_poll_reports_and_names_the_unreadable_statuses(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The acceptance case end to end: `gh` on PATH with GraphQL refused, and a
    REST token that cannot read the combined status. The poll exits 0 with a
    report that names the gap, and never reads it as zero statuses or green."""
    pr_watch = _load_pr_watch()
    _gh_on_path_with_graphql(pr_watch, monkeypatch, usable=False)
    attempted = _cloud_rest_opener(pr_watch, monkeypatch)

    def _no_gh_call(*_a, **_k):
        raise AssertionError("no `gh` call may run once GraphQL is refused")

    monkeypatch.setattr(pr_watch, "_gh", _no_gh_call)

    assert pr_watch.main(["9", "--json", "--no-persist"]) == 0
    report = json.loads(capsys.readouterr().out)

    assert report["backend"] == "rest"
    assert [gap["surface"] for gap in report["unavailable_reads"]] == ["commit-statuses"]
    assert report["unavailable_reads"][0]["url"].endswith("/commits/deadbee/status?per_page=100")
    assert "403" in report["unavailable_reads"][0]["reason"]
    assert any(
        b.startswith("commit-statuses could not be read") for b in report["merge_blockers"]
    )
    assert report["mergeable"] is False
    # The bot guards read the status surface (#23), so they are not "ok".
    assert report["review_bots"]["signal"] == "unavailable"
    # The surfaces that WERE readable were read.
    assert any("/check-runs" in url for url in attempted)
    assert any("/issues/9/comments" in url for url in attempted)


def test_the_render_names_an_unreadable_surface() -> None:
    pr_watch = _load_pr_watch()
    pr_watch._unavailable_reads.append(
        {
            "surface": "commit-statuses",
            "url": "https://api.github.com/repos/o/r/commits/abc/status",
            "reason": "403",
        }
    )
    pr_watch._unavailable_reads.append(dict(pr_watch._unavailable_reads[0]))
    report = pr_watch.build_report(_green_view(headRefOid="abc"), [], set(), backend="rest")
    assert len(report["unavailable_reads"]) == 1, "one surface read twice is one gap"
    other = dict(pr_watch._unavailable_reads[0], url="https://api.github.com/repos/o/r/commits/def/status")
    pr_watch._unavailable_reads.append(other)
    distinct = pr_watch.build_report(_green_view(headRefOid="abc"), [], set(), backend="rest")
    assert len(distinct["unavailable_reads"]) == 2, "two URLs are two gaps"
    text = pr_watch.render(report)
    assert "commit-statuses could NOT be read" in text
    assert "not green" in text


def test_build_report_blocks_the_merge_on_an_unreadable_surface_on_any_backend() -> None:
    """The blocker is not REST's poll-only bound under another name: lifting
    #94 must not lift it."""
    pr_watch = _load_pr_watch()
    pr_watch._unavailable_reads.append(
        {"surface": "commit-statuses", "url": "u", "reason": "403"}
    )
    report = pr_watch.build_report(_green_view(headRefOid="abc"), [], set(), backend="gh")
    assert "commit-statuses could not be read — the check rollup omits it, so its state is unknown, not green" in report["merge_blockers"]
    assert report["mergeable"] is False


@pytest.mark.parametrize("code", [401, 404, 500])
def test_only_a_403_on_the_combined_status_is_tolerated(
    code: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    _cloud_rest_opener(pr_watch, monkeypatch, status_code=code)

    with pytest.raises(RuntimeError, match=f"failed \\({code} "):
        pr_watch.fetch_pr_view(9)
    assert pr_watch._unavailable_reads == []


@pytest.mark.parametrize(
    "fragment",
    ["/check-runs", "/pulls/9?", "/pulls/9/reviews", "/issues/9/comments", "/pulls/9/comments"],
)
def test_a_403_on_another_rest_read_still_fails_the_poll(
    fragment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    _cloud_rest_opener(pr_watch, monkeypatch)
    real_open = pr_watch._opener.open

    class _Opener:
        @staticmethod
        def open(req, timeout=None):
            path = urllib.parse.urlsplit(req.full_url).path
            target = fragment.rstrip("?")
            hit = path.endswith(target) if fragment.endswith("?") else fragment in req.full_url
            if hit:
                raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(b"{}"))
            return real_open(req, timeout=timeout)

    monkeypatch.setattr(pr_watch, "_opener", _Opener)
    with pytest.raises(RuntimeError, match="failed \\(403 "):
        pr_watch.fetch_pr_view(9)


def test_the_probe_is_bounded_by_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hung probe must not hang the poll: the timeout is passed, not assumed."""
    pr_watch = _load_pr_watch()
    _gh_on_path_with_graphql(pr_watch, monkeypatch, usable=True)
    seen_kwargs: list[dict] = []

    def _run(argv, **kw):
        seen_kwargs.append(kw)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(pr_watch.subprocess, "run", _run)
    assert pr_watch._resolve_backend() == ("gh", None)
    assert isinstance(seen_kwargs[0].get("timeout"), (int, float))
    assert 0 < seen_kwargs[0]["timeout"] <= 60


def test_unread_statuses_make_the_bot_read_unavailable_by_the_explicit_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pinned on the guard itself, not on the TypeError `_rest_check_rows`
    would raise over `None` and the broad handler would absorb."""
    pr_watch = _load_pr_watch()
    _no_gh(pr_watch, monkeypatch)
    real_rows = pr_watch._rest_check_rows

    def _rows(check_runs, statuses, **kw):
        assert statuses is not None, "statuses=None reached _rest_check_rows"
        return real_rows(check_runs, statuses, **kw)

    monkeypatch.setattr(pr_watch, "_rest_check_rows", _rows)
    details = pr_watch.fetch_check_details(
        9,
        bots=("coderabbit",),
        rest_reads=pr_watch.RestCheckReads("deadbee", [], None),
    )
    assert details == pr_watch.CheckDetails([], "unavailable")


# --- #94 step 1: REST reads judged complete from the data, not only the ceiling.
# A test that pins a re-audit row (on #94) names it. Incomplete reads are recorded in
# `truncated_reads` like a ceiling truncation and, like it, gate nothing.


def _one_page(pr_watch, monkeypatch: pytest.MonkeyPatch, body) -> None:
    """Answer every GET with ``body`` and no ``Link`` header."""
    monkeypatch.setattr(pr_watch, "_http_get", lambda url, token, _b=body, **_kw: (_b, None))


@pytest.mark.parametrize("key", ["check_runs", "statuses"])
def test_a_wrapped_read_short_of_its_total_count_is_recorded(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], key: str
) -> None:
    """Rows 2 and 5: a page that says `total_count: 3` but carries one row and no
    `Link` used to read as the whole rollup, so the two unread checks were simply
    absent. Now it is recorded as incomplete, and the rows that did arrive are kept.
    """
    pr_watch = _load_pr_watch()
    _one_page(pr_watch, monkeypatch, {"total_count": 3, key: [{"name": "c"}]})
    items = pr_watch._http_get_all_wrapped("https://api.github.com/w?per_page=100", "t", key)
    assert items == [{"name": "c"}]
    assert pr_watch._truncated_reads == ["https://api.github.com/w?per_page=100"]
    assert "INCOMPLETE (1 of total_count 3 read)" in capsys.readouterr().err


def test_a_wrapped_read_that_meets_its_total_count_records_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The counter-case: a complete read must stay silent, or every poll warns.
    More rows than the count is not a gap either: a check that started between
    GitHub computing the count and serving the page."""
    pr_watch = _load_pr_watch()
    _one_page(pr_watch, monkeypatch, {"total_count": 1, "check_runs": [{"name": "c"}]})
    pr_watch._http_get_all_wrapped("https://api.github.com/w", "t", "check_runs")
    _one_page(
        pr_watch, monkeypatch, {"total_count": 1, "check_runs": [{"name": "c"}, {"name": "d"}]}
    )
    pr_watch._http_get_all_wrapped("https://api.github.com/w", "t", "check_runs")
    assert pr_watch._truncated_reads == []
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("count", [None, "3", True, -1, 2.0])
def test_a_wrapped_page_without_a_usable_total_count_raises(
    monkeypatch: pytest.MonkeyPatch, count
) -> None:
    """Rows 2 and 5, structurally: a body with no integer `total_count` is not this
    endpoint's shape, so nothing it says about completeness can be trusted.
    `True` is listed because `bool` is an `int` subclass in Python.
    """
    pr_watch = _load_pr_watch()
    body = {"check_runs": []}
    if count is not None:
        body["total_count"] = count
    _one_page(pr_watch, monkeypatch, body)
    with pytest.raises(RuntimeError, match="no usable 'total_count'"):
        pr_watch._http_get_all_wrapped("https://api.github.com/w", "t", "check_runs")


@pytest.mark.parametrize("element", ["x", 1, None, ["nested"]])
def test_both_readers_raise_on_a_non_object_element(
    monkeypatch: pytest.MonkeyPatch, element
) -> None:
    """Row 3: the row builders `continue`d past a non-object element, so a
    garbled failing check vanished and left `all_green` true. Both readers raise.
    """
    pr_watch = _load_pr_watch()
    _one_page(pr_watch, monkeypatch, {"total_count": 2, "check_runs": [{"name": "c"}, element]})
    with pytest.raises(RuntimeError, match="element, expected JSON objects"):
        pr_watch._http_get_all_wrapped("https://api.github.com/w", "t", "check_runs")

    _one_page(pr_watch, monkeypatch, [{"id": 1}, element])
    with pytest.raises(RuntimeError, match="element, expected JSON objects"):
        pr_watch._http_get_all("https://api.github.com/a", "t")


def test_a_bare_array_read_short_of_its_expected_count_is_recorded(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Row 8, at the helper: fewer items than the caller's count is a gap.
    More is not (a comment posted between the two reads), and an equal count is
    complete."""
    pr_watch = _load_pr_watch()
    _one_page(pr_watch, monkeypatch, [{"id": 1}])
    url = "https://api.github.com/c?per_page=100"

    pr_watch._http_get_all(url, "t", expected_count=1)
    pr_watch._http_get_all(url, "t", expected_count=0)
    assert pr_watch._truncated_reads == []

    pr_watch._http_get_all(url, "t", expected_count=2)
    assert pr_watch._truncated_reads == [url]
    assert "1 items read, the pull request counts 2" in capsys.readouterr().err

    # Recorded every time, warned once per URL, as the ceiling case is.
    pr_watch._http_get_all(url, "t", expected_count=2)
    assert pr_watch._truncated_reads == [url, url]
    assert capsys.readouterr().err == ""

    # The strongest case: the surface comes back empty though the PR counts some.
    _one_page(pr_watch, monkeypatch, [])
    pr_watch._http_get_all("https://api.github.com/e", "t", expected_count=2)
    assert pr_watch._truncated_reads == [url, url, "https://api.github.com/e"]


def test_a_count_read_that_hits_the_ceiling_is_recorded_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ceiling and the count are one verdict on one read, not two."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch,
        "_http_get",
        lambda url, token, **_kw: ([{"id": 1}], '<https://api.github.com/n>; rel="next"'),
    )
    pr_watch._http_get_all("https://api.github.com/c", "t", max_pages=1, expected_count=5)
    assert pr_watch._truncated_reads == ["https://api.github.com/c"]


def test_a_read_without_a_count_is_not_judged_by_page_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rows 7 and 9 stay open for reviews: a full last page is not treated as
    suspect, because a complete list an exact multiple of `per_page` long would
    flag every poll, and session-start would report a quiet PR's review findings
    unavailable indefinitely."""
    pr_watch = _load_pr_watch()
    _one_page(pr_watch, monkeypatch, [{"id": i} for i in range(100)])
    pr_watch._http_get_all("https://api.github.com/r?per_page=100", "t")
    assert pr_watch._truncated_reads == []


def test_an_incomplete_read_is_reported_but_does_not_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Step 1 records and does not gate, as the ceiling case does (see
    `test_a_truncated_read_is_reported_but_does_not_gate`). Gating belongs with
    any later change that lets REST authorize a merge."""
    pr_watch = _load_pr_watch()
    _one_page(pr_watch, monkeypatch, {"total_count": 5, "check_runs": []})
    pr_watch._http_get_all_wrapped("https://api.github.com/w", "t", "check_runs")

    report = pr_watch.build_report(
        _green_view(), [], set(), check_details=pr_watch.CheckDetails([], "skipped")
    )
    assert report["truncated_reads"] == ["https://api.github.com/w"]
    assert report["converged"] is True
    # The render names both causes, not only the ceiling.
    assert "hit the page ceiling or ended short of GitHub's count" in pr_watch.render(report)


def _rest_view_routes(pr_watch, monkeypatch: pytest.MonkeyPatch, pr_body: dict, *, comments=0, inline=0):
    """Route the REST view's reads: ``pr_body`` for the PR, empty check surfaces,
    and ``comments`` / ``inline`` items on the two comment surfaces."""

    def _get(url, token, **_kw):
        if url.endswith("/pulls/9"):
            return pr_body, None
        if "/check-runs" in url:
            return {"total_count": 0, "check_runs": []}, None
        if "/status" in url:
            return {"total_count": 0, "statuses": []}, None
        if "/issues/9/comments" in url:
            return [{"id": i} for i in range(comments)], None
        if "/pulls/9/comments" in url:
            return [{"id": i} for i in range(inline)], None
        return [], None

    _no_gh(pr_watch, monkeypatch)
    monkeypatch.setattr(pr_watch, "_http_get", _get)


def _pr_body(**overrides) -> dict:
    body = {
        "number": 9,
        "state": "open",
        "draft": False,
        "comments": 0,
        "review_comments": 0,
        "head": {"sha": "s"},
    }
    body.update(overrides)
    return body


@pytest.mark.parametrize("draft", ["missing", None, "false", 0, 1])
def test_a_pr_body_without_a_boolean_draft_raises(
    monkeypatch: pytest.MonkeyPatch, draft
) -> None:
    """Row 13: `bool(pr_data.get("draft"))` turned a missing field into "not a
    draft", which drops the draft merge blocker on a body that never said."""
    pr_watch = _load_pr_watch()
    body = _pr_body()
    if draft == "missing":
        del body["draft"]
    else:
        body["draft"] = draft
    _rest_view_routes(pr_watch, monkeypatch, body)
    with pytest.raises(RuntimeError, match="no boolean draft field"):
        pr_watch.fetch_pr_view(9)


@pytest.mark.parametrize("field", ["comments", "review_comments"])
@pytest.mark.parametrize("value", ["missing", None, "2", True, -1])
def test_a_pr_body_without_usable_comment_counts_raises(
    monkeypatch: pytest.MonkeyPatch, field: str, value
) -> None:
    """Row 8: the counts are what the comment reads are judged against,
    so a body without them cannot vouch for those reads."""
    pr_watch = _load_pr_watch()
    body = _pr_body()
    if value == "missing":
        del body[field]
    else:
        body[field] = value
    _rest_view_routes(pr_watch, monkeypatch, body)
    with pytest.raises(RuntimeError, match=f"no usable {field} count"):
        pr_watch.fetch_pr_view(9)


@pytest.mark.parametrize(
    ("field", "surface"),
    [("comments", "issues/9/comments"), ("review_comments", "pulls/9/comments")],
)
def test_a_comment_surface_short_of_the_pr_count_is_recorded(
    monkeypatch: pytest.MonkeyPatch, field: str, surface: str
) -> None:
    """Row 8, end to end: the PR says 2, the surface returns 1 with no
    `Link`. That surface, and only that one, is recorded. Each count is wired to
    its own surface, so swapping them fails one case of this test."""
    pr_watch = _load_pr_watch()
    _rest_view_routes(
        pr_watch,
        monkeypatch,
        _pr_body(**{field: 2}),
        comments=1 if field == "comments" else 0,
        inline=1 if field == "review_comments" else 0,
    )
    pr_watch.fetch_pr_view(9)
    assert len(pr_watch._truncated_reads) == 1
    assert surface in pr_watch._truncated_reads[0]


def test_the_largest_total_count_across_pages_is_the_measure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A check that starts between page reads raises `total_count` on the later
    page. Judging against the first page's count alone would call the read whole."""
    pr_watch = _load_pr_watch()
    # Both orders: rising pins against the first page's count, falling against
    # the last page's.
    for counts in ((1, 3), (3, 1)):
        pages = iter(
            [
                ({"total_count": counts[0], "check_runs": [{"name": "a"}]}, '<https://api.github.com/p2>; rel="next"'),
                ({"total_count": counts[1], "check_runs": [{"name": "b"}]}, None),
            ]
        )
        monkeypatch.setattr(pr_watch, "_http_get", lambda url, token, _p=pages, **_kw: next(_p))
        pr_watch._truncated_reads.clear()
        pr_watch._http_get_all_wrapped("https://api.github.com/w", "t", "check_runs")
        assert pr_watch._truncated_reads == ["https://api.github.com/w"], counts


# --------------------------------------------------------------------------- #
# --repair-pending: a receipt whose repair is still local holds the gate (#1288)
# --------------------------------------------------------------------------- #


def test_a_repair_pending_receipt_at_the_head_is_not_mergeable() -> None:
    """#1284's exact shape. A delta pass left LOW findings, the receipt was
    recorded at the reviewed head so the next delta could compose on it, and the
    repair was committed but not pushed. Without the hold, that head read
    `mergeable` and was merged without the repair."""
    pr_watch = _load_pr_watch()
    view = _green_view()

    held = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={
            "head": "abc123",
            "source": "fallback:panel",
            "repair_pending": True,
        },
        **_settled(view),
    )
    plain = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={"head": "abc123", "source": "fallback:panel"},
        **_settled(view),
    )

    assert plain["mergeable"] is True
    assert held["review_evidence"]["valid"] is True
    assert held["converged"] is True
    assert held["mergeable"] is False
    assert held["done"] is False
    assert [b for b in held["merge_blockers"] if "--repair-pending" in b]
    assert "--repair-pending" in pr_watch.render(held)


def test_pushing_the_repair_releases_the_hold() -> None:
    """The head moving is what ends the hold: the receipt stops applying, and
    the gate falls back to asking for evidence at the new head, as for any push."""
    pr_watch = _load_pr_watch()
    view = _green_view(headRefOid="def456")

    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={
            "head": "abc123",
            "source": "fallback:panel",
            "repair_pending": True,
        },
        **_settled(view),
    )

    assert not [b for b in report["merge_blockers"] if "--repair-pending" in b]
    assert "independent review evidence is missing for current head" in (
        report["merge_blockers"]
    )


def test_bot_coverage_does_not_answer_a_pending_repair() -> None:
    """The hold is route-independent: a bot review at the same head is a review
    of the diff without the repair the receipt says is coming."""
    pr_watch = _load_pr_watch()
    view = _green_view(
        reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z")]
    )

    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={
            "head": "abc123",
            "source": "fallback:panel",
            "repair_pending": True,
        },
        **_settled(view),
    )

    assert report["review_evidence"]["bots"] == ["coderabbit"]
    assert report["mergeable"] is False


@pytest.mark.parametrize(
    ("value", "holds"),
    [(True, True), ("yes", True), (1, True), (None, True), (False, False)],
)
def test_only_an_explicit_false_reads_as_no_repair_pending(
    value: object, holds: bool
) -> None:
    """The state file is plain JSON anything can edit, so every value but an
    absent key or `false` holds: a malformed flag fails closed."""
    pr_watch = _load_pr_watch()
    view = _green_view()

    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={
            "head": "abc123",
            "source": "fallback:panel",
            "repair_pending": value,
        },
        **_settled(view),
    )

    assert report["mergeable"] is (not holds)


def test_record_review_stores_the_hold_only_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path)
    monkeypatch.setattr(
        pr_watch,
        "_gh_json",
        lambda _args: {"number": 7, "headRefOid": "reviewed-head"},
    )

    held = pr_watch.record_review(
        7, "fallback:codex", "reviewed-head", repair_pending=True
    )
    assert held["review_receipt"]["repair_pending"] is True
    assert pr_watch.load_state(7)["review_receipt"]["repair_pending"] is True
    assert "repair pending" in pr_watch.render_record_review(held)

    released = pr_watch.record_review(7, "fallback:codex", "reviewed-head")
    assert "repair_pending" not in released["review_receipt"]
    assert "repair_pending" not in pr_watch.load_state(7)["review_receipt"]


def test_the_repair_pending_flag_is_only_valid_with_record_review(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pr_watch = _load_pr_watch()

    with pytest.raises(SystemExit):
        pr_watch.main(["9", "--repair-pending"])

    assert "--repair-pending is only valid with --record-review" in (
        capsys.readouterr().err
    )


def test_the_workflow_orders_the_repair_push_before_the_stamp() -> None:
    workflow = " ".join(
        read_workflow(
            REPO_ROOT / "docs" / "agentic-dev-kit" / "workflows" / "pr-watch.md"
        ).split()
    )

    assert (
        "record it with `--repair-pending`, then push the repair at once and run "
        "the test stamp after." in workflow
    )
    assert "GitHub's merge button and `gh pr merge` do not read it" in workflow


def test_a_composed_hold_is_withdrawn_by_composing_on_its_own_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The withdrawal the blocker text and pr-watch.md name, on the receipt shape
    the `--repair-pending` route is used with. Repeating the original
    `--compose-parent` is refused, since the held receipt is now the standing one;
    composing on the held head itself is accepted and drops the hold."""
    pr_watch = _load_pr_watch()
    parent = {
        "head": "parent-head",
        "source": "fallback:panel",
        "lenses": ["adversarial", "correctness"],
    }
    held, _ = _record_composed(monkeypatch, pr_watch, parent, repair_pending=True)
    assert held["repair_pending"] is True

    with pytest.raises(ValueError, match="does not match the standing receipt head"):
        _record_composed(monkeypatch, pr_watch, held)

    released, _ = _record_composed(monkeypatch, pr_watch, held, parent="final-head")
    assert "repair_pending" not in released
    assert released["coverage"]["deltas"][-1]["paths"] == []
    assert pr_watch._validate_composed_coverage(released, "final-head") == (True, None)
    assert released["coverage"]["full_parent"]["head"] == "parent-head"

    view = _green_view(headRefOid="final-head")
    report = pr_watch.build_report(
        view, [], set(), review_receipt=released, **_settled(view)
    )
    assert not [b for b in report["merge_blockers"] if "--repair-pending" in b]


def test_the_blocker_names_both_withdrawals() -> None:
    pr_watch = _load_pr_watch()
    view = _green_view()
    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={
            "head": "abc123",
            "source": "fallback:panel",
            "repair_pending": True,
        },
        **_settled(view),
    )

    (blocker,) = [b for b in report["merge_blockers"] if "--repair-pending" in b]
    assert "push the repair" in blocker
    assert "record the pass again at this head without the flag" in blocker
    assert "--compose-parent <this head>" in blocker


def test_bot_coverage_does_not_answer_a_pending_repair_on_an_invalid_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The case where the route label is not `receipt`: the held receipt is at
    the head but its composed coverage does not validate, and the bot's review
    alone makes the evidence valid. The hold still applies."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch,
        "_validate_composed_coverage",
        lambda receipt, head, **kw: (False, "boundary is not ancestral"),
    )
    view = _green_view(
        reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z")]
    )

    report = pr_watch.build_report(
        view,
        [],
        set(),
        review_receipt={
            "head": "abc123",
            "source": "fallback:delta",
            "repair_pending": True,
            "coverage": {"version": 1},
        },
        **_settled(view),
    )

    assert report["review_evidence"]["route"] == "bot-coverage"
    assert [b for b in report["merge_blockers"] if "--repair-pending" in b]


def test_the_cli_threads_repair_pending_to_the_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The flag reaching `record_review` from argv, so a dropped argument cannot
    leave `--repair-pending` accepted and inert."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 9)
    monkeypatch.setattr(
        pr_watch, "_gh_json", lambda args: {"number": 9, "headRefOid": "abc123"}
    )
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "ok")
    )
    saved: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: saved.append(state))
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {})

    argv = ["9", "--record-review", "fallback:panel", "--head", "abc123"]
    assert pr_watch.main([*argv, "--repair-pending"]) == 0
    assert saved[-1]["review_receipt"]["repair_pending"] is True
    assert pr_watch.main(argv) == 0
    assert "repair_pending" not in saved[-1]["review_receipt"]


def test_the_workflow_says_when_a_valid_head_needs_the_push_first() -> None:
    workflow = " ".join(
        read_workflow(
            REPO_ROOT / "docs" / "agentic-dev-kit" / "workflows" / "pr-watch.md"
        ).split()
    )

    assert (
        "When current-head `review_evidence` is already valid, a repair you have "
        "not pushed leaves that head `mergeable`." in workflow
    )
    assert "acknowledge them after the repair is pushed, not before" in workflow
    assert "a composed delta receipt with `--compose-parent <this head>`" in workflow


# --------------------------------------------------------------------------- #
# The operator subscription route (#1534 step 2)
# --------------------------------------------------------------------------- #

_OPERATOR_FACTS = {
    "author": "operator",
    "author_type": "User",
    "association": "OWNER",
    "head_repo": "owner/repo",
    "base_repo": "owner/repo",
    "base_sha": "a" * 40,
}


@pytest.mark.parametrize(
    ("change", "logins", "refusal"),
    [
        ({}, ["operator"], None),
        ({"author": "Operator"}, ["operator"], None),
        ({"association": "MEMBER"}, ["operator"], None),
        ({"association": "COLLABORATOR"}, ["operator"], None),
        ({}, [], "the route is off"),
        ({"head_repo": "someone/repo"}, ["operator"], "not this repository"),
        ({"head_repo": None}, ["operator"], "head repository could not be read"),
        ({"author": "someone"}, ["operator"], "not a configured operator login"),
        ({"author_type": "Bot"}, ["operator"], "is not a user account"),
        ({"author_type": None}, ["operator"], "is not a user account"),
        ({"association": "CONTRIBUTOR"}, ["operator"], "association is CONTRIBUTOR"),
        ({"association": None}, ["operator"], "association is None"),
        ({"author": None}, ["operator"], "author could not be read"),
        ({"base_repo": None}, ["operator"], "not this repository"),
    ],
)
def test_the_subscription_route_admits_only_the_operators_own_same_repo_pr(
    change: dict, logins: list[str], refusal: str | None
) -> None:
    """Each case the enumeration beside the predicate names, by its answer."""
    pr_watch = _load_pr_watch()
    problem = pr_watch.subscription_route_problem({**_OPERATOR_FACTS, **change}, logins)
    if refusal is None:
        assert problem is None
    else:
        assert problem is not None and refusal in problem, problem


def test_unreadable_route_facts_refuse() -> None:
    pr_watch = _load_pr_watch()
    assert "could not be read" in pr_watch.subscription_route_problem(None, ["operator"])


def _route_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str, str]:
    """A repository whose base commit has the route off and whose head turns it on."""
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)
    env = isolated_git_env()
    repo = tmp_path / "repo"
    (repo / "config").mkdir(parents=True)
    config = repo / "config" / "dev-model.yaml"

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q")
    (repo / ".gitignore").write_text("config/*.local.yaml\n")
    config.write_text(
        "review:\n  fallback_panel:\n    subscription_route:\n      operator_logins: []\n"
    )
    git("add", "-A")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    config.write_text(
        "review:\n  fallback_panel:\n    subscription_route:\n      operator_logins: [operator]\n"
    )
    git("commit", "-qam", "candidate turns the route on")
    return repo, base, git("rev-parse", "HEAD")


def test_the_route_reads_its_logins_at_the_base_not_the_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pull request that adds its author to the list does not qualify by it."""
    pr_watch = _load_pr_watch()
    repo, base, head = _route_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)
    assert pr_watch.subscription_route_logins(base) == []
    assert pr_watch.subscription_route_logins(head) == ["operator"]
    assert "the route is off" in pr_watch.subscription_route_problem(
        _OPERATOR_FACTS, pr_watch.subscription_route_logins(base)
    )


def test_the_untracked_overlay_turns_the_route_on_over_the_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """How the kit turns the route on for itself while the tracked file ships it off."""
    pr_watch = _load_pr_watch()
    repo, base, _head = _route_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)
    (repo / "config" / "dev-model.local.yaml").write_text(
        "review:\n  fallback_panel:\n    subscription_route:\n      operator_logins: [operator]\n"
    )
    assert pr_watch.subscription_route_logins(base) == ["operator"]


def test_a_linked_worktree_without_an_overlay_names_the_checkout_to_run_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1607: a plain linked worktree reads the primary's receipts but not its overlay,
    and the refusal blamed an overlay the worktree does not have."""
    pr_watch = _load_pr_watch()
    repo, base, _head = _route_repo(tmp_path, monkeypatch)
    overlay = "config/dev-model.local.yaml"
    listed = "review:\n  fallback_panel:\n    subscription_route:\n      operator_logins: [operator]\n"
    (repo / overlay).write_text(listed)
    linked = tmp_path / "task"
    subprocess.run(["git", "worktree", "add", "-q", "--detach", str(linked), base],
                   cwd=repo, env=isolated_git_env(), check=True)

    def problem(checkout: Path, state_root: Path) -> str | None:
        monkeypatch.setattr(pr_watch, "REPO_ROOT", checkout)
        monkeypatch.setattr(pr_watch, "_STATE_ROOT", state_root)
        logins = pr_watch.subscription_route_logins(base)
        return pr_watch.subscription_route_problem(_OPERATOR_FACTS, logins)

    general = "in the local overlay, or the overlay sets it empty"
    # `git worktree list` prints the resolved path, as the engine's own REPO_ROOT is.
    primary = Path(os.path.realpath(repo))
    assert problem(primary, primary / "state") is None
    named = problem(linked, primary / "state")
    assert named.startswith("the route is off: ")
    assert f"this checkout ({linked}) has no local overlay (dev-model.local.yaml)" in named
    assert f"belong to {primary}, whose overlay it does not read: if that overlay turns" in named
    assert general not in named
    # The general wording stays where that is not the cause: a sandboxed state root,
    # a worktree with an overlay of its own, and a primary checkout.
    assert general in problem(linked, tmp_path / "sandbox")
    (linked / overlay).write_text(listed.replace("[operator]", "[]"))
    assert general in problem(linked, primary / "state")
    (repo / overlay).unlink()
    assert general in problem(primary, primary / "state")
    # Neither checkout has an overlay, the shipped default: running from the primary
    # would not help, so the instruction is conditional.
    (linked / overlay).unlink()
    assert "if that overlay turns the route on, run this from there" in problem(
        linked, primary / "state"
    )


def test_a_tracked_overlay_refuses_the_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A committed overlay would turn the route on for every checkout of its branch."""
    pr_watch = _load_pr_watch()
    repo, base, _head = _route_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(pr_watch, "REPO_ROOT", repo)
    overlay = repo / "config" / "dev-model.local.yaml"
    overlay.write_text(
        "review:\n  fallback_panel:\n    subscription_route:\n      operator_logins: [operator]\n"
    )
    subprocess.run(
        ["git", "add", "-f", str(overlay)], cwd=repo, env=isolated_git_env(), check=True
    )
    with pytest.raises(ValueError, match="tracked by Git"):
        pr_watch.subscription_route_logins(base)


@pytest.mark.parametrize("base", [None, "", "HEAD", "main"])
def test_an_unknown_base_refuses_the_route(base: object) -> None:
    pr_watch = _load_pr_watch()
    with pytest.raises(ValueError, match="base commit is unknown"):
        pr_watch.subscription_route_logins(base)


def test_check_subscription_route_fails_closed_on_any_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr_watch = _load_pr_watch()

    def boom(pr: int) -> dict:
        raise RuntimeError("gh: not found")

    monkeypatch.setattr(pr_watch, "fetch_route_facts", boom)
    assert "could not be read" in pr_watch.check_subscription_route(9)


_QUALIFYING_FACTS = {
    "author": "alice", "author_type": "User", "association": "OWNER",
    "head_repo": "o/r", "base_repo": "o/r", "base_sha": "b" * 40, "head_sha": "c" * 40,
}


@pytest.mark.parametrize(
    ("base", "head", "expect"),
    [
        (None, None, None),
        ("B" * 40, None, None),
        (None, "C" * 40, None),
        ("d" * 40, None, "is not the base its operator logins were read at"),
        (None, "e" * 40, "is not the commit under review"),
    ],
)
def test_the_route_binds_to_the_forges_base_and_head(
    monkeypatch: pytest.MonkeyPatch, base, head, expect
) -> None:
    """#1566, CodeRabbit: a retargeted base between the poll's two reads, or a
    head the forge does not report for this pull request, refuses the route."""
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "subscription_route_logins", lambda base: ["alice"])
    monkeypatch.setattr(pr_watch, "fetch_route_facts", lambda pr: dict(_QUALIFYING_FACTS))
    verdict = pr_watch.check_subscription_route(9, base, head)
    if expect is None:
        assert verdict is None
    else:
        assert expect in verdict


def test_route_facts_carry_the_forges_head_sha(monkeypatch: pytest.MonkeyPatch) -> None:
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(
        pr_watch, "_gh_json",
        lambda _args: {"head": {"sha": "c" * 40, "repo": {"full_name": "o/r"}}},
    )
    assert pr_watch.fetch_route_facts(9)["head_sha"] == "c" * 40


def _record_with_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pr_watch, problem: str | None, **kw
) -> dict:
    monkeypatch.setattr(pr_watch, "STATE_DIR", tmp_path)
    monkeypatch.setattr(
        pr_watch, "_gh_json", lambda _args: {"number": 7, "headRefOid": "reviewed-head"}
    )
    monkeypatch.setattr(pr_watch, "check_subscription_route", lambda pr: problem)
    return pr_watch.record_review(7, "fallback:panel", "reviewed-head", **kw)


def test_record_review_stores_the_boundary_for_a_qualifying_pr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr_watch = _load_pr_watch()
    report = _record_with_route(tmp_path, monkeypatch, pr_watch, None, route="subscription")
    assert report["review_receipt"]["boundary"] == "none (operator-authored, subscription)"
    assert pr_watch.load_state(7)["review_receipt"]["boundary"] == (
        "none (operator-authored, subscription)"
    )
    assert "no credential-free boundary" in pr_watch.render_record_review(report)


def test_record_review_refuses_the_route_and_saves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr_watch = _load_pr_watch()
    with pytest.raises(ValueError, match="--route subscription is refused.*not a configured"):
        _record_with_route(
            tmp_path, monkeypatch, pr_watch,
            "the PR's author x is not a configured operator login", route="subscription",
        )
    assert "review_receipt" not in pr_watch.load_state(7)


def test_record_review_without_the_route_records_no_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr_watch = _load_pr_watch()
    report = _record_with_route(tmp_path, monkeypatch, pr_watch, "unused")
    assert "boundary" not in report["review_receipt"]


def test_record_review_refuses_an_unknown_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr_watch = _load_pr_watch()
    with pytest.raises(ValueError, match="unknown review route"):
        _record_with_route(tmp_path, monkeypatch, pr_watch, None, route="host")


def test_the_disposition_names_the_boundary() -> None:
    pr_watch = _load_pr_watch()
    receipt = {
        "head": "abc123",
        "source": "fallback:panel",
        "boundary": "none (operator-authored, subscription)",
    }
    assert "- boundary: none (operator-authored, subscription)" in (
        pr_watch.disposition_body(receipt, "No findings.")
    )
    del receipt["boundary"]
    assert "boundary" not in pr_watch.disposition_body(receipt, "No findings.")


def test_a_composed_deltas_disposition_names_the_carried_boundary() -> None:
    """#1566 panel, correctness F4: a delta recorded without --route onto a route
    parent posts a comment that still says no boundary held."""
    pr_watch = _load_pr_watch()
    receipt = {
        "head": "final-head",
        "source": "fallback:delta",
        "coverage": {
            "version": 1,
            "full_parent": {
                "head": "p", "source": "fallback:panel",
                "boundary": "none (operator-authored, subscription)",
            },
            "deltas": [],
        },
    }
    assert (
        "- boundary: none (operator-authored, subscription), carried from the composed coverage"
        in pr_watch.disposition_body(receipt, "No findings.")
    )


def test_a_disposition_prints_the_carried_boundary_as_recorded() -> None:
    """#1566 delta, correctness F1: the comment shows the value the coverage
    recorded, not the engine's constant, and no line when nothing was recorded."""
    pr_watch = _load_pr_watch()
    malformed = {
        "head": "h",
        "source": "fallback:delta",
        "coverage": {
            "version": 1,
            "full_parent": {"head": "p", "source": "fallback:panel", "boundary": "weird"},
            "deltas": [],
        },
    }
    body = pr_watch.disposition_body(malformed, "x")
    assert "- boundary: weird, carried from the composed coverage" in body
    assert "operator-authored" not in body
    empty = {"head": "h", "source": "fallback:panel", "boundary": ""}
    assert "- boundary:" not in pr_watch.disposition_body(empty, "x")


_ROUTE_RECEIPT = {
    "head": "abc123",
    "source": "fallback:panel",
    "lenses": ["adversarial", "correctness"],
    "boundary": "none (operator-authored, subscription)",
}


def test_a_route_receipt_is_evidence_while_the_pr_still_qualifies() -> None:
    pr_watch = _load_pr_watch()
    view = _green_view()
    report = pr_watch.build_report(
        view, [], set(), review_receipt=dict(_ROUTE_RECEIPT), route_problem=None,
        **_settled(view),
    )
    assert report["mergeable"] is True
    assert report["review_evidence"]["boundary"] == "none (operator-authored, subscription)"
    assert "no credential-free boundary held" in pr_watch.render(report)


@pytest.mark.parametrize("route_problem", ["the route is off: …", "_unset", 0])
def test_a_route_receipt_for_a_pr_that_no_longer_qualifies_is_not_evidence(
    route_problem: object,
) -> None:
    """Re-judged each poll; an unchecked route or a non-verdict counts as a refusal."""
    pr_watch = _load_pr_watch()
    view = _green_view()
    kwargs = {} if route_problem == "_unset" else {"route_problem": route_problem}
    report = pr_watch.build_report(
        view, [], set(), review_receipt=dict(_ROUTE_RECEIPT), **kwargs, **_settled(view)
    )
    assert report["mergeable"] is False
    assert report["review_evidence"]["valid"] is False
    assert report["review_evidence"]["route_problem"]
    assert [b for b in report["merge_blockers"] if "subscription route" in b]


def test_bot_coverage_still_counts_beside_a_refused_route_receipt() -> None:
    pr_watch = _load_pr_watch()
    view = _green_view(reviews=[_review("coderabbitai", "abc123", "2026-07-25T12:00:00Z")])
    report = pr_watch.build_report(
        view, [], set(), review_receipt=dict(_ROUTE_RECEIPT),
        route_problem="the route is off", **_settled(view),
    )
    assert report["review_evidence"]["route"] == "bot-coverage"
    assert not [b for b in report["merge_blockers"] if "subscription route" in b]


def test_a_receipt_without_the_route_ignores_the_route_check() -> None:
    pr_watch = _load_pr_watch()
    view = _green_view()
    receipt = {k: v for k, v in _ROUTE_RECEIPT.items() if k != "boundary"}
    report = pr_watch.build_report(
        view, [], set(), review_receipt=receipt, route_problem="anything", **_settled(view)
    )
    assert report["mergeable"] is True
    assert report["review_evidence"]["boundary"] is None


def test_a_delta_composed_on_a_route_parent_carries_the_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later delta recorded without --route must not launder the parent's route."""
    pr_watch = _load_pr_watch()
    parent = {**_ROUTE_RECEIPT, "head": "parent-head"}
    composed, _ = _record_composed(monkeypatch, pr_watch, parent)
    assert "boundary" not in composed
    assert composed["coverage"]["full_parent"]["boundary"] == (
        "none (operator-authored, subscription)"
    )
    assert pr_watch._uses_subscription_route(composed)
    view = _green_view(headRefOid="final-head")
    refused = pr_watch.build_report(
        view, [], set(), review_receipt=composed, route_problem="the route is off",
        **_settled(view),
    )
    assert refused["mergeable"] is False
    accepted = pr_watch.build_report(
        view, [], set(), review_receipt=composed, route_problem=None, **_settled(view)
    )
    assert accepted["review_evidence"]["valid"] is True


def test_a_boundary_the_engine_did_not_write_is_malformed() -> None:
    pr_watch = _load_pr_watch()
    with pytest.raises(ValueError, match="boundary is malformed"):
        pr_watch._receipt_caveats({"boundary": "host sandbox"})


def test_the_route_flag_is_only_valid_with_record_review(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pr_watch = _load_pr_watch()
    with pytest.raises(SystemExit):
        pr_watch.main(["9", "--route", "subscription"])
    assert "--route is only valid with --record-review" in capsys.readouterr().err


def test_the_cli_threads_the_route_to_the_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 9)
    monkeypatch.setattr(pr_watch, "_gh_json", lambda args: {"number": 9, "headRefOid": "abc123"})
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "ok")
    )
    monkeypatch.setattr(pr_watch, "check_subscription_route", lambda pr: None)
    saved: list[dict] = []
    monkeypatch.setattr(pr_watch, "save_state", lambda pr, state: saved.append(state))
    monkeypatch.setattr(pr_watch, "load_state", lambda pr: {})
    argv = ["9", "--record-review", "fallback:panel", "--head", "abc123"]
    assert pr_watch.main([*argv, "--route", "subscription"]) == 0
    assert saved[-1]["review_receipt"]["boundary"]


def test_the_poll_checks_the_route_for_a_route_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    """The plain poll threads its own route verdict into the report."""
    pr_watch = _load_pr_watch()
    view = _green_view()
    monkeypatch.setattr(pr_watch, "resolve_pr", lambda explicit: 9)
    monkeypatch.setattr(pr_watch, "fetch_pr_view", lambda pr: (view, [], None))
    monkeypatch.setattr(
        pr_watch, "fetch_check_details", lambda pr, **kw: pr_watch.CheckDetails([], "ok")
    )
    monkeypatch.setattr(
        pr_watch, "load_state", lambda pr: {"review_receipt": dict(_ROUTE_RECEIPT)}
    )
    monkeypatch.setattr(pr_watch, "persist_settle_baseline", lambda pr, report: None)
    calls: list[int] = []

    def check(pr: int, base: object = None) -> str:
        calls.append(pr)
        assert base == (view.get("baseRefOid") or "")
        return "the route is off"

    monkeypatch.setattr(pr_watch, "check_subscription_route", check)
    captured: dict = {}
    real = pr_watch.build_report

    def spy(*args, **kwargs):
        captured.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(pr_watch, "build_report", spy)
    assert pr_watch.main(["9", "--json", "--no-persist"]) == 0
    assert calls == [9]
    assert captured["route_problem"] == "the route is off"


def test_an_off_route_costs_no_forge_read(monkeypatch: pytest.MonkeyPatch) -> None:
    pr_watch = _load_pr_watch()
    monkeypatch.setattr(pr_watch, "subscription_route_logins", lambda base: [])

    def no_read(pr: int) -> dict:
        raise AssertionError("the forge was read for a route that is off")

    monkeypatch.setattr(pr_watch, "fetch_route_facts", no_read)
    assert "the route is off" in pr_watch.check_subscription_route(9, "a" * 40)


def test_the_poll_reports_whether_the_route_qualifies_before_dispatch() -> None:
    pr_watch = _load_pr_watch()
    view = _green_view()
    on = pr_watch.build_report(view, [], set(), route_problem=None, **_settled(view))
    off = pr_watch.build_report(view, [], set(), route_problem="the route is off", **_settled(view))
    unchecked = pr_watch.build_report(view, [], set(), **_settled(view))
    assert on["subscription_route"] == {"qualifies": True, "problem": None}
    assert off["subscription_route"] == {"qualifies": False, "problem": "the route is off"}
    assert unchecked["subscription_route"] is None
