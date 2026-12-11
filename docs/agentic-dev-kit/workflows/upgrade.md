# Upgrade

Upgrade this repo's agentic-dev-kit installation in its assigned task worktree. After preflight,
Step 2 replaces `init.sh` with the fetched kit's copy to refresh the installer.
Template refresh respects the baseline's recorded `not_installed` decisions;
a partial record skips template copies. Seeded docs use `init.sh --no-clobber`,
and Step 3 requires your per-file decision for engines.

**Do not simplify that back to a blanket "non-destructive".** It said "never replaces a file
without knowing it is safe to replace" for as long as Step 2 ran `init.sh` bare, which
destroyed exactly the file it promised to protect (`#330`). A reassurance at the top of a
workflow is executed prose — it suppresses the check further down. The carve-out above is
deliberate for the same reason: an adopter who edited `init.sh` loses that edit here.

**What that costs changed with `#362`, and this sentence used to say otherwise.** It read
"`kit-manifest.json` does not track the file, so `kit_doctor` cannot report the drift
either" — true when written, false since `#362` added `init.sh` to `KIT_OWNED` and to the
manifest. The correction is kept visible rather than swapped in silently, because the
instruction it produced was *don't bother looking*, which is the opposite of what `#360`
was closed to make possible. So: **run Step 1's `kit_doctor` before Step 2 overwrites
anything** — a locally-edited installer shows up there as `LOCALLY EDITED` and an
out-of-date one as `STALE`, which is the difference between an edit you are about to lose
and a version you are meant to take. Installer refresh still replaces local edits
after preflight.

> **The invariant this rests on.** Engines are **kit-owned**; config is **adopter-owned**.
> Everything project-specific — paths, tracker, review-bot markers, CI policy, model
> tiers — lives in `config/dev-model.yaml`, so an engine should never need editing to
> adopt it. That is what makes an upgrade a file copy instead of a manual merge. If this
> run finds engines you had to edit, that is a **kit bug**: report it rather than
> carrying the patch forward.

## Step 0 — Establish what shape this repo is in

Four shapes exist in the wild and they need different handling. Determine which:

```bash
REPO="$(git rev-parse --show-toplevel)" || exit 1
test -f "$REPO/config/dev-model.yaml" && echo "has config" || echo "NO CONFIG"
```

- **No `config/dev-model.yaml`** → this repo predates the config surface entirely (a kit
  *ancestor*, or a partial hand-install). **Stop and run `/adopt` instead** — there is no
  schema to migrate from. Say so plainly rather than guessing a config into existence.
- **Config present with `profile: lite`** → a lite install (`adopt.md`, *Lite profile*).
  Steps 1–6 refresh engines, hooks and `init.sh`, none of which a lite repository has.
  **Follow *Lite profile* at the end of this workflow instead**; it says which parts of
  this step it uses. Do not run Steps 1–6 on a lite repository.
- **Config present** → continue. `kit.version` tells you the schema generation; its
  absence means v1 (pre-`runtime:`, pre-`models.tiers`).

### Select the task worktree

Before editing the adopter, reuse the worktree already assigned to this upgrade,
including the current checkout when it is the assigned task worktree. An explicit
operator instruction to use a particular checkout takes precedence. Do not switch
the primary checkout or reuse another session's worktree. Read-only inspection may
run there; edits, verification and commits belong in the task worktree.

For reuse, verify its repository identity, task branch and existing changes, bind
`REPO` to its absolute root, and set `UPGRADE_BRANCH` to that task branch. Preserve
unrelated changes; an ambiguous assignment needs clarification rather than a reset.
Do not create a nested worktree inside an already assigned one.

When no worktree is assigned, select `UPGRADE_REMOTE` from the adopter's Git remotes
and `UPGRADE_BASE` from the merged config's `vcs.protected_branch`. Choose a fresh
`UPGRADE_BRANCH` under the adopter's task-branch convention and an absolute
`UPGRADE_WORKTREE` path outside its automation and scratch-cleanup roots. Include a
unique task suffix in the branch and path; a date alone can collide with another
upgrade. Set those variables explicitly, then run this creation block:

```bash
: "${REPO:?REPO is not set — re-run the config check}"
: "${UPGRADE_REMOTE:?select the adopter remote}"
: "${UPGRADE_BASE:?read vcs.protected_branch from the merged config}"
: "${UPGRADE_BRANCH:?choose a fresh task branch}"
: "${UPGRADE_WORKTREE:?choose an absolute task-worktree path}"
case "$UPGRADE_WORKTREE" in /*) ;; *) exit 1 ;; esac
git -C "$REPO" fetch "$UPGRADE_REMOTE" \
  "refs/heads/${UPGRADE_BASE}:refs/remotes/${UPGRADE_REMOTE}/${UPGRADE_BASE}" || exit 1
UPGRADE_START="$(git -C "$REPO" rev-parse --verify \
  "refs/remotes/$UPGRADE_REMOTE/$UPGRADE_BASE^{commit}")" || exit 1
git -C "$REPO" worktree add --no-track -b "$UPGRADE_BRANCH" \
  "$UPGRADE_WORKTREE" "$UPGRADE_START" || exit 1
REPO="$UPGRADE_WORKTREE"
cd "$REPO" || exit 1
```

A failed fetch or a branch/path collision stops the step. Never delete an existing
branch or worktree to make it succeed. The fresh branch starts at the fetched base,
not at the caller's current feature branch, and has no upstream to the protected
branch. On its first publication use `git -C "$REPO" push -u "$UPGRADE_REMOTE" HEAD`.
For an assigned worktree, establish its intended publication remote before that push.

Also fetch the kit you are upgrading *to*. Never clone to or reuse a shared path such as
`/tmp/agentic-dev-kit`: another session's clone, a previous upgrade's, or a skeleton a
temp-directory reaper left behind can already be there, and a tree you did not clone for
this task is a kit of unknown revision (`#576`). Clone it into this checkout's own git
directory instead, under the task branch's name. In the same shell invocation as the
**kit block**, set `KIT_REF` to your tag, branch or full commit SHA. Set `KIT_REF=''`
explicitly for the remote default. Repeat the assignment on every retry:
<!-- systemize:2026-09-22 pattern; PRs #733,#734 -->

```bash
: "${KIT_REF?set KIT_REF in this shell to the chosen ref, or explicitly empty for the default branch}"
# Reject option-shaped refs before invoking Git.
# A full sha is lower-cased, so the clone and a later run's check compare it alike.
case "$KIT_REF" in
  -*) echo "KIT_REF $KIT_REF starts with -: name a tag, a branch or a commit sha" >&2; exit 1 ;;
  *[!0-9a-fA-F]*) ;;
  *) { [ "${#KIT_REF}" -eq 40 ] || [ "${#KIT_REF}" -eq 64 ]; } && KIT_REF="$(printf '%s' "$KIT_REF" | tr A-F a-f)" ;;
esac
KIT_HOME="$(git -C "${REPO:?REPO is not set — re-run the config check}" rev-parse --absolute-git-dir)" || exit 1
KIT_TASK="$(git -C "$REPO" symbolic-ref --short HEAD)" || { echo "the kit block needs this task's branch checked out in $REPO" >&2; exit 1; }
KIT="$KIT_HOME/agentic-dev-kit/$KIT_TASK"
KIT_URL=https://github.com/topij/agentic-dev-kit   # or your fork's URL
KIT_FOUND=yes
if [ ! -e "$KIT" ]; then
  KIT_FOUND=
  KIT_STAGE="$KIT.pending"
  mkdir -p "${KIT%/*}" || exit 1
  mkdir "$KIT_STAGE" ||
    { echo "cannot reserve $KIT_STAGE: check for an active or interrupted upgrade before retrying" >&2; exit 1; }
  # A concurrent run can finish between the existence check and our reservation.
  [ ! -e "$KIT" ] || { echo "$KIT appeared during setup: inspect $KIT_STAGE and re-run" >&2; exit 1; }
  git clone --depth 1 "$KIT_URL" "$KIT_STAGE" || exit 1
  if [ -n "$KIT_REF" ]; then
    git -C "$KIT_STAGE" fetch --depth 1 origin "$KIT_REF" && git -C "$KIT_STAGE" checkout -q --detach FETCH_HEAD ||
      { echo "could not check out $KIT_REF from $KIT_URL in $KIT_STAGE: check the ref before retrying" >&2; exit 1; }
  fi
  mv "$KIT_STAGE" "$KIT" || exit 1
fi
KIT_STATUS="$(git --git-dir="$KIT/.git" --work-tree="$KIT" status --porcelain --untracked-files=all)" &&
  [ -z "$KIT_STATUS" ] &&
  [ "$(git --git-dir="$KIT/.git" config --get remote.origin.url)" = "$KIT_URL" ] ||
  { echo "$KIT is not a clean clone of $KIT_URL: delete it and re-run this block" >&2; exit 1; }
# A clone this block found rather than made must still be at the ref you named, and
# checking it must not change it: a full sha is compared with HEAD as written; a tag or
# branch is read from the remote with `ls-remote`, which writes nothing into the clone
# (a name resolves as `git fetch` resolves it: as written, then under refs/, refs/tags/
# and refs/heads/, so a tag before a branch of the same name; an annotated tag by its
# `^{}` line, the commit it points at).
if [ -z "$KIT_REF" ]; then KIT_SAID="ref requested: none, the remote's default branch"; else KIT_SAID="ref requested: $KIT_REF"; fi
if [ -n "$KIT_FOUND" ] && [ -n "$KIT_REF" ]; then
  case "$KIT_REF" in
    *[!0-9a-f]*) KIT_WANT= ;;
    *) KIT_WANT="$KIT_REF"; [ "${#KIT_REF}" -eq 40 ] || [ "${#KIT_REF}" -eq 64 ] || KIT_WANT= ;;
  esac
  if [ -z "$KIT_WANT" ]; then
    KIT_REFS="$(git -C "$KIT" ls-remote origin)" ||
      { echo "could not read $KIT_URL to check $KIT against $KIT_REF: re-run this block once it can be read" >&2; exit 1; }
    KIT_WANT="$(printf '%s\n' "$KIT_REFS" | awk -v r="$KIT_REF" '
      $2 == r "^{}" { p1 = $1 } $2 == r { u1 = $1 }
      $2 == "refs/" r "^{}" { p2 = $1 } $2 == "refs/" r { u2 = $1 }
      $2 == "refs/tags/" r "^{}" { p3 = $1 } $2 == "refs/tags/" r { u3 = $1 }
      $2 == "refs/heads/" r { u4 = $1 }
      END { print length(p1) ? p1 : length(u1) ? u1 : length(p2) ? p2 : length(u2) ? u2 : length(p3) ? p3 : length(u3) ? u3 : u4 }')"
    [ -n "$KIT_WANT" ] || { echo "could not resolve $KIT_REF on $KIT_URL: check the ref and re-run this block" >&2; exit 1; }
  fi
  [ "$KIT_WANT" = "$(git -C "$KIT" rev-parse HEAD)" ] ||
    { echo "$KIT is not at $KIT_REF ($KIT_WANT): delete $KIT and re-run this block" >&2; exit 1; }
elif [ -n "$KIT_FOUND" ]; then
  KIT_REMOTE="$(git -C "$KIT" ls-remote --exit-code origin HEAD)" ||
    { echo "could not read the default branch of $KIT_URL" >&2; exit 1; }
  KIT_WANT="$(printf '%s\n' "$KIT_REMOTE" | awk '$2 == "HEAD" {print $1}')"
  [ "$KIT_WANT" = "$(git -C "$KIT" rev-parse HEAD)" ] ||
    { echo "$KIT is not at the remote default ($KIT_WANT): inspect the clone and repeat Step 0" >&2; exit 1; }
fi
echo "KIT=$KIT at $(git --git-dir="$KIT/.git" log -1 --format='%h %cs')"
echo "kit commit: $(git --git-dir="$KIT/.git" rev-parse HEAD)   ($KIT_SAID)"
```

