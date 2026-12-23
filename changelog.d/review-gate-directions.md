## Review gate: a recorded LOW is refused on a safety-critical pull request

BREAKING: `pr_watch.py --record-review` exits 2, posts nothing and writes no receipt when
its `--disposition` takes the record route for a finding (a typed line whose route opens
`recorded` or `record route`) and the pull request's computed review class is not
`standard`. The message names each finding. A line inside a fence or an HTML comment
counts too: quote an earlier round's line with `>`. Repair the finding, or defer it by ticket and
open its route with the ticket. A pull request the engine cannot class counts as
safety-critical, so a repository that declares no `review.safety_critical_paths` can no
longer post a `recorded` line through `--record-review`: declare the list, or ticket.

CHANGED: `pr_watch.py` and `lib/systemize/normalize.py` import the new
`lib/disposition_lines.py`, which imports `lib/markdown_fences.py`. Copy both into your
`lib/` when you take either file. Without them `--record-review --disposition` fails on a
pull request that owes two lenses, and the systemize digest engine fails on import.

CHANGED: `panel_prompt.py --route subscription` emits the narrative preflight with uv's
`--offline` flag and names it as the route rule's one exception. When uv's cache lacks a
requirement the lens reports no preflight coverage; run the same command without
`--offline` yourself, which also fills the cache. Other routes are unchanged.

CHANGED: the refusal when the subscription route has no operator login says so when the
checkout is a linked worktree with no local overlay that reads another checkout's
receipts, and names that checkout. If you match on the old text ("is empty at the PR's
base and in the local overlay"), match on "the route is off" instead.
