#!/bin/sh
# init.sh — bootstrap for the agentic-dev-kit.
#
# Run from the root of the repo you copied this kit into — at adoption, and
# again after pulling a kit update (that is the supported upgrade path).
# Idempotent: re-running re-prompts (showing the current value as the default),
# migrates an older config schema forward without guessing over existing
# values, and never clobbers a doc that is already in use — only one that is
# missing, or whose FIRST LINE opens an HTML comment beginning with one of two
# markers: `devkit-template: unrendered` on a shipped narrative skeleton, or
# `devkit-source: kit-own` on the kit's own root AGENTS.md / CLAUDE.md.
#
# `--no-clobber` narrows that to MISSING ONLY, and reports every marker-carrying
# file it therefore declined. It exists because a caller who did not put those
# files there cannot know which of the two things a marker means — see usage().
#
# Requires: sh, plus awk, grep, sed, mv, rm, cat, head, mkdir, chmod, touch,
# basename, dirname, date and git. No non-stdlib dependencies.

set -eu

CONFIG_FILE="config/dev-model.yaml"

usage() {
  cat <<'EOF'
Usage: ./init.sh [--no-clobber] [--help]

Bootstraps the agentic-dev-kit in the current repo:

  1. Prompts for project.name, runtime.default, systemize.operator_logins,
     tracker.backend (+ project name and, for Linear, team/project ids),
     vcs.protected_branch, notify.user_key, and review.bots — each showing the
     current value in config/dev-model.yaml as the default. Press Enter to keep
     the default.
  2. Stamps the answers into config/dev-model.yaml in place.
  3. Migrates an older config schema forward in place (kit.version) and
     stamps the current generation.
  4. Renders the four narrative docs and both root entry points — AGENTS.md
     (the contract) and CLAUDE.md (the Claude binding that imports it) — from
     docs/templates/, but only when a target is missing or its FIRST LINE
     OPENS AN HTML COMMENT beginning with the unrendered marker or the kit-own
     marker. A file that merely mentions a marker is in use and is left
     byte-identical.
  5. Appends the kit's state-sandbox paths and its local-overlay paths
     (config/*.local.yaml, .claude/settings.local.json) to .gitignore if
     they're missing (never duplicates a line on re-run).
  6. Installs the pre-push hook as a shim (honoring core.hooksPath), and
     reports — never writes — the PR follow-through hook's registration for
     each runtime that is missing it. From a linked worktree, a hooks
     directory other checkouts share is reported, not written (`already
     current` or `deferred`) unless DEVKIT_INSTALL_SHARED_HOOKS=1 is set:
     install it from the primary checkout once the change has merged.
  7. Prints the runtime-specific session-start invocation.

Options:

  --no-clobber  Seed only genuinely-ABSENT targets in step 4. A target that
                already exists is never written, including one carrying a kit
                marker — each is reported as
                `left untouched (--no-clobber): <path>` and listed again in a
                summary at the end, so nothing is declined silently.

                Use it when you do not know what is in those six files. The
                cost is that a PRISTINE skeleton is left unrendered too: the
                markers say "the kit may own this file", not "this file is
                still the kit's", and no flag can tell a shipped skeleton from
                an adopter's own doctrine written under the same first line.
                Delete such a file (or re-run without the flag) to have it
                rendered.

Safe to re-run at any time. Run it from the repo root (the directory that
contains config/dev-model.yaml).
EOF
}

# Seeding mode. 0 = today's behaviour (a marker means the kit owns the file and
# renders over it); 1 = --no-clobber, where an EXISTING marker-carrying file is
# reported and left byte-identical. See seed_doc for where the flag is read.
NO_CLOBBER=0
# Newline-delimited list of what --no-clobber declined, for the end-of-run
# summary. Newlines rather than spaces so a configured path containing one
# survives the round trip.
NO_CLOBBER_SKIPPED=""

# An UNRECOGNIZED argument is an error, not something to skip past. This loop
# used to ignore anything that was not --help, which for a safety flag is the
# worst available behaviour: `./init.sh --no-clobbler` would render over the
# adopter's files and exit 0, having silently declined the guarantee its caller
# asked for. Failing here costs a typo'd run and saves a destroyed file.
#
# The residual, stated because nothing in this script can close it: an init.sh
# copy PREDATING this flag ignores `--no-clobber` the same silent way. `/adopt`
# copies the current script, so the pairing is right there; an operator running
# the flag against an older vendored copy is the case with no mechanical guard.
for arg in "$@"; do
  case "$arg" in
    --help|-h)
      usage
      exit 0
      ;;
    --no-clobber)
      NO_CLOBBER=1
      ;;
    *)
      echo "error: unknown argument '$arg'" >&2
      echo "Run './init.sh --help' for the supported flags." >&2
      exit 2
      ;;
  esac
done

if [ ! -f "$CONFIG_FILE" ]; then
  echo "error: $CONFIG_FILE not found." >&2
  echo "Run this script from the root of the repo you copied the kit into" >&2
  echo "(the directory that contains config/dev-model.yaml)." >&2
  exit 1
fi

# ── field get/set helpers ───────────────────────────────────────────────
# The config file is a flat, hand-authored YAML doc with predictable
# indentation (0 spaces = top-level section, 2 spaces = field or
# subsection, 4 spaces = field nested one subsection deep). These helpers
# track which section/subsection we're in as they scan, so a field name
# that repeats under two different sections (e.g. "backend:" under both
# tracker: and notify:) is never ambiguous.

# One YAML-aware trailing-comment scanner, shared by get_field and set_field
# (sh has no awk includes, so the function text is spliced into both programs).
# comment_idx(rest) returns the 1-based index where a trailing comment starts,
# or 0. The rules are YAML's (and therefore PyYAML's):
#   - a quote opens a quoted scalar only at the FIRST non-space position; a
#     mid-scalar apostrophe (O'Brien) or quote is literal. An earlier version
#     of this scan opened on any quote character, which silently absorbed a
#     real trailing comment into the value (issue #62, review round on #87).
#   - inside a leading-quoted scalar, # is literal until after the close quote.
#   - in a plain scalar, # opens a comment only when preceded by whitespace:
#     `board#view42` is one token, `board #view42` is a value and a comment.
# The kit's other readers do NOT fully agree with YAML here: kitconfig's
# _strip_comment opens a quote at any position, and devkit_config_scalar strips
# " #…" even inside quotes. Issue #88 tracks converging them; this scanner
# takes YAML's side rather than copying either divergence.
#
# #383: in a DOUBLE-quoted YAML scalar a backslash escapes the next character,
# so `\"` is a literal quote and does not close the scalar. The scan used to
# close there and then read a `#` that is still INSIDE the value as a trailing
# comment — for `url: "a \" b # c"`, get_field returned `"a \" b` and set_field
# re-attached the rest of the old value as a comment, corrupting the adopter's
# config silently. The single-quote arm handled its own doubled-apostrophe
# escape already, and that asymmetry inside one loop is what marked this as an
# oversight rather than a deliberate simplification. Skipping two characters is
# right for a doubled backslash too: it is one literal backslash, and stepping
# past both stops the second from escaping whatever follows.
#
# The fix is one line in the scanner below and the explanation is up here on
# purpose: the awk program is a SINGLE-QUOTED shell string, so an apostrophe in
# it has to be written `'\''` — a prose comment carrying one (or a doubled
# apostrophe as an example) ends the string and the next `eval` of it dies with
# a shell syntax error. Found by writing exactly that comment.
AWK_COMMENT_IDX='
  function comment_idx(rest,   n, i, j, qc, c, prev) {
    n = length(rest)
    i = 1
    while (i <= n && substr(rest, i, 1) ~ /[ \t]/) i++
    if (i > n) return 0
    c = substr(rest, i, 1)
    if (c == "\"" || c == "'\''") {
      qc = c
      j = i + 1
      while (j <= n) {
        # backslash escape inside a double-quoted scalar — see #383 above
        if (qc == "\"" && substr(rest, j, 1) == "\\") { j += 2; continue }
        if (substr(rest, j, 1) == qc) {
          if (qc == "'\''" && substr(rest, j + 1, 1) == qc) { j += 2; continue }
          break
        }
        j++
      }
      for (j = j + 1; j <= n; j++)
        if (substr(rest, j, 1) == "#") return j
      return 0
    }
    prev = " "
    for (j = i; j <= n; j++) {
      c = substr(rest, j, 1)
      if (c == "#" && prev ~ /[ \t]/) return j
      prev = c
    }
    return 0
  }
'

# get_field <section-line> <subsection-line-or-empty> <key-regex>
# Prints the current value (double quotes stripped, comment stripped, trimmed).
get_field() {
  wantsec="$1"
  wantsub="$2"
  keyre="$3"
  awk -v wantsec="$wantsec" -v wantsub="$wantsub" -v keyre="$keyre" "$AWK_COMMENT_IDX"'
    function emit_value(line,   idx, rest, cidx) {
      idx = index(line, ":")
      rest = substr(line, idx + 1)
      cidx = comment_idx(rest)
      if (cidx > 0) { rest = substr(rest, 1, cidx - 1) }
      gsub(/^[ \t]+|[ \t]+$/, "", rest)
      if (length(rest) >= 2 && substr(rest, 1, 1) == "\"" && substr(rest, length(rest), 1) == "\"") {
        rest = substr(rest, 2, length(rest) - 2)
      }
      print rest
    }
    BEGIN { cursec = ""; cursub = "" }
    {
      line = $0
      if (line ~ /^[A-Za-z_][A-Za-z0-9_.-]*:[ \t]*$/) {
        cursec = line
        gsub(/^[ \t]+|[ \t]+$/, "", cursec)
        cursub = ""
        next
      }
      if (line ~ /^  [A-Za-z_][A-Za-z0-9_.-]*:[ \t]*$/) {
        if (cursec == wantsec && wantsub == "" && line ~ keyre) {
          emit_value(line)
          exit
        }
        cursub = line
        gsub(/^[ \t]+|[ \t]+$/, "", cursub)
        next
      }
      # An exact two-space scalar is a sibling of any preceding subsection,
      # not its child. Reset scope before matching flat section fields.
      if (line ~ /^  [A-Za-z_][A-Za-z0-9_.-]*:/) {
        cursub = ""
      }
      if (cursec == wantsec && cursub == wantsub && line ~ keyre) {
        # Strip one MATCHING pair of double quotes, the way kitconfig does. The
        # old independent-ends gsub ate the closing quote of a value that only
        # ENDS with one (`he said "hi"` -> `he said "hi`) — panel round on #87.
        emit_value(line)
        exit
      }
    }
  ' "$CONFIG_FILE"
}

# set_field <section-line> <subsection-line-or-empty> <key-regex> <new-value-literal>
# Replaces the value for the matched field in place, preserving any
# trailing "# comment" on that line untouched.
#
# The VALUE reaches awk via the environment, never `-v`: `awk -v var=value`
# runs backslash-escape processing on the assignment, so a `\n` or `\\` in a
# prompted answer would be transformed before substitution (issue #62). The
# section/key parameters stay `-v` — they are this script's own literals, not
# adopter data.
set_field() {
  wantsec="$1"
  wantsub="$2"
  keyre="$3"
  newval="$4"
  tmpfile="${CONFIG_FILE}.tmp.$$"
  newval="$newval" awk -v wantsec="$wantsec" -v wantsub="$wantsub" -v keyre="$keyre" "$AWK_COMMENT_IDX"'
    function emit_replacement(line,   idx, prefix, rest, cidx, comment) {
      idx = index(line, ":")
      prefix = substr(line, 1, idx)
      rest = substr(line, idx + 1)
      cidx = comment_idx(rest)
      if (cidx > 0) {
        comment = substr(rest, cidx)
        printf "%s %s  %s\n", prefix, newval, comment
      } else {
        printf "%s %s\n", prefix, newval
      }
      changed = 1
    }
    BEGIN { cursec = ""; cursub = ""; newval = ENVIRON["newval"]; changed = 0 }
    {
      line = $0
      if (line ~ /^[A-Za-z_][A-Za-z0-9_.-]*:[ \t]*$/) {
        cursec = line
        gsub(/^[ \t]+|[ \t]+$/, "", cursec)
        cursub = ""
        print line
        next
      }
      if (line ~ /^  [A-Za-z_][A-Za-z0-9_.-]*:[ \t]*$/) {
        if (!changed && cursec == wantsec && wantsub == "" && line ~ keyre) {
          emit_replacement(line)
          next
        }
        cursub = line
        gsub(/^[ \t]+|[ \t]+$/, "", cursub)
        print line
        next
      }
      # Keep the write-side scope transition byte-for-byte equivalent to the
      # reader above: a two-space scalar leaves the preceding subsection.
      if (line ~ /^  [A-Za-z_][A-Za-z0-9_.-]*:/) {
        cursub = ""
      }
      if (!changed && cursec == wantsec && cursub == wantsub && line ~ keyre) {
        # comment_idx (shared above) finds the comment to re-attach — a blind
        # index() re-attached the tail of the old value as a growing
        # pseudo-comment on every re-run (issue #62).
        emit_replacement(line)
        next
      }
      print line
    }
  ' "$CONFIG_FILE" > "$tmpfile" && mv "$tmpfile" "$CONFIG_FILE"
}

# Insert a block immediately before a top-level section. Used only for schema
# additions introduced after the first template release; existing values are
# preserved rather than guessed over.
insert_before_section() {
  anchor="$1"
  block="$2"
  tmpfile="${CONFIG_FILE}.tmp.$$"
  blockfile="${tmpfile}.block"
  printf '%s\n' "$block" > "$blockfile"
  awk -v anchor="$anchor" -v blockfile="$blockfile" '
    function emit( line) {
      while ((getline line < blockfile) > 0) print line
      close(blockfile)
    }
    index($0, anchor) == 1 && $0 ~ /^[A-Za-z_]/ && !inserted { emit(); inserted = 1 }
    { print }
    END { if (!inserted) emit() }
  ' "$CONFIG_FILE" > "$tmpfile" && mv "$tmpfile" "$CONFIG_FILE"
  rm -f "$blockfile"
}

# Append a block to a named top-level section, immediately before the next one.
#
# Always returns 0. It is called under `set -eu` by migrations that do not test
# its status, so returning non-zero on "section not found" aborts init.sh
# entirely — which is how an earlier version of this change broke adoption for
# every config lacking one optional section. Callers that need to know whether
# the write landed must check the file afterwards; `ensure_review_key` does.
#
# The header is matched by PREFIX, not equality, so `review: `, `review:\r` and
# `review:  # comment` are still the section. The old `$0 == section` missed all
# three and disagreed with section_range about whether the section existed.
append_to_section() {
  section="$1"
  block="$2"
  tmpfile="${CONFIG_FILE}.tmp.$$"
  blockfile="${tmpfile}.block"
  # Blocks are authored at the kit's own 2-space body indent. Writing them
  # verbatim into a section indented differently produces a mapping with two
  # indent levels — which PyYAML refuses to load at all, taking the WHOLE config
  # down, while the stdlib reader tolerates it and silently applies last-key-
  # wins. Re-indent to whatever the section actually uses.
  body_indent=$(section_lines "$section" "$CONFIG_FILE" \
    | awk 'NF && $0 !~ /^[[:space:]]*#/ { match($0, /^[[:space:]]*/); print RLENGTH; exit }')
  printf '%s\n' "$block" \
    | awk -v extra="$(( ${body_indent:-2} - 2 ))" '
        { printf "%*s%s\n", (extra > 0 ? extra : 0), "", $0 }
      ' > "$blockfile"
  awk -v section="$section" -v blockfile="$blockfile" '
    function emit( line) {
      while ((getline line < blockfile) > 0) print line
      close(blockfile)
    }
    index($0, section) == 1 && $0 ~ /^[A-Za-z_]/ { inside = 1; header = NR }
    inside && NR != header && $0 ~ /^[A-Za-z_][A-Za-z0-9_.-]*:/ && !inserted {
      emit()
      inserted = 1
      inside = 0
    }
    { print }
    END { if (inside && !inserted) emit() }
  ' "$CONFIG_FILE" > "$tmpfile" && mv "$tmpfile" "$CONFIG_FILE"
  rm -f "$blockfile"
}

# Add one `review:` key if the review SECTION does not already define it.
# Per-key rather than per-block: the old migration appended a block defining
# five keys behind a single `noise_markers` guard, so an adopter who had
# `unavailable_markers` but not `noise_markers` got a SECOND definition of it —
# and both YAML readers resolve last-key-wins, silently replacing their list.
# Section-scoped and indent-agnostic: a whole-file `grep '^  key:'` both misses
# a 4-space-indented `review:` block (then appends a 2-space duplicate into it,
# which is not even valid YAML) and is satisfied by a same-named key under an
# unrelated section (then silently skips).
ensure_review_key() {
  key="$1"
  block="$2"
  if [ -n "$(section_lines review: "$CONFIG_FILE" | grep -E "^[[:space:]]+$key:")" ]; then
    return 0
  fi
  append_to_section "review:" "$block"
  if [ -n "$(section_lines review: "$CONFIG_FILE" | grep -E "^[[:space:]]+$key:")" ]; then
    echo "added review.$key to config/dev-model.yaml"
  else
    echo "WARNING: could not add review.$key to $CONFIG_FILE — add it by hand." >&2
    return 1
  fi
}

