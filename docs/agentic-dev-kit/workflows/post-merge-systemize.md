# Post-merge systemize

Scheduled pattern-finding across merged pull requests. Read each pull request's review
findings and originating tracker references, cluster findings by root cause, and ask:

> What recurring shape would a shared repository instruction, shared workflow, or
> configuration change have prevented?

This is the up-route of the friction flywheel. A cluster spanning at least
`systemize.pattern_threshold` distinct pull requests may become a rule proposal. A
single incident routes down to the configured friction log, or to a tracker proposal
when its severity reaches `systemize.tracker_severity`.

The cardinal discipline is no retro-policing. A run with no qualifying pattern is a
normal result. Do not turn one incident into standing doctrine, and do not add a second
runtime-specific copy of shared policy. When uncertain whether findings share a root
cause, keep them separate and route down.

## Resolve configuration

Read `config/dev-model.yaml` first, merged per leaf with the gitignored local overlay.
Every value used below comes from that merged configuration:

- `<handoff>`, `<friction-log>`, and `<engine-dir>` mean `paths.handoff`,
  `paths.friction_log`, and `paths.engines`.
- `<protected-branch>` and `<systemize-branch>` mean `vcs.protected_branch` and
  `vcs.systemize_branch_pattern`, with its documented date substitution applied.
- `<tracker>` and `<notify>` mean the configured `tracker` and `notify` sections.
- `<systemize>` means the complete `systemize` section:
  `systemize.analysis_tier`, `systemize.lookback_days`,
  `systemize.operator_logins`, `systemize.backfill_days`,
  `systemize.pattern_threshold`,
  `systemize.tracker_severity`, `systemize.batch_size`,
  `systemize.single_pass_max_prs`, `systemize.max_findings_prs_per_run`,
  `systemize.cache_pattern`, `systemize.digest_cache_pattern`,
  `systemize.report_root`, `systemize.report_pattern`, `systemize.fetch_engine`,
  `systemize.digest_engine`, `systemize.heartbeat_engine`,
  `systemize.commit_subject`, and `systemize.pr_draft`, plus — in engine-backed
  mode only — `systemize.heartbeat_job` and `systemize.heartbeat_pattern`. Their
  values are not restated here. `systemize.refuted_flag_min_findings` and
  `systemize.refuted_flag_percent` are optional, like `subprocess_timeout_seconds`:
  a configuration that omits them reads `5` and `50`, and the digest records the
  values it applied. `systemize.enforcement_table` is optional too: a configuration
  that omits it runs the shared-rule route without an enforcement table.
- A workflow invocation means the current runtime's native adapter: `/name` in Claude
  Code or `$name` in Codex.

Validate every required `<systemize>` key before fetching anything. The two heartbeat
keys are required only when the complete engine set selects engine-backed mode; an
LLM-only run neither reads nor requires them. A missing key is a
hard stop that names the key and tells the operator to rerun `./init.sh` or add the
documented value. Do not silently substitute the shipped default: doing so would make
the tracked config stop being the effective contract.

Validate values as well as presence:

- `lookback_days`, `backfill_days`, `pattern_threshold`, `batch_size`,
  `single_pass_max_prs`, and `max_findings_prs_per_run` are positive integers, not
  booleans; `pattern_threshold` is at least `2` so a single incident cannot become
  standing doctrine.
- `backfill_days` is at least `lookback_days`; `batch_size` is no greater than
  `single_pass_max_prs`, which is no greater than `max_findings_prs_per_run`; and
  `pattern_threshold` is no greater than `max_findings_prs_per_run`.
- `refuted_flag_min_findings` and `refuted_flag_percent`, when present, are positive
  integers, not booleans, and `refuted_flag_percent` is at most `100`.
- `enforcement_table`, when present, is a repository-relative `.md` file path without
  `..`, outside `report_root`, `state.dirname` and `.git`, compared without regard to
  case, and is none of the run's control inputs (`AGENTS.md`, `CLAUDE.md`, this
  workflow, `paths.friction_log` or `paths.handoff`).
- `tracker_severity` is one of the canonical severities defined in Step 1.
- `operator_logins` is a sequence of unique, non-empty forge logins. Normalize by
  trimming ASCII whitespace and lowercasing ASCII letters while preserving every other
  character, then require uniqueness and compare exactly. Never use a prefix, display
  name, inferred repository owner, or current authentication identity as a substitute.
- cache, digest, report, and (engine-backed) heartbeat patterns are non-empty
  repository-relative paths; `heartbeat_job` is a non-empty string;
  `report_root` is a non-empty repository-relative directory other than the repository
  root; configured engine names and `commit_subject` are non-empty strings; and
  `systemize.pr_draft` must be `false`. This workflow completes the proposed patch before
  pull-request creation, so it has no material unfinished-work window that must already
  exist remotely. A `true` value hard-stops before any artifact or forge write instead
  of manufacturing a draft window.

