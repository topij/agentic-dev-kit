#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Report how far an adopting repo has drifted from the kit it was installed from.

The upgrade problem this exists to solve: an adopter's copy of the kit has no
version marker on its *engines* and no record of whether they were edited. Real
installs surveyed before this was written spanned four shapes — an ancestor with
no config surface at all, a v1-schema repo with only two of six engines and a
`paths.engines` value that pointed at the wrong directory, a correctly namespaced
v2 repo, and the template itself — and nothing could tell them apart. One repo's
``pr_watch.py`` was three features behind upstream and nobody knew.

So: **engines are kit-owned, config is adopter-owned.** That invariant is what
makes an upgrade a file copy instead of a manual merge, and this script is what
verifies it still holds. Repo-only files remain release-manifest hashed for the
kit checkout's drift gate but are not adopter install candidates, so ordinary
inspection and ``--record-install`` omit them. Per adopter-facing kit-owned file
it reports one of:

``unchanged``
    Byte-identical to the manifest. Safe to replace outright on upgrade.
``differs``
    Present but not byte-identical to the manifest. A hash mismatch cannot
    distinguish "older kit version" from "hand-edited", so this deliberately
    does NOT claim which — calling an old file "locally modified" sends someone
    hunting for edits they never made. The report narrows it using the config's
    schema version, and either way the required action is the same: diff before
    replacing, never clobber.
``missing``
    Not installed, and nothing installed here needs it. Either a deliberately
    sized-down adoption or an incomplete one; the report can't tell, so it says
    so rather than guessing. Reachable only WITHOUT a declared install set —
    with one, every absence resolves to `declined`, `removed` or `new-upstream`
    below, and this state does not occur.
``declined``
    Not installed, and the baseline records that it was already absent when the
    install was recorded — a deliberate omission. Not a finding: a sized-down
    adoption is a supported state, so this is what "intact for this adoption"
    is counted from. One present file reads it too: on a lite install, a skill
    the repository already had at a lite skill path, which adopt.md keeps and
    the baseline records as the kit's binding not installed (#1365).
