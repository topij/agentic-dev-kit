## Wrap-up is not complete while something the session created has no owner

CHANGED: `wrap-up.md` has a new outcome precedence row, `created-path-without-owner`,
which gives `incomplete-resumable`. A closing run looks at the session's own cleanup
inventories, its own scratchpad and every other path it recorded. A review round,
clone, test output or worktree that is still there must name the open pull request,
issue or workstream that needs it, and what ends that need. The check is *Name an owner
for what is left* in `session-cleanup.md`.

If you pin wrap-up's outcome or precedence tables, or read its outcome, add the new
row. A wrap-up that used to report success can now report `incomplete-resumable`.
Nothing new is deleted, and the engines are unchanged.