Before any derived write, substitute the selected date, `{window}` as the selected
lookback followed by `d`, and `{mode}` as `live` or `test`. Require all three placeholders
in each artifact pattern so normal, backfill, test, and combined entry points cannot
overwrite one another on the same date. Treat the configured cache, digest, and
heartbeat patterns as logical `state.dirname` paths. Resolve the shared state-path package beneath
`<engine-dir>` at `<engine-dir>/lib/state_paths`; its absence is a required-capability
failure even in LLM-only mode. Require `state.dirname` to match that resolver's declared
`STATE_DIRNAME`; a mismatch is a hard stop because the resolver does not take that
directory from config. Require the matching lexical prefix, remove it, then call the
shared state-path write resolver with `mkdir=False` during preflight. That resolver must
honor `DEVKIT_STATE_ROOT` and
`.devkit_state_root`; its returned state root is the allowed cache/digest root even when
the sandbox is outside the checkout. Do not write those logical paths directly beneath
the worktree. Resolve an existing cache or digest through the shared state read resolver
so its newer sandbox-or-production selection remains authoritative, and record the
actual resolved paths. Resolve the report beneath `systemize.report_root` inside the
repository.

Against each resolved allowed root, reject an absolute configured fragment, `..`
traversal, a parent or target symlink that escapes its resolved allowed root, a report
path outside the repository, a collision among the canonical artifact paths, an existing
non-regular target, or a target already tracked by Git. For every existing artifact
target, require a link count of exactly one and compare its device/inode identity with
the other artifact targets plus tracked and control inputs; reject any alias. Also reject
a target matching a repository control input such as the merged config or an active
instruction/workflow, whether tracked or not. A configured output label does not make
its destination safe.

An existing regular target is not presumed to be derived output. Before replacement,
parse its identity fields without following links and require the expected artifact
kind, schema version, byte-equal complete run identity, and matching recomputed identity
digest. An unreadable target, missing or malformed identity, foreign artifact kind, or
identity mismatch is a hard stop naming the path. Do not rotate, delete, or replace it;
tell the operator to inspect and move it or select a different configured pattern. Only
a validated same-run artifact may be reused. Create parents only after every path and
identity check passes, then publish derived files by atomic replacement.

An invalid value is a hard stop naming the failed invariant. Do not coerce a scalar or
repair relationships in memory: the operator must correct the shared configuration.

`systemize.analysis_tier` must name a key under `models.tiers`. Apply the current
runtime's `models.runtime_mappings` value only when its launcher exposes the relevant
model or effort control. Otherwise state that the tier is instructed guidance. Never
claim that a launcher switched model or effort merely because the config requested it.

Compute the resumability fingerprint identically in every runtime. Parse the complete
effective configuration after applying the local overlay, then encode
`{"schema":"post-merge-systemize-config-v1","config":<effective-config>}` as UTF-8
using RFC 8785 JSON canonicalization. Reject a non-string mapping key, a non-JSON scalar,
or a non-finite number rather than coercing it. The canonical bytes have mapping keys
sorted recursively, no insignificant whitespace, JSON booleans and nulls, and UTF-8
non-ASCII characters emitted directly. Hash those exact bytes with SHA-256 and record
`config_fingerprint` as `sha256:<lowercase-hex>`. Do not fingerprint
runtime-discovered tools, credentials outside the merged config, or a runtime-specific
subset. A runtime unable to produce that encoding stops before artifact reuse or write.

After forge preflight supplies the repository and protected-branch head, construct the
run identity as the RFC 8785 canonical JSON object
`{"schema":"post-merge-systemize-run-v1","forge_repo":<repo>,"window_days":<days>,"protected_branch_head":<sha>,"config_fingerprint":<fingerprint>,"execution_mode":<live-or-test>}`.
Hash its canonical UTF-8 bytes with SHA-256 as
`run_identity_digest: sha256:<lowercase-hex>`. Raw and digest JSON artifacts carry
`artifact_kind`, `schema_version: 1`, the complete `run_identity`, and that digest at
top level. The report's first line is an HTML comment containing the same fields as one
RFC 8785 JSON object; its `artifact_kind` is `post-merge-systemize-report`.

## Authoritative safety declaration

The outcomes in this table are normative and take precedence over all later prose and
runtime adapters. If any later or runtime-specific instruction conflicts with a row,
stop before the disputed action, record `workflow safety contradiction` in the report
when a safe report path is already available, and perform no disputed write.

| Policy id | Required outcome |
|---|---|
| `unknown-argument` | `stop-before-preflight` |
| `unsafe-artifact-target` | `stop-before-derived-write` |
| `existing-artifact-identity` | `stop-unless-kind-and-run-identity-match` |
| `test-mode-route-write` | `prohibit-branch-commit-pr-friction-tracker` |
| `tracker-without-payload-approval` | `flagged-friction-route-no-tracker-write` |
| `unverified-external-dispatch` | `marker-read-back-before-dispatch-or-operator-hold` |
| `dirty-caller-destination` | `stop-rule-route-preserve-operator-edit` |
| `runtime-policy-override` | `shared-declaration-wins-and-stop` |

## Entry points and execution context

The accepted keywords are `backfill` and `test`; they may be combined. Reject any
unknown argument before preflight.