``removed``
    Not installed, but the baseline records it AS installed. Something deleted
    it after the install was recorded. This is the failure `missing` could not
    report (issue #286): under one undifferentiated count, deleting four
    engines moved the number and said nothing, because the healthy state was
    reported in the same words.
``new-upstream``
    Not installed, and the baseline mentions it in NEITHER map. The ordinary
    cause is that the kit gained it after this repo's baseline was recorded, so
    no declared set could have mentioned it. Informational, never a finding: it
    is neither broken nor declined, it has simply never been offered.
    `/upgrade` is where it gets accepted or declined.

    **This state is where a damaged baseline shows up, and it cannot tell the
    two apart.** Deleting one key from ``files`` turns a ``removed`` finding
    (exit 1) into this line (exit 0) for a file that WAS installed and then
    deleted — the same absence-from-both-maps shape, reached by corruption
    instead of by a kit release. Nothing here can separate them: the baseline is
    the trust root, ``_baseline_trusted`` keys on the PRESENCE of ``kit_commit``
    rather than on integrity, and a record that lies about itself defeats every
    conclusion drawn from it. So the report states what it knows — the baseline
    does not mention these — and names the likely cause as likely. Making the
    distinction mechanical needs an integrity-protected baseline, which is a
    larger change than this axis.
``outside-profile``
    Not installed, and not part of this repository's install profile
    (``profile:`` in its config; absent means ``full``, #1320): on a full
    install, the lite profile's workflows and their skills, and on a lite
    install, everything else. Judged ahead of the declared set, because nobody declined such a
    file and no upgrade should offer it. Never a finding. A file the baseline
    records as installed still reads ``removed``.
``missing-required``
    Not installed, but an engine that IS installed needs it — so this install
    is broken, not sized down. The distinction exists because the old report had
    only ``missing``, which files a hard dependency under "sized-down adoption,
    or incomplete" alongside `docs/templates/*.tmpl`, which genuinely are
    optional. `/upgrade` then tells the operator that a missing piece may be a
    deliberate omission and to ask before installing it — so the documented path
    invited someone to decline `lib/kitconfig.py`, which every Python engine
    imports (issue #41). Which files these are is DERIVED at
    ``--generate-manifest`` time from the PYTHON import graph, not restated by
    hand. Shell ``source`` is deliberately NOT scanned — see
    `derive_dependencies` for the gap that leaves and why it is left open.
    A workflow's reference files are the one non-import edge: each file under
    ``docs/agentic-dev-kit/workflows/<slug>/`` is required by ``<slug>.md``
    beside it, which tells the agent to read them all before acting (#1057).

    That derivation runs against the KIT, so the edge describes the version the
    kit ships and this state requires the dependent to BE that version —
    byte-identical to the comparison manifest, not merely present. A dependent
    installed at an older sha is present without running the imports that
    produced the edge, and reading presence as agreement reported a healthy
    sized-down adopter as broken (#661). Every dependent that fails the byte
    check is reported on the drift axis by the same run, so this narrowing moves
    a file to `new-upstream`/`declined`/`removed`/`missing` — it never turns a
    finding into silence. See `inspect`'s
    `dependent_runs_the_derived_imports`.
``stale``
    Byte-identical to what THIS repo installed (per its baseline — see
    ``--record-install``), and different from what the kit ships. Nothing was
    edited here; replace it. Only reachable with a trusted baseline.
``locally-edited``
    Changed here since install, while the kit's copy did not move. Reconcile
    the edit into ``config/dev-model.yaml``, then take the kit's copy. Only
    reachable with a trusted baseline.
``stale-and-edited``
    Changed on both sides. The only state that can lose work, so it is named
    separately rather than folded into either single-sided one. Only reachable
    with a trusted baseline.
``unknown-version``
    The manifest has no entry for this file, so drift can't be judged.

The three states above are refinements of ``differs``, not lesser categories:
they all count as drift, and all of them exit 1. Without a trusted baseline —
one carrying ``kit_commit``, which only ``--record-install`` writes — every
mismatch stays ``differs`` and no cause is claimed.

**The declared install set** works the same way one axis over, and is what
splits ``missing`` into the three states above it. ``--record-install`` writes
``not_installed``: the kit-owned paths that were absent at record time, which
it already walks and until #286 simply dropped. An absence is then judged
against the record rather than guessed at — declared out of scope, deleted
since install, or newer than the baseline.

Two properties of that split are deliberate and load-bearing:

- **It is derived, never declared by hand.** ``--record-install`` knows exactly
  which paths were absent when it ran; an operator-maintained list in the
  config would be a second copy of that fact, and the copy is what goes stale.
- **A baseline without the key gets the OLD behaviour, not a guessed one.**
  Every baseline recorded before #286 predates ``not_installed``, and inferring
  "declined" from its silence would assert an intent nobody expressed — and
  would quietly absorb ``new-upstream`` into it, since a file the kit added
  later is absent from a pre-#286 baseline in exactly the same way. So the key
  must be PRESENT to enable the split; its absence keeps plain ``missing`` and
  the report says why, with the one command that fixes it.

Adopter-owned paths (the config, the narrative docs) are **never** compared —
they are supposed to differ, and reporting them as drift would bury the signal.

`paths.engines` indirection is handled: the manifest records the kit's own
layout (``scripts/…``), and comparison maps that prefix onto whatever the
adopter configured, so a repo that vendored engines under ``scripts/devkit/``
compares correctly without a rewritten manifest.

Read-only when REPORTING. Two flags write, and each writes exactly one file:
``--generate-manifest`` produces the kit's release manifest and is for the kit's
own checkout; ``--record-install`` produces an adopter's install baseline and is
for an adopter. They are not interchangeable, and the second refuses to
overwrite anything it did not write itself — see ``_was_written_by_record_install``
for the signal and ``main``'s ``--record-install`` branch for the refusal.

Usage (``<engine-dir>`` is ``paths.engines`` in config/dev-model.yaml, default
``scripts`` — every workflow doc writes it the same way; see
``docs/agentic-dev-kit/workflows/*.md``):
    uv run <engine-dir>/kit_doctor.py                    # human report
    uv run <engine-dir>/kit_doctor.py --json             # machine-readable
    uv run <engine-dir>/kit_doctor.py --generate-manifest  # (kit repo) refresh the manifest
    uv run <engine-dir>/kit_doctor.py --record-install --from-kit <kit checkout>
                                                    # (adopter) record the install baseline
    uv run <engine-dir>/kit_doctor.py --manifest <kit checkout>/kit-manifest.json
                                                    # compare against upstream, splitting
                                                    # drift by cause
    uv run <kit checkout>/scripts/kit_doctor.py --verify-lite --from-kit <kit checkout> \
        --root <adopter>                            # (lite) adopt.md L5 after L4
    uv run <kit checkout>/scripts/kit_doctor.py --root <adopter> \
        --adapter-report --adapter-source <kit checkout>
                                                    # classify runtime bindings by
                                                    # their rendered form

The Codex model-cache advisory is informational, including missing pins and an
unavailable cache; it never contributes to these exit codes.

Exit codes:
    0 — every kit-owned file is `unchanged`, or absent without being a finding:
        `declined` (intentionally absent), `missing` (absent, intent unknown),
        or `new-upstream`. The last is deliberately in this list and is NOT
        "intentionally absent" — nobody has been asked about it yet — which is
        why this line no longer says that of every absence. It exits 0 because
        a kit release must not turn an adopter's CI red.
    1 — at least one file `differs`, is `stale`, `locally-edited`,
        `stale-and-edited`, `unknown-version`, `missing-required`, or
        `removed`, or a hook registration is `broken`, `misconfigured`,
        `unreadable`, or `unverifiable`. The last two file states are not drift,
        but they are a broken
        install, and the exit code an adopter gates CI on should not be green
        for a tree whose engines cannot load their own library. `declined` and
        `new-upstream` are NOT in this set and never fail the gate: the first
        is the supported sized-down state, and the second is a file the adopter
        has never been asked about — failing CI on either would make the gate
        fire on a healthy repo and on every kit release respectively. Adapter-report
        mode is informational and also exits 0 after a complete comparison: an
        adopter-owned adapter is a preserve-and-report decision, never drift.
        Under ``--record-install`` this same code means the baseline was
        written but some present kit-owned path was EXCLUDED from it — see that
        mode's stderr list. Exiting 0 there would let a caller that reads only
        the status code treat a partial record as a complete one.
    2 — usage error (no config, no manifest, unreadable input) — including a
        `kit.version` that is present but not a number. That is deliberately
        NOT a warning-and-exit-0: CI gates on this exit code, and a config the
        report itself calls UNREADABLE must not pass a gate.
"""

from __future__ import annotations

import argparse
import ast
import errno
import hashlib
import json
import os
import re
import shlex
import stat
import string
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

try:
    import tomllib
except ModuleNotFoundError:  # Preserve the pre-tomllib bare-engine route.
    tomllib = None

_TOML_DECODE_ERRORS = () if tomllib is None else (tomllib.TOMLDecodeError,)
_REGISTRATION_PARSE_ERRORS = (
    json.JSONDecodeError,
    OSError,
    UnicodeDecodeError,
    RecursionError,
) + _TOML_DECODE_ERRORS

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from kitconfig import get, load_config, repo_root  # noqa: E402
from subprocess_runner import CommandError, run_result  # noqa: E402

MANIFEST_NAME = "kit-manifest.json"
REPO_ONLY_ROLE = "repo-only"
# The lite profile's own files (#1320): the session discipline without the
# engines. A lite install takes exactly these; a full install takes every other
# adopter-facing path and leaves these out. See `in_profile`.
LITE_ROLE = "lite"

# Files the KIT owns, as they sit in the kit's own tree. An adopter should never
# need to edit one of these — everything project-specific belongs in
# config/dev-model.yaml. `role` groups the report; `engine_relative` marks the
# paths that move with `paths.engines`.
KIT_OWNED: tuple[tuple[str, str], ...] = (
    # Triage engines, shared dependencies, and their installed verification.
    ("scripts/triage_friction_log.py", "engine"),
    ("scripts/finalize_triage.py", "engine"),
    ("scripts/lib/triage/__init__.py", "engine"),
    ("scripts/lib/triage/canonical.py", "engine"),
    ("scripts/lib/triage/model.py", "engine"),
    ("scripts/lib/triage/storage.py", "engine"),
    ("scripts/lib/triage/gate.py", "engine"),
    ("scripts/lib/triage/recovery.py", "engine"),
    ("scripts/lib/triage/inbox.py", "engine"),
    ("scripts/lib/triage/approval.py", "engine"),
    ("scripts/lib/triage/providers.py", "engine"),
    ("scripts/lib/triage/finalize.py", "engine"),
    ("scripts/lib/triage/engine.py", "engine"),
    ("scripts/lib/triage/outcome.py", "engine"),
    ("scripts/lib/triage/caller.py", "engine"),
    ("scripts/tests/test_triage_canonical.py", "test"),
    ("scripts/tests/test_triage_config.py", "test"),
    ("scripts/tests/test_triage_gate.py", "test"),
    ("scripts/tests/test_triage_state.py", "test"),
    ("scripts/tests/test_triage_inputs.py", "test"),
    ("scripts/tests/test_triage_recovery.py", "test"),
    ("scripts/tests/test_triage_inbox.py", "test"),
    ("scripts/tests/test_triage_approval.py", "test"),
    ("scripts/tests/test_triage_providers.py", "test"),
    ("scripts/tests/test_triage_engine.py", "test"),
    ("scripts/tests/test_triage_worktree_identity.py", "test"),
    ("scripts/tests/test_triage_symlinked_state_gate.py", "test"),
    ("scripts/tests/test_triage_outcome_receipts.py", "test"),
    ("scripts/tests/test_triage_caller.py", "test"),
    ("scripts/tests/test_finalize_triage.py", "test"),
    ("scripts/tests/test_triage_forge_reconcile.py", "test"),
    ("scripts/tests/test_triage_config_scope.py", "test"),
    # Post-merge-systemize engines: installed together or not at all (the
    # workflow stops on a partial set), with their installed verification.
    ("scripts/fetch_merged_prs.py", "engine"),
    ("scripts/digest_merged_prs.py", "engine"),
    ("scripts/heartbeat_cli.py", "engine"),
    ("scripts/lib/systemize/__init__.py", "engine"),
    ("scripts/lib/systemize/errors.py", "engine"),
    ("scripts/lib/systemize/config.py", "engine"),
    ("scripts/lib/systemize/identity.py", "engine"),
    ("scripts/lib/systemize/artifacts.py", "engine"),
    ("scripts/lib/systemize/forge.py", "engine"),
    ("scripts/lib/systemize/fetch.py", "engine"),
    ("scripts/lib/systemize/normalize.py", "engine"),
    ("scripts/lib/systemize/digest.py", "engine"),
    ("scripts/lib/systemize/heartbeat.py", "engine"),
    ("scripts/lib/systemize/cli.py", "engine"),
    ("scripts/tests/test_systemize_support.py", "test"),
    ("scripts/tests/test_systemize_config.py", "test"),
    ("scripts/tests/test_systemize_artifacts.py", "test"),
    ("scripts/tests/test_systemize_digest.py", "test"),
    ("scripts/tests/test_systemize_heartbeat.py", "test"),
    ("scripts/tests/test_systemize_engines.py", "test"),
    # engines (move with paths.engines)
    ("scripts/pr_watch.py", "engine"),
    ("scripts/check_doc_budget.py", "engine"),
    ("scripts/check_record_prose.py", "engine"),
    ("scripts/archive_plan_sessions.py", "engine"),
    ("scripts/dev_session.sh", "engine"),
    ("scripts/launch_lane.py", "engine"),
    ("scripts/isolated_lane.py", "engine"),
    ("scripts/lib/isolated_guest.py", "engine"),
    ("scripts/lane_usage.py", "engine"),
    ("scripts/reconcile_sessions.sh", "engine"),
    ("scripts/kit_doctor.py", "engine"),
    # The executable half of live-validation-evidence.md. It, its test and its
    # doctrine enforce this repository's retained-evidence promotion contract;
    # an adopter receives none of the saved plans or fixtures they verify. Keep
    # all of them hashed by --generate-manifest so the kit's own drift gate
    # watches them, but omit them from adopter inspection and install baselines.
    ("scripts/verify_live_validation_bundle.py", REPO_ONLY_ROLE),
    # The on-demand runtime smoke runner (#879): it starts real clients against a
    # disposable copy of the kit and writes a stamped observation record. Kit
    # maintenance like the verifier above, so it ships nowhere.
    ("scripts/runtime_smoke.py", REPO_ONLY_ROLE),
    # The reviewer eval (#1156) scores lens changes against cases whose shas live
    # in this repository's history, so neither it nor its case set means anything
    # in an adopter's tree.
    ("scripts/review_eval.py", REPO_ONLY_ROLE),
    # The skill-routing check (#1221) scores the kit's own adapter descriptions
    # against a case set of kit-skill prompts, so it means nothing in an adopter's tree.
    ("scripts/skill_routing_eval.py", REPO_ONLY_ROLE),
    # Assembles panel launch prompts by QUOTING the contract out of
    # docs/agentic-dev-kit/fallback-review-panel.md at run time (#214). That
    # coupling is why it is tracked beside the doctrine rather than left
    # adopter-local: an /upgrade that refreshed the doctrine and not this engine
    # would leave the parser pointed at a heading that moved, and the engine
    # exits 2 rather than guessing — a hard failure at panel time, which is the
    # worst moment for one.
    ("scripts/panel_prompt.py", "engine"),
    ("scripts/run_installed_tests.py", "engine"),
    ("scripts/conftest.py", "engine"),
    ("scripts/lib/kitconfig.py", "engine"),
    ("scripts/lib/runtime_adapters.py", "engine"),
    # The renderer reads each adapter's text from these at run time (#243), so
    # they install with it. `template` rather than `engine`: an engine-role entry
    # would be scanned for imports and would join the engines-dir probe names.
    # The import graph cannot see this read, the class `lib/repo_root.sh` is in
    # (#228), so a tree with the renderer and without these reports them as
    # plain `missing`, and rendering refuses with the template's path.
    ("scripts/lib/adapter_templates/claude/adopt.md", "template"),
    ("scripts/lib/adapter_templates/claude/parallel.md", "template"),
    ("scripts/lib/adapter_templates/claude/post-merge-systemize.md", "template"),
    ("scripts/lib/adapter_templates/claude/pr-watch.md", "template"),
    ("scripts/lib/adapter_templates/claude/session-start.md", "template"),
    ("scripts/lib/adapter_templates/claude/triage-friction-log.md", "template"),
    ("scripts/lib/adapter_templates/claude/upgrade.md", "template"),
    ("scripts/lib/adapter_templates/claude/wrap-up.md", "template"),
    ("scripts/lib/adapter_templates/codex/adopt.md", "template"),
    ("scripts/lib/adapter_templates/codex/parallel.md", "template"),
    ("scripts/lib/adapter_templates/codex/post-merge-systemize.md", "template"),
    ("scripts/lib/adapter_templates/codex/pr-watch.md", "template"),
    ("scripts/lib/adapter_templates/codex/session-start.md", "template"),
    ("scripts/lib/adapter_templates/codex/triage-friction-log.md", "template"),
    ("scripts/lib/adapter_templates/codex/upgrade.md", "template"),
    ("scripts/lib/adapter_templates/codex/wrap-up.md", "template"),
    # The lite profile's bindings (#1320), read by the same renderer.
    ("scripts/lib/adapter_templates/claude/lite-session-start.md", "template"),
    ("scripts/lib/adapter_templates/claude/lite-wrap-up.md", "template"),
    ("scripts/lib/adapter_templates/claude/lite-review.md", "template"),
    ("scripts/lib/adapter_templates/codex/lite-session-start.md", "template"),
    ("scripts/lib/adapter_templates/codex/lite-wrap-up.md", "template"),
    ("scripts/lib/adapter_templates/codex/lite-review.md", "template"),
    ("scripts/lib/atomic_write.py", "engine"),
    # Imported by the handoff sweep and the systemize digest (#1171), and by the
    # repo-only reviewer eval.
    ("scripts/lib/markdown_fences.py", "engine"),
    ("scripts/tests/test_markdown_fences.py", "test"),
    # The typed disposition grammar, imported by `pr_watch.py --record-review`
    # (#1602) and the systemize digest.
    ("scripts/lib/disposition_lines.py", "engine"),
    ("scripts/tests/test_disposition_lines.py", "test"),
    ("scripts/lib/devmodel_config.py", "engine"),
    # Run as a command by `dev_session.sh` and `reconcile_sessions.sh`, which is
    # an edge `derive_dependencies` cannot see (it does not scan shell), and
    # imported by `lib/triage/model.py`, which it can.
    ("scripts/lib/merge_predicate.py", "engine"),
    ("scripts/lib/subprocess_runner.py", "engine"),
    ("scripts/lib/repo_root.sh", "engine"),
    ("scripts/lib/state_paths/__init__.py", "engine"),
    ("scripts/lib/state_paths/resolver.py", "engine"),
    ("scripts/lib/state_paths/paths.py", "engine"),
    ("scripts/lib/state_paths/repo_root.py", "engine"),
    # Shipped, imports kitconfig, and was untracked until #37 — so an upgrade
    # refreshed every engine around it and left this one at whatever version
    # the adopter first installed, while reporting `0 differ, 0 unknown`.
    ("scripts/check_memory_budget.py", "engine"),
    # Reports and, on --apply, removes stale scratch under the roots `scratch:`
    # configures (#900). Shipped: adopters' sessions fill the same temp dirs.
    ("scripts/sweep_scratch.py", "engine"),
    ("scripts/session_cleanup.py", "engine"),
    # The kit's own test suite (#493). Role `test` rather than `engine`: nothing
    # here is imported by an engine at run time (`derive_dependencies` scans only
    # `engine` and `hook` roles), and none of it should be probed by
    # `_derive_engine_names` (`engine`-only, `scripts/` prefix) — these files
    # verify the kit, they do not run as part of it. Tracking them at all is the
    # point of #493: a vendored copy used to be invisible to `kit_doctor` —
    # `KIT_OWNED` carried nothing under `scripts/tests/`, so a stale vendored
    # `conftest.py` missing the `_hermetic_state_root` fixture reported
    # `0 differ` while the suite it guarded wrote into a live `state/` — and
    # `_remap` already handles the `scripts/` prefix uniformly regardless of
    # role, so no new mechanism was needed, only these entries. Installable and
    # declinable exactly like an engine: `--record-install` walks every
    # adopter-facing `KIT_OWNED` entry without filtering engine and test roles,
    # so an adopter who does not vendor tests gets `declined`, not a silent gap.
    ("scripts/tests/_repo_layout.py", "test"),
    ("scripts/tests/conftest.py", "test"),
    ("scripts/tests/test_check_doc_budget.py", "test"),
    ("scripts/tests/test_check_memory_budget.py", "test"),
    ("scripts/tests/test_ci_workflow.py", "test"),
    ("scripts/tests/test_lane_launcher.py", "test"),
    ("scripts/tests/test_isolated_lane.py", "test"),
    ("scripts/tests/test_lane_usage.py", "test"),
    ("scripts/tests/test_archive_plan_sessions.py", "test"),
    ("scripts/tests/test_dev_session_board.py", "test"),
    ("scripts/tests/test_init_sh.py", "test"),
    ("scripts/tests/test_kit_doctor.py", "test"),
    ("scripts/tests/test_kit_repo_only.py", "test"),
    ("scripts/tests/test_kitconfig.py", "test"),
    ("scripts/tests/test_merge_predicate.py", "test"),
    ("scripts/tests/test_mutation_gate.py", "test"),
    ("scripts/tests/test_panel_prompt.py", "test"),
    ("scripts/tests/test_record_prose.py", "test"),
    ("scripts/tests/test_portability.py", "test"),
    ("scripts/tests/test_pr_followup_hook.py", "test"),
    ("scripts/tests/test_pre_push_hook.py", "test"),
    ("scripts/tests/test_pr_watch.py", "test"),
    ("scripts/tests/test_reconcile_sessions.py", "test"),
    ("scripts/tests/test_repo_layout.py", "test"),
    ("scripts/tests/test_state_guard.py", "test"),
    ("scripts/tests/test_sweep_scratch.py", "test"),
    ("scripts/tests/test_session_cleanup.py", "test"),
    ("scripts/tests/test_subprocess_runner.py", "test"),
    ("scripts/tests/test_process_group_stop.py", "test"),
    ("scripts/tests/test_tmp_path_cleanup.py", "test"),
    ("scripts/tests/test_live_validation_bundle.py", REPO_ONLY_ROLE),
    ("scripts/tests/test_kit_doc_budgets.py", REPO_ONLY_ROLE),
    ("scripts/tests/test_make_lint.py", REPO_ONLY_ROLE),
    ("scripts/tests/test_runtime_parity_matrix.py", REPO_ONLY_ROLE),
    ("scripts/tests/test_runtime_smoke.py", REPO_ONLY_ROLE),
    ("scripts/tests/test_review_eval.py", REPO_ONLY_ROLE),
    ("scripts/tests/test_skill_routing_eval.py", REPO_ONLY_ROLE),
    # Pins the lite docs' shared clauses to the full workflows and runs their shell
    # blocks (#1320). It needs the full workflows beside the lite docs, which only
    # the kit's own checkout has, so it stays repo-only.
    ("scripts/tests/test_lite_profile_docs.py", REPO_ONLY_ROLE),
    # Builds a kit clone from the kit's own lite docs, adopt.md and upgrade.md to
    # run `--upgrade-lite` from (#1406): repo-only for the same reason.
    ("scripts/tests/test_kit_doctor_upgrade_lite.py", REPO_ONLY_ROLE),
    # Installs the kit's own tracked tree into fresh repositories, so it asserts
    # nothing an adopter's tree could answer.
    ("scripts/tests/test_adoption_fixtures.py", REPO_ONLY_ROLE),
    # Read only by that module's kit_repo_only test, so it ships nowhere either.
    ("scripts/tests/fixtures/codex_parallel_batch_expected.json", REPO_ONLY_ROLE),
    # Reference copies of the two registrations the kit SHIPS but does not write
    # (#303 — init.sh prints both and writes neither). Tracked and installed,
    # so they follow the selected engine layout. A test
    # asserting a property of a file the kit ships needs the KIT's copy, and
    # `<repo>/.codex/hooks.json` is the adopter's own hand-written file in every
    # adopter. Reading the live path there measured their registration and
    # reported nothing about the kit's — passing for the wrong reason, which is
    # the silent-false-pass family #534 calls the one worth prioritising.
    # `test_the_reference_registrations_match_the_shipped_files` keeps the copies
    # honest in the kit's own tree, which is what stops this being the
    # copy-against-a-copy the readers below were written to avoid.
    ("scripts/tests/fixtures/shipped-registrations/codex-hooks.json", "test"),
    ("scripts/tests/fixtures/shipped-registrations/claude-settings.json", "test"),
    ("scripts/tests/fixtures/init-config.json", "test"),
    ("scripts/tests/fixtures/ticket-execution-environment-contract.md", "test"),
    ("scripts/tests/fixtures/ticket-creation-regions/triage-friction-log.md", "test"),
    ("scripts/tests/fixtures/ticket-creation-regions/post-merge-systemize.md", "test"),
    ("scripts/tests/fixtures/ticket-creation-regions/wrap-up.md", "test"),
    ("scripts/tests/fixtures/entry-point-markers.json", "test"),
    # `state_paths` is a package with its own `tests/`, hashed the same way for
    # the same reason: it sits under `scripts/lib/`, so `_remap` covers it
    # uniformly with everything else — no boundary to draw here.
    ("scripts/lib/state_paths/tests/__init__.py", "test"),
    ("scripts/lib/state_paths/tests/test_state_paths.py", "test"),
    ("scripts/hooks/pre-push", "hook"),
    ("scripts/hooks/lane_push.py", "hook"),
    ("scripts/hooks/lane_pr.py", "hook"),
    # Same omission as check_memory_budget.py, and the more consequential half:
    # this hook reads `review.fallback_panel.lens_compute` to render the
    # panel reminder, so an adopter whose copy predates that key gets a
    # reminder naming compute the kit no longer prescribes — silently, because
    # an untracked file cannot differ.
    ("scripts/hooks/pr_followup_hook.py", "hook"),
    # shared workflow definitions
    ("docs/agentic-dev-kit/workflows/session-start.md", "workflow"),
    ("docs/agentic-dev-kit/workflows/wrap-up.md", "workflow"),
    ("docs/agentic-dev-kit/workflows/pr-watch.md", "workflow"),
    # pr-watch's reference file, tracked with its entry for the reason the
    # triage-friction-log reference files below are.
    ("docs/agentic-dev-kit/workflows/pr-watch/report-fields.md", "workflow"),
    ("docs/agentic-dev-kit/workflows/parallel.md", "workflow"),
    # Tracked for exactly the reason fallback-review-panel.md is (see below):
    # parallel.md is manifest-owned and /upgrade-refreshed, and links here
    # THREE times — once to say the lane-contract preamble now lives in this
    # file. Untracked, an upgrade installed those links and not their target,
    # and reported a clean bill of health. That is #146, and it is the concrete
    # occurrence behind #37: the untracked file was the target of a link from a
    # tracked one, so refreshing the tracked file is what created the dangling
    # reference. Tracking this file closes that instance and NOTHING MORE: no
    # test detects the same pairing for the next doc, so a new link from a
    # tracked file to an untracked one reproduces #146 exactly. A guard for it
    # was built here and reverted — see #216 for why and for the design. Do not
    # read this entry as the class being handled.
    ("docs/agentic-dev-kit/workflows/parallel-headless.md", "workflow"),
    # `/adopt` and `/upgrade`. These were `.claude/commands/` adapters until #330, and
    # tracking them is the POINT of that move rather than a consequence of it: Step 4 of
    # upgrade.md tells an upgrading adopter to "keep the adopter's version where one
    # already exists" for runtime adapters, so for as long as these two lived only there,
    # every kit fix to the adopt and upgrade procedures was unreachable by the adopters
    # running them — including the #297 hazard fix that #330 is about. A workflow whose
    # own upgrade path cannot upgrade it is the closed loop being broken here.
    ("docs/agentic-dev-kit/workflows/adopt.md", "workflow"),
    ("docs/agentic-dev-kit/workflows/upgrade.md", "workflow"),
    # No Codex binding and no shared doc until #243's first slice; both landed
    # together, so this entry and .agents/skills/triage-friction-log/ are a pair.
    ("docs/agentic-dev-kit/workflows/triage-friction-log.md", "workflow"),
    # The workflow's reference files: part of the same workflow, linked from it,
    # and read with it before any run acts. Untracked, an upgrade would refresh
    # the entry and not the files it sends the reader to — #146's shape again.
    ("docs/agentic-dev-kit/workflows/triage-friction-log/recovery.md", "workflow"),
    ("docs/agentic-dev-kit/workflows/triage-friction-log/state-schema.md", "workflow"),
    ("docs/agentic-dev-kit/workflows/triage-friction-log/finalize.md", "workflow"),
    ("docs/agentic-dev-kit/workflows/triage-friction-log/engine-cli.md", "workflow"),
    # Post-merge extraction has the same ownership split as triage above: runtime
    # adapters are intentionally adopter-owned, while this shared source carries
    # the behavior that /upgrade must refresh and drift inspection must see.
    # Issue #7 still owns the optional deterministic engines; their absence does
    # not make this workflow path optional.
    ("docs/agentic-dev-kit/workflows/post-merge-systemize.md", "workflow"),
    # The machine-readable front matter is the declared runtime-adapter set, and
    # test_portability derives its coverage from it. Track the declaration so an
    # adopter cannot refresh the adapters or shared workflows while keeping an
    # older account of which ones are supposed to exist.
    ("docs/agentic-dev-kit/ticket-execution-environment.md", "doctrine"),
    # Linked from the parallel and systemize/triage workflows, which /upgrade
    # refreshes; an untracked target would leave those links dangling.
    ("docs/agentic-dev-kit/parallel-verification.md", "doctrine"),
    ("docs/agentic-dev-kit/writing-for-agents.md", "doctrine"),
    ("docs/agentic-dev-kit/runtime-parity.md", "doctrine"),
    ("docs/agentic-dev-kit/live-validation-evidence.md", REPO_ONLY_ROLE),
    ("docs/agentic-dev-kit/review-eval/reviewer-eval.md", REPO_ONLY_ROLE),
    ("docs/agentic-dev-kit/review-eval/cases.yaml", REPO_ONLY_ROLE),
    # The kit's own workflow line budgets (step 5a), read only by the repo-only
    # test_kit_doc_budgets.py. Registered so a template copy that deletes it, as
    # the README says, is an incomplete kit tree rather than a broken one.
    ("config/kit-doc-budgets.yaml", REPO_ONLY_ROLE),
    ("docs/agentic-dev-kit/skill-routing/cases.json", REPO_ONLY_ROLE),
    # The lite profile's workflows (#1320). Role `lite`: a lite install takes them,
    # and a full install reports them `outside-profile` rather than offering them,
    # so a full adopter's upgrade does not copy in docs it cannot use.
    ("docs/agentic-dev-kit/lite/lite-session-start.md", LITE_ROLE),
    ("docs/agentic-dev-kit/lite/lite-wrap-up.md", LITE_ROLE),
    ("docs/agentic-dev-kit/lite/lite-review.md", LITE_ROLE),
    # The lite adapters as `adopt` copies them into `.claude/skills/<slug>/` and
    # `.agents/skills/<slug>/`. Rendered by `lib/runtime_adapters.py`, and a test
    # holds them equal to it. Role `lite`, so the lite baseline records the six
    # copies and the main report judges them (#1365): a lite install has them at
    # the skill paths in `LITE_ADAPTER_INSTALL_PATHS`, never at these source paths,
    # and is inspected there. Keyed by these kit-layout paths, as an engine is
    # keyed by `scripts/…` wherever `paths.engines` puts it.
    ("docs/agentic-dev-kit/lite/adapters/claude/session-start/SKILL.md", LITE_ROLE),
    ("docs/agentic-dev-kit/lite/adapters/claude/wrap-up/SKILL.md", LITE_ROLE),
    ("docs/agentic-dev-kit/lite/adapters/claude/review/SKILL.md", LITE_ROLE),
    ("docs/agentic-dev-kit/lite/adapters/codex/session-start/SKILL.md", LITE_ROLE),
    ("docs/agentic-dev-kit/lite/adapters/codex/wrap-up/SKILL.md", LITE_ROLE),
    ("docs/agentic-dev-kit/lite/adapters/codex/review/SKILL.md", LITE_ROLE),
    ("docs/agentic-dev-kit/safety-critical-changes.md", "doctrine"),
    # Tracked because safety-critical-changes.md — which IS refreshed by
    # /upgrade — links to it from rules 2 and 3. An untracked target means an
    # upgrading adopter gets doctrine pointing at a file they do not have, and
    # kit_doctor cannot report it missing because it is not tracked.
    ("docs/agentic-dev-kit/fallback-review-panel.md", "doctrine"),
    ("docs/agentic-dev-kit/session-cleanup.md", "doctrine"),
    # The companion split out of the file above (#213). Tracked for the SAME
    # reason and by the same hand-checked route: fallback-review-panel.md is
    # manifest-owned and /upgrade-refreshed, and links here once. Untracked,
    # an upgrade would refresh that link and not its target — #146 exactly,
    # reproduced by the very change that split the file. NOTHING IN THE SUITE
    # ENFORCES THIS PAIRING: the link guard was built and reverted (#216), so
    # this entry and the kit-manifest.json entry beside it are a manual
    # checklist item. If you add another kit doc linked from a tracked one,
    # you must do this by hand too.
    ("docs/agentic-dev-kit/fallback-review-panel-evidence.md", "doctrine"),
    # Tracked so an adopter who installs the kit gets it, and so kit_doctor can
    # say when they did not. NOT for the same reason as the line above, despite
    # an earlier version of this comment claiming so: fallback-review-panel.md
    # is linked from safety-critical-changes.md, which is itself manifest-owned
    # and /upgrade-refreshed, so an untracked target would leave *shipped*
    # doctrine dangling. This file's referrers (/adopt, ruff.toml, the ruff CI
    # step) are none of them manifest-owned, so nothing shipped would dangle —
    # the argument for tracking it is simply that it is doctrine an adopter
    # needs, and it is the only surface that explains the engines-dir exclusion.
    # (/upgrade does not mention it at all; the earlier comment said it did.)
    ("docs/agentic-dev-kit/adopting-into-a-linted-repo.md", "doctrine"),
    # narrative-doc templates (the rendered outputs are adopter-owned)
    ("docs/templates/handoff.md.tmpl", "template"),
    ("docs/templates/handoff-history.md.tmpl", "template"),
    ("docs/templates/friction-log.md.tmpl", "template"),
    ("docs/templates/friction-log-archive.md.tmpl", "template"),
    # The two runtime entry points render from these (#92). Only the TEMPLATES
    # are kit-owned: the rendered root AGENTS.md and CLAUDE.md are the adopter's
    # to extend, so both are listed in ADOPTER_OWNED below instead.
    ("docs/templates/AGENTS.md.tmpl", "template"),
    ("docs/templates/CLAUDE.md.tmpl", "template"),
    # The installer itself (#360). Untracked until now, which made it the one
    # file this report structurally could not range over — while being the file
    # that PERFORMS every install and upgrade. cs-toolkit's copy measured 852
    # differing lines against kit `3761bec` — and the COMMAND matters, because the
    # count is argument-order dependent and two review lenses reached opposite
    # verdicts on this number without it:
    #
    #     diff <adopter>/init.sh <kit>/init.sh | grep -c '^[<>]'   # 852
    #     diff <kit>/init.sh <adopter>/init.sh | grep -c '^[<>]'   # 848
    #
    # Adopter first, as `#360` wrote it. Neither figure is wrong; `diff` simply
    # picks a different edit script per direction on a file with many similar
    # lines. Both re-measured here 2026-08-08. Below, "852" always means the
    # first form.
    #
    # While that drift stood, cs-toolkit's doctor said `13 unchanged, 0 differ,
    # 0 missing` and exited 0. Every statement in that report was true; the drift
    # was entirely outside what it ranged over.
    #
    # `#360` framed the tracking model as a three-way design choice, on the
    # premise that an adopter's copy is EXPECTED to diverge because it "encodes
    # answers to the adoption prompts" — which would make a plain entry here
    # report every adopter permanently `locally-edited`, re-creating the
    # permanently-red failure `#286` was closed to fix. THAT PREMISE IS FALSE,
    # and the choice dissolves with it:
    #
    #   - cs-toolkit's init.sh is BYTE-IDENTICAL to kit commit `7485512b`
    #     (2026-07-26) — established by hashing its copy and scanning every
    #     init.sh blob in this repo's history for a match. So all 852 lines are
    #     version drift and NONE are local rendering.
    #   - init.sh never writes to itself. It writes config/dev-model.yaml and
    #     renders docs/templates/. Pinned BEHAVIOURALLY by
    #     `test_init_sh.py::test_running_the_installer_does_not_modify_the_installer`
    #     IN THE KIT REPO — `KIT_OWNED` now tracks `scripts/tests/` (#493), so
    #     this suite travels to an adopter who vendors it, and `kit_doctor`
    #     reports drift on it the same as any other kit-owned file. It is
    #     declinable like everything else `KIT_OWNED` lists, though: a repo that
    #     declined the test directory has neither the file nor the guarantee
    #     behind it, and `kit_doctor` reports that as `declined`, not silently
    #     (#386 is the prior state this closed) —
    #     which runs the installer and compares its own bytes. (This line used to
    #     name `test_the_installer_is_not_self_modifying`, a regex over init.sh's
    #     source that the commit adding this entry deleted — two review lenses
    #     defeated it with an indirect self-write. A correctness lens then caught
    #     the reference still pointing at the deleted name.)
    #   - Nothing in the kit tells an adopter to edit it.
    #
    # So `_drift_state` puts an unedited, behind-the-kit copy in `stale`
    # ("installed X, kit ships Y") — true, actionable, and it clears to
    # `unchanged` when the adopter updates the file. Not permanent, and not
    # `locally-edited`. No new role that exempts it, and no split into tracked
    # engine + rendered part; both were candidates in the issue and both are
    # answers to a problem that does not exist.
    #
    # Role `installer` rather than `engine`, for mechanical reasons, not taxonomy.
    # Stated precisely, because an earlier version of this comment overstated the
    # first one and an adversarial lens measured it:
    #
    #   - `_derive_engine_names` requires role `engine` AND the `scripts/` prefix.
    #     init.sh's path has no such prefix, so role alone would NOT put it in
    #     `_ENGINE_NAMES` — the function applies both filters BEFORE slicing, so
    #     it simply skips the entry and no empty probe name is ever produced.
    #     (This bullet used to say the empty string is what role `engine` makes
    #     the FUNCTION produce. It is not; CodeRabbit caught that, reviewing an
    #     adopter's PR where this file appeared in the diff — #383 item 2.)
    #
    #     Where the empty string actually arises is
    #     `test_engine_probe_names_cover_the_real_kit_owned_engines` IN THE KIT
    #     REPO, which slices every `engine`-role entry unconditionally and
    #     asserts the result is in `_ENGINE_NAMES` — so `""` fails it. The guard
    #     is therefore real and pre-existing, and it is a TEST rather than an
    #     invariant in this module. Re-measured 2026-08-09 rather than restated:
    #     with `("init.sh", "engine")` substituted in a scratch copy, three tests
    #     fail — `test_the_installer_is_tracked`,
    #     `test_an_unedited_installer_behind_the_kit_reports_stale_not_locally_edited`,
    #     and that one, at its slice assertion. `KIT_OWNED` now ships
    #     `scripts/tests/` (#493), so an adopter who vendors it has all three —
    #     declined, like any other test file, if they did not.
    #   - The `_TEXT_IMPORT_RE` dependency scan applies to `engine` and `hook`
    #     only. init.sh declares no non-stdlib dependency, so scanning it would
    #     manufacture edges out of a shell script's own prose.
    #
    # And the reason it is not an engine at all: it does not move with
    # `paths.engines`. It sits at the repo root by definition, being what an
    # adopter runs *before* a configured path exists.
    #
    # MIGRATION, and it is not a defect: an adopter whose recorded baseline
    # predates this entry has init.sh PRESENT locally and ABSENT from that
    # baseline, which `_drift_state` reports as `differs` ("not in baseline")
    # rather than `new-upstream` — the latter only covers files that are absent.
    # That exits 1 until they re-record with `--record-install`. Correct: their
    # installer really is unmeasured, and that is the whole finding.
    ("init.sh", "installer"),
)

# The adopter-facing scope is derived once from the release-manifest scope so
# inspection and baseline recording cannot disagree about a newly repo-only
# path. Manifest generation deliberately continues to use KIT_OWNED.
ADOPTER_KIT_OWNED = tuple(
    (rel, role) for rel, role in KIT_OWNED if role != REPO_ONLY_ROLE
)

# Install profiles (#1320). A repository declares its profile as `profile:` in
# config/dev-model.yaml; no key means `full`, so every config written before
# profiles existed keeps its meaning. `--record-install` copies a `lite` profile
# into the baseline, and `--generate-manifest` publishes the lite file list as
# `profiles.lite`, derived from the `lite` role rather than listed a second time.
PROFILES: tuple[str, ...] = ("full", "lite")
LITE_PROFILE_PATHS: tuple[str, ...] = tuple(
    rel for rel, role in KIT_OWNED if role == LITE_ROLE
)

# Where a lite install puts each lite adapter (#1365): adopt.md's *Lite profile*
# L3 copies the kit's source path to the skill path. On a lite repository the
# baseline and the report read the adapter at the skill path; on a full one
# (the kit's own checkout included) at its source path, where a full adopter
# has none, so it reads `outside-profile`. A test holds this map equal to
# `runtime_adapters`' own paths; it is spelled here so the main report does not
# import that module.
LITE_ADAPTER_INSTALL_PATHS: dict[str, str] = {
    f"docs/agentic-dev-kit/lite/adapters/{runtime}/{slug}/SKILL.md": f"{skills}/{slug}/SKILL.md"
    for runtime, skills in (("claude", ".claude/skills"), ("codex", ".agents/skills"))
    for slug in ("session-start", "wrap-up", "review")
}


def _config_path_refusal(path: Path) -> str | None:
    """Why `path` cannot be read as a config that is either there or absent, if it cannot.

    Something at `path` that is not a regular file (a directory, or a symlink that
    dangles or loops), or a nearest existing ancestor that is not a directory (a
    file, or such a symlink, where `config/` belongs): `Path.is_file` is False for
    each, and `load_config` reports them all as absent. A symlinked ancestor that
    reaches a directory without the file is not refused: the file is absent there.
    """
    # `os.lstat`, not `os.path.lexists`: `lexists` is False for ANY error, so a
    # `config/` that cannot be searched read as an absent config (#1372).
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError as exc:
        # A looping ancestor link: the ancestor check below names it.
        if exc.errno != errno.ELOOP:
            return f"{path} cannot be read: {exc.strerror or exc}"
    else:
        return None if path.is_file() else f"{path} exists but is not a regular file"
    # Here `lstat(path)` failed only for absence or a loop: any other error on an
    # ancestor would have failed it first and been refused above. So an ancestor
    # that cannot be looked up is absent, or sits under the looping link this
    # loop reaches further up.
    for ancestor in path.parents:
        try:
            os.lstat(ancestor)
        except OSError:
            continue
        if ancestor.is_dir():
            return None
        return f"{path} cannot be read: {ancestor} is not a directory"
    return None


def _installed_path(rel: str, engines_dir: str, profile: str) -> str:
    """Where a kit-owned path sits in a repository of this profile."""
    if profile == "lite" and rel in LITE_ADAPTER_INSTALL_PATHS:
        return LITE_ADAPTER_INSTALL_PATHS[rel]
    return _remap(rel, engines_dir)


def in_profile(role: str, profile: str) -> bool:
    """Whether a kit-owned path of this role belongs to an install of this profile.

    The two profiles do not overlap: lite takes only the `lite` role, and full
    takes every other adopter-facing role. A path outside the repository's
    profile that is absent is `outside-profile`, never `declined`, `missing` or
    `new-upstream`: nobody declined it, and no upgrade should offer it.
    """
    return (role == LITE_ROLE) == (profile == "lite")


class ProfileError(ValueError):
    """A `profile:` value this kit does not know."""


_PROFILE_ABSENT = object()


def profile_of(config: dict) -> str:
    """The install profile `config` declares: `full` when the key is absent.

    An unknown value is refused rather than read as `full`. A typo'd `lite`
    would otherwise report every lite repository as a broken full install, and
    a value from a newer kit would be judged by rules that are not its own.
    A key that is present but blank or null is refused the same way: only an
    absent key means `full`, so emptying a lite repository's `profile:` cannot
    turn it into a full install that reports intact (panel, adversarial lens).
    """
    raw = get(config, "profile", _PROFILE_ABSENT)
    if raw is _PROFILE_ABSENT:
        return "full"
    if raw not in PROFILES:
        raise ProfileError(
            f"profile is {raw!r}; this kit knows {', '.join(repr(p) for p in PROFILES)}"
        )
    return raw


# The kit-layout key for the pre-push hook, derived from KIT_OWNED rather than
# spelled again: `not_installed` records these keys, so a declined-hook check
# comparing against a hand-written literal would silently stop matching the day
# the path moves — and the failure would be a decline reported as a defect,
# which is the very thing #381 is about. Empty when no such entry exists, which
# simply means no decline can be recognised.
PRE_PUSH_REL = next(
    (rel for rel, role in KIT_OWNED if role == "hook" and PurePosixPath(rel).name == "pre-push"),
    "",
)

# The one kit-owned file whose drift changes how THIS REPORT must be acted on,
# derived from KIT_OWNED rather than spelled again for the reason PRE_PUSH_REL
# is. Empty when no such entry exists, which simply means the block in `render`
# can never fire.
UPGRADE_WORKFLOW_REL = next(
    (
        rel
        for rel, role in KIT_OWNED
        if role == "workflow" and PurePosixPath(rel).name == "upgrade.md"
    ),
    "",
)

# Paths that are the ADOPTER's — expected to differ, never reported as drift.
# Listed explicitly (rather than inferred) so the boundary is auditable, and so
# an installer can consume the same list to decide what not to copy.
ADOPTER_OWNED: tuple[str, ...] = (
    "config/dev-model.yaml",
    # The Claude lane settings profile shares dev-model.yaml's contract: seeded
    # once by init.sh, never rewritten, never reported as drift (#614).
    "config/claude-lane-settings.json",
    # The per-lens Claude agent definitions are rendered FROM dev-model.yaml
    # (`scripts/panel_prompt.py --agent-definition`), so they follow the adopter's
    # roster and `lens_compute.claude`, not the kit's bytes: seeded once by
    # init.sh, regenerated by the adopter, never reported as drift. Only the two
    # shipped lens names are listed; a renamed lens is the adopter's file already.
    ".claude/agents/adversarial.md",
    ".claude/agents/correctness.md",
    "docs/handoff.md",
    "docs/handoff-history.md",
    "docs/friction-log.md",
    "docs/friction-log-archive.md",
    # Rendered from the templates above; unlike an engine both are meant to be
    # edited, so neither may ever be reported as drift. CLAUDE.md joins the list
    # because the kit now ships its own copy of each — before that it shipped
    # neither, and a `cp -r` adopter kept the KIT's CLAUDE.md as their contract
    # with nothing rendering over it and nothing reporting it.
    "AGENTS.md",
    "CLAUDE.md",
    # This repo's own narrative files (see the note in config/dev-model.yaml).
    "docs/kit-handoff.md",
    "docs/kit-handoff-history.md",
    "docs/kit-friction-log.md",
    "docs/kit-friction-log-archive.md",
    "README.md",
    ".gitignore",
)

# The two line-1 markers `init.sh` seeds by, and the rule for reading one. This
# MUST agree with `init.sh`'s `_seedable`, because the two answer the same
# question about the same file and a disagreement makes the doctor prescribe a
# remedy `init.sh` then refuses to perform.
#
# It has diverged twice. Round 2 anchored `init.sh` to line 1 and this to the
# whole file; round 6 anchored `init.sh` to the opening HTML comment and left
# this a bare substring, so a doc whose line-1 comment merely MENTIONS a marker
# was reported "still an unrendered template — run ./init.sh" while `init.sh`
# correctly left it alone.
SEED_MARKERS: tuple[str, ...] = ("devkit-template: unrendered", "devkit-source: kit-own")

# `[[:space:]]` in the C locale. That class is LOCALE-DEPENDENT in the shell, so
# `init.sh` pins `LC_ALL=C` at both places it uses one — without that, a UTF-8
# locale made the shell match NBSP and U+2028 where this does not, and the two
# predicates disagreed about a file `init.sh` would overwrite (panel round 7).
# If that pin is ever removed, this set stops describing the other side.
POSIX_BLANKS = " \t\n\v\f\r"


def _still_a_skeleton(first_line: str) -> bool:
    """True when line 1 opens an HTML comment whose first token is a seed marker.

    `<!--`, optional blanks, the marker, then a blank or the end. Prose that
    merely mentions a marker does not qualify, and neither does
    `devkit-source: kit-ownership` — the boundary is what stops a prefix match.

    **This MUST agree with `init.sh`'s `_seedable` on every input**, and they are
    two independent implementations in two languages held together by this
    sentence and by matched test shapes — not by shared code. They have diverged
    three times; see SEED_MARKERS for the account. A disagreement is never
    cosmetic: the doctor then prescribes `run ./init.sh` for a file `init.sh`
    will refuse to touch, or stays silent about one it will overwrite.
    """
    if not first_line.startswith("<!--"):
        return False
    # POSIX_BLANKS, not " \t": `sed`'s `[[:space:]]` and the shell's
    # `[[:space:]]` glob both include CR, and `head -n 1` ends at LF only — so on
    # a CR-delimited file a marker comment can be followed by CR where this saw a
    # non-blank and disagreed with init.sh. Python's `str.isspace()` would also
    # accept Unicode spaces the C locale does not; the explicit set keeps the two
    # predicates reading the same characters.
    rest = first_line[len("<!--") :].lstrip(POSIX_BLANKS)
    for marker in SEED_MARKERS:
        if rest == marker:
            return True
        if rest.startswith(marker) and rest[len(marker)] in POSIX_BLANKS:
            return True
    return False


# `paths.engines` default in the kit's own layout — the prefix remapped onto an
# adopter's configured engines directory.
KIT_ENGINE_PREFIX = "scripts"


def _derive_engine_names(kit_owned: tuple[tuple[str, str], ...]) -> tuple[str, ...]:
    """Engine paths as they sit UNDER `paths.engines`, derived from KIT_OWNED.

    Used to probe whether a configured engines directory holds anything at all.
    DERIVED rather than restated: this used to be a hardcoded triple
    (check_doc_budget.py, pr_watch.py, dev_session.sh), so a deliberately
    sized-down install containing only kit_doctor.py and lib/kitconfig.py
    reported "contains no kit engine" — from inside the very directory it was
    executing out of, while the same run counted those two files as
    ``unchanged`` (issue #59).

    Entries outside ``KIT_ENGINE_PREFIX`` are skipped: their location under an
    adopter's engines dir is not derivable by a prefix swap, so including one
    would make the probe stat a path no layout produces. This paragraph used to
    end "Nothing in KIT_OWNED is outside the prefix today", which was already
    false when written — the workflow, doctrine and template entries are all
    outside it, and ``init.sh`` (#360) is one more. The skip is therefore load
    bearing right now rather than prophylactic, which is the opposite of what
    that sentence implied. What keeps it safe is the ``role == "engine"``
    conjunct: every path outside the prefix also carries a non-engine role, so
    the two filters agree today. Adding an ``engine``-role entry outside the
    prefix is the case that would produce a garbage probe path, and nothing
    stops it — see ``test_engine_probe_names_cover_the_real_kit_owned_engines``
    (in the KIT repo, and since #493 also in an adopter's tree that vendored
    ``scripts/tests/`` — one that declined it has neither that test nor any
    other behavioural cover for this module, reported as ``declined`` rather
    than silently, which is the gap #386 named), which is what caught an
    attempt to give ``init.sh`` role ``engine``.

    ``init.sh``'s ``detect_engines_dir()`` used to carry the identical triple —
    the write-side half of the same bug (issue #67); it now derives its probe
    list from the manifest this tuple generates, filtered to top-level engine
    names (its detection must not match an adopter's own generic ``lib/`` file;
    this probe checks a directory the adopter already configured, so it keeps
    them). #47 tracks deriving KIT_OWNED itself from the shipped tree, which
    subsumes the remaining restatements.
    """
    return tuple(
        rel[len(KIT_ENGINE_PREFIX) + 1 :]
        for rel, role in kit_owned
        if role == "engine" and rel.startswith(KIT_ENGINE_PREFIX + "/")
    )


_ENGINE_NAMES: tuple[str, ...] = _derive_engine_names(KIT_OWNED)

# Import statements in a file Python cannot parse. Applied ONLY to `engine` and
# `hook` roles, never to docs or templates: markdown cannot import anything, and
# a doctrine file quoting `from kitconfig import get` inside a code fence would
# otherwise manufacture a dependency edge out of prose. Its user is
# `scripts/hooks/pre-push`, a bash file whose kitconfig import lives inside a
# `python3 - <<'PY'` heredoc.
_TEXT_IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+([A-Za-z_][A-Za-z0-9_.]*)", re.MULTILINE)


# Bash `source` / `.` of another kit file. A shell engine's dependency is a PATH,
# not a module name, so it needs its own scanner — and without one the graph
# fails open on exactly the pair #41 is about: `dev_session.sh` and
# `reconcile_sessions.sh` both `source "$SCRIPT_DIR/lib/repo_root.sh"`, so a tree
# missing `lib/repo_root.sh` reported `0 missing`-that-matters and exit 0 while
# `bash scripts/dev_session.sh` died on line 63. The Python-only version of this
# function shipped that hole and the /upgrade wording built on it went further
# than the text it replaced — "declining one is safe" — which is a worse false
# assurance than the "decide, don't assume" it superseded. Found by the
# adversarial lens on PR #225.
def _imported_modules(text: str) -> set[tuple[int, str]]:
    """``(relative_level, dotted_name)`` for every import in `text`.

    `ast` first, and the choice matters rather than being stylistic: two library
    modules here open with a usage example in the module docstring — the literal
    line ``from devmodel_config import get, load_config, resolve_path`` sits in
    `devmodel_config.py`'s own docstring. A text scan reads that as an import
    and marks the module required by itself; `ast` sees a string constant. The
    regex is the fallback for files Python cannot parse at all.
    """
    modules: set[tuple[int, str]] = set()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {(0, m.group(1)) for m in _TEXT_IMPORT_RE.finditer(text)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update((0, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                modules.add((node.level, node.module))
            elif node.level:
                # `from . import resolver` — the imported NAME is the module.
                modules.update((node.level, alias.name) for alias in node.names)
    return modules


def _module_targets(module: str, package_dir: str) -> tuple[str, ...]:
    """Kit-layout paths a dotted module name could resolve to under `package_dir`."""
    base = "/".join(module.split("."))
    return (f"{package_dir}/{base}.py", f"{package_dir}/{base}/__init__.py")


WORKFLOWS_DIR = PurePosixPath("docs/agentic-dev-kit/workflows")


def _workflow_entry_of(rel: str) -> str | None:
    """The entry ``<slug>.md`` a workflow reference file belongs to, or None.

    A reference file sits one level down, at ``<WORKFLOWS_DIR>/<slug>/<name>.md``;
    an entry or anything deeper has no entry of its own.
    """
    path = PurePosixPath(rel)
    if path.suffix != ".md" or path.parent.parent != WORKFLOWS_DIR:
        return None
    return f"{path.parent}.md"


def derive_dependencies(
    root: Path, kit_owned: tuple[tuple[str, str], ...] = KIT_OWNED
) -> dict[str, list[str]]:
    """Map each kit-owned file to the kit-owned files that import it.

    This is the ``required`` axis #41 asks for, DERIVED rather than declared —
    for the same reason `_derive_engine_names` is derived (#59, #67): a
    hand-maintained list of hard dependencies goes stale exactly when a new
    engine starts importing something, which is the moment it needed to be
    right. A boolean would also be less true than this mapping. "Required" is
    not a property of a file, it is a property of a PAIR: `lib/kitconfig.py`
    matters to a repo that installed an engine and does not matter to one that
    installed none, and both are supported adoptions.

    Resolution mirrors what the engines actually do at run time: the script's
    directory is already on ``sys.path``, and every Python engine inserts its
    ``lib`` child ahead of it. Absolute imports therefore probe ``scripts/lib``
    and then ``scripts``; relative imports resolve against the importing file's
    own package, which is what keeps the `state_paths` package's internal edges
    (``from .resolver import …``) in the graph rather than only its top-level
    name.

    **Shell `source` is NOT scanned, and this is the one real gap.**
    `dev_session.sh` and `reconcile_sessions.sh` both
    `source "$SCRIPT_DIR/lib/repo_root.sh"` — a hard dependency expressed as a
    path rather than a module — so a tree missing `lib/repo_root.sh` reports it
    as an ordinary `missing` while `bash scripts/dev_session.sh` dies on its
    `source` line. That is a live instance of #41's own bug class and it is
    knowingly left open; #228 carries it.

    A scanner for it was built across three review rounds and withdrawn. The
    short version: preventing FALSE edges requires recognising every real
    heredoc opener, and preventing MISSED edges requires knowing whether a
    `source` is in command position — both are tokenizer problems, and each
    regex approximation leaked in one direction or the other. A false edge is
    the harmful direction (it tells an adopter their working install is broken),
    and shipping a mechanism that can produce them is worse than shipping the
    Python-only graph plus a documented hole. #228 has the full account,
    including the four constructs that defeated the last version.

    Non-Python files ARE still scanned for Python-style imports: `pre-push` is
    bash, and its `from kitconfig import …` lives inside a `python3 - <<'PY'`
    heredoc that genuinely executes.

    LIMITS, because a graph that overstates its coverage is worse than a short
    one:

    - Only `engine` and `hook` roles are scanned; see `_TEXT_IMPORT_RE`.
    - Only imports resolving to a KIT_OWNED path are recorded. Third-party and
      stdlib imports are not this function's business, and an engine importing
      an UNTRACKED kit file produces no edge at all — that is #37's class, not
      one this can see.
    - A dynamic import (``importlib``, an ``__import__`` call) is invisible, as
      is a `source` whose path is computed at run time. No file THIS FUNCTION
      SCANS does either today; the qualifier is load-bearing, because several
      TEST modules do use `importlib.util`, and they are neither `engine` nor
      `hook` so they are out of scope. A future ENGINE that did either would get
      a silently thin graph, and no test here would catch it.

      This sentence has now been wrong twice — first claiming "nothing in the
      tree does this", then naming three test modules when there are four — so
      it no longer enumerates them. `grep -rln importlib scripts/` is the
      answer, and unlike a list in a docstring it cannot go stale.
      (Correctness lens, PR #225 rounds 1 and 2.)
    - Shell `source` is not scanned at all, so `lib/repo_root.sh`'s two
      dependents are absent from the graph. Stated above; #228 carries it.
    - One edge is NOT an import: a workflow reference file under
      ``docs/agentic-dev-kit/workflows/<slug>/`` is required by the entry
      ``<slug>.md`` beside it (#1057), when both are `workflow` KIT_OWNED files
      present in this tree. It is decided by path, never by scanning the entry's
      links: the entry tells the agent to read every file in that directory
      before its first action, so a reference file it never names is still
      read, and declining one leaves a run that skipped a read looking like one
      that needed nothing (#146's shape).
    - Every one of these bounds errs toward NO edge. That direction is chosen,
      not incidental: a missing edge degrades a file to plain `missing`, which
      is the pre-#41 behaviour and merely unhelpful, while a false edge tells an
      adopter their working install is broken and to install something they do
      not need. `missing-required` firing wrongly is worse than it not firing,
      and that asymmetry is what decided the shell-scan question above.

    The graph is of THIS checkout, which is the kit's. It says nothing about an
    adopter whose copy of a dependent is at another sha, and #661 is what
    happens when a consumer forgets that — so `inspect` re-checks the version
    before it trusts an edge, under the same asymmetry stated here.
    """
    owned = {rel for rel, _ in kit_owned}
    dependents: dict[str, set[str]] = {}

    def record(target: str, importer: str) -> None:
        if target in owned and target != importer:
            dependents.setdefault(target, set()).add(importer)

    for rel, role in kit_owned:
        if role == "workflow":
            entry = _workflow_entry_of(rel)
            if entry in owned and (root / entry).is_file() and (root / rel).is_file():
                record(rel, entry)
            continue
        if role not in ("engine", "hook"):
            continue
        source = root / rel
        if not source.is_file():
            continue
        text = source.read_text(encoding="utf-8", errors="replace")
        for level, module in _imported_modules(text):
            if level:
                package = PurePosixPath(rel).parent
                for _ in range(level - 1):
                    package = package.parent
                package_dirs = (str(package),)
            else:
                package_dirs = (
                    f"{KIT_ENGINE_PREFIX}/lib",
                    KIT_ENGINE_PREFIX,
                )
            for package_dir in package_dirs:
                for candidate in _module_targets(module, package_dir):
                    record(candidate, rel)
    return {path: sorted(deps) for path, deps in sorted(dependents.items())}


@dataclass
class FileStatus:
    path: str
    role: str
    state: str
    detail: str = ""


@dataclass
class RegistrationStatus:
    """One hook registration, judged by path resolution and bounded semantics.

    Not by hash, and the distinction is the whole design (#379). `.claude/
    settings.json` and `.codex/hooks.json` are the adopter's files — `init.sh`
    prints both blocks and writes neither, precisely because their content is
    theirs (#303) — so hashing them would report every adopter permanently
    `locally-edited`, which is #286's failure. What the kit may legitimately
    assert is mechanical: a registration that names a path is claiming that
    path runs. Codex lifecycle semantics are associated with a kit engine only
    when the command string exactly equals a repository-owned definition; an
    altered shell string receives only the generic path result rather than an
    inferred lifecycle meaning. Once identified exactly, event, matcher,
    timeout, runtime mapping, and object keys are deterministic configuration
    checks. Neither axis pretends to establish project trust or live client
    behavior.

    That is the check that would have caught #359 and #368, both of which an
    operator experienced as *a hook that silently stopped firing* — a
    `PostToolUse` failure does not halt a session, so nothing else reports it.
    """

    runtime: str
    surface: str
    state: str
    detail: str = ""


@dataclass
class LensDefinitionStatus:
    """One configured Claude lens definition compared with the running doctor.

    These files are adopter-owned: the doctor may say that one no longer
    represents the adopter's config, but it must never fold that difference into
    kit-owned file drift or prescribe overwriting it without inspection. The
    doctor owns the pure renderer; ``panel_prompt.py`` is the documented
    regeneration route, while its installed-file drift remains on the existing
    manifest-backed report axis.
    """

    runtime: str
    lens: str
    surface: str
    state: str
    detail: str = ""


@dataclass
class Report:
    kit_version_config: int | None
    kit_version_manifest: int | None
    engines_dir: str
    engines_dir_ok: bool
    hooks_installed: bool
    narrative_rendered: dict[str, bool]
    inspection_root: Path = Path(".")
    # Which of the `narrative_rendered` False entries are an absent file rather
    # than a present one that is still the shipped template / the kit's own
    # contract. `narrative_rendered` stays a bool (a shape change would reach JSON
    # consumers), so the distinction rides here and only the text report reads it.
    narrative_missing: tuple[str, ...] = ()
    # The version values as they were actually written, so the report can tell
    # "a version key that is not a number" (a typo — do not migrate) apart from
    # "no usable version" (pre-v2 — do migrate). Both leave the parsed field at
    # None, and conflating them sends an adopter with `version: v2` into a
    # migration they do not need.
    #
    # LIMIT, because the sentinel is `raw is not None`: an explicit `version:`
    # / `version: null` / `version: ~` resolves to None and is therefore
    # indistinguishable from an absent key. All three render as UNVERSIONED.
    # That is the right advice for an absent key and merely imprecise for a null
    # one, so it is recorded rather than worked around — a second sentinel would
    # be a value that config parsing cannot currently produce.
    kit_version_config_raw: object = None
    kit_version_manifest_raw: object = None
    # Whether a baseline was available AND written by a kit that maintains it
    # (see `_baseline_trusted`). False keeps every mismatch in the undifferentiated
    # `differs` state, which is the pre-#51 behaviour and the honest answer when
    # the record cannot be relied on.
    baseline_trusted: bool = False
    # Lite skills present at their install path and recorded as not installed,
    # in a lite baseline that predates its `kept` record (#1373): a skill kept
    # then reads as drift, and the render says how to re-record it.
    lite_kept_unrecorded: tuple[str, ...] = ()
    # The kit commit the baseline says this install came from. None is a real,
    # supported value — a retro-recorded baseline does not know its provenance —
    # and is why this must never be used as the trust signal.
    baseline_kit_commit: str | None = None
    # True when the baseline and the comparison manifest are the same source —
    # the bare `kit_doctor.py` invocation, where both default to
    # `<root>/kit-manifest.json`. Then "differs from the kit" and "differs from
    # what I installed" are the SAME comparison, so staleness is not merely
    # unobserved, it is unobservABLE: `stale` and `stale-and-edited` cannot
    # occur. Every mismatch is a local edit, which is correct — but the label's
    # claim about the kit's own copy is not, and `render` drops it (panel,
    # adversarial lens).
    baseline_is_comparison: bool = False
    # Whether this run could judge absences against a recorded install set
    # (#286). False is the pre-#286 report, and is what every baseline written
    # before `not_installed` existed still gets — see `_declared_scope` for why
    # that is not inferred.
    declared_scope_known: bool = False
    # Whether the kit's `pre-push` is installed, DECLINED, or simply absent
    # (#381). `hooks_installed` above stays a plain bool and keeps its meaning —
    # a `--json` consumer reading it must not have the answer change shape under
    # it — so the third state arrives beside it rather than inside it.
    hooks_state: str = "not-installed"
    # The profile the config declares (#1320), and the one the baseline recorded
    # when they differ (None when they agree or there is no trusted baseline).
    profile: str = "full"
    baseline_profile_mismatch: str | None = None
    registrations: list[RegistrationStatus] = field(default_factory=list)
    lens_definitions: list[LensDefinitionStatus] = field(default_factory=list)
    files: list[FileStatus] = field(default_factory=list)
    codex_models: dict = field(default_factory=dict)
    # Each compute map the panel's engines would refuse (#1184); advisory.
    compute_problems: list[str] = field(default_factory=list)
    # Why a configured panel has no credential-free boundary (#1534); advisory.
    lens_boundary_problem: str | None = None
    # The logins the operator subscription route admits (#1534); empty is off.
    subscription_route_logins: list[str] = field(default_factory=list)

    @property
    def drifted(self) -> list[FileStatus]:
        # The three split states MUST be listed here. They are refinements of
        # `differs`, not new lesser categories: leaving one out would drop it
        # from the exit code and from the CI manifest gate, so a real drift
        # would report clean the moment the split started naming it precisely.
        return [
            f
            for f in self.files
            if f.state
            in ("differs", "stale", "locally-edited", "stale-and-edited", "unknown-version")
        ]

    @property
    def missing(self) -> list[FileStatus]:
        return [f for f in self.files if f.state == "missing"]

    @property
    def declined(self) -> list[FileStatus]:
        """Absences this repo's baseline records as deliberate."""
        return [f for f in self.files if f.state == "declined"]

    @property
    def new_upstream(self) -> list[FileStatus]:
        """Kit-owned files added after this repo's baseline was recorded."""
        return [f for f in self.files if f.state == "new-upstream"]

    @property
    def broken(self) -> list[FileStatus]:
        """Files that are not installed and should be.

        Two states, one conclusion: `missing-required` is absent-and-depended-on
        (derived from the import graph and the workflow layout), `removed` is
        absent-and-recorded-as-installed (derived from the baseline). Both mean
        the tree is broken rather than sized down, so both reach the exit code
        the same way — which is what this property is for.

        Deliberately NOT folded into `drifted`: a file that is absent has not
        drifted from anything, and this report's whole position is that it does
        not claim more than it knows. They meet only at the exit code.

        `declined` and `new-upstream` are deliberately absent from BOTH. Putting
        either here would reinstate #286's bug with the sign flipped — a healthy
        sized-down adoption failing its own CI gate.
        """
        return [f for f in self.files if f.state in ("missing-required", "removed")]

    @property
    def dead_registrations(self) -> list[RegistrationStatus]:
        """Registrations whose configured lifecycle behavior cannot be relied on.

        `broken` — the file it names is not there. `misconfigured` — the
        runtime event, matcher, timeout, or runtime mapping is not the kit's
        contract. `unverifiable` — an exactly identified Codex lifecycle command
        sits in an object with keys outside the supported structural contract.
        `unreadable` — the
        registration file itself does not parse, so EVERY registration in it is
        unmeasurable, and the runtime that must parse the same JSON is no better
        placed than this check was. Leaving that one out was the shape #379 was
        filed about, one level up: a `⚠` line and exit 0 over a file whose hooks
        nobody can account for (panel, correctness lens, delta round 2).

        The omissions are the point. `unregistered` and `absent` describe an
        adopter who has not wired the hook, which is a
        supported state — `init.sh` only ever PRINTS the block (#303) — and
        failing them would be #286's bug in a third place, a healthy adoption
        failing its own gate forever. `unresolvable` is a registration this check
        could not evaluate; reporting that as broken would be claiming a
        measurement it did not make. `ungranted` is omitted for the first of
        those reasons rather than a new one: an operator who prefers to approve
        each invocation has wired nothing wrong, so failing them would be the
        same bug in a fourth place (#606). `unset` — `[features].hooks` absent
        where a kit registration exists — is omitted for the SECOND reason, not
        the first: the live observation on #698 recorded a Codex client
        discovering these registrations with the switch unset, so failing the
        run would assert an outcome that probe did not establish. An explicit
        `false` is `misconfigured` and still exits 1.

        That this list enumerates every state it omits is the property, and
        `test_dead_registrations_docstring_accounts_for_every_state_it_omits`
        holds it — so a state added without a sentence here fails that test
        rather than going silent.
        """
        return [
            r
            for r in self.registrations
            if r.state in ("broken", "misconfigured", "unverifiable", "unreadable")
        ]


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


# The project files each runtime reads to learn that the kit's hook exists,
# plus the Claude Code local overlay. Literals, for the same reason
# `AGENTS.md` and `CLAUDE.md` are literals in `inspect`: they are the runtime's
# names, not the adopter's, and there is no config key that could hold them —
# a repo that renamed `.claude/settings.json` has no hook either way.
#
# The third element is whether a file with NOTHING TO SAY is worth a line —
# both when it is absent and when it is present but registers no kit hook. The
# overlay is optional by design, so neither says anything about the install; the
# other two are worth stating once, because "no registration here" and "a
# registration that does not work" look identical to an operator who never sees
# the hook fire. (The comment named only the absent case, which is half of what
# the flag gates — panel, correctness lens.)
REGISTRATION_SURFACES: tuple[tuple[str, str, bool], ...] = (
    ("claude", ".claude/settings.json", True),
    ("codex", ".codex/hooks.json", True),
    ("codex", ".codex/config.toml", False),
    ("claude", ".claude/settings.local.json", False),
)

# Expansions for the repo-root stand-in each runtime's registration uses. Claude
# Code exports `CLAUDE_PROJECT_DIR`; Codex exposes no project-dir variable at
# all, so the block `init.sh` prints assigns `root=$(git rev-parse
# --show-toplevel)` and interpolates that — the inline form is here too, because
# an adopter who wrote the registration by hand may not have used the variable.
_ROOT_PLACEHOLDERS: tuple[str, ...] = (
    "$CLAUDE_PROJECT_DIR",
    "${CLAUDE_PROJECT_DIR}",
    "$(git rev-parse --show-toplevel 2>/dev/null)",
    "$(git rev-parse --show-toplevel)",
    "$root",
    "${root}",
)


# Deep enough for any registration a runtime documents (the deepest real shape
# is event -> matcher entry -> hooks list -> hook object, four levels), shallow
# enough that a degenerate document cannot exhaust the interpreter's stack. The
# walk below is the one place this module recurses over adopter-supplied data.
_MAX_REGISTRATION_DEPTH = 64


class _RegistrationTooDeep(Exception):
    """The walk hit `_MAX_REGISTRATION_DEPTH`.

    Raised rather than returned so the surface can be reported `unreadable`,
    which is what it is: a document this check declined to walk to the bottom
    was not measured, and returning the commands found above the cap would say
    "no kit hook registered" about a file that may well register one.

    It is also what makes the cap TESTABLE. The first version returned an empty
    list, and the test written for it passed with the cap removed — `json.loads`
    exhausts its own recursion budget first on a 10,000-deep document, so the
    walk was never reached and the property was named by a test and pinned by
    nothing (panel, adversarial lens, delta round).
    """


def _hook_commands(node: object, depth: int = 0, inside_hooks: bool = False) -> list[str]:
    """Every ``command`` string anywhere in a registration document.

    A recursive walk rather than a path lookup into `hooks.PostToolUse[…]`:
    the event names differ per runtime and grow over time (`SessionStart` is
    already a second one), and a lookup that knows only the events the kit ships
    today would silently stop seeing a registration the day one is added — which
    is precisely the class of blindness this check exists to remove.

    Scoped to a `hooks` subtree, at any depth, and that scoping is load-bearing:
    `.claude/settings.json` carries `command` strings that are not hooks at all —
    `statusLine.command` is one — and judging those reported a repo with NO kit
    hook registered as having a BROKEN one, exit 1, while suppressing the line
    that would have said "none registered" (panel, adversarial lens, PR #389).
    Keying on `hooks` rather than on the event names keeps the property that
    made the walk worth having.

    Depth-capped, because the recursion is over a file the adopter owns and the
    parse above it already promises to degrade rather than abort. A valid but
    degenerately nested document (10,000 levels of `[[[…]]]`) raised
    `RecursionError` straight out of `inspect()` — a traceback instead of the
    per-file `unreadable` this module states as its own rule two functions up
    (panel, adversarial lens, PR #389).
    """
    if depth > _MAX_REGISTRATION_DEPTH:
        if not inside_hooks:
            # Deep material OUTSIDE a hooks subtree is not this check's business,
            # so stop descending and say nothing. Counting it against the budget
            # made an unrelated blob elsewhere in `.claude/settings.json` report
            # the whole surface `unreadable` — exit 1, on an install whose hook
            # was sitting shallow and resolvable right beside it. A permanent
            # false warning is the shape #381 exists to remove (panel,
            # adversarial lens, round 8).
            return []
        raise _RegistrationTooDeep(
            f"nesting deeper than {_MAX_REGISTRATION_DEPTH} levels — not walked"
        )
    found: list[str] = []
    if isinstance(node, dict):
        command = node.get("command")
        if inside_hooks and isinstance(command, str):
            found.append(command)
        for key, value in node.items():
            found.extend(_hook_commands(value, depth + 1, inside_hooks or key == "hooks"))
    elif isinstance(node, list):
        for value in node:
            found.extend(_hook_commands(value, depth + 1, inside_hooks))
    return found




# A stand-in for the repo root that survives word-splitting. NOT the root
# itself: a root path containing a space — `~/My Project`, a
# `OneDrive - Company` sync folder, a home directory built from someone's full
# name — ended the word at that space, and the remainder, beginning with `/`,
# was read as an absolute path and reported `✗ NO SUCH FILE` with exit 1 for a
# hook that is present and would fire. The same substitution makes the inline
# `$(git rev-parse --show-toplevel)` form safe, which carries spaces of its own.
#
# `_script_words` is where the marking now happens, per segment, because
# quoting decides whether a placeholder expands at all — see its docstring.
# (This comment named `_script_token`, the delimiter walk two rounds of fixes
# ago, and described the mechanism that replaced it as the one it replaced; a
# lens caught it. Same class as the rest of this session.)
#
# A JSON escape can decode to NUL and impersonate this marker on the generic
# path-resolution axis. The bounded Codex lifecycle check does not rely on that
# axis for its positive result: only the exact canonical command is `verified`,
# and a command containing such a decoded marker is not that command.
_ROOT_SENTINEL = "\x00devkit-root\x00"


def _mark_root(command: str) -> str:
    """`command` with each known repo-root stand-in replaced by `_ROOT_SENTINEL`.

    Bare `$NAME` forms are replaced only when what follows cannot be part of a
    shell identifier. A plain `str.replace` rewrote `$rootcause_dir` — an
    adopter's own variable — into `<root>cause_dir`, and then reported the real,
    present hook `broken` at a path no shell would ever build: a shell resolves
    the longest identifier, never `$root` plus a literal remainder (panel,
    adversarial lens). The `${…}` and `$(…)` forms are self-delimiting and are
    replaced literally.
    """
    for placeholder in _ROOT_PLACEHOLDERS:
        if placeholder.endswith("}") or placeholder.startswith("$("):
            command = command.replace(placeholder, _ROOT_SENTINEL)
        else:
            command = re.sub(
                re.escape(placeholder) + r"(?![A-Za-z0-9_])", _ROOT_SENTINEL, command
            )
    return command


def _script_words(command: str) -> tuple[bool, list[str]]:
    """The shell WORDS of a command, quoting resolved and root placeholders
    marked — one pass, because in a shell those two things are the same pass.

    A hand-rolled delimiter walk was here first, and it was not shell-aware in
    ways that each produced a confident falsehood about a healthy install: it
    treated a quote as a word boundary, so `"$root"/scripts/hooks/x.py` — quoting
    only the part that needs it, and identical to the fully-quoted form — was cut
    at the closing quote and the remainder read as an absolute path; and it
    stopped at any space, cutting `"/My Project/scripts/hooks/x.py"` in half.

    `shlex` is the shell's own lexer, and neither of its modes fits: `posix=True`
    discards the quoting this needs (see below), and `posix=False` ENDS a word at
    a closing quote, splitting exactly the shape the walk got wrong. So the scan
    is here, and it is small: split on unquoted whitespace, and mark placeholders
    only in segments the shell would expand.

    **Single quotes suppress expansion**, and that is the load-bearing half:
    `'$CLAUDE_PROJECT_DIR/hook.py'` is a literal path containing a `$`, a
    registration that can never fire. Marking the root there anyway reported that
    dead hook as `resolves`, exit 0 — the exact failure #379 exists to catch
    (panel, adversarial lens, PR #389).

    A backslash escapes the next character outside single quotes, so an escaped
    space keeps a word whole. An unterminated quote leaves its tail literal,
    which is the conservative reading of a line no shell would run.
    """
    words: list[str] = []
    parts: list[str] = []
    buf: list[str] = []
    state: str | None = None
    escaped = False
    comment = False

    def flush(expandable: bool) -> None:
        if buf:
            segment = "".join(buf)
            parts.append(_mark_root(segment) if expandable else segment)
            buf.clear()

    def end_word() -> None:
        flush(state != "'")
        if parts:
            words.append("".join(parts))
            parts.clear()

    for char in command:
        if comment:
            if char in "\n\r":
                comment = False
                end_word()
            continue
        if escaped:
            # An escaped character is LITERAL, so it must not be marked: a shell
            # never expands `\$CLAUDE_PROJECT_DIR`, and marking it anyway
            # reported a registration that can only fail as `resolves` — a dead
            # hook with a clean bill of health, which is #379's own failure
            # (panel, adversarial lens, round 9). Flushing first keeps the
            # segment before it expandable.
            flush(True)
            parts.append(char)
            escaped = False
        elif state != "'" and char == "\\":
            escaped = True
        elif state is None and char == "#" and not buf and not parts:
            # A shell never runs what follows an unquoted `#` at a word start.
            # The scan did, so a name mentioned in an explanatory comment beside
            # a hook line was read as an invocation — reporting a phantom
            # registration, or a dead one, from a comment (panel, adversarial
            # lens, round 7).
            comment = True
        elif state is None and (char in " \t\n\r" or char in ";&|<>()"):
            end_word()
        elif state is None and char in "\"'":
            flush(True)
            state = char
        elif state == char:
            flush(state == '"')
            state = None
        else:
            buf.append(char)
    end_word()

    cleaned = []
    for word in words:
        assignment = re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=(.*)", word, re.DOTALL)
        if assignment:
            # An assignment form (`HOOK="$root/…"`) should yield the path.
            word = assignment.group(1)
        # A separator glued to the last word of a statement (`…/hook.py; exec …`).
        cleaned.append(word.rstrip(";&|"))
    # `state` is still set only when a quote never closed. A shell would refuse
    # the line too, so the honest report is that this command was not judged —
    # not that it registers nothing, and not that its path is missing.
    return state is None, cleaned


# What a file is renamed to when it is taken out of service, rather than "any
# single extra extension" — see `_match_word`.
_OUT_OF_ROTATION_SUFFIXES = frozenset(
    {"disabled", "off", "bak", "old", "orig", "unused", "save", "skip"}
)


def _matching_words(words: list[str], name: str) -> list[str]:
    """Every word naming `name`.

    Matched on the BASENAME rather than by substring: `env_paths.py` ends with
    `paths.py`, and matching that claimed an adopter's own file as the kit's.
    """
    matches: list[str] = []
    for word in words:
        base = PurePosixPath(word).name
        if base == name:
            matches.append(word)
            continue
        # A named out-of-rotation suffix, and nothing else. `hook.py.disabled` is
        # the kit's own hook taken out of service and worth reporting dead;
        # `logs/hook.py.log` is an unrelated ARGUMENT, and claiming it produced
        # `✗ NO SUCH FILE` and exit 1 for a repo that had registered no kit hook
        # at all. The rule was "one extra extension with no further dot", which
        # excluded `.out.log` and admitted `.log` — the commoner spelling of the
        # same thing (panel, adversarial lens, rounds 6 and 7).
        #
        # An allowlist errs toward silence: a hook renamed to something not
        # listed reports as unregistered rather than dead, which is this check's
        # own doctrine — never claim a measurement it did not make.
        suffix = base[len(name) + 1 :].lower() if base.startswith(name + ".") else None
        if suffix in _OUT_OF_ROTATION_SUFFIXES:
            matches.append(word)
    return matches


def _match_word(words: list[str], name: str) -> str | None:
    """The first word naming `name`, or None."""
    return next(iter(_matching_words(words, name)), None)


def _invocable_kit_scripts() -> set[str]:
    """Kit script basenames a registration could plausibly INVOKE.

    Narrower than "every kit-owned file with a script extension", which swept in
    library modules — `paths.py`, `resolver.py`, `kitconfig.py`, `__init__.py`.
    Combined with a name match, that set claimed an adopter's own
    `scripts/my_hooks/env_paths.py`, and renaming their unrelated file produced
    `✗ NO SUCH FILE` and exit 1 with nothing to tell them why (panel,
    adversarial lens). Anything under a `lib/` is imported, never invoked.

    Role `test` is excluded for the same reason: a test module is collected and
    run by pytest, never named in a hook registration. Left in, #493's 16
    `scripts/tests/*.py` basenames (`conftest.py`, `test_kit_doctor.py`,
    `_repo_layout.py`, …) leaked into this set, so an adopter's OWN unrelated
    script sharing one of those names — `scripts/my_hooks/conftest.py`
    registered in `.claude/settings.json`, say — was misjudged as a kit file:
    classified `broken`, landed in `dead_registrations`, and flipped the exit
    code 0->1 on an otherwise healthy install. That is exactly the class
    `test_an_adopters_own_script_is_not_judged_as_a_kit_hook` closed for
    library modules, reopened by the new role (panel, both lenses, #527).

    Repo-only scripts are excluded too: they do not ship into an adopter and
    therefore cannot define whether an adopter-owned registration is a kit
    registration.

    Defence in depth rather than the whole defence: the boundary check in
    `_match_word`'s basename comparison is what actually stops `env_paths.py`
    matching `paths.py`.
    This narrows the surface that check has to be right about.
    """
    return {
        PurePosixPath(rel).name
        for rel, role in KIT_OWNED
        if rel.endswith((".py", ".sh"))
        and "/lib/" not in rel
        and role not in ("template", "test", REPO_ONLY_ROLE)
    }


_CODEX_HOOK_CONTRACT: dict[str, tuple[str, frozenset[str], int]] = {
    "check_doc_budget.py": ("SessionStart", frozenset(("", "*")), 15),
    "pr_followup_hook.py": ("PostToolUse", frozenset(("^Bash$",)), 10),
}


# The engines the cockpit's own allow-list is worth checking for (#606). ONE
# entry, and the narrowness is the design rather than an unfinished list.
#
# `pr_watch.py` earns it by being the engine `pr-watch` invokes in a POLL LOOP:
# ungranted, it prompts once per poll for as long as the watch runs, which is
# the friction the allow-list exists to remove. Every other kit engine is a
# once-per-session operator-initiated command, where a single approval is not
# friction worth a check — and a check that named them would report `ungranted`
# against adopters who are perfectly happy approving them, which is #286's
# failure wearing a new label.
#
# This is deliberately NOT derived from `KIT_OWNED` the way the hook check is.
# There, breadth is right: every kit script a registration NAMES is claiming to
# run, so the set follows the manifest. Here the claim runs the other way — that
# an engine SHOULD have a grant — and that is a judgement about one workflow's
# invocation pattern, not a property of the file. A manifest-derived set would
# assert it about every engine the kit ever adds.
_CLAUDE_PERMISSION_ENGINES: frozenset[str] = frozenset({"pr_watch.py"})

# The Claude Code permission rule this check reads: a `Bash(…)` rule whose
# content is a command, with the `:*` suffix marking it a PREFIX rule rather
# than an exact one. The capture is the command; the second group is present
# only for the prefix form, and the caller needs that distinction — see
# `_bash_allow_prefixes`.
_BASH_PERMISSION_RULE = re.compile(r"^Bash\((.*?)(:\*)?\)$", re.DOTALL)


def _bash_allow_prefixes(document: object) -> list[str] | None:
    """The command prefixes `permissions.allow` grants, or None for "everything".

    `allow` only. `deny` and `ask` are read by neither: this check answers
    whether an engine can run WITHOUT a prompt, and `ask` is a prompt while
    `deny` is the absence of a grant — folding either in would make a rule that
    withholds permission read as one that confers it.

    None is the whole-tool case, which grants every command and therefore every
    engine. Returning a sentinel rather than a synthetic prefix keeps the caller
    from having to model "matches anything" as a string it then lexes.

    **Which spellings are whole-tool grants was measured, not assumed.** Under
    `claude -p --restricted --tools Bash --strict-mcp-config --settings <inline>`
    at Claude Code 2.1.251 on 2026-08-29 — a configuration that gates on `allow`,
    proved by a control run whose empty allow list refused the probe command and
    recorded a `permission_denials` entry for it — `Bash` and `Bash(*)` each ran
    a command no rule named, and `Bash(:*)` did not. `Bash(:*)` is therefore
    absent from the tuple below, where it was previously asserted alongside the
    other two.

    Dropping it needs no compensating branch: it still matches
    `_BASH_PERMISSION_RULE` and contributes the empty prefix, which lexes to no
    words, and `_grants_invocation` rejects an empty word list. So it grants
    nothing by the same route any other non-covering rule does.

    An earlier reading of these three came from the **deny** matcher, since
    headless `-p` gates on `deny` and not on the absence of an `allow`; it
    disagreed with the measurement above on two of the three, and the reading
    that survives is the one taken on the side this function is about.

    **Only the `:*` form counts, and that is the whole question this function
    answers.** A rule WITHOUT the suffix is an exact command match, not a
    prefix — measured at Claude Code 2.1.251 against the deny matcher, which
    shares this grammar: under `Bash(git status)`, `git status` was refused and
    `git status --short` was not. So an exact rule naming an engine pre-approves
    exactly one argument-less invocation, and `pr-watch` polls with a PR number
    and flags that vary per call. Counting it as a grant told an adopter their
    polls were covered when every one of them would still stop for approval —
    the false reassurance this check exists to prevent, in the direction that is
    harder to notice because nothing prompts you to look.

    A review lens raised it; the measurement above is what settled it, because
    the author's own earlier probe had tested THIS MODULE's behaviour and
    mistaken it for the client's. That measurement observed the `deny` matcher,
    and the same pair has since been re-measured on the `allow` side under the
    allow-gating configuration named earlier in this docstring, at Claude Code
    2.1.251 on 2026-08-29: under
    `Bash(touch ran.marker)`, `touch ran.marker` ran and
    `touch ran.marker extra.txt` was refused with a `permission_denials` entry,
    while `Bash(touch:*)` ran the longer form. So the exact-vs-prefix reading
    holds on the side this function is about, and no longer rests on the two
    lists sharing a grammar.
    """
    if not isinstance(document, dict):
        return []
    permissions = document.get("permissions")
    if not isinstance(permissions, dict):
        return []
    allow = permissions.get("allow")
    if not isinstance(allow, list):
        return []
    prefixes: list[str] = []
    for rule in allow:
        if not isinstance(rule, str):
            continue
        # A bare tool name is the whole-tool grant, and `Bash(*)` is the same
        # thing spelled with the wildcard. Either one covers every engine, so
        # there is nothing left to report ungranted. `Bash(:*)` reads like a
        # third spelling of the same thing and is not one — see the docstring
        # for the run that separated them.
        if rule.strip() in ("Bash", "Bash(*)"):
            return None
        match = _BASH_PERMISSION_RULE.match(rule.strip())
        if match and match.group(2):
            prefixes.append(match.group(1))
    return prefixes


def _same_path(named: Path, target: Path) -> bool:
    """Whether two paths name the same file, normalizing `..` and symlinks.

    `==` alone is LEXICAL, and the gap is narrow but real: `pathlib` folds away
    `./` and doubled slashes when it parses (`Path("./scripts/pr_watch.py")` is
    already `scripts/pr_watch.py`, so those forms compared equal before this
    function existed), but it does not fold `..` — `scripts/../scripts/pr_watch.py`
    stayed unequal and the engine was reported `ungranted` at a path that does
    run it. A review bot raised this against the `./` form, which does not
    reproduce; the `..` form does, and a symlinked repo root or engine is the
    other case.

    It also makes `_granted_engine_names`'s docstring true. That comment said
    the comparison was "equality against the resolved engine path" while the
    code resolved nothing — the kind of claim that reads as verified because it
    sits beside working code.

    `strict=False` is the default and returns a normalized absolute path for a
    path that does not exist, which every ungranted case relies on.

    **The `except` catches two types because `resolve()` signals a symlink loop
    differently on different Pythons, and this repo learned that from CI rather
    than from reading.** A first version caught `OSError` alone, on a local
    measurement at Python 3.14.6 where `resolve()` on a loop path simply RETURNS
    it unresolved — from which the comment then concluded, wrongly, that the
    clause had no reachable trigger at all. CI runs Python 3.12, where the same
    input raises **`RuntimeError`** ("Too many levels of symbolic links", via
    `pathlib.check_eloop`), and the suite went red on exactly the test written to
    cover this. One version is not the behaviour; both are named here because
    either may be what an adopter has.

    So the clause is reachable, it is pinned by
    `test_a_symlink_loop_in_the_named_path_yields_no_grant_and_no_crash` on any
    Python that raises, and the degrade is the module's standing rule: adopter
    input degrades the report instead of aborting it, since a raise here takes
    down the whole run. Falling back to the lexical comparison can only
    under-report a grant — one more advisory line — never invent one.
    """
    if named == target:
        return True
    try:
        return named.resolve() == target.resolve()
    except (OSError, RuntimeError):
        return False


# How the kit's own workflow invokes an engine, as argv tokens with the engine
# path last. `pr-watch.md` and `dev_session.sh` both issue `uv run <path> …`,
# and `init.sh` advises exactly that rule, so this is the command a grant has to
# cover rather than a guess at one.
#
# An adopter who runs the engine some other way (`python3 <path>`) gets a false
# `ungranted` here. That is the safe direction — an advisory line they can
# ignore — and it is consistent with the rule the kit prints. The alternative,
# accepting any runner, is what this function did before and is the defect the
# comment on `_grants_invocation` records.
_ENGINE_INVOCATION_PREFIX: tuple[str, ...] = ("uv", "run")


def _grants_invocation(
    words: list[str], configured: str, root: Path
) -> bool:
    """Whether a rule's lexed prefix pre-approves `uv run <configured> …`.

    A **token-wise prefix test**, which is what Claude Code's prefix rules
    actually are — matched on argv token boundaries, not on substring. So the
    rule's words must be the opening words of the invocation, in order.

    This replaced a test that asked only whether ANY word in the rule resolved
    to the engine path, and that was wrong in both directions at once —
    measured through `inspect_registrations`, not reasoned:

    - `Bash(cat scripts/pr_watch.py:*)` reported the engine GRANTED. So did
      `ruff check …` and `rm …`. None of them pre-approves running the engine;
      every poll would still stop for approval while the check reported clean.
      A review lens found this one.
    - `Bash(uv run:*)`, which genuinely does pre-approve every poll, reported
      `ungranted`. The engine's path appears nowhere in that rule, and the old
      test could only find grants that named it.

    The first direction is the dangerous one — false reassurance from the single
    check built to surface this friction — and the second shows the shape of the
    error was not a missing case but the wrong question. Asking whether the rule
    is a prefix of the invocation answers both at once.

    A rule LONGER than the invocation (`uv run <path> --json`) is not a prefix
    of it and does not count. It pre-approves some polls and not others —
    `--mark-seen` would still prompt — so reporting it as covering the workflow
    would be the same false reassurance in a smaller way.
    """
    invocation = [*_ENGINE_INVOCATION_PREFIX, configured]
    if not words or len(words) > len(invocation):
        return False
    target = root / configured
    for index, word in enumerate(words):
        expected = invocation[index]
        if index < len(_ENGINE_INVOCATION_PREFIX):
            if word != expected:
                return False
            continue
        # The path position, compared as a path rather than as text so an
        # equivalent spelling or the expanded project-dir variable still counts.
        named = Path(word.replace(_ROOT_SENTINEL, str(root)))
        if not named.is_absolute():
            named = root / named
        if not _same_path(named, target):
            return False
    return True


def _granted_engine_names(
    prefixes: list[str] | None, engine_paths: dict[str, str], root: Path
) -> set[str]:
    """The engine basenames some allow rule pre-approves running.

    Note what this does NOT do, because the previous version did it and it was
    the defect: it does not look for the engine's path anywhere in the rule. It
    asks `_grants_invocation` whether the rule opens the command the workflow
    issues. See that function for the two-directional failure that motivated it.

    An unlexable prefix (an unbalanced quote) contributes nothing — no shell
    would run it either — and can only leave an engine reported `ungranted`, a
    line that neither fails the run nor claims a defect.
    """
    if prefixes is None:
        return set(engine_paths)
    granted: set[str] = set()
    for prefix in prefixes:
        lexed, words = _script_words(prefix)
        if not lexed:
            continue
        for name, configured in engine_paths.items():
            if name not in granted and _grants_invocation(words, configured, root):
                granted.add(name)
    return granted



def _codex_registration_semantics(
    document: object,
    surface: str,
    engine_paths: dict[str, str],
    occurrences: dict[str, dict[str, int]] | None = None,
) -> list[RegistrationStatus]:
    """Verify only repository-owned Codex lifecycle strings, never shell equivalence.

    ``/hooks`` remains authoritative for what the client loaded. This check can
    prove the JSON/TOML structure and exact command string Codex will receive
    after trust. A different shell spelling is not assigned lifecycle semantics
    at all; the generic registration-path axis may still report its path.
    """
    if surface not in (".codex/hooks.json", ".codex/config.toml"):
        return []

    statuses: list[RegistrationStatus] = []
    if occurrences is None:
        occurrences = {}

    def problem(detail: str) -> None:
        statuses.append(RegistrationStatus("codex", surface, "misconfigured", detail))

    def unverifiable(detail: str) -> None:
        statuses.append(RegistrationStatus("codex", surface, "unverifiable", detail))

    expected_commands = {
        "check_doc_budget.py": (
            'root="$(git rev-parse --show-toplevel 2>/dev/null)" || exit 0; '
            '[ -n "$root" ] || exit 0; [ -z "${JOB_NAME:-}" ] || exit 0; '
            f'uv run --script "$root/{engine_paths["check_doc_budget.py"]}" '
            "--quiet || true"
        ),
        "pr_followup_hook.py": (
            'root="$(git rev-parse --show-toplevel 2>/dev/null)" || exit 0; '
            '[ -n "$root" ] || exit 0; '
            f'exec python3 "$root/{engine_paths["pr_followup_hook.py"]}" '
            "--runtime codex"
        ),
    }

    forbidden_commands = {
        "check_memory_budget.py": (
            'root="$(git rev-parse --show-toplevel 2>/dev/null)" || exit 0; '
            '[ -n "$root" ] || exit 0; [ -z "${JOB_NAME:-}" ] || exit 0; '
            f'uv run --script "$root/{engine_paths["check_memory_budget.py"]}" '
            "--quiet || true"
        )
    }

    def command_names(command: str) -> set[str]:
        """Names assigned only by exact repository-owned command strings."""
        return {
            name
            for name, expected in (expected_commands | forbidden_commands).items()
            if command == expected
        }

    def recognized_names(node: object) -> set[str]:
        names: set[str] = set()
        pending = [node]
        while pending:
            nested = pending.pop()
            if isinstance(nested, str):
                names.update(command_names(nested))
            elif isinstance(nested, dict):
                pending.extend(nested.values())
            elif isinstance(nested, list):
                pending.extend(nested)
        return names

    if not isinstance(document, dict):
        for name in recognized_names(document):
            problem(f"{name} lifecycle document must be an object")
        return statuses

    events = document.get("hooks")
    if not isinstance(events, dict):
        for name in recognized_names(events):
            problem(f"{name} lifecycle events must be an object")
        return statuses

    for event, groups in events.items():
        if not isinstance(groups, list):
            for name in recognized_names(groups):
                problem(f"{name} {event} matcher groups must be a list")
            continue
        for group in groups:
            if not isinstance(group, dict):
                for name in recognized_names(group):
                    problem(f"{name} matcher group must be an object")
                continue
            matcher = group.get("matcher")
            handlers = group.get("hooks")
            if not isinstance(handlers, list):
                for name in recognized_names(handlers):
                    problem(f"{name} command handlers must be a list")
                continue
            for handler in handlers:
                if not isinstance(handler, dict):
                    for name in recognized_names(handler):
                        problem(f"{name} command handler must be an object")
                    continue
                command = handler.get("command")
                if not isinstance(command, str):
                    for name in recognized_names(handler):
                        problem(f"{name} command must be a string")
                    continue
                for name in sorted(command_names(command)):
                    if name == "check_memory_budget.py":
                        problem(
                            "check_memory_budget.py is Claude-only and must not be "
                            "referenced by a Codex command hook"
                        )
                        continue
                    expected_event, accepted_matchers, expected_timeout = (
                        _CODEX_HOOK_CONTRACT[name]
                    )
                    surface_occurrences = occurrences.setdefault(surface, {})
                    surface_occurrences[name] = surface_occurrences.get(name, 0) + 1
                    if handler.get("type") != "command":
                        problem(f"{name} must use a command handler")
                    if event != expected_event:
                        problem(f"{name} must be registered under {expected_event}")
                    matcher_is_accepted = (
                        name == "check_doc_budget.py" and "matcher" not in group
                    ) or (
                        isinstance(matcher, str) and matcher in accepted_matchers
                    )
                    if not matcher_is_accepted:
                        if name == "check_doc_budget.py":
                            problem(
                                "check_doc_budget.py SessionStart matcher must be omitted, "
                                'empty, or "*" for open-ended match-all coverage'
                            )
                        else:
                            problem(
                                'pr_followup_hook.py PostToolUse matcher must be "^Bash$"'
                            )
                    timeout = handler.get("timeout")
                    if type(timeout) is not int or timeout != expected_timeout:
                        problem(f"{name} timeout must be {expected_timeout} seconds")
                    canonical_group_keys = {"hooks"}
                    if name != "check_doc_budget.py" or "matcher" in group:
                        canonical_group_keys.add("matcher")
                    object_shape_is_unsupported = (
                        set(handler) != {"type", "command", "timeout"}
                        or set(group) != canonical_group_keys
                    )
                    if object_shape_is_unsupported:
                        unverifiable(
                            f"{name} lifecycle object contains unsupported keys; only "
                            "the installer-emitted key set was verified"
                        )
                    elif (
                        handler.get("type") == "command"
                        and event == expected_event
                        and matcher_is_accepted
                        and type(timeout) is int
                        and timeout == expected_timeout
                    ):
                        detail = f"{name} canonical lifecycle form verified"
                        if name == "check_doc_budget.py" and "matcher" in group:
                            detail = (
                                "check_doc_budget.py supported match-all lifecycle "
                                "form verified"
                            )
                        statuses.append(
                            RegistrationStatus(
                                "codex",
                                surface,
                                "verified",
                                detail,
                            )
                        )

    return statuses


def inspect_registrations(root: Path, engines_dir: str) -> list[RegistrationStatus]:
    """Whether each runtime's hook registration names a path that exists.

    Derived from the adopter-facing `KIT_OWNED` entries rather than from a list
    of hook names: an adopter registering `check_doc_budget.py` on
    `SessionStart` gets the same check as one registering
    `pr_followup_hook.py` on `PostToolUse`, and adding an adopter-facing kit
    script does not require remembering to add it here too.
    """
    # Scripts a registration could plausibly INVOKE, not every kit-owned file
    # with a script extension. The wider set swept in library modules —
    # `paths.py`, `resolver.py`, `kitconfig.py`, `__init__.py` — and combined
    # with a substring match that turned an adopter's own
    # `scripts/my_hooks/env_paths.py` into a "kit hook" (it ends in `paths.py`).
    # Renaming their own unrelated file then produced `✗ NO SUCH FILE` and exit
    # 1, permanently and with no way for them to know why (panel, adversarial
    # lens, delta round). Anything under a `lib/` is imported, never invoked.
    kit_scripts = _invocable_kit_scripts()
    engine_paths = {
        PurePosixPath(rel).name: _remap(rel, engines_dir)
        for rel, role in KIT_OWNED
        if PurePosixPath(rel).name in kit_scripts
        and role not in ("template", "test", REPO_ONLY_ROLE)
    }
    statuses: list[RegistrationStatus] = []
    codex_documents: dict[str, object] = {}
    codex_occurrences: dict[str, dict[str, int]] = {}
    # Accumulated ACROSS the Claude surfaces rather than judged per surface,
    # because the overlay is a real place to put a grant: an adopter who keeps
    # `.claude/settings.local.json` out of version control and grants there is
    # covered, and reporting `.claude/settings.json` ungranted would be a
    # falsehood about a repo whose prompts are already gone.
    claude_permission_grants: set[str] = set()
    claude_permissions_read = False
    for runtime, surface, report_absent in REGISTRATION_SURFACES:
        path = root / surface
        if not path.is_file():
            if report_absent:
                statuses.append(RegistrationStatus(runtime, surface, "absent"))
            continue
        if path.suffix == ".toml" and tomllib is None:
            statuses.append(
                RegistrationStatus(
                    runtime,
                    surface,
                    "unreadable",
                    "TOML parser unavailable; run kit_doctor through uv",
                )
            )
            continue
        try:
            source = path.read_text(encoding="utf-8")
            document = tomllib.loads(source) if path.suffix == ".toml" else json.loads(source)
        except _REGISTRATION_PARSE_ERRORS as exc:
            # Same degrade-don't-abort rule the baseline read follows: a
            # registration file this run could not parse is reported, never
            # raised. A diagnostic that dies on one malformed file tells the
            # adopter nothing about the other thirty-six.
            #
            # `RecursionError` belongs in this list and was the omission: a
            # VALID but degenerately nested document (thousands of `[[[…]]]`)
            # exhausts the stack inside `json.loads` itself, and the walk below
            # is capped for the same reason. Both were reachable, and both
            # produced a traceback where this line promises a report (panel,
            # adversarial lens, PR #389).
            statuses.append(RegistrationStatus(runtime, surface, "unreadable", str(exc)))
            continue
        if runtime == "claude":
            # Read before the hook walk, and unconditionally: a document whose
            # `hooks` subtree is missing or degenerate still carries a
            # `permissions` block the operator wants judged, and the walk below
            # can `continue` past this point on an unreadable one.
            claude_permissions_read = True
            claude_permission_grants |= _granted_engine_names(
                _bash_allow_prefixes(document), engine_paths, root
            )
        registration_document: object = document
        if surface == ".codex/config.toml" and isinstance(document, dict):
            registration_document = {"hooks": document.get("hooks")}
        try:
            commands = _hook_commands(registration_document)
        except (_RegistrationTooDeep, RecursionError) as exc:
            # The walk gets the same treatment as the parse, and for the same
            # reason. `RecursionError` stays beside the cap because the cap is
            # this module's limit and the interpreter's is not the same number.
            statuses.append(RegistrationStatus(runtime, surface, "unreadable", str(exc)))
            continue
        found: list[RegistrationStatus] = []
        seen: set[str] = set()
        for command in commands:
            # Marking happens per WORD, inside `_script_words`, because whether a
            # placeholder expands depends on the quoting around it.
            lexed, words = _script_words(command)
            if not lexed:
                found.append(
                    RegistrationStatus(
                        runtime, surface, "unresolvable", "unbalanced quote — not lexable"
                    )
                )
                continue
            for name in sorted(kit_scripts):
                token = _match_word(words, name)
                if token is None or token in seen:
                    continue
                seen.add(token)
                if "$" in token:
                    # An expansion this check does not know. Saying so is the
                    # honest answer: `broken` would assert a file is missing
                    # from a path that was never resolved.
                    found.append(
                        RegistrationStatus(
                            runtime, surface, "unresolvable", token.replace(_ROOT_SENTINEL, "$ROOT")
                        )
                    )
                    continue
                target = Path(token.replace(_ROOT_SENTINEL, str(root)))
                if not target.is_absolute():
                    # A relative token is relative to the repo root: every shape
                    # the kit prints either interpolates the root or `cd`s to it
                    # first.
                    target = root / target
                try:
                    shown = str(target.relative_to(root))
                except ValueError:
                    shown = str(target)
                found.append(
                    RegistrationStatus(
                        runtime,
                        surface,
                        "resolves" if target.is_file() else "broken",
                        shown,
                    )
                )
        if not found and report_absent:
            # A registration file with no kit script in it. Not an error: the
            # adopter may have declined the hook, and `/hooks` in a live session
            # is the only authority on what a runtime actually loaded. Silent for
            # the optional overlay, which carries a registration only if the
            # adopter chose to put one there.
            found.append(
                RegistrationStatus(runtime, surface, "unregistered", f"engines: {engines_dir}")
            )
        statuses.extend(found)
        if runtime == "codex":
            codex_documents[surface] = document
            statuses.extend(
                _codex_registration_semantics(
                    document,
                    surface,
                    engine_paths,
                    codex_occurrences,
                )
            )
    # The cockpit permissions result (#606), reported once per engine against
    # `.claude/settings.json` rather than once per surface — the grant may live
    # in either, so only the union of them has an answer.
    #
    # Gated on having READ a Claude surface. With no `.claude/` at all the repo
    # is not a Claude adoption, and reporting a missing grant there would be the
    # same over-claim as reporting a missing hook: the `absent` line above
    # already says the only true thing available.
    if claude_permissions_read:
        for name in sorted(_CLAUDE_PERMISSION_ENGINES):
            configured = engine_paths.get(name)
            # Not installed is not ungranted. An adopter who declined the engine
            # wants no rule naming it, and a line telling them to add one would
            # be advice to grant a command they do not have.
            if configured is None or not (root / configured).is_file():
                continue
            if name in claude_permission_grants:
                continue
            statuses.append(
                RegistrationStatus(
                    "claude",
                    ".claude/settings.json",
                    "ungranted",
                    configured,
                )
            )
    occurrence_names = {
        name for source_counts in codex_occurrences.values() for name in source_counts
    }
    for name in sorted(occurrence_names):
        sources = [
            surface
            for surface, source_counts in codex_occurrences.items()
            if source_counts.get(name, 0)
        ]
        total = sum(codex_occurrences[surface].get(name, 0) for surface in sources)
        if total > 1:
            duplicate_surface = (
                ".codex/config.toml" if len(sources) > 1 else sources[0]
            )
            suffix = " across project hook sources" if len(sources) > 1 else ""
            statuses.append(
                RegistrationStatus(
                    "codex",
                    duplicate_surface,
                    "misconfigured",
                    f"{name} has a duplicate Codex registration{suffix}",
                )
            )

    codex_config = codex_documents.get(".codex/config.toml")
    # Graded whenever a kit registration EXISTS, not only when
    # `.codex/config.toml` does. Those were the same condition until #698, and
    # the difference is the whole bug: `codex_documents` holds only surfaces
    # that exist as files, so the adopter who never wrote the file — the
    # population likeliest to have left the switch unset — got no line about it,
    # and a fully verified `hooks.json` rendered as an unqualified green report.
    # The two states an operator most needs told apart, ENABLED and NEVER
    # CONFIGURED, were identical in the output; only explicitly disabled was
    # caught.
    #
    # `occurrence_names` stays in the condition, because it is the half that is
    # right: with no kit registration anywhere there is no hook for the switch
    # to gate, and advising an adopter to enable one would be advice about
    # nothing.
    feature_unset = False
    if occurrence_names and isinstance(codex_config, dict):
        features = codex_config.get("features")
        if "features" in codex_config and not isinstance(features, dict):
            statuses.append(
                RegistrationStatus(
                    "codex",
                    ".codex/config.toml",
                    "misconfigured",
                    "Codex project features must be a table",
                )
            )
        elif not isinstance(features, dict):
            # Parsed, but carries no `features` table at all.
            feature_unset = True
        else:
            feature_keys = [
                key for key in ("hooks", "codex_hooks") if key in features
            ]
            for feature_key in feature_keys:
                feature_value = features[feature_key]
                if type(feature_value) is bool:
                    continue
                statuses.append(
                    RegistrationStatus(
                        "codex",
                        ".codex/config.toml",
                        "misconfigured",
                        f"Codex project feature {feature_key} must be a boolean",
                    )
                )
            aliases_are_boolean = all(
                type(features[key]) is bool for key in feature_keys
            )
            # Canonical precedence is deliberate: `hooks` supplies the effective
            # value when both spellings are present. Type validity is separate; an
            # invalid losing alias still makes the TOML unacceptable.
            effective_feature = (
                features.get("hooks")
                if "hooks" in features
                else features.get("codex_hooks")
            )
            if aliases_are_boolean and effective_feature is False:
                statuses.append(
                    RegistrationStatus(
                        "codex",
                        ".codex/config.toml",
                        "misconfigured",
                        "Codex lifecycle hooks are disabled by the project config",
                    )
                )
            # A `features` table carrying NEITHER spelling says as little about
            # the switch as a missing table does, and reached this function's
            # end silently for the same reason.
            feature_unset = not feature_keys
    elif occurrence_names and not (root / ".codex/config.toml").is_file():
        feature_unset = True
    # The remaining case is a `.codex/config.toml` that EXISTS and is absent
    # from `codex_documents`. It already carries its own `unreadable` line, and
    # adding `unset` beside it would state the switch's value from a document
    # this run never read through.
    #
    # "did not parse" is the common route there and not the only one, which an
    # earlier version of this comment asserted (panel, correctness lens): a
    # document whose `hooks` value is degenerately nested parses fine and then
    # exhausts `_hook_commands`, reaching the same `continue` with a
    # `RecursionError` detail. What the two share is the reason this branch
    # stays silent — the read did not complete — not the stage it stopped at.
    if feature_unset:
        statuses.append(
            RegistrationStatus(
                "codex",
                ".codex/config.toml",
                "unset",
                "[features].hooks",
            )
        )
    return statuses


def _as_version(value: object) -> int | None:
    """Read a schema version from config or manifest; None if it isn't one.

    ``kitconfig`` coerces UNQUOTED integers only — deliberately, because that is
    what PyYAML does — so ``version: "2"`` arrives here as the string ``"2"``
    and the ``cfg_v < man_v`` comparison in `render` raised ``TypeError: '<' not
    supported between instances of 'str' and 'int'`` (issue #61). Quoting a
    scalar is an ordinary thing for a YAML author to do, and a *read-only
    diagnostic* answering it with a traceback tells the adopter the doctor is
    broken rather than their config. Coercing here rather than in ``kitconfig``
    keeps that module's PyYAML parity intact — the divergence would be the bug.

    Dispatched on type rather than run through ``int(str(value))``, because that
    shorter form is looser than "a schema version": ``int()`` accepts Python's
    underscore separators and any Unicode decimal digit, so a QUOTED
    ``version: "1_0"`` would become a confident, silent **10** and ``"２"``
    would become 2 — values no YAML parser produced.

    **Scope, precisely.** This only filters values `kitconfig` handed over as a
    ``str``, i.e. ones the author quoted. An UNQUOTED ``version: 1_0`` is
    resolved to the int 10 by `kitconfig` — and by PyYAML, since YAML 1.1
    genuinely permits underscore separators in integers — so it arrives here as
    a plain ``int`` and is passed through. That is correct: second-guessing a
    value YAML itself resolved is not this function's job. (`kitconfig` does
    diverge from PyYAML on unquoted non-ASCII digits, where PyYAML yields a
    ``str``; that belongs to `kitconfig`'s parity tests, not here.)

    ``bool`` is rejected first and explicitly: it is an ``int`` subclass, so the
    ``isinstance(value, int)`` branch below would otherwise read ``version:
    true`` as schema v1.

    A ``float`` that is integral is accepted (``2.0`` → 2) only because the code
    this replaced handled it and rejecting it would make a plausible YAML
    spelling strictly worse than before the fix. A leading sign is accepted on
    the ``str`` branch so that quoted and unquoted spellings of the same value
    agree — the report tells adopters they are equivalent.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        # A leading sign is part of the number, not of the digits. Sliced with
        # an explicit tuple: `text[:1] in "+-"` is True for the empty string.
        digits = text[1:] if text[:1] in ("+", "-") else text
        # `isascii()` rejects Unicode decimal digits; `isdigit()` rejects the
        # `1_0` underscore form that bare `int()` would silently accept. Both
        # are False for "", so a bare sign or an empty value falls through.
        return int(text) if digits.isascii() and digits.isdigit() else None
    return None


def _hook_dirs(root: Path):
    """Every directory git might read hooks from, honoring ``core.hooksPath``.

    ``$GIT_DIR/hooks`` is not the only answer: ``core.hooksPath`` overrides it,
    and pre-commit plus several monorepo layouts set it. Checking only
    ``.git/hooks`` reports a correctly-installed hook as missing — the same
    mistake ``init.sh`` made when *writing* the shim, so it would have told an
    adopter to re-run an install that had already worked.

    Read via a plain config-file scan rather than shelling out to ``git``, so
    this stays import- and subprocess-free.

    **Known-incomplete, deliberately (issue #61).** What this scan misses:

    - a ``hooksPath`` set anywhere but ``.git/config`` — ``~/.gitconfig``,
      ``$XDG_CONFIG_HOME/git/config``, an ``[includeIf]`` include;
    - git's own value normalization: surrounding quotes, inline ``#``/``;``
      comments, and ``~`` expansion;
    - case. Git config keys are case-insensitive, so ``git config
      core.hookspath X`` writes ``hookspath =`` and the ``startswith`` below
      does not match it;

    and, in the other direction, it matches ``hooksPath`` under *any* section,
    plus any key merely beginning with those letters.

    Asking git instead is the obvious fix and was attempted; a review panel
    found that version answered from an *enclosing* repository when `root` was
    not one, and honored an inherited ``GIT_DIR`` — both silent, both worse than
    these false negatives. Reverted rather than shipped half-right; #61 carries
    the evidence and the shape a correct version needs.

    **Not fixed by that revert, and present here:** ``.git/hooks`` is appended
    unconditionally, so a hook sitting there reports as installed even when
    ``core.hooksPath`` sends git somewhere else and git will never run it. That
    is a false POSITIVE on a quality gate, it predates this file's current
    shape, and it is part of what #61 has to resolve.
    """
    candidates: list[Path] = []
    config = root / ".git" / "config"
    if config.is_file():
        for line in config.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if stripped.startswith("hooksPath"):
                _, _, value = stripped.partition("=")
                value = value.strip()
                if value:
                    path = Path(value)
                    candidates.append(path if path.is_absolute() else root / path)
    candidates.append(root / ".git" / "hooks")
    return [c / "pre-push" for c in candidates]


def _remap(rel: str, engines_dir: str) -> str:
    """Rewrite a kit-layout path onto the adopter's engines directory."""
    engines_dir = engines_dir.rstrip("/") or KIT_ENGINE_PREFIX
    if engines_dir == KIT_ENGINE_PREFIX:
        return rel
    if rel == KIT_ENGINE_PREFIX or rel.startswith(KIT_ENGINE_PREFIX + "/"):
        return engines_dir + rel[len(KIT_ENGINE_PREFIX) :]
    return rel


def generate_manifest(root: Path, kit_version: int) -> dict:
    """Hash every kit-owned file in the kit's own checkout.

    Run in the kit repo at release time. A file listed in ``KIT_OWNED`` but
    absent here is recorded as ``None`` rather than skipped, so a packaging
    mistake shows up as an explicit hole instead of silently narrowing what
    later gets checked.

    ``required_by`` is written only where the derived dependent set is non-empty
    — most kit files are needed by nothing, and an entry per file would be a
    file of empty lists to read past in every manifest diff (only a handful of
    entries have a dependent. Earlier versions of this sentence carried exact
    totals — one guessed, one computed and then stale by four within weeks
    (#457) — so it now carries none; count the manifest itself). A reader must
    therefore treat an ABSENT key as "no known dependents", which is also what
    an older manifest (written before this field existed) yields: it reports
    every missing file as an ordinary `missing`, exactly as it did before.
    Degrading to the previous behaviour is the intended failure mode.
    """
    dependents = derive_dependencies(root)
    files: dict[str, dict] = {}
    for rel, role in KIT_OWNED:
        target = root / rel
        files[rel] = {
            "sha256": sha256_of(target) if target.is_file() else None,
            "role": role,
        }
        if dependents.get(rel):
            files[rel]["required_by"] = dependents[rel]
    # NOTE the absent `kit_commit`. This is the kit's RELEASE manifest — "what
    # the kit ships" — and deliberately not a baseline, which is "what a repo
    # installed". Three reasons it must not carry the field:
    #
    # 1. It cannot be filled here without lying. This manifest is COMMITTED, so
    #    the only sha available at generation is the parent commit's, never the
    #    one that will carry it. A value always one commit stale is worse than
    #    no value, because a reader would take it literally.
    # 2. Filling it would break the CI drift gate. `--generate-manifest` has to
    #    be byte-deterministic for a given tree; a HEAD sha changes on every
    #    commit, so the self-check would fail on every PR and the gate would be
    #    switched off rather than fixed.
    # 3. It keeps a copied release manifest from impersonating a baseline. The
    #    `cp -r` quickstart (#18) puts this file in an adopter verbatim, and
    #    `_baseline_trusted` keys on the field's PRESENCE. Were it present here,
    #    that copy would be trusted as a record of an install it knows nothing
    #    about — and every file installed at an older version would read as a
    #    local edit, which is #51 reproduced by the fix for #51.
    #
    # `--record-install` is the only writer of that field, which is what makes
    # its presence mean "some kit actually recorded an install here".
    return {
        "kit_version": kit_version,
        "files": files,
        "adopter_owned": list(ADOPTER_OWNED),
        # Each non-full profile's paths (#1320). A path in no list here is
        # full-only, so a per-file entry needs no profile field.
        "profiles": {"lite": list(LITE_PROFILE_PATHS)},
    }


def _was_written_by_record_install(candidate: object) -> bool:
    """Whether this JSON is a file `--record-install` wrote.

    ONE signal, and it is exact: `record_install_manifest` always emits the
    ``kit_commit`` key (its value may be null; the key is not optional), and
    `generate_manifest` never does. So the key's presence is a complete answer
    to "did this mode write this file", not a heuristic.

    An earlier version required a SECOND signal — at least one ``required_by``
    entry — to classify a release manifest. That was the same mistake this whole
    engine exists to stop: ``required_by`` is not a property `generate_manifest`
    guarantees, it is an emergent fact about the current Python import graph
    (most kit-owned files have no dependent today). A kit whose graph loses
    its last shared-library edge produces a release manifest with no
    ``required_by``, the guard silently stops recognising it, and
    `--record-install --root <the kit's own checkout>` destroys it again — exit
    0, success message, reproduced by the panel by stripping those keys from
    the real manifest. A guard resting on an incidental property of today's
    codebase is not a guard.

    This is deliberately the SAME signal `_baseline_trusted` reads. One concept
    — "a baseline is a file this mode wrote" — so the two cannot drift apart.
    """
    return isinstance(candidate, dict) and "kit_commit" in candidate


def _git_head(checkout: Path) -> str | None:
    """Resolve a checkout's HEAD commit, or None if that is not answerable.

    Only ever called from `--record-install`, never from the read path, so a
    missing git binary degrades the provenance field to null and cannot break
    the diagnostic itself. `rev-parse HEAD` rather than reading `.git/HEAD` by
    hand: the latter has to special-case packed refs, worktrees (`.git` is a
    file, not a directory) and detached HEAD, and getting any of them wrong
    would stamp a *wrong* sha, which is worse than stamping none.
    """
    try:
        done = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = done.stdout.strip()
    # Verified rather than assumed: `rev-parse` prints its ARGUMENT back on a
    # path that is not a repository ("HEAD\n", exit 128), so an exit check alone
    # is not enough to know a sha came back.
    #
    # Both widths are real HEADs: 40 hex in a SHA-1 repository, 64 in one
    # created with `--object-format=sha256`. Matching only the former refuses a
    # valid checkout and reports it as "not a git checkout" (CodeRabbit, PR
    # #278).
    if done.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
        return None
    return sha


def record_install_manifest(
    root: Path,
    config: dict,
    kit_version: int,
    kit_commit: str | None,
    source_files: dict | None = None,
    kept: frozenset[str] = frozenset(),
    digests: dict[str, str] | None = None,
) -> tuple[dict, list[str]]:
    """Record what is ACTUALLY INSTALLED in an adopter as its drift baseline.

    `digests` maps a kit path to the digest its file WILL have, read in place of
    the file, which need not exist yet: `--upgrade-lite --apply` predicts the
    record of the tree after its takes with it, before it copies anything.

    This is the step that was missing, and its absence is why the three-way
    split below could not be trusted. `/adopt` and `/upgrade` copy kit files in
    and never write this file, so an adopter's `kit-manifest.json` stays at
    whatever it was on the day it first arrived. Measured on a real adopter
    (2026-08-03): its manifest recorded `wrap-up.md` at the kit's 2026-07-15
    version while the file beside it had been installed from a 2026-08-03
    commit — a baseline nineteen days behind the tree it claims to describe.
    Compared against that, an unmodified file reads as a local edit, which is
    the exact false accusation #51 was filed about.

    **Hashes come from the adopter's own files, not from the kit's manifest**,
    and the distinction is the whole point. The baseline answers "what is
    installed here", so that a later mismatch means someone edited it. Copying
    the kit's hashes instead would assert "these files came from kit HEAD",
    which is false for any install that is merely old — and would re-file every
    stale file as an edit, reproducing the bug in a new place.

    `kit_commit` is provenance, recorded separately and allowed to be None: an
    install being retro-recorded genuinely does not know which kit it came
    from. That does not weaken the edit axis (the hashes were just taken from
    the files), only the "am I behind upstream" question, which needs the
    comparison manifest anyway.

    **`source_files` is what keeps this from blessing a file the kit never
    installed**, and the two modes are deliberately different (CodeRabbit, PR
    #278):

    - **Given** (`--from-kit`): the caller is asserting "I just installed these
      from that kit", so a file is recorded only if it MATCHES that kit's
      manifest. `/adopt` copies only where the target does not already exist,
      so an adopter's own pre-existing file at a kit-owned path is retained,
      not copied — and hashing it here would record it as kit-installed. On the
      next upgrade it would then read `STALE`, whose wording is "replace them,
      nothing local is lost", and the operator would be told to overwrite their
      own file. Non-matching paths are returned as the second element and left
      out, so they stay unjudgeable rather than confidently wrong.
    - **Omitted**: retro-recording an existing install, where nothing matches
      current HEAD by construction and the operator is explicitly taking the
      files as found. Every installed adopter-facing file is recorded.
    """
    engines_dir = str(get(config, "paths.engines", KIT_ENGINE_PREFIX))
    profile = profile_of(config)
    files: dict[str, dict] = {}
    unverified: list[str] = []
    not_installed: list[str] = []
    kept_recorded: list[str] = []
    for rel, role in ADOPTER_KIT_OWNED:
        target = root / _installed_path(rel, engines_dir, profile)
        # Keyed by the KIT-layout path even when the file lives somewhere else
        # locally, so this manifest and the kit's are keyed identically and
        # `inspect` can look both up with one key. The remap is applied to the
        # lookup, never to the key.
        predicted = (digests or {}).get(rel)
        if predicted is None and not target.is_file():
            # The declared install set (#286), recorded rather than asked for:
            # this loop already walks every kit-owned path and already knows
            # which ones are absent — it just dropped that fact. Keeping it is
            # what lets a later run tell a deliberate omission from a deletion.
            not_installed.append(rel)
            continue
        digest = predicted if predicted is not None else sha256_of(target)
        if rel in kept:
            # `kept` holds lite skill source paths only: `main` builds it from
            # `--keep`, which it refuses on a full repository or any other path.
            entry = source_files.get(rel) if isinstance(source_files, dict) else None
            if not isinstance(entry, dict) or entry.get("sha256") != digest:
                # A lite skill the operator declared kept (`--keep`, adopt.md L4,
                # for a skill L2 kept): the repository's own, so the kit's binding
                # was not installed, which is what `not_installed` records, and
                # `inspect` reads it `declined` while it stays there (#1365). Only
                # by declaration: a skill that is not the kit's copy looks the
                # same whether the repository kept it or someone edited the kit's,
                # so inferring it let an edit be recorded as the repository's own.
                # `kept` in the record tells it apart from a skill absent at
                # record time, which is in `not_installed` too (#1372).
                not_installed.append(rel)
                kept_recorded.append(rel)
                continue
        if source_files is not None:
            # Same non-dict hazard as the caller's, one level down: a `files`
            # value that is a non-empty list survives `or {}` and raises on
            # `.get`. Anything that is not a matching dict entry means "this did
            # not come from that kit", which is the conservative answer.
            entry = source_files.get(rel) if isinstance(source_files, dict) else None
            if not isinstance(entry, dict) or entry.get("sha256") != digest:
                unverified.append(_installed_path(rel, engines_dir, profile))
                continue
        files[rel] = {"sha256": digest, "role": role}
    recorded = {
        "kit_version": kit_version,
        "kit_commit": kit_commit,
        "files": files,
        "adopter_owned": list(ADOPTER_OWNED),
    }
    # `not_installed` is written ONLY when this record is complete, and an
    # `unverified` path is exactly what makes it incomplete: that path is
    # present but matched no source-kit file, so it is deliberately in neither
    # map. An earlier version wrote the key anyway, reasoning that a present
    # file will never be asked about — true when the record is written, and
    # false the moment someone deletes it. `inspect` would then find it absent,
    # in neither map, and call it `new-upstream`: "the kit added this since your
    # baseline", asserted confidently about the adopter's own deleted file, and
    # exiting 0. (CodeRabbit, PR #322.)
    #
    # Omitting the key degrades that path to plain `missing` — ambiguous, but
    # ambiguous is what a partial record has earned, and the report already
    # names the command that completes it. Same rule as the read side: the key
    # must be PRESENT to claim a scope, so a scope that cannot be claimed
    # honestly is not claimed at all. `--record-install` also exits 1 here and
    # lists the unverified paths on stderr, so this is never silent.
    if not unverified:
        recorded["not_installed"] = not_installed
        if profile == "lite":
            # The lite skills `--keep` recorded as the repository's own, a subset
            # of `not_installed`: only these read `declined` while present.
            recorded["kept"] = kept_recorded
    # Written only for lite, so a full adopter's re-recorded baseline is the
    # same shape as before profiles existed; an absent key reads as `full`.
    # `not_installed` keeps its meaning (every absent kit-owned path, full-only
    # ones included), so upgrade.md's copy loop and older engines need nothing new.
    if profile_of(config) == "lite":
        recorded["profile"] = "lite"
    return recorded, unverified


def _declared_scope(baseline: dict | None, trusted: bool) -> set[str] | None:
    """The paths this repo recorded as deliberately not installed, or None.

    None means "no declared set" and is NOT the same as an empty one: an empty
    set is a full install (every kit-owned path present at record time), while
    None is a baseline that never recorded the axis at all. They must report
    differently — the first can say "intact", the second cannot say anything.

    Requires `trusted`, for the same reason `_drift_state` does: an untrusted
    baseline's contents cannot carry a claim about what happened after it was
    written, and "declined" is exactly such a claim.

    A non-list value degrades to None rather than raising — the same
    degrade-don't-abort rule the `files` handling in `inspect` follows, and for
    the same reason: this is a read-only diagnostic, and a malformed key in one
    axis must not take the whole report down with it.
    """
    if not trusted:
        return None
    declared = (baseline or {}).get("not_installed")
    if not isinstance(declared, list):
        return None
    # The `files` map must be READABLE too, not merely present — the two halves
    # are one record and a scope claim needs both. `inspect` degrades a non-dict
    # `files` to `{}`, so without this check a baseline carrying a valid
    # `not_installed` beside a malformed `files` would classify every absent
    # file that WAS installed as `declined` (silent) or `new-upstream`
    # (informational) instead of `removed` (exit 1) — the malformed half
    # deciding the answer for the sound one. (CodeRabbit, PR #322.)
    if not isinstance((baseline or {}).get("files"), dict):
        return None
    return {item for item in declared if isinstance(item, str)}


def _baseline_trusted(baseline: dict | None) -> bool:
    """Whether a baseline manifest's hashes can carry a local-edit claim.

    The signal is the PRESENCE of `kit_commit`, not its value. Presence means
    the manifest was written by a kit that refreshes the baseline on install
    (`--record-install`), so a file that no longer matches it was changed after
    it was recorded — the only reading under which "locally edited" is a fact
    rather than a guess. A manifest predating this field has no key and is
    distrusted, which degrades the report to the pre-#51 `differs` wording
    instead of making a confident wrong claim.

    Keyed on presence rather than value because a legitimately recorded
    baseline may carry `kit_commit: null` (an existing install recorded
    retroactively knows its hashes but not its origin). Reading the VALUE as
    the signal would throw that case away and, worse, would trust the kit's own
    release manifest for provenance it deliberately leaves null.
    """
    return isinstance(baseline, dict) and "kit_commit" in baseline


def _drift_state(actual: str, expected: str, recorded: str | None) -> tuple[str, str]:
    """Split one hash mismatch into its cause, given a trusted baseline.

    `expected` is the comparison manifest's hash (what the kit ships now);
    `recorded` is the baseline's (what this repo installed). `recorded` is None
    when the baseline has no entry for the file at all — installed after the
    baseline was recorded — which is unjudgeable and says so.

    The four-way table from #51, per file rather than per repo. Using the
    comparison manifest's hash directly (rather than a repo-level "is my commit
    behind") is what makes it exact: a repo one commit behind upstream has
    almost always had ONE file change, and a repo-level `behind` would tar
    every other differing file with it.
    """
    if recorded is None:
        return "differs", f"{actual[:12]} != {expected[:12]}, not in baseline"
    if actual == recorded:
        # Untouched since install, and upstream has moved past it.
        return "stale", f"installed {actual[:12]}, kit ships {expected[:12]}"
    if recorded == expected:
        # Upstream never moved; the local file did.
        return "locally-edited", f"installed {recorded[:12]}, now {actual[:12]}"
    return (
        "stale-and-edited",
        f"installed {recorded[:12]}, now {actual[:12]}, kit ships {expected[:12]}",
    )


AGENT_DEFINITION_RUNTIME = "claude"
LENS_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
CLAUDE_EFFORT_LEVELS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")

class LensDefinitionError(ValueError):
    """Configuration that cannot produce a faithful agent definition."""


# The runtimes `verifier_compute` may name, and the keys a runtime's value in
# either compute map may hold (#1184). `lens_compute` takes any runtime: the lens
# prompt says when one has no kit-known carrier.
COMPUTE_RUNTIMES: tuple[str, ...] = ("claude", "codex")
COMPUTE_KEYS: tuple[str, ...] = ("model", "effort")
# What a verifier_compute value may contain: the prompt renders no free text.
_VERIFIER_COMPUTE_VALUE = re.compile(r"[A-Za-z0-9._-]+")


class ComputeConfigError(ValueError):
    """A `lens_compute` or `verifier_compute` value that cannot be read as compute."""


def compute_config(config: dict, section: str, runtime: str) -> dict:
    """``review.fallback_panel.<section>.<runtime>``, or ``{}`` when unset.

    An absent or null section or runtime value reads as unset. Anything else of
    another shape is refused rather than taken for the cockpit's choice (#1184):
    a ``review`` or ``fallback_panel`` that is not a map, a section or runtime
    value that is not a map (an empty string or list and ``false`` included), a
    ``verifier_compute`` runtime outside ``COMPUTE_RUNTIMES``, and a key outside
    ``COMPUTE_KEYS``. Keys
    match case-sensitively, so a typo such as ``modle`` or ``Effort`` is refused
    rather than ignored. The values themselves are left to the caller, which
    knows what its carrier accepts.
    """
    node, where = config, "config"
    for name in ("review", "fallback_panel", section):
        node = node.get(name)
        where = name if where == "config" else f"{where}.{name}"
        if node is None:
            return {}
        if not isinstance(node, dict):
            raise ComputeConfigError(f"{where} is {node!r}, not a map")
    unknown = sorted(str(key) for key in node if key not in COMPUTE_RUNTIMES)
    if unknown and section == "verifier_compute":
        raise ComputeConfigError(
            f"{where} names {', '.join(unknown)}, which is not a runtime "
            f"({', '.join(COMPUTE_RUNTIMES)})"
        )
    value = node.get(runtime)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ComputeConfigError(f"{where}.{runtime} is {value!r}, not a map")
    unknown = sorted(str(key) for key in value if key not in COMPUTE_KEYS)
    if unknown:
        raise ComputeConfigError(
            f"{where}.{runtime} holds {', '.join(unknown)}; only "
            f"{' and '.join(COMPUTE_KEYS)} are read"
        )
    return value


def verifier_compute(config: dict, runtime: str) -> list[str]:
    """``verifier_compute.<runtime>`` as ``["effort <e>", "model <m>"]``.

    On top of ``compute_config``'s shape checks, a null key reads as unset and a
    value must be one plain word, since the verifier's prompt renders no free
    text. A ``claude.effort`` value is refused, since no carrier applies it: the
    delegation tool takes no effort.
    """
    compute = compute_config(config, "verifier_compute", runtime)
    where = f"review.fallback_panel.verifier_compute.{runtime}"
    if runtime == "claude" and compute.get("effort") is not None:
        raise ComputeConfigError(
            f"{where}.effort is set, and nothing applies it: the delegation tool takes "
            "a model and no effort, so the verifier runs at the cockpit's"
        )
    parts = []
    for key in ("effort", "model"):
        value = compute.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or not _VERIFIER_COMPUTE_VALUE.fullmatch(value):
            raise ComputeConfigError(
                f"{where}.{key} is {value!r}; it must be one word of letters, digits, "
                "'.', '_' or '-'"
            )
        parts.append(f"{key} {value}")
    return parts


def inspect_compute(config: dict) -> list[str]:
    """Each compute map the panel would refuse, as the refusal it would print.

    The doctor reads both sections for every runtime with the engines' own
    rules, so a malformed value shows here rather than only when a prompt is
    rendered (#1184). It is advisory, as the lens definitions are. A lens
    value's own rules are checked where it is rendered, in the lens definitions.
    """
    problems = []
    for runtime in COMPUTE_RUNTIMES:
        for section in ("lens_compute", "verifier_compute"):
            try:
                if section == "verifier_compute":
                    verifier_compute(config, runtime)
                else:
                    compute_config(config, section, runtime)
            except ComputeConfigError as exc:
                if str(exc) not in problems:
                    problems.append(str(exc))
    return problems


def inspect_lens_boundary(config: dict, platform: str = sys.platform) -> str | None:
    """Why a configured Claude panel has no credential-free boundary, or None.

    A rendered lens definition grants Bash only, and `fallback-review-panel.md`
    (*Credential-free reviewer execution*) counts a lens only when it runs inside
    a boundary: the trusted host sandbox or an adopter's worker launcher. An
    adopter with neither still gets definitions on regeneration, and every lens
    then stops before its first command, so an upgrade turned a working panel
    into an unavailable one with nothing saying so (#1534). This names that
    before the definitions are regenerated.

    It accepts an absolute `worker_launcher.claude`, or an empty one with a
    `host_sandbox` on macOS whose `claude_version` is set, whose `read_paths` and
    `command_dirs` are absolute and resolvable (each command directory under a
    read path), whose
    `control_root` is an absolute `scratch.roots` entry using only the `{uid}`
    and `{repo_slug}` placeholders, and whose `max_control_path_bytes` is a
    positive integer. Those are a subset of what `panel_prompt.py --launch`
    refuses, chosen because each is a fact about the configuration; a doctor
    that only checked the keys were present stayed silent for common mistakes
    (the #1562 lens review). The launch's other refusals stay with the launch
    and are deliberately not mirrored here, since a copy of inline guards drifts.
    This list of them is partial: the `--trusted-source` attestation the
    host_sandbox route needs; a configured launcher's existence, executable bit
    and place outside the candidate checkout and review round; the control path's
    length; tool paths containing the home directory or the checkouts; the
    running client against the pin; the Claude executable; `ANTHROPIC_API_KEY`;
    where the round is placed, including outside the macOS user temporary
    directory; and `sweep_scratch._round_root`'s validation of the control root
    (an unnormalised `control_root` such as `/a//b`, a system temp directory, a
    path inside a registered worktree). So a None here says these checks pass, not
    that a launch will. Advisory, as the lens definitions are.

    When `review.fallback_panel.subscription_route.operator_logins` names logins,
    the message says the panel stays available for those logins' own pull
    requests on the operator subscription route, which needs no boundary
    (#1534). It still reports the missing boundary, which every other pull
    request needs.
    """
    roster = get(config, "review.fallback_panel.lenses", [])
    if not isinstance(roster, list) or not roster:
        return None
    launcher = get(config, "review.fallback_panel.worker_launcher.claude", None)
    sandbox = get(config, "review.fallback_panel.host_sandbox", None)
    if isinstance(launcher, str) and launcher:
        if Path(launcher).is_absolute():
            return None
        why = f"worker_launcher.claude is {launcher!r}, not an absolute path"
    elif launcher not in ("", None):
        why = f"worker_launcher.claude is a {type(launcher).__name__}, not a path string"
    elif launcher is None and sandbox is None:
        why = "neither worker_launcher.claude nor host_sandbox is configured"
    elif launcher is None:
        why = ("worker_launcher.claude is unset; the host_sandbox route needs it "
               "configured as an empty string")
    else:
        why = _host_sandbox_problem(config, sandbox, platform)
        if why is None:
            return None
    logins = subscription_route_logins(config)
    if logins:
        return (
            f"review.fallback_panel: {why}, so no credential-free boundary is "
            "configured. Lens definitions grant Bash only, and each lens stops before "
            "its first command inside a boundary: the fallback panel is unavailable "
            "until a boundary is set (host_sandbox on macOS, or an absolute "
            "worker_launcher.claude), except for pull requests authored by "
            f"{', '.join(logins)}, which may use the "
            "operator subscription route. See fallback-review-panel.md, "
            "*Credential-free reviewer execution* and *Operator subscription route*"
        )
    return (
        f"review.fallback_panel: {why}, so no credential-free boundary is "
        "configured. Lens definitions grant Bash only, and each lens stops before its "
        "first command: the fallback panel is unavailable until a boundary is set "
        "(host_sandbox on macOS, or an absolute worker_launcher.claude). See "
        "fallback-review-panel.md, *Credential-free reviewer execution*"
    )


def subscription_route_logins(config: dict) -> list[str]:
    """The operator subscription route's logins, or [] when it is off or malformed."""
    logins = get(config, "review.fallback_panel.subscription_route.operator_logins", None)
    if (isinstance(logins, list) and logins
            and all(isinstance(login, str) and login.strip() for login in logins)):
        return [login.strip() for login in logins]
    return []


def _host_sandbox_problem(config: dict, sandbox: object, platform: str) -> str | None:
    """The first host_sandbox setting `panel_prompt.launch_host_claude` refuses."""
    if not isinstance(sandbox, dict):
        return "worker_launcher.claude is empty and host_sandbox is not configured"
    if platform != "darwin":
        return f"host_sandbox needs macOS, and this host is {platform!r}"
    version = sandbox.get("claude_version")
    if not isinstance(version, str) or not version.strip():
        return "host_sandbox.claude_version is not set"
    read_paths = sandbox.get("read_paths")
    if (not isinstance(read_paths, list) or not read_paths
            or any(not isinstance(p, str) or not Path(p).is_absolute() for p in read_paths)):
        return f"host_sandbox.read_paths is {read_paths!r}, not a list of absolute paths"
    command_dirs = sandbox.get("command_dirs")
    if (not isinstance(command_dirs, list) or not command_dirs
            or any(not isinstance(p, str) or not Path(p).is_absolute() for p in command_dirs)):
        return f"host_sandbox.command_dirs is {command_dirs!r}, not a list of absolute paths"
    resolved: dict[str, list[Path]] = {"read_paths": [], "command_dirs": []}
    for key, values in (("read_paths", read_paths), ("command_dirs", command_dirs)):
        for value in values:
            try:
                resolved[key].append(Path(value).resolve())
            except (OSError, RuntimeError, ValueError) as exc:  # e.g. an embedded NUL
                return f"host_sandbox.{key} entry {value!r} cannot be resolved ({exc})"
    for directory, path in zip(command_dirs, resolved["command_dirs"], strict=True):
        if not any(path.is_relative_to(tool) for tool in resolved["read_paths"]):
            return f"host_sandbox.command_dirs entry {directory!r} is not under read_paths"
    control_root = sandbox.get("control_root")
    roots = get(config, "scratch.roots", [])
    if (not isinstance(control_root, str) or not isinstance(roots, list)
            or control_root not in roots):
        return f"host_sandbox.control_root {control_root!r} is not a scratch.roots entry"
    try:
        fields = list(string.Formatter().parse(control_root))
    except ValueError:
        return f"host_sandbox.control_root {control_root!r} has a malformed placeholder"
    if any(name is not None and (name not in ("uid", "repo_slug") or spec or conversion)
           for _literal, name, spec, conversion in fields):
        return (f"host_sandbox.control_root {control_root!r} uses a placeholder other "
                "than {uid} and {repo_slug}")
    if not control_root.startswith("/"):
        return f"host_sandbox.control_root {control_root!r} is not an absolute path"
    limit = sandbox.get("max_control_path_bytes")
    if type(limit) is not int or limit <= 0:
        return f"host_sandbox.max_control_path_bytes is {limit!r}, not a positive integer"
    return None


def _lens_compute_value(compute: dict, key: str, runtime: str) -> str | None:
    if key not in compute:
        return None
    value = compute.get(key)
    if not isinstance(value, str) or not value.strip() or not any(
        char.isalnum() for char in value
    ):
        raise LensDefinitionError(
            f"review.fallback_panel.lens_compute.{runtime}.{key} is {value!r}, which is "
            "not a usable value; omit the key to inherit, or set a real one"
        )
    return value.strip()


def render_agent_definition(config: dict, lens: str, runtime: str) -> str:
    """Render one configured Claude lens definition without filesystem access."""
    if runtime != AGENT_DEFINITION_RUNTIME:
        raise LensDefinitionError(
            f"--agent-definition renders a {AGENT_DEFINITION_RUNTIME!r} agent definition; "
            f"runtime {runtime!r} carries lens compute on its launch argv, not in a "
            "definition file (see the doctrine's compute section)"
        )

    lenses = get(config, "review.fallback_panel.lenses", [])
    if not isinstance(lenses, list) or any(not isinstance(entry, dict) for entry in lenses):
        raise LensDefinitionError(
            "review.fallback_panel.lenses is not a list of maps, so no definition "
            "can be rendered"
        )
    roster = {
        entry["name"]: entry.get("focus", "")
        for entry in lenses
        if isinstance(entry.get("name"), str)
    }
    if lens not in roster:
        raise LensDefinitionError(
            f"lens {lens!r} is not in review.fallback_panel.lenses "
            f"({', '.join(sorted(roster)) or 'roster is empty'}). The doctrine requires "
            "lenses be drawn from the configured roster, not minted for the occasion."
        )
    if not LENS_NAME.match(lens):
        raise LensDefinitionError(
            f"lens name {lens!r} cannot be an agent definition: it becomes the file name, "
            "the frontmatter `name:`, and the subagent type, so it must match "
            f"{LENS_NAME.pattern}"
        )

    engines = get(config, "paths.engines", "scripts") or "scripts"
    try:
        compute = compute_config(config, "lens_compute", runtime)
    except ComputeConfigError as exc:
        raise LensDefinitionError(str(exc)) from exc
    model = _lens_compute_value(compute, "model", runtime)
    effort = _lens_compute_value(compute, "effort", runtime)
    if effort is not None and effort not in CLAUDE_EFFORT_LEVELS:
        raise LensDefinitionError(
            f"review.fallback_panel.lens_compute.{runtime}.effort is {effort!r}; Claude Code "
            f"accepts {', '.join(CLAUDE_EFFORT_LEVELS)} and would run this lens at the "
            "cockpit's effort while logging the rejection only under --debug"
        )

    description = json.dumps(
        f"Fallback review panel lens {lens}: {roster[lens]}. Launch it only with a prompt "
        f"assembled by {engines}/panel_prompt.py; it is not a general-purpose agent.",
        ensure_ascii=False,
    )
    # An explicit allowlist prevents inheritance of the cockpit's MCP, agent and
    # file tools. The command tool runs inside the caller's isolated reviewer.
    front = ["---", f"name: {lens}", f"description: {description}", "tools: Bash"]
    if model is not None:
        front.append(f"model: {json.dumps(model, ensure_ascii=False)}")
    if effort is not None:
        front.append(f"effort: {effort}")
    front.append("---")
    pinned = (
        "The frontmatter is what makes the configured compute mechanical: Claude Code\n"
        "applies its `model` and `effort` when the cockpit launches the agent named\n"
        f"`{lens}`. It lists this file at session start; a file written mid-session was\n"
        "not launchable in the turn it was written and appeared in the roster later, so\n"
        "count on it from the next session and treat an earlier listing as a bonus."
        if model is not None or effort is not None
        else "No `model` or `effort` is pinned here because\n"
        f"`review.fallback_panel.lens_compute.{runtime}` carries neither; the lens\n"
        "inherits the cockpit session's compute."
    )
    body = f"""
Generated from `config/dev-model.yaml` (`review.fallback_panel.lenses` and
`review.fallback_panel.lens_compute.{runtime}`) by
`{engines}/panel_prompt.py --lens {lens} --agent-definition`. Regenerate it after
changing either key; do not edit it by hand.

{pinned}

You are the **{lens}** lens of the fallback review panel
(`docs/agentic-dev-kit/fallback-review-panel.md`). You did NOT write the change under
review. Your launch prompt carries the contract, the revision, the diff, and your
focus; follow it exactly, and report what you reviewed before any finding.
Use Bash only in the strict host sandbox or credential-free worker established by the cockpit,
or, when your launch prompt says you run on the operator subscription route, under that route's rules.
Otherwise, if the cockpit has not established that boundary, stop before the first command.
"""
    return "\n".join(front) + "\n" + body


def inspect_lens_definitions(
    root: Path, config: dict, engines_dir: str
) -> list[LensDefinitionStatus]:
    """Compare configured Claude agent definitions with current doctor output.

    The already-running doctor supplies the canonical expected bytes and never
    imports or executes a renderer from ``root``. Installed engine drift remains
    a separate axis in the file report: this check answers whether the
    adopter-owned definition matches the current doctor and config, not whether
    every installed regeneration engine is current.

    Every non-current state is advisory. ``init.sh`` seeds these files only when
    absent and never owns them afterwards, and the kit supports an adopter that
    has not wired one runtime. A warning makes the parity gap visible without
    turning that supported choice into a permanently failing doctor gate.
    """
    raw_roster = get(config, "review.fallback_panel.lenses", [])
    if raw_roster in (None, []):
        return []
    config_surface = "review.fallback_panel.lenses"
    if not isinstance(raw_roster, list):
        return [
            LensDefinitionStatus(
                "claude",
                "",
                config_surface,
                "unverifiable",
                "configured roster is not a list, so no definition can be rendered",
            )
        ]

    names: list[str] = []
    for entry in raw_roster:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            return [
                LensDefinitionStatus(
                    "claude",
                    "",
                    config_surface,
                    "unverifiable",
                    "a roster entry has no string name, so the generator cannot render it",
                )
            ]
        name = entry["name"]
        if name not in names:
            names.append(name)

    statuses: list[LensDefinitionStatus] = []
    for name in names:
        try:
            expected = render_agent_definition(config, name, "claude").encode("utf-8")
        except LensDefinitionError as exc:
            statuses.append(
                LensDefinitionStatus(
                    "claude",
                    name,
                    config_surface,
                    "unverifiable",
                    str(exc),
                )
            )
            continue

        # Successful rendering validates the name as a filename slug before it
        # emits bytes, so only then is it safe to construct the adopter path.
        rel = f".claude/agents/{name}.md"
        target = root / rel
        if not target.is_file():
            detail = (
                "not a regular file"
                if target.exists() or target.is_symlink()
                else "not present"
            )
            statuses.append(LensDefinitionStatus("claude", name, rel, "missing", detail))
            continue
        try:
            actual = target.read_bytes()
        except OSError as exc:
            statuses.append(
                LensDefinitionStatus("claude", name, rel, "unreadable", str(exc))
            )
            continue
        state = "current" if actual == expected else "stale"
        detail = (
            "matches the running doctor's expected output"
            if state == "current"
            else "differs from the running doctor's expected output"
        )
        statuses.append(LensDefinitionStatus("claude", name, rel, state, detail))
    return statuses


def _codex_model_version(slug: str) -> tuple[str, tuple[int, ...]] | None:
    """Compare numeric GPT releases only within an identical suffix family.

    This is a naming heuristic, not release metadata: aliases, dated snapshots
    and unfamiliar names remain unranked. Cache order and cross-family model
    rankings cannot establish that a pin is stale.
    """
    match = re.fullmatch(r"gpt-([0-9]+(?:\.[0-9]+)*)(-[a-z]+(?:-[a-z]+)*)?", slug)
    if match is None:
        return None
    try:
        version = tuple(int(part) for part in match[1].split("."))
    except ValueError:
        return None
    while len(version) > 1 and version[-1] == 0:
        version = version[:-1]
    return match[2] or "", version


def inspect_codex_models(config: dict) -> dict:
    """Report cache observations without changing configuration or exit status.

    The cache belongs to the invoking client's CODEX_HOME, even when --root
    names another repository. It is a snapshot, not proof of live availability.
    Malformed rows invalidate the observation rather than inventing missing pins.
    """
    cache = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "models_cache.json"
    result = {"cache_path": str(cache), "state": "skipped", "detail": "", "pins": []}
    keys = [
        "review.fallback_panel.lens_compute.codex.model",
        "review.fallback_panel.verifier_compute.codex.model",
    ]
    pins = [(key, get(config, key, None)) for key in keys]
    pins = [(key, model) for key, model in pins if isinstance(model, str) and model.strip()]
    if not pins:
        result["detail"] = "no explicit Codex reviewer model pins; inherited models are not checked"
        return result
    try:
        document = json.loads(cache.read_text(encoding="utf-8"))
        models = document.get("models") if isinstance(document, dict) else None
        if not isinstance(models, list) or not all(
            isinstance(row, dict) and isinstance(row.get("slug"), str) and row["slug"].strip()
            for row in models
        ):
            raise ValueError("expected a models array of objects with nonempty slug strings")
    except FileNotFoundError:
        result["detail"] = "model cache absent; run Codex with this client home, then rerun kit_doctor"
        return result
    except (OSError, ValueError, RecursionError) as exc:
        result.update(state="unavailable", detail=f"cannot read model cache: {exc}")
        return result
    slugs = {row["slug"] for row in models}
    result.update(
        state="checked",
        detail="local cache snapshot only; refresh through Codex and confirm client/account access before changing a pin",
    )
    for key, model in pins:
        version = _codex_model_version(model)
        newer = sorted(
            slug for slug in slugs
            if version is not None
            and (candidate := _codex_model_version(slug)) is not None
            and candidate[0] == version[0] and candidate[1] > version[1]
        )
        result["pins"].append({
            "key": key, "model": model, "missing": model not in slugs,
            "newer_models": newer, "version_comparable": version is not None,
        })
    return result


def inspect(
    root: Path,
    manifest: dict,
    config: dict,
    baseline: dict | None = None,
    *,
    baseline_is_comparison: bool = False,
    include_repo_only: bool = False,
) -> Report:
    # Default to adopter behaviour. The kit's self-check opts in explicitly;
    # inferring from `root` would make identical bytes mean different things
    # depending on where a caller happened to inspect them.
    inspected = (
        KIT_OWNED
        if include_repo_only
        else ADOPTER_KIT_OWNED
    )
    engines_dir = str(get(config, "paths.engines", KIT_ENGINE_PREFIX))
    profile = profile_of(config)
    manifest_files = manifest.get("files") or {}
    trusted = _baseline_trusted(baseline)
    # `isinstance`, not `or {}`: a non-empty list or string is truthy, so `or`
    # passes it straight through to `.get` below and raises AttributeError,
    # aborting the whole read-only diagnostic. That is the same
    # degrade-don't-abort violation the `kit_commit` normalization exists to
    # prevent, reached through the same trust gate — and the minimal hand-edit
    # that turns trust ON (`"kit_commit": null`) is what makes this path
    # reachable at all (panel, adversarial lens).
    raw_baseline_files = (baseline or {}).get("files") if trusted else None
    baseline_files = raw_baseline_files if isinstance(raw_baseline_files, dict) else {}
    declared_scope = _declared_scope(baseline, trusted)
    # The lite skills the baseline records as kept with `--keep` (#1372). Only
    # with a declared set, and only those in it: a malformed `kept` decides nothing.
    raw_kept = (baseline or {}).get("kept") if declared_scope is not None else None
    kept_scope = (
        {item for item in raw_kept if isinstance(item, str) and item in declared_scope}
        if isinstance(raw_kept, list)
        else set()
    )

    # Presence of every file in this inspection scope, resolved before the
    # status loop: whether a missing file is a broken install or a sized-down
    # one is a question about its dependents, and those can sit anywhere in
    # KIT_OWNED order.
    present = {
        rel: (root / _installed_path(rel, engines_dir, profile)).is_file() for rel, _ in inspected
    }

    _edge_holds: dict[str, bool] = {}

    def dependent_runs_the_derived_imports(dep: str) -> bool:
        """Whether `dep`'s installed copy is the one `required_by` describes.

        `required_by` is derived at ``--generate-manifest`` time from the KIT's
        import graph, so every edge is a statement about the version the kit
        ships — not about whichever version an adopter installed. Presence alone
        cannot carry that statement across a version gap: the dependent is
        equally present at the sha before the import was added, and reading the
        edge as if it were current turns a dependency the kit gained AFTER an
        adopter's baseline into `missing-required` on a healthy sized-down tree
        (#661). One reproduction printed "this install is broken, not sized
        down" over `lib/runtime_adapters.py` in a repo whose installed
        `kit_doctor.py` predates the import entirely.

        A byte match against the comparison manifest is what closes that gap: it
        does not resemble the version whose imports were scanned, it IS that
        version, so the edge transfers exactly. Anything else — an older sha, a
        local edit, a manifest with no hash to compare — leaves the installed
        dependent's imports unknown, and unknown resolves to NO edge. That is
        the asymmetry `derive_dependencies` already states and decided the
        shell-scan question by: a dropped edge degrades the file to the ordinary
        absent-file split (`new-upstream` carries the refresh remedy that
        actually applies), while a false one tells a working adopter their
        install is broken and to go install something nothing needs.

        Dropping the edge never buys silence, either. Every case that reaches
        the unknown branch is a dependent that is present and NOT byte-identical
        to the manifest, which the same run reports as `differs` / `stale` /
        `locally-edited` / `unknown-version` — all of them exit 1. The report
        stops naming a remedy it cannot justify; it does not go green.

        THE LIMIT, stated rather than engineered around: a dependent installed
        at the kit's version and then hand-EDITED fails the byte check like any
        other, so a library it still imports loses its `missing-required` line
        and reads as `declined` or `new-upstream`. The baseline could sharpen
        that — a recorded install sha equal to the manifest's would say the
        adopter did take the version carrying the import — and it is
        deliberately not consulted. The case needs an adopter who edited a
        kit-owned engine AND lacks a library that engine imports; the same run
        already reports that engine `locally-edited` and exits 1, telling them
        to move the edit into config and take the kit's copy, after which the
        next run names the requirement. Machinery for a LOW with no reachable
        consequence is the trade this file declines elsewhere too.
        """
        if dep not in _edge_holds:
            recorded = manifest_files.get(dep)
            shipped = recorded.get("sha256") if isinstance(recorded, dict) else None
            installed = root / _remap(dep, engines_dir)
            _edge_holds[dep] = (
                isinstance(shipped, str) and installed.is_file() and sha256_of(installed) == shipped
            )
        return _edge_holds[dep]

    statuses: list[FileStatus] = []
    for rel, role in inspected:
        local_rel = _installed_path(rel, engines_dir, profile)
        target = root / local_rel
        entry = manifest_files.get(rel) or {}
        expected = entry.get("sha256")
        if not target.is_file():
            # Filtered to INSTALLED dependents, and then to those installed at
            # the version the edge was derived from. A repo that installed no
            # engine is a supported sized-down adoption and must not be told its
            # missing library breaks it — the same distinction `_ENGINE_NAMES`
            # exists to keep the engines probe from getting wrong (#59); a repo
            # whose engine sits at an OLDER sha than the one whose imports were
            # scanned is the same claim made across a version gap, which is what
            # `dependent_runs_the_derived_imports` is for (#661).
            needed_by = [
                dep
                for dep in (entry.get("required_by") or [])
                if present.get(dep) and dependent_runs_the_derived_imports(dep)
            ]
            if needed_by:
                # FIRST, ahead of the declared set: an engine that is installed
                # needs this file, so the install is broken whatever the record
                # says about intent. A path recorded as declined AND required by
                # something installed is a contradiction, and the safe reading
                # of a contradiction is the loud one.
                names = ", ".join(PurePosixPath(dep).name for dep in needed_by)
                statuses.append(
                    FileStatus(local_rel, role, "missing-required", f"needed by {names}")
                )
            elif not in_profile(role, profile) and rel not in baseline_files:
                # Ahead of every declared-set state: nobody declined a file
                # outside the profile, and no upgrade should offer it. One the
                # baseline records as installed falls through to `removed`.
                statuses.append(
                    FileStatus(
                        local_rel, role, "outside-profile", f"not part of the {profile} profile"
                    )
                )
            elif declared_scope is None:
                # No declared set — the pre-#286 answer, unchanged and
                # deliberately not improved by inference. `render` says why and
                # names the command that fixes it.
                statuses.append(FileStatus(local_rel, role, "missing"))
            elif rel in baseline_files:
                # Recorded as INSTALLED and now absent. Checked before the
                # declared set so a malformed baseline listing a path in both
                # resolves to the finding rather than to silence.
                statuses.append(
                    FileStatus(local_rel, role, "removed", "recorded as installed in this baseline")
                )
            elif rel in declared_scope:
                # A lite skill in the declared set may have been the repository's
                # own, present at record time and deleted since (#1365).
                detail = (
                    "the kit's skill was not installed when the baseline was recorded"
                    if profile == "lite" and rel in LITE_ADAPTER_INSTALL_PATHS
                    else "absent when the baseline was recorded"
                )
                statuses.append(FileStatus(local_rel, role, "declined", detail))
            else:
                # In neither map: the baseline predates the file's existence in
                # the kit. Not an omission the adopter chose — one they were
                # never offered.
                statuses.append(
                    FileStatus(
                        local_rel, role, "new-upstream", "added to the kit since this baseline"
                    )
                )
            continue
        if (
            profile == "lite"
            and rel in LITE_ADAPTER_INSTALL_PATHS
            and rel in kept_scope
            and rel not in baseline_files
            and (expected is None or sha256_of(target) != expected)
        ):
            # A lite skill the baseline records as kept with `--keep`, present and
            # not the kit's: the repository's own, kept by adopt.md L1's
            # collision rule (#1365). One that was merely absent at record time
            # and has appeared since is not in `kept`, and falls through to drift.
            # Ahead of `unknown-version` too, since the bare invocation's
            # comparison is the baseline, which has no entry for it. A kit skill
            # recorded as installed never lands here: edited, it is drift below.
            statuses.append(
                FileStatus(
                    local_rel, role, "declined",
                    "the repository's own skill, kept at install; the kit's was not installed",
                )
            )
            continue
        if expected is None:
            statuses.append(FileStatus(local_rel, role, "unknown-version", "no manifest entry"))
            continue
        actual = sha256_of(target)
        if actual == expected:
            # Defined against the COMPARISON manifest alone, deliberately: a
            # file matching what the kit ships needs no action whatever the
            # baseline says. This also absorbs the hand-updated case (edited,
            # but edited into agreement with upstream) as `unchanged`, which is
            # the correct instruction even though the baseline is out of date.
            statuses.append(FileStatus(local_rel, role, "unchanged"))
        elif trusted:
            # Same reason as `baseline_files` above: a per-file entry that is
            # not a dict must degrade to "no baseline entry for this file"
            # (which `_drift_state` handles) rather than crash the report.
            recorded_entry = baseline_files.get(rel)
            state, detail = _drift_state(
                actual,
                expected,
                recorded_entry.get("sha256") if isinstance(recorded_entry, dict) else None,
            )
            statuses.append(FileStatus(local_rel, role, state, detail))
        else:
            statuses.append(
                FileStatus(local_rel, role, "differs", f"{actual[:12]} != {expected[:12]}")
            )

    # A configured engines dir that holds no engine is the silent failure that
    # made one surveyed repo's workflows resolve `<engine-dir>/…` to nothing.
    # ANY kit engine counts (see `_ENGINE_NAMES`): a sized-down adoption is a
    # supported state, so the probe must answer "is this the engines dir?" and
    # not "did you install the three I happen to name?".
    engines_probe = any((root / engines_dir / name).is_file() for name in _ENGINE_NAMES)

    hook_target = root / engines_dir / "hooks" / "pre-push"
    hooks_installed = hook_target.is_file() and any(
        candidate.is_file() for candidate in _hook_dirs(root)
    )
    # #381: the narrative check was never taught about `not_installed`, so an
    # adopter who deliberately declined the kit's `pre-push` was told to install
    # it on every run — three lines below the same report calling the adoption
    # intact with N files declined. That is #286's failure surviving in a second
    # code path, and its cost is not cosmetic: the decline can be permanent (the
    # kit's hook is all-or-nothing, #46), so the warning can never be cleared,
    # and a permanent warning is how the next real one gets skimmed past.
    #
    # Evidence order, not declaration order: an installed hook reports installed
    # even if the baseline declares otherwise, because the file on disk is the
    # stronger fact and a stale declaration must not hide a working install.
    if hooks_installed:
        hooks_state = "installed"
    elif profile == "lite":
        hooks_state = "outside-profile"
    elif declared_scope is not None and PRE_PUSH_REL in declared_scope:
        hooks_state = "declined"
    else:
        hooks_state = "not-installed"

    narrative: dict[str, bool] = {}
    narrative_missing: list[str] = []
    targets = [get(config, key, None) for key in ("paths.handoff", "paths.friction_log")]
    # The two root entry points are seeded by the same `seed_doc` and gated by the
    # same predicate, so they belong to the same check — and `/upgrade` Step 1 now
    # says so in as many words. Omitting them left the failure this PR exists to
    # fix INVISIBLE to the tool whose job is finding it: a `cp -r` adopter whose
    # `./init.sh` never completed keeps the kit's own contract in both files, and
    # the doctor reported a clean bill of health (panel round 6, adversarial).
    #
    # Literal names, matching init.sh: unlike the narrative docs these are not
    # configurable — Claude Code reads `CLAUDE.md` at the repo root and nowhere
    # else, so there is no path key to resolve.
    targets += ["AGENTS.md", "CLAUDE.md"]
    for rel in targets:
        if not rel:
            continue
        doc = root / str(rel)
        # "Rendered" = present and no longer carrying the shipped marker ON LINE 1.
        # This mirrors init.sh's seed guard, which reads only the first line:
        # matching anywhere made the two disagree about the same file — a doc that
        # merely quotes the marker in prose was reported "still an unrendered
        # template — run ./init.sh" while init.sh correctly left it alone, making
        # the prescribed remedy a no-op (panel round 2).
        #
        # read_BYTES, not read_text: read_text() applies universal-newline
        # translation, so a lone CR ends its "first line" while `head -n 1` ends
        # only at LF. Round 2's fix used read_text and so swapped one divergence
        # for another — on a CR-delimited file the doctor said "in use" while
        # init.sh seeded over it (panel round 3). Splitting the raw decode on "\n"
        # is what head -n 1 actually does.
        #
        # TWO shapes where `doc.is_file()` alone said the wrong thing, both
        # reported by the review bot and both the divergence class above:
        #
        #   - a target that EXISTS but is not a regular file (a directory named
        #     AGENTS.md, a dangling symlink) is not a file, so it reported as
        #     "run ./init.sh" — which init.sh then refuses, leaving it
        #     "already in use — left untouched". Wrong advice, and the same
        #     no-op remedy round 2 removed. init.sh leaves such a target alone,
        #     so this reports it alone too.
        #   - an unreadable regular file raised OSError out of read_bytes and
        #     aborted the WHOLE report, while init.sh's guard fails safe. A
        #     diagnostic that dies on one unreadable file tells you nothing
        #     about the other thirty-two.
        #
        # Both now resolve the way init.sh resolves them: left alone. Neither
        # is *good* reporting — a directory named AGENTS.md is broken and this
        # says "in use" — but agreeing with init.sh is the property being
        # protected, and a third state is a Report shape change with JSON
        # consumers behind it. Filed rather than smuggled into a fix round.
        #
        # Superseded note, kept for the reader who finds the old wording
        # elsewhere: this divergence was previously recorded here as known,
        # unfiled, and deliberately unfixed — note
        # that pr_watch and pr_followup_hook both treat an unreadable config as
        # "must never raise", so this check is the outlier.
        if doc.exists() or doc.is_symlink():
            if not doc.is_file():
                narrative[str(rel)] = True  # not a regular file — init.sh leaves it
                continue
            try:
                first_line = doc.read_bytes().decode("utf-8", "replace").split("\n", 1)[0]
            except OSError:
                narrative[str(rel)] = True  # unreadable — init.sh's guard fails safe
                continue
            narrative[str(rel)] = not _still_a_skeleton(first_line)
        else:
            narrative[str(rel)] = False  # missing — init.sh WILL seed it
            narrative_missing.append(str(rel))

    raw_version = get(config, "kit.version", None)
    raw_manifest_version = manifest.get("kit_version")
    # A trusted baseline with no `profile` key was recorded as full. Trust is
    # the presence of `kit_commit`, which a release manifest never carries, so a
    # release manifest standing in for a baseline is never compared. The bare
    # invocation, where the baseline is also the comparison, still is: there the
    # baseline is the repository's own record (panel, adversarial lens).
    recorded_profile = (baseline or {}).get("profile", "full")
    profile_mismatch = (
        str(recorded_profile) if trusted and recorded_profile != profile else None
    )
    return Report(
        kit_version_config=_as_version(raw_version),
        kit_version_manifest=_as_version(raw_manifest_version),
        kit_version_config_raw=raw_version,
        kit_version_manifest_raw=raw_manifest_version,
        engines_dir=engines_dir,
        engines_dir_ok=engines_probe,
        hooks_installed=hooks_installed,
        hooks_state=hooks_state,
        profile=profile,
        baseline_profile_mismatch=profile_mismatch,
        inspection_root=root,
        registrations=inspect_registrations(root, engines_dir),
        lens_definitions=inspect_lens_definitions(root, config, engines_dir),
        codex_models=inspect_codex_models(config),
        compute_problems=inspect_compute(config),
        lens_boundary_problem=inspect_lens_boundary(config),
        subscription_route_logins=subscription_route_logins(config),
        narrative_rendered=narrative,
        narrative_missing=tuple(narrative_missing),
        baseline_trusted=trusted,
        # A lite baseline (recorded as lite: a full one moved to lite gets the
        # profile line instead) whose `kept` is missing or not a list, and only
        # the skills that read as drift for it: present, recorded as not
        # installed, and not the kit's copy, the condition the kept branch uses.
        lite_kept_unrecorded=tuple(
            local
            for rel, local in LITE_ADAPTER_INSTALL_PATHS.items()
            if profile == "lite"
            and declared_scope is not None
            and (baseline or {}).get("profile") == "lite"
            and not isinstance((baseline or {}).get("kept"), list)
            and rel in declared_scope
            and rel not in baseline_files
            and (root / local).is_file()
            and (
                (expected := (manifest_files.get(rel) or {}).get("sha256")) is None
                or sha256_of(root / local) != expected
            )
        ),
        declared_scope_known=declared_scope is not None,
        # Passed in rather than inferred from paths: `main` knows it from the
        # resolved PATHS, which this function does not see.
        #
        # But it is VERIFIED here rather than believed, because a caller that
        # gets it wrong produces a self-contradicting report: the summary says
        # "no upstream was consulted" while a file below it says "changed
        # upstream". A caller asserting self-comparison is asserting the two
        # documents are the same one, so that is exactly what is checked —
        # cheap, and it makes the invariant hold by construction instead of by
        # assumption (panel, adversarial lens).
        #
        # `and trusted` because an UNtrusted baseline was never consulted for a
        # cause at all, so "compared against itself" describes nothing that
        # happened.
        #
        # KNOWN GAP, deliberately documented rather than closed: `main` derives
        # its half with `Path.resolve()`, which follows symlinks but cannot see
        # HARD links — two hard links to one inode resolve to two different
        # paths, so that case reports as an ordinary independent baseline. The
        # content is identical either way, so no file is ever misattributed;
        # only the caveat goes missing. No `/adopt` or `/upgrade` step
        # constructs hard-linked manifests. Detecting it needs `st_ino`/`st_dev`
        # comparison, which is a new mechanism for a LOW with no reachable
        # consequence — the doctrine's answer to that is to document the
        # limitation, not to trade it for more machinery.
        baseline_is_comparison=(baseline_is_comparison and trusted and baseline == manifest),
        # Normalized to str-or-None. Trust keys on the KEY's presence, so any
        # JSON type survives it — and `render` slices this value, which would
        # raise TypeError on a number or a list and abort the whole report over
        # a hand-edited supplementary file. That would contradict the
        # degrade-don't-abort rule the unreadable-baseline path states
        # (CodeRabbit, PR #278). An unusable value keeps the baseline trusted —
        # the hashes are still good — and only drops the provenance line.
        baseline_kit_commit=(
            commit
            if trusted and isinstance(commit := (baseline or {}).get("kit_commit"), str)
            else None
        ),
        files=statuses,
    )


def _lens_definition_regeneration_command(root: Path, engines_dir: str) -> str:
    """Return the adopter-visible command template used by the text report."""
    generator = shlex.quote(str(PurePosixPath(engines_dir) / "panel_prompt.py"))
    return (
        f"cd {shlex.quote(str(root.resolve()))} && mkdir -p .claude/agents && "
        f"uv run {generator} --root . --lens <name> "
        "--agent-definition > .claude/agents/<name>.md"
    )


def _lens_definition_regeneration_from_a_kit_checkout(root: Path) -> str:
    """The same regeneration, driven from a kit checkout instead of this tree.

    `<kit checkout>` stays a placeholder because nothing here knows one: the
    read path is given a manifest, not a source tree, and inventing a path an
    operator has not cloned would be worse than asking for it. `/upgrade`'s
    Step 0 clone is the ordinary answer. The kit's OWN layout is used for the
    engine — a checkout is not an adoption, so `paths.engines` does not apply
    to it.
    """
    return (
        f"cd {shlex.quote(str(root.resolve()))} && mkdir -p .claude/agents && "
        f"uv run <kit checkout>/{KIT_ENGINE_PREFIX}/panel_prompt.py --root . --lens <name> "
        "--agent-definition > .claude/agents/<name>.md"
    )


def _lens_definition_remedy(root: Path, engines_dir: str) -> str:
    """The remedy sentence, chosen by whether the generator is installed HERE.

    #661's second occurrence, and the same defect as its first: a check written
    against the KIT's dependency graph rather than against the adopter's
    installed surface. The verdict above this line is right — the definitions
    really are missing — but the command was printed unconditionally, so a repo
    that never installed `panel_prompt.py` was handed a remedy that cannot run,
    naming an engine no path in that tree resolves to. One adopter got both
    halves of this issue in a single report.

    Presence of the engine is the whole test, deliberately: whether the
    definitions can be regenerated FROM THIS TREE is a question about this tree,
    and it has a file-system answer. A declined engine is a supported
    sized-down state (`declined` is not a finding), so the alternative must be a
    route that works rather than an instruction to install something the
    operator already decided against — hence naming both routes and letting
    them choose.
    """
    if (root / engines_dir / "panel_prompt.py").is_file():
        return (
            "    (lens definitions are adopter-owned — first resolve any kit engine "
            "drift reported below, then inspect the target and regenerate one with "
            f"{_lens_definition_regeneration_command(root, engines_dir)}; "
            "this check never executes the command or writes the definitions)"
        )
    return (
        "    (lens definitions are adopter-owned, and the engine that renders them — "
        f"{PurePosixPath(engines_dir) / 'panel_prompt.py'} — is NOT installed here, so they "
        "cannot be regenerated from this tree. Install that engine (/upgrade offers it) and "
        "re-run, or render them from a kit checkout with "
        f"{_lens_definition_regeneration_from_a_kit_checkout(root)}; "
        "this check never executes the command or writes the definitions)"
    )


# The registration states that describe a hook nobody wired, as opposed to one
# wired wrongly. `dead_registrations` leaves exactly these out of the exit code;
# on a lite repository `render` prints them as the profile's `not installed (lite)`.
_CHOSEN_REGISTRATION_STATES = frozenset({"unregistered", "absent", "unset", "ungranted"})


def render(report: Report) -> str:
    lines: list[str] = ["kit-doctor — installation report", ""]
    if report.codex_models:
        models = report.codex_models
        lines.append(f"  Codex model advisory [{models['state']}] — {models['cache_path']}")
        lines.append(f"    {models['detail']}")
        for pin in models["pins"]:
            presence = "MISSING from cache" if pin["missing"] else "listed in cache"
            lines.append(f"    {pin['key']}: {pin['model']} — {presence}")
            if pin["newer_models"]:
                lines.append("      newer same-family candidates: " + ", ".join(pin["newer_models"]))
            elif pin["version_comparable"]:
                lines.append("      no newer same-family version found in this cache")
            else:
                lines.append("      version comparison skipped: unrecognized numeric model family")
        lines.append("")

    # Hoisted OUT of the drift list at the bottom and given its own block at the
    # top, because this file's drift is not like the other entries'. An upgrade
    # executes its early steps from the copy of this workflow that is on disk and
    # replaces that copy only near the end, so a drifted one drives the entire
    # run before anything refreshes it — and the instruction to check for exactly
    # that is a paragraph in Step 1 of the copy the operator does not have yet.
    # That is the bootstrap gap #577 reports: the remedy is written where the
    # reader cannot reach it, so listing this file among the others is the report
    # saying it in the one place that does not help.
    #
    # The engine is a surface that CAN reach them, and for the same reason the
    # equivalent blindness in `inspect`'s KIT_OWNED tuple is survivable: the run
    # that cannot see a new file still reports the engine hiding it as drifted, so
    # an operator who takes the update and re-runs is corrected by the machinery
    # rather than by having remembered a warning. This block makes that true one
    # level up. It does NOT close the gap for a repo whose installed engine
    # predates it — that copy renders no such line — which is why the runtime
    # adapters carry the same instruction; between them, an adopter who is current
    # on either surface is covered.
    #
    # Deliberately not a new exit code: `drifted` already carries this file, so the
    # status is non-zero whenever this renders. Deliberately not a new `--json`
    # key either: a consumer reads the state off `files`, which is the rule the
    # rest of that payload is built on — emit only what cannot be derived there.
    #
    # And it does not say "take the kit's copy". That is #560's blanket
    # instruction, and it is the wrong advice for a LOCALLY EDITED one. READING
    # the fetched copy is safe in every state this can fire on; which copy to keep
    # is the same question the drift list below already answers for this file.
    upgrade_doc = next((f for f in report.drifted if f.path == UPGRADE_WORKFLOW_REL), None)
    if upgrade_doc is not None:
        lines.append(f"  ⚠ THE UPGRADE WORKFLOW ITSELF HAS DRIFTED — {upgrade_doc.path}")
        lines.append(
            "    An upgrade runs its early steps from the copy on disk and replaces this"
        )
        lines.append(
            "    file only near the end, so a drifted copy drives the whole run before"
        )
        lines.append(
            "    anything refreshes it. Read the fetched kit's copy before the first step"
        )
        lines.append(
            "    that writes. Whether to keep yours is the question the drift list answers."
        )
        lines.append("")

    cfg_v, man_v = report.kit_version_config, report.kit_version_manifest
    if cfg_v is None and report.kit_version_config_raw is not None:
        # Present but not a number. Deliberately NOT the "run ./init.sh to
        # migrate" advice below: the fix is a one-character config edit, and
        # sending someone into a migration for a typo is the same wrong-advice
        # failure as the engines probe in #59.
        lines.append(
            f"  ⚠ config schema: UNREADABLE — kit.version is {report.kit_version_config_raw!r}, "
            "expected an unquoted or quoted integer (e.g. `version: 2`)"
        )
    elif cfg_v is None:
        lines.append("  ⚠ config schema: UNVERSIONED (pre-v2) — run ./init.sh to migrate and stamp")
    elif man_v is not None and cfg_v < man_v:
        lines.append(f"  ⚠ config schema: v{cfg_v}, kit ships v{man_v} — run ./init.sh to migrate")
    else:
        lines.append(f"  ✓ config schema: v{cfg_v}")

    # The manifest's version gets its OWN line rather than an `elif` above, for
    # two reasons the previous shape got wrong: an ABSENT or null kit_version
    # leaves the comparison just as impossible as an unreadable one (and used to
    # fall through to a bare ✓), and a config-side problem used to swallow the
    # manifest-side one entirely, so a packaging fault went unnamed.
    if man_v is None:
        raw = report.kit_version_manifest_raw
        detail = "absent" if raw is None else repr(raw)
        lines.append(
            f"  ⚠ manifest kit_version is {detail} — cannot tell whether this config is "
            "behind the kit"
        )

    lite = report.profile == "lite"
    if lite:
        lines.append("  · profile: lite — engines, hooks and the pull-request loop are not part of it")
        if not report.baseline_trusted:
            # Only the config says lite, and that alone moves every full-only file
            # out of the checks below. With no trusted baseline, no record says
            # this was installed as lite, so nothing can contradict it (#1360).
            # Said, not failed: an untrusted baseline is a supported state.
            lines.append(
                "  ⚠ profile: lite rests on the config alone — no trusted baseline records "
                "a lite install, so the files outside the lite profile go unchecked"
            )
        if report.lite_kept_unrecorded:
            # Said rather than inferred: a present skill recorded as not installed
            # may be one the repository kept or one that appeared since, and only
            # the operator knows which (#1373).
            lines.append(
                "  ⚠ this lite baseline predates its `kept` record, so a skill the "
                "repository kept reads as drift. Re-run --record-install --from-kit "
                "<kit checkout> with --keep for each one it kept; these are present "
                "and recorded as not installed:"
            )
            lines.extend(f"      · {path}" for path in report.lite_kept_unrecorded)
    if report.baseline_profile_mismatch is not None:
        lines.append(
            f"  ✗ profile: the baseline was recorded as {report.baseline_profile_mismatch}, "
            f"the config says {report.profile} — re-run --record-install after the move"
        )

    if report.engines_dir_ok:
        lines.append(f"  ✓ paths.engines: {report.engines_dir}")
    elif lite:
        lines.append("  · paths.engines: not installed (lite)")
    else:
        lines.append(
            f"  ✗ paths.engines: {report.engines_dir} — contains no kit engine. "
            "Every workflow's <engine-dir>/… reference resolves to nothing."
        )

    # Three states, three marks. `·` is deliberately not `⚠`: a decline this repo
    # RECORDED is a fact about a healthy adoption, and the old warning told the
    # operator to run `./init.sh` — which would install a hook they have a
    # standing reason to refuse (#381).
    hook_line = {
        "installed": "  ✓ pre-push hook: installed",
        "declined": "  · pre-push hook: declined (recorded in not_installed)",
        "outside-profile": "  · pre-push hook: not installed (lite)",
        "not-installed": "  ⚠ pre-push hook: NOT installed — run ./init.sh",
    }
    lines.append(hook_line.get(report.hooks_state, hook_line["not-installed"]))

    # The registrations (#379). Reported per surface, and marked by what each
    # state means for the operator: a dead path is a defect, an absent
    # registration is a choice, and an unresolvable one is a limit of this check.
    for reg in report.registrations:
        mark, text = {
            "resolves": ("✓", f"{reg.detail} resolves"),
            "verified": ("✓", reg.detail),
            "broken": ("✗", f"{reg.detail} — NO SUCH FILE, so this hook cannot fire"),
            "misconfigured": ("✗", f"{reg.detail} — lifecycle wiring does not match"),
            "unverifiable": ("✗", reg.detail),
            "unresolvable": ("⚠", f"{reg.detail} — path not resolvable from here"),
            # The detail names the engines dir the check resolved, which is the
            # useful half when nothing is registered — it was computed and shown
            # only in `--json` (panel, correctness lens).
            "unregistered": ("·", f"no kit hook registered ({reg.detail})"),
            # A CHOICE, like `unregistered`, and marked as one. An operator who
            # prefers to approve each poll is in a supported state, so this
            # neither fails the run nor reads as a defect — it says what is not
            # granted and names the path a rule would have to name.
            "ungranted": (
                "·",
                f"no permissions.allow rule reaches {reg.detail} — "
                "nothing pre-approves it",
            ),
            "absent": ("·", "not present — no registration on this runtime"),
            # A `·` for `ungranted`'s reason, not `unregistered`'s: the switch
            # being unset is not a declined hook, it is a step `init.sh` asks
            # for that this check cannot confirm was taken. It shares the footer
            # below — unlike `ungranted`, which needed its own — because both of
            # that footer's claims are true here: the block is hand-written, and
            # `/hooks` is the authority on whether the switch mattered.
            "unset": (
                "·",
                f"{reg.detail} is not set — ./init.sh's registration block asks for it",
            ),
            "unreadable": ("⚠", f"unreadable — {reg.detail}"),
        }.get(reg.state, ("⚠", reg.state))
        if lite and reg.state in _CHOSEN_REGISTRATION_STATES:
            # Nothing to register on lite: these states are the profile, not a
            # choice made against it. A defect still renders as one.
            mark, text = "·", "not installed (lite)"
        lines.append(f"  {mark} {reg.surface} [{reg.runtime}]: {text}")
    if not lite and any(
        reg.state in ("unregistered", "absent", "unset") for reg in report.registrations
    ):
        # Said once, not per line: `init.sh` prints both blocks and writes
        # neither (#303), and only a live session can report what a runtime
        # actually loaded — so this check can say the path is there, never that
        # the runtime read it.
        lines.append(
            "    (registrations are hand-written — ./init.sh prints both blocks; "
            "`/hooks` in a session is the authority on what loaded)"
        )
    if not lite and any(reg.state == "ungranted" for reg in report.registrations):
        # Its OWN footer rather than a name added to the condition above, which
        # is what a review lens first proposed. That footer is about hook
        # registrations and names `/hooks` as the authority — neither is true of
        # a permissions finding, so sharing it would answer an operator's
        # question with a fact about a different file. What both footers do share
        # is the reason they exist: the line above states a gap in a file this
        # check never writes, so it owes the reader where the fix comes from.
        lines.append(
            "    (the cockpit allow-list is hand-written — ./init.sh prints the "
            "rule for your engines dir; this check never writes it)"
        )
    # Definitions wait for a boundary only when nothing can use them without one:
    # the subscription route's lenses run them in the operator's session (#1534).
    wait_for_boundary = bool(report.lens_boundary_problem) and not report.subscription_route_logins
    for definition in report.lens_definitions:
        mark, text = {
            "current": ("✓", definition.detail),
            "missing": ("⚠", f"{definition.detail} — generate it before the next session"
                        if not wait_for_boundary else
                        f"{definition.detail} — configure a boundary (lens boundary, below) "
                        "before generating it"),
            "stale": ("⚠", f"{definition.detail} — inspect and regenerate it"
                      if not wait_for_boundary else
                      f"{definition.detail} — configure a boundary (lens boundary, below) "
                      "before regenerating it"),
            "unreadable": ("⚠", f"unreadable — {definition.detail}"),
            "unverifiable": ("⚠", f"not checkable — {definition.detail}"),
        }.get(definition.state, ("⚠", definition.state))
        lens = f" lens={definition.lens}" if definition.lens else ""
        lines.append(
            f"  {mark} {definition.surface} [{definition.runtime}{lens}]: {text}"
        )
    for problem in report.compute_problems:
        lines.append(f"  ⚠ compute config: {problem} — the panel refuses it when it renders a prompt")
    if report.lens_boundary_problem:
        lines.append(f"  ⚠ lens boundary: {report.lens_boundary_problem}")
    if any(
        definition.state in ("missing", "stale", "unreadable")
        for definition in report.lens_definitions
    ):
        remedy = _lens_definition_remedy(report.inspection_root, report.engines_dir)
        if wait_for_boundary:
            # The same report says the panel is unavailable without a boundary, so
            # the generate/regenerate remedy waits for one (#1562 lens review).
            remedy = ("    (configure a credential-free boundary first: generated lens "
                      "definitions stop before their first command without one)\n" + remedy)
        lines.append(remedy)
    for doc, rendered in report.narrative_rendered.items():
        # An entry point that is still the KIT's own is a different fact from a
        # narrative skeleton that was never rendered, and the remedy reads
        # differently: the file is not blank, it is confidently wrong about this
        # repo. Same command, so the distinction is in the words only.
        #
        # A file that is not there at all is a third fact: it cannot still be
        # anyone's copy. Same remedy, so again only the words differ.
        if doc in report.narrative_missing and lite:
            # No init.sh on lite: the lite install writes these by hand.
            unrendered = "missing — adopt.md's *Lite profile* (L3) writes it"
        elif doc in report.narrative_missing:
            unrendered = "missing — run ./init.sh to seed it"
        elif doc in ("AGENTS.md", "CLAUDE.md"):
            unrendered = "still the kit's own contract, not yours — run ./init.sh"
        else:
            unrendered = "still an unrendered template — run ./init.sh"
        lines.append(f"  {'✓' if rendered else '⚠'} {doc}: " + ("in use" if rendered else unrendered))

    by_state: dict[str, list[FileStatus]] = {}
    for f in report.files:
        by_state.setdefault(f.state, []).append(f)

    n_required_missing = len(by_state.get("missing-required", []))
    n_removed = len(by_state.get("removed", []))
    n_declined = len(by_state.get("declined", []))
    n_new_upstream = len(by_state.get("new-upstream", []))
    n_outside = len(by_state.get("outside-profile", []))
    # `missing` counts the absences that are FINDINGS, which is what it always
    # meant — the change is that `declined` and `new-upstream` are no longer
    # among them, because they are now distinguishable. Counting them here would
    # keep #286's permanent number and merely footnote it, which is the shape
    # this issue exists to remove: a count an operator must remember to ignore
    # stops being read.
    #
    # The parenthetical is what says how much of that absence is breakage, and
    # is rendered only when non-zero, so a healthy install's summary line is
    # unchanged. (The comment that used to stand here said `missing` counts
    # "BOTH absent states" and that the total "does not change meaning" — true
    # before this axis existed, and flatly contradicting the paragraph above it
    # afterwards. CodeRabbit, PR #322.)
    n_absent = len(by_state.get("missing", [])) + n_required_missing + n_removed
    notes = []
    if n_required_missing:
        notes.append(f"{n_required_missing} required by an installed engine or workflow")
    if n_removed:
        notes.append(f"{n_removed} recorded as installed here")
    absent_note = f" ({', '.join(notes)})" if notes else ""
    # `differ` counts all four mismatch states, so this line keeps meaning "how
    # many kit files are not what the kit ships" whether or not the baseline
    # let them be split. The breakdown below names the causes; counting only
    # the undifferentiated state here would make a fully-split report read as
    # `0 differ` with four files listed under it.
    n_differ = sum(
        len(by_state.get(state, []))
        for state in ("differs", "stale", "locally-edited", "stale-and-edited")
    )
    lines.append("")
    lines.append(
        f"  files: {len(by_state.get('unchanged', []))} unchanged, "
        f"{n_differ} differ, "
        f"{n_absent} missing{absent_note}, "
        f"{len(by_state.get('unknown-version', []))} unknown"
        # On lite only: there it is most of the kit, and the reader should see
        # where it went. On full it is always the lite docs, so it would be noise.
        + (f", {n_outside} outside the lite profile" if lite and n_outside else "")
    )
    # The line #286 asked for, and it only exists when the question can actually
    # be answered. "Intact" is a claim about the DECLARED set, so it needs one;
    # without a declared set the count above stays ambiguous and the baseline
    # block below says so instead.
    # `unknown-version` means the file IS PRESENT and its drift cannot be
    # judged — it is an absence of information, not an absence of a file. Two
    # consequences, and the first is what made the empty-adoption branch below
    # state a falsehood: a tree holding only unjudgeable files is not empty.
    #
    # The second is softer and applies to every branch: none of these verdicts
    # is an all-clear while some file's drift is unjudgeable, and both skill
    # docs tell an operator to skim for exactly this ✓/✗/⚠ line. So the verdict
    # keeps its own subject — the install SET, which is genuinely knowable here
    # — and carries the caveat rather than swallowing it.
    # (Fallback panel, correctness lens, round 2.)
    n_unjudgeable = len(by_state.get("unknown-version", []))
    # BOTH kinds of present-file drift, not just the unjudgeable one. An earlier
    # version caveated `unknown-version` and left `n_differ` out, so a STALE or
    # LOCALLY EDITED file — drift the report HAS judged, and the actionable kind
    # — sat directly under a bare `✓ intact for this adoption` while the exit
    # code was 1. That is the weaker case getting the caveat and the stronger
    # one going without, in a line both skill docs tell an operator to skim.
    # (Panel, adversarial lens, round 3.)
    attention = []
    if n_differ:
        attention.append(f"{n_differ} present file(s) differ from the kit")
    if n_unjudgeable:
        attention.append(f"drift unjudgeable for {n_unjudgeable} present file(s)")
    caveat = f" ({', '.join(attention)}, listed below)" if attention else ""
    verdict_mark = "⚠" if attention else "✓"
    if report.declared_scope_known:
        if report.baseline_profile_mismatch is not None:
            # The files below were judged by the config's profile, which is not
            # the one this tree was installed as, so no verdict on them holds.
            # A mismatch that only warned printed `✓ intact` and exit 0 for a lite
            # repository whose config was edited to read full (panel, adversarial lens).
            lines.append(
                "  ✗ NOT intact for this adoption — judged as a "
                f"{report.profile} install, recorded as {report.baseline_profile_mismatch}"
            )
        elif report.broken:
            # Never "intact" while something is absent that should not be —
            # the whole point of the split is that this case is now audible.
            #
            # Says "should be installed" and NOT "recorded as installed here",
            # which an earlier draft did: `broken` holds TWO states with
            # different provenance, and only `removed` comes from the baseline.
            # A `missing-required` file may be one the repo recorded as
            # DECLINED — absent, required by an installed engine or workflow, and on record
            # as exactly the opposite of installed. The per-state sections below
            # each name their own source; this line must not pick one of them
            # and assert it for both (the overstatement class #54 tracks).
            declined_note = f", {n_declined} declined" if n_declined else ""
            lines.append(
                f"  ✗ NOT intact for this adoption — {n_absent} file(s) absent that should be "
                f"installed{declined_note}{caveat}"
            )
        elif not by_state.get("unchanged") and not n_differ and not n_unjudgeable:
            # "Intact" is a claim about an install set, and an EMPTY set has
            # nothing to be intact. Recording a tree where nothing was ever
            # copied produces a well-formed baseline declining all of
            # KIT_OWNED, which would otherwise print the same confident ✓ as a
            # healthy sized-down adoption — under a `✗ paths.engines` line
            # saying every workflow reference resolves to nothing.
            #
            # That reads WORSE than the wording it replaced: `missing
            # (sized-down adoption, or incomplete)` at least floated
            # "incomplete". Exit stays 0 — an empty adoption is not broken, and
            # the installation-level checks above already carry the ✗ — but
            # this line must not bless it. (Fallback panel, adversarial lens.)
            # "all N declined" is only true when `declined` accounts for every
            # absence. With `new-upstream` files it is false, and at 0 declined
            # it read "all 0 kit-owned file(s) are declined" directly above an
            # itemised 33-file list — the headline/detail contradiction this
            # round closed twice for `removed`, reintroduced in the one
            # adjacent branch neither fix touched. (Panel, adversarial, r2.)
            breakdown = (
                f"{n_declined} declined and {n_new_upstream} never offered"
                if n_new_upstream
                else f"all {n_declined} kit-owned file(s) declined"
            )
            lines.append(
                f"  ⚠ nothing is installed here — {breakdown}, so this is an empty adoption "
                "rather than an intact one"
            )
        elif n_declined:
            # On lite a declined file is a skill kept with `--keep`, or one absent
            # at record time, such as the Claude skill skipped for the
            # repository's `.claude/commands/<slug>.md` (#1365, #1372). Anyone
            # running this report on a lite install reads `lite install` here.
            lines.append(
                f"  {verdict_mark} intact for this adoption — "
                + ("lite install, " if lite else "")
                + f"{n_declined} file(s) declined{caveat}"
            )
        else:
            lines.append(
                f"  {verdict_mark} intact for this adoption — {report.profile} install, "
                f"nothing declined{caveat}"
            )
    if n_new_upstream:
        # Informational, and outside the intact/not-intact verdict on purpose:
        # these are neither installed nor declined, so they say nothing about
        # whether this repo is healthy. Listed by name because the count alone
        # is not actionable — the operator's next question is always "which".
        # States what is KNOWN — the baseline mentions these in neither map —
        # rather than the inference. "The kit added them since" is the ordinary
        # cause and not a fact this can establish: the same shape is what a
        # damaged baseline produces, and one deleted key turns a `removed`
        # finding into this reassuring line at exit 0. The baseline is the trust
        # root and is not integrity-protected (`_baseline_trusted` keys on the
        # PRESENCE of `kit_commit`), so no reading here can rule that out — but
        # the wording must not claim what only an intact record would support.
        # (Panel, adversarial lens, round 2.)
        lines.append(
            f"  ⓘ {n_new_upstream} file(s) this baseline does not mention either way — "
            "neither installed nor declined, so most likely added to the kit since it was "
            "recorded:"
        )
        for f in report.new_upstream:
            lines.append(f"      {f.path}")
        lines.append("      Run /upgrade to accept or decline them.")
    # ALWAYS emitted, in every combination. Both skill docs tell the operator to
    # read this line to confirm `--record-install` actually ran — and two
    # combinations used to print nothing at all (untrusted with zero mismatches;
    # trusted-without-provenance with zero mismatches), so the documented check
    # had a silent third outcome its two-way phrasing did not admit. A clean
    # install is exactly when someone wants to confirm the record landed
    # (panel, correctness lens).
    if report.baseline_trusted:
        origin = (
            f"installed from kit {report.baseline_kit_commit[:12]}"
            if report.baseline_kit_commit
            else "recorded, install provenance unknown"
        )
        if report.baseline_is_comparison:
            # No upstream in this run: the baseline IS the comparison, so a
            # mismatch means "edited since I recorded it" and nothing at all is
            # known about what the kit now ships.
            lines.append(
                f"  baseline: {origin} — compared against ITSELF, so staleness is not "
                "evaluated."
                "\n            Pass --manifest <kit checkout>/kit-manifest.json to see it."
            )
        elif n_differ:
            lines.append(f"  baseline: {origin} — mismatches below are split by cause")
        else:
            lines.append(f"  baseline: {origin}")
        # Gated on there being an ambiguous absence to explain. A full install
        # has nothing for the declared set to split, so the nudge would be pure
        # noise — which is the failure mode #286 is about, and reproducing it in
        # the fix's own advice line would be its own joke.
        if not report.declared_scope_known and by_state.get("missing"):
            # Says "declares no install set" rather than "predates" it, because
            # this cannot tell those apart and the second is often false. A
            # baseline written SECONDS AGO by a current kit lands here whenever
            # `--record-install` hit an unverified path: that suppresses
            # `not_installed` wholesale, while `kit_commit` is written anyway,
            # so the manifest is trusted, scope-less, and brand new. Both causes
            # reach this branch with identical evidence — an absent key — so the
            # note names both and lets the operator tell which.
            # (Panel, adversarial lens, round 4.)
            lines.append(
                "            This baseline declares no install set, so a deliberate omission\n"
                "            cannot be told from a deletion. Commonly it predates the declared\n"
                "            set, or --record-install suppressed it because some present file\n"
                "            did not match the source kit; a malformed `files` or\n"
                "            `not_installed` value reads the same way. Re-run --record-install\n"
                "            — and if it reports unverified paths, reconcile those first."
            )
    else:
        lines.append(
            "  baseline: none recorded — cannot tell stale from locally edited."
            "\n            Run `kit_doctor.py --record-install --from-kit <kit checkout>`"
            "\n            to stamp one from what is installed now."
        )
    # Narrow "differs" using the schema version rather than asserting a cause.
    # An UNREADABLE version narrows nothing: "no version key" soundly implies
    # pre-v2 and therefore older, but `version: v2` implies nothing at all, and
    # this file's whole position on `differs` is that it must not claim a cause
    # it cannot know.
    config_unreadable = (
        report.kit_version_config is None and report.kit_version_config_raw is not None
    )
    # A manifest with no USABLE version — absent, null, or unparseable — is no
    # comparison point at all. Only qualified by a versioned config, because an
    # UNVERSIONED config is pre-v2 by definition and therefore older regardless.
    cannot_narrow = config_unreadable or (
        report.kit_version_manifest is None and report.kit_version_config is not None
    )
    # `behind` has THREE consumers: the `elif` below, the `else` below, and the
    # kit-bug nudge after this block. It is deliberately not re-qualified by
    # `cannot_narrow` — each consumer handles that itself, and a redundant
    # condition here would pin nothing while reading as if it did.
    behind = (
        report.kit_version_config is not None
        and report.kit_version_manifest is not None
        and report.kit_version_config < report.kit_version_manifest
    ) or (report.kit_version_config is None and not config_unreadable)
    if report.baseline_trusted:
        # A trusted baseline routes every mismatch it can judge into one of the
        # three states below, so anything still here is a file the baseline has
        # no entry for — installed after it was recorded. Naming that is more
        # use than the schema-version hedge, which this branch deliberately
        # bypasses: the hedge exists because the version signal is unsound
        # (#51), and having a real baseline is precisely the case where it need
        # not be consulted at all.
        differs_label = (
            "differ from the kit, and are not in this repo's baseline — installed "
            "after it was recorded, so stale-vs-edited is unjudgeable. Re-record with "
            "--record-install once these are settled"
        )
    elif cannot_narrow:
        differs_label = (
            "differ from the manifest — a schema version is unusable, so it "
            "cannot narrow this to an older kit versus local edits; diff before replacing"
        )
    elif behind:
        differs_label = (
            "differ from the manifest — this repo's config predates the kit's, so these are "
            "probably just an OLDER version rather than local edits; diff to confirm"
        )
    else:
        differs_label = (
            "differ from the manifest — same schema version, so these are likely LOCAL EDITS; "
            "diff before replacing"
        )
    for state, label in (
        # First, and phrased to leave no room for the "deliberate omission"
        # reading: this is the one absent-file case where the answer is not
        # "decide, don't assume" but "install it".
        (
            "missing-required",
            "✗ NOT INSTALLED, and needed by an engine or workflow that is — this install is "
            "broken, not sized down. Install these before refreshing any engine",
        ),
        # Beside `missing-required` because they carry the same verdict from a
        # different source: that one derives "should be here" from the import
        # graph, this one from what the repo itself recorded installing. Neither
        # is a sized-down adoption, which is the reading `missing` allowed.
        (
            "removed",
            "✗ NOT INSTALLED, but this repo's baseline records it AS installed — deleted "
            "since. Restore it, or re-run --record-install if the removal was deliberate",
        ),
        ("differs", differs_label),
        # The three split states. Each states a FACT rather than a likelihood,
        # which is what the baseline buys and why these read differently from
        # `differs_label` above: that one hedges because it must, these do not
        # because they need not.
        (
            "stale",
            "STALE — byte-identical to what was installed here, so nothing was edited. "
            "The kit has moved on; replace them, nothing local is lost",
        ),
        (
            "locally-edited",
            (
                # The second clause is a claim about the KIT's copy, and a
                # self-comparison run has no information about it — there is no
                # upstream in the comparison at all. Asserting it there is the
                # overstatement class this repo files under #54.
                "LOCALLY EDITED — changed here since it was recorded. Move each edit into "
                "config/dev-model.yaml, then take the kit's copy"
                if report.baseline_is_comparison
                else "LOCALLY EDITED — changed here since install, and the kit's version is "
                "unchanged. Move each edit into config/dev-model.yaml, then take the kit's copy"
            ),
        ),
        (
            "stale-and-edited",
            "STALE **and** LOCALLY EDITED — changed here AND changed upstream. "
            "Diff against both before replacing; this is the only case that can lose work",
        ),
        ("unknown-version", "no manifest entry — drift cannot be judged"),
        ("missing", "not installed (sized-down adoption, or incomplete)"),
    ):
        items = by_state.get(state) or []
        if not items:
            continue
        lines.append(f"\n  {label}:")
        for f in items:
            suffix = f"  ({f.detail})" if f.detail else ""
            lines.append(f"    · {f.path} [{f.role}]{suffix}")

    # `not cannot_narrow` is load-bearing, and only for the MANIFEST side: an
    # unreadable *config* version leaves `behind` True and is suppressed by that
    # alone, but an unusable *manifest* version leaves `behind` False, so
    # without this the nudge would fire on a comparison that never ran — telling
    # the adopter to report a kit bug on the strength of nothing.
    #
    # With a trusted baseline the nudge keys on `locally-edited` instead, which
    # is the state it was always trying to name — the schema-version route was
    # only ever a proxy for it, and the wrong one (#51).
    show_nudge = (
        bool(by_state.get("locally-edited") or by_state.get("stale-and-edited"))
        if report.baseline_trusted
        else (by_state.get("differs") and not behind and not cannot_narrow)
    )
    if show_nudge:
        lines.append(
            "\n  Engines are kit-owned: everything project-specific belongs in"
            "\n  config/dev-model.yaml. If you had to edit an engine to adopt it,"
            "\n  that is a kit bug — please report it rather than carrying the patch."
        )
    return "\n".join(lines)


# --- The lite upgrade: `--upgrade-lite` (#1406) ------------------------------
#
# `upgrade.md`'s *Lite profile* used to run its copy and its record as shell
# blocks, and the agent carried state between them: the take list, the kept
# list, the write target, and whether the record was still owed. Each review
# round on #1401 found a defect in a different one of those, and the first live
# run found that an agent harness keeps no shell variable between commands at
# all (#1410). So the operation is one command whose every input is an argument
# on that call: the target (`--root`, `--branch`), the kit (the clone this
# script runs from), the kit commit the operator approved (`--kit-commit`) and
# the operator's decisions (`--take`, `--keep`, `--leave-absent`). The only
# state carried between calls is the repository's committed baseline.

KIT_ROOT = Path(__file__).resolve().parent.parent
LITE_AGENTS_HEADING = "## Session discipline (agentic-dev-kit, lite profile)"
LITE_ADOPT_DOC = "docs/agentic-dev-kit/workflows/adopt.md"
# The lite profile's first commit is the one that added this file. No lite
# install can predate it, so it bounds a changelog range whose baseline names
# no commit. The lite profile also postdates the `changelog.d/` cutover (#1009),
# so a lite range never needs the frozen `CHANGELOG.md`.
LITE_PROFILE_MARKER = "docs/agentic-dev-kit/lite/lite-wrap-up.md"
# States a lite row can be in without the baseline failing to describe the tree.
# Any other (`differs`, `missing`, `unknown-version`, ...) stops the upgrade.
_LITE_KNOWN_STATES = frozenset(
    {"unchanged", "stale", "new-upstream", "locally-edited", "stale-and-edited", "declined", "removed"}
)
_FRAGMENT = re.compile(r"changelog\.d/[^/.][^/]*\.md")


class LiteUpgradeStop(Exception):
    """A refusal. Printed as `refused: <message>`; nothing is written after one."""


class LiteUpgradeUsage(Exception):
    """A flag the operation cannot act on. Printed as `error: <message>`, exit 2."""


# Git's repository-local environment variables, as `git rev-parse --local-env-vars`
# printed them: an inherited `GIT_DIR`, `GIT_WORK_TREE` or `GIT_INDEX_FILE` makes
# `git -C <path>` read another repository, so the target check could pass on one
# tree while the branch and the committed baseline came from another. Every lite
# git call drops them; the live list is added to this one at first use, so a newer
# git's additions are dropped too.
_GIT_LOCAL_ENV: tuple[str, ...] = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT", "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE", "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE", "GIT_PREFIX", "GIT_SHALLOW_FILE", "GIT_COMMON_DIR",
)
_git_clean_env: dict[str, str] | None = None


def _git_env() -> dict[str, str]:
    global _git_clean_env
    if _git_clean_env is None:
        drop = set(_GIT_LOCAL_ENV)
        drop |= {k for k in os.environ if k.startswith("GIT_CONFIG_KEY_") or k.startswith("GIT_CONFIG_VALUE_")}
        base = {k: v for k, v in os.environ.items() if k not in drop}
        try:
            live = subprocess.run(
                ["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True,
                timeout=15, check=False, env=base,
            )
            drop |= set(live.stdout.split())
        except (OSError, subprocess.SubprocessError):
            pass
        # No terminal credential prompt either: an https origin that asks for one
        # fails instead of waiting for a terminal the agent does not have. An ssh
        # origin's own prompts (host key, passphrase) are ssh's, not covered here.
        _git_clean_env = {k: v for k, v in os.environ.items() if k not in drop} | {"GIT_TERMINAL_PROMPT": "0"}
    return _git_clean_env


def _git_run(cwd: Path, *args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    """`git -C <cwd> <args>`, captured, with no inherited repository-local variable.

    Runs through the shared runner's `run_result`, which decodes as UTF-8 with
    replacement as this did. It keeps two things of its own. Git gets an empty
    stdin (`stdin_text=""`), so it reads end-of-input at once, as it did from
    `DEVNULL`. A git that cannot start or that times out still reads as a failure,
    exit code 1, with the runner's message as stderr, because callers here read the
    exit code as the answer and none of them expects an exception. The environment
    is `_git_env()`, not `without_git_environment()`: it keeps the
    `GIT_SSH_COMMAND`-style variables a `fetch` or `ls-remote` needs.
    """
    argv = ["git", "-C", str(cwd), *args]
    try:
        done = run_result(argv, cwd=None, timeout=timeout, stdin_text="", env=_git_env())
    except CommandError as exc:
        return subprocess.CompletedProcess(["git", *args], 1, "", str(exc))
    return subprocess.CompletedProcess(argv, done.returncode, done.stdout, done.stderr)


def _lite_head(checkout: Path) -> str | None:
    """`_git_head`, through `_git_run`'s scrubbed environment."""
    done = _git_run(checkout, "rev-parse", "HEAD", timeout=15)
    sha = done.stdout.strip()
    if done.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
        return None
    return sha


def _lite_config_copies(root: Path) -> list[tuple[str, str]]:
    """Each copy of `config/dev-model.yaml` that exists: committed, staged, working tree.

    A copy Git cannot show is a refusal, never a skipped copy: skipped, it could
    hide the only copy that names the protected branch.
    """
    rel = "config/dev-model.yaml"
    copies: list[tuple[str, str]] = []
    if _git_run(root, "rev-parse", "--verify", "-q", "HEAD").returncode == 0:
        listed = _git_run(root, "ls-tree", "HEAD", "--", rel)
        if listed.returncode != 0:
            raise LiteUpgradeStop(f"cannot list {rel} at HEAD: {listed.stderr.strip()}")
        if listed.stdout.strip():
            shown = _git_run(root, "show", f"HEAD:{rel}")
            if shown.returncode != 0:
                raise LiteUpgradeStop(f"cannot read the committed {rel}: {shown.stderr.strip()}")
            copies.append(("committed", shown.stdout))
    staged = _git_run(root, "ls-files", "--stage", "--", rel)
    if staged.returncode != 0:
        raise LiteUpgradeStop(f"cannot read the index for {rel}: {staged.stderr.strip()}")
    if staged.stdout.strip():
        shown = _git_run(root, "show", f":{rel}")
        if shown.returncode != 0:
            raise LiteUpgradeStop(f"cannot read the staged {rel}: {shown.stderr.strip()}")
        copies.append(("staged", shown.stdout))
    working = root / rel
    if working.is_file():
        try:
            copies.append(("working tree", working.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError) as exc:
            raise LiteUpgradeStop(f"cannot read the working tree's {rel}: {exc}") from exc
    return copies


def _lite_protected_branches(root: Path) -> dict[str, list[str]]:
    """Every branch any copy of the config names as `vcs.protected_branch`, with the copies.

    A guard, not U1's configuration read: it reads only this one key. A copy that
    does not parse, a `vcs` that is not a mapping, or a key present but not a
    plain branch name refuses, because the branch it was written to protect cannot
    be known. It does not see what U1's stops exist for: a second `vcs:` block or
    key (a YAML parser keeps the last), a misspelled or misplaced key, or a name
    that is no branch here. Those are U1's, and U1 runs first.
    """
    import yaml

    named: dict[str, list[str]] = {}
    for copy, text in _lite_config_copies(root):
        try:
            document = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise LiteUpgradeStop(
                f"the {copy} config/dev-model.yaml does not parse, so the protected branch "
                f"is unknown — U1's configuration stops come first: {exc}"
            ) from exc
        if document is None:
            continue
        if not isinstance(document, dict):
            raise LiteUpgradeStop(
                f"the {copy} config/dev-model.yaml is not a mapping, so the protected branch is unknown"
            )
        vcs = document.get("vcs")
        if vcs is None:
            continue
        if not isinstance(vcs, dict):
            raise LiteUpgradeStop(
                f"`vcs` in the {copy} config/dev-model.yaml is not a mapping, so the protected "
                "branch is unknown — U1's configuration stops come first"
            )
        if "protected_branch" not in vcs:
            continue
        value = vcs["protected_branch"]
        # lite-wrap-up.md's character rule: anything else, a `<placeholder>` among
        # them, is a value U1 stops on, never a name to compare a branch with.
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._/-]+", value.strip()):
            raise LiteUpgradeStop(
                f"vcs.protected_branch in the {copy} config/dev-model.yaml is {value!r}, which "
                "names no branch — U1's configuration stops come first"
            )
        named.setdefault(value.strip(), []).append(copy)
    return named


def _lite_target(root: Path, branch: str) -> tuple[str, dict[str, list[str]]]:
    """The write-target check every call runs: checkout top, branch, not protected."""
    top = _git_run(root, "rev-parse", "--show-toplevel")
    try:
        is_top = top.returncode == 0 and os.path.samefile(top.stdout.strip(), root)
    except OSError:
        is_top = False
    if not is_top:
        raise LiteUpgradeStop(f"{root} is not the top of a checkout")
    # The full ref, never `--short`: that shortens against tags too, so with a tag
    # `main` beside the branch it prints `heads/main`, which no protected name
    # equals and which the refusal below would then tell the agent to pass.
    on = _git_run(root, "symbolic-ref", "--quiet", "HEAD")
    ref = on.stdout.strip()
    if on.returncode != 0 or not ref.startswith("refs/heads/"):
        raise LiteUpgradeStop(f"{root} is not on a branch")
    current = ref.removeprefix("refs/heads/")
    if current != branch:
        raise LiteUpgradeStop(f"{root} is on {current}, not {branch}")
    protected = _lite_protected_branches(root)
    # Case-folded: on a case-insensitive filesystem `refs/heads/Main` is the
    # branch `main`, so a configured `Main` protects it.
    hits = [name for name in protected if name.casefold() == current.casefold()]
    if hits:
        raise LiteUpgradeStop(
            f"{current} is the protected branch (vcs.protected_branch {hits[0]} in the "
            f"{', '.join(protected[hits[0]])} config)"
        )
    return current, protected


def _upgrade_kit(kit: Path, kit_commit: str | None, selected: str | None = None) -> tuple[str, str | None, list[str]]:
    """The kit check: a clean clone, and either current with its origin (#1405) or
    at the commit the operator approved, `--kit-commit` (#1410).

    A selected SHA binds the preflight to the commit Step 0 resolved. Without
    either SHA (the default U2 read) it refuses a clone whose HEAD is not its
    origin's: a clone left by an upgrade that stopped early would otherwise read
    every file `unchanged` and conclude there is nothing to do. With it (U4's
    apply, U5's read) it pins that commit instead. An origin that moved after U3
    is named, not refused: U3 approved that commit, and the next upgrade takes
    the rest.
    """
    head = _lite_head(kit)
    if head is None:
        raise LiteUpgradeStop(
            f"{kit} is not a git checkout — run this from the kit clone Step 0's kit block made"
        )
    status = _git_run(kit, "status", "--porcelain", "--untracked-files=all")
    if status.returncode != 0 or status.stdout.strip():
        raise LiteUpgradeStop(
            f"the kit clone {kit} is not clean: delete it and re-run Step 0's kit block"
        )
    remote = _git_run(kit, "ls-remote", "origin", "HEAD", timeout=120)
    words = remote.stdout.split() if remote.returncode == 0 else []
    upstream = words[0] if words else None
    notes: list[str] = []
    if selected is not None:
        if head != selected.lower():
            raise LiteUpgradeStop(
                f"kit HEAD {head} differs from the selected commit {selected}; repeat Step 0"
            )
        if upstream is None:
            notes.append(f"note: cannot read the HEAD of {kit}'s origin; using selected commit {head}")
        return head, upstream, notes
    if kit_commit is None:
        if upstream is None:
            raise LiteUpgradeStop(
                f"cannot read the HEAD of {kit}'s origin, so whether the clone is current is "
                f"unknown: {remote.stderr.strip() or 'no HEAD advertised'}"
            )
        if head != upstream:
            raise LiteUpgradeStop(
                f"the kit clone {kit} is at {head[:12]} and its origin at {upstream[:12]}: "
                "delete the clone and re-run Step 0's kit block"
            )
        return head, upstream, notes
    wanted = kit_commit.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{7,64}", wanted) or not head.startswith(wanted):
        raise LiteUpgradeStop(
            f"the kit clone {kit} is at {head[:12]}, not --kit-commit {kit_commit}: "
            "U3's plan was made against another kit — run the read mode again"
        )
    if upstream is None:
        notes.append(
            f"note: cannot read the HEAD of {kit}'s origin; applying {head[:12]}, the commit "
            "--kit-commit names"
        )
    elif upstream != head:
        notes.append(
            f"note: the kit's origin has moved to {upstream[:12]} since; this applies "
            f"{head[:12]}, the commit U3 approved, and the next upgrade takes the rest"
        )
    return head, upstream, notes


def _committed_install_baseline(root: Path) -> dict | None:
    """The baseline at HEAD, never the working tree's, or None when none is committed.

    The working tree's can be a record an abandoned attempt left, or one that
    exited 1 without its `kept` list; the committed one is the same on every
    retry, which is what lets a rerun carry the kept skills.
    """
    shown = _git_run(root, "show", f"HEAD:{MANIFEST_NAME}")
    if shown.returncode != 0:
        return None
    try:
        parsed = json.loads(shown.stdout)
    except json.JSONDecodeError:
        return None
    return parsed if _was_written_by_record_install(parsed) else None


def _check_upgrade_history(kit: Path, head: str, installed: object) -> None:
    """Prove the committed install is in the actual candidate's history before offering any writes."""
    if not isinstance(installed, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", installed):
        raise LiteUpgradeStop(
            f"cannot compare kit HEAD {head}: establish the installed revision in the committed "
            "install baseline before upgrading"
        )
    if installed == head:
        return

    comparison = f"installed kit {installed} to candidate {head}"
    relation = _git_run(kit, "merge-base", "--is-ancestor", installed, head)
    if relation.returncode == 0:
        return
    shallow = _git_run(kit, "rev-parse", "--is-shallow-repository")
    if shallow.returncode or shallow.stdout.strip() not in ("true", "false"):
        raise LiteUpgradeStop(f"cannot inspect clone history for {comparison}: {shallow.stderr.strip()}")
    if shallow.stdout.strip() == "true":
        # Fetch this HEAD's ancestry. A detached tag or branch can be outside
        # the single default-branch refspec that a shallow clone starts with.
        fetch = _git_run(kit, "fetch", "--unshallow", "origin", head, timeout=600)
        if fetch.returncode:
            raise LiteUpgradeStop(f"cannot deepen kit clone for {comparison}: {fetch.stderr.strip()}")
        relation = _git_run(kit, "merge-base", "--is-ancestor", installed, head)
        if relation.returncode == 0:
            return
    if relation.returncode == 1:
        raise LiteUpgradeStop(f"refusing {comparison}: candidate does not contain the installed revision")
    raise LiteUpgradeStop(f"cannot establish ancestry for {comparison}: {relation.stderr.strip()}")


def _lite_paths(config: dict) -> dict[str, str]:
    """Installed path → kit source path, for every lite file."""
    engines_dir = str(get(config, "paths.engines", KIT_ENGINE_PREFIX))
    return {_installed_path(rel, engines_dir, "lite"): rel for rel in LITE_PROFILE_PATHS}


@dataclass
class LiteRow:
    path: str
    source: str
    state: str
    action: str  # none | take | keep | leave-absent | decide | stop
    detail: str = ""
    options: tuple[str, ...] = ()


def _lite_rows(
    root: Path,
    report: Report,
    paths: dict[str, str],
    kept_committed: set[str],
    take: set[str],
    keep: set[str],
    leave: set[str],
) -> list[LiteRow]:
    """One row per lite file: its state against the committed baseline, and what happens to it.

    The rows that need the operator are `decide`, with the flags that settle
    them. The flags never override a state the baseline cannot describe.
    """
    rows: list[LiteRow] = []
    by_path = {f.path: f for f in report.files}
    skills = set(LITE_ADAPTER_INSTALL_PATHS.values())
    for path, source in paths.items():
        status = by_path.get(path)
        state = status.state if status else "unknown"
        present = (root / path).is_file()
        kept = source in kept_committed
        if state not in _LITE_KNOWN_STATES:
            rows.append(
                LiteRow(path, source, state, "stop",
                        "the committed baseline does not describe this file — stop and ask")
            )
            continue
        if path in leave:
            if present:
                raise LiteUpgradeUsage(f"--leave-absent names {path}, which is there")
            if state not in ("removed", "declined"):
                raise LiteUpgradeUsage(
                    f"--leave-absent names {path}, which is {state}: only a removed file or a "
                    "kept skill gone from disk is left absent"
                )
            rows.append(LiteRow(path, source, state, "leave-absent"))
            continue
        if path in take:
            rows.append(LiteRow(path, source, state, "take"))
            continue
        if path in keep:
            if not present:
                raise LiteUpgradeUsage(f"--keep names a skill that is not there: {path}")
            rows.append(LiteRow(path, source, state, "keep", "the repository's own"))
            continue
        if state == "unchanged":
            rows.append(LiteRow(path, source, state, "none"))
        elif state in ("stale", "new-upstream"):
            rows.append(LiteRow(path, source, state, "take"))
        elif state in ("locally-edited", "stale-and-edited"):
            options = (f"--take {path}", f"--keep {path}") if path in skills else (f"--take {path}",)
            rows.append(LiteRow(path, source, state, "decide", "edited here", options))
        elif state == "declined" and kept and present:
            rows.append(LiteRow(path, source, state, "keep", "kept by the committed baseline"))
        elif state == "declined" and kept:
            rows.append(
                LiteRow(path, source, state, "decide", "a kept skill no longer on disk",
                        (f"--take {path}", f"--leave-absent {path}"))
            )
        elif state == "declined":
            rows.append(LiteRow(path, source, state, "none", "not installed when recorded"))
        else:  # removed
            rows.append(
                LiteRow(path, source, state, "decide", "recorded as installed, now absent",
                        (f"--take {path}", f"--leave-absent {path}"))
            )
    return rows


def _lite_target_refusal(path: Path) -> str | None:
    """Why `atomic_write.stage_text` would refuse to replace `path`, or None.

    The same refusals, checked before any copy, so a target it would refuse stops
    the apply before the first file is taken: a symlink (it would write through
    it), a directory or another non-regular file, a hardlink, or a file this user
    cannot write. Ownership it cannot carry, and a directory a temp file cannot
    be created in, still stop at the copy itself, after the takes before it.
    """
    if path.is_symlink():
        return f"{path} is a symlink"
    try:
        status = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"cannot inspect {path}: {exc}"
    if stat.S_ISDIR(status.st_mode):
        return f"{path} is a directory"
    if not stat.S_ISREG(status.st_mode):
        return f"{path} is not a regular file"
    if status.st_nlink > 1:
        return f"{path} is hardlinked: replacing it would leave its other names behind"
    if not os.access(path, os.W_OK):
        return f"{path} is read-only"
    return None


def _lite_take_refusals(root: Path, rows: list[LiteRow]) -> list[str]:
    """Every reason a take or the record would be refused, found before any copy.

    All-or-nothing: one refused path refuses the whole apply, so a refusal of
    these kinds never leaves a half-taken tree. `_lite_target_refusal` names the
    failures that can still stop at the copy.
    """
    refusals: list[str] = []
    for row in rows:
        if row.action != "take":
            continue
        dst = root / row.path
        ancestors = []
        parent = dst.parent
        while parent != root and parent != parent.parent:
            ancestors.append(parent)
            parent = parent.parent
        if any(a.is_symlink() for a in ancestors):
            refusals.append(f"a directory on the path of {dst} is a symlink")
        elif blocker := next((a for a in reversed(ancestors) if a.exists() and not a.is_dir()), None):
            refusals.append(f"{blocker} is not a directory, so {dst} cannot be written")
        elif refusal := _lite_target_refusal(dst):
            refusals.append(refusal)
        elif command := _lite_shadowing_command(root, row.path):
            # A Claude skill would silently shadow a command of the same name.
            refusals.append(f"{command} would be shadowed by {dst}")
    if refusal := _lite_target_refusal(root / MANIFEST_NAME):
        refusals.append(f"{refusal}, so the baseline cannot be recorded")
    return refusals


def _lite_shadowing_command(root: Path, path: str) -> Path | None:
    """The `.claude/commands/<slug>.md` a lite Claude skill at `path` would shadow, or None.

    A dangling symlink there counts. Only the Claude runtime has commands: a Codex
    skill beside one is not shadowed.
    """
    claude = {local for rel, local in LITE_ADAPTER_INSTALL_PATHS.items() if rel.split("/")[-3] == "claude"}
    if path not in claude:
        return None
    command = root / ".claude" / "commands" / f"{path.split('/')[-2]}.md"
    return command if command.exists() or command.is_symlink() else None


# The file states the main report's exit code counts (`Report.drifted`, `Report.broken`).
_REPORT_FAILING_STATES = frozenset(
    {"differs", "stale", "locally-edited", "stale-and-edited", "unknown-version", "missing-required", "removed"}
)


def _lite_verify(
    root: Path, kit: Path, config: dict, kit_manifest: dict, record: dict, *, install: bool = False
) -> tuple[list[str], list[str]]:
    """adopt.md's *Lite profile* L5, in process: U5 runs it once U4 has recorded
    (#1419), and `--verify-lite` runs it once L4 has (#1420).

    L5 once was two commands whose output its reader judged; this makes that
    judgement. As in the main report run against the kit's manifest, each file's
    state is judged against that manifest and the disk; the record supplies the profile and which skills
    are kept and which files declined. The install must read as a lite install
    with no file state the main report's exit code counts. A kept skill must be on
    disk. Any other `declined` lite file must not be: the Claude skill L3 skipped
    for a kept command, or a file the operator left absent, each named on the
    summary line. Each lite binding must be `kit-current`, `adopter-owned` where
    the record keeps it or where it is a kept command or the Claude skill that
    command replaced, or `missing` where its file is declined and absent.
    With `install`, nothing was ever left absent by a decision: the only
    `declined` lite file that may be off disk is the Claude skill L3 skipped
    for a `.claude/commands/<slug>.md`, and any other is missing.
    Returns the lines to print and the stops.
    """
    from runtime_adapters import compare_adapters

    lines: list[str] = []
    stops: list[str] = []
    report = inspect(root, kit_manifest, config, record)
    raw_kept = record.get("kept") if isinstance(record.get("kept"), list) else []
    kept = {LITE_ADAPTER_INSTALL_PATHS[k] for k in raw_kept if isinstance(k, str) and k in LITE_ADAPTER_INSTALL_PATHS}
    lite = set(_lite_paths(config))
    if report.baseline_profile_mismatch is not None:
        step = "L4" if install else "U4"
        stops.append(f"the record {step} wrote reads {report.baseline_profile_mismatch}, not lite")
    counts: dict[str, int] = {}
    absent_by_decision: set[str] = set()
    settle = (
        "take the kit's copy or settle it with the operator, then re-run L4"
        if install
        else "settle it with the operator, then re-run U4"
    )
    for f in report.files:
        if f.path not in lite:
            if f.state in _REPORT_FAILING_STATES:
                stops.append(f"{f.path} is {f.state}, outside the lite profile — {settle}")
            continue
        counts[f.state] = counts.get(f.state, 0) + 1
        if f.state == "unchanged":
            continue
        on_disk = (root / f.path).exists() or (root / f.path).is_symlink()
        if f.state == "declined" and f.path in kept:
            # A file, or a link to one: a directory or a dangling link in its place is no skill.
            if not (root / f.path).is_file():
                stops.append(f"{f.path} is kept by the record but not a file on disk — {settle}")
            continue
        if f.state == "declined" and not on_disk:
            if install and _lite_shadowing_command(root, f.path) is None:
                stops.append(f"{f.path} is missing — {settle}")
                continue
            absent_by_decision.add(f.path)
            continue
        why = "declined, on disk and not kept" if f.state == "declined" else f.state
        stops.append(f"{f.path} is {why} — {settle}")
    for r in report.dead_registrations:
        stops.append(f"the {r.runtime} registration {r.surface} is {r.state}")
    summary = ", ".join(f"{n} {state}" for state, n in sorted(counts.items())) or "no lite file"
    if absent_by_decision:
        summary += f" (not on disk: {', '.join(sorted(absent_by_decision))})"
    lines.append(f"verify (L5): {'NOT intact' if stops else 'intact for this adoption — lite install'}: {summary}")
    try:
        adapters = compare_adapters(kit, root, profile="lite")
    except ValueError as exc:
        stops.append(f"the adapter report refused: {exc}")
        return _lite_install_line_not_intact(lines), stops
    bad: list[str] = []
    # A kept `.claude/commands/<slug>.md` in place of the lite Claude skill L3
    # skipped for it (#1365): the command and the absent skill both read
    # `adopter-owned`, and L5 accepts both.
    kept_commands: set[str] = set()
    for path in absent_by_decision:
        if command := _lite_shadowing_command(root, path):
            kept_commands |= {path, command.relative_to(root).as_posix()}
    owned_ok = kept | kept_commands
    for status in adapters:
        if status.state in ("kit-current", "outside-profile"):
            continue
        if status.state == "adopter-owned" and status.path in owned_ok:
            continue
        if status.state == "missing" and status.path in absent_by_decision:
            continue
        bad.append(f"adapter {status.path} is {status.state} ({status.detail})")
    current = sum(1 for s in adapters if s.state == "kit-current")
    owned = sum(1 for s in adapters if s.state == "adopter-owned" and s.path in owned_ok)
    lines.append(
        f"verify (L5): adapters {'NOT as L5 expects' if bad else 'as L5 expects'}: {current} kit-current"
        + (f", {owned} adopter-owned and kept" if owned else "")
    )
    if bad:
        lines = _lite_install_line_not_intact(lines)
    return lines, stops + bad


def _lite_install_line_not_intact(lines: list[str]) -> list[str]:
    """The install line once any L5 stop prints, the adapters' included: a run that
    exits 1 never says `intact for this adoption`, for `--verify-lite` and U5 alike."""
    if lines:
        lines[0] = lines[0].replace(
            "verify (L5): intact for this adoption — lite install", "verify (L5): NOT intact", 1
        )
    return lines


def _lite_bullets(lines: list[str]) -> list[str]:
    """A section's bullets, each with its wrapped lines joined and whitespace collapsed."""
    bullets: list[str] = []
    for line in lines:
        if line.startswith("- "):
            bullets.append(line[2:])
        elif line.strip() and bullets:
            bullets[-1] += " " + line.strip()
        elif line.strip():
            bullets.append(line.strip())
    return [" ".join(b.split()) for b in bullets]


def _lite_agents_section(root: Path, kit: Path) -> dict:
    """The `AGENTS.md` section's kit-owned bullets against `adopt.md` L3's (#1409).

    The repository's section stops at its first heading: the repository sources
    under `### session-start` and `### wrap-up` are the repository's and stay.
    Bullets are compared with whitespace collapsed, so a rewrap is not a change.
    """
    try:
        adopt = (kit / LITE_ADOPT_DOC).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return {"status": "unknown", "file": None, "diff": f"cannot read the kit's {LITE_ADOPT_DOC}: {exc}"}
    found = re.search(
        r"^```markdown\n" + re.escape(LITE_AGENTS_HEADING) + r"\n(.*?)^```", adopt, re.MULTILINE | re.DOTALL
    )
    if not found:
        return {"status": "unknown", "file": None, "diff": f"the kit's {LITE_ADOPT_DOC} has no lite section"}
    kit_bullets = _lite_bullets(found.group(1).splitlines())
    for name in ("AGENTS.md", "CLAUDE.md"):
        candidate = root / name
        if not candidate.is_file():
            continue
        try:
            lines = candidate.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        starts = [i for i, line in enumerate(lines) if line.rstrip() == LITE_AGENTS_HEADING]
        if not starts:
            continue
        body: list[str] = []
        for line in lines[starts[0] + 1 :]:
            if re.match(r"#{1,6} ", line):
                break
            body.append(line)
        ours = _lite_bullets(body)
        if ours == kit_bullets:
            return {"status": "match", "file": name, "diff": ""}
        import difflib

        diff = "\n".join(
            difflib.unified_diff(kit_bullets, ours, f"kit ({LITE_ADOPT_DOC} L3)", name, lineterm="", n=0)
        )
        return {"status": "differs", "file": name, "diff": diff}
    return {"status": "missing", "file": None, "diff": ""}


def _lite_changelog(kit: Path, head: str, baseline_commit: str | None) -> dict:
    """The `changelog.d/` fragments the kit wrote after the baseline (#1408).

    Deepens the clone first, which writes only into the kit clone's git
    directory: a `--depth 1` clone has no history, and its range would be empty.
    """
    result: dict = {"base": None, "bound": None, "entries": [], "warnings": []}
    shallow = _git_run(kit, "rev-parse", "--is-shallow-repository")
    if shallow.stdout.strip() == "true":
        deepened = _git_run(kit, "fetch", "-q", "--unshallow", timeout=600)
        if deepened.returncode != 0:
            deepened = _git_run(kit, "fetch", "-q", "--depth=1000", timeout=600)
        if deepened.returncode != 0:
            result["warnings"].append(
                f"cannot deepen the kit clone, so no changelog range is read: {deepened.stderr.strip()}"
            )
            return result
    base = None
    if baseline_commit and _git_run(kit, "merge-base", "--is-ancestor", baseline_commit, head).returncode == 0:
        base, result["bound"] = baseline_commit, "baseline"
    else:
        first = _git_run(kit, "log", "--diff-filter=A", "--format=%H", head, "--", LITE_PROFILE_MARKER)
        firsts = first.stdout.split()
        if not firsts:
            result["warnings"].append("the kit has no lite profile commit, so no changelog range is read")
            return result
        base, result["bound"] = firsts[-1], "lite-profile"
        result["warnings"].append(
            ("the committed baseline names no kit commit" if not baseline_commit
             else f"the baseline's kit commit {baseline_commit[:12]} is not in this kit's history")
            + f"; reading from the lite profile's first commit, {base[:12]}"
        )
    result["base"] = base
    commits = _git_run(kit, "rev-list", f"{base}..{head}", "--", "changelog.d/")
    for commit in commits.stdout.split():
        at = _git_run(kit, "log", "-1", "--format=%h %s", commit).stdout.strip()
        names = _git_run(
            kit, "diff-tree", "-c", "--no-commit-id", "--diff-filter=AMT", "--name-only", "-r", "-z",
            commit, "--", "changelog.d/",
        ).stdout
        for name in [n for n in names.split("\0") if n]:
            if _FRAGMENT.fullmatch(name) and name.isprintable():
                text = _git_run(kit, "show", f"{commit}:{name}").stdout
                result["entries"].append({"commit": at, "path": name, "text": text})
            else:
                result["warnings"].append(
                    f"{name!r} ({at}) is not a changelog.d/<name>.md fragment — read it by hand"
                )
    return result


def _lite_load_config(root: Path) -> dict:
    config_path = root / "config" / "dev-model.yaml"
    if refusal := _config_path_refusal(config_path):
        raise LiteUpgradeStop(refusal)
    try:
        config = load_config(config_path)
    except (OSError, ValueError) as exc:
        raise LiteUpgradeStop(f"cannot read {config_path}: {exc}") from exc
    try:
        profile = profile_of(config)
    except ProfileError as exc:
        raise LiteUpgradeStop(str(exc)) from exc
    if profile != "lite":
        raise LiteUpgradeStop(
            f"profile: {profile} — this is not a lite install; follow upgrade.md's Steps 1-6"
        )
    return config


def _lite_schema_stop(config: dict, kit_manifest: dict) -> str | None:
    raw = get(config, "kit.version", None)
    version = _as_version(raw) if raw is not None else None
    shipped = _as_version(kit_manifest.get("kit_version"))
    if raw is not None and version is None:
        return f"config schema: kit.version is {raw!r}, not an integer"
    if version is None:
        return "config schema: no kit.version — no lite migration is written: stop and tell the operator"
    if shipped is not None and version != shipped:
        return (
            f"config schema: v{version}, the kit ships v{shipped} — no lite migration is "
            "written: stop and tell the operator"
        )
    return None


def _lite_install_config(root: Path) -> dict:
    """The config L3 wrote, read as `_lite_load_config` reads it, with refusals
    that point at the install rather than the upgrade."""
    try:
        return _lite_load_config(root)
    except LiteUpgradeStop as exc:
        if str(exc).startswith("profile: "):
            profile = str(exc).split(" ", 2)[1]
            raise LiteUpgradeStop(
                f"profile: {profile} — config/dev-model.yaml is not the lite config L3 writes: "
                "settle it with the operator (adopt.md L1), then re-run L4"
            ) from exc
        raise


def verify_lite(root: Path, kit: Path, *, out=None) -> int:
    """`--verify-lite`: adopt.md's *Lite profile* L5 after L4 (#1420).

    L5's two commands once read `KIT` and `REPO` from the shell, which a fresh
    shell per command does not carry, and left the judgement to their reader.
    This takes both on the command line and runs the same two checks `_lite_verify` runs for U5, against the record
    L4 wrote in the working tree, and judges them. Exit 0 with two
    `verify (L5):` lines, 1 on a refusal or a stop. Writes nothing.
    """
    out = out or sys.stdout

    def say(line: str = "") -> None:
        print(line, file=out)

    try:
        head = _lite_head(kit)
        if head is None:
            raise LiteUpgradeStop(f"{kit} is not a git checkout — run Step 0's kit block and use the path it printed")
        config = _lite_install_config(root)
        try:
            kit_manifest = json.loads((kit / MANIFEST_NAME).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LiteUpgradeStop(f"cannot read the kit's {MANIFEST_NAME}: {exc}") from exc
        if not isinstance(kit_manifest, dict) or not isinstance(kit_manifest.get("files"), dict):
            raise LiteUpgradeStop(f"the kit's {MANIFEST_NAME} has no files map")
        try:
            record = json.loads((root / MANIFEST_NAME).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            record = None
        # The record L4 wrote from this kit, not one an earlier install or another
        # kit left: every state below is read against it.
        if not _was_written_by_record_install(record) or record.get("kit_commit") != head:
            raise LiteUpgradeStop(
                f"{root / MANIFEST_NAME} is not a record L4 wrote from the kit at {head[:12]} — run L4"
            )
        say(f"kit: {head[:12]}")
        say(f"root: {root}")
        stops: list[str] = []
        # At install the config is the one L3 just wrote, which takes the kit's
        # `kit_version`: a mismatch is a mistake to correct, not a migration.
        raw = get(config, "kit.version", None)
        shipped = kit_manifest.get("kit_version")
        if raw is None or _as_version(raw) is None or _as_version(raw) != _as_version(shipped):
            stops.append(
                f"config schema: kit.version is {raw!r}, the kit ships {shipped!r} — L3 writes the "
                "kit's kit_version: correct config/dev-model.yaml with the operator, then re-run L4"
            )
        try:
            lines, verify_stops = _lite_verify(root, kit, config, kit_manifest, record, install=True)
        except OSError as exc:
            raise LiteUpgradeStop(f"cannot verify the install: {exc}") from exc
    except LiteUpgradeStop as exc:
        say(f"refused: {exc}")
        return 1
    stops += verify_stops
    if stops:
        # The install line says intact only for a run that exits 0: a kit.version stop
        # comes from here, outside `_lite_verify`.
        lines = _lite_install_line_not_intact(lines)
    for line in lines:
        say(line)
    for stop in stops:
        say(f"stop: verify (L5): {stop}")
    return 1 if stops else 0


def upgrade_lite(
    root: Path,
    branch: str,
    *,
    apply: bool = False,
    kit_commit: str | None = None,
    selected: str | None = None,
    take: tuple[str, ...] = (),
    keep: tuple[str, ...] = (),
    leave: tuple[str, ...] = (),
    as_json: bool = False,
    kit: Path = KIT_ROOT,
    out=None,
) -> int:
    """`--upgrade-lite`: read the lite upgrade (U2), or apply it (U4 and U5).

    Exit 0 when nothing stops, 1 on a refusal or stop (nothing written after it),
    2 for a flag the operation cannot act on.
    """
    out = out or sys.stdout

    def say(line: str = "") -> None:
        print(line, file=out)

    try:
        return _upgrade_lite(root, branch, apply, kit_commit, take, keep, leave, as_json, kit, say, selected)
    except LiteUpgradeUsage as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except LiteUpgradeStop as exc:
        # `--json` promises a parseable plan, so its refusal is JSON too.
        say(json.dumps({"refused": str(exc)}) if as_json and not apply else f"refused: {exc}")
        return 1


def _upgrade_lite(root, branch, apply, kit_commit, take, keep, leave, as_json, kit, say, selected) -> int:
    # Flags first: a path that is not a lite file is refused before anything is
    # read, so a near miss (`./docs/...`, a typo) can never be silently skipped
    # and later recorded as declined.
    known = {LITE_ADAPTER_INSTALL_PATHS.get(rel, rel) for rel in LITE_PROFILE_PATHS}
    skills = set(LITE_ADAPTER_INSTALL_PATHS.values())
    for flag, values in (("--take", take), ("--keep", keep), ("--leave-absent", leave)):
        for value in values:
            if value not in known:
                raise LiteUpgradeUsage(
                    f"{flag} {value!r} is not a lite path; the lite paths are: {', '.join(sorted(known))}"
                )
    for value in keep:
        if value not in skills:
            raise LiteUpgradeUsage(f"--keep takes a lite skill path; {value} is a doc, which cannot be kept")
    flagged = [*take, *keep, *leave]
    if twice := sorted({p for p in flagged if flagged.count(p) > 1}):
        raise LiteUpgradeUsage(f"a path is named by more than one decision flag: {', '.join(twice)}")

    current, protected = _lite_target(root, branch)
    # Read mode pins too when given `--kit-commit`: U5 re-reads after U4 against the
    # commit U4 applied, which an origin that moved since must not refuse.
    head, upstream, notes = _upgrade_kit(kit, kit_commit, selected)
    config = _lite_load_config(root)
    try:
        kit_manifest = json.loads((kit / MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LiteUpgradeStop(f"cannot read the kit's {MANIFEST_NAME}: {exc}") from exc
    if not isinstance(kit_manifest, dict) or not isinstance(kit_manifest.get("files"), dict):
        raise LiteUpgradeStop(f"the kit's {MANIFEST_NAME} has no files map")

    stops: list[str] = []
    if schema := _lite_schema_stop(config, kit_manifest):
        stops.append(schema)
    baseline = _committed_install_baseline(root)
    if baseline is None:
        # Never recorded here, and not by adopt.md L4 from this kit either: L4
        # would record the older files under the newer kit's commit (#1320).
        raise LiteUpgradeStop(
            f"no committed {MANIFEST_NAME} written by --record-install at HEAD: this install was "
            "never recorded — stop and ask the operator; do not run adopt.md L4 from this kit"
        )
    baseline_commit = baseline.get("kit_commit") if isinstance(baseline.get("kit_commit"), str) else None
    if baseline.get("kit_commit") is None and not apply:
        stops.append("establish the installed revision in the committed install baseline before upgrading")
    else:
        _check_upgrade_history(kit, head, baseline.get("kit_commit"))
    try:
        report = inspect(root, kit_manifest, config, baseline)
    except OSError as exc:
        raise LiteUpgradeStop(f"cannot read the installed files: {exc}") from exc
    if report.baseline_profile_mismatch is not None:
        stops.append(
            f"the committed baseline was recorded as {report.baseline_profile_mismatch}, "
            "not lite — stop and ask the operator"
        )
    raw_kept = baseline.get("kept") if isinstance(baseline.get("kept"), list) else []
    kept_committed = {k for k in raw_kept if isinstance(k, str) and k in LITE_ADAPTER_INSTALL_PATHS}
    rows = _lite_rows(root, report, _lite_paths(config), kept_committed, set(take), set(keep), set(leave))
    stops += [f"{r.path} is {r.state}: {r.detail}" for r in rows if r.action == "stop"]

    owed = baseline_commit != head
    working = None
    try:
        working = json.loads((root / MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        working = None
    uncommitted = working is not None and working != baseline
    # A record U4 wrote and U6 has not committed: one for this kit, complete, and
    # not the committed one. Owed or not: a `--keep` or `--leave-absent` records
    # when nothing else is owed, and U5 reads this line after it.
    recorded_here = (
        uncommitted
        and isinstance(working, dict)
        and working.get("kit_commit") == head
        and "not_installed" in working
    )

    if apply:
        for note in notes:
            say(note)
        return _lite_apply(root, kit, config, kit_manifest, head, rows, owed or bool(keep or leave), stops, say)

    # adopt.md L5, once U4 has nothing left to do: its record is waiting for U6,
    # or the committed one names the kit and every row is settled. Before that
    # the install is the older kit's, or holds a decision U4 has yet to make,
    # and L5 against this kit would rightly fail (#1419).
    verify_lines: list[str] = []
    settled = all(r.action in ("none", "keep") for r in rows)
    verify_record = working if recorded_here else (baseline if settled and not owed and not uncommitted else None)
    if verify_record is not None:
        try:
            verify_lines, verify_stops = _lite_verify(root, kit, config, kit_manifest, verify_record)
        except OSError as exc:
            raise LiteUpgradeStop(f"cannot verify the install: {exc}") from exc
        stops += [f"verify (L5): {s}" for s in verify_stops]
    elif kit_commit is not None:
        # A pinned read is U5, and U5's exit 0 means L5 passed: one that could
        # not run it says why rather than exiting 0 without it.
        if uncommitted and not recorded_here:
            why = "the working tree holds a record that is not U4's for this kit"
        elif owed:
            why = "the working tree holds no record for this kit — run U4"
        else:
            why = "a row still needs U4"
        stops.append(f"verify (L5): not run — {why}")

    agents = _lite_agents_section(root, kit)
    changelog = _lite_changelog(kit, head, baseline_commit)
    date = _git_run(kit, "log", "-1", "--format=%cs", head).stdout.strip()
    decide = [r for r in rows if r.action == "decide"]
    apply_command = (
        # Quoted: an agent runs this line as printed, and a root with a space or a
        # branch name with a shell metacharacter would otherwise split or run.
        f"uv run {shlex.quote(str(kit / 'scripts' / 'kit_doctor.py'))} --upgrade-lite "
        f"--root {shlex.quote(str(root))} --branch {shlex.quote(current)} "
        f"--apply --kit-commit {head}"
    )
    if as_json:
        say(json.dumps({
            "kit": {"path": str(kit), "commit": head, "date": date, "origin": upstream,
                    "pinned": kit_commit is not None, "notes": notes},
            "target": {"root": str(root), "branch": current, "protected": protected},
            "profile": "lite",
            "baseline": {"kit_commit": baseline_commit, "working_tree_differs": uncommitted},
            "record": "recorded-uncommitted" if recorded_here else ("owed" if owed else "not-owed"),
            "files": [
                {"path": r.path, "state": r.state, "action": r.action, "detail": r.detail,
                 "options": list(r.options)}
                for r in rows
            ],
            "kept": sorted(LITE_ADAPTER_INSTALL_PATHS[k] for k in kept_committed),
            "agents_section": agents,
            "changelog": changelog,
            "verify": {"ran": verify_record is not None, "lines": verify_lines},
            "stops": stops,
            "apply": None if stops else apply_command,
        }, indent=1))
        return 1 if stops else 0

    if selected is not None:
        say(f"kit: {kit} at {head[:12]} ({date}) — a clean clone at the selected commit")
        for note in notes:
            say(f"  {note}")
    elif kit_commit is None:
        say(f"kit: {kit} at {head[:12]} ({date}) — a clean clone, current with its origin")
    else:
        say(f"kit: {kit} at {head[:12]} ({date}) — a clean clone at --kit-commit")
        for note in notes:
            say(f"  {note}")
    protection = (
        "; ".join(f"protected branch {name} ({', '.join(c)})" for name, c in protected.items())
        or "no protected branch named — direct commits"
    )
    say(f"target: {root} on {current} — {protection}")
    say("profile: lite")
    if baseline_commit:
        say(f"baseline (committed): installed from kit {baseline_commit[:12]}")
    else:
        say("baseline (committed): recorded, install provenance unknown — the record is owed")
    if uncommitted and not recorded_here:
        # Only for a record that is not U4's for this kit: on the expected path
        # the record line below says what it is, and "abandoned" read as a
        # warning beside it (#1416).
        say(
            f"  note: the working tree's {MANIFEST_NAME} is not the committed one — an "
            "uncommitted or abandoned record; everything here reads the committed one"
        )
    if recorded_here:
        say(
            f"record: recorded in the working tree for kit {head[:12]}, not committed yet — U6 commits it; "
            "the rows read the committed baseline"
        )
    elif owed:
        say(
            f"record: owed — the committed baseline names {baseline_commit[:12] if baseline_commit else 'no commit'}, "
            f"the kit is at {head[:12]}"
        )
    else:
        say("record: not owed — the committed baseline names the kit's commit")
    say("files:")
    labels = {
        "none": "nothing to do",
        "take": "take the kit's copy",
        "keep": "keep",
        "leave-absent": "leave absent",
        "decide": "decide",
        "stop": "STOP",
    }
    for r in rows:
        detail = f" ({r.detail})" if r.detail else ""
        options = f": {' | '.join(r.options)}" if r.options else ""
        say(f"  {r.state:<17} {r.path} → {labels[r.action]}{detail}{options}")
    say("kept skills (committed baseline):")
    if kept_committed:
        for k in sorted(kept_committed):
            local = LITE_ADAPTER_INSTALL_PATHS[k]
            where = "on disk, kept unless --take" if (root / local).is_file() else "not on disk"
            say(f"  {local} — {where}")
    else:
        say("  none")
    if agents["status"] == "match":
        say(f"AGENTS.md section: {agents['file']}'s kit bullets match the kit's")
    elif agents["status"] == "differs":
        say(f"AGENTS.md section: {agents['file']}'s kit bullets differ from the kit's (- kit, + here):")
        for line in agents["diff"].splitlines():
            say(f"  {line}")
    elif agents["status"] == "missing":
        say(f"AGENTS.md section: no `{LITE_AGENTS_HEADING}` in AGENTS.md or CLAUDE.md")
    else:
        say(f"AGENTS.md section: ⚠ {agents['diff']}")
    if changelog["base"]:
        say(f"changelog: changelog.d/ fragments from {changelog['base'][:12]}..{head[:12]}, newest first:")
        for entry in changelog["entries"]:
            say(f"── {entry['path']} ({entry['commit']})")
            say(entry["text"].rstrip("\n"))
            say()
        if not changelog["entries"]:
            say("  none — no commit in range changed changelog.d/")
    for warning in changelog["warnings"]:
        say(f"  ⚠ changelog: {warning}")
    for line in verify_lines:
        say(line)
    for stop in stops:
        say(f"stop: {stop}")
    if not stops:
        flags = " ".join(f"[{' | '.join(r.options)}]" for r in decide)
        say(f"apply (U4): {apply_command}" + (f" {flags}" if flags else ""))
    return 1 if stops else 0


def _lite_apply(root, kit, config, kit_manifest, head, rows, owed, stops, say) -> int:
    # `owed` is true too when a `--keep` or `--leave-absent` was given: those change
    # only the record, so a run that skipped it would drop the decision and leave
    # the row undecided on every later run.
    from atomic_write import AtomicWriteRefused, stage_text

    for stop in stops:
        say(f"refused: {stop}")
    undecided = [r for r in rows if r.action == "decide"]
    for r in undecided:
        say(f"refused: {r.path} is {r.state} ({r.detail}) — decide it: {' | '.join(r.options)}")
    if stops or undecided:
        say("nothing taken, nothing recorded")
        return 1
    takes = [r for r in rows if r.action == "take"]
    if not takes and not owed:
        # The baseline can name the kit while an interrupted apply's copies sit
        # unstaged: a `--take` of an edited file, copied before the record's write
        # failed. The retry finds that file `unchanged`, so it is staged here too,
        # or U6 reads `nothing to do:` and discards it (adversarial, PR 1551 F1).
        copied = _lite_settled_differing(root, rows)
        if copied:
            say(
                f"nothing to record: the committed baseline names kit {head[:12]} — "
                "stage what an earlier, interrupted apply copied"
            )
            for path in copied:
                say(f"stage: {path}")
            return 0
        say(f"nothing to do: the committed baseline names kit {head[:12]} and every lite file is settled")
        return 0
    refusals = _lite_take_refusals(root, rows)
    if refusals:
        for refusal in refusals:
            say(f"refused: {refusal}")
        say("nothing taken, nothing recorded — settle each refused path with the operator, then re-run")
        return 1
    raw_version = get(config, "kit.version", None)
    version = _as_version(raw_version) if raw_version is not None else None
    if version is None:
        say(f"refused: kit.version is {raw_version!r}, so the baseline cannot be stamped")
        return 1
    # The record's own verdict, predicted before any write: `record_install_manifest`
    # runs on the tree as it will be after the takes, each take's file read as its
    # kit source. A kit clone whose bytes are not its manifest's (a checkout made
    # with `core.autocrlf`, an edited clone), or a lite file the record would refuse,
    # then refuses here with nothing taken, rather than after the copies (#1411).
    kept_sources = frozenset(r.source for r in rows if r.action == "keep")
    sources: dict[str, str] = {}
    predicted_refusals: list[str] = []
    for r in takes:
        try:
            data = (kit / r.source).read_bytes()
            sources[r.source] = data.decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            predicted_refusals.append(f"cannot read the kit's {r.source}: {exc}")
            continue
        digest = hashlib.sha256(data).hexdigest()
        entry = kit_manifest["files"].get(r.source)
        if not isinstance(entry, dict) or entry.get("sha256") != digest:
            predicted_refusals.append(
                f"the kit clone's {r.source} does not match its own {MANIFEST_NAME} (a checkout "
                "made with core.autocrlf, or an edited clone): delete the clone and run Step 0's "
                "kit block again"
            )
    if not predicted_refusals:
        _, predicted = record_install_manifest(
            root, config, version, head, kit_manifest["files"], kept_sources,
            digests={r.source: hashlib.sha256(sources[r.source].encode("utf-8")).hexdigest() for r in takes},
        )
        predicted_refusals += [f"{path} is not the kit's copy and was not kept" for path in predicted]
    if predicted_refusals:
        for refusal in predicted_refusals:
            say(f"refused: {refusal}")
        say(
            "nothing taken, nothing recorded — settle each with the operator (--take, or --keep "
            "for a skill), then re-run"
        )
        return 1
    taken: list[str] = []
    for r in takes:
        dst = root / r.path
        try:
            text = sources[r.source]
            dst.parent.mkdir(parents=True, exist_ok=True)
            stage_text(dst, text, newline="").commit()
        except (OSError, UnicodeDecodeError, AtomicWriteRefused) as exc:
            say(f"stopped: cannot write {dst}: {exc}")
            say(
                f"nothing recorded: the committed baseline still describes the old copies; "
                f"{len(taken)} of {len(takes)} taken — fix the cause and re-run"
            )
            return 1
        taken.append(r.path)
        say(f"took: {r.path}")
    # Checked again on the real tree: the prediction is the guard, this the backstop
    # for a file that changed under the run.
    recorded, unverified = record_install_manifest(
        root, config, version, head, kit_manifest["files"], kept_sources
    )
    if unverified:
        for path in unverified:
            say(f"refused: {path} is not the kit's copy and was not kept")
        say(
            f"not recorded: {MANIFEST_NAME} is unchanged — settle each with the operator "
            "(--take, or --keep for a skill), then re-run"
        )
        return 1
    try:
        stage_text(
            root / MANIFEST_NAME, json.dumps(recorded, indent=2, sort_keys=True) + "\n", newline=""
        ).commit()
    except (OSError, AtomicWriteRefused) as exc:
        say(f"stopped: cannot write {root / MANIFEST_NAME}: {exc}")
        say("not recorded: the baseline is unchanged — fix the cause and re-run")
        return 1
    for r in rows:
        if r.action == "keep":
            say(f"kept: {r.path}")
        elif r.action == "leave-absent":
            say(f"left absent: {r.path}")
    say(f"recorded: {MANIFEST_NAME} for kit {head[:12]}")
    # A file an earlier, interrupted apply already copied is the kit's copy now, so
    # it reads `unchanged` and is not taken again. The record names its new hash all
    # the same, so it is staged when it differs from HEAD, or U6 would commit that
    # hash over the old bytes (#1535). Its content is the kit's, so staging it takes
    # no edit of the repository's own.
    settled = _lite_settled(rows)
    differing = _lite_differing(root, [*taken, *settled, MANIFEST_NAME])
    if differing is not None and not differing:
        # A take that restored the committed bytes, under a baseline that already
        # named the kit: U5's `recorded in the working tree` cannot appear, and U6
        # has nothing to commit.
        say(
            "unchanged against HEAD: the taken files and the record equal the committed ones — "
            "nothing of these for U6 to stage; U3's config and AGENTS.md edits still go in its commit"
        )
        return 0
    for path in [*taken, *_lite_keep_differing(settled, differing), MANIFEST_NAME]:
        say(f"stage: {path}")
    return 0


def _lite_settled(rows) -> list[str]:
    """The rows U4 neither takes nor records anew because the working file is
    already the kit's copy: what an earlier, interrupted apply may have copied."""
    return [r.path for r in rows if r.action == "none" and r.state == "unchanged"]


def _lite_differing(root: Path, paths: list[str]) -> set[str] | None:
    """Which of `paths` differ from HEAD in the working tree, or None when Git
    cannot say. No paths asks nothing: `git status --` alone reads the whole tree."""
    if not paths:
        return set()
    changed = _git_run(root, "status", "--porcelain", "-z", "--untracked-files=all", "--", *paths)
    if changed.returncode != 0:
        return None
    return {entry[3:] for entry in changed.stdout.split("\0") if len(entry) > 3}


def _lite_keep_differing(settled: list[str], differing: set[str] | None) -> list[str]:
    # When Git cannot say, every settled path is staged: adding a file that equals
    # HEAD stages nothing.
    return [path for path in settled if differing is None or path in differing]


def _lite_settled_differing(root: Path, rows) -> list[str]:
    settled = _lite_settled(rows)
    return _lite_keep_differing(settled, _lite_differing(root, settled))


def _stream_aliases_path(stream: object, path: Path) -> bool:
    """True when ``stream``'s current file descriptor is the SAME underlying file as
    ``path`` — same device, same inode, checked with ``os.fstat``/``Path.stat``, not by
    comparing path strings (a relative spelling from the shell's redirect and an
    absolute one this module built can name the same file, and a string compare would
    miss that).

    This is the narrow, correct question, and #464's own fix — a plain ``file=sys.stderr``
    — answered a broader, wrong one: "did this land on stdout". A `2>&1`/`&>` shell
    redirect merges stderr onto the SAME descriptor stdout was already pointed at, so a
    status line moved to stderr still corrupts the file it just wrote, at the identical
    offset-0 mechanism the docstring above describes for stdout. Found live by the
    fallback panel's adversarial lens reviewing that fix, with the merged-stream form of
    the same reproduction command each call site below documents — same
    `JSONDecodeError: Expecting value: line 1 column 1 (char 0)` #464 was filed about, on
    a stream this module had already "fixed".

    Checking `stream.isatty()` instead — the ticket's own second proposed route, refuse
    when stdout is not a tty — was tried first and rejected. Measured, not assumed:
    `isatty()` is `False` for a shell redirect to a file — correctly, that is the
    collision case — but it is ALSO `False` for this module's actual majority caller,
    with no redirect anywhere near the target file. `/adopt` and `/upgrade` run these
    flags agent-driven, and an agent's stdout/stderr are captured by its harness (a pipe,
    same as `subprocess.PIPE`), never a tty, whether or not anything downstream redirects
    to the same file. The two cases this fix needs to TELL APART — "aliases the file just
    written" and "captured but harmless" — collapse to the identical `False` under
    `isatty()`, so gating on it cannot distinguish them: it would have silenced the
    status line for nearly every real invocation to close a hazard that only exists in
    one of the two. This function asks the narrower, precise question instead: a pipe, a
    genuine tty, or a redirect to any OTHER file all compare unequal here and print
    normally; only the exact colliding file suppresses.

    Degrades to ``False`` — print anyway — on any failure to inspect either side:
    ``stream.fileno()`` raises ``io.UnsupportedOperation`` (a subclass of both
    ``OSError`` and ``ValueError``, so both are caught without importing `io` for it) on
    a stream with no real descriptor, e.g. a test harness's in-memory replacement, and
    `path.stat()` can raise `OSError` if the path vanished between the write above and
    this check. Either failure means the question could not be answered, and staying
    silent over an unrelated inspection failure would be a worse defect than printing
    when we did not need to.
    """
    try:
        stream_stat = os.fstat(stream.fileno())
        path_stat = path.stat()
    except (OSError, ValueError):
        return False
    return (stream_stat.st_dev, stream_stat.st_ino) == (path_stat.st_dev, path_stat.st_ino)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report kit installation drift.")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument(
        "--generate-manifest",
        action="store_true",
        help="(kit repo only) hash every kit-owned file and write kit-manifest.json",
    )
    parser.add_argument(
        "--record-install",
        action="store_true",
        help="(adopter) record installed files as the drift baseline, after installing",
    )
    parser.add_argument(
        "--from-kit",
        type=Path,
        default=None,
        help="kit checkout this install came from; its HEAD is stamped as kit_commit",
    )
    parser.add_argument(
        "--keep",
        action="append",
        default=[],
        metavar="SKILL",
        help=(
            "(lite, with --record-install or --upgrade-lite --apply) a lite skill path the "
            "repository kept as its own, such as .claude/skills/review/SKILL.md; repeat for each"
        ),
    )
    parser.add_argument(
        "--upgrade-lite",
        action="store_true",
        help=(
            "(lite, run from the kit clone) read the lite upgrade of --root: file states, "
            "whether the record is owed, the AGENTS.md section and the changelog range; "
            "with --apply, take the kit's copies and record the baseline"
        ),
    )
    parser.add_argument(
        "--verify-lite",
        action="store_true",
        help=(
            "(lite, run from the kit clone) adopt.md L5: judge the lite install at --root "
            "against the record L4 wrote from --from-kit"
        ),
    )
    parser.add_argument(
        "--branch", default=None, help="(--upgrade-lite) the branch --root must have checked out"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="(--upgrade-lite) take the kit's copies and record the new baseline",
    )
    parser.add_argument(
        "--kit-commit",
        default=None,
        help=(
            "(--upgrade-lite) the kit commit the read mode printed and the operator approved: "
            "required with --apply; on a read, pins that commit in place of the freshness check"
        ),
    )
    parser.add_argument(
        "--take",
        action="append",
        default=[],
        metavar="PATH",
        help="(--upgrade-lite --apply) take the kit's copy of an edited, removed or kept lite file",
    )
    parser.add_argument(
        "--leave-absent",
        action="append",
        default=[],
        metavar="PATH",
        help="(--upgrade-lite --apply) leave a removed lite file, or a kept skill gone from disk, absent",
    )
    parser.add_argument(
        "--adapter-report",
        action="store_true",
        help="classify runtime adapters as rendered kit glue, adopter-owned, or missing",
    )
    parser.add_argument(
        "--adapter-source",
        type=Path,
        default=None,
        help="kit checkout whose current renderer and adapter descriptions define expected bytes",
    )
    parser.add_argument(
        "--check-upgrade", metavar="SHA",
        help="check this clone's HEAD against the selected full SHA and the committed install baseline",
    )
    parser.add_argument("--root", type=Path, default=None, help="repo root (default: discovered)")
    parser.add_argument(
        "--manifest", type=Path, default=None, help="manifest to COMPARE against (the kit's)"
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="this repo's own installed-state manifest (default: <root>/kit-manifest.json)",
    )
    args = parser.parse_args(argv)

    lite_only = [
        option
        for option, present in (
            ("--branch", args.branch is not None),
            ("--apply", args.apply),
            ("--kit-commit", args.kit_commit is not None),
            ("--take", bool(args.take)),
            ("--leave-absent", bool(args.leave_absent)),
        )
        if present
    ]
    if args.check_upgrade is not None and not args.upgrade_lite:
        if any(value for key, value in vars(args).items() if key not in ("check_upgrade", "root")):
            parser.error("standalone --check-upgrade takes only --root and the selected SHA")
        if args.root is None or not args.root.is_absolute():
            parser.error("--check-upgrade requires an absolute --root")
        try:
            root = args.root.resolve()
            top = _git_run(root, "rev-parse", "--show-toplevel")
            if top.returncode or Path(top.stdout.strip()).resolve() != root:
                raise LiteUpgradeStop(f"--root must name the top of the adopter checkout: {root}")
            head, _, notes = _upgrade_kit(KIT_ROOT, None, args.check_upgrade)
            baseline = _committed_install_baseline(root)
            _check_upgrade_history(KIT_ROOT, head, baseline.get("kit_commit") if baseline else None)
        except LiteUpgradeStop as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 1
        for note in notes:
            print(note)
        print(f"upgrade checked at {head}")
        return 0
    if args.verify_lite:
        incompatible = [
            option
            for option, present in (
                ("--json", args.json),
                ("--generate-manifest", args.generate_manifest),
                ("--record-install", args.record_install),
                ("--upgrade-lite", args.upgrade_lite),
                ("--keep", bool(args.keep)),
                ("--adapter-report", args.adapter_report),
                ("--adapter-source", args.adapter_source is not None),
                ("--manifest", args.manifest is not None),
                ("--baseline", args.baseline is not None),
                *((option, True) for option in lite_only),
            )
            if present
        ]
        if incompatible:
            parser.error(f"--verify-lite cannot be combined with {', '.join(incompatible)}")
        # Both named on the call, as absolute paths: nothing is carried from an
        # earlier command or read from where this one runs (#1410, #1420).
        if args.root is None or args.from_kit is None:
            parser.error("--verify-lite requires --from-kit and --root")
        for flag, value in (("--from-kit", args.from_kit), ("--root", args.root)):
            if not value.is_absolute():
                parser.error(f"--verify-lite takes an absolute {flag}, not {str(value)!r}")
        return verify_lite(args.root.resolve(), args.from_kit.resolve())
    if args.upgrade_lite:
        incompatible = [
            option
            for option, present in (
                ("--generate-manifest", args.generate_manifest),
                ("--record-install", args.record_install),
                ("--from-kit", args.from_kit is not None),
                ("--adapter-report", args.adapter_report),
                ("--adapter-source", args.adapter_source is not None),
                ("--manifest", args.manifest is not None),
                ("--baseline", args.baseline is not None),
            )
            if present
        ]
        if incompatible:
            parser.error(f"--upgrade-lite cannot be combined with {', '.join(incompatible)}")
        # Both named on every call: the target is never inferred from where the
        # command runs or carried from an earlier one (#1410).
        if args.root is None or args.branch is None:
            parser.error("--upgrade-lite requires --root and --branch")
        # Absolute, so the target never depends on the shell's directory: the
        # doc writes `<root>` out from U1 rather than as `.` or `$REPO` (#536).
        if not args.root.is_absolute():
            parser.error(f"--upgrade-lite takes an absolute --root, not {str(args.root)!r}")
        decisions = bool(args.take or args.keep or args.leave_absent)
        if decisions and not args.apply:
            parser.error("--take, --keep and --leave-absent require --apply")
        if args.check_upgrade is not None and (args.apply or args.kit_commit is not None):
            parser.error("--check-upgrade selects the U2 read; use --kit-commit for U4/U5")
        if args.apply and args.kit_commit is None:
            parser.error("--apply requires --kit-commit, the kit commit the read mode printed")
        if args.apply and args.json:
            parser.error("--json reads the plan; --apply prints what it did")
        return upgrade_lite(
            args.root.resolve(),
            args.branch,
            apply=args.apply,
            kit_commit=args.kit_commit,
            selected=args.check_upgrade,
            take=tuple(args.take),
            keep=tuple(args.keep),
            leave=tuple(args.leave_absent),
            as_json=args.json,
        )
    if lite_only:
        parser.error(f"{', '.join(lite_only)} require --upgrade-lite")

    root = (args.root or repo_root()).resolve()
    manifest_path = args.manifest or (root / MANIFEST_NAME)
    # Defaults to the adopter's OWN manifest, which is what makes `/upgrade`
    # Step 1 (`--manifest <kit clone>/kit-manifest.json`, no other flag) do the
    # three-way split with no change to the command anyone already runs. When
    # neither flag is passed both resolve to the same file — the self-check —
    # and the split correctly reduces to "any mismatch is a local edit".
    baseline_path = args.baseline or (root / MANIFEST_NAME)

    if args.adapter_report:
        from runtime_adapters import (  # noqa: E402
            compare_adapters,
            render_adapter_report,
            report_json,
        )

        incompatible = [
            option
            for option, present in (
                ("--generate-manifest", args.generate_manifest),
                ("--record-install", args.record_install),
                ("--from-kit", args.from_kit is not None),
                ("--keep", bool(args.keep)),
                ("--manifest", args.manifest is not None),
                ("--baseline", args.baseline is not None),
            )
            if present
        ]
        if incompatible:
            parser.error(
                "--adapter-report is a separate informational mode and cannot be "
                f"combined with {', '.join(incompatible)}"
            )
        source_root = (
            args.adapter_source or Path(__file__).resolve().parent.parent
        ).resolve()
        # The profile picks which bindings are expected. A repository with no
        # config is judged as full, which is what this report did before profiles.
        # One whose config path holds something that is not a regular file (a
        # directory, a link that dangles or loops) is refused, as the main report
        # refuses it: `load_config` raises FileNotFoundError for those too, and
        # reading that as "no config" judged a lite repository as full (#1360).
        config_path = root / "config" / "dev-model.yaml"
        if refusal := _config_path_refusal(config_path):
            print(f"error: {refusal}", file=sys.stderr)
            return 2
        try:
            adapter_profile = profile_of(load_config(config_path))
        except FileNotFoundError:
            adapter_profile = "full"
        except (OSError, ValueError) as exc:
            # An unreadable config is an error here as below, not a traceback.
            print(f"error: {exc}", file=sys.stderr)
            return 2
        try:
            adapter_statuses = compare_adapters(source_root, root, profile=adapter_profile)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps({"adapters": report_json(adapter_statuses)}, indent=1))
        else:
            print(render_adapter_report(adapter_statuses))
        return 0

    if args.adapter_source is not None:
        parser.error("--adapter-source requires --adapter-report")
    if args.keep and not args.record_install:
        parser.error("--keep requires --record-install")

    config_path = root / "config" / "dev-model.yaml"
    if refusal := _config_path_refusal(config_path):
        # Refused before `load_config`, which raises FileNotFoundError for it and
        # so earned it the hint below, which is about a config that is absent.
        print(f"error: {refusal}", file=sys.stderr)
        return 2
    try:
        config = load_config(config_path)
    except ValueError as exc:
        # A local config overlay that cannot be applied. Sibling engines already
        # catch ValueError here; this one caught only FileNotFoundError and so
        # tracebacked on it, against the repo's own convention that a config error
        # reports cleanly (panel, adversarial lens).
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        print(
            "hint: a repo with no config/dev-model.yaml predates the config surface "
            "entirely — adopt it with the /adopt skill rather than upgrading.",
            file=sys.stderr,
        )
        return 2
    except OSError as exc:
        # A regular file that cannot be read, such as a permission failure:
        # reported, not a traceback (panel, adversarial lens). A directory or a
        # dangling or looping link in its place never reaches this branch; the
        # check above refuses it (#1360).
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        profile_of(config)
    except ProfileError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.record_install:
        # Before anything else: refuse to overwrite a RELEASE manifest. Checked
        # first because the damage is the write itself, and every later step
        # here (version parse, HEAD resolution, hashing) is wasted if we are
        # about to refuse anyway.
        if baseline_path.is_file():
            try:
                existing = json.loads(baseline_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                # Unreadable is not a release manifest as far as this check can
                # tell, and overwriting a corrupt baseline is the point of
                # re-recording. Fall through.
                existing = None
            if existing is not None and not _was_written_by_record_install(existing):
                print(
                    f"error: {baseline_path} was not written by --record-install "
                    "(it carries no kit_commit key), so it is not an install baseline — "
                    "refusing to overwrite it.",
                    file=sys.stderr,
                )
                print(
                    "hint: in the kit's own checkout you want --generate-manifest. In an "
                    "adopter that copied the kit's manifest in, delete it first: a copied "
                    "release manifest is not a baseline and is already ignored as one.",
                    file=sys.stderr,
                )
                return 2
        # `--keep` names the lite skills the repository kept (#1365): checked
        # before anything is written, since a typo would otherwise leave a kept
        # skill unverified and say nothing about why.
        by_install_path = {local: rel for rel, local in LITE_ADAPTER_INSTALL_PATHS.items()}
        kept_sources: frozenset[str] = frozenset()
        if args.keep:
            if profile_of(config) != "lite":
                print("error: --keep applies only to a lite repository (profile: lite)", file=sys.stderr)
                return 2
            unknown = [path for path in args.keep if path not in by_install_path]
            if unknown:
                print(
                    f"error: --keep takes a lite skill path ({', '.join(sorted(by_install_path))}); "
                    f"not one: {', '.join(unknown)}",
                    file=sys.stderr,
                )
                return 2
            absent = [path for path in args.keep if not (root / path).is_file()]
            if absent:
                print(
                    f"error: --keep names a skill that is not there: {', '.join(absent)}",
                    file=sys.stderr,
                )
                return 2
            kept_sources = frozenset(by_install_path[path] for path in args.keep)
        raw_version = get(config, "kit.version", None)
        version = 2 if raw_version is None else _as_version(raw_version)
        if version is None:
            print(
                f"error: kit.version is {raw_version!r}, expected an unquoted or quoted "
                "integer — refusing to stamp a baseline with a guessed version",
                file=sys.stderr,
            )
            return 2
        kit_commit = _git_head(args.from_kit.resolve()) if args.from_kit else None
        if args.from_kit and kit_commit is None:
            # Refuse rather than silently record null: the operator NAMED a
            # checkout, so a null here would answer a question they explicitly
            # asked, with the one value that means "nobody asked".
            print(
                f"error: cannot resolve HEAD of {args.from_kit} — not a git checkout, "
                "or git is unavailable",
                file=sys.stderr,
            )
            return 2
        source_files: dict | None = None
        if args.from_kit:
            source_manifest = args.from_kit / MANIFEST_NAME
            try:
                parsed_source = json.loads(source_manifest.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as exc:
                # Refuse rather than fall back to recording everything: without
                # this manifest the retained-file check below cannot run, and
                # silently downgrading to the permissive mode is how a retained
                # adopter file gets blessed as kit-installed.
                print(f"error: cannot read {source_manifest}: {exc}", file=sys.stderr)
                return 2
            # TWO checks, and the second is what makes the first safe.
            #
            # Outer: syntactically valid JSON whose top level is anything
            # other than an object — a list, string, number, bool or null — has
            # no `.get`, and AttributeError is not in the `except` above, so the
            # tool tracebacked where every other malformed-input path in this
            # file degrades (CodeRabbit, PR #278). Stated as "not a dict" rather
            # than by example: `isinstance` treats every non-dict alike, so an
            # enumeration here can only go stale or read as exhaustive.
            #
            # Inner: `.get("files")` returns None for a dict with no `files`
            # key, or an explicit `"files": null` — and downstream, **None is
            # the sentinel for "no --from-kit was given"**, which turns
            # verification OFF entirely. The first version of this degrade
            # dropped the `or {}` it replaced and so reopened exactly the hole
            # the flag exists to close: `--from-kit` at a manifest with no
            # `files` key recorded every present kit-owned path as installed
            # from that kit, including a file the adopter had all along, at exit
            # 0 with no warning — which a later run then reports STALE, whose
            # instruction is "replace them, nothing local is lost". Found on a
            # live adopter upgrade, PR in-parallel-oy/cs-toolkit#1835.
            #
            # So once `--from-kit` is given this must be a dict, always. An
            # empty one is the safe value: it matches nothing, so every present
            # file lands in `unverified` and none is blessed.
            raw_source_files = parsed_source.get("files") if isinstance(parsed_source, dict) else None
            source_files = raw_source_files if isinstance(raw_source_files, dict) else {}
        baseline, unverified = record_install_manifest(
            root, config, version, kit_commit, source_files, kept_sources
        )
        try:
            baseline_path.write_text(
                json.dumps(baseline, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
        except OSError as exc:
            # Operator-facing failure, so it reports and exits 2 rather than
            # tracebacking — the convention the config and manifest read paths
            # above already follow (CodeRabbit, PR #278).
            print(f"error: cannot write baseline {baseline_path}: {exc}", file=sys.stderr)
            return 2
        origin = kit_commit[:12] if kit_commit else "unrecorded"
        # Every status/note line below is stderr, not stdout (#464) — but stderr
        # alone is not the guarantee it looks like. `baseline_path` defaults to
        # the same `root/kit-manifest.json` this flag just wrote in full through
        # its own descriptor above, and `--record-install --from-kit <kit> >
        # kit-manifest.json 2>&1` (or `&>`) — merging stderr onto the SAME
        # descriptor as the redirect — reproduces the identical splice the
        # plain-stdout form was filed about (#464), found live by the fallback
        # panel's adversarial lens reviewing that first fix. `_stream_aliases_path`
        # answers the narrower, correct question — does stderr's current
        # descriptor point at the exact file just written — and suppresses ONLY
        # then, rather than gating on `isatty()`, which is `False` for this
        # module's actual majority caller (an agent's captured, non-tty stdio)
        # even with no redirect anywhere near the target — the SAME value it
        # has for the genuine collision, so it cannot tell the two apart: that
        # broader check would silence every one of these lines for nearly every
        # real invocation to close a hazard that only exists on the exact
        # colliding file. See that function's docstring for the mechanism and
        # the rejected alternative in full.
        if not _stream_aliases_path(sys.stderr, baseline_path):
            print(
                f"wrote {baseline_path} ({len(baseline['files'])} installed files, "
                f"kit_version={version}, kit_commit={origin})",
                file=sys.stderr,
            )
            if unverified:
                print(
                    f"note: {len(unverified)} kit-owned path(s) present here do NOT match "
                    f"{args.from_kit}, so they were left OUT of the baseline rather than "
                    "recorded as installed from it — a file this kit did not put there must "
                    "never be reported STALE and replaced. Refresh or reconcile each, then "
                    "re-run:",
                    file=sys.stderr,
                )
                for path in unverified:
                    print(f"  · {path}", file=sys.stderr)
            # The lite skills `--keep` recorded as the repository's own (#1365).
            # Not a partial record, so the exit code stays 0, but named.
            kept = [
                LITE_ADAPTER_INSTALL_PATHS[rel]
                for rel in LITE_ADAPTER_INSTALL_PATHS
                if rel in baseline.get("kept", ())
            ]
            if kept:
                print(
                    "note: these skills, named with --keep, are recorded as the repository's "
                    "own (not installed from the kit) — adopt.md L1 keeps a skill the "
                    "repository already had:",
                    file=sys.stderr,
                )
                for path in kept:
                    print(f"  · {path}", file=sys.stderr)
            if kit_commit is None:
                print(
                    "note: no --from-kit given, so install provenance is unrecorded. Drift is "
                    "still split into stale vs locally-edited (that uses the hashes, not the "
                    "commit); only the 'how far behind upstream' question needs it.",
                    file=sys.stderr,
                )
        # Non-zero when the record is PARTIAL. The baseline was written, so this
        # is not a failure to write — it is "I did not record everything you
        # have", and a caller that reads only the status code would otherwise
        # treat a partial record as a complete one and move on. `/adopt` and
        # `/upgrade` are agent-driven, which is exactly that caller (panel,
        # adversarial lens).
        return 1 if unverified else 0

    if args.generate_manifest:
        # An absent (or explicitly null) kit.version takes the documented
        # default; only a value that is PRESENT and unreadable is refused. The
        # earlier shape defaulted before parsing, so it printed "kit.version is
        # None" for a null key while silently stamping 2 for an absent one —
        # naming the one case that did not error.
        raw_version = get(config, "kit.version", None)
        version = 2 if raw_version is None else _as_version(raw_version)
        if version is None:
            # Refuse rather than guess: a manifest stamped with the wrong
            # kit_version misreports drift for every adopter that reads it.
            print(
                f"error: kit.version is {raw_version!r}, expected an unquoted or quoted "
                "integer — refusing to stamp a manifest with a guessed version",
                file=sys.stderr,
            )
            return 2
        manifest = generate_manifest(root, version)
        # Truncating write, deliberately: #174 carries the decision, the
        # measurements and the objections. Not restated here — every review round
        # so far has found a defect in some version of the argument kept at this
        # site, and an argument that long belongs on the issue.
        #
        # The one local fact: this call is unwrapped and the "wrote ..." line below
        # follows it, so a failure here makes **no claim about damage**. #164's
        # defect was making a FALSE one — it exited 2 saying "no changes applied"
        # over a destroyed document. Recovery is a re-run, plus `git checkout` for
        # a manifest git TRACKS. Tracked is the property that makes that work, not
        # location: `--manifest` and `--root` can both aim at an untracked path,
        # inside the repo or outside it.
        manifest_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        holes = [p for p, e in manifest["files"].items() if e["sha256"] is None]
        # `manifest_path` already carries the JSON — written above, through its
        # own descriptor — so everything below is status, not the artifact.
        # stderr rather than stdout is necessary but not sufficient (#464): the
        # obvious invocation is `kit_doctor.py --generate-manifest >
        # kit-manifest.json`, and moving this print alone off stdout closes
        # exactly that shape — but `... > kit-manifest.json 2>&1` (or `&>`)
        # merges stderr onto the SAME descriptor the redirect opened, and the
        # identical offset-0 splice recurs on a stream this module had already
        # "fixed": reproduced live by the fallback panel's adversarial lens
        # reviewing that first fix, `json.load` raising the identical
        # `JSONDecodeError: Expecting value: line 1 column 1 (char 0)` #464 was
        # filed about. `_stream_aliases_path` closes the actual hazard —
        # whether stderr's current descriptor is the exact file just written —
        # rather than gating on `isatty()`, which is `False` for this module's
        # real majority caller (an agent's captured, non-tty stdio) even absent
        # any redirect — the SAME value as the genuine collision, so it cannot
        # tell the two apart; see that function's docstring for why the
        # broader check was rejected.
        if not _stream_aliases_path(sys.stderr, manifest_path):
            print(
                f"wrote {manifest_path} ({len(manifest['files'])} files, kit_version={version})",
                file=sys.stderr,
            )
            if holes:
                print(
                    f"warning: {len(holes)} listed file(s) absent from this checkout:",
                    file=sys.stderr,
                )
                for h in holes:
                    print(f"  · {h}", file=sys.stderr)
        return 0

    if not manifest_path.is_file():
        print(f"error: manifest not found: {manifest_path}", file=sys.stderr)
        print(
            "hint: copy kit-manifest.json in from the kit release you are comparing against.",
            file=sys.stderr,
        )
        return 2
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        print(f"error: unreadable manifest {manifest_path}: {exc}", file=sys.stderr)
        return 2

    # A baseline is OPTIONAL and its absence is never fatal — an adopter that
    # has never recorded one still gets the pre-#51 report. Unreadable is
    # treated the same as absent rather than as an error, for the same reason:
    # this is a read-only diagnostic, and refusing to run because a
    # supplementary file is malformed would withhold the whole report over the
    # part of it that merely could not be refined. It IS reported, so the
    # degrade is visible rather than silent.
    baseline: dict | None = None
    baseline_is_comparison = baseline_path.resolve() == manifest_path.resolve()
    if baseline_is_comparison:
        # Same file, already read. Re-reading would be a second chance to
        # disagree with itself if it changed underneath us mid-run.
        baseline = manifest
    elif baseline_path.is_file():
        try:
            baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            print(f"warning: unreadable baseline {baseline_path}: {exc}", file=sys.stderr)
    if not isinstance(baseline, dict):
        baseline = None

    report = inspect(
        root, manifest, config, baseline, baseline_is_comparison=baseline_is_comparison
    )

    if args.json:
        print(
            json.dumps(
                {
                    "kit_version_config": report.kit_version_config,
                    "kit_version_manifest": report.kit_version_manifest,
                    # A null parsed value with a non-null raw one means the key
                    # is present but unreadable, which a consumer cannot
                    # otherwise distinguish from an absent version.
                    "kit_version_config_raw": report.kit_version_config_raw,
                    "kit_version_manifest_raw": report.kit_version_manifest_raw,
                    "engines_dir": report.engines_dir,
                    "engines_dir_ok": report.engines_dir_ok,
                    "hooks_installed": report.hooks_installed,
                    # Beside `hooks_installed`, never instead of it: an existing
                    # consumer reading a bool must keep reading a bool, and the
                    # third state (#381) is what it could not previously see.
                    "hooks_state": report.hooks_state,
                    "profile": report.profile,
                    "baseline_profile_mismatch": report.baseline_profile_mismatch,
                    # #379. A consumer cannot derive this from `files`: runtime
                    # registration surfaces are adopter-owned and are in neither
                    # `KIT_OWNED` nor any manifest. The state also carries Codex
                    # semantic mismatches now; a path hash cannot express those.
                    "registrations": [
                        {
                            "runtime": r.runtime,
                            "surface": r.surface,
                            "state": r.state,
                            "detail": r.detail,
                        }
                        for r in report.registrations
                    ],
                    # #255. These files are adopter-owned and therefore cannot
                    # appear on the manifest-backed `files` axis. Their state is
                    # derived from the configured roster and the running doctor's
                    # renderer, and remains advisory rather than an exit gate.
                    "lens_definitions": [
                        {
                            "runtime": d.runtime,
                            "lens": d.lens,
                            "surface": d.surface,
                            "state": d.state,
                            "detail": d.detail,
                        }
                        for d in report.lens_definitions
                    ],
                    "codex_models": report.codex_models,
                    # #1184. Advisory, as `lens_definitions` is: the refusal each
                    # malformed compute map would meet when a prompt is rendered.
                    "compute_problems": report.compute_problems,
                    # #1534. Advisory: why the configured panel has no
                    # credential-free boundary, or null when one is configured.
                    "lens_boundary_problem": report.lens_boundary_problem,
                    "narrative_rendered": report.narrative_rendered,
                    # Both emitted, because a consumer cannot derive either from
                    # `files` alone: an all-`unchanged` report looks identical
                    # whether or not a baseline was consulted, and a null commit
                    # is a legitimate recorded value rather than an absent one.
                    "baseline_trusted": report.baseline_trusted,
                    "baseline_is_comparison": report.baseline_is_comparison,
                    "baseline_kit_commit": report.baseline_kit_commit,
                    # Not derivable from `files` either: a report with no absent
                    # file at all looks identical whether or not the declared
                    # set was available, and a consumer deciding whether to
                    # trust a `declined`/`missing` distinction needs to know.
                    "declared_scope_known": report.declared_scope_known,
                    "files": [
                        {"path": f.path, "role": f.role, "state": f.state, "detail": f.detail}
                        for f in report.files
                    ],
                },
                indent=1,
            )
        )
    else:
        print(render(report))

    if report.kit_version_config is None and report.kit_version_config_raw is not None:
        # Unreadable input, per the exit-code contract above. Reported first so
        # the adopter sees the ⚠ line, then a non-zero status so CI cannot go
        # green on a config this very run called UNREADABLE.
        return 2
    # `dead_registrations` joins the exit code for the reason #379 was filed:
    # the observable for a registration naming a path that is not there is a
    # hook that silently stopped firing, and until now nothing in the kit's own
    # instrument reported it. `broken`, `misconfigured`, and `unreadable` reach
    # here — see `Report.dead_registrations` for why the supported absent and
    # unresolvable states do not. `unverifiable` also reaches this gate: an exact
    # lifecycle command inside an unsupported object shape cannot provide the
    # bounded structural evidence that a `verified` result promises.
    # A profile mismatch reaches the exit code too: every file state above was
    # judged by the config's profile, which is not the one the baseline recorded.
    return (
        1
        if report.drifted
        or report.broken
        or report.dead_registrations
        or report.baseline_profile_mismatch is not None
        else 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
