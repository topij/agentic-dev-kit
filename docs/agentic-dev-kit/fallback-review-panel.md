# The fallback review panel

The independent review every pull request gets when no third-party review bot
is configured (`review.bots: []`, the shipped default), and what to run when a
configured bot can't review. Read this before running a review at the converged
head of a repo with no bot, whenever `pr_watch` reports a reviewer as
unavailable, and before recording any `fallback:` receipt. How many isolated lenses the review takes is set by the
pull request's class: see *How many lenses*.

This file is **what executes**: the contract, the procedure, the receipt
commands. The measurements behind each rule, and the designs that were tried and
found holed, live in
[`fallback-review-panel-evidence.md`](fallback-review-panel-evidence.md).
Nothing there executes; it exists so a rule is not re-litigated and a buried
design is not re-proposed. You do not need it to run a panel.

**Contract items are named, not numbered.** Cite them by name; the numbers below
are for reading order only and may change (`#167`). Every citation on the kit's
*shipped* surfaces was swept to names when this file was split. This repo's own
narrative logs still carry older numeric citations — records, not instructions —
and some of them no longer resolve to the item they name.

## Before you accept the outage as fixed

**A reviewer's coverage is partly a configuration you chose** — what triggers it,
what it re-reviews, whether it runs at all on a given branch — and every one of
those settings spends whatever budget the reviewer has. So a shortfall that keeps
recurring may be a setting rather than a limit: the reviewer is not failing to
serve this repo, it is serving it in the way it was configured to. Read that
configuration before a recurring shortfall hardens into a standing panel habit.

**This changes nothing about the outage in front of you.** A reviewer that is
down is never a review waiver, and the panel still runs — that rule is not
weakened by anything in this section. What is in question here is only whether
you keep paying for the *same* outage next week.

Everything else in this file, and everything in `review.*` beside it, is
**detection and substitution**: `unavailable_markers`, the pending grace, the
identity trust rules, the lens contract. None of it asks whether the reviewer was
configured to be available in the first place. A shortfall that is really an
unexamined default will otherwise recur forever, with a panel paid each time it
does.

The kit's own repo is the worked example. It ran four sessions and five recorded
occurrences of a rate-limited reviewer — filing tickets, building outage
detection, paying full panels — before anyone read the bot's configuration. There
was none: it had always run on stock defaults, one of which re-reviews on every
push, against a workflow that pushes a new head per fix round. Most of a
one-review-per-hour budget was going to re-reviews of fix rounds while first
passes went unfunded (`#372`).

Two things this does **not** say. It is not a claim that a configured reviewer
makes the panel redundant — this repo's measurements run the other way, and the
bot and the panel keep finding disjoint defects. And it reduces to nothing when
`review.bots` is empty: with no reviewer to configure there is no trigger to
check, and the panel is simply your reviewer rather than a fallback for one.

## When the reviewer answered and the gate cannot see it

Distinct from an outage, and it does **not** call for a panel by itself. Some
reviewers deliver a *clean* verdict as an ordinary comment and create no review
object, so the merge gate — which reads review objects — sees nothing, and a
reviewed head is indistinguishable from an unreviewed one. The engine reports
what it can tell apart as `review_bots.comment_verdicts` and an
`ⓘ review reported:` line.

The symptom to design against is not "the bot is silent". It is **"the bot
answered clearly and the gate cannot see it"** — and the two look nothing alike
to a reader while looking identical to the gate.

When that verdict is what a merge rests on, record it with a source that says
exactly that — `<bot>:comment-verdict`, e.g. `coderabbit:comment-verdict` — and
**no `--lenses`**, because no lens ran. It is not a `fallback:*` literal and must
never be recorded as one: those stand for a substitute pass, and claiming one
here would assert a review that did not happen, which is the one thing a receipt
must never do.

Two things this does not license. It is **not** a way to skip the panel when the
reviewer genuinely did not review — the conjunction behind the report exists
because a rate-limited bot once named the very range it *would have* covered, and
a rule keyed on that alone would have invented evidence. And the report is
deliberately not evidence: keying a merge gate on a reviewer's prose means an
upstream wording change silently decides merges, so the receipt stays the act
that authorizes.

## Why a panel and not a command

`review.fallback_commands.<runtime>` runs the runtime's own review command — in
the cockpit's context. When the cockpit *authored* the diff, that is the author
re-reading their own work. It finds things; it does not find the things the
author is blind to, which are exactly the ones that survive to production.

`safety-critical-changes.md` rule 2 already says a single-lens verdict "is an
incomplete review, not a green light". A single command cannot satisfy a rule
that asks for two disjoint lenses, so the mechanism was violating the doctrine
it was meant to serve. A pull request outside that rule's scope takes one lens
(*How many lenses*), but that lens is still isolated: what a command in the
author's context lacks is independence, whatever the lens count.

**The evidence is disjointness, not volume** — the companion has the measured
case.

## The lenses

Configured in `review.fallback_panel.lenses` — **that is where each lens's
brief lives**, as its `focus`, and it is what you hand the reviewer. Restating
the briefs here would give the kit two copies to drift apart, so this section
describes only what the two shipped lenses are *for*:

- **adversarial** — starts from "this is wrong" and tries to prove it.
- **correctness** — starts from "this works" and asks what it *says*.

They are the two the doctrine names, and they are chosen to overlap as little
as possible. Add or replace lenses for your own risk profile (a data-migration
lens, a performance lens): two disjoint lenses is the safety-critical class's
floor, not its ceiling.

## How many lenses

**A pull request's class sets the count, and the engine computes the class.**
`review.safety_critical_paths` in `config/dev-model.yaml` lists the files
`safety-critical-changes.md` governs. A pull request that changes any path
matching it is **safety-critical**: its review takes both configured lenses,
and rule 2 binds it exactly as before. Any other pull request is **standard**:
its review takes **one isolated lens**. `pr_watch` computes the class from Git,
diffing the head against the pull request's base, and reports it as
`review_class` on every poll. The author does not state it, which is what `#120`'s
constraint asks for: a trigger the author sets is a control the author can opt out
of. That holds for the list, as below, and not for the engine computing the class,
as the end of this paragraph says. For the same reason the list is read as committed at the pull request's base,
so a pull request cannot shorten the list it is classed by, and a pull request
that changes `config/dev-model.yaml` at all is safety-critical: that file
declares the list and points at other gate files. What this does not protect is
the code computing the class, which runs from the checkout like the rest of the
engine: a pull request that changes `pr_watch.py`, or any file on its import path,
is classed by its own version of them (`#928`). Nor does it follow the base branch:
the base commit is the one the forge records for the pull request (`baseRefOid`),
which can trail the branch, so a path added to the list there may not reach a pull
request opened before it (`#929`).

**It fails toward two.** An undeclared, empty or malformed `review.safety_critical_paths`,
or a base and head that Git cannot diff, leaves the pull request unclassed, and an
unclassed pull request is treated as safety-critical. So a repository that never
declares the list owes what it owed before the class existed.

**The full pass** is the review over the whole pull request that its class sets:
the panel for a safety-critical pull request, one isolated lens for a standard one.
An opening review is a full pass. So is the re-run after a fix round that changes
behaviour, until a standard pull request has had two full passes (*Re-running,
and when to stop*).

**Which lens a standard pull request takes is fixed, not chosen per pull
request:** **correctness** when every path it changes is one of `paths.handoff`,
`paths.handoff_history`, `paths.friction_log` and `paths.friction_log_archive`,
and **adversarial** otherwise. The engine cannot verify which lens ran (`--lenses`
stays self-reported, `#32`), so this binds whoever launches it.

**Why rule 2 does not reach a standard pull request.** `safety-critical-changes.md`
applies to behavioral changes in files that gate customer-facing sends,
destructive operations or kill/recovery paths, and rule 2 is headed *Dual-lens
review for customer-facing gates*. A change outside those files is outside its
scope. `#585`'s operator decision of 2026-10-02 sets this, and reads the earlier
counter-examples by class. Workflow documents take one lens as well: the operator
decided that on 2026-10-03, as `#927`'s description records, and declined to keep
two lenses on them until the panel's findings there were measured.

**What the engine enforces, and what it leaves to you.** It refuses
`fallback:lens` on a pull request it does not class standard, and it holds a
composed delta's full parent to the class: two lenses, or a `fallback:lens` pass
on a standard pull request. It also refuses a disposition that takes the record
route on a pull request it does not class standard (*LOW findings: delta review or
ticket*). Everything else here binds whoever runs the review. A
standalone receipt's lens count stays a self-reported claim (`#32`) that the poll
prints and the merge gate does not read, so a one-lens receipt on a
safety-critical pull request still satisfies the gate, flagged. A receipt recorded
with `--route subscription` (*Operator subscription route*) is evidence only while
the pull request still qualifies for that route, and the poll re-checks this every
time. The engine cannot tell what actually ran, though. A review run in the
operator's session and recorded without the flag reads as a review inside a
boundary.

**What the class leaves alone.** No opening review is a delta pass. Operator-merge
still follows `safety-critical-changes.md`. And a single-lens receipt stays
distinguishable on the audit trail from `fallback:panel` and `fallback:delta`.

**The sanctioned single-lens passes each rest on a condition other than the
author's own risk assessment:** a standard pull request's full pass; the **delta pass** for record prose or
a reviewer-marked LOW repair, on a pull request outside the safety-critical class;
the delta pass for any fix round on a standard pull request after its second full
pass; and **Degraded mode** below, where the runtime cannot isolate a reviewer. On a
safety-critical pull request only Degraded mode is left, and it leaves rule 2
unmet, which the pull request must say; that class's record-prose deltas take the
dual form. Running fewer lenses because a change looks smaller is still not on the
list.

## Narrative preflight

Every lens that reviews a change touching any of `paths.handoff`,
`paths.handoff_history`, `paths.friction_log` and `paths.friction_log_archive`
runs the preflight invocation emitted by `<engine-dir>/panel_prompt.py` before
its review and retains the JSON report. That holds for an opening review and for
a delta pass alike: a delta lens runs the invocation its own prompt carries, which
checks the pull request's whole comparison at the delta's head (`#1608`).
A change that also touches other files is checked on
those narrative paths alone, as when a session's handoff edit rides its own
pull request; the report lists the other changed files in `unchecked_paths`,
and they get no preflight check. Assembly pins the candidate's committed checker and
`lib/kitconfig.py` as Git blob IDs and SHA-256 digests. The generated invocation
loads and authenticates those bytes before executing either module in isolated
Python, without checkout import paths or bytecode writes. A supplied review
scratch tree is its execution root. Direct checker CLI use loads local engine
bytes; use the generated invocation for pinned review evidence.

Once started, the checker reads the path declarations and budgets committed at
the base, then checks Git objects at the candidate. Its Git reads disable
replacement objects, grafts, and promisor lazy fetches. Missing objects and Git
versions without `--no-lazy-fetch` support supply unavailable coverage. The
checker writes no state in the supplied tree and performs no network read.

The assembler, generated command, Git, Python, uv, and installed third-party
packages remain trusted execution inputs; pinning repository modules does not
certify that their committed code is safe. The full independent review still
applies. Bootstrap requirements are read from the committed checker's script
metadata. Before the checker starts, `uv run` may access package indexes and
write its dependency cache and isolated environment; it ignores project and uv
configuration discovery. Bootstrap can fail before any JSON report
exists. Retain stdout, stderr and the process exit status; a missing report
supplies unavailable coverage, never a passing or `not-applicable` result.
Apply the unavailable-check rule below before recording review coverage.

A prompt assembled with `--route subscription` forbids network requests, so it
emits the invocation with uv's `--offline` flag. The bootstrap then reads and
writes uv's cache, which sits outside the round, and makes no network request.
That prompt names the invocation as its rule's one exception, and the lens runs
it exactly as emitted (`#1608`). When the cache lacks a requirement, the bootstrap
fails before any report exists. The session that launched the lens then runs the
same invocation without `--offline`, which is how it establishes the unavailable
check.

Its checks cover the configured line budgets and local CommonMark destinations
in changed blocks; closing references in added text, newly formed by deletions,
or candidate commit messages; and the commit identity and calendar date of
recognized verification stamps.
Declare an intended closing reference explicitly with `--allow-close`; quotes,
code spans and negation do not make an unintended closing reference safe.
The guard conservatively pairs each raw closing keyword with the next issue
reference, across intervening text and markup, including heading/list boundaries.
Review each pairing rather than treating a separator as protection from forge
automation; exact intent declarations apply to the reference that was paired.
An exit status alone is not the result: read `status`, `findings`, `unavailable`,
`stamps`, `limits` and `unchecked_paths`. `passed` covers the files in `paths`
alone: with a non-empty `unchecked_paths` it says nothing about those files,
which stay with the full review. `not-applicable` means the comparison touches none of
the narrative paths, and supplies no preflight coverage. An unavailable read
supplies no passing check. Resolve a failed check before recording review
coverage; for an unavailable check, establish it independently and retain the
command and result, or hold the review receipt.

