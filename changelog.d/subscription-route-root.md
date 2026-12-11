## Fallback panel: `panel_prompt.py --route subscription` refuses a `--root` in another repository

CHANGED: `panel_prompt.py --route subscription --root <path>` now refuses unless
`<path>` is a checkout of the repository whose `pr_watch.py` runs the route check,
judged as one Git common directory. A linked worktree of that repository qualifies;
another repository, including a clone of it, is refused with exit 2 before any prompt
renders. Before, the check read the pull request and the operator logins in the
installed repository whatever `--root` named. If you assemble subscription-route
prompts with `--root` pointing at a separate clone, run the `panel_prompt.py` installed
in the repository under review, or pass a linked worktree of it.

`--head` is now resolved once, so the commit the route check qualified is the one the
prompt renders. Nothing to do for that.
