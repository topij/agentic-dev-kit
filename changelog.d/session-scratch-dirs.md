## Recorded scratch folders in session cleanup

ADDED: `session_cleanup.py allocate-scratch <session> --root <expanded-root>` creates
and records a folder for a session's own clones, logs and test output. Retire it with
`seal`, `preview` and `apply --round <receipt-id>`, the same as a review round. It does
not wait for an unretired review round, and does not count as one in the next
`allocate`; an interrupted retirement still refuses every allocation in that inventory.
Sealing a whole inventory refuses while one of its scratch folders has no seal of its
own. See *Allocate a folder for scratch* in `docs/agentic-dev-kit/session-cleanup.md`.

A consumer that reads `session.json` must accept entries in `rounds` with
`"scratch": true`. Their receipt's `head` is forty zeros, not a reviewed commit. If you
do not read that file, there is nothing to do.