- With no `backfill`, use `systemize.lookback_days`.
- With `backfill`, use `systemize.backfill_days`.
- With `test`, perform real read-only fetch and analysis, then render the proposed
  routes in the final output. Test mode may write only the derived cache, digest,
  report, configured local heartbeat state in engine-backed mode, and an optional
  notification prefixed `[TEST]`; it must not write a branch, commit, pull request,
  friction-log entry, or tracker item. The notification is a real optional external
  write, not an approval or a simulated receipt.

Non-interactive runs never wait for operator input. If an action requires approval and
the invocation does not already carry that explicit approval, preserve the proposal in
the report and take the documented degraded route. Interactive runs may ask for tracker
approval after presenting the exact proposed tracker payload.

The workflow is single-session but resumable from its durable files. Before retrying a
failed run, inspect the report and configured cache/digest paths for the same window.
Reuse an input only when its recorded forge repository, window, protected-branch head,
and config fingerprint match the new run. Never repeat an external write merely because
the previous process ended before its final summary; verify the pull request,
notification, and tracker destination first. A tracker create or notification send is
verified by its idempotency marker under *External dispatch records* below.

## Capability contract and preflight

Report each capability as `ready`, `degraded`, or `stop`, with the discovered mechanism
or actionable reason. Capability names are runtime-neutral; use the current runtime's
available connector, API, or CLI without copying its tool name into this workflow.

Build the trusted review-source set before the forge read. Operator sources are the
exact normalized identities in `systemize.operator_logins`. Configured-reviewer sources
are the exact normalized `review.bots` identities plus only their explicitly listed
`review.bot_author_aliases`; never infer aliases. Ignore human review or discussion from
every other identity. An empty operator list honestly excludes operator-authored
findings; if the union of operator and configured-reviewer identities is empty, stop
with an instruction to configure at least one trusted review source.

| Capability | Class | Preflight and unavailable behavior |
|---|---|---|
| Repository/config read | required | Confirm the repository root, merged config, `<friction-log>`, and protected branch. Missing or unreadable input stops the run. |
| Forge merged-PR read | required | Prove authenticated access by reading the target repository and a bounded merged-PR page. Missing access or incomplete pagination stops the run. |
| Shared state-path resolver | required | Resolve `<engine-dir>/lib/state_paths` and prove non-creating write resolution plus existing-artifact read resolution. Missing or unusable resolution stops before any artifact write. |
| Deterministic fetch/digest/heartbeat set | optional, atomic | Resolve every configured engine under `<engine-dir>`. All present selects engine-backed mode; all absent selects LLM-only mode; a partial set stops rather than mixing incompatible artifacts. |
| Forge/git PR write | conditional | Required only for a qualifying rule route. If unavailable, preserve the proposed patch and evidence in the report; make no partial branch or PR write. |
| `pr-watch` workflow | conditional | Required before calling a created rule PR complete. If unavailable, leave the PR unmerged, mark review follow-through owed, and report the gap. |
| Tracker create | optional and approval-gated | Missing access degrades to a flagged friction-log proposal. Available access still does not authorize a write. Create access without an authoritative search for the idempotency marker is also unavailable access. |
| Notification | optional | Missing backend or target degrades to the report plus final output. Notification is never the only durable result. |
| Configured reviewer | optional for this workflow | A ready PR may engage it. Unavailability follows `pr-watch`'s shared fallback policy; it never waives review or authorizes merge. |

The engine-backed set is an enhancement, not a prerequisite for runtime parity; its
interface is under *Engine interface* below. LLM-only mode must
produce the same normalized digest and report fields, but it must label clustering and
source classification as agent-executed rather than engine-verified.

Finish preflight before writing a heartbeat, cache, or report. On a hard stop, print the
failed capability and the exact remediation; do not create a failure notification when
notification itself was the failed capability.

## Durable artifacts

Every run may maintain the derived artifacts using the configured patterns. In test
mode they, configured local heartbeat state in engine-backed mode, and the optional
`[TEST]` notification are the only permitted writes:

- the fetched merged-PR bundle at `systemize.cache_pattern`;
- the normalized review-finding digest at `systemize.digest_cache_pattern`;
- the run report at `systemize.report_pattern`;

Outside test mode, routes may additionally produce:

- routed repository changes: a friction-log append or a proposed shared-rule branch and
  pull request;
- an optional notification that links or points to the report and routed artifacts;
- an optional tracker item only after explicit operator confirmation.

The report is load-bearing. Write it before any external route and update it after each
attempt so a retry can distinguish proposed, attempted, and completed actions. Include:
the forge repository, window, protected-branch head, config fingerprint, execution mode,
capability preflight, cache/digest locations, capped-input status, candidate clusters,
route dispositions, each shared-rule proposal's net line change and the text it
considered folding into, its enforcement level and, for a check, its proof (pull request,
revision, command and failing output), the dispatch records below, external identifiers
actually created, incomplete actions, the next safe resume step, and for the run as a
whole whether the enforcement table was configured. Do not record a tracker identifier,
notification receipt, review receipt, or pull-request URL that was not actually returned
by that integration or observed by the marker read-back below.

Cache, digest, state, and report files are derived output. Do not add them to a rule PR.

### External dispatch records