Write down the full SHA on the `kit commit:` line. Tags and branches can move.
Use that exact SHA through the upgrade and include it in the upgrade PR or direct commit.
If a failed checkout leaves a `.pending` directory, inspect it after the attempt ends
before removing it and retrying. A reused clone must match the selected ref, including
the remote default when requested.

Both profiles run the candidate's own doctor. Use a ref whose doctor accepts
`--check-upgrade`. An older candidate reports an unrecognized argument. Stop there
and select a supporting ref before following any instructions from the older clone.

The path depends only on the checkout the block runs in and the branch checked out there,
which here is the task worktree and its task branch, so the block is safe to re-run from
any shell or session: it finds this task's clone again instead of making another,
which matters once Step 3 has copied from it. That is also what a command's `${KIT:?…}`
guard tells you to do when `KIT` is unset. A clone it finds must still be a clean clone of
`KIT_URL`: its `origin` is `KIT_URL`, and `git status` shows no change to a tracked file
and no untracked file, whatever the git configuration says about showing them. A clone
that fails that check is no longer the kit its commit names, and the block stops rather
than let Step 4 record it. The check sees only what `git status` reports, so it does not
see ignored files, a pattern added to the clone's `.git/info/exclude` included, entries
marked `--assume-unchanged` or `--skip-worktree`, or a commit made in the clone: `status`
stays clean and `origin` unchanged, but `HEAD` is no longer a kit commit. If any of these
happened in the clone, delete `$KIT` and re-run the block. It writes into the git
directory, so a sandbox that allows writes only inside the working tree needs to allow
this one. No other task's checkout or branch reaches the path, and when the block ran in
the task worktree, removing that worktree removes the clone with it. A clone made in a
long-lived checkout, such as the primary one, stays until it is deleted: delete `$KIT`
once the upgrade has landed. The *Lite profile* runs this block before any worktree is
made, so its clone is always of that kind; its U1 and U6 say where it is and when it goes.

Everything below copies **from** that checkout **into** this repo — **two trees, and
from here every write must name which one.** Bind both roots now, before the first
write, and use them for the rest of the workflow:

```bash
REPO="${REPO:?REPO is not set — re-run the config check}"  # the repo being upgraded
KIT="${KIT:?KIT is not set — run the kit block above}"  # the kit you are upgrading TO
echo "REPO=$REPO"; echo "KIT=$KIT"; echo "pwd=$(pwd)"
```

**Check that output before continuing.** `$REPO` must be the repo you meant to upgrade,
and `pwd` must be inside it. This is the assertion, and it belongs *before* the first
write — after it, it is a post-mortem.

The hazard is that a `cd` into `$KIT` — to inspect the fetched kit, to read a file —
**outlives the command that made it**, and every relative path afterwards resolves in
the clone. Two sessions lost time to exactly this on 2026-08-09, and neither recognised
it: one had `cp` and `./init.sh` land in the verification clone and read it as filesystem
corruption; the other ran greps in the wrong tree and got a startling wrong answer it
nearly believed. The failure mimics a broken tool rather than a wrong directory, which
is why the guard has to be structural rather than attentive (`#399`).

When you verify a copy landed, **hash it at the destination** —
`shasum -a 256 "$REPO/<path>"` — rather than reading `git status` from wherever the
shell is. In the first occurrence above, the destination hash is what would have
revealed it, and `git status` is what concealed it.

**This binds reads and invocations, not only writes** — which is why every
`<engine-dir>/…` command below is spelled `"$REPO"/<engine-dir>/…` rather than
relative. `paths.engines` is a path *relative to the repo root*, and Step 0 pins `pwd`
to be somewhere **inside** `$REPO`, not at its top — so a relative invocation resolves
against wherever the shell happens to be. Executed from `docs/` in this repo:

```text
$ uv run scripts/kit_doctor.py --manifest "$KIT/kit-manifest.json"
error: Failed to spawn: `scripts/kit_doctor.py`
```

That one is loud. The `--root` form is not: `--root .` from a subdirectory reports
`dev-model config not found: <subdir>/config/dev-model.yaml` and prescribes
*"a repo with no config/dev-model.yaml predates the config surface entirely — adopt it
with the /adopt skill rather than upgrading"* — sending you to Step 0's stop-and-adopt
branch for a repo that is fully adopted. A wrong `pwd` is not in the differential that
error invites you to consider.

Anchoring the **script path** is sufficient here and no `cd` is needed: `kitconfig`'s
`repo_root()` walks up from `Path(__file__)`, not from the working directory, so an
engine reached by an absolute path finds its own repo root wherever you invoke it from.
`--root` is the exception, because it is an explicit override that bypasses that walk —
which is why it takes `"$REPO"` above rather than `.`.

## Step 1 — Diff the installation (read-only)

Set `UPGRADE_COMMIT` to the full SHA you wrote down in Step 0 in each shell that
runs the preflight. Use the recorded value even when resuming. Run this before
refreshing any engine or switching to the fetched workflow:

```bash
uv run "${KIT:?KIT is not set — re-run the kit block in Step 0}"/scripts/kit_doctor.py --root "${REPO:?REPO is not set — re-run Step 0}" --check-upgrade "${UPGRADE_COMMIT:?set UPGRADE_COMMIT to the full SHA recorded in Step 0}" || exit 1
```

The candidate must match that SHA and contain the installed commit from the adopter's
committed `kit-manifest.json`. When shallow history prevents proof, the doctor fetches
the candidate's history into the kit clone. A fetch failure names what blocked the
comparison. On refusal, ordinary drift and changelog reports remain available for
diagnosis. Stop all upgrade writes until the installed revision is established and
this preflight succeeds.

```bash
uv run "${REPO:?REPO is not set — re-run Step 0}"/<engine-dir>/kit_doctor.py --manifest "${KIT:?KIT is not set — re-run the kit block in Step 0}/kit-manifest.json"
```

Read `<engine-dir>` from `paths.engines`. If `kit_doctor.py` isn't installed yet, run the
kit's copy against this repo: `uv run "${KIT:?KIT is not set — re-run the kit block in Step 0}/scripts/kit_doctor.py" --root
"${REPO:?REPO is not set — re-run Step 0}" --manifest "${KIT:?KIT is not set — re-run the kit block in Step 0}/kit-manifest.json"`.

The report gives you, per kit-owned file: `unchanged` / `differs` /
`unknown-version` / `missing-required`, and — for an absent file — one of `declined` /
`removed` / `new-upstream` where this repo has a **declared install set**, or the older
undifferentiated `missing` where it does not. An absent file that belongs to the other
install profile reads `outside-profile` whatever the baseline says. Plus four installation-level checks.
**Read all four** — each is a silent failure mode:

- **config schema version** — unversioned or behind means migrations are pending.
- **`paths.engines` resolves to a directory that actually holds engines.** A `✗` here is
  the live breakage where every workflow's `<engine-dir>/…` reference points at nothing.
  Nothing else validates this value, so nothing else would have told you.
- **pre-push hook installed** — a shipped-but-uninstalled hook binds nothing.
- **narrative docs and entry points rendered** — a file whose **first line opens an HTML
  comment beginning with** `devkit-template: unrendered` (a narrative skeleton) or
  `devkit-source: kit-own` (a root `AGENTS.md` / `CLAUDE.md` that is still the kit's own)
  means the adoption never completed its seeding step. A file that merely quotes a marker
  — further down, or after other words inside a line-1 comment — is in use and is reported
  as such.

**A `0 missing` (or a `missing`/`new-upstream` count that leaves a real file out) is
not evidence there is nothing new — it is a property of what this run of `kit_doctor`
knows how to look for, not of the kit.** `inspect()` walks the adopter-facing entries
in the `KIT_OWNED` tuple compiled into the **running** script — your installed
`<engine-dir>/kit_doctor.py` — and consults `--manifest` only to look up a hash for a
path that tuple already names. Entries carrying the `repo-only` role stay hashed in
the kit release manifest for the kit checkout's own drift gate, but this adopter run
does not report or offer them.
A file the kit gained after your installed copy was built sits outside that tuple, so
this first run does not count it, name it, or hint at it anywhere in the report. It is
self-correcting: the same run reports `<engine-dir>/kit_doctor.py` itself as `differs`
(or `STALE`), and taking that update in Step 3 is what makes the new file visible.
**Take that engine update first, then re-run this command, before scoping anything
from a first report.** `CHANGELOG.md`'s `#553` entry is a worked instance: the
workflow doc it added was invisible to a pre-upgrade `kit_doctor` for this exact
reason, and named nowhere until `kit_doctor.py` itself was refreshed.

Then classify the runtime adapters with the **fetched kit's** renderer, not the
installed engine's older idea of their shape:

```bash
uv run "${KIT:?KIT is not set — re-run the kit block in Step 0}"/scripts/kit_doctor.py \
  --root "${REPO:?REPO is not set — re-run Step 0}" \
  --adapter-report --adapter-source "${KIT:?KIT is not set — re-run the kit block in Step 0}"
```

This comparison is deliberately outside `KIT_OWNED` and never changes the drift
gate. For `SKILL.md` rows, `kit-current` equals the current rendered text after newline normalization; `kit-stale`
matches an earlier rendered form and can be refreshed without losing authored
behavior; `missing` can be installed; `adopter-owned` matches no known rendered
form, so report it and leave it unchanged. `kit-retired` is a kit-generated Claude
command at `.claude/commands/<slug>.md`, the path the Claude binding used before it
became a skill: delete it once the skill beside it is installed, after Step 4's
reference search. An authored command at
that path is `adopter-owned`, and the skill path beside it is then reported
`adopter-owned` too rather than `missing`, because Claude Code runs a skill in
preference to a same-named command and installing one would silently replace theirs. The source kit's own adapters must first
equal what its renderer produces, or the command refuses: a broken generator cannot
classify an adopter by comparing it with itself.
`profile-mismatch` is a lite profile binding (`adopt.md`, *Lite profile*) installed
in a full repository: take the kit's full binding at that path.

When a description changed, the report also compares the installed skill with a
known rendered form at the adopter manifest's `kit_commit`. This needs that commit
and its ancestry in the source kit checkout; a shallow clone may not contain them.
A per-path `baseline unavailable` detail means preserve the adapter and inspect the
missing evidence. Fetch the recorded commit's history into `$KIT` and rerun the
report before deciding whether it is stale. Historical code is never executed;
unknown historical template bodies and authored additions remain `adopter-owned`.

A Codex `agents/openai.yaml` row beside an `adopter-owned` `SKILL.md` is also
`adopter-owned`, even when the interface is absent: do not install kit policy for
an adopter-authored skill. Otherwise, rows for the explicit-only skills inspect
only `policy.allow_implicit_invocation`. Here `kit-current` confirms an unambiguous,
explicit YAML boolean `false`, not a byte match or ownership of the other keys.
`policy-stale` means that setting could not be confirmed; inspect the file for an
absent, differing, duplicate, malformed or merge-inherited setting. A quoted
`"false"` is a string, not the required boolean. `missing` means take the kit's file;
unsafe or unreadable files remain `adopter-owned`. Run the command above through
`uv run` to provide the YAML parser declared by the fetched doctor. Before emitting
adopter rows, it requires the explicit-only source interfaces to be readable, safe
files with that same unambiguous policy. If source validation fails, inspect and
repair or replace the fetched kit before using its files; no adopter rows are emitted.

