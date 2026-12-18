## systemize: disposition lines are read through one CommonMark fence scanner

CHANGED (new required file): `post-merge-systemize`'s digest engine and
`archive_plan_sessions.py` now import `lib/markdown_fences.py`. Copy it beside your
other engine libraries (`<paths.engines>/lib/`) together with the new engine copies,
or both fail on import.

CHANGED (report shape): which disposition lines the digest reads follows CommonMark
more closely for the cases #1171 lists, and differs where `post-merge-systemize.md` Step 1 says. A digest built by an older kit can disagree with
`digest_merged_prs.py --verify` on the same comments.

- Newly not read: a line after a closing fence indented more than three spaces past the
  opener's content column (the fence is still open); a line after a fence line left of a
  list item fence's content column, which ends that fence and opens its own; a line in a
  fence behind a nested list marker.
- Newly read: a line after a fence whose opening line holds `<!--`, after `<!-->` or
  `<!--->`, and after ` ``` ` text that follows a `-->`; and a list item fence's lines
  from the first non-blank line left of its content column, which ends it as CommonMark
  ends the item, unless that line opens a fence or comment.
- Unchanged: a line indented four or more spaces is read (it is not taken as indented
  code), a fence indented that far from the line's start opens nothing, and a fence
  after a list marker opens however many spaces precede it.

Do nothing for the comments `pr_watch.py --record-review --disposition` posts with
findings as unindented lines. `archive_plan_sessions.py` reads documents as before.
