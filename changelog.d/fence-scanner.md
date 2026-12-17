## systemize: disposition lines are read through one CommonMark fence scanner

CHANGED (new required file): `post-merge-systemize`'s digest engine and
`archive_plan_sessions.py` now import `lib/markdown_fences.py`. Copy it beside your
other engine libraries (`<paths.engines>/lib/`) together with the new engine copies,
or both fail on import.

CHANGED (report shape): which disposition lines the digest reads follows CommonMark
more closely (#1171). A digest built by an older kit can disagree with
`digest_merged_prs.py --verify` on the same comments.

- Newly not read: a line after a closing fence indented four or more spaces (the fence
  is still open), a line in a fence behind a nested list marker or indented within a list
  item, a line in an indented code block, and a line after a column-0 fence that follows
  a list item's unclosed fence.
- Newly read: a line after a fence whose opening line holds `<!--`, after `<!-->` or
  `<!--->`, after ` ``` ` text that follows a `-->`, and after a list item's unclosed
  fence once the item ends.

Do nothing for the comments `pr_watch.py --record-review --disposition` posts with
findings as unindented lines. `archive_plan_sessions.py` reads documents as before.