**A related risk sits one level up, in this very file, and whether the run above even
catches it depends on when your installed copy was built.** `upgrade.md` has been
tracked in `KIT_OWNED` since `#337`. If your installed `<engine-dir>/kit_doctor.py`
postdates that commit, an out-of-date `upgrade.md` is not invisible: the run above
reports it `differs`/`STALE` like any other tracked file. If your installed copy
predates `#337`, it is invisible for exactly the reason the paragraph above
describes. **Either way, a report is not a fix.** Step 4 is where this file is
actually refreshed, and Steps 2–3 run before Step 4 does — on whatever copy is on
disk right now, whatever this run just reported about it (`#544` anchored every
engine invocation here to `$REPO`; a repo upgrading from before it runs Steps 2–3
against the unanchored prose regardless of what Step 1 said). Confirm now, while
this step is still read-only: diff
`"${KIT:?KIT is not set — re-run the kit block in Step 0}/docs/agentic-dev-kit/workflows/upgrade.md"`
against
`"${REPO:?REPO is not set — re-run Step 0}/docs/agentic-dev-kit/workflows/upgrade.md"`;
if they differ, finish this upgrade following `$KIT`'s copy.

**This paragraph cannot be the thing that saves you, and other surfaces carry it for
that reason.** A reader whose copy is out of date is reading the out-of-date copy — so an
instruction written *here* about *this file* reaches everyone except the person who needs
it. The remedy has to come from outside: `kit_doctor` gives this file its own line at the
top of the report rather than leaving it in the drift list with everything else, and the
runtime adapters (`.claude/skills/upgrade/SKILL.md`, `.agents/skills/upgrade/SKILL.md`) say
to re-read this workflow from the clone before Step 2. Neither is a complete answer
alone, and they fail in opposite directions, which is why each exists: the adapter is
the only surface read before *any* of this, but it is adopter-owned and Step 4 keeps
your version, so a kit fix to it never reaches a repo already adopted; the engine does
reach every upgrade, but only from the *next* one — the copy running Step 1 today is the
copy you installed last time. (An operator who takes the engine update inside Step 1 and
re-runs, as the paragraph above prescribes, gets it in this run — but that prescription
is itself in this file, so it inherits the same problem.) **Do not delete either as a
duplicate of this paragraph** — they are the copies a stale reader can reach, and this is
the one they cannot (`#577`).

**What `differs` splits into depends on whether this repo has a *trusted* baseline.** A
baseline is `kit-manifest.json` here recording what *this repo installed*, written by
`--record-install` at the end of Step 4. Trusted means it carries a `kit_commit` key —
that key is written only by `--record-install`, so its presence is what distinguishes a
record of an install from a manifest that was merely copied in. With one, the report
states a cause as fact:

- **`STALE`** — byte-identical to what was installed here, so nothing was edited.
  Replace it; nothing local is lost.
- **`LOCALLY EDITED`** — changed here since install, and the kit's copy never moved.
- **`STALE and LOCALLY EDITED`** — both. The only state that can lose work.

Without a trusted one — **including an existing `kit-manifest.json` that has no
`kit_commit`**, which is every repo adopted before this field existed — it falls back to
`differs` and **does not claim a cause**: a hash mismatch alone cannot distinguish
"older kit version" from "hand-edited", and the schema-version signal it used to narrow
by tracks the *config schema*, not file contents, so it was wrong for every kit change
that did not bump the schema (kit `#51`). Confirm with an actual diff in Step 3.

A `baseline: none recorded` line permits diagnosis only. Establish the installed revision before upgrading. Do **not** run `--record-install` at this point — it writes a
file, and everything before Step 2 must stay read-only.

### Then read what the new files will *do* differently

`kit_doctor` answers "did this drift". It never answers "what does the new one do
differently", and Step 3 below hands you a per-file verdict without that second answer
attached. The kit checkout's changelog is where it lives — `changelog.d/` and the
frozen `CHANGELOG.md`, the observable changes only, no rationale — and **this** is the step that can narrow it to *your* answer, because
the report you just ran knows which kit commit this repo installed from.

Read it now, before Step 3 copies anything. Skipping it does not fail the upgrade; it
defers the cost to whenever your own tests go red after a file copy, with no way to tell
"the kit broke my repo" from "my repo pinned the old contract". Distinguishing those was
the bulk of one adopter's refresh session, for two changes that were both landing
correctly (`#430`).

**The Step 0 clone is `--depth 1`, so it has no history to range over.** Deepen it first.
Skip this and the guard below cannot distinguish your shallow clone from a baseline that
was never in this history, so it routes you to the degraded path and you read a partial
answer as a complete one:

```bash
KIT_SHALLOW="$(git -C "${KIT:?KIT is not set — re-run the kit block in Step 0}" rev-parse --is-shallow-repository)" || exit 1
if [ "$KIT_SHALLOW" = true ]; then
  git -C "${KIT:?KIT is not set — re-run the kit block in Step 0}" fetch --unshallow 2>/dev/null ||
    git -C "${KIT:?KIT is not set — re-run the kit block in Step 0}" fetch --depth=1000 || exit 1
fi
```

Only a shallow clone is deepened: on a clone a re-run already deepened, `--unshallow`
fails and the fallback would cut its history back to 1000 commits. When both fetches
fail, for example when `origin` is unreachable, the block stops: the clone is still shallow, and the
guard below would read it as a baseline that was never in this history.

Then resolve the baseline and read the entries that landed after it. **Entries live in two
places, split at a cutover**, and the block below reads both:

- **`changelog.d/` holds one fragment file per PR**, for every change since the cutover.
  Every commit after your baseline that added or edited a fragment prints the fragment
  as that commit wrote it, newest first, under a line naming the commit. So git's own
  history is the index and no PR number is involved. Read from the commit, not from
  the working tree, a fragment a later PR overwrote or deleted still prints, and a
  corrected entry prints once per version. A symlink prints as its target path, never
  as the file it points to. A path under `changelog.d/` that is not a `<name>.md`
  fragment directly in it, one in a subdirectory or whose name starts with a `.`, or one
  that git prints quoted because of an unusual character, is named with a `⚠` line
  rather than skipped: read that one by hand.
- **`CHANGELOG.md` is frozen at the cutover** and holds every entry before it, each headed
  by the PR that made the change. A squash merge on the kit ordinarily carries its PR
  number as a trailing `(#NNN)`, so for this half those numbers are the index.

Fragments replaced the single file because every parallel lane added its entry at the
same top line, so each lane after the first conflicted there (`#1009`).

**Ordinarily, not always, and the gap is silent** — for the `CHANGELOG.md` half. A subject ending any other way —
several references (`(#37, #146)`), text inside the parens (`(#134 cause 1)`), a
`Merge pull request` subject, or a commit that never went through a PR — yields no number
and is simply skipped. That looks exactly like "this commit changed nothing observable",
which is the same fail-open shape as the empty baseline below.

Non-conforming subjects are a real part of this repo's early history and absent from its
recent history. Count them for yourself rather than trusting a figure written here, which
goes stale the moment another commit lands — and count against `main`, since an unmerged
branch's own commits have no PR number yet and would read as a fault:

```bash
: "${KIT:?KIT is not set — re-run the kit block in Step 0}"
git -C "${KIT:?KIT is not set — re-run the kit block in Step 0}" log --format='%s' origin/main | grep -cvE '\(#[0-9]+\)$'
```

So the count below is a tripwire rather than a formality — if it fires, the
`CHANGELOG.md` half of the index is incomplete and the top of `CHANGELOG.md` is its
fallback. The fragment half does not read subjects, so the tripwire says nothing about
it:

```bash
: "${REPO:?REPO is not set — re-run Step 0}" "${KIT:?KIT is not set — re-run the kit block in Step 0}"
BASELINE="$(uv run "${REPO:?REPO is not set — re-run Step 0}"/<engine-dir>/kit_doctor.py --manifest "${KIT:?KIT is not set — re-run the kit block in Step 0}/kit-manifest.json" --json \
  | python3 -c 'import json,sys; print(json.load(sys.stdin).get("baseline_kit_commit") or "")')"
echo "baseline=${BASELINE:-NONE}"
if [ -z "$BASELINE" ] ||
   ! git -C "${KIT:?KIT is not set — re-run the kit block in Step 0}" merge-base --is-ancestor "$BASELINE" HEAD 2>/dev/null; then
  echo "no usable install provenance — take the degraded path below"
else
  COUNT="$(git -C "${KIT:?KIT is not set — re-run the kit block in Step 0}" rev-list --count "$BASELINE..HEAD")"
  SUBJECTS="$(git -C "${KIT:?KIT is not set — re-run the kit block in Step 0}" log --format='%s' "$BASELINE..HEAD")"
  if [ "$COUNT" -gt 0 ]; then
    # changelog.d/: each version of a fragment that a commit in range wrote, newest
    # first, read from that commit — never from the working tree — so a reused name
    # prints both entries and a deleted fragment still prints. `-c` lists, for a merge,
    # the fragments it changed relative to every parent: one written while resolving
    # the merge. A path under changelog.d/ that is not a <name>.md fragment directly
    # in it — nested, dot-led, or another extension — is named, not dropped.
    git -C "${KIT:?KIT is not set — re-run the kit block in Step 0}" rev-list "$BASELINE..HEAD" -- changelog.d/ |
      while IFS= read -r c; do
        at="$(git -C "${KIT:?KIT is not set — re-run the kit block in Step 0}" log -1 --format='%h %s' "$c")"
        git -C "${KIT:?KIT is not set — re-run the kit block in Step 0}" diff-tree -c --no-commit-id --diff-filter=AMT \
            --name-only -r "$c" -- changelog.d/ |
          while IFS= read -r frag; do
            case "$frag" in
              changelog.d/*/* | changelog.d/.*) ;;
              changelog.d/*.md)
                echo "── $frag ($at)"
                git -C "${KIT:?KIT is not set — re-run the kit block in Step 0}" show "$c:$frag"
                echo
                continue ;;
            esac
            echo "⚠ $frag ($at) is not a changelog.d/<name>.md fragment — read it by hand"
          done
      done
    # CHANGELOG.md: entries from before the cutover, indexed by PR number.
    INDEXED="$(printf '%s\n' "$SUBJECTS" | grep -cE '\(#[0-9]+\)$' || true)"
    UNINDEXED=$(( COUNT - INDEXED ))
    [ "$UNINDEXED" -gt 0 ] && echo "⚠ $UNINDEXED commit(s) in range carry no trailing (#NNN);
   they are NOT indexed against CHANGELOG.md — read it from the top as well"
    printf '%s\n' "$SUBJECTS" | grep -oE '\(#[0-9]+\)$' | tr -d '()#' |
      while read -r pr; do
        awk -v pr="$pr" '/^## /{p = ($2 == "#" pr)} p' "${KIT:?KIT is not set — re-run the kit block in Step 0}/CHANGELOG.md"
      done
  else
    echo "up to date — no commits between your baseline and the kit's HEAD"
  fi
fi
```

**The `if` is not decoration.** An empty `$BASELINE` interpolated into
`"$BASELINE..HEAD"` gives `..HEAD`, which git reads as `HEAD..HEAD` and prints nothing at
all — so the one case that knows least about your repo is the one that renders as "no
observable changes since your baseline". That is the fail-open direction, and it is
silent. A *non-empty* baseline that `$KIT` cannot resolve fails the other way —
`fatal: Invalid revision range` — which is loud but still never reaches the degraded path
below, so the reader gets a git error instead of the procedure written for exactly their
case. `merge-base --is-ancestor` covers both, and covers the baseline that resolves but
sits on a history this checkout does not descend from.

The `-z` test in front of it is deliberate redundancy, not a second guard: `merge-base
--is-ancestor "" HEAD` already fails, so removing `-z` changes no outcome here. It is
written out because that behaviour is git's, not this procedure's, and a guard whose
correctness rests on how another tool treats an empty argument is one silent upstream
change from being wrong. Nothing downstream distinguishes the two forms — the tests
cannot, because both land on the same degraded path.

**Neither is the `:` line above `BASELINE=`.** A `${KIT:?…}` whose only expansion is
inside `$(…)` stops that substitution and nothing else: the block would go on with an
empty `$BASELINE`, print `baseline=NONE` and send an unset `KIT` to the degraded path, as
if no baseline had been recorded. The `:` line expands both guards in the block's own
shell, so an unset `REPO` or `KIT` stops the block there. The tripwire count above starts
with one for the same reason: the first command of a pipeline runs in a subshell too, so
its guard alone would print the error and then a count of `0`.