A tracker create and a notification send each carry an idempotency marker and a
dispatch record in the report, so a resumed process can tell "never sent" from "sent,
but the receipt was lost" by searching the destination for the marker. Without the
marker a resume can search only by title, which proves nothing.

The `unverified-external-dispatch` row governs every dispatch whose outcome is not yet
known. That covers every tracker create, which searches for its marker before the
first create as well as a retry. For a notification it means a record left at
`attempting`, `failed`, or `ambiguous`. A notification's first send, with no record for
its key, has no earlier attempt to verify.

**Tracker marker.** Give each cluster an id when the report first records it, made of
lowercase ASCII letters and digits only, unique within the run. When the tracker route
builds a proposal, canonicalize `{title, body_without_marker, project, labels}` with RFC
8785 and hash it with SHA-256 as `payload_core_digest: sha256:<lowercase-hex>`. The
marker is
`<!-- systemize-payload:<run_identity_digest>:<cluster-id>:<payload_core_digest> -->`.
Append it to the body after a blank line, then canonicalize the final
`{title, body, project, labels}` and hash it separately as `payload_digest`. The marker is
therefore part of the exact payload the operator reviews, and no digest is hashed into
itself. Approval binds `payload_digest`. The flagged friction-log route preserves the
same final payload, marker included.

**Notification marker.** The key is `systemize-notify:<run_identity_digest>:<kind>`, where
`<kind>` is `summary` or `failure`. It is the message's final line, verbatim, because a
notification backend may render an HTML comment literally. A failure notification sent
before the run identity and the report exist carries no key and has no record, because
neither exists yet.

**The record.** Each operation has one record in the report, written before the operation
is first attempted: the operation (`tracker-create` or `notification`), the cluster id
for a tracker create, the marker, both digests for a tracker create or the rendered
payload's digest for a notification, the destination, the approval evidence for a
tracker create (who approved, and the approved `payload_digest`), the status, the
verified route, the returned identifier, and the marker-search result. The status is
`proposed`, `attempting`, `verified`, `failed`, or `ambiguous`. The verified route is
`created-and-read-back` or `found-by-read-back`.

**Dispatch order.** Before a tracker create, whether first attempt or resume:

1. Recompute `payload_digest` from the recorded payload and require it to equal the
   approved digest. A resumed run takes the payload and marker from the report and never
   re-derives them from a fresh clustering pass.
2. Search the tracker destination for the exact marker, completely and
   authoritatively, and record the complete match set.
   - **One match whose read-back payload digest equals the approved digest:** record
     `verified` with `found-by-read-back` and its identifier. Do not create.
   - **Several matches, a match whose payload differs, or a search that is unavailable,
     incomplete or unreadable:** record `ambiguous`, create nothing, and hold the route for
     the operator with the match set in the report.
   - **An authoritative empty result:** continue.
3. Atomically replace the report with the record set to `attempting`. If that write
   fails, do not dispatch.
4. Create. On a success response, read the item back and require the exact project,
   title, body, labels, marker, and returned identifier before recording `verified` with
   `created-and-read-back`. A read-back that is unavailable or does not match exactly is
   `ambiguous`: create nothing further and hold the route for the operator with the
   response and the read-back in the report.
5. On a failed or missing response, search by the marker again before anything else.
   One exact match is `verified` with `found-by-read-back`. An authoritative empty
   result is `failed`: the create provably did not land. Anything else is `ambiguous`.

A `failed` create is retried only after the operator confirms the same `payload_digest`
again. A resumed process that finds `attempting` or `ambiguous` begins at step 1 and
never creates on the strength of the record alone. A report that shows a tracker route
past `proposed` without a complete dispatch record, including one written before these
records existed, gives a resume no marker to search by: hold that route for the
operator and create nothing.

A notification send uses its key the same way, except that the first send needs no
read-back: a validated same-run report with no record for the key permits it. Persist
`attempting` before the send and record the returned receipt as `verified`. A record
left at `attempting`, `failed`, or `ambiguous` permits another send only after a
complete, authoritative read-back of the destination finds no message carrying the key.
One message carrying it is `verified` with `found-by-read-back`, and several are
`ambiguous`. A destination that cannot be read back leaves the record `ambiguous` and
the notification unsent. The report and final output still carry the summary, because
notification is never the only durable result.

An `ambiguous` or `failed` record leaves its route incomplete, not the run failed. The
report names the marker, the match set, and the operator's next action.

## Step 1 — Fetch and normalize merged-PR evidence

In engine-backed mode, start the configured heartbeat before the fetch, invoke the
configured fetch engine for the selected window, then invoke the configured digest
engine. The process exit status is authoritative: a warning beside a successful status
is informational; a non-success status is a hard stop. Record the stderr summary and
the emitted artifact paths.

In LLM-only mode, use the proven forge-read capability to fetch every merged pull
request in the selected window with complete pagination. For each pull request collect:
identity and merge revision, review comments and review objects, configured-reviewer
findings, operator review findings, file paths, source text, source identity, severity
when the source supplies one, addressed state, and originating tracker
references. Plain discussion without a review finding is not evidence for a cluster.

