## Wrap-up is not complete while something the session created has no owner

CHANGED: `wrap-up.md` has a new outcome precedence row,
`created-paths-not-accounted-for`, which gives `incomplete-resumable`, and the outcome
table's `incomplete-resumable` row covers that case. A closing run looks at the
session's own cleanup inventories, its own scratchpad and every other path it recorded.
A review round, clone, test output or worktree that is still there must name the open
pull request, issue or workstream that needs it, and what ends that need. A check that
could not be done gives the same outcome. The steps are *Name an owner for what is left*
in `session-cleanup.md`.

If you pin the precedence table, add the new row. If you pin the outcome table, take the
new text of its `incomplete-resumable` row. A wrap-up that used to report success can now
report `incomplete-resumable`. Nothing new is deleted, and the engines are unchanged.