**Deepen before you guard — the order is the whole point.** `--is-ancestor` cannot tell
"the clone is shallow" from "that commit is not in this history", because in a `--depth 1`
clone the object is simply absent, so it exits **128** with a `fatal:` message, where a
commit that is present but off this history exits **1** silently. The `!` is what
collapses those two into one degraded-path decision, since it negates any non-zero exit;
the `2>/dev/null` beside it only suppresses the message, which would otherwise read as a
procedure that broke rather than one that took its documented fallback. Run the
guard against an undeepened clone and every upgrade quietly takes the degraded path, which
is strictly worse than the error it replaced: an error stops you, a degraded read looks
like an answer.

A PR that produced no output has no entry, and a PR with no entry made no observable
change. That is the changelog's contract rather than an omission to chase.

**`baseline_kit_commit` empty is a real, supported value — degrade, do not guess.** Three
causes reach it and nothing here can tell them apart: `--record-install` never ran
(`baseline: none recorded`); it ran without `--from-kit`, so the baseline is trusted but
carries no provenance (`recorded, install provenance unknown`); or the recorded value is
not a string, which `kit_doctor` normalizes away rather than aborting the report over.
There is no range to compute, so:

- Read every entry instead, and treat every `BREAKING` line as applying to you until you
  can show otherwise. It takes longer than a ranged read, but it is still reading, not
  the debugging session `#430` describes. For the fragments, run the block above with
  its own `BASELINE=` line replaced by `BASELINE` set to the kit's root commit,
  `git -C "${KIT:?KIT is not set — re-run the kit block in Step 0}" rev-list --max-parents=0 HEAD`. For the frozen entries, read
  `"${KIT:?KIT is not set — re-run the kit block in Step 0}/CHANGELOG.md"` once from the top, and skip the `## #NNN` entries the block
  printed after its fragments: each one is in that file too.
- If you know roughly when this repo last upgraded, bound it by date instead: run the
  block with its `BASELINE=` line replaced the same way, by
  `git -C "${KIT:?KIT is not set — re-run the kit block in Step 0}" rev-list -1 --before=<date> HEAD`. If that prints nothing, the date is
  older than the kit's first commit: use the root commit as in the bullet above.
- These reads diagnose the install. Establish and commit its actual installed revision before retrying the preflight.

A baseline **older than the changelog itself** also finds nothing, and that is not a fault
either: the file records nothing before the PR it starts at, and says so in its own
header.

## Step 2 — Assert the task branch, refresh the migrator, then migrate

**Re-assert the selected destination.** Step 0 selected the task worktree and
branch. Everything from here mutates the adopter, so stop if that binding is missing
or the checkout has moved to another branch; do not create or switch a branch here:

```bash
cd "${REPO:?REPO is not set — re-run Step 0}" || exit 1
: "${UPGRADE_BRANCH:?UPGRADE_BRANCH is not set — re-run Step 0}"
test "$(git symbolic-ref --quiet --short HEAD)" = "$UPGRADE_BRANCH" || exit 1
```

**Then refresh `init.sh` itself before running it.** This is the step that is easy to get
backwards: the repo's existing `init.sh` is the *old* one, and it does not contain the new
schema migrations — so running it would report success while silently applying nothing new.
Take the fetched kit's copy first:

```bash
cd "${REPO:?REPO is not set — re-run Step 0}" || exit 1   # every write below lands here, not in $KIT
uv run "${KIT:?KIT is not set — re-run the kit block in Step 0}"/scripts/kit_doctor.py --root "${REPO:?REPO is not set — re-run Step 0}" --check-upgrade "${UPGRADE_COMMIT:?set UPGRADE_COMMIT to the full SHA recorded in Step 0}" || exit 1
# Collect the permitted copies without changing the destination.
set --
_partial=0
for _tmpl in "${KIT:?KIT is not set — re-run the kit block in Step 0}"/docs/templates/*.tmpl; do
  _rel="docs/templates/$(basename "$_tmpl")"
  python3 -c 'import json,pathlib,sys
b = pathlib.Path(sys.argv[1]) / "kit-manifest.json"
try:
    d = json.loads(b.read_text(encoding="utf-8"))
except FileNotFoundError:
    if b.is_symlink():           # present but dangling: unreadable, not absent
        print(f"{b}: dangling symlink", file=sys.stderr)
        sys.exit(2)
    sys.exit(1)                  # genuinely absent: no declared scope, copy
except Exception as exc:         # ANY other read/parse failure: refuse, do not guess
    print(f"{b}: {type(exc).__name__}: {exc}", file=sys.stderr)
    sys.exit(2)
if not isinstance(d, dict):
    print(f"{b}: top-level value is {type(d).__name__}, not an object", file=sys.stderr)
    sys.exit(2)
if "kit_commit" not in d:
    sys.exit(1)                  # not a --record-install baseline: no declared scope
if "not_installed" not in d:     # PARTIAL record, not a broken one — see below
    sys.exit(3)
declared, files = d["not_installed"], d.get("files")
if not isinstance(declared, list) or not isinstance(files, dict):
    print(f"{b}: kit_commit is present but the declared scope is unreadable "
          f"(not_installed={type(declared).__name__}, files={type(files).__name__})",
          file=sys.stderr)
    sys.exit(2)                  # a baseline that cannot state its scope is not a licence
sys.exit(0 if sys.argv[2] in declared else 1)' \
    "${REPO:?REPO is not set — re-run Step 0}" "$_rel" && _verdict=0 || _verdict=$?
  case "$_verdict" in
    0) echo "declined (recorded in not_installed) — not copied: $_rel" ;;
    1) set -- "$@" "$_tmpl" ;;
    3) echo "no declared scope recorded — not copied: $_rel"; _partial=1 ;;
    *) echo "STOP: $REPO/kit-manifest.json is not a readable manifest, so the declared set is unknown. Copied nothing." >&2
       exit 1 ;;
  esac
done
if [ "${_partial:-0}" -ne 0 ]; then
  echo "note: the baseline carries kit_commit but no not_installed key, so it declares no" >&2
  echo "      scope and the templates above were left alone rather than copied over" >&2
  echo "      declines that cannot be read. This is a PARTIAL record, not a broken one:" >&2
  echo "      one kit-owned file that does not byte-match the source kit suppresses the" >&2
  echo "      whole key (see Step 5, and kit #388). Reconcile the paths Step 4 named and" >&2
  echo "      re-run this block if you want the templates refreshed." >&2
fi
# Check every refresh destination before the first write. No concurrent writer
# may alter these paths between preflight and the copies.
python3 -B - "${REPO:?REPO is not set — re-run Step 0}" "$@" <<'PYREFRESH' || exit 1
import os
from pathlib import Path
import stat
import sys

repo = Path(sys.argv[1])
try:
    if not repo.is_absolute() or repo.resolve() != repo or not repo.is_dir():
        raise ValueError(f"repository is not an absolute, unaliased directory: {repo}")
    targets = [(repo / "init.sh", False), (repo / "docs", True),
               (repo / "docs/templates", True)]
    targets.extend((repo / "docs/templates" / Path(source).name, False)
                   for source in sys.argv[2:])
    for target, directory in targets:
        for path in [*reversed(target.relative_to(repo).parents)][1:]:
            parent = repo / path
            if os.path.lexists(parent):
                mode = parent.lstat().st_mode
                if not stat.S_ISDIR(mode):
                    raise ValueError(f"refresh parent is not a real directory: {parent}")
        if os.path.lexists(target):
            info = target.lstat()
            valid = stat.S_ISDIR(info.st_mode) if directory else (
                stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
            if not valid:
                raise ValueError(f"refresh destination has an unexpected kind or alias: {target}")
except (OSError, ValueError) as exc:
    print(f"STOP: {exc}. Copied nothing.", file=sys.stderr)
    sys.exit(1)
PYREFRESH
cp "${KIT:?KIT is not set — re-run the kit block in Step 0}/init.sh" "${REPO:?REPO is not set — re-run Step 0}/init.sh" || exit 1
chmod +x "${REPO:?REPO is not set — re-run Step 0}/init.sh" || exit 1
for _tmpl in "$@"; do
  # Made here so that copying nothing leaves no empty directory behind.
  mkdir -p "${REPO:?REPO is not set — re-run Step 0}/docs/templates" || exit 1
  cp "$_tmpl" "${REPO:?REPO is not set — re-run Step 0}/docs/templates/$(basename "$_tmpl")" || exit 1
done
"${REPO:?REPO is not set — re-run Step 0}/init.sh" --no-clobber || exit 1
```

The refreshed migrator also owns the additive `parallel:` launcher block. It preserves
each existing flat value and adds only missing `codex_headless_command`,
`descriptor_ttl_seconds`, `observation_timeout_seconds`, `termination_grace_seconds`,
and `max_resumes` keys, the per-runtime `*_transport` declarations, and the
per-runtime approval policy — `codex_approval_policy`, `claude_approval_policy`, and
`claude_settings_profile`. A same-named key nested under another child is not a
flat launcher key and does not suppress the shipped default. The command is an argv
sequence consumed without a shell; the lifetime, observation bound, and termination
grace must remain positive integers for descriptor issuance and launch;
`max_resumes` must remain a non-negative integer, where 0 records a stall without
resuming; each
approval policy must stay inside the wrapper's vocabulary (Codex `read-only` /
`workspace-write`, Claude `dont-ask` / `accept-edits`) — an unrestricted spelling
refuses at launch. The same run seeds the Claude lane settings profile at the path
`claude_settings_profile` names when no file is there (`seeded <path>`), and never
rewrites one that exists: the profile is adopter-owned lane policy, outside the
manifest, so an upgrade cannot replace your allow-list; diff it against the kit's
`config/claude-lane-settings.json` yourself when you want the shipped entries.

The refreshed migrator owns the additive `triage:` block. It inserts the complete flat
block when absent and adds only missing keys to a partial block, preserving existing
values, indentation, and trailing comments. Ambiguous top-level or child-key YAML stops
before any migration write. The shell-only parser also stops on multi-line flow
collections inside init-owned sections and on a sequence where an owned mapping is
required; normalize prompted-section child keys to the shipped two-space indentation,
keep a partial `triage` flat map at one consistent indentation, and keep flow or quoted
values complete on the same line as their keys. Prompted values also reject YAML tags,
anchors, aliases, block scalars, and block children. Partial-`triage` string fields also
reject double-quoted backslash escapes. Normalize `review.bots` and
`systemize.operator_logins` to complete same-line flow sequences; normalize every other
prompted value to a same-line scalar, never a flow mapping. Quote a string whose plain
spelling YAML could resolve as a non-string; string fields must be non-empty. The
additive migrator preserves existing values, so require `triage.pr_draft` and
`systemize.pr_draft` to be the plain boolean `false` before running their workflows; a
carried `true` now hard-stops rather than creating a completed draft PR. Block YAML on
other fields can still be refused when its continuation resembles migrator-owned
structure; normalize any refused value to an ordinary same-line form. Do not retain or create a separate
`config/friction-triage.yaml`: `paths`, `tracker`, `notify`, `state`, `vcs`, and
`models` remain the authoritative shared sections. After this step, verify that
`triage.state_path` and `triage.gate_path` separate live/test mode, the recovery-bundle
pattern carries mode and gate-digest placeholders, and the frozen-inbox and report
patterns carry mode, date, and session placeholders.

The older Claude and Codex triage adapters carried approval and notification policy
outside the shared workflow. When the selected changelog entry names this migration,
replace both adapters with the refreshed thin bindings even though Step 3 normally
retains adopter-owned adapters. Keeping either old adapter leaves runtime-dependent gate
semantics around the new shared state and exact-payload contract.