A finding is the root comment of a review thread, the non-empty body of a review
object, or a typed line of a fallback-panel disposition comment (below), whose author is
a trusted source. Replies and other pull-request discussion comments are context, not
findings. **Addressed state comes from the forge's thread resolution,
never from reply text.** A thread the forge reports resolved is `addressed`; an
unresolved thread the forge reports outdated is `outdated`, which is inconclusive and
stays distinct; any other unresolved thread is `unaddressed`; a review-object body has
no thread and is `unevidenced`. Every state except `addressed` counts toward the
unaddressed finding count below. Reply text such as "fixed in `<sha>`" is not
evidence: it misses resolutions made without a reply and decays as threads go outdated.
Classify a collected finding as operator or configured-reviewer evidence only after its
source identity exactly matches the trusted set established during preflight.

**Fallback-panel findings** reach the pull request only as the discussion comment
`pr_watch.py --record-review --disposition` posts, so they are read from there (`#772`).
A comment is a disposition comment only when its author is a trusted source *and* its
body begins with the header that engine writes, line for line: the
`<!-- pr-watch:disposition head=<sha> -->` marker, the `## Review disposition — `
heading, a blank line, then `- reviewed head:` naming the marker's sha in backticks,
`- review source:` in backticks, and `- lenses:` as a comma-separated list. The marker
or the heading alone makes nothing evidence, and neither does any prose. In the prose
after the header, each finding is one line of the grammar
[Typed dispositions](../fallback-review-panel.md#typed-dispositions) sets:

```text
<lens> [R<k>] F<n> <SEVERITY> [regression]: <stance> — <route, citation or objection>
```

The line may sit behind a `- ` or `* ` bullet or open with a backtick. `<stance>` is
`accept`, `dispute-evidence` or `dispute-concern`, and `<SEVERITY>` is the lens's label,
kept as the source severity and normalized by the table below; a line without one has
an absent label. The label is letters, digits and hyphens; any other character, a space
inside a lens name, or the parts in another order leaves the line unmatched.
`regression` marks a lens-marked regression; it and the stance are read in any case.
`R<k>` names the round a line came from: a lens numbers its findings afresh each round,
so a comment carrying several rounds tags each line. A line is skipped when it is
quoted (`>`), inside a fenced block or an HTML comment, when its lens is not in the header's
`- lenses:` list, when its stance is anything else, or when its `<lens> [R<k>] F<n>`
already appeared earlier in the same comment. Across comments at the same reviewed
head, a later line for the same `<lens> [R<k>] F<n>` replaces the earlier one, because a
correction is posted after what it corrects. Each such finding records its `stance`,
its `reviewed_head`, its `review_round` (`k`, or null), and a source carrying the
comment author's trust class plus the `lens` and the header's `review_source`; its path
and line are null, its id is `disposition:<comment-id>:<lens>:F<n>`, with `R<k>:` before
the `F` on a tagged line, and its text is the line.

`scripts/lib/markdown_fences.py` decides which lines are fenced or commented, line by
line and in linear time. A fence is three or more backticks or tildes, at most three
spaces in, optionally behind list markers; a backtick fence with a backtick after the
run opens nothing. It closes on a run of the same character, at least as long, with
nothing after it, at most three spaces past the opener's content column (the column
after its list markers, or 0); a closer deeper than that is content. A fence opened
behind list markers also ends, as CommonMark ends its list item, at the first non-blank
line left of its content column, and that line is read afresh: as text, or as a fence
or comment that opens. A
`<!--` in a fence's opening line is part of that line, `<!-->` and `<!--->` are whole
comments, and nothing after a `-->` opens a fence. A fence or comment left unclosed runs
to the end of the comment body. This follows CommonMark 0.31 for those cases and
differs from it elsewhere, as the module's docstring lists, because list items and
other containers are not modelled: a line indented four or more spaces is read, not
taken as indented code, so a fence indented that far from the line's start opens
nothing, even under a nested list marker, while a fence after a list marker opens however
many spaces precede it; a fence opened in a list item's continuation with no marker of its own, or
a comment opened in a list item, does not end with the item; a `<!--` in the middle of
a line hides what follows it even when no `-->` comes; and block quotes, other HTML
blocks and link reference definitions are not modelled. Each of these can hide a line
CommonMark shows, and each can also read a line CommonMark hides, because one delimiter
read differently leaves the lines after it out of step. Write disposition lines
unindented, outside lists, as `pr_watch.py --record-review --disposition` posts them.

A disposition's addressed state is its stance, under the same rule thread resolution
follows: evidence the author answered the finding on the pull request. `accept` and
`dispute-evidence` are `addressed`. `dispute-concern` is `unaddressed` at `high` or
`critical`, on a line marked `regression`, and on a line whose label is absent or not
in the table, since none of those is known to be closable by concern; below `high` it
is `addressed`. Thread and review findings carry a null `stance`, `reviewed_head` and
`review_round`.

