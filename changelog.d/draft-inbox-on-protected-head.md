## Triage: a restart refuses a checkout whose inbox is not on the protected branch

CHANGED: `new` from a `recovered-safe-to-restart` (or `test-recovered-safe-to-restart`)
receipt used to draft whatever the invoking checkout's friction log held. A receipt whose
action is `retire-terminal-invalid-state` or `retire-merged-sweep-state` proves the
earlier sweep on `refs/remotes/origin/<protected>`, not in that checkout, so a checkout
still behind the sweep drafted, and could file, the blocks the sweep had already filed.
A restart from such a receipt now stops `operator-held`, before it reserves anything and
with the receipt unchanged, when the checkout's friction log holds a block that the
friction log at the recorded protected head does not hold with the same bytes under the
same `## <date>` heading (the sweep's own rule), or when that friction log cannot be read
or parsed. A block runs to the next entry or heading, so a checkout behind the head by an
entry appended after one of its own can be refused too, as the sweep would refuse that
block after filing; one behind only by blocks that leave its own bytes intact restarts as
before. Bring the checkout up to the protected branch (or merge the local blocks first)
and run `new` again. A restart from an `abandon-invalid-state` receipt, which filed and
swept nothing, and every other draft are unchanged.