Every path above is absolute or `$REPO`-anchored, per **Working across two trees** in
[`AGENTS.md`](../../../AGENTS.md) — the rule this workflow binds by setting `$REPO` and
`$KIT` in Step 0 above — including the manifest the gate reads, which is the adopter's and
not the kit's. The
`cd "$REPO"` is still required and is not redundant with them: `init.sh` resolves the
config and the templates **against the working directory**, not against its own location
(the same reason running `$KIT/init.sh` in place of the copy is not equivalent, below). So
the `cd` sets what `init.sh` reads and the absolute paths set where everything else lands
— and if the `cd` fails, the run stops rather than writing into whatever tree the shell
was in.

**The template copy is gated on the declared install set, and that gate is the
difference between a refresh and a silent reversal.** A path listed in the baseline's
`not_installed` is a **decision** the adopter recorded. Copying it in anyway is invisible
at the time — `cp` says nothing, and `kit_doctor`'s `missing` count goes *down*, which
reads as an improvement — and Step 4's `--record-install` then derives the installed set
from what is on disk and writes the reversal in as fact. A repo that declined six
templates comes out the other side declaring twenty installed files where it declared
twenty-six, with nothing anywhere recording that a decision was reversed. `#398`, found by
an adopter who spotted the unconditional instruction and declined to follow it.

**A manifest that is present but not readable as a manifest stops the step rather than
falling back to copying.** Absent and corrupt are different states and only the first is
safe to treat as "no declared scope": a corrupt manifest may well hold declines nobody can
now read, and copying over them is the very reversal this gate exists to prevent, reached
by another route. So `FileNotFoundError` means no baseline and every template is copied,
while anything else refuses, names the file on stderr, and copies nothing.

**The shape checks mirror `kit_doctor.py`'s `_declared_scope` deliberately** — the same
`not_installed`-is-a-list test and the same companion `files`-is-a-dict test (a scope
claim needs both halves). That function is where this repo already settled what a readable
declared scope is, and it carries its own parametrized regression test. **Two deliberate
differences:**

- **Direction of failure.** `_declared_scope` returns `None` and its caller reports
  "cannot judge", because it is a read-only diagnostic. Here the same condition must
  REFUSE, because the alternative is copying over declines nobody can read.
- **No string filter over the list.** `_declared_scope` needs one because it returns a
  set other code consumes; a membership test does not — `x in [5, "x"]` and
  `x in ["x"]` agree for every input. Carrying it here would be a guard that no
  mutation can kill, which is the shape this repo keeps finding as "a property named in
  a comment and pinned by nothing". It was written, mutation-tested, found inert, and
  removed.

**Each of these checks was added after the previous version was shown to fall through to
copying** — four rounds of it, which is the argument for mirroring a settled
implementation rather than continuing to invent one:

- a read or parse error — **any** exception, not an enumerated set. The first form let
  `JSONDecodeError` escape as a traceback, once per template, and copied anyway; the
  second caught `(OSError, ValueError)` and left the same hole one type over, since
  `RecursionError` is a `RuntimeError` and a deeply-nested array reaches it (verified at
  depth 200,000 on CPython 3.14.6). **Two enumerations, two holes, same shape** — so the
  enumeration is gone rather than extended a third time. The `try` body is one
  `read_text` + `json.loads`, so `except Exception` is precise here rather than broad:
  there is no other statement in it whose failure could be masked;
- a top-level value that parses but is not an object — `null`, `42`, `true` raise
  `TypeError` on the membership test and exit 1 (copy), while `[…]` and `"…"` evaluate
  the test to `False` and exit 1 (copy) with no error at all, which is the quieter and
  worse half;
- the refusal has to stop **the workflow**, not just the loop. `break` leaves the
  `for` loop and the next line still runs `init.sh` — printing "Copied nothing" and then
  proceeding past the point the prose calls a hard stop. `exit 1` stops before any
  refresh write or initialization;
- a well-formed object is not a readable scope. `{"kit_commit": …, "not_installed": 5}`
  raised `TypeError` on the membership test and exited 1 (copy); a **string** there was
  worse than that, because `in` on a string is a SUBSTRING test — no error, and a
  comma-joined value could answer *true* for a path nobody declined;
- **an ABSENT `not_installed` is a partial record, not a broken one, and conflating the
  two aborts a routine upgrade.** `kit_doctor.py`'s `record_install_manifest` omits the
  key entirely — not `[]` — whenever any kit-owned path is `unverified`, writes the
  baseline anyway, and exits 1 to say the record is partial. Step 5 below already calls
  a deliberately-kept local patch "the usual way in" to that state. An earlier version of
  this gate refused it and suppressed `init.sh` with it, so an adopter carrying one patch
  found the whole config migration blocked, with a STOP message whose suggested remedy
  did not address the cause — and whose only obvious workaround, deleting the manifest,
  reopens `#398`. It now skips the copies (the declines genuinely cannot be read), says
  why, names `#388`, and **still runs `init.sh`**;
- and `FileNotFoundError` alone does not mean *absent*. A **dangling symlink** at that
  path raises it too, so the one shape the taxonomy treats as safe was also catching a
  present-but-unreadable manifest. `is_symlink()` separates them — it does not follow the
  link, so it stays true exactly where `exists()` has gone false. `#303` records the same
  shape one file over, where a dangling symlink at `.codex/hooks.json` defeated three
  rounds of guards.

All four came out of the fallback review panel, two of them as HIGHs, each in the previous
round's remediation.

The `kit_commit` test is what distinguishes a real baseline from the kit's own shipped
manifest sitting at the same path (the same distinction Step 1 draws above): a manifest
without it has no `not_installed` to honour, so nothing is gated and every template is
copied — which is the correct behaviour for a repo that never declared a scope.

If the operator wants a declined template *now*, that is a decision to state and record,
not a side effect of a refresh: copy it by hand and say so in the PR, so Step 4 records a
transition someone chose.

**`--no-clobber` is not optional here, and it is the one flag that changes what this step
can destroy.** Bare `init.sh` seeds two classes of target: one that is *absent*, and one
that *exists carrying a kit marker on line 1*. The second class is where an adopter's own
work lives — a repo that took the pre-`#288` `cp -r` quickstart got marked skeletons, and
months of doctrine written into one does not remove the marker. `README.md` documents
re-running `init.sh` as the supported upgrade path, so the exposed party is a long-running
adopter, not a new one. Measured in two `git init` sandboxes against the merged `init.sh`:

| target state | bare `./init.sh` | `./init.sh --no-clobber` |
|---|---|---|
| **absent** | `seeded AGENTS.md` | `seeded AGENTS.md` — unchanged by the flag |
| marked, never edited | rendered | `left untouched (--no-clobber): AGENTS.md`, byte-identical |
| **marked, edited by the adopter** | `seeded AGENTS.md` — **content gone, no backup** | declined, byte-identical |

The first row is the one to read before worrying that this weakens the step: `--no-clobber`
narrows seeding to genuinely-absent targets, and absent is precisely what the paragraph
below needs it to still do. A partially-adopted repo missing `AGENTS.md` or `CLAUDE.md`
still receives it.

**What it costs, stated plainly:** a marked file that was *never* edited — a pristine
skeleton — now stays unrendered where it used to be rendered. That is a real regression and
it is why this is worth stating rather than burying. It is also the loudest line in the run:
each decline is printed per-file *and* again in an end-of-run summary, so it cannot pass
unnoticed. Resolve a file it names in one of two ways, both of which the operator owns:

- **Keep the content** → delete line 1. The file is then yours and nothing seeds it again.
- **Take the kit's version** → delete the file and re-run. It is now absent, so it seeds.

Do neither on the operator's behalf. The whole point of the flag is that the choice between
those two is not `init.sh`'s to make, and it is not this workflow's either.

The narrower predicate that would render a pristine skeleton while still declining an edited
one — comparing the file against the template it came from — is deliberately not built here:
it needs `init.sh` to reason about which kit version a file was seeded from, which is a
mechanism with its own failure modes and its own ticket.

The templates have to land **before** `init.sh` runs, not with the other file copies in Step
4: `init.sh` resolves `docs/templates/*.tmpl` relative to the working directory, so without
them it prints `note: template … missing — skipped` and seeds nothing. For a repo whose
narrative docs are already in use that is merely noise (they would have been left untouched
anyway), but a **partially-adopted** repo missing one of the seeded docs would silently not
get it seeded — including the root `AGENTS.md` and `CLAUDE.md`, which on this upgrade path is
how an existing adopter first receives either at all.

Note this is also why running `$KIT/init.sh` in place of the copy is *not*
equivalent: every path it reads — the config, the templates — resolves against the working
directory, not against its own location, so it still needs the templates present here.

`init.sh` is the supported config upgrade path. **With `--no-clobber` it is safe to re-run
any number of times**; bare, it is not, and the difference is the table above rather than a
matter of degree. It only ever **adds** missing config keys, never guesses over an existing
value; it probes `paths.engines` from where engines actually are rather than defaulting; it
stamps `kit.version`; and it installs the pre-push hook as a shim (honoring
`core.hooksPath`).

**From a linked worktree it does not write a hooks directory other checkouts share**
(`#990`). The common dir's `hooks/`, and any absolute `core.hooksPath` (it lives in the
shared config), are live in the primary checkout and in every other worktree at once. Rewriting the shim
there before this upgrade merges would change the hook every other session runs. A shim
naming a moved engines dir is a silent no-op in a checkout still on the old layout.
`init.sh` therefore reports such a shim as `already current` when it is byte-identical
and executable.
Otherwise it prints `deferred` and leaves it unwritten. A relative `core.hooksPath`
below the worktree resolves inside each worktree, so that copy is the worktree's own and
is written as before. One that climbs out with `..`, or passes through a symlink, is
judged by where it physically lands, and a `..` under a directory that does not exist yet
counts as shared. Running from the primary checkout is unchanged. Install a deferred shim
after the merge, as Step 6 says.

For the seeded docs, what `--no-clobber` leaves standing is every file that already exists —
whether it is genuinely in use or still carries a marker. A file whose **first line opens an
HTML comment beginning with** the unrendered marker or the kit-own marker is the only kind
bare `init.sh` would have re-rendered, and it is exactly the kind this run declines and
reports instead.

Press Enter through every prompt to keep current values. Then re-read the diff of
`config/dev-model.yaml` and confirm nothing you rely on changed.

## Step 3 — Refresh engines, by state

Work through `kit_doctor`'s file list. You are already on the branch from Step 2 —
`init.sh` refreshed itself and migrated the config there, so those changes are captured
too. Confirm with `git branch --show-current` before the first copy.

**Every verdict below decides *whether* to take a file. None of them says what taking it
will change** — that is Step 1's changelog read, and it is the half this step used to
omit entirely. Have those entries to hand before the first copy: they are what makes a
red test afterwards an expected edit instead of an investigation (`#430`).

**Install every `missing-required` file first, before any other copy in this step.**
Those are the kit's own libraries — `<engine-dir>/lib/kitconfig.py` above all, which
every Python engine imports — and refreshing a component on top of an absent one
produces a broken install: `<engine-dir>/check_doc_budget.py` dies with
`ModuleNotFoundError`, and `<engine-dir>/pr_watch.py` warns and silently falls back to
built-in defaults, leaving the adopter's entire `review.*` config inert. A workflow's
reference files are the other kind: each file under `workflows/<slug>/` is required by
`workflows/<slug>.md`, which reads them all before acting, so an entry without them
sends the agent to files that are not there (`#1057`). `kit_doctor` derives this set
from the Python import graph and that workflow layout, so it is answering "what do
*this* tree's installed components need", not a fixed list.