The link check covers destinations the CommonMark parser recognizes; an
unresolved reference is literal text to that parser. It does not fetch external
URLs or verify fragment identifiers or raw HTML destinations. It compares parsed
blocks at the surviving Git coordinates so deletions that activate links or
stamps remain in scope, and checks raw keyword/reference pairings spanning deletion
boundaries to catch newly joined references. A pairing is not reported when
every line it spans moved unchanged, in order, from one contiguous run of lines
the same change deletes from a narrative path, as an archive sweep moves them:
that text is not new. A copy whose source stays, a pairing a move newly joins,
a moved pairing spanning more than 64 lines, a moved pairing whose source is not
among the first 8 unclaimed deleted lines matching its first line, and every
commit message are still checked. Untouched blocks are outside its
scan except that a changed reference definition rechecks the document's links.
Stamp fields use parsed CommonMark inline code spans, including wrapped contents
and alternate backtick delimiters. CommonMark emphasis and link wrappers do not
hide fields; punctuation and case do not hide the `at`, optional `in` and `on`
connectors. Dates may be plain text or code spans and must use `YYYY-MM-DD` with a
valid calendar date. Raw HTML and unrelated connector wording are outside this
scan; fenced, indented and enclosing inline code examples are also outside it.
The reported line identifies the containing
prose block. A stamp can name a valid commit without its command having run or its
result being true.
Historical run records may legitimately name a different revision from the
candidate; the reviewer checks the claim's scope and the independent evidence.
The preflight does not decide whether a file or a sentence is record prose.

The isolated correctness lens still reviews the full diff and commit messages.
It checks **executed spans** at full severity: `▶ Next:` starters and their
continuations, instructions and preconditions wherever they occur in the
narrative, and every commit message. There is one exception, on full and delta
passes alike, and it takes precedence over **Severity and regression**: a lens
does not report a stale or wrong claim in a branch commit message when
`AGENTS.md`, read at the pull request's own base and never at a delta's, says
that a merge lands the title and description instead. A lens that cannot
establish that reports the claim. Everything else in a message is reviewed as
before. The lens does not see the message a squash merge lands. Where the forge
builds that from the pull request's title and description, neither is in the
diff, and an app or a person can edit them after the last receipt. However the
message is composed, whoever merges re-reads it immediately before the merge,
against the rules the repository's `AGENTS.md` sets for one, and makes sure that
it is the text `AGENTS.md` says a merge lands (`#1609`). Nothing outside a
recognized marker is presumed inert. If the lens cannot establish a sentence's
consumers or effects, it treats that sentence as executed prose. The launch
prompt quotes this section rather than accepting an author's claim that the
change is harmless. Apart from that one exception, this is scope guidance, not
reduced coverage or permission to calibrate severity down.

## What compute a lens gets

`review.fallback_panel.lens_compute.<runtime>` sets it, with two independent and
individually optional keys: `model` and `effort`. Set either, both, or neither —
a runtime exposing only one control carries only that key, and omitting a runtime
entirely means its lenses inherit the cockpit session's own compute. That
inheritance is the behaviour that predates the key, so an adopter who never sets
it sees no change.

**A value of another shape is refused, never read as unset** (`#1184`). An absent or
null runtime means inherit. `panel_prompt.py` exits 2 on anything else that is not a map, an
empty string or list and `false` included. It also exits 2 on a key other than `model`
or `effort`, matched case-sensitively, so a typo such as `modle` or `Effort` is not
silently dropped. The same rules hold for `verifier_compute`, which also refuses a
runtime other than `claude` or `codex`, and `kit_doctor.py` reports each map they would
refuse under `compute_problems`, as advice that leaves its exit status alone.

**Each runtime reaches its own key by its own path**, and the key is inert until
that path exists — so if you add a runtime here, give it one.

`scripts/hooks/pr_followup_hook.py` reads `lens_compute.<runtime>` and renders it
into the reminder it fires when a PR is opened or readied. **Which runtime it
reads is passed to it**, `--runtime claude|codex`, by whichever registration
invoked it — `.claude/settings.json` or `.codex/hooks.json`. It reads *only* the
key for that runtime: an absent key yields no clause, and a value written for the
other runtime never leaks into this one's instruction.

**`scripts/panel_prompt.py` reads it too**, twice over: it takes its own
`--runtime` and renders the compute into the launch prompt a lens actually receives
as a `Run at:` line, and with `--agent-definition` it renders the Claude Code agent
definition `.claude/agents/<lens>.md` whose frontmatter is what applies the compute
on that runtime. `.agents/skills/pr-watch/SKILL.md` names `lens_compute.codex` as
well and `.claude/skills/pr-watch/SKILL.md` names the agent definitions, each rendered from
its template under `scripts/lib/adapter_templates/`; `init.sh` seeds the definitions,
and `kit_doctor.py` tracks the hook partly because of this key. Anything changing the
key's meaning has to move all of them together.

Two corrections are recorded here rather than made silently, because the second is
worse than the first:

1. This paragraph used to say **no Python or shell reads the Codex key** and told
   you not to look in the hook for a non-Claude key. `#301` wiring the hook onto
   Codex made that false.
2. The rewrite that fixed (1) said the key then had **two** consumers and that (1)
   had been true until `#301`. Both wrong: `panel_prompt.py` has read
   `lens_compute.<runtime>` since `#219` (2026-08-02), three days earlier, so the
   original claim was already false before the hook existed — and the repo's own
   friction log had recorded that this file never mentions `panel_prompt.py` the
   day before the rewrite.

The lesson is cheap to state and was expensive twice: **enumerate the consumers,
never count them.** A number beside a list is the thing that goes stale, and a
correction asserting a new number is how a stale claim gets replaced by a fresh
wrong one.

**Which of that is a control and which is a suggestion is declared per key, per
runtime** (`#255`), from live probes of the pinned clients — Claude Code 2.1.247 and
codex-cli 0.149.1 on 2026-08-27, recorded with their commands and observer fields in
`saved_plans/capability-tier-calibration-live-validation_2026-08-27.md`. The `Run
at:` line in the prompt is a **restatement on both runtimes**: it names the value and
its carrier and enforces nothing. The carriers are:

- **Claude, `model`** — mechanical. The delegation tool's `model` parameter applies
  it, and so does the frontmatter of `.claude/agents/<lens>.md`; the parameter
  overrides the definition when both are given. The runtime's session transcript
  reads the resolved model id back.
- **Claude, `effort`** — mechanical **through the agent definition only**. The
  delegation tool has no effort parameter, so a lens launched as a plain subagent
  inherits the cockpit's effort and the key is advisory there. Launch the agent
  named after the lens; `panel_prompt.py --lens <lens> --agent-definition` renders it
  from config and refuses a level the runtime would silently drop — probed, a
  definition carrying an invalid level ran at the parent's effort and logged the
  rejection only under `--debug`. The runtime lists `.claude/agents/` at session
  start and not from an untrusted worktree (`--setting-sources ""`); a definition
  written mid-session was not launchable in the turn it was written and appeared in
  the roster later, so count on a seeded one from the next session.
- **Codex, `effort`** — mechanical on the `codex exec` argv as
  `-c model_reasoning_effort=<level>`, read back from the runtime's rollout
  `turn_context`. A misspelled `-c` *key* is accepted silently at exit 0 and the lens
  runs at the config default, so copy the key exactly; an invalid *level* is refused
  by the API at exit 1.
- **Codex, `model`** — mechanical when set (`-m <model>`). An omitted model
  inherits the user's configured model; an explicit model selects reviewer compute
  independently of the cockpit.

**A receipt records what ran, never what was requested.** A lens launched as a plain
Claude subagent ran at the cockpit's effort whatever the prompt said; a Codex lens
launched without the `-c` argv ran at the user's config. Do not record a receipt that
implies a level was enforced by the line that only restated it.

**Upgrading an existing install does not add this key.** `init.sh` writes the
whole `fallback_panel` block only when the block is absent, so a repo that
configured a panel before `lens_compute` existed keeps its current block and
silently keeps inheriting the cockpit's compute. That is the safe direction — no
migration rewrites a config you tuned — but it means you add `lens_compute` by
hand. Fresh installs get it.

**A lens does not need the judgment tier.** The measurement, and two cautions
before you copy its numbers, are in the companion.

**Where a reviewer eval exists, a change to `lens_compute` or to a lens's `focus`
carries its score.** The kit's own repository keeps one, which is not installed,
because its cases are shas in the kit's history. There, run it on both sides of the
change, under each runtime whose key or lens it touches, and put both results in the
pull request, each stamped with the runtime, the lens command, the kit revision and the
date. Keep the change only when confirmed hits hold or rise and candidate false alarms,
read, do not rise. The score covers the case set and nothing outside it (`#1156`).

### Upgrading a model or following an alias change

Run `<engine-dir>/kit_doctor.py` (or `--json`) on the machine that runs Codex.
Its advisory `codex_models` report reads `$CODEX_HOME/models_cache.json`, defaulting
to `~/.codex/models_cache.json`. It checks explicit Codex model pins in
`review.fallback_panel.lens_compute` and `review.fallback_panel.verifier_compute`.
Tier mappings remain advisory guidance and are not read by this check.
Missing or unreadable caches are
reported as skipped or unavailable; no advisory changes the doctor's exit status.

A missing slug means missing from that cache, not proven unavailable at the
service. Newer candidates are a naming heuristic: numeric `gpt-<version>` names
with the same suffix family, such as `-sol`, compare by numeric components.
Aliases and unfamiliar formats are not ranked; a different family is not an
upgrade recommendation. Refresh the cache through Codex and confirm client and
account access before changing a pin. The doctor neither refreshes the cache nor
changes configuration.

For a deliberate upgrade, preserve the old configuration and resolved model/effort
from retained runtime evidence, then change the model id or alias in
`config/dev-model.yaml`. Include `models.runtime_mappings.<runtime>` wherever the
workflow uses that tier; those mappings are advisory unless the launch actually
applies them. Check verifier settings too when the reviewer upgrade includes it.
Regenerate affected Claude lens definitions through `panel_prompt.py` as described
above, and read back the actual model and effort from each runtime's launch evidence.