Normalize every source severity before ranking, capping, or routing. Preserve the
source label beside the normalized value. The canonical order is
`low < normal < high < critical`: `low`, `minor`, `info`, and `informational` map to
`low`; `medium`, `moderate`, `normal`, `warning`, an absent label, or an unrecognized
label map to `normal`; `high` and `major` map to `high`; and `critical` and `blocker`
map to `critical`. Match labels case-insensitively after trimming whitespace. Retain a
numeric or custom source label, normalize it to `normal`, and record the unmapped-scale
limitation in the report; do not invent a source-specific mapping. The threshold route
includes severities at or above `systemize.tracker_severity` in this order.

From the normalized evidence, form the finding-bearing pull-request candidates. Before
serializing or accepting a digest, rank them by maximum normalized severity descending,
then unaddressed finding count descending, then total finding count descending, with
pull-request identity ascending as the stable tie-breaker. Apply
`systemize.max_findings_prs_per_run` to that ordered list. The digest's `prs[]` is exactly
this capped finding-bearing set; preserve the full fetched population in the raw bundle
and record every omitted pull-request identity plus the uncapped finding-bearing count.

Write the full raw bundle, then normalize the capped digest to the shared shape needed
below:

- `window`, `forge_repo`, `protected_branch_head`, and `config_fingerprint`;
- `prs[]`, each with pull-request identity, tracker references, and `findings[]`;
- each finding's source, path, original severity, normalized severity, addressed state,
  guideline-citation state, and cleaned text — the citation state is `cited` when the
  finding names an active instruction or shared-workflow path or carries the reviewer's
  own guideline marker, with the matched evidence recorded;
- input-cap state and the configured batching values;
- `reviewer_tally` (`#1157`), computed over every finding in the fetched window, not
  only the capped `prs[]`:
  - `sources[]`, one per source sorted by key: `lens:<lens>` for a panel finding,
    otherwise `<trust class>:<normalized login>`. Each has `findings`, `by_addressed`
    counting all four addressed states, `by_stance` counting the three stances (null
    for a source without typed stances), `refuted` (the `dispute-evidence` count, or
    null) and `refuted_flag`. The flag is true when `refuted` is not null, `findings`
    is at least `refuted_flag_min_findings`, and `refuted × 100` is at least
    `refuted_flag_percent × findings`.
  - `rounds[]`, sorted by pull request: `{pr, rounds}` for each pull request with at
    least one trusted disposition comment, where `rounds` is the larger of its distinct
    reviewed heads, a clean round included, and its highest `R<k>` tag. A round that
    leaves findings records `--record-round`, not a disposition comment, so an untagged
    pull request's count is a lower bound on its rounds-to-pass.
  - the two flag values applied.
- `findings_pr_count = len(prs)` after the cap,
  `single_pass_recommended = (findings_pr_count <=
  systemize.single_pass_max_prs)`, and `n_batches =
  ceil(findings_pr_count / systemize.batch_size)` (zero when the count is zero).

Engine-backed and LLM-only digests obey this same normalized schema. After either path
produces a candidate digest, recompute the ordered capped identities from the raw bundle,
then recompute the count, recommendation, and batch count from the configured values.
Stop if the artifact's `prs[]`, cap disclosure, or derived fields disagree; a digest
cannot select its own evidence or working-set policy. A cap is a bounded analysis, not
permission to describe the whole window as reviewed.

Verification compares every finding's identity and non-text evidence, including source,
severity, addressed state, stance, reviewed head and citation evidence, plus the pull
request's counts and references and the whole `reviewer_tally`. Only cleaned `text` and its `text_truncated` flag may differ; both retain
their schema types. Removing, adding or altering finding evidence stops verification.

If the fetched bundle contains no merged pull request, write a complete report saying
there was nothing to systemize, optionally notify, complete the configured heartbeat in
engine-backed mode, and exit successfully.

After the digest is durable, tick the configured heartbeat for clustering in
engine-backed mode.

## Engine interface

The three configured engines are installed together beneath `<engine-dir>` and
resolve the merged configuration themselves. Each takes `--mode live|test`,
`--window-days <n>` (the selected `lookback_days` or `backfill_days`; any other value
stops), and `--date YYYY-MM-DD` (the selected UTC date). The window is the `<n>` whole
UTC days ending with that date. Exit `0` prints one JSON envelope naming the
artifact paths and `run_identity_digest`; exit `1` is a hard stop with one stderr line
naming the failed check; exit `2` is a rejected invocation. Each refuses to run from a
partial engine set.

`systemize.subprocess_timeout_seconds` bounds each forge subprocess and artifact Git
tracking read. It must be a positive integer; an older configuration that omits it uses
the default `60`. A timeout or failed tracking read stops before the failing engine publishes its target artifact; a heartbeat started before the fetch remains available for error completion.

1. `heartbeat_engine start` — before the fetch. The heartbeat state is bound to the
   job, window, date, mode and config fingerprint, because the run identity needs the
   protected-branch head the fetch has not read yet.
2. `fetch_engine` — writes the raw bundle and prints the run identity digest.
3. `digest_engine` — writes the capped digest. With `--verify <path>` it writes
   nothing and instead checks the digest at `<path>` against the raw bundle; use it on
   an LLM-only digest too.
