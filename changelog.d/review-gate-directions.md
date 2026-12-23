## Review gate: a recorded LOW is refused on a safety-critical pull request

BREAKING: `pr_watch.py --record-review` exits 2, posts nothing and writes no receipt when
its `--disposition` takes the record route for a finding (a typed line whose route opens
`recorded` or `record route`) and the pull request's computed review class is not
`standard`. The message names each finding. Repair the finding, or defer it by ticket and
open its route with the ticket. The whole text is searched, so a quoted line and one in a
fence count too: describe an earlier round's line in other words. On the same pull requests
it also refuses a `--disposition` that holds `<!--`, with or without a record, because an
HTML comment can hide one: name the marker in words. A pull request the engine cannot class
counts as safety-critical, so in a repository that declares no
`review.safety_critical_paths` both refusals apply to every pull request: declare the list,
or ticket.

CHANGED: `pr_watch.py` and `lib/systemize/normalize.py` import the new
`lib/disposition_lines.py`. Copy it into your `lib/` when you take either file. Without it
`--record-review --disposition` fails on a pull request that owes two lenses, and the
systemize digest engine fails on import.

CHANGED (config keys): the shipped `review.safety_critical_paths` adds
`scripts/lib/disposition_lines.py` and `scripts/devkit/lib/disposition_lines.py`, because
the refusal above rests on that file. When upgrading an existing installation, add the
installed path (`<engine-dir>/lib/disposition_lines.py`) to your own
`review.safety_critical_paths`, and to your runtime safety-critical bindings: the `paths:`
list of `.claude/rules/safety-critical-changes.md`, and the sentence in your `AGENTS.md`
that names these engines. The shipped `AGENTS.md` texts now name it there, and
`lib/merge_predicate.py` with it, which has been on the shipped list since it was added.

CHANGED: `panel_prompt.py --route subscription` emits the narrative preflight with uv's
`--offline` flag and names it as the route rule's one exception. When uv's cache lacks a
requirement the lens reports no preflight coverage; run the same command without
`--offline` yourself, which also fills the cache. Other routes are unchanged.

CHANGED: the refusal when the subscription route has no operator login says so when the
checkout is a linked worktree with no local overlay that reads another checkout's
receipts, and names that checkout. If you match on the old text ("is empty at the PR's
base and in the local overlay"), match on "the route is off" instead.