In the kit repository, follow the
[kit-only evaluation guide](https://github.com/topij/agentic-dev-kit/tree/main/docs/agentic-dev-kit/review-eval)
at the old and candidate settings for both Codex and Claude, using the same cases and lens/verifier commands
apart from the intended compute change. Record the commands, runtime, resolved
model/effort, case selection, revision SHA and date with both scores in the PR.
Read the findings: citation-proxy hits alone do not establish detection, and a
finding on a nominally clean case may be a real defect. Keep the upgrade only if
confirmed hits hold or rise and the read false alarms do not rise. Preserve raw
reports, verifier results and any interrupted-run limits. An adopter without the
kit's history-based eval uses its own representative case set and records that
limitation rather than claiming the kit's result.

Apply the same procedure when a Claude alias (including
`models.runtime_mappings.claude.expensive: fable`) resolves differently, even if
configuration text did not change. Compare resolved ids in retained runtime evidence;
the Codex cache check cannot detect Claude alias changes. Preserve the previous
resolved id and reports before refreshing the baseline; if the old model cannot
be rerun, use retained comparable evidence and state the gap. Reuse completed,
applicable comparisons rather than repeat them merely to document the procedure:
[#1206](https://github.com/topij/agentic-dev-kit/pull/1206) retains the Sol upgrade
assessment and its limits; [#1209](https://github.com/topij/agentic-dev-kit/pull/1209)
added evidence retention to session cleanup, which
[#1316](https://github.com/topij/agentic-dev-kit/pull/1316) made an exception to
discard by default. Neither establishes an
unmeasured Claude comparison.

## The contract every lens gets

These are why the panel works. Drop any of them and it degrades toward the
author re-reading their own diff. **Cite them by name, never by number.**

1. **Fresh context.** A lens that watched the change being written inherits the
   author's model of it, including the wrong parts.
2. **No framing.** Give the raw diff. Do not tell the lens what the change is
   *for*, what you already fixed, or what you think is risky. That is the
   anchoring the panel exists to escape.
3. **Not the author.** Say it did not write the code. Cheap, and it measurably
   changes what a lens is willing to call wrong.
4. **Execute, don't only read.** Use the cockpit's established execution boundary from the
   first command, following *Credential-free reviewer execution*. Report any
   command outside it and stop if the boundary is unavailable. On the *Operator
   subscription route* there is no boundary. Follow the rules your prompt states
   for that route instead. The highest-value findings came from *running*
   the changed paths against hostile input, not from reading them. A guard was
   dead code for the exact bot it was written for, because that bot reports a
   zero timestamp — no amount of re-reading surfaced it; one live poll did.

   Keep verification foregrounded and actively poll yielded tool sessions to a
   terminal result. Before returning, finish or stop your own verification
   processes and retain their output and exit status. Always return a terminal
   review report, including when verification failed or was interrupted; identify
   incomplete commands and verification limits instead of reporting a clean pass.
   A running-session handle, a progress update, or silence is not that report.
5. **Mutation-test new branches.** Break the new behaviour deliberately and
   confirm a test fails. Repeatedly, properties were *named* by a test and
   pinned by nothing — hardwiring a branch to a constant still passed the whole
   suite.

   **Prove the mutation landed before testing it.** Save the original target
   bytes from the reviewed revision, apply the edit in your private copy, then
   re-read the target and retain its diff against those original bytes. Verify
   that the diff changes the intended behaviour: an edit command succeeding, or
   an unrelated change producing a non-empty diff, is not enough. An empty or
   unexpected diff means the intended mutation was not applied; repair the
   mutation setup before interpreting test output as a kill or a survival.

   After each mutation case, restore the original target bytes and verify byte
   equality before starting another case or running the unmutated suite. Include
   the mutation diff, test command and result, and restoration evidence in your
   report. A failed restoration leaves verification incomplete; do not use the
   contaminated copy for subsequent evidence.

   **Beware false kills.** If your repo has a checksum/drift test over the files
   you are mutating (this kit has one: `kit_doctor`'s self-check), *every*
   mutation fails it regardless of behaviour, and a whole run can report 100%
   killed while nothing behavioural caught anything — the companion has the
   measured case.

   **So exclude your repo's drift test before believing a kill** — by node id, by
   marker, by whatever your suite supports. In *this kit's own* repo that test
   carries a `driftcheck` marker, so the invocation is:

   ```
   pytest -m 'not driftcheck'        # in this repo: make mutation-test
   ```

   That marker is this repo's implementation, not a property of your repo. If you
   vendored these tests, check before relying on it: the marker and the conftest
   that registers it live under the tests directory, which **is** tracked by
   `kit-manifest.json` (#493) — but only for a repo that vendored it. An `/upgrade`
   refreshes those files if you did; if you declined the test directory, you still
   have neither the marker nor the conftest, and this page is all you get.

   **Check that the exclusion excluded something.** An `-m` expression naming a
   marker no test carries deselects nothing and warns about nothing — you get a
   normal-looking green run with the drift test still in it. Confirm the run
   reports a `deselected` count, or skip the marker and name the test outright
   with `--deselect <nodeid>`.

   **Regenerating the manifest instead is not the recommended route.** Both
   routes end in a green run for a surviving mutant; only deselection leaves on
   screen which tests that green was made of (`#112`). The companion has the
   full argument.

   **The rule none of this depends on: a kill is only a kill if a test that
   asserts behaviour is the thing that failed.** Check *which* test failed, not
   how many — a test comparing stored text is no more evidence than a test
   comparing stored hashes.
6. **Report, don't fix.** A lens that edits loses the disjointness: it starts
   defending its own changes on the next round.
7. **No writes in the tree you were given.** Mutate in an isolated copy of the
   repo under review, never the shared tree. Mutation testing needs temporary
   writes, and lenses run concurrently — one lens's mutations can appear to
   another as an external process corrupting the repo, and the companion has the
   occasion this was discovered on, where one lens nearly destroyed live work.
   For writable Git operations, make an independent clone with
   `git clone --no-hardlinks --no-local --no-checkout --origin origin` in the
   sanitized subshell below, then remove its `origin`
   before checking out the reviewed commit. Never use `cp -R` (or another directory
   copier) on a linked worktree: its `.git` is a gitfile pointing at the source's
   administration, so refs, worktree registration and hooks can still be shared.
   Adding another worktree of the handed repository also shares administration.

   Bind `REVIEW_SOURCE` to the absolute handed-tree path, `REVIEW_COPY` to a fresh
   absolute path beside it inside the allocated round, and `REVIEW_HEAD` to the
   full reviewed commit SHA. Run this recipe, stopping if any command fails:

   <!-- reviewer-writable-clone:begin -->
   ```sh
   (
     set -eu
     unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR \
       GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_NAMESPACE \
       GIT_CONFIG GIT_CONFIG_PARAMETERS GIT_CONFIG_COUNT GIT_IMPLICIT_WORK_TREE \
       GIT_GRAFT_FILE GIT_NO_REPLACE_OBJECTS GIT_REPLACE_REF_BASE GIT_PREFIX \
       GIT_SHALLOW_FILE GIT_QUARANTINE_PATH
     git clone --no-hardlinks --no-local --no-checkout --origin origin -- "${REVIEW_SOURCE:?}" "${REVIEW_COPY:?}"
     git -C "$REVIEW_COPY" remote remove origin
     git -C "$REVIEW_COPY" checkout --detach "${REVIEW_HEAD:?}"
     # Run private-copy Git operations and verification here, before leaving this subshell.
   )
   ```
   <!-- reviewer-writable-clone:end -->

   Keep later private-copy Git operations and verification in this sanitized
   subshell; a new shell must repeat the `unset` block first. An inherited
   `GIT_DIR` overrides `git -C`, and object/index routing variables can also send
   writes back into the handed repository. `--origin origin` overrides an
   inherited `clone.defaultRemoteName`, so the removal names the remote created.
   `--no-local` also avoids inheriting source object alternates; removing `origin`
   avoids leaving a push destination back to the handed tree. Do not add `--shared`
   or `--reference`. If the commit is unavailable, stop and obtain it only in your
   private clone. An archive without Git metadata remains suitable for file-only
   probes; do not copy a `.git` file or directory into it. Leave the handed tree
   and its Git administration unchanged. This recipe separates Git storage; it
   does not isolate credentials or configuration read from Git config files.

   A runtime may hand a lens the live checkout, or a worktree holding somebody's
   in-progress work — on this repo `dev_session.sh` builds lanes with
   `git worktree add -b`, so "this is a linked worktree" does not mean "this is
   disposable". No git command answers *is this tree mine*; that is the
   launcher's knowledge, not yours. So do not re-point, detach, check out or edit
   what you were given — and do not put your scratch inside it either: a
   *relative* extract path lands in the repo root, where it sits untracked until
   some later `git add -A` commits it. Use an absolute path outside the given
   tree.
8. **Attestation.** Attest to the above in your report — name the scratch path
   you used, and give `git status --short` for the tree you were handed. Be
   precise about what that proves: it catches the untracked-scratch case above,
   and it does **not** catch a detach at the reviewed sha, which changes no byte
   and no HEAD. It is evidence for one of the two failures, not both (`#136`).
9. **Scratch namespace.** Isolating the repo does not isolate the scratch path.
   Two lenses with their own worktrees both put mutation copies under one shared
   scratch root, both reached for `mut/`, and one reported having deleted the
   other's (`#136`). Namespace by **lens and revision** —
   `mut-adversarial-<short-sha>/` — not by lens alone, or the panel's own re-run
   collides with your previous round's copy at a different head (`#75`). **Reach
   that namespace by creating a fresh path, never by removing and recreating one**:
   the lens-and-revision namespace already guarantees the path is unused, a removal
   is the only route by which one lens deletes another's copy, and a sandbox
   refusing `rm -rf` is refusing the wrong route rather than blocking you. If a
   file changes underneath you, rule out a colliding lens, then treat it as a
   finding: `#136` exists *because* a lens reported it, and a change that writes
   into the tree looks identical.

   **Create those copies inside the allocated review round that holds the tree
   you were handed**, beside it as `<round>/mut-<lens>-<short-sha>/`. Keep private
   environments and caches there too. Never use the system temp directory itself
   (`/tmp`, `/private/tmp`, `$TMPDIR`) as a review root. The cockpit allocates the
   round through `session_cleanup.py allocate` when `scratch.session_registry` is
   configured, or standalone `sweep_scratch.py --create-review-round` otherwise;
   both use the sweeper's allocation receipt. `panel_prompt.py`
   requires a supplied lens tree inside that allocation under `scratch.roots`.
   If the runtime gives you a different tree, stop and report it rather than
   creating unmanaged copies elsewhere. Before retiring the round, the cockpit posts
   one typed disposition line per finding on the PR (`--record-review --disposition`).
   That comment does not carry a lens's full report or its mutation and
   restoration logs. Those are discarded with the round unless a named unfinished
   task needs them (#1256).

   The wording above was already right and a lens still hit the refusal —
   round 2 of `#459`'s panel recorded one (the correctness lens, worked around
   by the fresh-path rule); round 1 explicitly recorded none, so this was not
   every round, but it recurred after the wording already existed. A lens
   meets the `rm -rf` refusal before it reads this far into a contract
   quoted at the very end of its prompt. The gap was carrier, not wording
   (`#469`), so `panel_prompt.py` now also states the fresh-path rule once,
   early, beside the tree it hands each lens — ahead of the full contract
   below, not instead of it.
10. **Right revision.** Assume the worktree points at the wrong ref. A lens that
    does not check would review an empty diff and report all-clear — the worst
    failure available to a review mechanism, and reason enough on its own.
    (`#75` and `#163` hold the occurrence data; read it there rather than
    restating a figure here. **Those tallies are approximate** — counted by hand,
    counting different populations, and two of them do not reconcile. The
    companion has that account.)

    So the launch prompt names the **repo, the branch and the head sha**, and
    never claims isolation has been arranged unless that was confirmed — one
    prompt asserted "you are in an isolated worktree of that repo" and was wrong.
    Diff against the named sha, not `HEAD`:

    ```sh
    git diff <base>...<sha>
    git show <sha>:<path>
    ```

    Both work from a wrong-ref worktree with no copy and no write access, because
    it shares the object database with the checkout it was made from. A branch
    name resolves there too; the reason to pin the **sha** is that a branch
    *moves*, so a stale copy of the right branch passes silently (`#75`).

    Three things the sha alone does not settle. Each says what has to be true
    rather than which command gets you there: what an invocation actually does
    here depends on how your runtime built the tree, so establish and report your
    own route.

    - **A writable tree**, which mutation testing needs, has to be a copy you
      made. Use **No writes in the tree you were given**'s independent-clone
      recipe for Git operations, or extract an archive without Git metadata for
      file-only probes. If your sandbox refuses
      every route, report mutation testing as **not performed** rather than
      skipping it quietly: **Mutation-test new branches** is then unmet and the
      cockpit needs to know.
    - **`<base>` has to be current.** A stale base yields a large, non-empty,
      wrong diff that satisfies every other check here. Establish it against the
      *remote*, not against your local ref — and note that an ancestry test does
      not do this, since a stale base is still an ancestor. Say in your report how
      you established it.
    - **An unreachable sha does not tell you why it is unreachable.** A shallow or
      partial clone of the *right* repo merely lacks the object; a tree of the
      *wrong* repo never had it — the OpenKitchen case, where both lenses got the
      *kit* while reviewing the *adopter*, and both fetched the real target.
      Comparing your remote's URL against the target distinguishes them. Either
      way, bring the objects into a copy you made instead of fetching into the
      tree you were handed: a fetch writes refs, and that tree is not yours.

    Which of these a sandbox permits is **not** doctrine: it varies by runtime and
    has flipped between panels here. Establish what yours allows, and report it.
11. **Verified clean.** State what was verified clean, and how. Absence of
    findings is only evidence if you know what was actually checked.
12. **Severity and regression.** Give every finding a severity and say whether it
    is a regression. The stopping section below disposes of findings by both, so a
    lens that reports neither leaves that gate with nothing to read and everything
    gets filed by default. *Regression* means the change is worse at something than
    what it replaced; *imprecision* means it is right but overstated, miscounted, or
    loosely worded. When you cannot tell, say regression — the reviewer is the
    only party here with no stake in the cheaper answer. A factually false claim,
    including a self-referential figure that cannot have a correct value, is a
    regression for this contract even when it narrates earlier work. It cannot
    take the logged-imprecision route. If evidence contradicts a claim labelled
    imprecision, the cockpit returns that evidence to the reviewer for a corrected
    label; it does not relabel the finding itself or record coverage while the
    contradiction remains. A false record claim is deleted or shortened, with
    the resulting delta reviewed under the existing severity and scope rules.
    Line wrapping and line length are not findings unless the repository declares
    a width and checks it. A line break that changes what renders, such as a split
    list item, code span or table row, or what a checker matches, is reported as
    that defect.
13. **Report what you reviewed, first** — required, and not as a closing note.
    Give the repo path; the `HEAD` you were **actually placed at**, which is the
    only one of these that observes your environment, since the sha you were
    handed is already in your prompt and echoing it back proves nothing (the found
    HEAD is what produced every occurrence record on `#75` and `#163`); the sha you
    reviewed, with its diffstat; how you established that `<base>` is current;
    which routes your sandbox allowed **and refused**, the refusals being the half
    that otherwise goes unrecorded anywhere; and **Attestation**'s report — your
    scratch path, or that you wrote nothing. A lens that cannot show a non-empty
    diff at the named sha **has not reviewed anything**, and must say so rather
    than report a clean pass, because the two are otherwise indistinguishable.
    Non-empty is necessary and not sufficient: a diff against a stale base is
    large and wrong.
14. **Name the bug class.** For each finding, name the class of defect it is one
    instance of, and say where else the same class occurs in the diff and in the
    code the diff calls or is called by — or that you searched and found none, and
    how. A class reported one instance per round is how a review chain stops
    converging (`#1153`), so the author repairs every instance in one round, not
    only the line you pointed at.
15. **Classify against the base.** Say for each finding whether this pull request
    introduced it or it is *pre-existing*: the defective code exists, unchanged in
    the respect that makes it wrong, at the base you were given, and the change
    does not make it reachable, worse, or newly relied on. A pre-existing finding
    cites that evidence — `git show <base>:<path>` and the lines it shows. If you
    cannot show it at the base, or the change makes it reachable, worse or newly
    relied on, the finding is the pull request's. Report it at full severity
    either way: pre-existing says where the defect came from, not how bad it is.
    The panel doc's *Pre-existing findings* section routes it.
16. **Expect the remediation to carry the next defect.** When your prompt names a
    delta, a repair boundary or earlier rounds, the fix is the surface most likely
    to be wrong, not the safest one. Ask of each check the fix added *what checks
    this new check?*, and of each stated fix *what did it claim that the code does
    not deliver?* — then execute the answer, as **Execute, don't only read**
    requires (`#211`).
17. **No repeats.** When your prompt points you at earlier rounds' findings and
    dispositions, finish your own pass first, then read them before you report.
    Drop a finding a disposition already answered, unless you have evidence the
    disposition did not have; then report it with that evidence and say why the
    disposition fails. A disposed finding raised again without new evidence costs
    a round and tells the author nothing. Reading them only after your own pass
    is what keeps them from steering it (`#463`).
18. **Cite your evidence.** Number your findings `F1`, `F2` and on, in the order
    you report them, and give each one a citation a reader can check without you:
    `path:line` at the head under review, or the commit and the line of its
    message. Then give the evidence the finding rests on: the lines you read, or
    the command you ran with its output and exit status. A finding without a
    citation is a concern: nobody can confirm it without redoing your work, and a
    verifier, when one runs, marks it `unverifiable` (*Verifying findings*,
    `#1155`).

## Credential-free reviewer execution

The cockpit establishes the execution boundary before it hands any candidate text
to a lens or verifier. Trusted Claude reviews on macOS may use the strict host
sandbox through `panel_prompt.py --launch --trusted-source`. The flag is the
cockpit's attestation that the source is trusted. External contributions and Codex
reviews use an adopter-provisioned disposable worker. An explicitly configured
worker launcher takes precedence over the host route.

`kit_doctor.py` names a configured lens roster with neither boundary under
`lens_boundary_problem`, as advice that leaves its exit status alone, and `upgrade.md`
asks the operator before regenerating definitions for one (`#1534`). It reads the
configuration and platform only, and checks a subset of what the launch below
refuses; the launch's own checks still decide whether a review starts.

The host route reads `review.fallback_panel.host_sandbox` from the trusted
installation's tracked configuration. Its `claude_version` pins the client that
passed the live acceptance probes. Its `read_paths` allow installed system tools
and runtimes. Its `command_dirs` select executable directories within those paths,
including actual developer-tool binaries where macOS shims need denied host state.
The bare client and Bash use the disposable control directory as their home.
The allocated round and the temporary runtime control directory are also readable.
Other host paths are denied. Stage each lens and verifier as a self-contained
clone inside the round, using the recipe under *Running it*. A linked worktree
whose Git administration lives outside the round cannot read its HEAD or objects
through this boundary. Do not widen the host read allowlist to expose the source
repository.
Keep secrets out of the configured tool paths and staged round. The launcher
requires `ANTHROPIC_API_KEY` for the bare client's model transport and denies that
variable to Bash. It excludes user and candidate settings, hooks, MCP servers and
other tools, denies network and Unix sockets, and refuses unsandboxed retries or
unavailable sandboxing. Bare macOS `mktemp -d` is refused. Create temporary files
with an explicit template under the allocated round. The configured `control_root` must also appear in `scratch.roots`. Keep it short
enough for `max_control_path_bytes`, so Claude keeps its cwd-tracking files within
the disposable control directory. Its exact path is printed to stderr. The cockpit
records it and retires it under *Clean up what this session created* after the
reviewer and its descendants finish. Test evidence belongs in round-local paths.
Stage dependencies before launch and report checks that need unavailable packages.

Before adopting a different client version or tool-path configuration, repeat the
live probes through the normal launch path. Require a harmless network request
and `gh api` to fail, a host-only canary to be unreadable, writes outside the round
and bare `mktemp -d` to fail, local reads and writes to succeed, and model credentials
to be absent from Bash and inaccessible through process inspection. From each
staged clone, require `git rev-parse HEAD` to return the reviewed SHA and
`git diff --stat <base>...<head>` to show the expected non-empty change, using
the full SHAs resolved by the cockpit. Keep source Git metadata outside the
allowlist during these checks. Record the
command, revision, date and observed results on the pull request. A unit-test
substitute for the runtime does not establish this boundary.

For the disposable-worker route, use an adopter-provisioned worker. Select its
launcher and runtime settings from operator-controlled deployment or from an
independent checkout of the protected base at its resolved SHA. Use the absolute
path to that trusted installation from outside the candidate checkout. The worker
must be unable to change it. For a kit-run review, run the trusted installation's
`panel_prompt.py --launch --root <review-checkout>` with the usual lens or verifier
arguments. The lens roster and focus, the contracts, the narrative preflight
section and the protected branch the base is resolved from come from the trusted
installation. Two inputs still come from the review checkout: the scratch settings
that validate `--scratch`, and the narrative preflight checker, which assembly pins
at the candidate's committed revision unless `--preflight-rev` names another. Prompt-only output remains available for inspection. The trusted
installation's tracked `review.fallback_panel.worker_launcher.<runtime>` must
name an absolute executable. Missing configuration refuses dispatch unless the
trusted Claude host route above was selected. Install this
executable as part of the operator's deployment, outside every tree writable by
a reviewer. The launcher receives the runtime argv as separate arguments and
the assembled prompt on stdin. It returns the reviewer's stdout and exit status.
Its initial environment contains the system PATH and `DEVKIT_REVIEW_TREE`, the
validated absolute detached checkout path. Use that path to look up the worker
the cockpit prepared for this round. Refuse missing staging. Do not interpret
the prompt as a staging request or copy files named by the model.
The deployment wrapper must enter the worker before executing Claude. For example,
a Lima wrapper installed at the absolute configured path can use this final invocation
after resolving its own trusted deployment values. The guest's `review-control`
directory is outside the candidate, `claude` is provisioned on its system PATH,
and its model endpoint authenticates outside the command worker.

```sh
exec /usr/bin/env -i HOME="$transport_home" PATH=/opt/homebrew/bin:/usr/bin:/bin \
  LIMA_HOME="$private_lima_home" /opt/homebrew/bin/limactl --tty=false shell \
  --workdir=/review-control "$review_instance" /usr/bin/env -i \
  HOME=/home/reviewer PATH=/usr/local/bin:/usr/bin:/bin GIT_ALLOW_PROTOCOL=file \
  GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 "$@"
```

For a host-side Codex client, the wrapper sets up a private tunnel to the worker's
loopback exec-server, requires its nonempty endpoint, and starts the supplied
`codex exec` argv from a trusted empty control directory present on both sides.
The host holds the model login. Supply the guest round as a writable sandbox
root using `--add-dir`; the handed checkout remains read-only by the review
contract. Provision worker-local tool dependencies and Git identity for tests.
Keep the endpoint, executable, settings and staged paths under cockpit control.
The worker program must refuse delivery until staging and the checks below have
succeeded. Delivery tells the reviewer to use its native command tool directly.
The dispatcher cannot validate an adopter program's isolation from its pathname.
Prove placement on the deployment you use, including after a worker restart. This applies when the pull request changes the runner,
the prompt generator, an agent definition or the kit configuration itself.

- For a disposable worker, give it a fresh home and an allowlist of nonsecret environment values.
  Keep the operator's home, keychain, dotenv files, SSH agent, credential helpers,
  service sockets, host caches and model login outside its reach. Supply dependencies
  in the worker. A local wrapper around a single command leaves other tool calls
  outside the boundary. An empty home or a Git environment variable alone also
  leaves the underlying host account accessible.
- The cockpit selects the source and fixture paths the checks need before staging
  them. Inspect their contents for credentials and customer data. A clone includes
  history and objects outside a sparse checkout. Give a worker Git history only if
  that entire object set is approved for review. If the required history or a fixture
  cannot be staged, report the missing check. Keep PR writes and review receipts
  in the cockpit.
- For Claude, load the base's generated lens definition through the selected boundary.
  Its `tools: Bash` allowlist excludes inherited connectors and delegation. The
  headless launch applies the Bash allowlist and configured compute directly on the CLI. Launch
  a verifier with the same Bash-only tool restriction. Use a trusted control
  directory and exclude user and candidate settings, plugins, hooks and MCP
  servers. Model authentication must be inaccessible to Bash and its descendants.
- For Codex, keep the authenticated client on the cockpit side. Point
  `CODEX_EXEC_SERVER_URL` at the worker's exec-server through a private transport.
  Start the client from a trusted empty directory with user and project integrations
  excluded, no MCP servers, apps, plugins, hooks or delegation, approvals disabled
  and an empty shell-environment inheritance policy. Set the configured model and
  effort on this launch. The dispatcher sets `agents.enabled=false` and disables
  the multi-agent features. Check the effective tool inventory and verify that
  both shell reads and file edits reach a guest-only fixture before supplying the
  candidate. A desktop subagent inheriting the cockpit's connectors is unsuitable.
- Exercise the actual launch route with a harmless fixture. Read a worker-only
  file, verify the absence of a synthetic host-only environment variable and
  confirm that a host-only canary file is inaccessible. Check the available tools
  without attempting a real send or publish. If a check fails, a connector can
  write externally or the command route falls back to the host, stop before
  candidate execution. Record the worker, staged inputs and any command outside
  the boundary in the report. An uncontained run cannot supply a review receipt,
  except as the *Operator subscription route* below allows.

### Operator subscription route

A pull request the operator authored may be reviewed without a boundary (`#1534`).
Its lenses, and its verifier when one runs, run as fresh-context subagents in the
operator's own session, on the operator's subscription. This replaces the boundary
for that class of pull request only. Every other rule in this document still applies.
The route is off unless
`review.fallback_panel.subscription_route.operator_logins` names a login. The kit
ships that list empty, so an adopter opts in by filling it. The kit repository turns
the route on in its untracked `config/dev-model.local.yaml`, which the
config loader refuses if Git tracks it.

**Who qualifies** is decided by `pr_watch.py` from inputs the candidate cannot
write. The PR's author must be a `User` account whose login is on the list, with
author association `OWNER`, `MEMBER` or `COLLABORATOR`. Its head must be in the
base repository, not a fork. The list is read as committed at the PR's base, with
the local overlay taking precedence, so a PR that adds its own author to the list
does not qualify through that change. An external contributor's PR, a fork's PR
and a bot's PR keep the boundary requirement. Each of them runs through
`host_sandbox` or `worker_launcher`, or its review stays pending. One limit is
documented here, not detected. The forge records who opened a pull request, not
who wrote its commits. A pull request the operator opens with someone else's
commits therefore qualifies. So does one opened by the operator's own lanes or
sessions, whose content an agent wrote, and a same-repository head that a
collaborator pushes to after it was opened.

The route is for Claude only. It relies on the generated Claude lens definitions,
whose text allows the route when the launch prompt names it. A Codex cockpit has no
equivalent and keeps the boundary requirement. That is the cockpit's rule: neither
engine knows which runtime is calling it. Nor can a definition authenticate its
prompt. It relaxes its stop on text naming the route. The check at prompt
assembly is what the engine does to keep a non-qualifying pull request off the
route. It binds to the commit the prompt renders: the forge must report `--head`
as that pull request's head, so a qualifying number cannot carry another commit
onto the route, and `--root` must name the repository whose engine runs the check. A
cockpit that writes a route prompt by hand skips the check. When it records the
receipt with `--route subscription`, `--record-review` and every poll catch it,
after the lens has run. When it records without the flag, nothing does: the
receipt then claims a boundary that did not hold, which is the limit stated in
*What the engine enforces*.

**Running it.** The pull request must qualify before any lens reads its text.
`panel_prompt.py --route subscription --pr <N>` applies the same check and refuses
to render a prompt for a pull request that does not qualify, for a `--head` the
forge does not report as that pull request's head, or for one given without
`--pr`. It also refuses a `--root` outside the repository whose engine runs the
check, because that engine reads the pull request and the committed operator logins
in its own repository, and the local overlay in its own checkout (`#1573`). A linked
worktree of that repository, such as a task worktree or a `dev_session.sh` lane,
qualifies, and a clone, including an isolated lane's, does not. It resolves `--head` once, so the
commit the check qualified is the one the prompt renders. `pr_watch.py <PR> --json --no-persist` reports the same verdict as
`subscription_route`. `--record-review` checks again after the lenses have run.
Assemble each prompt with `panel_prompt.py --route subscription --pr <N>`,
and never with `--launch`, which `--route` refuses. Launch each lens as the agent
named after it, from the operator's primary checkout. Give it the staged clone in
an allocated round, exactly as *Running it* describes. The session then loads the
trusted checkout's `.claude/` settings, hooks and MCP configuration, never the
candidate's. Record the receipt with `pr_watch.py --record-review <source> ...
--route subscription`. The engine refuses the flag for a PR that does not qualify,
and records `boundary: none (operator-authored, subscription)` on the receipt and
its disposition comment. A composed delta carries the parent's boundary forward,
whether or not the delta itself used the route. On every poll the engine checks
again that the PR qualifies. If the check fails, or the route's inputs cannot be
read, the receipt is not review evidence.

**What the operator accepts.** A reviewer reads text the author wrote, and that is
why the boundary exists. When the operator is the author, a prompt injection can
arrive only indirectly, through quoted issue text, bot suggestions or copied
content. In exchange, the route costs no API key and has no per-review API cost.
The risks that remain:

- A lens inherits the session's reach: `gh` with write access, the home
  directory, the keychain and the network. A manipulated lens could act as the
  operator. The prompt tells it to use none of these, except for uv's cache in the
  pinned preflight (*Narrative preflight*), but nothing enforces that.
- A lens launched from the candidate's checkout would load the candidate's
  `.claude/` settings, hooks and MCP configuration. Launching from the primary
  checkout is what prevents that, and the engine cannot check it.
- Lens runs share the subscription's usage limits with working sessions.

## Running it

1. Read the change and resolve the revision you will hand every lens:
   `git diff <base>...HEAD`, then `git rev-parse HEAD`. `HEAD` is right *here* —
   this is the cockpit's own checkout. **No writes in the tree you were given**
   forbids it to a **lens**, whose HEAD was chosen by the runtime rather than by
   anyone who knows the target. Refresh `<base>` while you are at it: a stale base
   here miscalibrates step 3's plausibility check as well as every lens's diff.
2. Establish *Credential-free reviewer execution*, then launch **one isolated reviewer per lens** the pull request's class owes
   (*How many lenses*; the `review_class` a poll reports), concurrently when there
   are two, each with the contract above and its lens focus. Use a fresh reviewer context inside the selected execution boundary. On a pull request that
   qualifies for the *Operator subscription route*, use that route instead of a
   boundary. If neither is available, see
   *Degraded mode*. State the **repo, branch and head sha under review**
   explicitly — see **Right revision** on why the runtime's own isolation may not
   point at them, and why the sha is the field that lets a lens recover on its
   own.

   Allocate a fresh round for this head under an expanded `scratch.roots` entry.
   Resolve it from the cockpit repository's merged config, not a lens clone's
   path. If absent, create that exact configured directory and let allocation
   validate it; do not substitute a top-level temp directory. Keep the allocation
   receipt and reviewer outputs outside the round. Allocation prints JSON;
   retain it before launching anything and read its `path` as `<round>`:

   When `scratch.session_registry` is configured, use
   [`session-cleanup.md`](session-cleanup.md)'s `start` and `allocate` commands
   instead of the standalone allocation below. They persist the same receipt
   outside disposable checkouts before a lens starts. Use that workflow's seal,
   preview and approved apply for retirement, keeping this panel's process
   obligations. A round whose findings are on the PR seals with an empty `retain`
   and a `discard` entry naming the PR. The standalone commands remain available
   for installations that have not opted into the registry.

   ```sh
   uv run <engine-dir>/sweep_scratch.py --create-review-round <expanded-root> --head <sha> > <receipt-outside-round>
   ```

   Stage each lens as a self-contained clone with detached HEAD inside that
   round. In the cockpit, bind `REVIEW_SOURCE` to the absolute source checkout,
   `REVIEW_COPY` to the fresh absolute path `<round>/lens-<name>-<short-sha>`,
   and `REVIEW_HEAD` to the full reviewed SHA. Run the sanitized independent-clone
   recipe in **No writes in the tree you were given** above: it copies Git objects
   without shared administration or alternates, removes the source remote, and
   checks out the reviewed commit. Use that recipe for worker staging too; the
   worker must receive the clone's Git metadata along with its working files.
   Do not use `git worktree add` against a repository outside the round.

   Before launch, verify that the clone contains the resolved base and head,
   and that `git diff --stat <base>...<head>` shows the expected non-empty change.
   If an object is missing, stage it in the clone from an approved source before
   proceeding. Name the clone's absolute, unaliased path with
   `panel_prompt.py --scratch`. The prompt builder verifies its allocated parent and head. The cockpit is the only party that knows the target;
   runtime-provided isolation routinely lands at the wrong ref (`#75` holds
   the occurrence data; read it there rather than a figure here, and note its
   own tallies say they are **approximate**). A cockpit-built tree turns that
   per-lens recovery burden
   into a confirmation. Nothing in **No writes in the tree you were given** or
   **Report what you reviewed, first** relaxes: the tree is still not one the lens
   created (its mutation copies stay its own), and it still reports the HEAD it
   actually found — the defence that remains for a sandbox that re-homes the lens
   anyway.
3. **Confirm each lens reviewed the right code** before you read its findings,
   against **Report what you reviewed, first**'s required fields: the sha reviewed
   is the sha you named, and the diffstat is non-empty *and* plausible for the
   change. Compare the reported **repo path against your own** — not merely against
   "is it the target repo", which your live checkout satisfies too, being the target
   repo. That comparison is the only thing that catches a lens placed in your working
   tree; the found HEAD cannot, because a correctly isolated worktree reports the same
   sha. Read the scratch attestation and the refused routes as well: the first is your
   evidence the tree was left alone, and the second is how a sandbox limit reaches you
   instead of being silently absorbed — including a lens that could not obtain a
   writable tree, whose pass therefore did not satisfy **Mutation-test new branches**.
   A lens reporting a clean pass over an empty or wrong diff looks exactly like a lens
   reporting a clean pass. A finding count of zero is a result only once you know what
   was in front of it.

   Read each lens's terminal report before accepting its review evidence. A
   missing report, a progress update, or a running-session handle cannot satisfy
   the panel. Resume the lens to finish verification and report, or record the
   verification gap; do not issue a clean-review receipt from silence or an
   incomplete report. A report that names a verification limit (a suite still
   running, a command cut off by a timeout) is resumed to a terminal result
   **before** the receipt is written wherever the runtime can resume it; record
   the gap only when it cannot. A lens that amends its report after the receipt
   takes *When a lens amends its report after the receipt* below (`#719`). For
   mutation claims, check the target diff and restoration evidence the lens
   reports as well as the test result. They are working input for this round, read
   before the receipt, and are discarded with the round under step 7.
4. Triage every finding against the *current* code — some go stale across
   rounds. Before triage you may run the verifier over the round's findings
   (*Verifying findings* below); it is optional until it is measured.
5. Dispose of LOW findings by **LOW findings: delta review or ticket** below, and
   pre-existing ones by *Pre-existing findings*. Fix other real findings, and
   reply-with-reason to the rest. Fix a finding at every instance of the class
   **Name the bug class** reports, plus any the lens missed, in the same round. A
   fix to executable behaviour carries the positive construction and hostile
   mutation that *What the author owes the loop* pairs with it. Post each
   disposition on the pull request, typed as *Typed dispositions* below sets
   out: the next round's lenses are pointed there.
6. **Re-run after the fix round.** Not optional — whether it is the full pass
   or a delta pass is decided below: apply the LOW rule first; otherwise use
   what the fix round's delta contains, then — for how many lenses the delta pass takes — by whether the
   change sits under `safety-critical-changes.md`, which never takes the
   single-lens form. Render every re-run's prompt with
   `panel_prompt.py --prior-dispositions <link>`, naming where step 5's
   dispositions are posted, so **No repeats** has something to read. Give a
   link, never the findings themselves: the flag takes one `https://` link with no
   whitespace, and the prompt
   renders it as a pointer the lens reads after its own pass.
7. Record the receipt with the lenses that actually ran. The panel:

   ```sh
   uv run <engine-dir>/pr_watch.py <PR#> \
     --record-review "<review.fallback_panel.receipt_source>" \
     --lenses <names of the lenses that actually ran> \
     --head <polled-sha>
   ```

   **Retire each round before starting another.** After recording its receipt (or
   recording findings and the reviewed head for a fix round), join or stop every
   reviewer and descendant verification process. Post the round's typed
   dispositions on the PR. They record each finding and how it was disposed of,
   not the lens reports or their mutation logs, which are discarded with the round.
   Retain local bytes only as the exception that *Seal: discard by default* in
   `session-cleanup.md` defines, and never dependency trees or whole logs. Remove only this round's
   registered lens worktrees with `git worktree remove` after checking their
   status. With `scratch.session_registry`, retire the round with `--round` as
   *Retire each round before the next* in `session-cleanup.md` describes, under
   operator authorization for the concrete paths (a standing grant under its
   *Clean up what this session created* covers this session's own round). The
   engine refuses the next `allocate` until the round is retired or kept with a
   recorded reason. Otherwise preview and apply targeted retirement
   using the allocation receipt:

   ```sh
   uv run <engine-dir>/sweep_scratch.py --finish-review-round <receipt-outside-round>
   uv run <engine-dir>/sweep_scratch.py --finish-review-round <receipt-outside-round> --apply --reviewers-finished
   ```

   `--reviewers-finished` is the cockpit's attestation that every round process has
   ended and the round's findings are dispositioned on the PR; the engine cannot
   discover or terminate those processes. It exempts
   only the identity-matched allocation from the age gate and retains filesystem
   refusals and every dependency refusal except the fixture shapes named below.
   A `kept` result or interrupted cleanup is unfinished
   cleanup: report the exact residual path and reason. Do not bypass a refusal,
   reset timestamps or broaden `scratch.roots`. Test fixtures a lens's suite left
   in the round do not keep it: bare repositories, separated git dirs whose
   pointer is in the round, and `.git` files that do not start with `gitdir:`. A git
   dir that an outside
   tree depends on still does (#997). One limit: an in-round `.git` file naming a
   separated git dir whose real main work tree is outside clears that git dir. The
   `_detached_reason` docstring in `sweep_scratch.py` lists this case with
   the others. The age sweep judges git dirs the same way (#1185), so of these
   fixtures only the `.git` files need the round's receipt. On an interrupted review, preserve its receipt and resume
   its process/report accounting before retirement. A normal age sweep cannot
   reclaim a fresh round because it retains the configured grace window.

   A standard pull request's one-lens full pass records `fallback:lens`, with
   `--lenses` naming exactly that one lens. The engine refuses `fallback:lens` on
   a pull request it classes safety-critical or cannot class.

   **`--lenses` is self-reported, and the engine does not verify it.** You write
   the source and the lens names in one invocation; nothing binds either to a
   review that happened. Four rounds of this PR tried to verify it from the
   engine and each was defeated — the companion has the four attempts.
   `safety-critical-changes.md` rule 1 calls that a stopgap, not a fix.

   So what you get is an **audit trail, not a gate**. The poll render states the
   claim, labelled as a claim, on every poll once a current-head receipt exists
   (no receipt, or one bound to an older head, prints nothing):

   ```text
   review evidence: fallback:codex — ⚠ ONE lens claimed (correctness) — not a dual-lens pass; it changes scripts/pr_watch.py under review.safety_critical_paths
   ```

   On a standard pull request a one-lens `fallback:lens` receipt, or a composed
   `fallback:delta` one, reads as what the pull request owes. Any other one-lens
   receipt is flagged, including Degraded mode's and a delta receipt with no
   composed parent, because the standard class's one lens is an isolated full
   pass.

   That is genuinely useful — a one-lens pass is visible at merge time instead of
   buried in the record command's stdout — and it is worth exactly what an honest
   operator puts into it. Verifying coverage needs each lens to record its own
   receipt from its own context: issue #32, not this.

## When a lens amends its report after the receipt

A receipt is bound to one head and written once, and a round's receipt comes before
its fixes (`#666`). So a lens can still be working when the receipt is written, and
amend its report afterwards. On `#717`, a lens finished its suite after the round-1
receipt and reported a failure that its earlier report had left open. Re-recording at
the same head is not a correction route, and a receipt cannot be backdated to an older
head (`#666`).

So the correction goes on the pull request, and the receipt is left alone:

- Post a comment that names the receipt it corrects, by its source and `--head`,
  quotes the lens's amendment verbatim, and says what it changes in the round's
  disposition. The receipt still records which lenses ran at which head, and the
  amendment changes neither.
- An amendment that completes a verification the disposition reported as incomplete,
  and **passes**, needs nothing beyond that comment.
- Any other amendment is a finding at the reviewed head: one that adds a finding, one
  whose completed verification **fails** (the `#717` case), and one that turns a claim
  the disposition reported as verified into a failure. Triage it against the current
  code (step 4) and dispose of it by its severity like any other finding.
- **After the final round, the merge waits for that disposition.** The merge gate reads
  the receipt and not the comment, so it still reads as satisfied. This binds whoever
  merges; the engine cannot see an amendment, which is `#32`'s self-reporting gap again.

Step 3's rule, resuming a lens to a terminal result before the receipt, is what keeps
this case rare. It cannot remove it, because a runtime cannot always resume a lens.

## Verifying findings

**A verifier is one more isolated reviewer that audits the round's findings, not the
change.** It reads every lens report of the round and the diff at the reviewed head,
and marks each finding `confirmed`, `refuted` or `unverifiable`, with the citation or
executed probe that settles it. The author then disposes of each finding with the
verifier's evidence in front of them. Without it, the only party auditing a lens's
findings is the author, who has a stake in the cheaper answer (**Severity and
regression**). A false positive costs a fix round, and with an agent author every
accepted nit is a commit and another review (`#1155`).

**It is optional until it is measured.** Whether it improves the round is the
reviewer eval's question (`#1156`), measured on the same cases with and without it. The
first comparison, recorded on `#1156` on 2026-10-22, changed no hit at either tier it
tried and took out two hedged LOW findings at the cheaper one, over a case set too
small to settle the question. Until a larger one does, each round's cockpit chooses
whether to run it, and a round that skips it is disposed of exactly as before. The evidence for running it at all is one
workshop paper (arXiv 2608.18167, recorded on `#613`) and a team report of the same
practice (*How the Claude Code team does code review*, 2026-10-15), not a measurement
on this kit.

**Run the rendered prompt, never a free-text request.** In the paper's measurements a
critic that could disagree without evidence made review worse than a single reviewer:
the two converged on agreement nobody had checked. It helped only once every verdict
had to carry a citation. The verdict grammar in the verifier's contract below is that
requirement, so "check these findings" typed by hand is the configuration the paper
measured as harmful.

How to run it, after step 3 has confirmed each lens reviewed the right code:

1. Write each lens's terminal report to a file outside `<round>`, as the verifier's
   `--lens-report` input. It is working input for this round, not retained evidence:
   delete it once the round's dispositions are posted.
2. Stage the verifier's own self-contained clone in the same round at
   `<round>/verifier-<short-sha>`, following *Running it*'s cockpit staging recipe
   and base/head checks. Do not add a linked worktree of the handed repository.
3. Render its prompt. `--lens-report` takes `<lens>=<path>`, once per lens that ran:

   ```sh
   uv run <engine-dir>/panel_prompt.py --verifier --head <sha> \
     --scratch <round>/verifier-<short-sha> \
     --lens-report adversarial=<report-path> --lens-report correctness=<report-path>
   ```

   The prompt quotes *The contract the verifier gets* from this file and carries the
   reports verbatim. It refuses `--lens`, the draw flags, `--repair-boundary`,
   `--carry-forward`, `--prior-dispositions`, `--verify-command` and `--branch`, and
   takes only `--runtime claude` or `codex` and a `--scratch` path made of letters,
   digits, `.`, `_`, `-` and `/`, so no flag carries author text to the verifier. That
   is all it promises: the lens reports themselves are quoted verbatim. Nothing checks
   that the files you name are this round's reports, or all of them: naming every
   lens that ran is yours.
4. Dispatch the verifier through the same trusted execution boundary as the lenses.
   Pass `--verifier` with `--launch` to run its fresh Claude or Codex session. It is not a lens, so do not launch it as a lens's
   agent definition: those definitions tell the agent it is that lens.
5. Read its report against *Report what you reviewed, first* as step 3 does for a lens,
   then post its verdict lines on the pull request verbatim, before any disposition.

**What compute it gets.** `review.fallback_panel.verifier_compute.<runtime>` declares
it, with the same optional `model` and `effort` as `lens_compute`, and the prompt's
`Run at:` line restates it. No agent definition carries it, so apply it at launch: on
Claude Code pass its `model` to the delegation tool, whose effort is the cockpit's; on
Codex put `-m` and `-c model_reasoning_effort=<level>` on the `codex exec` argv. Keep it
at no more than the lenses' compute, and name what ran in the disposition. The kit sets
it at the cheap tier, because the reviewer eval's first comparison (`#1156`) found no
gain at the lenses' tier. That comparison ran Claude verifiers only, so the Codex value
is the same tier by analogy. With no key for a runtime, the compute is the cockpit's
choice.

**What the verdicts do.** A verdict is evidence for the disposition, never a
disposition by itself:

- `confirmed`: the finding stands. An author who disputes it answers the verifier's
  citation as well as the lens's.
- `refuted`: the author may dispute the finding with the verifier's evidence, after
  reproducing it: a verifier's account of what ran is testimony, as a lens's is (*What
  the author owes the loop*). **A refuted HIGH goes to the operator.** The verifier
  cannot clear a HIGH on its own: the comment that posts the verdict is addressed to
  the operator, and the finding stays open until the operator rules on it or the author
  fixes it.
- `unverifiable`, or no verdict line for the finding: nothing changes. Triage it as
  step 4 does without a verifier.

A refuted finding stays in the record, on the pull request with its verdict, so nothing
is dropped silently. The verifier never changes a finding's severity, regression or
pre-existing label: a label it disputes goes back to the lens, as **Severity and
regression** does with a disputed imprecision.

**It adds no coverage.** The verifier never appears in `--lenses`, takes no receipt
literal, and replaces no re-run. What the gate counts is the lenses' review.

## The contract the verifier gets

The prompt quotes this section to the verifier verbatim. **Cite these items by name,
never by number.**

1. **Fresh context.** You did not watch the change being written, and you are not told
   what its author thinks of the findings.
2. **Not the author, not a lens.** You wrote neither the code nor the findings, and you
   have no stake in either being right.
3. **Audit the findings, not the change.** Your job is one verdict on each finding in
   the lens reports. Do not hunt for new defects. If the evidence you gather for a
   verdict shows a defect the finding did not name, say so in that verdict's reason.
4. **Evidence or no verdict.** There are three verdicts. `confirmed` and `refuted` each
   carry a citation: `path:line` at the head under review, a commit and the line of its
   message, or a command you ran with its output and exit status. A disagreement you
   cannot cite is `unverifiable`, never `refuted`, and so is a finding you could not
   check. A reviewer that may disagree without evidence makes a review worse, not
   better.
5. **At the head under review.** Read cited lines with `git show <head>:<path>`. A
   finding about code the head does not have is refuted only with that evidence. Say
   whether it was wrong when it was made or has gone stale since.
6. **Re-run, don't trust.** When a finding rests on something that was executed, run it
   again yourself. A lens's output is testimony. For writable Git operations, use
   the independent-clone recipe in this doctrine's
   **No writes in the tree you were given**:
   clear the recipe's Git routing variables, use
   `git clone --no-hardlinks --no-local --no-checkout --origin origin`, remove `origin`, then check
   out the reviewed SHA. Never copy a linked worktree's `.git` gitfile or add a
   worktree of the handed repository: those share its administration. Make the clone
   beside the tree you were handed, inside the allocated review round, at a fresh
   path namespaced by role and revision (`verifier-<short-sha>-copy`). Never reach it by removing and
   recreating a path: a sandbox refusing `rm -rf` is refusing the wrong route. Never
   write in the tree you were handed. Keep later private-copy operations and
   verification in the recipe's sanitized subshell.
7. **Severity is not yours.** Do not relabel a finding's severity, its regression
   classification or its pre-existing label. Your verdict says whether the finding
   holds. If you think a label is wrong, say so in the reason.
8. **Report what you reviewed, first.** Give the repo path, the `HEAD` you were
   actually placed at, the sha you checked against, your scratch path or that you wrote
   nothing, and `git status --short` for the tree you were handed.
9. **One verdict line per finding.** End your report with exactly one line for every
   finding in every report, in this form:

   ```text
   <lens> F<n>: confirmed|refuted|unverifiable — <citation or reason>
   ```

   If a report does not number its findings, number them in the order it reports them
   and say that you did. A finding with no line has no verdict.

## Typed dispositions

**Each disposition says which of three stances the author takes on the finding**,
before the route that carries it out (`#613`):

- `accept`: the finding holds. The disposition then names the route: the fix commit, the
  delta pass, the record or ticket for a LOW, or the ticket for a pre-existing finding.
- `dispute-evidence: <citation or executed probe>`: the finding does not hold, and here
  is a `path:line`, a commit, or a command with its output that shows it. A verifier's
  `refuted` evidence counts once the author has reproduced it.
- `dispute-concern: <objection>`: the author disagrees and has no citation.

**A HIGH or a lens-marked regression cannot be closed by `dispute-concern`.** Concern
only means fix it, or escalate it to the operator. A reply-with-reason (step 5) is a
typed dispute, and a logged record-prose imprecision is an `accept` whose route is the
log. Write one line per finding, in the verifier's form plus the lens's severity, and
the word `regression` after the severity when the lens marked one. A lens numbers its
findings afresh each round, so when one comment carries several rounds' findings, tag
each line with its round after the lens name (`adversarial R2 F1 …`):

```text
<lens> F<n> <SEVERITY>: accept — <route>
<lens> F<n> <SEVERITY> regression: dispute-evidence — <citation or executed probe>
<lens> R<k> F<n> <SEVERITY>: dispute-concern — <objection>
```

Put the lines in the prose `pr_watch.py --record-review --disposition` posts, unquoted,
one per finding of every lens the receipt names, with the lens's own name and finding
number. `post-merge-systemize` reads them from that comment, and only from it, as the
panel's findings: a lens's severity, the stance, and whether a typed disposition
answered it (`#772`), tallied per lens with the round count (`#1157`). The workflow's
Step 1 has the exact reading. A line in another comment, in a blockquote, fenced block
or HTML comment, naming a lens the receipt does not, or without a stance is not read, so a
finding disposed of that way is missing from the tally. A clean round still posts its
disposition: the tally counts it as a round.

## What the author owes the loop

The contract above binds the lenses. These rules bind the author and the cockpit, and
each one states something a reviewer can check on the pull request. They were distilled
from the per-PR review record of the kit's Codex–Claude parity work. In the kit's own
repository, `git show 7290e31:saved_plans/review-process-learnings_2026-08-24.md` prints
that record.

- **Write the design matrix before the first panel.** A change to a structured contract
  or a lifecycle, such as a workflow declaration, an external action or a launcher,
  carries its matrix in the pull request before a lens reviews it:
  - for a declaration: each capability's applicability, trigger point, unavailable
    result, authority, durable evidence, resume route and terminal outcome;
  - for an external action: action × crash cutpoint × durable evidence ×
    authoritative observer.

  Make the terminal outcomes total and mutually exclusive, then build the hostile
  mutations from the matrix. Do not wait for successive panels to rediscover its missing
  rows one per round. *A reviewer checks* that the matrix is in the pull request and
  that each row names the test or mutation that pins it. Learned on `#599`, `#611` and
  `#626`.
- **Observe a claim about a runtime, a tool or a live system before writing it, and use
  an observer the claim does not control.**
  - Probe the pinned client.
  - Read the runtime's own artifact (a transcript, a rollout, a receipt, the host
    filesystem), not the argv you passed or the child's account of itself.
  - To attribute an outcome to one rule, include a case that rule is the only possible
    source of. A probe where everything ran establishes nothing, and the denied case
    does.
  - Treat a lens's report of runtime behaviour as testimony: the cockpit reproduces it
    before a disposition calls it fixed.

  *A reviewer checks* that each runtime claim in the diff names the probe and the
  observer that established it, stamped. Learned on `#614`, `#620`, `#623`, `#626`,
  `#632` and `#637`.
- **Pair each accepted finding in executable behaviour with a positive construction and
  a locally recomputed hostile mutation.** The positive case pins the corrected
  behaviour. The mutation
  re-creates the finding's failure in a copy, and the new test must fail on it, under
  **Mutation-test new branches**' rules, including proof that the mutation landed. The
  pair turns the finding into a standing boundary, so the next round does not
  rediscover its adjacent transition. Build the two fixtures separately: a hostile
  object copied from the positive one can share objects with it and stop proving an
  independent boundary. A finding in prose, or one answered by documenting a limitation,
  has nothing for a mutation to fail, and takes the prose rules under *Re-running, and
  when to stop* instead. *A reviewer checks* that the round's disposition names both
  and the mutation's result, for each behavioural finding it fixes. Recorded in the
  per-PR record's fix-round lessons and again on `#609`.
- **Stamp verification at the head that merges, on a quiet tree.** A stamp names the
  command, the revision and the date of the run it reports (the kit's own `AGENTS.md`
  carries the full rule). This rule says where and when to take it:
  - At the exact candidate head, after the last content change. A later push
    invalidates it. When stamps exist and none covers the head, `pr_watch` reports the
    evidence finding `verification_stamp_behind_head` (`#603`), but does not gate on it.
  - With nothing else writing into the tree: no concurrent `pr_watch` invocation that
    writes state (a poll or `--record-review`), because its writes trip the suite's
    state guard, and no uncommitted edits to kit-owned files, which trip the drift
    check.
  - Lenses running full suites concurrently can produce a failure that a quiet run does
    not show. Compare a lens's suite failure with a quiet run before treating it as a
    finding.

  *A reviewer checks* that the pull request's verification stamp names the head
  `pr_watch` reports as current. Learned on `#623`, `#626` and `#657`.
- **Read repeated findings in one place as design feedback.** When consecutive rounds
  find defects in the same function, or keep moving the same trust boundary, the
  predicate or the ownership is wrong, not merely its cases incomplete. Stop adding cases
  and guards. Re-examine what the code is for, or which existing mechanism owns the
  concern, and return to the design artifact before the next round. A new mechanism this
  prompts is still filed separately, under `safety-critical-changes.md` rule 3. *A
  reviewer checks* that when one function draws findings in consecutive rounds, the next
  disposition says whether its predicate or its ownership was re-examined. Learned on
  `#599`, `#637`, `#653` and `#655`.

## LOW findings: delta review or ticket

**A reviewer-marked LOW/P3 finding never restarts the whole process.** This rule
applies to executable code, executed prose and record prose, including LOW
regressions and findings on safety-critical changes. It takes precedence over the
broader fix-and-re-run instructions below. The reviewer supplies severity; the
author must not downgrade a finding to select the cheaper route.

Choose and record a disposition on the PR:

- **Fix with delta review.** Batch the LOW repairs. Review the exact diff and
  commit messages from the last reviewed head, plus the affected callers,
  invariants and tests needed to judge that diff. Use focused verification for
  those effects; do not repeat full suites, the whole-PR panel, earlier delivery
  stages or approval rounds solely because of a LOW finding or its repair.
  Required current-head CI still runs. Use an isolated configured lens, or the
  configured adversarial and correctness lenses for a safety-critical change.
  Record what actually ran as `fallback:delta`, with `--compose-parent`,
  `--head` and a `--disposition` carrying each lens's verdict lines, preserving
  the standing full-review evidence and its limitations.
- **Record.** The default deferral for a LOW finding's first occurrence. The PR
  carries the whole record and nothing is filed in the tracker. For a fallback-panel
  finding that is its typed disposition line, whose route says `recorded` and gives
  the finding's location and what fixing it would take, for example
  `correctness F3 LOW: accept — recorded: <path>:<line>, <what a fix would change>`.
  For a bot or human review thread it is the reply on that thread, opening with
  `recorded:` and giving the same two things. A record disposition makes no
  candidate commit and needs no re-review. It acknowledges an unresolved LOW
  finding, not a fix.
- **Ticket.** Defer the finding in the configured tracker, with its location,
  reviewer severity, regression classification and acceptance criteria; link the
  ticket and explain the deferral on the PR. Reuse an existing matching ticket
  rather than duplicating it, and add this occurrence to it. A ticket disposition
  makes no candidate commit and needs no re-review. It acknowledges an unresolved
  LOW finding, not a fix. Use only authorized tracker access; if writing is
  unavailable or unauthorized, retain the exact ticket draft and report that
  administrative action pending, without restarting review or claiming a ticket was
  filed. A deferred LOW takes this route, not the record route, when:
  - it recurs: a matching ticket is open, or an earlier pull request recorded the
    same finding;
  - **its recurrence check is not complete.** The record route is open only when
    both recurrence searches completed, and anything short of that, for any
    reason, takes this ticket route. The two searches are the open tickets, read
    to the tracker's last page as `session-start`'s tracker read requires, and
    the forge's pull-request comments for earlier `recorded:` lines naming the
    same path or concern. On GitHub the second is `gh api --paginate -X GET
    search/issues -f per_page=100 -f q='repo:<owner>/<repo> is:pr in:comments
    recorded <path> updated:>=<date>'`, which reaches disposition lines,
    regression lines and thread replies alike. It is complete only when `gh`
    exited zero, every page was read, every page reported
    `incomplete_results: false`, and `total_count` was at most 1000, the
    search's own ceiling, past which pages are not served (narrow the query
    until it is). The `updated:>=<date>` term is required, set to the day the
    record route came into use: it filters on each pull request's last update,
    not on its comments' dates, so it keeps out pull requests untouched since
    then, and a pull request updated later still returns its older comments.
    Read each hit, since the search ignores punctuation and the date term does
    not exclude older comments. When both searches completed and you are unsure
    whether two findings are the same, record it; the scheduled run below is
    the second reader;
  - it is on a pull request `safety-critical-changes.md` governs (computed review
    class `safety-critical`), which repairs or tickets every LOW.
    `pr_watch.py --record-review` refuses a disposition that breaks this, and names
    each finding (`#1602`). It refuses on a pull request it cannot class too, so a
    repository that declares no `review.safety_critical_paths` has no record route;
  - its repair was attempted and needs a broader redesign, or its containment is
    disputed (below);
  - its reviewer classed it pre-existing, which takes the ticket route at any
    severity under *Pre-existing findings*.

  That refusal reads only typed lines (*Typed dispositions*), and only how the route
  opens (`recorded` or `record route`), so write a record that way, and open a ticketed
  line with `ticket`. It searches the whole text, so a quoted line and one in a fence
  count too: describe an earlier round's line in other words. On the same pull requests
  it refuses any disposition that holds `<!--`, because an HTML comment inside a typed
  line hides the line from the search; name the marker in words, in a line pasted from a
  lens too. *A reviewer checks* the rest: on a safety-critical pull request, a record in
  other words or later in a route, one whose route starts on the next line or after an
  HTML tag or entity, one outside the typed form, a thread reply
  opening with `recorded:`, a disposition posted by hand instead of through
  `--disposition`, and a line recorded while the pull request was still classed
  standard; on any pull request, that each record names a location. Like the pre-existing label, those are the author's claim
  on the pull request.

**Recurrences across pull requests are found by `post-merge-systemize`.** Run
`post-merge-systemize backfill` at least every two weeks while the record route is
in use. That workflow treats a thread reply as context, not a finding, so it does not
see a recording made there. Beside its run, the session running it searches the
window's pull-request comments for `recorded` (the query above, without a path,
with its `updated:>=` term set to the window's start and every page read),
drafts a ticket for each LOW finding recorded on two or more pull requests, and files
it on the operator's approval. Unless that search is complete in the sense above, the
run reports its recurrence check as not done rather than as finding none. Two limits:
a recurrence further apart than
`systemize.backfill_days` falls in no single window, and the digest drops the
lowest-severity pull requests first when it caps at
`systemize.max_findings_prs_per_run`, so a run whose report lists omitted pull
requests says that their recorded findings were not clustered. The record route
began as a one-month trial in the kit's own repository (the plan's decision D3).
The operator kept it on 2026-12-18 (#1584).

Check for a valid full-review parent before committing a LOW-only repair. If no
composable parent exists, defer the finding by the record or ticket route; do not
rerun a completed review just to manufacture a parent. This rule does not waive an initial review that
never happened or invent a receipt for an incomplete or wrong-revision review.
A pending ticket write does not by itself dispose of a finding for merge.

For a LOW delta, hand the lens the prior finding, its original severity and the
exact repair boundary through `panel_prompt.py --repair-boundary`, beside the two
draws every delta pass carries. The lens checks
that the repair is contained and evaluates its affected behavior; it is not asked
to hunt unrelated defects across the whole PR. Do not claim behavior is record
prose to qualify. Preserve the normal independent safety-critical boundary check
and post each lens's verdict before recording the composed receipt.

A new LOW finding from that delta takes the same LOW rule. If the
repair would require a broader redesign, or containment is disputed without a
severity escalation, ticket it rather than expanding or restarting the LOW round.
If the disputed repair is already committed, withdraw that repair and delta-review
its removal against the standing reviewed parent before proceeding. If withdrawal
restores exactly that parent's tree, the parent-to-head file diff is empty and the
prompt renderer refuses it. Render the withdrawal comparison instead, with
`--base <disputed-repair-head> --head <withdrawal-head>`. In `--repair-boundary`, name
that comparison separately from the standing reviewed parent and require the lens
to verify exact parent/withdrawal tree equality and read every commit message in
`git log <reviewed-parent>..<withdrawal-head>`, including the withdrawn repair.
The removal diff supplies the review material; an empty net diff is not itself a
review. After those checks and the required verdicts, compose with
`--compose-parent <reviewed-parent>` and `--head <withdrawal-head>`; the recorded
net changed-path list is empty. Never substitute the disputed repair as the
receipt parent. Alternatively, keep the candidate held for a separately scoped
change; a ticket never supplies
coverage for the disputed code still in the candidate. Never record an accepted
delta receipt while containment remains disputed.

A reviewer-supported escalation to MED/P2 or
HIGH/P1, or an independently required change already in the round, follows its
own severity and risk rules. State that separate trigger explicitly; a mixed
round must not disguise a full restart as a requirement of its LOW findings.
Unresolved formal change requests, failed required checks, missing review
coverage and operator merge authority retain their existing gates.

## Pre-existing findings

**A real defect the pull request did not introduce is ticketed, not fixed in the
round.** The lens supplies the class, under **Classify against the base**, with
the base revision and the `git show <base>:<path>` lines that show the code
already stood there. The author must not reclassify a finding as pre-existing
to choose this route. A finding without that citation is the pull request's. If
the author has base evidence the lens lacked, it goes back to the lens for a
corrected label, as the **Severity and regression** item does with a disputed
imprecision.

It stays the pull request's when the change makes the old defect reachable,
worse, or newly relied on, which **Classify against the base** asks the lens to
check: that is a regression, at the severity the lens gave it.

Dispose of it by the ticket route of *LOW findings: delta review or ticket*, at
any severity: file it with its location, the reviewer's severity, the cited base
revision and acceptance criteria, reuse a matching ticket, link it on the pull
request, and treat a pending ticket write the same way that route does. A
ticketed pre-existing finding makes no commit and needs no re-review. The author
may still fix it in the pull request, but then it is an ordinary fix round under
its own severity, not a free addition (`safety-critical-changes.md` rule 3).

**On a safety-critical path, or at HIGH, it goes to the operator as well.** When
the defect sits in a file `review.safety_critical_paths` matches, or the lens rated
it HIGH, the comment that links the ticket is addressed to the operator, who decides
whether the pull request merges with it open. An agent does not merge past it
because a ticket exists. Nothing in the engine reads the pre-existing label or the
base lines it cites: like `--lenses` (`#32`), the label is the lens's claim and the
route is the author's, both on the pull request where a reviewer can dispute them.

`post-merge-systemize` and `triage-friction-log` read the class: a pre-existing
finding counts against the code it names, never against the pull request that
reported it.

## Re-running, and when to stop

`safety-critical-changes.md` requires re-review after fix rounds, with the
LOW delta-or-ticket exception above. The former literal stopping test — a full
pass finding nothing new — was not a reliable termination condition:
measured across one session, **every round found something**, and several of
those findings were defects introduced by the *previous round's fix*. **The
termination condition may never arrive.** The companion has both measurements —
the round counts, and a second one on a diff with no shipped behaviour at all.

So the stopping criterion is **blast radius, not round count**:

- A **gate, send path, destructive operation, or kill/recovery path** — keep going.
  Worst case is an unreviewed change landing, and the doctrine's operator-merge rule
  applies.
- Something **reported but never acted on** (a warning, a log line, a report
  field) — a round or two is proportionate. Worst case is a wrong message.

**Past the round budget, "keep going" is the operator's call.** `review.round_budget`
gives a pull request its opening review plus that many fix rounds, and
[`pr-watch.md`](workflows/pr-watch.md) (*Round budget*) stops the loop there with a
decision packet. Blast radius still decides which findings a round acts on and what
the packet recommends; for a gate that is usually more rounds. The budget decides only
who authorizes them. It stops nothing short of review: a finding above LOW that is
still open is never merged past on budget grounds.

After applying the LOW rule, that classification decides **which remaining
findings to act on before merging**, and it
**narrows step 5 rather than replacing it**. If a change does not clearly sit in one
class, it is the first one.

- **First class** — act on every finding, with the one carve-out defined below: a
  record-prose *imprecision below HIGH, as the lens marked it,* is logged
  rather than fixed. A
  HIGH is acted on in every class (for a finding the lens classed
  pre-existing, filing its ticket is the act, under *Pre-existing findings*); for record prose the act is deletion or
  shortening. Reply-with-reason stays what step 5 makes it, an answer to a
  nitpick, not a disposal route for something a lens called real.
- **Second class** — act on HIGH, and at any severity on a finding the
  **Severity and regression** item marks a *regression*. An imprecision below HIGH — a
  miscount, a stale cross-reference — may
  instead be **filed**: replied to on the PR with the reason, as step 5 requires,
  *and* recorded where your project tracks deferred work, so it is a disposition
  with an artifact rather than a third option that loses it.

**Outside the LOW rule, severity alone is the wrong discriminator**, and this paragraph's own first
review round proved it — the companion has that case. Know the trade, too — a
round that acts on nothing produces no fix round, so step 6's re-run does not fire
and that round stands alone. Do not read the bullet above it as licence to stop
while severity is still rising.

**A prose finding is then disposed of by what the text *is*, not only by the
change's class.** The discriminator — measured on `#163`, where a whole round's
findings were prose about the work — is: **does anything execute this text?**

- **Executed prose** — a workflow step an agent follows, an error message an
  operator acts on, an exit-code table a caller branches on, a config remedy
  string, a `▶ Next:` starter, a commit or squash message (it can mutate
  tracker state). Behaviour with worse tooling: the two classes above apply
  unchanged.
- **Record prose** — narration of work already done: why an earlier version was
  wrong, what a round found, a count of the author's own effort. Nothing
  executes it, in either class — a gate PR's record prose is still record. A
  *regression* here is repaired by **deleting or shortening** the claim, not by
  amending it ("Keep the record small" below has the measured base). An
  *imprecision* below HIGH — a miscount, a drifted ordinal — is **logged, not
  fixed**, and only under the label the reviewing lens gave it
  (**Severity and regression**): a
  lens-marked *regression* is never logged, and a HIGH imprecision is deleted
  or shortened like a regression, never logged. Logging means
  reply-with-reason on the PR,
  plus an occurrence comment on the tracker issue that owns the class — opened
  if none exists. That artifact is stricter than the second class's "where
  your project tracks deferred work": it must exist at disposition time, and
  it must live outside the repo tree. **A logged finding produces no commit** —
  that is the mechanism, not a convenience: no commit leaves the current-head
  receipt standing and gives step 6 no fix round to re-review, which is the
  only exit this loop has that does not cost a round. In a mixed round, other
  findings force a commit anyway and that mechanism lapses; the logged
  finding still stays out of the commit — there, "Keep the record small"
  carries the rule alone. The log lives on the PR
  and the tracker, never in a committed file: a committed log would invalidate
  the receipt it exists to preserve, and become one more budgeted record to
  keep true.

Classify the **claim, not the file** — the handoff carries both kinds in
adjacent sentences: its `▶ Next:` line is executed by the next session; the
round count beside it is record. The first two buried designs in the companion — both
scoped by file — died on exactly that boundary. Whether anything reads a string is a fact about
the repo and its consumers, not a bound the author sets — which is the property
all three buried designs lacked. Establish it fail-closed: a repository search
finds consumers, but a missing match does not prove there are none (a runtime
workflow, a hosting integration, a generated artifact, an operator acting on
what they read) — **when in doubt, the text is executed prose**, the same
default the two classes above already use. The author still *applies* the
discriminator, so each logged disposition is stated in the PR, where a reviewer
can dispute the classification. Full-pass prompts carry no author-drawn prose
class; the quoted *Narrative preflight* tells a lens which executed spans it
must check without asserting that the rest is inert. The next paragraph stands.
The exception for author-drawn framing is the delta lens
below, handed the author's stated draws precisely in order to dispute them:
an anchoring accepted deliberately, like the delta boundary itself.

**Do not push the gate into the lens prompts.** Severity has to come from a reviewer
who does not know what you consider low-stakes. A docs-only change drew **two HIGH
findings**, both real and both acted on; a lens told to calibrate down for "it's only
docs" would have downgraded precisely those two — the companion names which change.
It is also the anchoring **No
framing** forbids. Report at full severity; gate at the point of action.

Say which one you applied **in the PR**, where a human reads it — the receipt
carries what the review did *not* cover (`override`, `bot_signal`,
`bots_behind_head`) and what it did (`lenses`) — not a prose rationale for
stopping. "The last round found
nothing" is not available as a reason if it never happened.

A further lever acts on what a round *contains* rather than on which of its findings
you act on, and it **replaces none of the above** — step 6's re-run stays
not-optional. Measured on a separate session, the damage was concentrated in one
place: **mechanisms added that no reviewer asked for became HIGH findings in a later
round**, while the fixes actually asked for held — the companion has the counts and
the trap inside them. So make each round *smaller*, not
fewer: `safety-critical-changes.md` rule 3 ("a fix round addresses only what the
review found") — a new mechanism gets filed, however squarely a finding prompted it.

**Batch the fix round into one commit and one push, and aim the re-run at the
delta.** Each push invalidates the current-head receipt, so each new head
costs another required review — a fix round landed as four pushes buys four
times the review its content needs. Land the round's accepted fixes together,
then hand the next round `git diff <last-reviewed-sha>...<head>` as its
highest-risk surface with the full diff still in scope, through
`panel_prompt.py --last-reviewed <last-reviewed-sha>`. Naming that boundary
reveals what a prior round covered — anchoring of a kind, accepted
deliberately because the full diff stays in scope, and bounded by taking
`<last-reviewed-sha>` from the recorded receipt's `--head` rather than from
the author's memory. (Promoted to doctrine without the cost measurement `#163`
Sink 2 asked for — the companion records that gap.)

**Outside the LOW rule, step 6's full pass is for a delta that contains behaviour.** A fix round
that touched executable code or executed prose gets the full re-run,
unchanged, except on a standard pull request past its second full pass
(below) — including a fix a lens prescribed verbatim: measured across the
loop, a remediation is its most defect-dense surface, not its safest, so a
lens-specified acceptance criterion is not self-validating (the companion
holds that refutation). Whether a change sits under
`safety-critical-changes.md` is the `review_class` `pr_watch` computes from
`review.safety_critical_paths`; state it in the PR alongside the prose class,
which the author draws. A fix round whose delta is record
prose only — deletions of record prose, trims, messages that act on
nothing — contains nothing that acts, and the proportionate re-check is **a
delta pass: one
lens over that delta, or both configured lenses when the change sits under
`safety-critical-changes.md`**. A deletion's class is the class of what the
deleted text was doing where it stood: text that bounded or qualified
executed prose — a caveat on an instruction, a precondition, a scope limit —
was executed prose however narrative it reads, and deleting it is a
behaviour-containing delta (the companion has the dropped-caveat
measurement).

**After the second full pass, a standard pull request's later rounds take the
delta pass at any severity.** `#1153` asked for this decision; the operator made
it on 2026-10-21, in the project's own discussion, and a comment on that issue
(https://github.com/topij/agentic-dev-kit/issues/1153#issuecomment-6313254957)
records it, after a team running agent reviewers on agent authors
reported that switching to diff-only re-review after its opening passes cut its
long review chains. **Two is a constant, declared here:** it is not a
`config/dev-model.yaml` key. The other mentions in this file, `pr-watch.md` and
`changelog.d/` restate it as "second full pass" or "two full passes", so change it
here and then find them with `grep -rn -e 'second full pass' -e 'two full passes'`
over those paths (`#1163`). It
narrows the paragraph above, which still governs until two full passes have
run on the pull request, and it applies only while all of these hold:

- the pull request's `review_class` is standard. A safety-critical pull request
  keeps the full two-lens re-run for every fix round that contains behaviour;
- the fix round adds no mechanism a finding did not ask for
  (`safety-critical-changes.md` rule 3), and is not the redesign *Read repeated
  findings in one place as design feedback* calls for. Either takes a full pass;
- the delta lens is handed both draws, as every delta pass is: the prose class
  drawn as executed, since the delta contains behaviour, and the
  safety-critical boundary. A disputed boundary is handled as above, and the
  full pass is owed.

The pass is the single-lens delta form: the lens *How many lenses* fixes for
the pull request, over
`git diff <last-reviewed-sha>...<head>` and its commit messages, with the
callers, invariants and tests needed to judge that diff, and the full diff
still in scope. Render it with `panel_prompt.py --last-reviewed <last-reviewed-sha>`
beside both draws, and with `--prior-dispositions` like any re-run. `--last-reviewed`
names that diff and its commit messages by sha and keeps the full diff and every
severity in scope; never use `--repair-boundary` for it, whose LOW-rule wording tells
the lens the opposite. It refuses a sha older than the branch's fork point,
`git merge-base <base> <head>`, whose delta would carry upstream commits as the fix
round (`#1166`). A branch that merged the base after the last reviewed head is in that
case too, and its next round is a full pass; the round after that has its delta again.
**Expect the remediation to carry the next defect** is what it is aimed with. Record it
as `fallback:delta` with `--compose-parent`, as below. A finding above LOW from
that pass is fixed and delta-reviewed again under this paragraph; it does not
restore the full pass by itself. The round budget still stops the loop at the
same point.

**Nothing in the engine checks these conditions.** `pr_watch` accepts a composed
`fallback:delta` receipt on a standard pull request whatever the reason it was
taken, as it already did for record prose and LOW repairs, and it counts no full
passes. So, like `--lenses` (`#32`), the route is the recording agent's claim: the
pull request names the two full-pass receipts it counts and says the round added
no unasked mechanism, where a reviewer can dispute both.

Either form is isolated, fresh-context, drawn from the panel's configured
lenses (`review.fallback_panel.lenses`), not minted for the occasion, and
recorded honestly as what ran — source the literal `fallback:delta`, never
Degraded mode's `fallback:<runtime>` (an author-context run the audit trail
must stay able to tell apart) and never
`review.fallback_panel.receipt_source` — with `--lenses` naming exactly the
lenses that ran, which is also what tells the two forms apart on the audit
trail, `--compose-parent <last-reviewed-sha>` naming the standing receipt the
pass extends, and `--head` the polled sha. A safety-critical pull request owes
two lenses on every pass, the delta pass included, so the poll render flags a
one-lens delta receipt there; on a standard pull request it reads a composed one
as what the pull request owes.

**The dual form is how a safety-critical change keeps rule 2's floor.**
Rule 2 wants two disjoint lenses before merge, and this file used to read
that, under head-bound receipts, as "the pass standing at the merging head
is the panel, whatever the last delta contained" — which priced a
three-line record-prose repair at a full two-lens panel, and bought
ship-the-known-defect twice in two days instead (the companion records the
pricing and the narrowing). What the dual form asserts is composition: both
lenses stood on the change at the reviewed head, both lenses stand on
everything after it, so every byte at the merging head has two-lens
coverage — across two passes rather than in one. For the record-prose route, the assumption composition
rests on — that the delta interacts with nothing — is exactly
the draw both delta lenses exist to dispute, independently. And composition
needs something to compose with: the dual form presupposes a full-panel
review standing at the last-reviewed head. After a Degraded-mode initial
review there is no two-lens pass to extend — rule 2 was already unmet, the
PR must already say so plainly, and no delta pass in either form repairs
that. The single-lens exit stays closed for this class. Disputes on a LOW
repair take the LOW rule above; other disputed verdicts still owe the full
panel. Nothing here changes operator merge authority.

**The delta is the diff plus the commit messages that land it** (`git log
<last-reviewed-sha>..<head>` — a message appears in no diff). A message is
executed prose by class, so the test on it is what executing it does: the
record-prose route requires messages that act on nothing — no closing keyword near a
reference, no instruction to a future reader, no claim a process consumes.
For the record-prose route, each delta lens reads both surfaces, and its first duty is to dispute both
stated draws — the prose class and the safety-critical boundary; "confirmed"
means both are confirmed. The launch prompt requires each lens to end its
report with **one verdict line per draw**, beginning with the draw's name:
`prose-class:` and `safety-critical:`. That prompt is assembled by
`panel_prompt.py --draw-prose-class` and `--draw-safety-critical`, which are the
**only** channel a draw takes, and it refuses one without the other. A LOW
repair's boundary goes to `--repair-boundary`, never into a draw, so it cannot
stand in for one (`#921`). `--carry-forward` renders under a heading about what
prior rounds *covered*, so a draw typed there is framing a full pass is not
entitled to hand a lens —
which is how full panels came to carry their author's draws before the flags
were separated. **Run a full pass with no draw flags at all** — and read
that as a rule for whoever assembles the prompt, not as a guarantee the engine
enforces. It cannot know which pass it is being run for, so the flags passed on
a full pass still render the draws: separating the channels removed the way
this happened by default, and closed nothing against doing it on purpose, which
is `#32`'s self-reporting gap arriving in one more place.
**Every verdict line is posted on
the PR by the cockpit, verbatim — both lenses' pairs, in the dual form —
through the `fallback:delta` receipt's own `--disposition`**, which posts them
before it records the receipt — quoting them all is what
closes selective quotation, and the posting is self-reported, like the
receipt: the verdict lines appear nowhere in git history, and the posted
lines are what make "no verdict yet" distinguishable from "confirmed" — so
they get the same outside-the-tree artifact rule the logged disposition
carries. The engine refuses a `fallback:delta` receipt unless that disposition
holds, under a `<lens>:` header line for each lens `--lenses` names, one
unadorned `prose-class:` and one `safety-critical:` line answered with the
whole word `confirmed` or `disputed` (`#921`; `check_delta_verdicts` in
`pr_watch.py` states the block rules in full). That catches a lens that
skipped a draw. It checks only the lenses `--lenses` names and only the verdict
word, reads text a rendered comment may hide, cannot tell a lens's line from
one the cockpit typed, and does not act on a dispute, so a
disputed safety-critical boundary still needs the operator's artifact below
before the receipt is recorded. A dispute from either lens moves the round toward more review,
never less. **Outside the LOW route, a disputed prose class is a behaviour-containing delta** — the
full pass is owed. **A disputed safety-critical boundary is stronger**:
treat the change as sitting under `safety-critical-changes.md` until the
dispute is resolved — and the resolution is an artifact the operator authors
on the PR, existing before any receipt or merge, never a relayed account by
the party that drew the boundary — with the panel at the merging head, and
operator-merge, never a self-merge over it. (A lens disputing that boundary
*downward* — the author drew safety-critical, the lens says not — changes no
pass: the round already ran at the stricter form, and a receipt carrying
more coverage than the class needed overclaims nothing. Post the verdict,
note the disagreement, leave the draw to the operator.) Record composition
mechanically: pass `--compose-parent <last-reviewed-sha>` with the
`fallback:delta` receipt. The engine requires a standing receipt at that exact
parent that meets the pull request's class — two lenses, or, when
`review_class` is standard, a one-lens `fallback:lens` pass — (or an
already-valid composed chain), proves each boundary is
ancestral, records the exact changed paths (both the source and destination of a
rename), preserves each pass's review-bot caveats, and revalidates the chain,
paths, and caveats on every poll. Missing objects, non-ancestry, a broken
boundary, path drift, or malformed caveat data invalidates the receipt. A receipt
whose disposition leaves a repair to commit takes `--repair-pending`, which keeps
`mergeable` false until the repair is pushed (`#1288`; `pr-watch.md` has the
order and the withdrawal).

Omitting `--compose-parent` preserves the legacy
current-head receipt shape, but it replaces the prior receipt and therefore is
not evidence of composed parent-plus-delta coverage. The posted verdict lines
remain the surviving outside-the-tree evidence for the author-drawn prose and
safety-critical classifications; the receipt establishes Git boundaries and
what the recorded passes covered, not that the posted verdicts are honest. A
logged disposition that produced no commit needs less
still: there is no new head, so there is nothing to re-review. The
single-lens form is one of the sanctioned single-lens passes *How many lenses*
lists, conditioned on the record-prose boundary, a reviewer-marked LOW
repair or a standard pull request's two full passes, not the author's own
risk assessment; the dual form is two-lens. The
delta pass moves no floor in either form: a PR's initial review takes the
full pass its class sets — or Degraded mode, only where isolation is
impossible — never a delta pass. The author still draws the prose class, states
it in the PR, and can draw it wrong — the same design-against weakness the live
two-class gate above carries.

**A loop therefore ends in exactly one of three states**, each leaving a
review artifact standing at the merging head — `#305` is the record of
running this loop before they were named:

- **A full pass at head finds nothing new.** The receipt is that pass's.
- **A round's findings are all disposed without a commit** — logged, filed,
  or replied-with-reason, per the gates above. No commit means no new head,
  so the standing receipt survives and step 6 has nothing to re-review.
- **A fix round lands, its proportionate re-check runs at the new head, and
  that re-check yields no further commit** — the delta pass for a LOW repair, or
  for any fix round on a standard pull request after its second full pass;
  otherwise the full pass for a delta
  containing behaviour or the delta pass for record prose, single- or
  dual-lens by the class rule above. A re-check that finds something
  re-enters the loop: its findings are fixed (a new fix round) or disposed
  without a commit (the second state, at the new head).

"The findings were minor" is not on the list: it is the second state only if
every finding actually took a sanctioned no-commit disposition, stated on
the PR. And a state being reachable is not a licence to reach it — the
blast-radius criterion above still says how hard to keep going while
severity is rising.

## Keep the record small

A record's defect surface is proportional to its length, and every correction
round adds to it. Measured across one session, **no HIGH was in executable
code** — the companion has the figures and the one case that shows prose is not
the same as inert. What ended the most expensive loop was **deleting** the
offending transcript rather than amending it again.

So, when writing a record — a graduation marker, a handoff block, a PR body, a commit
message:

- **State what was done, and what the checks do *not* establish.** Put the detail in the
  PR, where it is read once, rather than in the record, where it is maintained.
- **A record already carrying corrections should be shortened, not corrected again.** A
  claim that has needed repairing twice is doing more work than it can carry; cut it
  back to what you can stand behind.
- **Prose an adopter reads and executes against is not a record.** A workflow file, a
  `# Requires:` header, a docstring, a README instruction — these are code with worse
  tooling and sit in the first class. So does a commit or squash message, which can
  mutate tracker state, and so does any record standing in for a control: when the
  operator-approval step is substituted, the record *is* the control's artifact.

This is guidance on **writing** a record, not on reviewing one. It changes nothing about
which findings a round acts on, or when a loop stops.

**Three attempts to bound that have each opened a hole**, and their shared shape:
**each bound is settable by the author of the change under review.** The
companion names all three, because the natural next proposal is usually one of
them. The live two-class gate has that property too — the author picks the class
— so it is a weakness to design against, not a disqualifier on its own. What the
shipped gate adds is that the choice is stated in the PR, where a reviewer can
dispute it.

**A separate question, often confused with these: how many lenses.** None of the three
touched it, and none of them sets it. *How many lenses* does, from the
operator's declared `review.safety_critical_paths` rather than from anything
the author writes or judges about the change's size.

## Degraded mode

If the runtime lacks independent reviewer context but still satisfies *Credential-free reviewer execution*, fall back to
`review.fallback_commands.<runtime>` — one lens, in the author's context. It is
better than nothing and it is **not** a panel:

- record it as `fallback:<runtime>`, never the panel's `receipt_source`. The
  engine will not stop you doing otherwise — it cannot tell what ran. The
  honesty is entirely yours, which is the reason to write it down
- pass `--lenses` naming what actually ran, so the audit trail shows one lens
- for anything under `safety-critical-changes.md`, say plainly in the PR that
  rule 2 was not satisfied

A receipt should never claim more coverage than the review it stands for.