4. `heartbeat_engine tick --step digest --run-identity-digest <digest>`, then one
   `tick --step cluster --slice <i>/<n>` per analysis slice. The recorded run identity
   may not change and a slice may not regress.
5. `heartbeat_engine complete --reason complete|error` — the final write.

A concurrent heartbeat writer, a tick or completion without a start, a write after
completion, or a foreign heartbeat identity is a hard stop. Fetch and digest likewise
hold a lock beside their artifact from the ownership check through the write, and
re-check ownership just before replacing it, so a concurrent run of the same window,
date and mode is refused rather than overwritten. A held lock means a writer is running
or died mid-write; confirm no run is active before removing it.

## Step 2 — Cluster by root cause

Read the digest, never the larger raw bundle. A finding already addressed in its pull
request rarely needs a single-incident route, but it can still support a recurring root
cause. A guideline citation is evidence that an existing rule participated in review,
not evidence that a new rule is needed.

Use one analysis pass only when the validated `single_pass_recommended` value is true.
Otherwise process exactly `n_batches` slices of `systemize.batch_size`, record candidate
shapes from each slice, and reduce them into a single cluster set. In engine-backed
mode, tick the configured heartbeat after each slice. A slice boundary never changes
cluster membership; union distinct pull-request identities before comparing a cluster
with `systemize.pattern_threshold`.