# Print a top-level child key from one section, ignoring a same-named key nested
# beneath another child. The section's own indentation is derived rather than fixed.
flat_section_key_line() {
  section="$1"
  key="$2"
  section_lines "$section" "$CONFIG_FILE" | awk -v key="$key" '
    /^[[:space:]]*($|#)/ { next }
    {
      match($0, /^[[:space:]]*/)
      indent = RLENGTH
      if (minimum == 0 || indent < minimum) minimum = indent
      lines[++count] = $0
      indents[count] = indent
    }
    END {
      for (i = 1; i <= count; i++) {
        line = lines[i]
        sub(/^[[:space:]]+/, "", line)
        if (indents[i] == minimum && line ~ ("^" key ":[[:space:]]*")) {
          print lines[i]
          exit
        }
      }
    }
  '
}

# Add one flat `parallel:` key if the section does not already define it.
# Existing flat values are adopter policy and remain untouched; nested names do
# not suppress the required launcher key.
ensure_parallel_key() {
  key="$1"
  block="$2"
  if [ -n "$(flat_section_key_line parallel: "$key")" ]; then
    return 0
  fi
  append_to_section "parallel:" "$block"
  if [ -n "$(flat_section_key_line parallel: "$key")" ]; then
    echo "added parallel.$key to config/dev-model.yaml"
  else
    echo "error: could not add parallel.$key to $CONFIG_FILE." >&2
    return 1
  fi
}

# Add one flat `triage:` key if the section does not already define it. Existing
# values remain untouched so an additive migration cannot silently rewrite adopter
# policy; preservation is not semantic validation, and the upgraded workflow names
# any now-invalid value the operator must change. Preflight proves the section is a
# shape this line-oriented writer can extend without changing its meaning.
ensure_triage_key() {
  key="$1"
  block="$2"
  if [ -n "$(section_lines triage: "$CONFIG_FILE" | grep -E "^[[:space:]]+$key:")" ]; then
    return 0
  fi
  append_to_section "triage:" "$block"
  if [ -n "$(section_lines triage: "$CONFIG_FILE" | grep -E "^[[:space:]]+$key:")" ]; then
    echo "added triage.$key to config/dev-model.yaml"
  else
    echo "error: could not add triage.$key to $CONFIG_FILE." >&2
    return 1
  fi
}

# The 1-based line range [start end] of a top-level section's body, or "0 0" if
# the section is absent. A section runs from its header to the next line that
# starts in column 1 with a key.
#
# These two helpers exist because every whole-file `grep '^  key:'` in a
# migration is a latent bug in two directions at once: it misses the key when
# the adopter's file uses a different indent, and it MATCHES a same-named key
# under an unrelated section. Both were shipped and both were caught in review.
section_range() {
  awk -v section="$1" '
    # FIRST match only. append_to_section writes to the first occurrence, so a
    # reader that reported the last one would have the two helpers disagreeing
    # about which block they are talking about on a duplicated section.
    !start && index($0, section) == 1 && $0 ~ /^[A-Za-z_]/ { inside = 1; start = NR; next }
    inside && /^[A-Za-z_][A-Za-z0-9_.-]*:/ { print start + 1, NR - 1; found = 1; exit }
    END { if (!found) print (inside ? start + 1 : 0), (inside ? NR : 0) }
  ' "$2"
}

# The body lines of a top-level section (empty when absent).
section_lines() {
  range=$(section_range "$1" "$2")
  start=${range% *}
  end=${range#* }
  [ "$start" -gt 0 ] || return 0
  awk -v s="$start" -v e="$end" 'NR >= s && NR <= e' "$2"
}

# Migrate the original single-runtime schema in place. Re-running init.sh is
# documented as idempotent; silently leaving an old config without these keys
# would make the new runtime-aware launchers appear bootstrapped while falling
# back to the wrong behavior.
# Where this repo's engines actually live. Probing beats defaulting: an adopter
# who vendored the kit under scripts/devkit/ (the documented namespaced layout)
# would otherwise be migrated to `engines: scripts`, and every workflow's
# `<engine-dir>/…` reference would resolve to a path with no engines in it —
# silently, since nothing validates the value. Falls back to `scripts` only when
# no engine is found anywhere.
detect_engines_dir() {
  # The names probed for are derived from kit-manifest.json ("role": "engine") —
  # the generated projection of KIT_OWNED, which kit_doctor's engines probe
  # derives from since #59, and the one form of that list sh can read.
  # Restating them here as literals was issue #67: a sized-down install holding
  # only kit_doctor.py and lib/kitconfig.py matched none of the three named
  # files, so this function stamped `engines: scripts` for a tree whose engines
  # live in scripts/devkit. The manifest ships next to init.sh, so it is present
  # at install time; the old triple remains only as the fallback for a copy that
  # lost it. Manifest paths are under the kit's own `scripts/` layout and are
  # probed relative to each candidate — the same prefix swap kit_doctor._remap
  # does.
  #
  # lib/ entries are excluded from DETECTION on purpose: their basenames are
  # generic (repo_root.sh, kitconfig.py), so an adopter's own scripts/lib/ file
  # would make the earlier candidate shadow a kit vendored at scripts/devkit —
  # the review panel on #87 demonstrated exactly that. A top-level engine name
  # is distinctive. The trade accepted here: an install shipping ONLY lib/
  # helpers would fall back to `scripts` undetected — lib/ files are
  # import-only helpers of the top-level engines, and a silent wrong match on
  # an adopter's own file is the worse failure than a conservative default.
  # (kit_doctor keeps lib/ names in ITS probe: it checks a directory the
  # adopter already configured, not a guess.)
  probes=""
  if [ -f kit-manifest.json ]; then
    probes="$(awk -F'"' '
      /^    "/ { key = $2 }
      /^      "role": "engine"/ {
        if (index(key, "scripts/") == 1 && index(key, "scripts/lib/") != 1)
          print substr(key, 9)
      }
    ' kit-manifest.json 2>/dev/null || true)"
    if [ -z "$probes" ]; then
      echo "note: kit-manifest.json is present but no engine entries could be read from it —" >&2
      echo "      falling back to the built-in engine probe list for paths.engines detection." >&2
    fi
  fi
  [ -n "$probes" ] || probes="check_doc_budget.py
pr_watch.py
dev_session.sh"
  # set -f while $probes is word-split unquoted: a glob character in a
  # manifest path must stay literal, never pathname-expand (CodeRabbit on
  # #87). Restored on every exit path — hence the break-out variable rather
  # than returning from inside the loop.
  found=""
  set -f
  for candidate in scripts scripts/devkit scripts/kit scripts/agentic-dev-kit tools/devkit bin/devkit; do
    for probe in $probes; do
      if [ -f "$candidate/$probe" ]; then
        found="$candidate"
        break 2
      fi
    done
  done
  set +f
  printf '%s\n' "${found:-scripts}"
}

# The migrations below are deliberately line-oriented so init.sh keeps its stated
# shell-only dependency contract. Validate the shapes they own before either one
# writes: YAML has equivalent tagged, quoted, explicit, and anchored mapping forms
# that these helpers must refuse rather than mistake for a missing section.
preflight_migration_config() {
  if awk '
    BEGIN {
      owned["kit"] = owned["project"] = owned["paths"] = owned["runtime"] = 1
      owned["parallel"] = 1
      owned["vcs"] = owned["triage"] = owned["systemize"] = owned["tracker"] = owned["review"] = 1
      owned["notify"] = owned["models"] = 1
    }
    /^[[:space:]]*($|#)/ { next }
    /^[^[:space:]]/ {
      if ($0 !~ /^[A-Za-z_][A-Za-z0-9_.-]*:/) { unsafe = 1; next }
      key = $0
      sub(/:.*/, "", key)
      if (seen[key]++) unsafe = 1
      if (owned[key] && $0 !~ ("^" key ":[[:space:]]*$")) unsafe = 1
    }
    END { exit(unsafe ? 0 : 1) }
  ' "$CONFIG_FILE"; then
    echo "error: config/dev-model.yaml has a top-level key init.sh cannot migrate safely." >&2
    echo "  Use unique bare mapping keys with no tag, quote, anchor, or explicit-key" >&2
    echo "  marker; sections read or written by init.sh must use a bare 'section:' line." >&2
    echo "  No migration was applied." >&2
    exit 1
  fi

  if awk '
    function valid_login_flow(line,   body, n, i, item, first, last, value, lower, sq) {
      body = line
      sub(/^  operator_logins:[[:space:]]*\[/, "", body)
      sub(/\]([[:space:]]*|[[:space:]]+#.*)$/, "", body)
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", body)
      if (body == "") return 1
      n = split(body, items, ",")
      sq = sprintf("%c", 39)
      for (i = 1; i <= n; i++) {
        item = items[i]
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", item)
        if (item == "") return 0
        first = substr(item, 1, 1)
        last = substr(item, length(item), 1)
        if ((first == "\"" && last == "\"") || (first == sq && last == sq)) {
          value = substr(item, 2, length(item) - 2)
          if (value == "" || value ~ /[[:space:]\\"#,\[\]]/ || index(value, sq)) return 0
          continue
        }
        if (item !~ /^[A-Za-z_][A-Za-z0-9_.-]*$/) return 0
        lower = tolower(item)
        if (lower ~ /^(true|false|null|yes|no|on|off|[-+]?\.(inf|nan))$/) return 0
      }
      return 1
    }
    /^systemize:[[:space:]]*$/ { in_systemize = 1; next }
    in_systemize && /^[^[:space:]]/ { in_systemize = 0 }
    in_systemize && /^[[:space:]]+[^[:space:]#]/ {
      if ($0 !~ /^  [A-Za-z_][A-Za-z0-9_]*:([[:space:]]|$)/) unsafe = 1
      key = $0
      sub(/^  /, "", key)
      sub(/:.*/, "", key)
      if (seen_child[key]++) unsafe = 1
      if ($0 ~ /^  operator_logins:/ &&
          ($0 !~ /^  operator_logins:[[:space:]]*\[[^]]*\]([[:space:]]*|[[:space:]]+#.*)$/ ||
           !valid_login_flow($0))) {
        unsafe = 1
      }
    }
    END { exit(unsafe ? 0 : 1) }
  ' "$CONFIG_FILE"; then
    echo "error: the systemize section contains a key or operator_logins value init.sh cannot rewrite safely." >&2
    echo "  Indent bare scalar keys with two spaces and use simple login strings:" >&2
    echo '    operator_logins: [first-login, second-login]' >&2
    echo "  No migration was applied." >&2
    exit 1
  fi

  if awk '
    /^triage:[[:space:]]*$/ { in_triage = 1; next }
    in_triage && /^[^[:space:]]/ { in_triage = 0 }
    in_triage && /^[[:space:]]*($|#)/ { next }
    in_triage {
      if ($0 ~ /\t/ || $0 !~ /^ +[A-Za-z_][A-Za-z0-9_]*:([[:space:]]|$)/) {
        unsafe = 1
        next
      }
      match($0, /^ */)
      if (!child_indent) child_indent = RLENGTH
      if (RLENGTH < 2) unsafe = 1
      if (RLENGTH != child_indent) unsafe = 1
      key = $0
      sub(/^ +/, "", key)
      sub(/:.*/, "", key)
      if (seen_child[key]++) unsafe = 1
    }
    END { exit(unsafe ? 0 : 1) }
  ' "$CONFIG_FILE"; then
    echo "error: the triage section contains a key init.sh cannot migrate safely." >&2
    echo "  Use unique bare scalar keys at one consistent indentation; do not use" >&2
    echo "  quoted, tagged, anchored, explicit, duplicated, or nested key forms." >&2
    echo "  No migration was applied." >&2
    exit 1
  fi

  # Every field get_field/set_field can reach lives beneath an init-owned
  # mapping. Refuse ambiguous child keys before migration writes: the helpers
  # read the first match, while YAML consumers may resolve a later duplicate.
  # Multi-line flow collections are also outside this line parser's grammar.
  # Their continuation indentation is not structural YAML indentation, so a
  # nested flow key can otherwise look exactly like a sibling field here.
  if awk '
    function flow_text(text,   value) {
      value = text
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", value)
      if (value ~ /^-[[:space:]]+/) sub(/^-[[:space:]]+/, "", value)
      while (value ~ /^[!&][^[:space:]]+[[:space:]]+/) {
        sub(/^[!&][^[:space:]]+[[:space:]]+/, "", value)
      }
      return value
    }
    function starts_flow(text,   value, first) {
      value = flow_text(text)
      first = substr(value, 1, 1)
      return first == "[" || first == "{"
    }
    function starts_quoted(text,   value, first, sqc) {
      value = flow_text(text)
      first = substr(value, 1, 1)
      sqc = sprintf("%c", 39)
      return first == "\"" || first == sqc
    }
    function has_unsupported_line_owned_syntax(text,   value, first) {
      value = text
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", value)
      first = substr(value, 1, 1)
      return first == "!" || first == "&" || first == "*" ||
             first == "|" || first == ">"
    }
    function is_semantically_empty(text,   value) {
      value = text
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", value)
      return value == "" || substr(value, 1, 1) == "#"
    }
    function valid_triage_string(text,   value, lower, sqc) {
      value = text
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", value)
      if (starts_quoted(value)) {
        sqc = sprintf("%c", 39)
        if ((substr(flow_text(value), 1, 1) == "\"" && value ~ /\\/) ||
            !complete_quoted(value) ||
            value ~ /^""([[:space:]]+#.*)?$/ ||
            value ~ "^" sqc sqc "([[:space:]]+#.*)?$") return 0
        return 1
      }
      sub(/[[:space:]]+#.*/, "", value)
      gsub(/[[:space:]]+$/, "", value)
      if (value !~ /^[A-Za-z_.\/][-A-Za-z0-9_.\/{}+]*$/) return 0
      lower = tolower(value)
      if (lower ~ /^(true|false|null|yes|no|on|off|~|[-+]?[0-9]+([.][0-9]+)?|[-+]?[.](inf|nan))$/) return 0
      return 1
    }
    function complete_quoted(text,   value, n, i, c, nextc, quote, sqc, closed, spaced) {
      value = flow_text(text)
      if (!starts_quoted(value)) return 1
      n = length(value)
      sqc = sprintf("%c", 39)
      quote = substr(value, 1, 1)
      for (i = 2; i <= n; i++) {
        c = substr(value, i, 1)
        nextc = substr(value, i + 1, 1)
        if (quote == "\"" && c == "\\") { i++; continue }
        if (c == quote) {
          if (quote == sqc && nextc == sqc) { i++; continue }
          closed = 1
          i++
          break
        }
      }
      if (!closed) return 0
      for (; i <= n; i++) {
        c = substr(value, i, 1)
        if (c ~ /[[:space:]]/) { spaced = 1; continue }
        if (c == "#" && spaced) return 1
        return 0
      }
      return 1
    }
    function complete_flow(text,   value, n, i, c, nextc, prev, quote, sqc, square, curly, closed) {
      value = flow_text(text)
      if (!starts_flow(value)) return 1
      n = length(value)
      sqc = sprintf("%c", 39)
      prev = " "
      for (i = 1; i <= n; i++) {
        c = substr(value, i, 1)
        nextc = substr(value, i + 1, 1)
        if (quote != "") {
          if (quote == "\"" && c == "\\") { i++; continue }
          if (c == quote) {
            if (quote == sqc && nextc == sqc) { i++; continue }
            quote = ""
          }
          continue
        }
        if (c == "\"" || c == sqc) { quote = c; continue }
        if (c == "#" && prev ~ /[[:space:]]/) break
        if (closed) {
          if (c !~ /[[:space:]]/) return 0
          prev = c
          continue
        }
        if (c == "[") square++
        else if (c == "]") square--
        else if (c == "{") curly++
        else if (c == "}") curly--
        if (square < 0 || curly < 0) return 0
        if (square == 0 && curly == 0) closed = 1
        prev = c
      }
      return closed && quote == ""
    }
    BEGIN {
      owned["kit"] = owned["project"] = owned["paths"] = owned["runtime"] = 1
      owned["parallel"] = 1
      owned["vcs"] = owned["triage"] = owned["systemize"] = owned["tracker"] = owned["review"] = 1
      owned["notify"] = owned["models"] = 1
      line_owned["project", "name"] = 1
      line_owned["runtime", "default"] = 1
      line_owned["systemize", "operator_logins"] = 1
      line_owned["tracker", "backend"] = 1
      line_owned["tracker", "project_name"] = 1
      line_owned["tracker", "url"] = 1
      line_owned["vcs", "protected_branch"] = 1
      line_owned["notify", "user_key"] = 1
      line_owned["review", "bots"] = 1
      line_owned["review", "fallback_command"] = 1
      line_owned["paths", "engines"] = 1
      line_owned["paths", "handoff"] = 1
      line_owned["paths", "handoff_history"] = 1
      line_owned["paths", "friction_log"] = 1
      line_owned["paths", "friction_log_archive"] = 1
      line_owned["models", "cheap"] = 1
      line_owned["models", "default"] = 1
      line_owned["models", "expensive"] = 1
      sequence_owned["systemize", "operator_logins"] = 1
      sequence_owned["review", "bots"] = 1
      linear_owned["team_id"] = linear_owned["project_id"] = 1
      triage_string["analysis_tier"] = triage_string["state_path"] = 1
      triage_string["gate_path"] = triage_string["recovery_bundle_pattern"] = 1
      triage_string["frozen_inbox_pattern"] = triage_string["report_root"] = 1
      triage_string["report_pattern"] = triage_string["draft_engine"] = 1
      triage_string["finalize_engine"] = triage_string["commit_subject"] = 1
      triage_bool["pr_draft"] = 1
    }
    /^[[:space:]]*($|#)/ { next }
    /^[^[:space:]]/ {
      cursec = $0
      sub(/:.*/, "", cursec)
      cursub = ""
      body_seen = 0
      allow_indentless_sequence = 0
      empty_line_owned = 0
      empty_linear_owned = 0
      linear_seen = 0
      next
    }
    !owned[cursec] { next }
    # triage has its own preceding flat-map validator and indent-preserving
    # writer. It is not read or rewritten by the exact-indent prompt helpers,
    # but it shares the same no-multiline-flow/quoted-scalar grammar.
    cursec == "triage" {
      match($0, /^ */)
      content = substr($0, RLENGTH + 1)
      value = content
      if (value ~ /^[A-Za-z_][A-Za-z0-9_.-]*:([[:space:]]|$)/) {
        key = value
        sub(/:.*/, "", key)
        sub(/^[A-Za-z_][A-Za-z0-9_.-]*:/, "", value)
      }
      if ((!triage_string[key] && !triage_bool[key]) ||
          has_unsupported_line_owned_syntax(value) || starts_flow(value) ||
          (triage_string[key] && !valid_triage_string(value)) ||
          (triage_bool[key] && flow_text(value) !~ /^(true|false)([[:space:]]+#.*)?$/)) unsafe = 1
      next
    }
    {
      match($0, /^ */)
      indent = RLENGTH
      content = substr($0, indent + 1)

      # The prompt reader/writer owns exact two-space sibling keys. Requiring
      # that same grammar here keeps YAML structure and migration scope aligned;
      # a deeper first item can otherwise turn the section into a sequence while
      # remaining invisible to get_field/set_field.
      if (!body_seen) {
        if (indent != 2 ||
            content !~ /^[A-Za-z_][A-Za-z0-9_.-]*:([[:space:]]|$)/) {
          unsafe = 1
          next
        }
        body_seen = 1
      }

      if (indent == 2) {
        if (content !~ /^[A-Za-z_][A-Za-z0-9_.-]*:([[:space:]]|$)/) {
          # YAML permits an indentless block sequence only after an empty-valued
          # sibling key introduced it. Every other exact-sibling continuation is
          # outside the line migrator grammar.
          if (content ~ /^-/ && allow_indentless_sequence) {
            if ((starts_flow(content) && !complete_flow(content)) ||
                (starts_quoted(content) && !complete_quoted(content))) unsafe = 1
            next
          }
          unsafe = 1
          next
        }
        empty_line_owned = 0
        key = content
        sub(/:.*/, "", key)
        if (seen_child[cursec, key]++) unsafe = 1
        value = content
        sub(/^[A-Za-z_][A-Za-z0-9_.-]*:/, "", value)
        if (line_owned[cursec, key] &&
            has_unsupported_line_owned_syntax(value)) unsafe = 1
        if (line_owned[cursec, key]) {
          if (sequence_owned[cursec, key]) {
            if (!is_semantically_empty(value) &&
                (!starts_flow(value) || substr(flow_text(value), 1, 1) != "[")) unsafe = 1
          } else if (starts_flow(value)) {
            unsafe = 1
          }
        }
        if (starts_flow(value) && !complete_flow(value)) unsafe = 1
        if (starts_quoted(value) && !complete_quoted(value)) unsafe = 1
        cursub = ""
        linear_seen = 0
        allow_indentless_sequence = 0
        if (is_semantically_empty(value)) {
          if (line_owned[cursec, key]) {
            empty_line_owned = 1
          } else {
            cursub = key
            allow_indentless_sequence = 1
          }
        }
        if (cursec == "tracker" && key == "linear" && cursub != "linear") unsafe = 1
        if (cursec == "tracker" && key == "linear") allow_indentless_sequence = 0
        next
      }

      # A line-owned value is a scalar or same-line collection. Any child node
      # would be invisible to get_field and left behind by set_field.
      if (empty_line_owned) unsafe = 1
      if (cursec == "tracker" && cursub == "linear" &&
          empty_linear_owned && indent != 4) unsafe = 1

      # A flow value placed on a continuation line is structurally valid YAML
      # but invisible to the prompt helpers, and a multi-line flow begun under
      # any nested key can later present a nested key at sibling indentation.
      if (content ~ /^-[[:space:]]+/) {
        if ((starts_flow(content) && !complete_flow(content)) ||
            (starts_quoted(content) && !complete_quoted(content))) unsafe = 1
      } else if (starts_flow(content) || starts_quoted(content)) unsafe = 1
      nested_value = content
      if (nested_value ~ /^-?[[:space:]]*[A-Za-z_][A-Za-z0-9_.-]*:/) {
        sub(/^-?[[:space:]]*[A-Za-z_][A-Za-z0-9_.-]*:/, "", nested_value)
        if (starts_flow(nested_value) && !complete_flow(nested_value)) unsafe = 1
        if (starts_quoted(nested_value) && !complete_quoted(nested_value)) unsafe = 1
      }

      if (cursec == "tracker" && cursub == "linear") {
        if (!linear_seen &&
            (indent != 4 ||
             content !~ /^[A-Za-z_][A-Za-z0-9_.-]*:([[:space:]]|$)/)) {
          unsafe = 1
          next
        }
        if (indent == 4) {
          if (content !~ /^[A-Za-z_][A-Za-z0-9_.-]*:([[:space:]]|$)/) {
            unsafe = 1
            next
          }
          key = content
          sub(/:.*/, "", key)
          empty_linear_owned = 0
          if (seen_linear[key]++) unsafe = 1
          value = content
          sub(/^[A-Za-z_][A-Za-z0-9_.-]*:/, "", value)
          if (linear_owned[key] &&
              has_unsupported_line_owned_syntax(value)) unsafe = 1
          if (linear_owned[key] && starts_flow(value)) unsafe = 1
          if (starts_flow(value) && !complete_flow(value)) unsafe = 1
          if (starts_quoted(value) && !complete_quoted(value)) unsafe = 1
          if (linear_owned[key] && is_semantically_empty(value)) {
            empty_linear_owned = 1
          }
          linear_seen = 1
        }
      }
    }
    END { exit(unsafe ? 0 : 1) }
  ' "$CONFIG_FILE"; then
    echo "error: an init-owned config section contains an ambiguous child key." >&2
    echo "  Use unique bare mapping keys at the shipped indentation and keep" >&2
    echo "  prompted values on their key line without tags, anchors, aliases, or block scalars;" >&2
    echo "  review.bots and systemize.operator_logins require complete same-line flow sequences;" >&2
    echo "  every other prompted field requires a same-line scalar, and flow mappings are unsupported;" >&2
    echo "  quoted scalars must also finish on their key line;" >&2
    echo "  tracker.linear must be a plain nested map." >&2
    echo "  No migration was applied." >&2
    exit 1
  fi
}

# Guards are SECTION-scoped, not whole-file `grep '^  key:'`. That form is a bug
# in two directions at once: it misses the key when the adopter's section uses a
# different indent (so the migration re-runs forever, appending a duplicate each
# time), and it is satisfied by a same-named key under an unrelated section (so
# the migration never runs and says nothing). Both were shipped here.
migrate_runtime_schema() {
  if [ -z "$(section_lines paths: "$CONFIG_FILE" | grep -E '^[[:space:]]+engines:')" ]; then
    detected_engines="$(detect_engines_dir)"
    append_to_section "paths:" "  # Directory containing the deterministic kit engines.
  engines: $detected_engines"
    echo "added paths.engines: $detected_engines to config/dev-model.yaml"
  fi

  if ! grep -q '^runtime:' "$CONFIG_FILE"; then
    insert_before_section "doc_budgets:" 'runtime:
  # Each mapping keyed by a registered launcher runtime declares its status
  # immediately above each runtime entry: `# runtime-status: mechanical` or
  # `# runtime-status: advisory`. The config-surface test discovers these maps,
  # including newly added ones; it checks declarations, not their truth.
  default: claude
  launchers:
    # dev_session.sh records this value and prints a copy-paste command;
    # launching it is the operator action, not an engine-applied control.
    # runtime-status: advisory
    claude: claude
    # runtime-status: advisory
    codex: codex
'
    echo "added runtime mappings to config/dev-model.yaml"
  fi

  if [ -z "$(section_lines review: "$CONFIG_FILE" | grep -E '^[[:space:]]+fallback_commands:')" ]; then
    old_fallback=$(get_field "review:" "" "^  fallback_command:")
    [ -n "$old_fallback" ] || old_fallback="/code-review"
    append_to_section "review:" "  fallback_commands:
    # pr_followup_hook.py renders a reminder; the agent must run the command.
    # runtime-status: advisory
    claude: $old_fallback
    # runtime-status: advisory
    codex: \"/review\""
    echo "added runtime review fallbacks to config/dev-model.yaml"
  fi

  if [ -z "$(section_lines models: "$CONFIG_FILE" | grep -E '^[[:space:]]+tiers:')" ]; then
    old_cheap=$(get_field "models:" "" "^  cheap:")
    old_default=$(get_field "models:" "" "^  default:")
    old_expensive=$(get_field "models:" "" "^  expensive:")
    [ -n "$old_cheap" ] || old_cheap="haiku"
    [ -n "$old_default" ] || old_default="sonnet"
    # `fable` and `xhigh`: the top of what each client exposed when calibrated
    # (Claude Code 2.1.247, codex-cli 0.149.1, 2026-08-27 — the reference config's
    # `models` comment carries the record). An adopter whose account lacks
    # `fable` sets `opus`; the migration never rewrites an existing value.
    [ -n "$old_expensive" ] || old_expensive="fable"
    # The STATUS line below is EMITTED into the adopter's config, unlike the
    # shell comment above it. #255 asks a compute-selecting key to declare
    # mechanical-vs-advisory per runtime at the config surface, and for a
    # migrating adopter this migration IS that surface. Single-quoted so the
    # backticks stay literal; the three carried values are the only
    # interpolation.
    append_to_section "models:" '  tiers:
    cheap: mechanical
    default: standard
    expensive: judgment
  # STATUS, per runtime: ADVISORY on both, with one mechanical route: the
  # headless lane wrapper launch_lane.py applies it when started with --tier.
  # Otherwise a workflow tier reaches a session only when the cockpit or the
  # operator applies it by hand: the delegation tool `model` parameter,
  # `claude -p --model/--effort`, `codex -m`, `-c model_reasoning_effort=`.
  # The values name controls each client accepted when the tiers were
  # calibrated (Claude Code 2.1.247, codex-cli 0.149.1, probed live 2026-08-27).
  runtime_mappings:
    # runtime-status: advisory
    claude:
      cheap: '"$old_cheap"'
      default: '"$old_default"'
      expensive: '"$old_expensive"'
    # runtime-status: advisory
    codex:
      cheap: low
      default: medium
      expensive: xhigh'
    echo "added runtime model mappings to config/dev-model.yaml"
  fi
}

migrate_parallel_schema() {
  if ! grep -q '^parallel:' "$CONFIG_FILE"; then
    insert_before_section "doc_budgets:" 'parallel:
  codex_headless_command: [codex, exec]
  codex_worktree_transport: cd-flag
  codex_prompt_transport: stdin-dash
  codex_final_text_transport: last-message-file
  claude_headless_command: [claude, -p]
  claude_worktree_transport: process-cwd
  claude_prompt_transport: stdin
  claude_final_text_transport: json-stdout
  codex_approval_policy: read-only
  claude_approval_policy: dont-ask
  claude_settings_profile: config/claude-lane-settings.json
  descriptor_ttl_seconds: 900
  observation_timeout_seconds: 30
  termination_grace_seconds: 5
  max_resumes: 1
'
    echo "added parallel launcher config to config/dev-model.yaml"
  fi
  ensure_parallel_key codex_headless_command '  codex_headless_command: [codex, exec]'
  ensure_parallel_key codex_worktree_transport '  codex_worktree_transport: cd-flag'
  ensure_parallel_key codex_prompt_transport '  codex_prompt_transport: stdin-dash'
  ensure_parallel_key codex_final_text_transport '  codex_final_text_transport: last-message-file'
  ensure_parallel_key claude_headless_command '  claude_headless_command: [claude, -p]'
  ensure_parallel_key claude_worktree_transport '  claude_worktree_transport: process-cwd'
  ensure_parallel_key claude_prompt_transport '  claude_prompt_transport: stdin'
  ensure_parallel_key claude_final_text_transport '  claude_final_text_transport: json-stdout'
  ensure_parallel_key codex_approval_policy '  codex_approval_policy: read-only'
  ensure_parallel_key claude_approval_policy '  claude_approval_policy: dont-ask'
  ensure_parallel_key claude_settings_profile '  claude_settings_profile: config/claude-lane-settings.json'
  ensure_parallel_key descriptor_ttl_seconds '  descriptor_ttl_seconds: 900'
  ensure_parallel_key observation_timeout_seconds '  observation_timeout_seconds: 30'
  ensure_parallel_key termination_grace_seconds '  termination_grace_seconds: 5'
  ensure_parallel_key max_resumes '  max_resumes: 1'
  ensure_parallel_key isolated_image_url '  isolated_image_url: ""'
  ensure_parallel_key isolated_image_sha512 '  isolated_image_sha512: ""'
}

# The Claude lane settings profile — the ONE settings source an unattended Claude
# lane loads (scripts/launch_lane.py passes it with `--settings` beside
# `--setting-sources ""`). Adopter-owned policy like config/dev-model.yaml: seeded
# only when absent, never rewritten, and deliberately outside the kit manifest so
# an upgrade cannot replace an adopter's lane allow-list. The shipped allow-list is
# the minimum a writing lane needs to edit inside its worktree (`Edit(**)` — the
# one rule that governs every file-editing tool at Claude Code 2.1.247, resolved
# relative to the worktree root and never outside it; a `Write(...)` entry is
# inert there, and a bare `Edit` edits anywhere), commit, push with the form the
# lane contract names (`git push -u origin <branch>`), open and ready a PR, and
# poll it. `git remote` is granted as `get-url` only: a broad `git remote:*` let a
# lane retarget `origin` and push elsewhere through the already-granted push form
# (panel round 11, live), and `git remote -v:*` admitted `git remote -v set-url`
# the same way, `-v` being a modifier (round 12, live); `get-url` is the
# subcommand token itself and git accepts nothing after it but its own
# `--push`/`--all` flags and a remote name.
# The PreToolUse hook grants the standalone push for the issued branch. There is
# no push prefix grant to fall back on if the hook or its launch binding is absent.
# `#606` (2026-08-28, Claude Code 2.1.250) added the last three entries, each on a
# measurement rather than on a reading of this list. `make test` is the AGENTS.md
# verification command and was refused under the list as it stood, so a lane's
# first verification was always CI. Be precise about what the entry bounds: it
# admits a command whose text BEGINS with `make test`, which is not the same as
# "the test target". Standalone `make mutation-test` is refused, but
# `make test mutation-test` runs BOTH goals — measured, after a panel lens
# falsified the "bounded to the one target" claim this comment first carried.
# What it does bound is a `make` invocation that does not start with `test`.
# `kit_doctor.py` gets both engine spellings because `paths.engines` is the adopter's — without it a lane
# that edits any kit-owned file cannot refresh the manifest, so its PR is
# deterministically red and the cockpit must finish the work. It is granted bare
# rather than scoped to `--generate-manifest` so that reading the doctor's report
# before regenerating does not hit a denial, which under `dont-ask` ends the whole
# run rather than costing a round trip.
# What this list does NOT do, measured rather than reasoned (`#631`): it does not
# bound a lane's processes. `Edit(**)` bounds file EDITS to the worktree, so a
# `Bash(<interpreter> <worktree-path>)` entry names a file the lane may rewrite
# and then run — done live under these exact bytes, writing outside the worktree
# with an empty `permission_denials`. No spelling closes that while the lane can
# write the file the prefix names. This list scopes a lane's TASK — it is
# fail-closed for a lane that wanders off-task — and is not a containment
# boundary. Keep that in mind before adding an entry that names a worktree path.
# What a matched prefix does NOT do is swallow the rest of a compound command: a
# `;`-chained segment is permission-checked on its own, so `make test; curl …`
# and `git status; curl …` are both refused while `make test; echo …` runs
# (`echo` being accepted on its own). A lens read the second as the first and
# reported arbitrary chained execution; the refusals above are what separates
# them, and neither reading survives without running the denied-segment case.
seed_claude_lane_profile() {
  _profile="$(sed -n 's/^  claude_settings_profile:[[:space:]]*//p' "$CONFIG_FILE" | head -n 1)"
  _profile="${_profile%%#*}"
  _profile="$(printf '%s' "$_profile" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"//' -e 's/"$//')"
  [ -n "$_profile" ] || _profile="config/claude-lane-settings.json"
  if [ -e "$_profile" ] || [ -L "$_profile" ]; then
    return 0
  fi
  mkdir -p "$(dirname "$_profile")"
  cat > "$_profile" <<'PROFILE'
{
  "permissions": {
    "allow": [
      "Edit(**)",
      "Bash(git status:*)",
      "Bash(git diff:*)",
      "Bash(git log:*)",
      "Bash(git show:*)",
      "Bash(git branch:*)",
      "Bash(git rev-parse:*)",
      "Bash(git remote get-url:*)",
      "Bash(git fetch:*)",
      "Bash(git add:*)",
      "Bash(git restore:*)",
      "Bash(uv run scripts/kit_doctor.py:*)",
      "Bash(uv run scripts/devkit/kit_doctor.py:*)",
      "Bash(make test:*)"
    ],
    "deny": [
      "Bash(gh pr merge:*)",
      "Bash(git push --force:*)",
      "Bash(git push -f:*)",
      "Bash(git push --force-with-lease:*)",
      "Bash(gh:*)",
      "Bash(git commit:*)",
      "Bash(uv run scripts/pr_watch.py:*)",
      "Bash(uv run scripts/devkit/pr_watch.py:*)"
    ]
  },
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "python3 -I \"${ADK_LANE_PUSH_HOOK:?missing lane launcher}\""
          },
          {
            "type": "command",
            "command": "python3 -I \"${ADK_LANE_PR_HOOK:?missing lane launcher}\""
          }
        ]
      }
    ]
  }
}
PROFILE
  echo "seeded $_profile"
}

# The Claude Code agent definition per shipped lens. This is the mechanical
# carrier for `review.fallback_panel.lens_compute.claude`: the runtime applies a
# definition'"'"'s frontmatter `model` and `effort` when the cockpit launches the
# agent named after the lens, and the delegation tool itself has no effort
# parameter (observed at Claude Code 2.1.247, 2026-08-27). Seeded only when
# absent, adopter-owned afterwards, like the lane profile above. The bytes
# below are what `scripts/panel_prompt.py --lens <name> --agent-definition`
# renders for the reference config, and a kit test holds the two together; an
# adopter who changes the roster or `lens_compute.claude` regenerates the files
# with that command. Claude Code lists `.claude/agents/` at session start and
# only from a trusted project (`--setting-sources ""` skips it); a definition
# written mid-session was not launchable in the turn it was written and showed
# up in the roster later, so count on a freshly seeded one from the next session.
# A definition is seeded only for a lens the config's roster names: the file is
# meaningless for a lens the adopter renamed or dropped, and a stray one would
# be an agent nothing launches carrying compute nothing configured.
lens_in_roster() {
  section_lines review: "$CONFIG_FILE" | grep -qE "^[[:space:]]+- name:[[:space:]]*\"?$1\"?[[:space:]]*(#.*)?$"
}

seed_claude_lens_agents() {
  # The regenerating command names the adopter's engine directory, read the same
  # way the migration reads it, so a `scripts/devkit/` install is not seeded a
  # definition pointing at a path it does not have. `@@ENGINES@@` is the one
  # token substituted into the otherwise literal heredocs below.
  _engines="$(get_field "paths:" "" "^  engines:")"
  [ -n "$_engines" ] || _engines="scripts"
  # A backslash or a double quote in the path is a YAML escape inside the
  # heredoc's quoted `description:` line, where the generator JSON-escapes the
  # value and a sed substitution cannot; the seed would then differ from the
  # generator's bytes, which is the one thing it must never do. Decline, name
  # the generator, and let the adopter render the files from config.
  case "$_engines" in
    *\\*|*\"*)
      echo "note: paths.engines ($_engines) holds a backslash or a quote — not seeding .claude/agents/; render each lens with: $_engines/panel_prompt.py --lens <name> --agent-definition" >&2
      return 0
      ;;
  esac
  # Escaped for sed's replacement position: `&` there means "the match", `\`
  # starts an escape, and `|` is the delimiter chosen below — an unescaped value
  # leaked the placeholder into the file at exit 0 (`&`) or aborted the
  # installer mid-migration (`|`). The generator interpolates the same value
  # directly, so this is what keeps the two byte-identical for any path.
  _engines_sed="$(printf '%s' "$_engines" | sed 's/[\\&|]/\\&/g')"
  if lens_in_roster adversarial && [ ! -e ".claude/agents/adversarial.md" ] && [ ! -L ".claude/agents/adversarial.md" ]; then
    mkdir -p .claude/agents
    sed "s|@@ENGINES@@|$_engines_sed|g" > .claude/agents/adversarial.md <<'LENS'
---
name: adversarial
description: "Fallback review panel lens adversarial: assume the change is wrong and try to prove it — bypasses, fail-open paths, wedges, and whether the new guard actually guards. Launch it only with a prompt assembled by @@ENGINES@@/panel_prompt.py; it is not a general-purpose agent."
tools: Bash
model: "sonnet"
effort: high
---

Generated from `config/dev-model.yaml` (`review.fallback_panel.lenses` and
`review.fallback_panel.lens_compute.claude`) by
`@@ENGINES@@/panel_prompt.py --lens adversarial --agent-definition`. Regenerate it after
changing either key; do not edit it by hand.

The frontmatter is what makes the configured compute mechanical: Claude Code
applies its `model` and `effort` when the cockpit launches the agent named
`adversarial`. It lists this file at session start; a file written mid-session was
not launchable in the turn it was written and appeared in the roster later, so
count on it from the next session and treat an earlier listing as a bonus.

You are the **adversarial** lens of the fallback review panel
(`docs/agentic-dev-kit/fallback-review-panel.md`). You did NOT write the change under
review. Your launch prompt carries the contract, the revision, the diff, and your
focus; follow it exactly, and report what you reviewed before any finding.
Use Bash only in the strict host sandbox or credential-free worker established by the cockpit,
or, when your launch prompt says you run on the operator subscription route, under that route's rules.
Otherwise, if the cockpit has not established that boundary, stop before the first command.
LENS
    echo "seeded .claude/agents/adversarial.md"
  fi
  if lens_in_roster correctness && [ ! -e ".claude/agents/correctness.md" ] && [ ! -L ".claude/agents/correctness.md" ]; then
    mkdir -p .claude/agents
    sed "s|@@ENGINES@@|$_engines_sed|g" > .claude/agents/correctness.md <<'LENS'
---
name: correctness
description: "Fallback review panel lens correctness: assume it works and ask what it says — stale comments, claims that overstate what is verified, tests whose names promise more than their bodies check. Launch it only with a prompt assembled by @@ENGINES@@/panel_prompt.py; it is not a general-purpose agent."
tools: Bash
model: "sonnet"
effort: high
---

Generated from `config/dev-model.yaml` (`review.fallback_panel.lenses` and
`review.fallback_panel.lens_compute.claude`) by
`@@ENGINES@@/panel_prompt.py --lens correctness --agent-definition`. Regenerate it after
changing either key; do not edit it by hand.

The frontmatter is what makes the configured compute mechanical: Claude Code
applies its `model` and `effort` when the cockpit launches the agent named
`correctness`. It lists this file at session start; a file written mid-session was
not launchable in the turn it was written and appeared in the roster later, so
count on it from the next session and treat an earlier listing as a bonus.

You are the **correctness** lens of the fallback review panel
(`docs/agentic-dev-kit/fallback-review-panel.md`). You did NOT write the change under
review. Your launch prompt carries the contract, the revision, the diff, and your
focus; follow it exactly, and report what you reviewed before any finding.
Use Bash only in the strict host sandbox or credential-free worker established by the cockpit,
or, when your launch prompt says you run on the operator subscription route, under that route's rules.
Otherwise, if the cockpit has not established that boundary, stop before the first command.
LENS
    echo "seeded .claude/agents/correctness.md"
  fi
}

# Schema additions introduced after the v2 template release. Same idempotent
# shape as migrate_runtime_schema: only ever ADD a missing block, never guess
# over an existing value — re-running init.sh is the supported upgrade path, so
# a migration must be safe to apply to a config that already has it.
migrate_kit_schema() {
  if ! grep -q '^kit:' "$CONFIG_FILE"; then
    # Prepend, so the version stamp reads first. There is no earlier section to
    # anchor before, so insert_before_section targets the first one that exists.
    insert_before_section "project:" 'kit:
  # Which generation of the kit'"'"'s config schema this repo is on. `init.sh` stamps
  # it and migrates an older config forward in place, so re-running `./init.sh`
  # after pulling a kit update is the supported upgrade path.
  version: 2
'
    echo "stamped kit.version=2 in config/dev-model.yaml"
  fi

  if ! grep -q '^triage:' "$CONFIG_FILE"; then
    insert_before_section "systemize:" 'triage:
  # Shared triage-friction-log workflow settings. Runtime adapters translate
  # invocation and available mechanisms only; policy stays in the shared workflow.
  analysis_tier: default
  state_path: "state/triage/triage-pipeline-state_{mode}.json"
  gate_path: "state/triage/triage-pipeline-gate_{mode}.lock"
  recovery_bundle_pattern: "state/triage/recovery-bundle_{mode}_{gate_digest}.json"
  frozen_inbox_pattern: "state/triage/frozen-inbox_{mode}_{date}_{session}.json"
  report_root: reports
  report_pattern: "reports/triage_{mode}_{date}_{session}.md"
  # Optional deterministic integration, resolved beneath paths.engines.
  draft_engine: triage_friction_log.py
  finalize_engine: finalize_triage.py
  commit_subject: "docs(triage): graduate friction-log entries"
  pr_draft: false
'
    echo "added triage workflow config to config/dev-model.yaml"
  fi

  ensure_triage_key analysis_tier '  analysis_tier: default'
  ensure_triage_key state_path '  state_path: "state/triage/triage-pipeline-state_{mode}.json"'
  ensure_triage_key gate_path '  gate_path: "state/triage/triage-pipeline-gate_{mode}.lock"'
  ensure_triage_key recovery_bundle_pattern '  recovery_bundle_pattern: "state/triage/recovery-bundle_{mode}_{gate_digest}.json"'
  ensure_triage_key frozen_inbox_pattern '  frozen_inbox_pattern: "state/triage/frozen-inbox_{mode}_{date}_{session}.json"'
  ensure_triage_key report_root '  report_root: reports'
  ensure_triage_key report_pattern '  report_pattern: "reports/triage_{mode}_{date}_{session}.md"'
  ensure_triage_key draft_engine '  draft_engine: triage_friction_log.py'
  ensure_triage_key finalize_engine '  finalize_engine: finalize_triage.py'
  ensure_triage_key commit_subject '  commit_subject: "docs(triage): graduate friction-log entries"'
  ensure_triage_key pr_draft '  pr_draft: false'

  if ! grep -q '^systemize:' "$CONFIG_FILE"; then
    insert_before_section "tracker:" 'systemize:
  # Shared post-merge-systemize workflow settings. Runtime adapters translate
  # invocation and compute controls only; policy stays in the shared workflow.
  analysis_tier: expensive
  # Exact forge logins trusted as operator review-finding sources.
  operator_logins: []
  # Bound each forge and artifact Git read; a timeout stops without publishing.
  subprocess_timeout_seconds: 60
  # The reviewer tally in the digest flags a source whose findings are mostly refuted
  # (dispute-evidence) once it has this many in the window. A report line only.
  refuted_flag_min_findings: 5
  refuted_flag_percent: 50
  lookback_days: 7
  backfill_days: 28
  pattern_threshold: 2
  tracker_severity: high
  batch_size: 25
  single_pass_max_prs: 60
  max_findings_prs_per_run: 75
  # {window} is the selected lookback in days; {mode} is live or test.
  cache_pattern: "state/cache/merged-prs_{window}_{mode}_{date}.json"
  digest_cache_pattern: "state/cache/merged-prs-digest_{window}_{mode}_{date}.json"
  report_root: reports
  report_pattern: "reports/post-merge-systemize_{window}_{mode}_{date}.md"
  # Each standing rule beside what enforces it; the shared-rule route edits it.
  enforcement_table: docs/enforcement.md
  # Optional deterministic integration, resolved beneath paths.engines.
  fetch_engine: fetch_merged_prs.py
  digest_engine: digest_merged_prs.py
  heartbeat_engine: heartbeat_cli.py
  # Engine-backed mode only: the heartbeat job name and local state file.
  heartbeat_job: post-merge-systemize
  heartbeat_pattern: "state/automation-progress/post-merge-systemize_{window}_{mode}_{date}.json"
  commit_subject: "docs(systemize): promote recurring review patterns"
  pr_draft: false
'
    echo "added systemize workflow config to config/dev-model.yaml"
  fi

  ensure_review_key noise_markers '  # Read by pr_watch.py. These used to be literals inside the engine, which meant
  # adopting required EDITING the engine — and an edited engine can never be
  # replaced by a kit update (Principle #10).
  #
  # Matched against a comment body with NO author check, so an entry here also
  # discards a HUMAN comment quoting the text. Prefer a structural marker (an
  # HTML comment the bot emits) over bot prose. Kit issue #468 retired the
  # count-phrased entry that used to sit here: it had never matched anything.
  noise_markers:
    - "<!-- this is an auto-generated comment: summarize by coderabbit"
    - "<!-- this is an auto-generated comment: review in progress"
    - "<!-- walkthrough_start -->"
    - "<!-- linear-linkback -->"' || true

  ensure_review_key unavailable_markers '  unavailable_markers:
    - "bugbot needs on-demand usage enabled"
    - "review limit reached"
    - "rate limited by coderabbit"
    - "review rate limited"       # the status-check wording of "review limit reached"
    - "couldn'"'"'t start this review"
    - "review skipped"
    - "no review credits"' || true

  ensure_review_key fallback_panel '  # The independent pass: the review of every PR when no bot is configured, and
  # the stand-in when a configured bot cannot review. One isolated,
  # fresh-context reviewer PER LENS — `safety-critical-changes.md` rule 2 wants two
  # disjoint lenses, which a single command cannot be. `fallback_commands` elsewhere
  # in this section is the DEGRADED one-lens mode for a runtime that cannot isolate
  # a reviewer (a migration appends this block, so the two can land in either order).
  # Which lenses is yours; how to run one is kit doctrine, in
  # docs/agentic-dev-kit/fallback-review-panel.md.
  fallback_panel:
    receipt_source: "fallback:panel"
    # Compute for each panel lens, keyed by runtime. `model` and `effort` are
    # independent and BOTH OPTIONAL — set either, both, or neither; a runtime
    # exposing one control carries one key. Omit a runtime and its lenses inherit
    # the cockpit session'"'"'s compute, which is the behaviour before this key
    # existed. Read by scripts/hooks/pr_followup_hook.py and scripts/panel_prompt.py.
    #
    # HOW FAR EACH KEY REACHES is declared per runtime (Claude Code 2.1.247 and
    # codex-cli 0.149.1, probed live 2026-08-27): claude.model is MECHANICAL
    # through the delegation tool'"'"'s `model` parameter or the agent definition
    # `.claude/agents/<lens>.md`; claude.effort is MECHANICAL through that agent
    # definition only (the tool has no effort parameter — a lens launched as a
    # plain subagent inherits the cockpit'"'"'s effort); codex.effort is
    # MECHANICAL as `-c model_reasoning_effort=<level>` on the `codex exec` argv.
    # The `Run at:` line in a prompt enforces nothing. See
    # docs/agentic-dev-kit/fallback-review-panel.md.
    worker_launcher:
      # runtime-status: mechanical
      claude: ""
      # runtime-status: mechanical
      codex: ""
    # Logins whose own pull requests may run their lenses in the operator'"'"'s
    # session with no credential-free boundary (#1534). Empty is off.
    subscription_route:
      operator_logins: []
    lens_compute:
      # Mechanical through the agent definition; plain-subagent effort is
      # advisory, as the per-control carrier declaration above explains.
      # runtime-status: mechanical
      claude:
        model: sonnet
        effort: high
      # runtime-status: mechanical
      codex:
        model: gpt-6.1-sol
        effort: medium
    # Compute for the verifier (*Verifying findings* in
    # docs/agentic-dev-kit/fallback-review-panel.md), keyed by runtime as
    # lens_compute is, with the same optional `model` and `effort`. Omit a runtime
    # and its verifier runs at the cockpit'"'"'s choice. The verifier stays optional.
    # Set at the cheap tier from the reviewer eval'"'"'s first comparison (#1155,
    # #1156; review_eval.py at 89937c8 on 2026-10-22): at sonnet the verifier
    # changed no score, and at haiku it took out two hedged LOW findings and no
    # hit. That run used Claude verifiers only: the Codex value is the same tier by
    # analogy, unmeasured as a verifier. No agent definition carries it: on Claude Code the cockpit passes
    # `model` to the delegation tool and the effort is the cockpit'"'"'s, so
    # panel_prompt.py --verifier, which reads this, refuses a claude.effort; on
    # Codex both go on the `codex exec` argv.
    verifier_compute:
      # Mechanical through the delegation tool'"'"'s `model` parameter.
      # runtime-status: mechanical
      claude:
        model: haiku
      # runtime-status: mechanical
      codex:
        model: gpt-6.1-sol
        effort: low
    lenses:
      - name: adversarial
        focus: "assume the change is wrong and try to prove it — bypasses, fail-open paths, wedges, and whether the new guard actually guards"
      - name: correctness
        focus: "assume it works and ask what it says — stale comments, claims that overstate what is verified, tests whose names promise more than their bodies check"' || true

  ensure_review_key informational_checks '  informational_checks: [coderabbit]' || true

  ensure_review_key require_ci '  # False only for a repo with NO CI at all — otherwise pr-watch never converges.
  require_ci: true' || true

  ensure_review_key bot_pending_grace_minutes '  # How long a configured review bot'"'"'s own check may sit pending before the merge
  # gate stops waiting for it. Below this, a pending bot blocks `mergeable` (a
  # receipt recorded now would bind to a review that has not happened); above it,
  # the bot is treated as never going to report, so a dead bot cannot wedge the
  # gate. Never affects `converged`.
  bot_pending_grace_minutes: 15' || true

  # `review.bots` became load-bearing for the merge gate in the same change:
  # pr_watch reads it to decide which checks and comment authors belong to a
  # reviewer. The interactive prompt later only REWRITES an existing line, so a
  # `review:` section predating the key would silently fall through to the
  # engine default. Both are now empty: a third-party reviewer is optional, and
  # without one the fallback panel is the review. A repo whose `review:` section
  # predates the key and that DOES run a bot gets `[]` here and must name it, at
  # the prompt below or by hand — the changelog entry for this change says so.
  ensure_review_key bots '  bots: []' || true

  ensure_review_key bot_author_aliases '  # Exact GitHub logins trusted to speak for each configured reviewer.
  # Custom bots whose check name and author login differ belong here; never use
  # prefix matching for public comment authors.
  bot_author_aliases:
    coderabbit: [coderabbitai, "coderabbitai[bot]"]' || true

  # The status-check wording of the same rate-limit outage (issue #23).
  #
  # DETECT AND INSTRUCT — deliberately not an in-place edit. Three review rounds
  # produced three distinct ways for list surgery to corrupt an adopter's config:
  # inserting at the wrong indent orphaned every existing entry; a whole-file key
  # anchor wrote into a same-named list under another section; and inserting
  # before "the first line that is not an item" splices a multi-line item in
  # half, yielding YAML that PyYAML refuses to load — each while the
  # post-conditions passed and success was printed. The payoff was ONE string in
  # a list an adopter can add in five seconds. That trade is not worth defending
  # a fourth time, so this now reads the config and tells them what to add.
  markers=$(section_lines review: "$CONFIG_FILE" | awk '
    /^[[:space:]]+unavailable_markers:/ { in_list = 1; print; next }
    # Comments, blanks and continuation lines all stay inside the list — ending
    # it early truncates the view and reports a marker as missing when it is
    # simply further down.
    in_list == 1 && $0 !~ /^[[:space:]]*[a-zA-Z_]+:/ { print; next }
    in_list == 1 { exit }
  ')
  # Match the marker in the VALUES only. The kit's own shipped config carries a
  # trailing `# the status-check wording of …` comment on that very line, so a
  # raw-line grep would also be satisfied by an adopter who has the phrase in a
  # comment and not in the list. Quote-aware: a plain `s/#.*//` would also cut a
  # marker containing an issue number (`- "tracked in #23: review rate limited"`)
  # and then ask for a marker that is already there.
  marker_values=$(printf '%s\n' "$markers" | awk '{
    out = ""; qc = ""
    for (i = 1; i <= length($0); i++) {
      c = substr($0, i, 1)
      if (qc == "" && (c == "\"" || c == "'\''")) { qc = c }
      else if (qc != "" && c == qc) { qc = "" }
      else if (qc == "" && c == "#") { break }
      out = out c
    }
    print out
  }')
  if [ -n "$markers" ] && ! printf '%s\n' "$marker_values" | grep -qi 'review rate limited'; then
    # The instruction has to match the list style the adopter actually uses.
    # Telling someone with an inline list to add a `- ` item would have them
    # hang a block item off a flow scalar — this step is read-only, but it would
    # still be walking them into the same corruption the surgery used to cause.
    #
    # Presence of `- ` items is the discriminator, not a `[` on the key line: a
    # flow list may put its value on the FOLLOWING line, where a key-line test
    # sees no bracket and hands out the corrupting advice.
    if printf '%s\n' "$markers" | grep -qE '^[[:space:]]*- '; then
      style=block
    elif printf '%s\n' "$markers" | head -n 1 | grep -qE ':[[:space:]]*\[.*\]'; then
      style=flow
    elif printf '%s\n' "$markers" | grep -q '\['; then
      # A flow list whose brackets are NOT closed on the key line. Valid YAML,
      # but `scripts/lib/kitconfig.py` — the reader every engine uses — parses
      # it to `{}` or `"["`, so the adopter's ENTIRE marker list is already
      # being ignored. Asking them to add one more string to it would be
      # confident, inert advice; the list not working at all is the bigger news.
      style=unreadable
    else
      # A key with no value at all: the reader falls back to the engine
      # defaults, which already contain the marker. Nothing to ask for.
      style=none
    fi
    if [ "$style" = unreadable ]; then
      echo "ACTION NEEDED: review.unavailable_markers in $CONFIG_FILE is a flow list" >&2
      echo "  spanning more than one line. The kit's config reader cannot parse that" >&2
      echo "  spelling, so NONE of your markers are in effect. Put the whole list on the" >&2
      echo "  key's own line (\`unavailable_markers: [\"a\", \"b\"]\`) or use a block list," >&2
      echo '  and include "review rate limited" — see issue #23.' >&2
    elif [ "$style" != none ]; then
      echo "ACTION NEEDED: add \"review rate limited\" to review.unavailable_markers" >&2
      echo "  in $CONFIG_FILE." >&2
      if [ "$style" = flow ]; then
        echo '  Yours is written as an inline list — add the string inside the brackets.' >&2
      else
        echo '    - "review rate limited"' >&2
      fi
      echo "  Without it, a review bot that reports a rate limit ONLY as a status-check" >&2
      echo "  description (CodeRabbit does this) reads as a clean review. See issue #23." >&2
    fi
  fi

}

# ── narrative-doc templates ──────────────────────────────────────────────
# The kit SHIPS docs/handoff.md and docs/friction-log.md, so a `cp -r` or a
# "Use this template" clone always lands them before init.sh runs — which used
# to make the "seed only if absent" guard permanently false, and every adopter
# started with an unrendered skeleton. The marker below is what distinguishes
# "the pristine file the kit shipped" from "a handoff someone is actually
# using": a file whose FIRST LINE does not open a marker comment is in use and is
# never touched — a rendered doc that merely quotes a marker is in use too, which
# is the whole point of the anchoring `_seedable` does (see there for the exact
# rule and the two destructive misses that produced it).
#
# The position matters and is pinned by the suite, since this guard depends on
# it. Matching anywhere in the body meant any in-use file that merely QUOTED the
# marker in prose was treated as pristine and silently overwritten — no backup,
# and the run still reported "seeded". That hit EVERY target: a rendered, in-use
# docs/handoff.md mentioning the marker was destroyed the same way (verified
# against the pre-fix script).
#
# The guard defines "in use" identically for all six targets. AGENTS.md used to
# be the exception — the kit shipped no pre-marked skeleton of it, so it was
# reached by file ABSENCE rather than marker presence, and could therefore never
# be shipped. It no longer is: the kit ships its own AGENTS.md and CLAUDE.md
# carrying KIT_OWN_MARKER, and both go through the same predicate as the rest.
TEMPLATE_MARKER="devkit-template: unrendered"

# The kit's OWN entry points (root AGENTS.md and CLAUDE.md) carry this marker on
# line 1 instead. They exist so a session working *in the kit* is bound by the
# kit's contract — but the quickstart is `cp -r /path/to/agentic-dev-kit/. .`,
# which lands them in the adopter's root, where every word of them is false.
#
# Without a marker they are reached by neither branch of the guard below: they
# exist, and their first line is not TEMPLATE_MARKER, so seed_doc calls them
# "already in use" and the adopter silently keeps the KIT's contract — pointing
# at docs/kit-handoff.md, prescribing `make test`, naming the kit's tracker.
# That is worse than the no-entry-point state it was added to fix, and it is
# invisible: nothing reports it, because "left untouched" is also the correct
# outcome for a file the adopter really is using.
#
# So the discriminator is a marker here too, and AGENTS.md stops being the one
# target reached by ABSENCE. The kit may now ship both files; what it may not do
# is ship them unmarked. `test_kit_own_entry_points_carry_the_marker` pins that —
# in the KIT repo. `KIT_OWNED` now tracks `scripts/tests/` (#493), so this test
# travels with this file to an adopter who vendored the suite; one who declined
# it has neither the file nor the guarantee, reported as `declined` rather than
# silently (#386, both panel lenses on an adopter's PR, is the state that closed).
#
# No apostrophe in the literal, deliberately: every marker here is matched from
# shell, and this repo has already been bitten twice by a value that changed
# meaning between quoting contexts (issue #62, and the awk `-v` escape
# processing above). `kit-own` costs one word and closes that off.
KIT_OWN_MARKER="devkit-source: kit-own"

# _imports_agents_md <path> — true when the file carries an ACTIVE `@AGENTS.md`
# import: one outside fenced code blocks and inline code spans. Claude Code does
# not evaluate import syntax inside either, so a CLAUDE.md that merely DOCUMENTS
# the convention in backticks does not load the shared contract and must not
# read as though it does.
#
# No file the kit ships is that shape — an earlier version of this comment said
# docs/templates/CLAUDE.md.tmpl was, and a grep disproves it: its only
# @AGENTS.md is the live import. The hazard is an adopter's own CLAUDE.md, and
# the code-span form is what prose about the mechanism naturally reaches for —
# docs/getting-started.md:44 writes it that way, though that file never reaches
# this predicate, which only ever reads the adopter's root CLAUDE.md.
#
# This is the TEMPLATE_MARKER class again, one function over: that guard's first
# version matched the marker anywhere in the body, so a file quoting it in prose
# was treated as pristine and silently overwritten. That one was caught by a
# review lens; this one by the review bot, in the PR that re-documented it.
#
# WHAT THIS IMPLEMENTS, and what it does not. Enough of CommonMark's inline and
# leaf-block rules to tell a live import from a quoted one: fenced blocks (0-3
# leading spaces, matched fence character and length, blank-only close), and code
# spans delimited by backtick runs of EQUAL length, carried across lines. It is
# not a Markdown parser. It does not implement backslash escapes, link reference
# definitions, or the rule that strips one space from each end of a span's
# content — none of which change whether an `@AGENTS.md` is inside a span, a
# fence, or a comment, which is the only question asked here.
#
# Residuals, stated rather than discovered:
#   - an `@AGENTS.md` inside a Markdown LINK TARGET still counts;
#   - one inside a BLOCKQUOTE counts, and that is probably right — a blockquote
#     is live prose in CommonMark and Claude Code strips only code spans and
#     fences, so `> @AGENTS.md` plausibly IS an import. Left counting rather
#     than guessed at.
# The first is the permissive direction — it suppresses the hint rather than
# raising a false one — and no realistic CLAUDE.md writes it.
_imports_agents_md() {
  awk '
    # Length of the backtick run starting at pos, 0 if none.
    function run(s, pos,   n) {
      n = 0
      while (substr(s, pos + n, 1) == "`") { n++ }
      return n
    }
    # Leading indent in columns. A tab returns 4 so it can never open a fence.
    function indent(s,   i, c, n) {
      n = 0
      for (i = 1; i <= length(s); i++) {
        c = substr(s, i, 1)
        if (c == " ") { n++ } else if (c == "\t") { return 4 } else { break }
      }
      return n
    }
    {
      line = $0
      from = 1

      # 1. A code span already open from an earlier line closes on a run of
      #    EXACTLY its own length. Until then every line is span content — a
      #    fence marker inside one is content too, so this is checked first.
      if (spanlen > 0) {
        i = 1
        closed = 0
        while (i <= length(line)) {
          if (substr(line, i, 1) == "`") {
            n = run(line, i)
            if (n == spanlen) { spanlen = 0; from = i + n; closed = 1; break }
            i += n
          } else { i++ }
        }
        if (!closed) { next }

      # 1b. An HTML comment open from an earlier line. Claude Code strips
      #     block-level comments before injecting, so an @AGENTS.md inside one
      #     is not an import — and `<!-- TODO: add the @AGENTS.md import -->`
      #     is a plausible thing to write, which then suppressed the hint that
      #     exists to catch exactly that (panel round 6, adversarial).
      } else if (incomment) {
        i = index(line, "-->")
        if (i == 0) { next }
        incomment = 0
        from = i + 3

      # 2. Fences. At most THREE leading spaces — four makes it an indented code
      #    block, which is not a fence, and treating it as one swallowed the
      #    live import that followed. A fence closes only on a run of the same
      #    character at least as long with nothing but blanks after it; an
      #    opening fence may carry an info string (```markdown).
      } else if (fence) {
        bare = line
        sub(/^[[:space:]]*/, "", bare)
        if (indent(line) <= 3 && (substr(bare, 1, 3) == "```" || substr(bare, 1, 3) == "~~~")) {
          ch = substr(bare, 1, 1)
          n = 0
          while (substr(bare, n + 1, 1) == ch) { n++ }
          tail = substr(bare, n + 1)
          sub(/[[:space:]]*$/, "", tail)
          if (ch == fchar && n >= flen && tail == "") { fence = 0 }
        }
        next
      } else {
        bare = line
        sub(/^[[:space:]]*/, "", bare)
        ind = indent(line)
        if (ind <= 3 && (substr(bare, 1, 3) == "```" || substr(bare, 1, 3) == "~~~")) {
          fchar = substr(bare, 1, 1)
          flen = 0
          while (substr(bare, flen + 1, 1) == fchar) { flen++ }
          fence = 1
          next
        }
        # Four or more spaces is an INDENTED CODE BLOCK: content, not live
        # prose, and its backticks open nothing. Scanning it as prose let an
        # unterminated run open a span that then swallowed the live import
        # below — the same defect as reading the line as a fence, reached the
        # other way. Known limit, and the safe direction: a lazy paragraph
        # continuation indented four spaces IS live in CommonMark, and is
        # skipped here, so the hint fires on a file that does import.
        if (ind >= 4) { next }
      }

      # 3. Whatever is left is live text with its code spans removed. A span is
      #    delimited by runs of EQUAL length, so a ``double`` span is one span
      #    and not two empty ones — the single-backtick regex this replaces read
      #    ``@AGENTS.md`` as live prose and suppressed the hint. An unterminated
      #    run opens a span that continues on the next line.
      rest = substr(line, from)
      live = ""
      i = 1
      while (i <= length(rest)) {
        if (substr(rest, i, 1) == "`") {
          n = run(rest, i)
          j = i + n
          closed = 0
          while (j <= length(rest)) {
            if (substr(rest, j, 1) == "`") {
              m = run(rest, j)
              if (m == n) { closed = 1; break }
              j += m
            } else { j++ }
          }
          if (closed) { live = live " "; i = j + n; continue }
          spanlen = n
          break
        }
        # An HTML comment, checked AFTER backticks so a `<!--` inside a code
        # span stays span content — CommonMark parses code spans before inline
        # HTML, and the templates here open with a comment on line 1.
        #
        # No apostrophe anywhere in this awk program: it is a single-quoted
        # shell string, so one closes it and the next line becomes syntax. That
        # is what happened when this comment first said "the repo" possessively
        # — `sh -n` caught it, the suite reported 94 unrelated failures.
        if (substr(rest, i, 4) == "<!--") {
          j = index(substr(rest, i), "-->")
          if (j == 0) { incomment = 1; break }
          live = live " "
          i = i + j + 2
          continue
        }
        live = live substr(rest, i, 1)
        i++
      }
      if (live ~ /(^|[^[:alnum:]])@AGENTS\.md([^[:alnum:]]|$)/) { found = 1; exit }
    }
    END { exit !found }
  ' "$1"
}

# _seedable <path> — classifies the target. Three outcomes, not two, because
# `--no-clobber` needs to tell the two SEEDABLE cases apart while leaving one
# implementation of what the markers mean:
#
#   0  ABSENT  — nothing is there; writing it destroys nothing
#   2  MARKED  — a regular file whose line 1 carries a marker
#   1  IN USE  — anything else, including a non-regular target
#
# `0` and `2` are both "may be written" under the default mode, which is why
# every caller must test for `!= 1` rather than for `= 0`. The MODE LIVES AT THE
# CALL SITE (`seed_doc`), deliberately: `#297` is the ticket about a second
# implementation of this predicate drifting from the first, so the flag must not
# reach in here and become a second answer to "is this file the kit's". It only
# changes what is done with the answer.
#
# The precise property, because two looser versions of it shipped first and each
# destroyed a real file with no backup, reported as `seeded`:
#
#   line 1 matches  <!--  [blanks]  <marker>  [blank or end]
#
# Both ends are anchored. The left alone was not enough — an HTML comment that
# merely mentions a marker mid-sentence passed. The right needs the trailing
# blank or `devkit-source: kit-ownership` matches by prefix.
#
# What this does NOT claim: prose can still qualify if someone writes a comment
# that opens with the marker text. That shape is the marker — the documented way
# to claim such a file is to delete line 1 — so it is the accepted case rather
# than a residual hole. What is excluded is a comment that talks ABOUT the
# convention, which is the shape an adopter actually writes.
#
# For AGENTS.md and CLAUDE.md the loose form was a REGRESSION, not an inherited
# risk: before the kit shipped its own, AGENTS.md was seeded by ABSENCE — an
# existing one was never touched whatever it contained — and CLAUDE.md had no
# seeding path at all. The anchor keeps that property while letting the kit ship
# both, and is applied to TEMPLATE_MARKER too: both markers flow through one
# predicate, and leaving one loose would be the same bug with another literal.
#
# The failure direction is now "an oddly-formatted skeleton is not re-seeded",
# which loses no data.
# _opens_with_marker <rest-of-comment> <marker> — true when the comment's first
# token IS the marker. Anchoring only the LEFT side (`<!--`) is not enough, and
# that was this guard's second miss: `"<!--"*"$MARKER"*` still accepted
#
#   <!-- see the kit's devkit-source: kit-own convention for why this exists -->
#
# because the right side stayed an unanchored substring. Reproduced end-to-end by
# the panel's adversarial lens, round 2 — a real file destroyed, no backup,
# reported as `seeded`. The trailing `[[:space:]]*` arm is what stops
# `devkit-source: kit-ownership` matching by prefix.
#
# LC_ALL=C, in a subshell so it is scoped to the comparison: `[[:space:]]` is
# LOCALE-DEPENDENT, and nothing else here pins the locale. Under the UTF-8
# locale a developer machine actually runs, the shell matched NBSP and U+2028
# while kit_doctor's POSIX_BLANKS did not — so a marker line whose space had
# been typo'd to NBSP (routine when text is pasted from a rich-text source) was
# SEEDABLE to init.sh and "in use" to the doctor. init.sh would overwrite it and
# the doctor would say nothing (panel round 7, adversarial, reproduced across
# four locales). Pinning to C makes the two agree AND picks the safe side: an
# odd blank now means "leave it alone" rather than "overwrite it".
_opens_with_marker() {
  (
    LC_ALL=C
    export LC_ALL
    case "$1" in
      "$2") exit 0 ;;
      "$2"[[:space:]]*) exit 0 ;;
    esac
    exit 1
  )
}

_seedable() {
  # Missing is seedable; existing-but-not-a-regular-file never is. `[ -f ]`
  # alone conflated the two: a DIRECTORY named AGENTS.md is not a regular file,
  # so it read as missing, `mv` moved the rendered temp file INSIDE it, and the
  # run reported `seeded AGENTS.md` having written nothing at that path (panel
  # round 3, adversarial). A broken symlink lands here too, and is likewise left
  # alone rather than silently replaced.
  #
  # A SYMLINK to a regular file resolves as one, so a link whose target opens
  # with a marker is seedable — and `mv` then replaces the LINK with the
  # rendered file. The link target is left byte-identical (mv rewrites the
  # directory entry, it does not follow), so no content is lost; what is lost is
  # the link relationship, and the run says only `seeded`. Disclosed rather than
  # changed: it follows from "marker on line 1 means the kit owns this file",
  # and refusing to seed through a link would be a new rule no review asked for.
  if [ -e "$1" ] || [ -L "$1" ]; then
    [ -f "$1" ] || return 1
  else
    return 0
  fi
  # Past here the target EXISTS, so every remaining seedable answer is `2`
  # (MARKED) — the case `--no-clobber` refuses. Returning `0` from here would
  # make the flag inert while every test that only checks "was it written"
  # stayed green.
  # Everything after line 1's opening `<!--`, leading blanks removed. Empty when
  # line 1 does not open an HTML comment at all, which is the common case for a
  # file the adopter wrote.
  # LC_ALL=C for the same reason as `_opens_with_marker`: this `[[:space:]]` is
  # locale-dependent too, and the two must strip the same characters the doctor
  # strips.
  _rest="$(head -n 1 "$1" 2>/dev/null | LC_ALL=C sed -n 's/^<!--[[:space:]]*//p')"
  [ -n "$_rest" ] || return 1
  _opens_with_marker "$_rest" "$TEMPLATE_MARKER" && return 2
  _opens_with_marker "$_rest" "$KIT_OWN_MARKER" && return 2
  return 1
}

# _render <template> <target> — substitute the {{TOKENS}} and write.
# awk (not sed) so a value containing / or & — a tracker URL, most obviously —
# is substituted literally rather than reinterpreted as replacement syntax.
# The values reach awk via the environment, never `-v`: `-v` runs
# backslash-escape processing on the assignment, which would transform a `\`
# in a value before substitution — the exact hazard an earlier version of this
# comment claimed awk avoided (issue #62). `today` stays `-v`: it is generated
# by this script, not adopter data.
_render() {
  _tmpl="$1"
  _out="$2"
  project="$name" tracker="$render_tracker_url" enginedir="$render_engine_dir" \
  handoff="$render_handoff_link" handoffhist="$render_handoff_history_link" \
  frictionarch="$render_friction_archive_link" \
  handoffpath="$render_handoff_path" protectedbranch="$render_protected_branch" \
  awk -v today="$(date +%Y-%m-%d)" '
    BEGIN {
      project = ENVIRON["project"]; tracker = ENVIRON["tracker"]
      enginedir = ENVIRON["enginedir"]; handoff = ENVIRON["handoff"]
      handoffhist = ENVIRON["handoffhist"]; frictionarch = ENVIRON["frictionarch"]
      handoffpath = ENVIRON["handoffpath"]; protectedbranch = ENVIRON["protectedbranch"]
    }
    function subst(s, tok, val,   i, acc) {
      acc = ""
      while ((i = index(s, tok)) > 0) {
        acc = acc substr(s, 1, i - 1) val
        s = substr(s, i + length(tok))
      }
      return acc s
    }
    {
      line = $0
      line = subst(line, "{{PROJECT_NAME}}", project)
      line = subst(line, "{{DATE}}", today)
      line = subst(line, "{{TRACKER_URL}}", tracker)
      line = subst(line, "{{ENGINE_DIR}}", enginedir)
      line = subst(line, "{{HANDOFF_HISTORY}}", handoffhist)
      line = subst(line, "{{HANDOFF_PATH}}", handoffpath)
      line = subst(line, "{{FRICTION_ARCHIVE}}", frictionarch)
      line = subst(line, "{{PROTECTED_BRANCH}}", protectedbranch)
      line = subst(line, "{{HANDOFF}}", handoff)
      print line
    }
  ' "$_tmpl" > "${_out}.tmp.$$" && mv "${_out}.tmp.$$" "$_out"
}

# seed_doc <template-basename> <target-path>
seed_doc() {
  _name="$1"
  _target="$2"
  _tmpl="docs/templates/${_name}.md.tmpl"
  [ -n "$_target" ] || return 0
  if [ ! -f "$_tmpl" ]; then
    echo "note: template $_tmpl missing — skipped $_target" >&2
    return 0
  fi
  # `|| _verdict=$?` keeps `_seedable` in a condition context, which is what
  # suspends errexit inside it — its marker arms are `&& return`, and a bare
  # call would make a no-marker file abort the whole run.
  _verdict=0
  _seedable "$_target" || _verdict=$?
  if [ "$_verdict" -eq 1 ]; then
    echo "$_target already in use — left untouched"
    return 0
  fi
  # MARKED (2) and only MARKED is what --no-clobber declines: the file exists
  # and the kit cannot tell a pristine skeleton from an adopter's own doctrine
  # under the same marker. ABSENT (0) is still seeded — a flag that also
  # suppressed those would leave an adoption with no narrative docs at all,
  # which is not "no-clobber", it is "no-op".
  if [ "$_verdict" -eq 2 ] && [ "$NO_CLOBBER" -eq 1 ]; then
    echo "left untouched (--no-clobber): $_target"
    NO_CLOBBER_SKIPPED="${NO_CLOBBER_SKIPPED}${_target}
"
    return 0
  fi
  mkdir -p "$(dirname "$_target")"
  _render "$_tmpl" "$_target"
  echo "seeded $_target"
}

# ── git hooks ────────────────────────────────────────────────────────────
# "A rule that lives only in a doc is a wish" (Principle #8) applies to the kit
# itself: shipping scripts/hooks/pre-push without installing it made the kit's
# own mechanism-over-memory exemplar inert in every adopting repo. Install a
# shim rather than copying the hook body, so the hook stays current when the
# engine is updated, and rather than a relative symlink, so it survives the
# engines dir being vendored at any depth.
# ── PR follow-through hook registration (#301, #303) ─────────────────────
# The git hooks above are installed by writing a shim. THIS hook is different:
# it is a runtime hook, registered in a runtime's own config, and the kit
# REPORTS both registrations rather than writing either.
#
# Both registrations pass `--runtime`, because the hook reads
# `review.fallback_commands.<runtime>` and `review.fallback_panel.lens_compute.
# <runtime>`; without it a Codex session is told to run Claude's review command.
#
# This banner previously said the two runtimes "need opposite treatment" —
# `.codex/hooks.json` seeded because it is "a file the kit can own",
# `.claude/settings.json` merely reported. The function below records why that
# asymmetry was abandoned. The banner is corrected rather than deleted because
# it survived the change that falsified it while sitting directly above the
# function it describes, and that is worth one sentence to whoever edits here:
# when you change a function, the comment ABOVE it is not part of the diff you
# are reading.
register_pr_hook() {
  _hook_src="${engines_dir}/hooks/pr_followup_hook.py"
  if [ ! -f "$_hook_src" ]; then
    return 0
  fi

  # This reads nothing and writes nothing. It prints, every run, and that is
  # the third and final position on a question `#303` got wrong twice.
  #
  # First it SEEDED `.codex/hooks.json` when absent — a file the kit reasoned it
  # could own. Four review rounds each found a filesystem shape the last round's
  # guards missed, ending with a dangling symlink AT `.codex/hooks.json`, where
  # `[ -e ]` is false and `cat >` follows the link: the payload landed outside
  # `.codex` while the run printed `seeded` and exited 0. The write came out.
  #
  # Then it still READ those paths, to decide whether to print instructions.
  # That check needed a `-f` rather than `-e` or a FIFO would hang it forever,
  # and a substring match cannot tell a `PostToolUse` entry from a mention under
  # any other event — so a stray occurrence suppressed the setup instructions
  # for an adopter who was not actually covered. CodeRabbit found that one.
  #
  # The pattern is the same both times, and it is worth naming because it will
  # recur: a predicate about the adopter's filesystem or a runtime's config,
  # restated here, where nothing can execute the restatement to check it. Each
  # repair added a guard and the next round found the shape the guard missed.
  # What ended it was deleting the predicate, not guarding it better.
  #
  # So: no branch. Print both, say they are skippable, and name the authority.
  # `/hooks` is the only thing that can report what a runtime actually loaded —
  # including the trust step Codex requires, which nothing here could establish
  # anyway. An adopter re-reading eight lines they have already acted on is a
  # smaller cost than any of the three defects above.
  echo "note: the PR follow-through hook is registered by hand, once per runtime."
  echo "      Skip whichever you have already done — \`/hooks\` in a session lists"
  echo "      what that runtime actually loaded, which is the authority here."
  echo "      Codex — .codex/hooks.json, under hooks.PostToolUse, matcher \"^Bash\$\":"
  echo "        First inspect .codex/config.toml: remove any inline registration for"
  echo "        this engine. Set [features].hooks to true; if only its deprecated"
  echo "        codex_hooks alias is present, do not leave that alias false. Codex"
  echo "        merges inline hooks with hooks.json instead of replacing them."
  # The guard clauses are not decoration (#359). A bare
  # `python3 "$(git rev-parse --show-toplevel)/…"` collapses to an absolute path
  # rooted at `/` in a tree with no `.git`, because the substitution yields the
  # empty string — python3 then exits 2, and since a PostToolUse failure does not
  # halt a session, the operator observes a hook that silently stopped firing.
  # Reproduced from outside a worktree. Codex exposes no project-dir variable
  # (checked against a shipping third-party integration's own `~/.codex/hooks.json`,
  # which uses absolute paths and `$PPID`), so there is nothing to substitute for
  # the `rev-parse` — the fix is to bail out cleanly instead of running python3
  # against a path built from an empty string.
  #
  # `exec` is NOT about the exit status. An earlier version of this comment said
  # it "keeps the hook's own exit status, so only the unresolvable-root case
  # becomes exit 0", and a correctness lens falsified that: in `a; b; c` the
  # status is `c`'s with or without `exec` — `sh -c 'true; false'` and
  # `sh -c 'true; exec false'` both exit 1. The status behaviour is correct here;
  # `exec` simply had nothing to do with it.
  #
  # What `exec` actually does is REPLACE the shell with python3, so the hook runs
  # as the process the runtime spawned rather than as its child. That much is
  # verified and pinned: with `exec` the interpreter reports the shell's own PID,
  # without it a different one —
  # `test_the_codex_registration_execs_rather_than_forking_the_interpreter`
  # asserts both directions — in the KIT repo, and since #493 `KIT_OWNED` also
  # tracks that suite (`scripts/tests/`), so an adopter who vendors it gets the
  # guard behind this comment too; one who declined it is back to the claim
  # alone, reported as `declined` rather than silently (#386 named the gap).
  #
  # WHY that is worth having here is an inference, and is marked as one because a
  # lens caught the previous wording asserting it as fact. The registration
  # carries `"timeout": 10`; IF Codex enforces that by signalling the single PID
  # it spawned, `exec` puts the interpreter at that PID instead of behind a
  # wrapper shell that may not forward the signal. If it signals the whole process
  # group instead, a forked shell would receive it too and `exec` buys less than
  # that argument claims. Which one Codex does is not established here and is not
  # observable from this repo — see #364, which is about a different unverified
  # property of the same runtime's hook handling. `exec` is the right call either
  # way (it is strictly fewer processes), so nothing depends on settling it.
  echo "        root=\"\$(git rev-parse --show-toplevel 2>/dev/null)\" || exit 0; [ -n \"\$root\" ] || exit 0; exec python3 \"\$root/${_hook_src}\" --runtime codex"
  echo "        Keep this exact command form; kit_doctor assigns lifecycle semantics only"
  echo "        to the repository-owned string and leaves altered strings to path diagnostics."
  echo "        Set the command handler timeout to 10 seconds. PostToolUse ignores"
  echo "        plain stdout; this engine returns JSON additionalContext when it fires."
  echo "        Codex also needs the project and current hook definition trusted"
  echo "        through /hooks before it runs."
  echo "      Claude — .claude/settings.json, under hooks.PostToolUse, matcher \"Bash\"."
  echo "      \`if\` goes on the hook entry beside \`command\`, not next to \`matcher\`:"
  echo "        python3 \"\$CLAUDE_PROJECT_DIR/${_hook_src}\" --runtime claude"
  echo "        with if: \"Bash(*)\""
}

# ── SessionStart budget tripwires (#380) ─────────────────────────────────
# Principle #1's portable document-budget mechanism reaches both runtimes.
# `check_memory_budget.py` is different: its input is Claude Code's external
# per-project `MEMORY.md`, so it belongs only in Claude's SessionStart block.
# Registering it on Codex does not create parity; it makes Codex inspect another
# runtime's artifact (or swallow the missing-file error through `|| true`).
#
# Same position as `register_pr_hook` above and for the same reasons (#303):
# PRINT both, write neither, name `/hooks` as the authority. Do not re-derive
# that stance from the ergonomics — the three defects behind it are recorded
# in that function.
#
# NEITHER registration carries a `SessionStart` matcher, and that is now one
# decision rather than two (#606). Codex's hook contract supports a matcher over
# start sources and this omits it deliberately, so the housekeeping check runs
# for every supported source. Claude's block used to name `"startup"`, which was
# read as the runtime's limit until it was measured and turned out to be ours:
# at Claude Code 2.1.251 a four-group fixture established that an omitted
# matcher, `"*"`, and an explicit alternation all fire on both `startup` and
# `resume`, while `"startup"` fires only on the first — so a resumed session
# skipped both tripwires. Omission is preferred over the alternation for the
# reason it is preferred here: an enumerated list of sources goes stale the next
# time the runtime adds one, silently, which is `"startup"`'s failure again in
# slower motion. The runs, their limits (`clear` and `compact` have no headless
# invocation and were not exercised) and the fixture hash are in
# `saved_plans/claude-sessionstart-matcher-live-validation_2026-08-29.md`.
# Project hooks still require review and trust; `/hooks` is the authority for
# what the current client loaded. The command resolves the project through git
# because hooks may start below the repository root; #359's guard clauses make
# the no-repository case a quiet no-op.
#
# Two deliberate differences from the `PostToolUse` registration above, called
# out because an unexplained asymmetry between two neighbouring registrations
# is exactly what the banner over that function warns about:
#
#   - No `exec`. These end in `|| true`, which needs a shell left to run it.
#   - `|| true` at all. The budget scripts are WARN-ONLY tripwires (they exit 0
#     even when over budget, and 2 on a config error), and Claude's existing
#     registration swallows failures the same way. A missing `uv` is swallowed
#     by the same clause, which is why there is no `command -v uv` predicate:
#     that is one more predicate about the adopter's machine restated here,
#     and #303 is a record of how those end.
register_budget_hooks() {
  _doc_budget_src="${engines_dir}/check_doc_budget.py"
  _mem_budget_src="${engines_dir}/check_memory_budget.py"
  if [ ! -f "$_doc_budget_src" ] && [ ! -f "$_mem_budget_src" ]; then
    return 0
  fi

  echo "note: the SessionStart budget tripwires are registered by hand on each"
  echo "      applicable runtime. Skip whichever you have already done — \`/hooks\` in a"
  echo "      session lists what that runtime actually loaded."
  # Per ENGINE, not just per pair. The early return above covers "both absent";
  # with exactly one present the advisory used to print both commands anyway, and
  # the absent one then fails at every session start with `|| true` hiding it —
  # the same "instructions that fail with no clue why" the early return exists to
  # prevent, which is why the guard belongs at both granularities. Reachable via
  # a declined engine (`not_installed`), not hypothetical. Found by the review bot.
  #
  # `if` blocks rather than `[ -f … ] && echo …`: that chain as a function's last
  # statement is the abort this same PR fixes in the --no-clobber summary (#397),
  # and the suggested patch that raised this finding was written in that shape.
  if [ -f "$_doc_budget_src" ]; then
    echo "      Codex — .codex/hooks.json, under hooks.SessionStart; omit matcher"
    echo "      for open-ended coverage as new start sources are added:"
    echo "        First inspect .codex/config.toml: remove any inline registration for"
    echo "        this engine. Set [features].hooks to true; if only its deprecated"
    echo "        codex_hooks alias is present, do not leave that alias false."
    echo "        root=\"\$(git rev-parse --show-toplevel 2>/dev/null)\" || exit 0; [ -n \"\$root\" ] || exit 0; [ -z \"\${JOB_NAME:-}\" ] || exit 0; uv run --script \"\$root/${_doc_budget_src}\" --quiet || true"
    echo "        Keep this exact command form; kit_doctor assigns lifecycle semantics only"
    echo "        to the repository-owned string and leaves altered strings to path diagnostics."
    echo "        Set the command handler timeout to 15 seconds. SessionStart plain stdout"
    echo "        becomes developer context, so the quiet flag keeps healthy runs empty."
    echo "        Review and trust the project and current definition via /hooks."
    echo "        New or changed definitions are"
    echo "        skipped until trusted; absence in a noninteractive run does not distinguish"
    echo "        pending trust from a broken command, so /hooks is the diagnostic authority."
  fi
  echo "      Claude — .claude/settings.json, under hooks.SessionStart; omit matcher"
  echo "      here too, so a resumed session is covered:"
  if [ -f "$_doc_budget_src" ]; then
    echo "        [ -z \"\$JOB_NAME\" ] && cd \"\$CLAUDE_PROJECT_DIR\" && uv run --script ${_doc_budget_src} --quiet || true"
  fi
  if [ -f "$_mem_budget_src" ]; then
    echo "        [ -z \"\$JOB_NAME\" ] && cd \"\$CLAUDE_PROJECT_DIR\" && uv run --script ${_mem_budget_src} --quiet || true"
  fi
  # The adopter's own cloud-only setup hook (tools a Claude Code cloud session
  # lacks) gets a named slot here because this is where an adopter edits the
  # array: without one, the natural edit is to append install steps to the kit's
  # commands, which a later re-paste of this block silently drops. The steps
  # stay the adopter's; kit_doctor judges only commands naming a kit script.
  echo "      Your own cloud-only setup hook, if you need one (Claude Code only):"
  echo "        add it as a further entry in the same hooks.SessionStart array, after"
  echo "        the kit's, gated on [ \"\$CLAUDE_CODE_REMOTE\" = \"true\" ] || exit 0."
  echo "        The install steps are yours; see docs/agentic-dev-kit/runtime-parity.md."
}

# ── cockpit command permissions (#606) ───────────────────────────────────
# The COCKPIT's own allow-list, which is a different file answering a different
# question from `config/claude-lane-settings.json` above: that one is the single
# settings source an unattended lane loads, this one trims prompts for an
# operator who is sitting right there. Nothing here is a boundary — the operator
# approves whatever it does not cover — so the entries are chosen for the one
# workflow that polls in a loop and would otherwise prompt per poll.
#
# Same position as the two registrations above (#303): PRINT, write neither.
# `.claude/settings.json` is the adopter's file, and the reason is sharper for
# permissions than for hooks — an allow-list is policy about what may run
# unattended, which is the last thing an installer should be writing into
# someone's repository on their behalf.
#
# `${engines_dir}` is what makes this worth printing at all, and is the half
# `#606` was filed about. The kit's own entry read `Bash(uv run
# scripts/pr_watch.py:*)` with `scripts` baked in, so an adopter vendoring under
# `scripts/devkit/` — the layout `safety-critical-changes.md` explicitly
# supports — copied an entry that grants nothing: the rule names a path that
# does not exist there, and every poll prompts. `kit_doctor` now reports that as
# `ungranted` rather than leaving it to be discovered a prompt at a time.
register_cockpit_permissions() {
  _watch_src="${engines_dir}/pr_watch.py"
  if [ ! -f "$_watch_src" ]; then
    return 0
  fi

  echo "note: the cockpit's own command permissions are optional and hand-written."
  echo "      They only trim approval prompts for a session you are watching; skip"
  echo "      this entirely if you would rather approve each command."
  echo "      Claude — .claude/settings.json, under permissions.allow:"
  echo "        \"Bash(gh pr view:*)\", \"Bash(gh pr list:*)\", \"Bash(gh pr checks:*)\","
  echo "        \"Bash(gh run view:*)\", \"Bash(uv run ${_watch_src}:*)\""
  echo "      The last entry names YOUR engines dir; a rule naming a path you do not"
  echo "      have grants nothing. \`kit_doctor.py\` reports an engine no rule reaches."
  echo "      Codex has no per-command equivalent to receive these — its writing"
  echo "      policy is \`--sandbox\`, which bounds the process rather than the command"
  echo "      name. See docs/agentic-dev-kit/runtime-parity.md."
}

install_hooks() {
  if ! git rev-parse --git-dir >/dev/null 2>&1; then
    echo "note: not a git repo yet — run 'git init' then re-run ./init.sh to install hooks" >&2
    return 0
  fi
  # core.hooksPath wins over $GIT_DIR/hooks when set (pre-commit and several
  # monorepo setups do set it). `rev-parse --git-path hooks` does NOT honor it,
  # so installing there would put the shim somewhere git never reads — an
  # inert hook, which is the exact failure this whole change exists to remove.
  hookdir="$(git config --get core.hooksPath 2>/dev/null || true)"
  if [ -z "$hookdir" ]; then
    hookdir="$(git rev-parse --git-path hooks 2>/dev/null || echo .git/hooks)"
  fi
  # A linked worktree shares its hooks directory with every other checkout of
  # the repository (#990). Writing the shim from here makes it live in the
  # primary checkout and every other worktree before this upgrade merges: a
  # shim naming a new engines dir is a silent no-op in a checkout still on the
  # old layout (`[ -x ] || exit 0`), and a first install starts running each
  # checkout's own, possibly older, hook. So from a linked worktree the shared
  # shim is only reported, never written, unless it is already byte-identical
  # or DEVKIT_INSTALL_SHARED_HOOKS=1 says the operator means it. What counts as
  # shared, listed so each case is decided rather than discovered:
  # - the common dir's hooks (`--git-path hooks` from a linked worktree): shared;
  # - any absolute core.hooksPath, even one inside this worktree: shared, since
  #   the value normally lives in the repository's shared config and every
  #   checkout resolves it to that same directory (a per-worktree value under
  #   extensions.worktreeConfig is treated the same way: deferred, never written);
  # - a hooks path reached through a symlink, so its physical path is not below
  #   this worktree's top level: treated as shared;
  # - a relative core.hooksPath below this worktree: git resolves it inside each
  #   worktree, so it is this worktree's own and is written as before;
  # - a relative core.hooksPath that climbs out (`../x`): judged by where it
  #   physically lands, so outside this worktree it is shared. The longest
  #   existing prefix is canonicalised physically (`cd -P`, so a symlink
  #   followed by `..` lands where the kernel puts it); a `..` in the part that
  #   does not exist yet cannot be resolved and counts as shared, even where it
  #   would land inside (conservative: deferred, never written);
  # - a `~/...` hooksPath: `git config --get` does not expand it, so it is read
  #   as relative, as the writer always has (pre-existing);
  # - the primary checkout, or a checkout whose git dir is its common dir
  #   (a submodule, a --separate-git-dir checkout): not a linked worktree,
  #   written as before;
  # - a bare repository's linked worktree: shared, so it takes the override;
  # - the probes need Git 2.31 or later for `--path-format`; the kit requires
  #   Git 2.44 or later, and on an older Git this classification is not defined.
  _hooks_shared=""
  _git_dir="$(git rev-parse --path-format=absolute --git-dir 2>/dev/null || true)"
  _common_dir="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
  if [ -n "$_git_dir" ] && [ -n "$_common_dir" ] && [ "$_git_dir" != "$_common_dir" ]; then
    _top="$(git rev-parse --show-toplevel 2>/dev/null || true)"
    [ -n "$_top" ] || _top="/nonexistent-worktree-top"
    case "$hookdir" in
      /*) _hooks_abs="$hookdir"; _hooks_shared=1 ;;
      *) _hooks_abs="$(pwd -P)/$hookdir" ;;
    esac
    _hooks_probe="$_hooks_abs"
    _hooks_rest=""
    while [ ! -d "$_hooks_probe" ]; do
      _hooks_rest="/$(basename "$_hooks_probe")$_hooks_rest"
      _hooks_probe="$(dirname "$_hooks_probe")"
    done
    _hooks_abs="$(cd -P "$_hooks_probe" && pwd -P)$_hooks_rest"
    case "$_hooks_abs/" in
      */../*) _hooks_shared=1 ;;
      "$_top"/*) ;;
      *) _hooks_shared=1 ;;
    esac
  fi
  for hook in pre-push; do
    src="${engines_dir}/hooks/${hook}"
    if [ ! -f "$src" ]; then
      continue
    fi
    chmod +x "$src" 2>/dev/null || true
    if [ -e "$hookdir/$hook" ] && ! grep -q 'devkit-hook-shim' "$hookdir/$hook" 2>/dev/null; then
      echo "note: existing $hookdir/$hook left untouched (not a kit shim) — chain it to $src by hand" >&2
      continue
    fi
    shim="$(cat <<SHIM
#!/bin/sh
# devkit-hook-shim — regenerated by ./init.sh; edit $src, not this file.
root="\$(git rev-parse --show-toplevel)" || exit 0
[ -x "\$root/$src" ] || exit 0
exec "\$root/$src" "\$@"
SHIM
)"
    if [ -n "$_hooks_shared" ] && [ "${DEVKIT_INSTALL_SHARED_HOOKS:-}" != "1" ]; then
      if [ -f "$hookdir/$hook" ] && [ -x "$hookdir/$hook" ] && printf '%s\n' "$shim" | cmp -s - "$hookdir/$hook"; then
        echo "already current: $hookdir/$hook -> $src (shared by every checkout; not rewritten)"
      else
        echo "note: deferred $hookdir/$hook — it is, or may be, shared by every checkout of this repository" >&2
        echo "      and this is a linked worktree, so it was not written; other checkouts keep" >&2
        echo "      their current hook. After this change merges, install it from a checkout of" >&2
        echo "      the merged revision: in the primary checkout, run \`make install-hooks\` where" >&2
        echo "      the repository has that target (the kit's own does), else ./init.sh --no-clobber;" >&2
        echo "      or set DEVKIT_INSTALL_SHARED_HOOKS=1 to install from a linked worktree." >&2
      fi
      continue
    fi
    mkdir -p "$hookdir"
    printf '%s\n' "$shim" > "$hookdir/$hook"
    chmod +x "$hookdir/$hook"
    echo "installed $hookdir/$hook -> $src"
  done
}

# ask <prompt> <default> -> prints the answer (default kept on empty input
# or when stdin isn't a terminal, e.g. running init.sh from a non-interactive
# script).
ask() {
  prompt="$1"
  default="$2"
  if [ -t 0 ]; then
    printf '%s [%s]: ' "$prompt" "$default" >&2
    IFS= read -r answer || answer=""
  else
    answer=""
  fi
  if [ -z "$answer" ]; then
    printf '%s\n' "$default"
  else
    printf '%s\n' "$answer"
  fi
}

if [ ! -t 0 ]; then
  echo "note: no terminal attached — keeping all current config/dev-model.yaml values." >&2
fi

preflight_migration_config
migrate_runtime_schema
migrate_parallel_schema
seed_claude_lane_profile
seed_claude_lens_agents
migrate_kit_schema

# ── prompts ──────────────────────────────────────────────────────────────

# yaml_scalar <value> — the text to stamp for a historically-unquoted prompted
# scalar: double-quoted when the value carries a YAML indicator this helper
# knows AND double-quoting is lossless, raw otherwise (issue #62).
# Double-quote style makes `\` and `"` significant to YAML and get_field does
# not unescape, so blanket quoting would turn a value containing either into an
# unloadable config or a value the kit's readers disagree on (found by the
# review panel on #87). Such values — and a value already carrying its own
# single-quoted style — are stamped as the plain scalars they always were: the
# pre-existing edge, made no worse. NOT covered on purpose: plain-scalar type
# resolution (a name of `true`/`007`/`~` type-flips under PyYAML, exactly as it
# always did when stamped raw). kitconfig and devkit_config_scalar strip one
# matching quote layer on read; get_field above strips a matching double pair.
yaml_scalar() {
  case "$1" in
    "") printf '""\n' ;;
    *'"'*|*'\'*|"'"*) printf '%s\n' "$1" ;;
    *':'*|*'#'*|'['*|']'*|'{'*|'}'*|','*|'-'*|'?'*|'&'*|'*'*|'!'*|'|'*|'>'*|'%'*|'@'*|'`'*|' '*|'	'*|*' '|*'	') printf '"%s"\n' "$1" ;;
    *) printf '%s\n' "$1" ;;
  esac
}

# quoted_scalar <value> — for the fields that have ALWAYS stamped double-quoted
# (tracker.project_name, linear ids, tracker.url, notify.user_key): keep that
# style, but degrade to a raw plain scalar when double-quoting cannot be
# lossless — a value containing `"` or `\` inside double quotes is YAML the
# readers reject or disagree on. Found by the review panel on #87: with
# set_field now preserving backslashes faithfully, blanket-quoting turned a
# valid `url: x\py` into an unloadable config on the re-run path.
quoted_scalar() {
  case "$1" in
    *'"'*|*'\'*) printf '%s\n' "$1" ;;
    *) printf '"%s"\n' "$1" ;;
  esac
}

cur_name=$(get_field "project:" "" "^  name:")
name=$(ask "Project name" "$cur_name")
set_field "project:" "" "^  name:" "$(yaml_scalar "$name")"

cur_runtime=$(get_field "runtime:" "" "^  default:")
runtime=$(ask "Agent runtime (claude | codex | none)" "$cur_runtime")
set_field "runtime:" "" "^  default:" "$(yaml_scalar "$runtime")"

cur_operator_logins_raw=$(get_field "systemize:" "" "^  operator_logins:")
cur_operator_logins=$(printf '%s' "$cur_operator_logins_raw" | sed -e 's/^\[//' -e 's/\]$//' -e 's/"//g' -e "s/'//g")
operator_logins_answer=$(ask "Operator forge logins trusted as review sources (comma-separated, or 'none')" "$cur_operator_logins")
operator_logins_answer=$(printf '%s' "$operator_logins_answer" | sed -e 's/^[[:space:]]*\[//' -e 's/\][[:space:]]*$//')
if [ "$operator_logins_answer" = "none" ] || [ -z "$operator_logins_answer" ]; then
  operator_logins_value="[]"
else
  operator_logins_value="[$(printf '%s\n' "$operator_logins_answer" | awk -F',' '{
    out = ""
    for (i = 1; i <= NF; i++) {
      item = $i
      gsub(/^[ \t]+|[ \t]+$/, "", item)
      gsub(/^["'\'']|["'\'']$/, "", item)
      gsub(/["\\]/, "", item)
      if (item == "") continue
      out = out (out == "" ? "" : ", ") "\"" item "\""
    }
    print out
  }')]"
fi
set_field "systemize:" "" "^  operator_logins:" "$operator_logins_value"

cur_backend=$(get_field "tracker:" "" "^  backend:")
backend=$(ask "Tracker backend (linear | github-issues | jira | none)" "$cur_backend")
set_field "tracker:" "" "^  backend:" "$(yaml_scalar "$backend")"

cur_project_name=$(get_field "tracker:" "" "^  project_name:")
tracker_project_name=$(ask "Tracker project name" "$cur_project_name")
set_field "tracker:" "" "^  project_name:" "$(quoted_scalar "$tracker_project_name")"

if [ "$backend" = "linear" ]; then
  cur_team_id=$(get_field "tracker:" "linear:" "^    team_id:")
  team_id=$(ask "Linear team id" "$cur_team_id")
  set_field "tracker:" "linear:" "^    team_id:" "$(quoted_scalar "$team_id")"

  cur_project_id=$(get_field "tracker:" "linear:" "^    project_id:")
  project_id=$(ask "Linear project id" "$cur_project_id")
  set_field "tracker:" "linear:" "^    project_id:" "$(quoted_scalar "$project_id")"
fi

cur_tracker_url=$(get_field "tracker:" "" "^  url:")
tracker_url=$(ask "Tracker board URL (shown in the friction-log header; blank is fine)" "$cur_tracker_url")
set_field "tracker:" "" "^  url:" "$(quoted_scalar "$tracker_url")"

# Refuse to silently inherit somebody else's tracker.
#
# This file ships with the kit carrying the kit's own board, and `ask()` keeps the
# committed value without prompting when stdin is not a tty — so a piped or scripted
# `./init.sh` would seed an adopter a live, foreign, public tracker that
# triage-friction-log then files real issues into. Erroring is the whole point: the
# silent path is the hazard.
#
# Only fires when there is an origin remote to compare against and it disagrees, so
# the kit's own repo and the test fixtures (which have no remote) are unaffected. No
# hardcoded owner/repo — the comparison is against whatever this checkout points at.
if [ ! -t 0 ] && [ -z "${DEVKIT_ALLOW_FOREIGN_TRACKER:-}" ]; then
  case "$tracker_project_name" in
    */*)
      origin_url=$(git remote get-url origin 2>/dev/null || true)
      if [ -n "$origin_url" ]; then
        case "$origin_url" in
          *"$tracker_project_name"*) : ;;
          *)
            echo "error: non-interactive run would keep tracker.project_name =" >&2
            echo "       '$tracker_project_name', which does not match this repo's origin" >&2
            echo "       ($origin_url). That is another project's tracker, and workflows" >&2
            echo "       would file issues into it." >&2
            echo "  Fix: set tracker.project_name in $CONFIG_FILE, or run ./init.sh" >&2
            echo "       interactively, or set DEVKIT_ALLOW_FOREIGN_TRACKER=1 if this is" >&2
            echo "       deliberate." >&2
            exit 1
            ;;
        esac
      fi
      ;;
  esac
fi

cur_branch=$(get_field "vcs:" "" "^  protected_branch:")
branch=$(ask "Protected branch (PRs target this, never commit to it directly)" "$cur_branch")
set_field "vcs:" "" "^  protected_branch:" "$(yaml_scalar "$branch")"

cur_user_key=$(get_field "notify:" "" "^  user_key:")
user_key=$(ask "Notify user id for approval DMs (blank is fine; see config/dev-model.local.yaml)" "$cur_user_key")
set_field "notify:" "" "^  user_key:" "$(quoted_scalar "$user_key")"

cur_bots_raw=$(get_field "review:" "" "^  bots:")
# Strip surrounding [ ] and item quotes — BOTH styles: a hand-written
# `bots: ['coderabbit']` is valid YAML, and stripping only double quotes fed
# the single-quoted item back through the re-serializer as the literal bot
# name `'coderabbit'`, which pr_watch then silently fails to match (review
# panel on #87). We ask for a plain comma list.
cur_bots_display=$(printf '%s' "$cur_bots_raw" | sed -e 's/^\[//' -e 's/\]$//' -e 's/"//g' -e "s/'//g")
bots_answer=$(ask "Third-party review bots, e.g. coderabbit (comma-separated, or 'none' to have the fallback panel review every PR)" "$cur_bots_display")
# Tolerate an answer typed with brackets ("[coderabbit]") — it is the same
# comma list, not a nested one (issue #62).
bots_answer=$(printf '%s' "$bots_answer" | sed -e 's/^[[:space:]]*\[//' -e 's/\][[:space:]]*$//')
if [ "$bots_answer" = "none" ] || [ -z "$bots_answer" ]; then
  bots_value="[]"
else
  # Serialize "a, b,c" as a proper flow list with every item QUOTED — an item
  # is data, not YAML (issue #62). The answer arrives on stdin, so nothing
  # escape-processes it; quotes already on a re-run's kept default are stripped
  # before re-quoting, keeping the re-stamp stable.
  bots_value="[$(printf '%s\n' "$bots_answer" | awk -F',' '{
    out = ""
    for (i = 1; i <= NF; i++) {
      item = $i
      gsub(/^[ \t]+|[ \t]+$/, "", item)
      gsub(/^["'\'']|["'\'']$/, "", item)
      # A quote or backslash cannot be part of a legitimate bot handle, and
      # inside a double-quoted flow item either would corrupt the whole list
      # the way the scalar helpers now refuse to — drop them rather than
      # stamp unloadable YAML (CodeRabbit on #87).
      gsub(/["\\]/, "", item)
      if (item == "") continue
      out = out (out == "" ? "" : ", ") "\"" item "\""
    }
    print out
  }')]"
fi
set_field "review:" "" "^  bots:" "$bots_value"

# ── seed narrative docs and entry points from templates ──────────────────
# Rendered when the target is MISSING, or its FIRST LINE opens an HTML comment
# beginning with either marker — see `_seedable`.
# The old "seed only if absent" guard could never fire: the kit ships these
# files, so a copy-in / template-clone always landed them first and every
# adopter was left with an unrendered skeleton.

render_engine_dir="$(get_field "paths:" "" "^  engines:")"
[ -n "$render_engine_dir" ] || render_engine_dir="scripts"
engines_dir="$render_engine_dir"
if [ -n "$tracker_url" ]; then
  render_tracker_url="$tracker_url"
else
  render_tracker_url="set \`tracker.url\` in \`$CONFIG_FILE\`"
fi

handoff_path="$(get_field "paths:" "" "^  handoff:")"
[ -n "$handoff_path" ] || handoff_path="docs/handoff.md"
handoff_history_path="$(get_field "paths:" "" "^  handoff_history:")"
[ -n "$handoff_history_path" ] || handoff_history_path="docs/handoff-history.md"
friction_path="$(get_field "paths:" "" "^  friction_log:")"
[ -n "$friction_path" ] || friction_path="docs/friction-log.md"
friction_archive_path="$(get_field "paths:" "" "^  friction_log_archive:")"
[ -n "$friction_archive_path" ] || friction_archive_path="docs/friction-log-archive.md"

# Cross-links inside the rendered docs must point at the CONFIGURED paths, not
# the kit's default filenames — an adopter who repointed paths.handoff_history
# would otherwise ship a doc whose "older entries live in …" link 404s. When the
# two docs are siblings (the common case) a bare filename is the correct relative
# link; otherwise fall back to the repo-relative path.
_doc_link() {
  # _doc_link <from-path> <to-path>
  if [ "$(dirname "$1")" = "$(dirname "$2")" ]; then
    basename "$2"
  else
    printf '%s\n' "$2"
  fi
}
render_handoff_history_link="$(_doc_link "$handoff_path" "$handoff_history_path")"
render_handoff_link="$(_doc_link "$handoff_history_path" "$handoff_path")"
render_friction_archive_link="$(_doc_link "$friction_path" "$friction_archive_path")"
# AGENTS.md renders at the repo root, so its handoff link is the repo-relative
# configured path — the sibling-relative `_doc_link` forms above would 404 from
# there whenever the handoff lives in a subdirectory (the default).
render_handoff_path="$handoff_path"
render_protected_branch="$branch"
[ -n "$render_protected_branch" ] || render_protected_branch="main"

seed_doc "handoff" "$handoff_path"
seed_doc "handoff-history" "$handoff_history_path"
seed_doc "friction-log" "$friction_path"
seed_doc "friction-log-archive" "$friction_archive_path"
# The two runtime entry points (#92). AGENTS.md holds the contract; CLAUDE.md is
# a thin binding that imports it, because once a CLAUDE.md exists Claude Code
# reads it INSTEAD OF AGENTS.md by default, and its `@path` import expands into
# context at session start. So one
# file states the contract and both runtimes load it in full — the alternative,
# a copy of the contract per runtime, is the fork `safety-critical-changes.md`
# forbids and `#273` is filed about.
#
# Both are seeded, and both are reached by the kit-own marker rather than by
# absence — see KIT_OWN_MARKER. An adopter's own file carries neither marker and
# is never touched; unlike an engine, the rendered files are theirs to extend.
seed_doc "AGENTS" "AGENTS.md"
seed_doc "CLAUDE" "CLAUDE.md"

# A CLAUDE.md the adopter was already using is left untouched, which is correct —
# but then nothing pulls AGENTS.md into a Claude session, and the two runtimes
# read different contracts. That is the exact divergence this pair exists to
# prevent, reached through the guard that protects their file. Report it; never
# edit their file to fix it.
if [ -f CLAUDE.md ] && ! _imports_agents_md CLAUDE.md; then
  echo "note: CLAUDE.md does not import AGENTS.md, and Claude Code reads CLAUDE.md only."
  echo "      Add a line '@AGENTS.md' near its top so both runtimes read one contract."
fi

# ── .gitignore: state sandbox paths ───────────────────────────────────────

touch .gitignore
add_ignore_line() {
  entry="$1"
  if ! grep -qxF "$entry" .gitignore 2>/dev/null; then
    # Append a newline first when the file does not end in one, or the new entry
    # concatenates onto the last line and silently un-ignores it: a .gitignore
    # ending `.env` (no newline) became `.envstate/`, so `.env` stopped being
    # ignored by the very helper that exists for secret hygiene (panel).
    if [ -s .gitignore ] && [ "$(tail -c 1 .gitignore | wc -l)" -eq 0 ]; then
      printf '\n' >> .gitignore
    fi
    printf '%s\n' "$entry" >> .gitignore
    echo "added '$entry' to .gitignore"
  fi
}
# Two kinds of line end up in an adopter's .gitignore, and only one of them may
# be imposed (#385).
#
#   add_ignore_line        — HYGIENE. Its absence leaks something: an operator id
#                            in config/*.local.yaml, a personal allow-list in
#                            .claude/settings.local.json, a literal token in
#                            .mcp.json.
#                            Append-only and always-wins is the RIGHT shape there:
#                            a later rule beating an adopter's earlier one is the
#                            point, because no adopter benefits from a leak.
#   add_policy_ignore_line — POLICY. It asserts "this path is derived scratch."
#                            That is a belief about the adopter's repo, and an
#                            adopter may hold the opposite one. Append-only is the
#                            WRONG shape here: because later rules win, no
#                            ordering or negation the adopter writes can defend
#                            against it, so an imposed policy line is unappealable.
#
# The policy variant therefore refuses to write when the repo disagrees with it,
# and says so. Two forms of disagreement, both read from the repo rather than
# asked about:
#   1. the adopter TRACKS files the entry would ignore. Git ignores only
#      untracked paths, so the damage would be silent and would hit only NEW
#      files — the shape that cost cs-toolkit its committed report artifacts.
#   2. .gitignore already carries a rule about that path. An adopter with rules
#      for it has a policy; ours goes last and would overrule theirs.
_ignore_pattern_matches_tracked_files() {
  # Tracked paths the candidate pattern would ignore, asked of git's own matcher
  # rather than re-implemented in sh. `--exclude` applies the pattern as if it
  # were a .gitignore line at the repo root, `-c -i` lists the CACHED files it
  # matches — exactly "what would this line newly hide?".
  git rev-parse --git-dir >/dev/null 2>&1 || return 1
  [ -n "$(git ls-files --cached --ignored --exclude="$1" 2>/dev/null | head -n 1)" ]
}

_ignore_rule_exists_for() {
  # Does .gitignore already rule on this path? Compare NORMALISED forms so the
  # anchoring an adopter chose does not decide the answer: `/reports/`,
  # `reports/`, `**/reports/**` and `!**/reports/*_latest.*` are all rules about
  # `reports`. Prefix-matching on a path component is what catches the last one —
  # a repo whose only reports rules are negations still has a policy.
  #
  # `\r` is trimmed alongside the blanks. A Windows-authored .gitignore ends its
  # lines with one; git trims it and honours the rule, and without this the
  # surviving `\r` defeated BOTH branches for a bare pattern (`reports\r`
  # normalises to neither `reports` nor a `reports/` prefix). The cost was a
  # redundant appended line rather than a lost file — the tracked-file guard
  # asks git directly and was never affected — but a check that silently stops
  # seeing a rule on one platform is the wrong kind of quiet (panel,
  # adversarial lens). Kept out here because the awk program is a single-quoted
  # shell string and an apostrophe inside it ends the string (#383's lesson,
  # rediscovered by writing this comment in there first).
  awk -v entry="$1" '
    function norm(p) {
      sub(/^!/, "", p); sub(/^\*\*\//, "", p); sub(/^\//, "", p)
      sub(/\/\*\*$/, "", p); sub(/\/$/, "", p)
      return p
    }
    BEGIN { want = norm(entry); found = 0 }
    {
      line = $0
      sub(/^[ \t]+/, "", line); sub(/[ \t\r]+$/, "", line)
      if (line == "" || line ~ /^#/) next
      have = norm(line)
      if (have == want || index(have, want "/") == 1) found = 1
    }
    END { exit(found ? 0 : 1) }
  ' .gitignore
}

add_policy_ignore_line() {
  entry="$1"
  what="$2"
  grep -qxF "$entry" .gitignore 2>/dev/null && return 0
  # An entry this run wants ANCHORED, sitting there unanchored, is the kit's own
  # older line rather than the adopter's policy — a repo seeded before #385. Say
  # which it is: reporting it as "your existing policy" and then, in a second
  # note, as "our historical debris" is two answers to one question (panel,
  # correctness lens). The guards cannot help here either way — the entry is
  # already present, and .gitignore is adopter-owned, so the kit explains and
  # edits nothing.
  case "$entry" in
    /*)
      # Leading blanks tolerated: `_ignore_rule_exists_for` below trims them, so
      # an indented legacy line would otherwise skip this branch and be reported
      # as the adopter's own policy — the two messages swapped, for a file that
      # is edited by hand and sometimes indented (panel, adversarial lens).
      if grep -qE "^[[:space:]]*$(printf '%s' "${entry#/}" | sed 's/[.[\*^$\/]/\\&/g')[[:space:]]*$" .gitignore 2>/dev/null; then
        echo "note: .gitignore carries an unanchored '${entry#/}' line, seeded by an older"
        echo "      init.sh — so '$entry' was NOT added ($what). The unanchored form ignores"
        echo "      a directory of that name at ANY depth, and git does not descend into an"
        echo "      excluded directory, so '!**/…' negations below it are inert (#385)."
        echo "      If only the kit's own <repo-root>${entry} was meant, change that line to"
        echo "      '$entry' — the kit will not edit your .gitignore for you."
        return 0
      fi
      ;;
  esac
  if _ignore_rule_exists_for "$entry"; then
    echo "note: .gitignore already rules on '$entry' — NOT added ($what)."
    echo "      An existing rule is a policy, and the kit's line would go last and win."
    return 0
  fi
  if _ignore_pattern_matches_tracked_files "$entry"; then
    echo "note: this repo tracks files that '$entry' would ignore — NOT added ($what)."
    echo "      Git ignores only untracked paths, so adding it would silently stop"
    echo "      NEW files there from being committable while the tracked ones kept"
    echo "      working. Add it yourself if that directory is the kit's, not yours."
    return 0
  fi
  add_ignore_line "$entry"
}

# ANCHORED for the same reason `/reports/` is, and the panel is why it is here:
# the tracked-files guard alone only sees what is ALREADY committed, so an
# unanchored `state/` still silently swallows a `src/state/` a JS repo creates
# LATER — demonstrated live, `git add -A` skipping the new file with no output.
# The kit's own state root is always <repo-root>/state (scripts/lib/state_paths
# resolves `$DEVKIT_ROOT/state` or `<repo-root>/state`, never a nested one), so
# the anchor costs nothing there.
#
# The one shape it stops covering is a lane sandbox parked INSIDE the repo —
# `dev_session.sh` puts sessions beside the repo by default, and an operator who
# repoints `$DEVKIT_SESSIONS_DIR` inward already has that directory's `wt/` and
# `activate` untracked and unignored, so this makes an existing partial
# situation honest rather than creating one. The `.devkit_state_root` marker
# below stays unanchored precisely because it is written AT a lane worktree
# root, wherever that is.
add_policy_ignore_line "/state/" "the state sandbox"
add_policy_ignore_line ".devkit_state_root" "the sandbox marker"
# A runtime that isolates review lenses by worktree may place one here. The
# "No writes in the tree you were given" contract item of fallback-review-panel.md
# forbids a lens from writing inside a tree it
# did not create, so this is not lens scratch — it is somebody else's tree, and
# either way it must never be committed back into the repo.
add_policy_ignore_line ".claude/worktrees/" "isolated review-lens worktrees"
# Staged writes from scripts/lib/atomic_write.py, which publishes a narrative doc
# by renaming a temp over it rather than truncating it (#164). The module removes
# its own temp on every path it controls, but SIGKILL runs no handler — and the
# debris lands beside the living handoff, which is where wrap-up stages files.
add_policy_ignore_line "*.devkit-tmp" "atomic-write debris"
# Pipeline reports (triage proposals, systemize digests) are derived scratch from
# the same runs that write state/, and the kit's workflows commit only the
# doc/skill/config paths they edited — never reports/.
#
# ANCHORED, and conditional, because that premise is the kit's and not every
# adopter's (#385). Unanchored, `reports/` matches a `reports` directory at any
# depth: cs-toolkit commits dated artifacts under `domains/*/reports/` behind a
# scheme of `!**/reports/…` negations, and every one of them goes inert once the
# parent directory is excluded, since git does not descend into an excluded
# directory. Count them yourself if you need the size —
# `git ls-files -- '*/reports/*' | wc -l` in that repo — rather than trusting a
# figure here: an earlier draft of this comment carried one, a review lens
# measured it against the live repo and it was already wrong.
#
# The kit's own reports land at <repo-root>/reports, so `/reports/` says what
# the kit actually means.
add_policy_ignore_line "/reports/" "the kit's derived pipeline reports"
# The local config overlay. kitconfig.load_config() merges it over
# config/dev-model.yaml per leaf, so it is where a value that must not enter git
# lives — the operator id an approval DM targets, a tracker team id. This line is
# the whole protection: .gitignore is adopter-owned, so without seeding it here an
# adopter following docs/getting-started.md would write an identity into a tracked
# path while every doc told them it was ignored (panel, adversarial lens).
add_ignore_line "config/*.local.yaml"
# Claude Code's per-checkout settings overlay: one operator's own permission
# grants and, where they set any, environment values. Nothing in the repository
# kept it out of git: it stayed untracked only where the operator's GLOBAL
# ignore file happened to name it, which a second machine, a collaborator or a
# cloud session does not share. Hygiene rather than policy, because what its
# absence costs is a leak: one `git add -A` commits a personal allow-list.
# Seeded whether or not the file exists yet, since the client writes it the
# first time an operator answers "always allow". A repository that already
# TRACKS the file is unaffected, because git ignores only untracked paths.
add_ignore_line ".claude/settings.local.json"
# dev_session.sh copies a repo-root .mcp.json into each lane worktree so lanes
# inherit MCP access. If yours holds literal credentials rather than ${ENV}
# references, that copy must never be committable from a lane.
if [ -f .mcp.json ] && grep -qE '"(.*_)?(TOKEN|SECRET|KEY|PASSWORD|AUTHORIZATION)" *: *"[^$]' .mcp.json 2>/dev/null; then
  add_ignore_line ".mcp.json"
  echo "note: .mcp.json appears to hold literal credentials — added to .gitignore." >&2
  echo "      Prefer \${ENV_VAR} references so it can stay tracked." >&2
fi

# ── git hooks ────────────────────────────────────────────────────────────

install_hooks
register_pr_hook
register_budget_hooks
register_cockpit_permissions

# ── done ───────────────────────────────────────────────────────────────

echo ""
echo "agentic-dev-kit is bootstrapped (kit schema v2)."
echo "Review config/dev-model.yaml for any remaining values (paths, doc_budgets,"
echo "models, systemize, review.fallback_panel.lenses) and edit to taste."
echo "review.safety_critical_paths, if present, lists only the kit's own gate files:"
echo "add yours (send, destructive and kill/recovery paths) or delete the key, which"
echo "keeps every PR at the two-lens fallback review (#930)."
echo ""
# The per-file `left untouched (--no-clobber):` lines are printed where the
# decision happens, hundreds of lines of output earlier. Repeat them here: the
# operator has to ACT on this list — each path is a file the run deliberately
# did not finish — and a notice they scrolled past is one they did not get.
if [ -n "$NO_CLOBBER_SKIPPED" ]; then
  echo "--no-clobber left these existing files untouched:"
  # `|| continue` rather than `&& echo`: a while loop's exit status is its last
  # iteration's, so an `&&` chain whose test fails on the final read makes the
  # loop — and the pipeline — exit non-zero, and `set -eu` (line 20) then aborts
  # the script HERE. That kills the run after printing the list of files needing
  # action and before the four echoes below explaining the action, which is the
  # only part the operator cannot reconstruct. No empty entry can reach the
  # variable today (`seed_doc` returns early on an empty target), so this is
  # hardening, not a live-bug fix — but the guard is in a distant function and
  # the failure is silent (#397).
  printf '%s' "$NO_CLOBBER_SKIPPED" | while IFS= read -r _skipped; do
    [ -n "$_skipped" ] || continue
    echo "  $_skipped"
  done
  echo ""
  echo "Each carries a kit marker on line 1, which is how the kit says it MAY own"
  echo "a file — not that the file is still the kit's. Open each one: if it is an"
  echo "unrendered skeleton, delete it and re-run to have it seeded; if it holds"
  echo "your own content, delete line 1 to claim it permanently."
  echo ""
fi
echo "Upgrading later: pull the new kit files, then re-run ./init.sh — it"
echo "migrates an older config forward in place and never touches a narrative"
echo "doc that is actually in use."
echo ""
case "$runtime" in
  codex) echo "You're set — invoke \$session-start next." ;;
  claude) echo "You're set — run /session-start next." ;;
  *) echo "You're set — invoke the session-start workflow in your agent runtime next." ;;
esac
