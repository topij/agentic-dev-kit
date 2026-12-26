# agentic-dev-kit — Living Plan (Handoff)

> **Forward-looking handoff (Principle #1).** Read this at the start of every session
> (`/session-start`); update it on a pull request (`/wrap-up`'s handoff test) when the
> work left something to hand over. This file — not an agent's memory, not a scratch note — is the single
> source of truth for what is in progress and next.
>
> **Why `kit-*.md` and not `handoff.md`:** `docs/handoff.md` is the *skeleton shipped to
> adopters*, rendered from `docs/templates/` by `init.sh`. If this repo pointed its own
> plan at that file, every session block here would ship into adopters' repos and the
> unrendered marker would be gone. An adopter's config uses the plain names; only the
> template repo needs this indirection.
>
> **Workstreams only.** Each open line of work keeps its own entry under
> **Workstreams** at the end of this file — a status line, an owner pointer and its own
> `▶ Next:` — until the operator closes it
> ([#762](https://github.com/topij/agentic-dev-kit/issues/762)). What shipped is not
> restated here: merged pull requests, commits and tracker issues record it, and
> `session-start` reads them first-hand. `wrap-up` edits this file only for what none
> of them holds, and writes no session entry.
>
> The dated session entries above Workstreams are from the earlier layout. They graduate
> to [`kit-handoff-history.md`](kit-handoff-history.md) through the archive sweep
> (`scripts/archive_plan_sessions.py`); the Workstreams section is never swept.

## Session — 2026-10-22 (owned review rounds retire fixture git dirs; workstream tracker pass)

- **Scratch retention:** [#1186](https://github.com/topij/agentic-dev-kit/pull/1186)
  merged as `0b5d226e`. `--finish-review-round` on a verified round no longer keeps it
  for a bare repository, a `--separate-git-dir` target whose `.git` pointer is in the
  round, or a `.git` file that does not start with `gitdir:`. A dependency recorded
  outside the round stays kept; the engine docstring lists the limits, among them a
  decoy in-round pointer (#1189). The age sweep is unchanged.
- **Decided:** the operator chose #997's option A (receipt-owned rounds) and filed option
  B (unowned entries) as #1185. A follow-up ticket was chosen over widening #1186 for
  the sweep suite's own deliberately unprovable fixtures (#1188). The round-2 LOW
  findings were ticketed as #1189 rather than taking a third review round.
- **Review:** a full panel at `82a867e8`, then a dual-lens delta at `49dc15d8`. The PR's
  dispositions record both. `make test` at `49dc15d8`, in
  `.claude/worktrees/owned-round`, on 2026-10-22 printed `5492 passed, 1 skipped` and
  exited 0.
- **Not established:** that a round whose lens ran `test_sweep_scratch.py` can be
  retired. #1186's own round-1 allocation `review-72a279dd…` is still on disk, kept by
  those fixtures (#1188).
- **Tracker pass:** #1079 and #1102 were marked completed and #507 not planned
  (superseded by changelog fragments), each with an evidence comment; #1026 and #1120
  were already complete on 2026-10-21. Filed #1185, #1188 and #1189; added an
  occurrence to #1144.
- Retired workstreams, on the operator's decision because each one's issue is
  complete: Changelog fragments, Record-prose report limits, Panel prompt test
  fixtures, Headless lane manifest refresh.

______________________________________________________________________

> Older session entries (below the live blocks above) live in [`kit-handoff-history.md`](kit-handoff-history.md).
> Continuations are not kept in them: each workstream's next step lives in its entry under "Workstreams".

______________________________________________________________________

## Workstreams

### Review proportionality

**Status:** #927 (`8ea91add`) shipped the computed review class; #934 (`41beacb8`)
added named delta draws; #993 (`2d40c960`) shipped the review round budget.
#1039 (`fa905cd09c950b96fe926ceb21d69ff7c00dea7c`) shipped #585's record-prose
preflight and executed-span guidance on 2026-10-10. The P2 regression the operator
deferred to #1041 shipped in #1044 (`8f41ea42`). #403 was retired as delivered in the 2026-11-13 backlog pass.
#1088 (`2ca8ded9`) exempts pairings moved unchanged, not ones across a heading the
archive sweep rewrites (friction archive; #1139). #1096 (`8beee9a1`) pins its candidate bound
with a positional test.
`pr_watch.py --record-review fallback:delta` refuses a disposition missing a named
lens's `prose-class:` or `safety-critical:` verdict line (#921, in PR #1248).
#1167 (`4248942`) refuses a `--last-reviewed` sha outside the branch (#1166).
**Owner:** [#585](https://github.com/topij/agentic-dev-kit/issues/585); related #666,
and the class's documented limits #928, #929, #930 and #931.

▶ Next: choose the next step with the operator from #585 and the documented limits
#928, #929, #930 and #931.

### Scratch retention

**Status:** `scripts/sweep_scratch.py` and the `scratch:` config block shipped in
#986 (`dff111ae`). Its documented limits are in the engine docstring. #1005 (`f508d220`)
judges root and entry containment by filesystem identity as well as by path string (#1000).
#1034 (`79d33fb9`) preserves unquoted alternate path whitespace and filesystem bytes (#1032). #996 holds the unpinned
guards, wording, and the `.git`-gone exit 2, including the CLI-help follow-up from
#1122. #1122 (`dd089388`) shipped #900: allocated review rounds, prompt enforcement,
explicit retirement and disk/scratch reporting. Retirement retains Git-dependency
protections; #1130 (`d2f40206`) delivered #1127's dependency refresh at retirement time.
#1134 (`b739bc46`) delivered empty-marker handling. #1186 (`0b5d226e`) retires
fixture git dirs in a receipt-owned round (#997, narrowed to rounds), and #1185 has the
age sweep judge them the same way in unowned entries; a nonempty `.git` file that does
not start with `gitdir:` still keeps an unowned entry. #1193 (`043f61f2`) delivered #1186's residual LOWs (#1189),
and #1192 (`5b50b225`) has `test_sweep_scratch.py` remove each test's tree at
teardown (#1188). Not established: that a round in which a lens probes `.git` files can be
retired; triage archived that question without filing on 2026-10-24.
`sweep_scratch.py --disk --json` in the primary checkout at `ef8e4780` on 2026-10-27 listed none of the rounds kept
on 2026-10-22 and 2026-10-23 (`review-72a279dd…` among them).
#1258 (`ef8e4780`) retires each review round of an open session-cleanup inventory
(`--round`) and has `allocate` refuse while an earlier round is unretired (#1254); its
round-3 LOWs are #1259. #1261 (`87a5f18b`) names the differing bound field in an
unavailable inventory's refusal and adds an approved `reconcile` for a changed device
number, under the preconditions in `session-cleanup.md`. It deletes nothing. Retained evidence is discarded by default and retires through
`session_cleanup.py retire-evidence` (#1316; #1256, #1315);
the cross-inventory shared store and a seal byte budget from those tickets were left out of it as secondary, and on 2026-11-13 the operator declined both (#1315); #1256 was retired as delivered by #1316. #1261's review LOWs are #1263. Copies outside every managed root, such as Codex lens trees under
`~/.codex/worktrees`, are invisible to the report (#1255). `state/review-evidence/` retention remains scoped to #861. #1267 (`cfb708db`) shipped #1253's binding of inventories
and receipts to a boot-stable identity. On 2026-10-28, from the primary checkout and with the operator's approval,
every device-renumbered inventory in this repository was reconciled. Rounds `01234b40` (inventory `8cf42b14`) and
`5ced121b` and `e388daaa` (inventory `a5b9c398`) were kept then by `test_panel_prompt.py` fixture leftovers (#1265,
#1279) and, in `5ced121b`, by a lens probe's `.git` file whose `gitdir:` pointer spans lines, which
`_linked_gitdir_reason` keeps on purpose (its comment in `sweep_scratch.py` says why; no open ticket covers it).
#1333 removes the `configured.git` fixture at teardown. On 2026-11-02 all three rounds were already gone from
disk; `session_cleanup.py preview --round` reported each `absent`, marked unverified (its scratch root's identity
no longer matched), and `apply --round`, with the operator's approval, returned `complete: true` for each.
#1319 (`c08a3f56`) retires a round whose scratch root is gone too as `absent`, marked unverified (#1278).
#1321 (`97b1780a`) retires a tracked task worktree nested under the primary checkout (#1307); its delta
review's test-pinning LOWs were #1322, which #1349 delivered. #1323 delivers #1312: it counts only local branches and tags as a retiring worktree's
commit retention, not remote-tracking refs, which `git fetch --prune` can delete. #1312 proposed counting
the refs a fetch refspec maps, which are the ones a prune deletes once the remote has no ref at their
mapped source; the operator chose branches and tags only over that and over counting the unmapped ones,
on 2026-10-31.
**Owner:** [#997](https://github.com/topij/agentic-dev-kit/issues/997),
[#996](https://github.com/topij/agentic-dev-kit/issues/996),
[#861](https://github.com/topij/agentic-dev-kit/issues/861),
[#895](https://github.com/topij/agentic-dev-kit/issues/895),
[#1255](https://github.com/topij/agentic-dev-kit/issues/1255),
[#1259](https://github.com/topij/agentic-dev-kit/issues/1259),
[#1263](https://github.com/topij/agentic-dev-kit/issues/1263),
[#1279](https://github.com/topij/agentic-dev-kit/issues/1279),
[#1280](https://github.com/topij/agentic-dev-kit/issues/1280),
[#1335](https://github.com/topij/agentic-dev-kit/issues/1335).

#1334 delivered #1327's items 1 and 3: `rounds_without_seal` is documented as rounds that recorded no disposition,
and a seal that retains an item refuses, before copying, unless `session.json` can take it. #1442 (`f76c72e`) took
#1335's proposal: `last_result` is stored without the seal copy, so a retaining seal no longer reserves room for one.
On the operator's choice in #1442, a discard-only seal is still not size-checked. What the check still leaves out is
in `check_seal_size`'s docstring in `session_cleanup.py` and in `changelog.d/cleanup-seal-last-result.md`. #1349
added the test of the refusal's count (#1336). Item 2 was #1331's. #1327 was retired as delivered on 2026-11-13.

▶ Next: the operator decides whether #1335 is done; it is still open after #1442 merged.

### Triage engine hardening

**Status:** finalize's commit-step worktree re-check is pinned by a test (#857), and the
*Completed-state retirement* doctrine names each live-mode kill cutpoint (#874), both in
#882. #883 carries its residual points. The engine's worktree guards decide containment by
filesystem identity (#856, in #889). PR #907 applied the shared predicate to
`GitHubForge`’s sweep-cleanup guard (#891), merged on 2026-10-02 as `cb92fd5`. #985
(`6ccc1744`) made `recover` judge a completed state with the session-starting checks
(#859). #1004 (`18bacdc2`) names the failed check in a recovery refusal (#1001) and judges a
completed `test` state as `recover` does (#1002).
The doctrine prescribes the operator’s manual way out of the two-link state (#894),
and an engine-owned rollback waits for a recurrence (#892).
**Owner:**
[#883](https://github.com/topij/agentic-dev-kit/issues/883),
[#892](https://github.com/topij/agentic-dev-kit/issues/892).

▶ Next: #883 — the *Completed-state retirement* doctrine's residual precision points.

### Skills and instruction files

**Status:** #1052 (`f7d8749a`), #1053 (`78d623c3`) and #1054 (`ea4010db`) shipped on
2026-10-11, and #1061 (`367be931`) and #1063 (`ad65e539`) split pr-watch into an entry
and `pr-watch/report-fields.md`. #1069 (`6f543433`) makes an absent reference file
`missing-required`. cs-toolkit runs the skill bindings since in-parallel-oy/cs-toolkit#2632,
and OpenKitchen since topij/OpenKitchen#324 (`cb810b88`). #1074 (`55869a7e`) corrected
`pr-watch/report-fields.md`'s link and tests every relative link under `workflows/*/`.
#1077 (`8bac932`) makes `upgrade.md` Step 4 search for adopter references before
deleting a `kit-retired` command (#1071).
#1097 (`0f8e93f2`) keeps a fence-like line in an HTML block or after a form feed from
hiding later links (#1075), and #1100 (`5d29a75f`) covers #1069's residual LOWs
(#1070).
#1108 (`f066b3ae3d4b902e7c8d30c8ea78eff25d9d7c95`) added the Codex invocation-policy report for #1055.
#1115 (`738d1b2e`) pins the triage split's section placement and summary citations
for #1058, which the 2026-11-13 backlog pass retired as delivered, with #1055. #1132
(`a5ec9c0f594142559bdb47ece083f6133a5efe6e`) delivered #1098's link-check follow-up.
**Owner:** `saved_plans/skills-and-instructions-assessment_2026-10-11.md`.

▶ Next: operator selection after #1132; the previous #1098 implementation step shipped.

### Triage outcome receipts

**Status:** #1111 (`62e0ffaa`) shipped linked-worktree identity and result
dispositions. #1121 merged as `d5129869` on 2026-10-18 (Europe/Helsinki), completing
#1103's receipt follow-up. The receipt contract makes the caller allocate a fresh id and
destination before each engine CLI call, publishes without replacement, and checks
without writing. #1130 (`d2f40206`) delivered #1129: scheduled calls claim a
caller-owned attempt before dispatch, and the final caller check retains direct-call refusals.
The preserved `fabed73e` implementation is design evidence; the
round-3 decision packet and round-4 findings on #1111 explain why receipt clearing
was removed. #1116 carries the identity follow-ups, including the cs-toolkit upgrade's
timeout and report-containment findings.
An adopter's real scheduled runs on 2026-10-23 each wrote a receipt that its wrapper re-checked against the expected
invocation, as read on 2026-10-27 (sources in `saved_plans/adopter-upgrade-prep_2026-10-27.md`). Neither run reached
completed-state retirement.
**Owner:** [#1116](https://github.com/topij/agentic-dev-kit/issues/1116).

▶ Next: verify the documented trusted launcher boundary for the adopter's scheduled calls.

### Shared hook installation

**Status:** #1112 (`aff05641`) stopped `init.sh` run from a linked worktree from writing
the hooks every checkout shares. Its residual LOW findings are recorded on PR #1112's disposition; #1117 was retired on 2026-11-13 under the record route. #990's items 1
(lens definitions rendered for the kit's config) and 3 (migration gaps) are open.
**Owner:** [#990](https://github.com/topij/agentic-dev-kit/issues/990).

▶ Next: none while #990 is held. On 2026-12-04 the operator held #988, #989 and #990 until `topij/OpenKitchen` moves
to lite, after which they are retired (Whole-kit plan, step 8).

### Reviewer measurement

**Status:** #1168 (`e0b6a7b`) tallies reviewer precision from fallback-panel
dispositions. #1169 (`e68871b`), #1179 (`a00eeed`) and #1181 (`a72034b`) ship
`scripts/review_eval.py`, which scores lens and verifier changes against known-bug and
clean cases. #1183 (`901daad`) declares the optional verifier compute key. The
comparison runs are recorded on #1156; making the lens panel the primary reviewer
is #1159. #1156 was retired as delivered on 2026-11-13; #1435 carries its remainder. **Owner:**
[#1435](https://github.com/topij/agentic-dev-kit/issues/1435),
[#1159](https://github.com/topij/agentic-dev-kit/issues/1159). #1191 (`433de2ab`)
delivered #1182.

▶ Next: #1435 — judge the clean-case findings every verifier confirmed (real defect or
false alarm) and grow the case set before ranking verifier tiers.

### Parallel lanes

**Status:** the 2026-10-24 review of the parallel-lane capabilities
(https://claude.ai/artifact/XqWRnuWfgwxTry4k8ZoXoL) ranked the proposals. #1235
(`c37e47b7`) made lane state visible and applied compute tiers; #1236 (`1213e980`) added
the `LANE-TERMINAL:` line and bounded resume; #1237 (`035c07c8`) prescribed file-based
lane messages, granted `git restore` and added `launch_lane.py --ticket`. Operator
decisions on 2026-10-25 that no single PR holds: a resume continues the bound launch
with no new descriptor; `parallel.max_resumes` ships as 1; the lane profile grants
neither `gh pr edit` nor `gh pr comment`; `--ticket` stays. The 2026-11-13 backlog pass retired #514
and #1011 as delivered; whether #564, #628 and #271 are done is the operator's call. Probed at Claude Code 2.1.310 with the
shipped profile under `dontAsk` (stamped in `parallel-headless.md`), compounds of profile-allowed
`git` commands ran and a chain with a refused part was denied whole; the runtime's
read-only class that #628's 2.1.250 denials concern was not re-probed. #1241 took
the first-launch blockers on routes the operator chose on 2026-10-25: a
lane is held to its repository by Git common directory, so a linked worktree can issue
one (#1109); a user-local runtime install is placed on the trusted path by the host,
and the overlay still refuses `parallel.<runtime>_headless_command` (#629);
`dev_session.sh <subcommand> --help` is side-effect free; #454's wider ask was retired as not planned.
Proposals not yet taken: a
documented cloud-session lane route, and standing mandates (#472, which the review
sequences after a terminal state and a cost record). #1173 was retired as delivered by
#1235 on 2026-11-13. #1447 delivered the lane usage report; #1174 retains scheduled-workflow ranking and optional per-lane budgets.
**Owner:** [#1239](https://github.com/topij/agentic-dev-kit/issues/1239),
[#1174](https://github.com/topij/agentic-dev-kit/issues/1174),
[#1242](https://github.com/topij/agentic-dev-kit/issues/1242),
[#1243](https://github.com/topij/agentic-dev-kit/issues/1243),
[#472](https://github.com/topij/agentic-dev-kit/issues/472); the review document above
(a claude.ai link, not in the repository).

▶ Next: choose the next proposal with the operator: the documented cloud-session lane
route or #472's standing mandates. The operator keeps the lane stack (2026-11-25, Whole-kit
plan step 8), and on 2026-11-26 retired #454 as not planned. Smaller follow-ups: #1239, and #1242
together with #1243's items in one PR, so the safety-critical panel runs once.

### Consumer upgrades

**Status:** a read-only upgrade-prep pass for the private adopter, from its installed kit `cd41724b` to `2a8fbb96`,
ran on 2026-10-27. Its notes are local and untracked: `saved_plans/adopter-upgrade-prep_2026-10-27.md`. The
adopter-specific next steps are in its own tracker. cs-toolkit then installed kit `31b7c84f`
(in-parallel-oy/cs-toolkit#2981, 2026-10-27). The operator reported on 2026-10-28 that its cleanup inventories were
reconciled and that `recover` quarantined its stale LIVE triage gate on 2026-10-27. A read-only probe in cs-toolkit's
primary checkout on 2026-10-28, with its installed engine at kit `31b7c84f`, found no LIVE gate, and its completed
LIVE state failing `canonical_state` on its configuration fingerprint (not #1111's repository identity) but passing
`validate_session_state(..., retiring=True)`. That implies, without having been run, that a session-starting entry
there retires it. Its `state-present-held` bundle `6d1168cb…` is keyed to the quarantined gate's digest, so it blocks
nothing while no gate is present. The
scheduled-run findings are on #1116. Separate
adopter decisions: unattended notification delivery, and OpenKitchen, which the operator said on
2026-11-25 can move to lite; it is a full install until then, and an upgrade there waits on that move. The earlier local assessment, `saved_plans/consumer-upgrade-assessment_2026-10-15.md`, predates
these upgrades. cs-toolkit later installed kit `814b01da` (in-parallel-oy/cs-toolkit#3014, merged 2026-10-29), which
contains `dd51941b`, and dropped CodeRabbit as a configured reviewer (in-parallel-oy/cs-toolkit#3020, merged
2026-10-30). Its installed `pr_followup_hook.py` matched kit `69f30eb6` byte for byte on 2026-11-03, so it carries
#1301's no-bot wording.
**Owner:** #1116, #990, #1282.

cs-toolkit then went from kit `1eef1331` to `15ad0f7f` (in-parallel-oy/cs-toolkit#3440, merged 2026-12-25 as `d53330c8`, whose
`kit-manifest.json` records that `kit_commit`). That is an untagged `main` commit after the first tag, `2026-12-23` at
`43c6f743`, which the operator had chosen on 2026-12-21; the pull request's body gives the reason, #1625's cleanup of future-dated rounds.

▶ Next: cut the calendar-named tag D5 in the Whole-kit plan calls for, on the `main` commit that added `changelog.d/step-3d-group-stop-lows.md`, a fragment marked breaking, unless a later tag holds it. No upgrade is due until the operator names one.

### Lite install profile

**Status:** the operator's decisions and the phase 1 probe are #1320's comments of 2026-11-03. Phase 2 added the
lite workflow docs in `docs/agentic-dev-kit/lite/`. Phase 3 is two pull requests: #1358 (the optional risk tier,
the shared clauses worded for both profiles, the two `lite-wrap-up` gaps, executed shell-block tests) and #1359
(the `profile` key, `outside-profile`, the lite adapters, and `adopt.md`'s *Lite profile*). Phase 4's
plugin option was tested on 2026-11-09 and set aside: a plugin's version pin holds per machine, not per
repository (#1320's comment of that date). Phase 4's lite upgrade path is `upgrade.md`'s *Lite profile*, which runs `kit_doctor.py --upgrade-lite` (#1406); the lite-to-full move
was dropped on 2026-11-25 (Whole-kit plan, D4). `topij/home-server` is the first lite
install (topij/home-server#31, first installed at kit `78f10709`); its field reports are #1361 to #1365. The operator chose on
2026-11-05 that lite supports pull-request repositories through `vcs.protected_branch` (#1362).
**Owner:** #1320.

▶ Next: `topij/home-server` ran the lite upgrade by the shell blocks #1406 replaced (topij/home-server#57, merged
2026-11-10), which found #1410, #1408 and #1409. `--upgrade-lite` then ran live in `brain`, `mcp-voice-notes` and
`obsidian-vault-mcp`, `d994f8eb` → `e35380d0` (topij/brain#38, topij/mcp-voice-notes#21 and
topij/obsidian-vault-mcp#34, merged 2026-11-10 and 2026-11-11). Those runs found #1414 to #1419, which
#1421 (`f053066b`) addressed with #1412's U4/U5 wording item; #1412's other items are recorded on PR #1411's disposition; #1412 was retired on 2026-11-13 under the record route. The
same failure #1419 found was in the lite install path, `adopt.md`'s *Lite profile*: #1420 writes its commands with
`<kit>` and `<root>`, and its L5 is `kit_doctor.py --verify-lite`. #1405 stays open for
the full profile's kit block. #1399 gave lite an optional story backlog, `backlog.path` (*Backlog* in
`lite-session-start.md`). Next is the TGuitar pilot, #1400, which
the operator chose over tNote for phase 5 on 2026-11-09. #1381's review rounds
showed that a prose list of config stops does not converge; the findings left open, and a proposed shared validator
for the lite config readers, are on #1368. The parser-based guard on lite docs' links and engine names is #1347.

### Whole-kit plan

**Status:** a whole-kit assessment at `fd12e961` on 2026-11-12 ranks what needs work and proposes an ordered
plan. Step 1a writes D3 into `fallback-review-panel.md` (*LOW findings: delta review or ticket*): a first-occurrence
LOW is recorded on its pull request and not ticketed. The trial ran from 2026-11-13 to 2026-12-13 (step 1a merged
on 2026-11-13 as #1432). Each run of `post-merge-systemize backfill` and the panel doc's `recorded` search was to ticket, with the operator's approval,
each LOW recorded on two or more pull requests or on a safety-critical one and not yet ticketed; what each run found follows. The trial was judged against
the plan's M3 inflow and issues opened per merged pull request, counted as the plan's D3 says (#1584). The first run, due 2026-11-27, ran on 2026-11-29 at `37b5885`. Its `recorded` search was complete and found no LOW still owing a ticket for recurring. It also found the record route used on safety-critical pull requests, which the rule excludes: #1440, #1441, #1442 and #1498, ticketed as #1521, #1522, #1523 and #1524 on 2026-11-30. The second, due 2026-12-11, ran on 2026-12-12 at `e912ef1c` in test mode, and the operator accepted it as that run. Its `recorded` search was complete and found no LOW recorded on two or more pull requests. It also found the record route used on safety-critical #1516, #1528, #1549, #1554 and #1585, ticketed on the operator's approval as #1591, #1592, #1593, #1594 and #1595. #1516 merged before the first run and was missed by it. Both reports are untracked in the primary checkout: `reports/post-merge-systemize_28d_live_2026-11-29.md` and `reports/post-merge-systemize_28d_test_2026-12-12.md`. The third run, due 2026-12-13, ran on 2026-12-17 as the `recorded` search alone, and found no new recurrence or misuse. On 2026-12-18 the operator judged the trial: D3 stays, and `pr_watch --record-review` now refuses a typed disposition line that takes the record route on a safety-critical pull request (#1602). The inputs and the decision are on #1584. While the record route stays, the panel doc's standing run continues: `post-merge-systemize backfill` and the `recorded` search at least every two weeks, from the checkout that holds `operator_logins`. A backfill and a complete `recorded` search ran on 2026-12-22 (UTC) at `0a14816e` in test mode, and found no new recurrence or misuse (`reports/post-merge-systemize_28d_test_2026-12-22.md`, untracked in the primary checkout). On 2026-12-23 the operator accepted it as the run due by 2026-12-26, so the next is due by 2027-01-05. Step 1b, the backlog pass, ran on 2026-11-13 with the operator's
approval of each batch, and each step of the plan names its tickets. Its done-when, no open issue without a priority label, held on 2026-11-13:
`gh issue list --state open --limit 1000 --search '-label:P1 -label:P2 -label:P3'` printed none when the pass ended. The pre-repair S2 evidence is local to the primary checkout,
under `saved_plans/s2-probe-evidence_2026-11-13/`. On 2026-11-17 the operator accepted
step 2a using that baseline, #1450's live lane refusal and cockpit control, and the
valid-input local fixture in place of an exact live replay. The plan's step 2a records the evidence.
Steps 3a, 2e and 2d ran as headless lanes on 2026-11-13, and the operator merged each on 2026-11-14 after its
review rounds: #1440 (3a, `e4a4bd1`), #1441 (2e, `e094cc0`) and #1443 (2d, `52c4cbe`). The operator split #1443:
#1443 covered adoption, #1463 addressed its remaining pinning gaps, and #1464 delivered upgrade pinning for #1445.
After the disposable GitHub App pilot on 2026-11-17, the operator retained D2.
Issue operator-class lanes only. The operator reads and merges their pull requests.
On 2026-11-25 the operator decided D4: the full profile is for this repository and cs-toolkit. The plan's
step 8 lists what that drops and freezes, and its proposed, undecided shape for #1446's ticket queue.
Step 8 also holds a proposal of 2026-12-04, not decided: lite as the one base for both profiles' documents and
configuration.
**Owner:** [`saved_plans/kit-assessment_2026-11-12.md`](../saved_plans/kit-assessment_2026-11-12.md).

On 2026-11-18,
`scripts/dev_session.sh isolated final-launcher-20261118` at
`7c62d5d6d6ee52c2e6d6a20e184edf36d1b14472` completed the disposable-target run:
[App PR #7](https://github.com/topij/devkit-lane-identity-pilot-20261117/pull/7) records the guest
`make test` probes and protected merge refusal. The plan's step 2c links the host/guest
acceptance record and its limits. The model replies were scripted; lane merges remain operator-only.

On 2026-11-19 the operator accepted step 2c for isolated Claude lanes, including
the GitHub CLI controls in #1477 and launcher checks in #1478. Ordinary host lanes remain outside that decision.

Step 3d: every site #1508 named now stops its group through
`lib/subprocess_runner.py`. #1516 added the shared stop and moved `review_eval.py`
onto it, #1519 moved `launch_lane.py`, and PR #1528 moved `runtime_smoke.py` with an
explicit claim per registered group (#1517). #1531 moved `reconcile_sessions.sh` and pinned
`review_eval.py`'s group SIGKILL (#1508's comment of 2026-11-26). PR #1528 took the
runner's carried LOWs except the `/proc` zombie-leader note, which was #1591's. #1532 has the `/proc` observer report unknown on a `hidepid`
mount and on an unreadable `stat` (#1520), and confirm an empty answer with a second
listing (#1529), tested against a stubbed `/proc` only. #1520 stays open for its run on
a Linux host with `/proc` mounted `hidepid=2`, which a macOS checkout cannot do. The
rest of the process-group half was #1591, #1592 and #1601, repaired in one pull request; the Git half's
remainder is #1526 and #1499. The watcher (`_gh`),
`session_cleanup.py`'s `git()`, `sweep_scratch.py`'s Git calls,
`archive_plan_sessions.py`'s recovery-hint reads, `review_eval.py`'s Git calls and
`_run_engine`, `kit_doctor.py`'s `_git_run`, and `lib/triage/`'s `git_output`, sweep
reads, tracked-artifact check and `ps` fallback run through `lib/subprocess_runner.py`
(`run_stdout`, `run_result` for an exit-code answer, `run_bytes` for content), which also
carries the `GIT_*` policy (`without_git_environment`). `lane_usage.py` no longer runs
Git itself: it finds the primary checkout through `state_paths.repo_root.primary_worktree`.
On 2026-11-22 the operator chose to move the callers `run_stdout` fits first, then
extend the runner (#1498) and move the rest. `_git_run` keeps its own environment
(`_git_env()`, which keeps the `GIT_SSH_COMMAND`-style variables `fetch` needs), an empty
stdin and its exit-code-1 answer for a Git that times out or cannot start.
`kit_doctor.py`'s `_git_head`, read only by `--record-install`, and `_git_env`'s
`rev-parse --local-env-vars` still call `subprocess.run` directly. The shell scripts' Git
calls are #1499.
`lib/triage/providers.py`'s injected `subprocess_runner` returns a `CompletedProcess`
on purpose, and the same file runs its own `read-tree`, `cat-file` and `diff --cached`
calls with their own environment. `lib/triage/model.py`'s `_identity_git` keeps `GIT_CONFIG_*`, and the
operator chose on 2026-11-22 to leave it off the runner. #1219's item 1, the per-item timeout, holds on the
runner's `CommandTimedOut`; #1219 stays open for its items 2 and 3
(unpinned guards, untested helpers), which that move did not take. #1486 records the operator's scoped host-sandbox
default for trusted Claude reviews. #1025, worker provisioning for external
contributions and Codex, was completed on 2026-11-21. Lane merges remain operator-only.
On 2026-11-22 the operator closed #1370 (delivered by #1440) and #345 (delivered by
#1441), and narrowed #1371 to its messages-and-prose remainder at P3. The primary
checkout's untracked `config/dev-model.local.yaml` carries `operator_logins: [topij]` under `systemize:` (read on
2026-12-09), so the record route's backfill runs are made from that checkout; the tracked value stays `[]`.

▶ Next: the record route's standing `post-merge-systemize backfill` and `recorded` search, due by 2027-01-05 (status above). In the order the operator chose on 2026-12-09, step 5a's budget half (`config/kit-doc-budgets.yaml`)
and the first tag (D5, step 6a; `2026-12-23`, cut that day) are done, and so is step 3e's triage half (#1171 stays open); next is step 3d's Git half, #1526 and #1499. Not in that order yet:
step 6a's export (#18), and
step 5a's evidence companions, a workflow per pull request. Step 8's ruling 1 was due
for revisit with the D3 judgement; as of 2026-12-18 it had not been revisited. The plan's *Status and re-assessment on
2026-12-21* gives each step's state, proposes where #1590 and step 4 go, and lists the decisions the operator owes.