A finding its reviewer classed *pre-existing* (the panel doc's *Pre-existing findings*)
names a defect older than the pull request that carried it. Cluster it by the code it
names, never as evidence about how that pull request was written. When the review already
linked a ticket for it, the report cites that ticket rather than routing it again.

Cluster by causal shape, not similar wording. For each cluster record:

- a root-cause sentence;
- the distinct pull-request identities carrying it;
- the review sources;
- a representative excerpt within source-quotation limits;
- whether an existing shared instruction or workflow already covers it;
- the proposed route and why it meets that route's configured threshold.

Before proposing a rule, search active repository instructions and shared workflows for
an existing rule that covers the shape. If one exists, do not duplicate it. Record a
rule-citation in the report. If the recurrence shows that the existing instruction is
unclear or incomplete, propose the smallest edit to that shared source and label it as a
tightening, not a new rule.

Uncertain or disputed clusters route down as separate incidents. This workflow does not
classify review-evidence deltas and must not infer record-only semantics from filenames,
paths, or prose. Any PR review needed for its own edits follows the shared `pr-watch` and
fallback-panel doctrine unchanged.

### Authoritative routing declaration

Evaluate these rows from top to bottom after disputed clusters have been separated into
incidents. Every cluster receives exactly one route. A below-threshold cluster never
disappears merely because `systemize.pattern_threshold` is greater than its distinct
pull-request count.

| Route id | Match | Severity | Required route |
|---|---|---|---|
| `covered` | Existing shared instruction is adequate; no tightening proposed | any | `report-rule-citation` |
| `pattern` | Distinct PR count meets or exceeds `systemize.pattern_threshold` | any | `shared-rule` |
| `single-high` | Below threshold and distinct PR count equals `1` | At or above `systemize.tracker_severity` | `tracker-approval` |
| `below-threshold` | Below threshold; all remaining clusters | any | `friction-log` |

## Step 3 — Route findings

### Shared-rule route

A cluster meeting `systemize.pattern_threshold` may produce the smallest change that
would have prevented the root cause. Choose its level in this order and take the first
that works (Principle #8, *Mechanism over memory*):

1. **Structural change**: change the code, layout or config so the mistake cannot be
   made.
2. **Check**: a lint rule, test or hook whose failure message names the fix.
3. **Prose rule**: an instruction, shared-workflow or config-comment edit, only for a
   judgement call a check cannot make.

The proposal names the level it chose and why each higher level does not work. A
proposed check carries its proof: run against the code of at least one pull request in
the cluster it fails, and on the patched base it passes. Run it at the revision that
carried the mistake (the pull request's head before its fix, or the merged commit when
the mistake reached the base), in a detached worktree of its own and never in the
caller's checkout. The proof names that pull request, the revision, the command and the
failing output, so a reviewer of the proposal can rerun it. A check that cannot be shown
failing on a real past mistake is not proposed as a check.

When `systemize.enforcement_table` is configured, read that table before proposing a
prose rule. A cluster whose root cause matches a row marked `judgement, unenforced` is a
recurrence of an unenforced rule: say so, and reconsider level 2 before writing more
prose. Each shared-rule proposal adds or updates its row (the rule, where it is written,
and what enforces it) in the same patch, creating the file with the header row
`| Rule | Where it is written | Enforced by |` if it does not exist. The *Enforced by*
cell is exactly `judgement, unenforced` when nothing stops a violating change: a review
preflight, a pull request template checkbox or a warning names itself in a note beside
the table, not in that cell. When the key is absent, report the table as
unconfigured and skip this paragraph.

Prefer the narrowest shared repository source. Do not edit a Claude or Codex adapter unless the
finding is genuinely about that runtime's invocation or capability translation. Draft
the edit by [`writing-for-agents.md`](../writing-for-agents.md).

State each proposal's net line change on the files it edits (lines added minus lines
removed, per file and in total, as `git diff --numstat` prints it for the proposed
patch), and re-read it with `git diff --cached --numstat` from the staged patch before
the pull request opens. A proposal that adds lines also names the existing text
it considered folding the rule into, and why that did not fit. A rule folded into the
text it extends adds fewer lines than the same rule written beside it, and an instruction
file with a `doc_budgets` entry in `config/dev-model.yaml` (the shipped config has one
for `AGENTS.md`) is reported over budget by `check_doc_budget.py`, which the runtimes'
SessionStart hooks run.

Add a provenance marker beside each proposed rule:

```text
<!-- systemize:YYYY-MM-DD pattern; PRs #a,#b -->
```

Never switch branches in the caller's checkout or use it as the rule PR's staging area.
Determine the intended destination paths first. If one is staged, modified, or untracked
in the caller checkout, stop the route and preserve the proposal in the report; do not
blend an operator's local edit into the systemize patch. Unrelated caller changes remain
untouched.

Fetch the configured protected branch, then create a fresh isolated Git worktree and
`<systemize-branch>` from its current origin ref. If the branch or worktree already
exists during a resume, verify its base identity, intended patch, and clean status rather
than recreating or overwriting it. If a clean isolated worktree cannot be established,
stop the PR route with the patch preserved; branch-switching the caller checkout is not
a degraded path.

Re-read the destination files in that isolated worktree and apply the proposal to the
fresh base. Before committing, require a clean index before staging, stage each intended
path by name, and prove the staged path set equals the intended destination set exactly.
Any pre-existing change, extra staged path, or missing intended path stops the route.
Commit with `systemize.commit_subject`; never commit derived output. Push and create the
pull request ready for review by binding the validated `false` `systemize.pr_draft`
directly. Immediately run the native `pr-watch --assert-ready` correction, then require
the read-back draft bit to be `false` before the normal `pr-watch` loop; a failed
assertion or a failed, ambiguous, or draft response stops the route operator-held.

The pull-request body gives each pattern's shape, evidence pull requests, review sources,
and exact shared rule location. It makes no merge claim. After creation, invoke the
native `pr-watch` workflow. Its shared review semantics, prompt construction, receipt
schema, delta routing, and stop conditions remain authoritative. Do not merge this rule
PR from `post-merge-systemize`; the operator reviews and decides it.

If branch, push, or pull-request creation fails, preserve the patch and evidence in the
report, stop that route, and do not retry blindly.

### Friction-log route

Append a normal single incident under the most fitting existing heading in
`<friction-log>`, following that file's local format. Include the source pull request,
review source, severity, mechanism known so far, and proposed next diagnostic or fix.
Do not commit the friction-log from this workflow; the configured triage workflow owns
its tracker migration.

When tracker access is unavailable or approval is absent, a high-severity tracker
proposal uses this route with a `**Proposed tracker item:**` prefix and the complete
payload preserved in the report.

### Tracker route

Construct the proposed title, description, project, and labels from `<tracker>` and the
cluster evidence. Include the execution-environment section and configured label under
[`ticket-execution-environment.md`](../ticket-execution-environment.md) before
computing payload digests; retained approved proposals are not rewritten on resume.
Then append the idempotency marker under *External dispatch records*, and
record the proposal before presenting it. Show that exact payload to the operator,
marker included. Create or modify nothing
unless the operator explicitly confirms that payload. Configuration, a scheduler launch,
a prior approval for another payload, and tracker availability are not confirmation.

In a non-interactive run with no prior payload-specific approval, take the flagged
friction-log route and report `approval unavailable`; never pause. In an interactive run,
decline or silence takes the same route. An approved write follows the dispatch order
under *External dispatch records*. If it fails, preserve the payload and failure in the
report and do not claim an identifier.

## Step 4 — Report, notify, and stop

Finalize the report with the actual routes and unresolved actions, and a *Reviewer
tally* section restating `reviewer_tally`: each source's counts, each pull request's
rounds, and a line naming every source whose `refuted_flag` is true as mostly refuted in
this window. The flag is a report line. It changes no gate, route or threshold, and a
change to a lens or bot it prompts goes through its own pull request. If notification is
available, send a concise summary containing the window, evidence scope, cluster routes,
created identifiers, degraded capabilities, cap disclosure, and report location, and
send it under the dispatch order in *External dispatch records*. Prefix the
notification and final output with `[TEST]` in test mode.

In engine-backed mode, the configured heartbeat completion is the final write before the
run summary. Use the successful completion reason for a zero-PR or no-pattern run. Use an
error reason only after a genuine hard stop. If heartbeat completion fails, mark the run
incomplete even when analysis and routes succeeded.

Stop successfully after a no-pattern, zero-PR, or fully recorded degraded run. Stop with
failure after an unavailable required capability, invalid config, incomplete optional
engine set, non-success fetch/digest, unreadable artifact, or failed load-bearing report
write. A route-specific external failure does not erase the report; it leaves that route
incomplete with a copy-pasteable resume action.

Output a concise summary naming the report, input scope, routes actually taken, external
identifiers actually returned, degraded capabilities, and the next safe step.