**Then re-run `kit_doctor` after installing anything, and after refreshing anything.**
The set is computed against the components present *when the report ran*, and against the
**version** each of them is at: a file is `missing-required` only if something that
depends on it is installed here **and is byte-identical to what the kit ships**. The
import graph is derived from the kit's own tree, so it describes the kit's copy of an
engine, and an older copy is present without running those imports — reading presence as
agreement reported a healthy sized-down adopter as broken (`#661`). Two consequences for
this step: installing a previously-`missing` engine, hook or workflow can introduce
requirements the first report had no reason to classify, and so can **refreshing a
`stale` one**, which is the more likely of the two here. Re-run before you rely on the
list again, and treat the report as converged only when a run that changed nothing
still shows no `missing-required`.

- **`missing-required`** → install it. This is the one absent-file case that is **not**
  an operator decision: an installed component depends on it, and the report names
  which. Do not carry it into the `missing` conversation below.
- **`unchanged`** → copy the new version straight in. It is provably untouched, so there
  is nothing to lose.
- **`removed`** → **not** an operator decision either, and not a sized-down adoption:
  this repo's own baseline records the file AS installed and it is gone now. Restore it,
  or — if the removal was deliberate — say so and let Step 4's `--record-install` write
  the new intent. Do not carry it into the `missing`/`declined` conversation below; the
  whole point of the state is that it is *not* one of those.
- **`declined`** → nothing to do, and nothing to ask. This repo recorded the file as
  absent when its baseline was written, so the omission is already the operator's
  answer. Do not re-litigate it: re-asking every upgrade is the noise the declared set
  exists to remove. Raise it only if the operator asks what was left out, or if a
  `missing-required` above now names it.
- **`outside-profile`** → nothing to do, and nothing to offer. The file belongs to the
  other install profile (`profile:` in `config/dev-model.yaml`; absent means `full`):
  on a full install, the lite profile's workflows and their skills. Copying it in would install a
  workflow this repository does not run.
