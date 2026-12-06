## Triage: a restart refuses a checkout whose inbox is not on the protected branch

CHANGED: `new` from a `recovered-safe-to-restart` (or `test-recovered-safe-to-restart`)
receipt used to draft whatever the invoking checkout's friction log held. The receipt
proves the earlier sweep on `refs/remotes/origin/<protected>`, not in that checkout, so
a checkout still behind the sweep drafted, and could file, the blocks the sweep had
already filed. The restart now stops `operator-held`, before it reserves anything and
with the receipt unchanged, when the checkout's friction log holds a block the friction
log at the recorded protected head lacks. Bring the checkout up to the protected branch
(or merge the local blocks first) and run `new` again. A checkout that is only behind,
holding no block the head lacks, restarts as before. Other drafts are unchanged.