- **`new-upstream`** → **this is the decision `/upgrade` owns.** The baseline mentions the
  file in neither map; the ordinary cause is that the kit gained it after the baseline was
  recorded, so no declared set could have mentioned it and nobody has ever been asked.
  **Treat a `new-upstream` file you recognise as one this repo once installed as a
  finding, not as a new offer** — a damaged baseline produces this same state, and the
  report cannot tell the two apart (see `kit_doctor.py`'s `new-upstream` docstring). If
  that happens, restore from git history rather than accepting it as new.
  Otherwise ask now, once, per file — the same "decide, don't assume"
  conversation as `missing` below, but with a bounded list: only what is genuinely new
  since the last record. Whichever way it goes, Step 4's `--record-install` is what makes
  the answer durable; skip it and the same file is `new-upstream` again next upgrade.
- **`missing`** → decide, don't assume. **You only see this state when the repo has no
  declared install set** — a baseline predating it, or none at all — so the absences are
  undifferentiated and the three states above cannot be told apart. A sized-down adoption
  omits engines deliberately
  (one surveyed repo installs 2 of 6 on purpose). Ask the operator whether each missing
  piece is wanted before installing it. If a piece stays out, note it in the PR body so
  the next upgrade doesn't re-litigate it — and re-run `--record-install` in Step 4, which
  is what stops the next upgrade needing the PR body at all. Nothing installed here
  depends on these **by
  the graph `kit_doctor` derives**, which is what separates them from the bullet above.
  That graph covers **Python imports only** — it does not read shell `source`, so
  `<engine-dir>/lib/repo_root.sh` (which `<engine-dir>/dev_session.sh` and
  `<engine-dir>/reconcile_sessions.sh` both source) will appear here rather than
  above. It is a much better prior than the old blanket
  "decide, don't assume", not a proof: if a piece you are declining is a library a
  shell component plausibly reaches for, check before dropping it.
- **`STALE`** → replace it. The baseline proves it was never touched here, so the diff
  you would read is entirely kit-authored. This is the state that used to be reported as
  a likely local edit and cost a hand-diff each time.
- **`LOCALLY EDITED`** / **`STALE and LOCALLY EDITED`** → the `differs` procedure below,
  which is now reached only when there really is a local change to reconcile.
- **`differs`** (no baseline, or a file the baseline has no entry for) → `diff` the local
  file against the kit's, and read the diff:
  - Only kit-authored changes (the local copy is simply older) → replace it.
  - Local edits present → for each, find where that value now lives in
    `config/dev-model.yaml` and move it there, then take the kit's engine. If there is no
    config key for it, **stop**: that is the kit bug the invariant above describes. File
    it upstream and keep the local patch, clearly flagged, until it lands.
  - **Local edits that are genuinely ahead of the kit** — a fix made here first — are the
    one case to route *upstream* instead: open a PR against the kit rather than
    overwriting your better version.

  **If you keep a local patch, do not leave it in place through Step 4.** Step 4 records
  the baseline from the files as they sit, so a patch still applied here is recorded as
  *what the kit installed* — and every later upgrade then reports that file `STALE`,
  whose instruction is "replace it, nothing local is lost". The flag saying someone chose
  that patch is destroyed by the step meant to protect it. Set the patch aside now (take
  the kit's copy, keep the diff), let Step 4 record, then re-apply it. It will read
  `LOCALLY EDITED` from then on, which is the whole point.
- **`unknown-version`** → the manifest has no entry, so drift is unjudgeable. Treat as
  `differs` and diff by hand.

Never batch-replace the whole list because most of it was `unchanged`. The `differs`
entries are exactly where the risk is.

## Step 4 — Refresh the non-engine pieces

- **Shared workflows** (`docs/agentic-dev-kit/workflows/`) — same state logic as engines.
  These are prompts an agent reads verbatim; a stale one silently teaches old behavior.
- **Runtime adapters** (`.claude/skills/`, `.agents/skills/`) — follow Step 1's
  rendered comparison per path. Refresh `kit-stale`, leave `kit-current` alone,
  install `missing`, and report but preserve `adopter-owned`. For a Codex
  `openai.yaml` row marked `policy-stale`, inspect the YAML and reconcile an explicit
  `policy.allow_implicit_invocation: false` setting, preserving the adopter's other
  keys; take the kit's whole file only when those keys have no adopter changes.
  **Before deleting a
  `kit-retired` command, search the repository for references to `.claude/commands/`
  and to the command's own path**: the adopter's own scripts, CI and config can read
  the old location, and the rendered comparison does not see them. Skip only the hits
  in files under this repo's `kit-manifest.json` `files` key that Step 1 reported
  unchanged or plain `STALE`: those hold the kit's own bytes, which name that path to
  describe it. Any other hit may be the adopter's, including one in an `adopter_owned`
  file or in a file Step 1 reported `LOCALLY EDITED` or `differs`. A literal search
  misses a path the adopter builds from parts, so read each remaining hit, and any
  adopter tooling that walks `.claude/`, before judging.
  When nothing references it, delete it once the skill beside it is in place. When adopter code or
  CI depends on it, keep the command and route that tooling change separately: Claude
  Code runs the skill in preference to a same-named command, so the kept command is
  inert. Take each refreshed or installed Codex skill's
  `agents/openai.yaml` from the kit along with its `SKILL.md`, unless the adopter has
  edited it. Do not infer ownership
  from a slug or from the presence of a shared-workflow link: the byte comparison is
  what distinguishes generated glue from authored policy. An adapter migration that
  Step 1's selected changelog entry names as required to obtain changed gate semantics
  still needs an explicit reconciliation: move adopter policy into config or the shared
  workflow, then take the rendered binding. Stop for irreconcilable local behavior
  rather than retaining an adapter that bypasses the new gate. PR `#595`'s
  `post-merge-systemize` entry is the worked instance.
- **Templates** (`docs/templates/`) — refresh only within the recorded install set,
  using Step 2's gate. Preserve `not_installed` declines and skip refresh when the
  baseline is partial. The *rendered* docs are yours and are never touched.
- **`.claude/settings.json`** — if this repo has its own, **merge** the kit's hooks and
  permissions into it rather than replacing; it likely carries project-specific entries.

### Refresh generated Claude lens definitions

After refreshing `panel_prompt.py`, compare the configured Claude lens definitions
with a fresh render, even when `review.fallback_panel` did not change. The generator's
contract can change independently of configuration. Use the adopter's merged config,
including its `review.fallback_panel.lenses`, `lens_compute.claude` and `paths.engines`;
never copy the kit checkout's `.claude/agents/` definitions into the adopter.

This step applies only when the adopter uses Claude lens definitions and the upgrade
plan installs `panel_prompt.py` with its dependencies. If that engine was declined or
is unavailable, report the regeneration gap and preserve existing definitions; do not
install a declined engine just to quiet the report. If the plan retains a locally
patched generator, make that limitation explicit before judging its output.

**Check the credential-free boundary before you render anything** (`#1534`). A generated
definition grants Bash only, and a lens counts only when it runs inside a boundary:
`review.fallback_panel.host_sandbox` with an empty `worker_launcher.claude`, or an
absolute `worker_launcher.claude`. Run the refreshed doctor against the adopter root
and read its `lens_boundary_problem` (`--json`) or its `⚠ lens boundary:` line. When it
names a problem, regenerating turns every lens into one that stops before its first
command, and the fallback panel becomes unavailable for every pull request that needs
it. Tell the operator that before writing any definition. Say which setting it names
and that the panel stays unavailable until one boundary is configured, as
[`fallback-review-panel.md`](../fallback-review-panel.md) *Credential-free reviewer
execution* describes. When the adopter has filled
`review.fallback_panel.subscription_route.operator_logins`, the doctor's message also
says that those logins' own pull requests can use the *Operator subscription route*,
which needs no boundary. Every other pull request's panel is still unavailable. The
route is off unless the adopter fills that list, and the upgrade must not fill it. Regenerate only on the operator's go-ahead; otherwise preserve the
existing definitions and record the gap in the upgrade's report.

For each configured lens, set `UPGRADE_LENS` to its name and `UPGRADE_PREVIEW_DIR` to
an existing absolute, session-owned scratch directory outside the repository. Render
a preview with the refreshed **installed** engine and an explicit adopter root:

```bash
: "${REPO:?REPO is not set — re-run Step 0}"
: "${UPGRADE_LENS:?choose a lens from the adopter config}"
: "${UPGRADE_PREVIEW_DIR:?select the session-owned preview directory}"
case "$UPGRADE_PREVIEW_DIR" in /*) ;; *) exit 1 ;; esac
DEFINITION_PREVIEW="$(mktemp "$UPGRADE_PREVIEW_DIR/lens-definition.XXXXXX")" || exit 1
uv run "${REPO:?REPO is not set — re-run Step 0}"/<engine-dir>/panel_prompt.py \
  --root "${REPO:?REPO is not set — re-run Step 0}" \
  --runtime claude --lens "$UPGRADE_LENS" --agent-definition \
  > "$DEFINITION_PREVIEW" || exit 1
```

Compare that preview with `$REPO/.claude/agents/<lens>.md` before writing the
installed definition. A failed render stops this lens's refresh; its partial preview
is not a replacement. Leave an identical definition alone. Refresh an unchanged
previous kit-generated definition after establishing that provenance; reconcile and
preserve adopter-authored additions instead of overwriting them based on a generated
header. Install a missing definition only when the upgrade plan calls for it. Do not
delete definitions for removed or renamed lenses automatically: inspect their callers
and retain or migrate them deliberately.

Rerun the refreshed doctor's lens-definition report against the adopter root after
reconciliation, and report any remaining difference with its disposition. Generated
Claude definitions carry Claude compute; this step does not create Codex agent
files. A definition written during a Claude session may only become available in a
new session, so file reconciliation alone is not evidence the runtime loaded it.

**Then record the baseline — this step is not optional, and its omission is what made
`differs` unjudgeable for every adopter until now:**

```bash
uv run "${KIT:?KIT is not set — re-run the kit block in Step 0}"/scripts/kit_doctor.py --root "${REPO:?REPO is not set — re-run Step 0}" --check-upgrade "${UPGRADE_COMMIT:?set UPGRADE_COMMIT to the full SHA recorded in Step 0}" || exit 1
uv run "${REPO:?REPO is not set — re-run Step 0}"/<engine-dir>/kit_doctor.py --record-install --from-kit "${KIT:?KIT is not set — re-run the kit block in Step 0}"
```

This rewrites `kit-manifest.json` **here** to record what this repo now has installed —
**and, as `not_installed`, what it deliberately does not** — stamped with the kit commit
it came from. That second list is what carries Step 3's decisions forward: an absence in
it reports as `declined` rather than as an open question, so the next upgrade stops
asking. Repo-only entries are omitted from both baseline maps because they were never
install candidates; an older baseline may still name a withdrawn path, but inspection
ignores it. Skip this step and every decline you just made is re-asked next time, which is
the conversation the PR-body note was standing in for. Nothing else writes it: `/adopt` and `/upgrade`
copied kit files in and left this file at whatever it was on the day it first arrived, so
an adopter's baseline drifted further from its own tree with every upgrade. Measured on a
real adopter (2026-08-03): its manifest recorded `wrap-up.md` at the kit's 2026-07-15
version while the file beside it had been installed from a 2026-08-03 commit — nineteen
days of skew, against which three untouched files read as local edits.

**Order matters, and it is the reverse of what feels natural.** Run this *after the
copies and before re-applying any local patch you decided to keep*:

- A patch applied **after** recording reads as `LOCALLY EDITED` at every future upgrade —
  which is what you want for a patch you are carrying deliberately.
- A patch applied **before** recording is baked into the baseline and reads as `STALE`
  forever, silently losing the flag that says someone chose it.

Commit the rewritten `kit-manifest.json` with the rest of the upgrade.

## Step 5 — Verify

```bash
uv run "${REPO:?REPO is not set — re-run Step 0}"/<engine-dir>/kit_doctor.py --manifest "${KIT:?KIT is not set — re-run the kit block in Step 0}/kit-manifest.json" || exit 1
tmp="$(mktemp -d)" || exit 1
DEVKIT_STATE_ROOT="$tmp" uv run --with pytest --with pyyaml python "${REPO:?REPO is not set — re-run Step 0}"/<engine-dir>/run_installed_tests.py --root "${REPO:?REPO is not set — re-run Step 0}" || exit 1
uv run "${REPO:?REPO is not set — re-run Step 0}"/<engine-dir>/check_doc_budget.py || exit 1
```

**`DEVKIT_STATE_ROOT` is not optional here. Each command must succeed before
the next runs, including creation of the temporary root.** `<engine-dir>/pr_watch.py` computes its persistence root once, at import
time — the only engine that reaches `state/` at all, and it resolves at
import rather than per call, so an override has to be in the environment
before the process starts. The resolution has three branches, not two:
`$DEVKIT_STATE_ROOT`,
then a `.devkit_state_root` marker walked up from the engine's own directory,
then the primary cockpit checkout’s `state/`. Outside a lane there is no marker, so absent the env var
the third branch is what you get — and running this suite then writes fixture
data straight into this repo's live `state/pr-watch/`, the merge gate's own
evidence store, while the run otherwise looks clean. `#428` measured it: an unpatched run overwrote
`state/pr-watch/1.json` and `4242.json` with a fabricated review receipt and
a reset `seen` set. A conftest fixture closes this for anyone who has it (see
`scripts/tests/conftest.py`'s `_hermetic_state_root`), but this command is
the independent outer layer: it protects a sized-down adopter whose declared
install set includes a runnable test module without every conftest or sibling test.
Test paths are kit-owned and upgradeable now, but they remain individually declinable,
so a partial test surface is a supported case rather than evidence of a broken
upgrade. The runner reads the adopter's `kit-manifest.json`, invokes only declared
top-level `test_*.py` modules under the configured engine's test roots, and says when
there are none. A present but undeclared test is not part of the installed kit suite;
a declared module whose support imports were declined is an inconsistent installation
and fails collection rather than being silently skipped. The runner avoids passing a
declined directory to pytest and stopping before an installed test can run. That is the
current form of the case
`#40`/`#132` first exposed.

Keep the separate assignment and its `|| exit 1` check before the test command,
not an inline
`DEVKIT_STATE_ROOT=$(mktemp -d) …`. The inline form fails **open**: a failed
`mktemp -d` prints nothing to stdout, so the var is set to the empty string,
and `_resolve_state_root` treats an empty value as *no override at all* and
falls back to the repo default — landing the whole suite in live `state/`,
which is the one outcome this line exists to prevent. The explicit refusal makes
the assignment's exit status gate the run, so a failed `mktemp` skips the tests
instead of silently redirecting them at the thing they would damage.

`kit_doctor` should now report zero mismatches of every kind — `differs`, `STALE`,
`STALE and LOCALLY EDITED` — and zero `unknown-version`. `LOCALLY EDITED` should be zero
**except for the local patches you deliberately kept in Step 3 and can name**; see the
paragraph below, which is the one expected exception rather than a caveat on the rule.
Because Step 4
has just written a declared install set, the absences should now read
`✓ intact for this adoption — N file(s) declined` rather than a bare `missing` count, with
**zero `removed` and zero `new-upstream`**: the first would mean something was deleted
after the record, the second that a file you were offered in Step 3 was neither installed
nor recorded as declined. Anything else means Step 3 left something.

A **`missing`** count surviving this step is itself a finding: Step 4 writes the declared
set, so the state it eliminates should not be reachable here. The report's own `baseline:`
note names the causes; these are the ones worth knowing, and the second is the one you
will actually hit:

- `--record-install` did not run, or ran against a different root.
- The baseline predates the declared install set, or its `files` / `not_installed` value
  is malformed — `kit_doctor` declines to read a scope out of either, rather than guess.
- **Step 4 reported unverified paths.** One kit-owned file that is present but does not
  byte-match the source kit suppresses the **entire** `not_installed` key — the record is
  partial, so it declares no scope at all, for every file rather than just that one — and
  `--record-install` exits 1 saying so. A local patch you kept but did not set aside per
  Step 4's ordering rule is the usual way in. Reconcile the paths it named, then re-run.

**The `baseline:` note cannot tell the second cause from the third**, so do not read it as
deciding between them: an absent declared set is the only evidence either leaves, and a
baseline written moments ago by a current kit looks identical to an old one. The note says
so. What distinguishes them is Step 4's own output — `--record-install` exits 1 and lists
the unverified paths — so check that, not the note.

That exception, stated once: a local patch you chose to keep in Step 3 reports
`LOCALLY EDITED`, which is the baseline working as intended. Name it in the PR body so
the next upgrade does not re-litigate it. A `LOCALLY EDITED` file you cannot name is not
this case — it is Step 3 leaving something.

It should also now print a `baseline:` line naming the kit commit you installed from —
and **the sha it names has to be checked, not just the line's presence.** On a repeat
upgrade the previous cycle's baseline is still on disk, so a skipped Step 4 prints a
perfectly well-formed line naming the commit you upgraded from *last* time:

```sh
git -C "${KIT:?KIT is not set — re-run the kit block in Step 0}" rev-parse HEAD   # the baseline: line shows its first 12 chars
```

`none recorded` means Step 4's `--record-install` never ran. A line reading `compared
against ITSELF` means you invoked `kit_doctor` bare — that run has no upstream in it and
cannot report staleness at all; re-run it with `--manifest` as shown above.

> **Known gotcha:** the `state_paths` tests fail when run from inside a worktree carrying
> a `.devkit_state_root` marker — the fixture neutralizes the environment but not marker
> discovery. Verify in the assigned task worktree without that marker. If the assigned
> tree carries one, use a separate marker-free verification worktree at the candidate
> commit and record that directory with the result. Do not move verification into the
> primary checkout or delete another session's marker.

## Step 6 — Record the friction, then hand off

Append anything this upgrade surfaced to the friction log (`paths.friction_log`) — an
engine you had to edit, a config key that didn't exist, a `missing` piece the report
couldn't classify. Tag `[kit]` on anything that is a kit-side fix and open an issue
upstream. That is Principle #2 applied to the kit itself, and it is how the four shapes
this skill handles were discovered in the first place.

**If Step 2 ran in a linked worktree and `init.sh` printed `deferred` for the pre-push
hook, the shared hook still has to be installed once the upgrade has merged.** Include
that in the PR body you open below, so the operator sees it at merge time. After the
merge, run it from a checkout of the merged revision. In the primary checkout, once it is
on that revision, run `make install-hooks` if the repository has that target, or else
re-run `./init.sh --no-clobber`. Alternatively run
`DEVKIT_INSTALL_SHARED_HOOKS=1 ./init.sh --no-clobber` from a fresh linked worktree of
it. Then confirm, from the primary checkout, that `kit_doctor` reports the hook installed
(from a linked worktree it can report it missing, `#61`). Until then, checkouts keep the
hook they had.

Open the completed work as a **ready-for-review PR** summarizing: schema version before
→ after, which engines were refreshed / diffed / deliberately skipped, and any
local-edit-vs-config resolution you made. Leave the merge to the operator — an upgrade
touches the machinery every other workflow runs on. Ready status invites review and
does not authorize merge. Run `pr-watch --assert-ready` immediately after creation,
before its normal watch-and-fix loop. This step runs after the upgrade and PR body are
complete, so the material unfinished-work exception in `pr-watch` does not apply.

## Lite profile

A lite install (`adopt.md`, *Lite profile*) holds the kit's files that `adopt.md`'s
*Lite profile* L3 copies: the lite workflow docs and their skills. Its config, plan,
friction inbox and `AGENTS.md` section are the repository's own. Upgrading it means
replacing the kit files that were not edited here with the kit's newer copies,
settling the edited ones with the operator, and recording the new baseline. Nothing
is installed in the repository to do it: `uv` on this machine runs the kit clone's
`kit_doctor.py --upgrade-lite`, which reads the upgrade and, with `--apply`, makes it
(#1406).

**No step here carries a shell variable to a later one.** An agent harness often
starts a fresh shell for every command (#1410). Every command below names its inputs
on the command line, as absolute paths you write out: the kit clone's path, the
repository's root and its branch. Write them down from U1's output, in your notes or
your reply to the operator, and copy them from there.

### U1 — Kit, configuration, branch

Run Step 0's config check, then the **kit block** above, from the checkout you are in
and before anything else. The configuration rules this upgrade applies are the
**fetched** kit's: the repository's installed copy of the lite workflows is the one
being upgraded, and an older one lacks rules a newer one stops on. The kit block
writes only its clone, inside the git directory, and prints `KIT=<path> at <sha>`:
that path is **the kit** for the rest of the upgrade. The clone is
`<git-dir>/agentic-dev-kit/<branch>` of the checkout you ran it in, keyed to the branch
checked out there. On a repository with a protected branch that is normally the primary
checkout on `<protected-branch>`, not the task worktree selected below, so removing
that worktree leaves the clone in place: U6 deletes it by its path. Run every command below from it,
never from another clone. `--upgrade-lite` refuses a clone that is not clean, and U2's
read checks the full SHA from the `kit commit:` line. Write it down with the clone path.

Then read the configuration of the repository exactly as *Read the configuration* in
the kit's `docs/agentic-dev-kit/lite/lite-wrap-up.md` says, every copy included
(committed, staged and working tree). **Each of that section's hard stops stops the
upgrade**, before any change to the repository and before any worktree is made; say
which to the operator. Do not restate or shorten its rules here: a value that section
refuses never decides where a commit goes. Then choose by the `<protected-branch>`
that section reads:

- **Named** → run *Select the task worktree* above, with `UPGRADE_BASE` set to that
  branch. A reused worktree whose branch is `<protected-branch>` is refused: stop. U6
  opens a pull request. A lite repository usually names a branch only for its
  wrap-up, and configures no worktree location or scratch roots. When it names none,
  and the operator names none, `UPGRADE_BRANCH` is `chore/kit-upgrade-<sha>` and
  `UPGRADE_WORKTREE` is `<checkout>-kit-upgrade-<sha>`, beside the checkout, where
  `<checkout>` is the checkout's absolute path and `<sha>` the short commit the kit
  block printed. The kit commit is the unique suffix; a date alone is not. On lite the
  roots to stay outside are every checkout of this repository and the system temp
  directory; when the checkout itself is under the system temp directory, the default
  is too, so ask the operator for a path. When the default branch or path already exists, a previous attempt left
  it: settle it with the operator, never by deleting it.
- **Absent from every copy** → the repository takes direct commits. The upgrade
  commits to the branch checked out, in the checkout in use, unless the operator names
  another branch or asks for a task worktree.

The **root** is the top of the checkout the commit is made in (the task worktree,
when one was selected), and the **branch** is the branch the commit goes to. Every
`--upgrade-lite` call takes both, as `--root` and `--branch`, and first runs the
**write-target check**: the root must be the top of a checkout, on that branch, and
the branch must not be named by `vcs.protected_branch` in any copy of the config. A
copy that does not parse, or a `vcs.protected_branch` that names no branch, refuses
too. That check is a guard on the writes, not U1's configuration read: U1's stops come
first.

Done when no stop fired and you have written down the kit's path, the root and the
branch.

### U2 — Read the upgrade (read-only)

```bash
uv run <kit>/scripts/kit_doctor.py --upgrade-lite --root <root> --branch <branch> --check-upgrade <sha>
```

Use the full SHA U1 selected. U2 checks the committed install's ancestry before
offering copies. An older, unrelated or unresolvable candidate stops the upgrade.
A baseline with unknown provenance permits diagnosis only. Every mode, including
direct U4 apply, can fetch missing history into the clone to establish ancestry.

It writes nothing to the repository. To read the changelog it deepens a `--depth 1`
kit clone, which writes only into the clone's git directory. It exits 1 with a
`refused:` line or `stop:` lines when the upgrade cannot go on, and 0 otherwise. Read
it in order:

- **`kit:` and `target:`.** The kit's commit, and the root, the branch and each
  protected branch the config's copies name. A `refused:` line instead names what the
  write-target or kit check found: settle it, never by guessing a binding.
- **`refused:` and `stop:` lines.** Each stops the upgrade: say which to the
  operator.
  - `profile:` other than lite: this is not a lite install.
  - `config schema`: the repository's `kit.version` is not the kit's. No lite
    migration is written, and the `./init.sh` the full report suggests is the full
    profile's, which a lite repository does not have (#1320).
  - A file in a state the committed baseline cannot describe, such as `differs`,
    `missing` or `unknown-version`.
  - No committed baseline, refused: the install was never recorded. **Stop and ask
    the operator.** Do not run `adopt.md`'s L4 to make one: L4 records against the
    kit clone, which is the newer kit, so a record from it would describe none of the
    older files as installed, under the new kit's commit, with no committed baseline
    to restore (#1320).
- **`baseline (committed):`.** The kit commit the committed `kit-manifest.json` names,
  or `recorded, install provenance unknown` when it names none. Every state here is
  judged against the **committed** baseline, never the working tree's: a record an
  abandoned attempt left there is named in a `note:` and ignored.
- **`record:`.** `owed` until the committed baseline names the kit's commit, even when
  no file needs taking: a session that stopped after copying leaves every file
  `unchanged` and the record still owed. `recorded in the working tree` means U4 ran
  and U6 has yet to commit it. The upgrade is done only at `not owed`.
- **`files:`.** One row per lite file: its state, and what U4 does with it.
  - `unchanged` — nothing to take.
  - `stale` or `new-upstream` — U4 takes the kit's copy; nothing local is lost.
  - `locally-edited` or `stale-and-edited` → `decide` — someone edited it here. The
    lite `AGENTS.md` section says to take the kit's copy rather than edit one here, so
    the edit is moved to a repository source or the plan, with the operator, and the
    row gets `--take`, or the edit is lost. For a skill only, the operator may instead
    keep it as the repository's own: `--keep`. A doc cannot be kept.
  - `declined` → `keep` — a skill the committed baseline keeps as the repository's own.
    U4 carries it, and `--take` gives it up for the kit's copy.
  - `declined` → `decide` — a kept skill no longer on disk: `--take` installs the
    kit's copy, `--leave-absent` leaves it gone.
  - `removed` → `decide` — recorded as installed, now absent: `--take` or
    `--leave-absent`, as the operator says.
  - `declined` → `nothing to do` — the kit's skill was not installed when the
    baseline was recorded, such as the Claude skill L3 skipped for a
    `.claude/commands/<slug>.md` the repository kept.
- **`kept skills`.** The skills the committed baseline keeps, and whether each is on
  disk.
- **`AGENTS.md section:`.** The kit-owned bullets of
  `## Session discipline (agentic-dev-kit, lite profile)` against `adopt.md` L3's, by
  bullet, rewrapping ignored (#1409). The repository sources under the section are
  the repository's and are not compared. Each changed bullet is offered in U3.
- **`changelog:`.** Each `changelog.d/` fragment the kit wrote after the committed
  baseline's commit, newest first (#1408). With no provenance it reads from the lite
  profile's first commit, and says so. Only entries about the lite docs, the lite
  skills, the lite config keys or `adopt.md`'s *Lite profile* concern this repository:
  say which those are, and that the rest are outside the profile.
- **`apply (U4):`.** The command U4 runs, with the kit commit filled in and a
  `[... | ...]` choice for each `decide` row.

Do not decide from the adapter report here. For a lite skill it reads only
`kit-current` or `adopter-owned`, so an unedited copy from an older kit reads as the
repository's own. The rows above decide.

Done when no stop fired, and the rows, the section difference and the changelog
entries that concern this repository are listed.

### U3 — Propose the plan, then wait

Show the rows U4 takes, keeps or leaves absent, and one row per `decide` with the
decision proposed: **take** (with where an edit being replaced goes), **keep** (a
skill only), or **leave absent**. Add a row for each config change and each section
bullet the operator would take, name the branch from U1, and say whether the record is
owed. Wait for the operator's go-ahead; the approval is for the kit commit U2 printed.

### U4 — Take the kit's copies and record the baseline

Before a `--take` on an edited file, move its edit where U3 said it goes: the copy
overwrites it. Then run U2's `apply (U4):` command, each choice replaced by the flag U3
approved:

```bash
uv run <kit>/scripts/kit_doctor.py --upgrade-lite --root <root> --branch <branch> --apply --kit-commit <sha> [--take <path>]... [--keep <skill>]... [--leave-absent <path>]...
```

It runs U2's checks again, and refuses when the kit clone is not at `--kit-commit`:
U3's plan was made against that commit. A kit origin that moved since is named in a
`note:` and not refused; the next upgrade takes it. A flag naming a path that is not a
lite file, a `--keep` on a doc, or a path in two flags exits 2 before anything is
read. Then, in order, and nothing is written until each step before it passed:

1. **Every row is settled.** An undecided `decide` row, or a state the baseline cannot
   describe, is a `refused:` line.
2. **Every take, and the record, can be written.** A target that is a symlink, a
   directory or another non-regular file, under a symlinked directory, behind a path
   that is not a directory, hardlinked or read-only is refused. So is a Claude skill
   while `.claude/commands/<slug>.md` exists, as a file or a symlink, because the
   skill would silently shadow that command. One refusal refuses the whole run:
   `nothing taken, nothing recorded`.
3. **The record would pass.** The record is predicted on the tree as it will be after
   the takes. A take whose kit file does not match the kit's own `kit-manifest.json`
   refuses: the clone is not the kit its commit names (a checkout made with
   `core.autocrlf`, or an edited clone), so delete it and run the kit block again. So
   does any file the record would find is not the kit's copy and was not kept. The
   result is again `nothing taken, nothing recorded`.
4. **The copies.** Each lands by rename, and prints `took: <path>`. A copy that fails
   prints `stopped:` and records nothing.
5. **The record.** `kit-manifest.json` is rewritten by rename for the kit's commit,
   carrying each kept skill still on disk that was not taken, and each `--keep`. It
   is checked again on the real tree; a file that changed during the run fails it,
   which leaves the committed baseline in place: `not recorded`.

It prints `kept:`, `left absent:`, `recorded:`, and a `stage:` line for each path U6
stages: each taken file, each file an earlier interrupted run already copied that
differs from the commit, and the record. When the taken files and the record all equal the committed ones, it prints
`unchanged against HEAD` instead of `stage:` lines: U6 stages none of them, and
commits only U3's config and `AGENTS.md` edits, if there are any. When the committed
baseline already names the kit and no row needs anything, it prints `nothing to do:`
and writes nothing. If a file an earlier interrupted run copied still differs from the
commit, it prints `nothing to record:` and a `stage:` line for each such file instead,
and writes nothing either. Every run starts from the committed baseline, so after any refusal
settle it with the operator and run the same command again. Never remove a symlink, a
directory or a command yourself. Then make the config changes and section edits U3
approved by hand. U5 verifies all of it.

Done when the command exited 0.

### U5 — Check before the commit

Run U2's command again, replacing `--check-upgrade <sha>` with `--kit-commit <sha>` for the commit U4 applied. It
pins that commit in place of U2's freshness check, so a kit origin that moved since U4
is named in a `note:` rather than refused. It repeats the write-target check on the
checkout U6 commits in, and must exit 0 and print
`record: recorded in the working tree`, or `record: not owed` after a U4 that printed
`unchanged against HEAD`, `nothing to do:` or `nothing to record:`. Its rows still read the committed
baseline, so a row U4 settled with `--leave-absent` still reads `decide` until U6
commits.

It also runs `adopt.md`'s *Lite profile* L5 itself, with the kit and the record that
names it, after U3's hand edits (#1419). Its two `verify (L5):` lines are the install,
which must read `intact for this adoption — lite install`, and the skill bindings,
which must read `as L5 expects`. A kept skill must be on disk; any other `declined`
file must not be, and the install line names it, so check each one named is the
Claude skill a kept command replaced or a file U3 left absent. Anything else, and any
binding that is neither the kit's render, a kept skill, nor a kept command and the
Claude skill it replaced, is a
`stop: verify (L5):` line and exit 1. So is a U5 that cannot run L5 because U4 has
not recorded for this kit, which names why. Settle each with the operator, then
re-run U4 and U5.

Done when it exited 0 and printed both `verify (L5):` lines.

### U6 — Commit and hand off

When U4 printed `nothing to do:` or `unchanged against HEAD` and U3 approved no config
or `AGENTS.md` edit, there is nothing to commit and no pull request. Remove the task
worktree and branch U1 made, if it made one, delete the kit clone now, and go on to
the report below. Otherwise, stage by name every `stage:` path U4 printed, and each config or `AGENTS.md` edit U3
approved. Run the lite `review` workflow on the staged change, as the lite `AGENTS.md`
section requires before a commit, and settle what it finds. Commit on U1's branch,
which is never `<protected-branch>`. When `vcs.protected_branch` is set, push and open
a ready pull request from the task branch and leave the merge to the operator.

The upgrade's commit records the upgrade, so U6 adds nothing to the living plan for
it; the lite `wrap-up` decides whether anything is left to hand over. A plan line the
upgrade made false, such as one naming the kit commit, is the kind of doc line
`review` finds: correct it in the upgrade commit.

Delete the kit clone, by the path U1 wrote down, once the upgrade has landed: after the
pull request merges, since a review fix may need U4 and U5 again, or after the commit
when there is no pull request. A session that ends before the merge names the clone's
path in its report, so whoever finishes the upgrade deletes it. Report the kit commit before and after, what was taken,
kept and settled, and the changelog entries that concern this repository. Record
repository-side friction the upgrade surfaced in the friction inbox
(`paths.friction_log`). Send a kit-side fault one way: file it upstream, or put it in
the inbox for `wrap-up` to send on, not both.
A move from lite to the full profile is not this workflow: its path is not written yet
(#1320).
