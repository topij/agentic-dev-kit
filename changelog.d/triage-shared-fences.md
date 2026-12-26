## triage: the friction inbox and tracker read-backs use the shared fence scanner

CHANGED (new required file): `lib/triage/inbox.py` and `lib/triage/model.py` now import
`lib/markdown_fences.py`, and need the copy whose `Scanner` takes `comments`. Copy it
beside your other engine libraries (`<paths.engines>/lib/`) together with the triage
engine, or triage fails.

CHANGED (which entries are candidates): an entry after a fence opened behind a list
marker (`` - ``` ``) is its own candidate. Before, the closing line was read as a new
opener, and the next entry was swallowed into the one before it.

CHANGED (when a tracker read-back matches): code in a list item's fence must match
exactly, and text after that fence is compared as text. A backtick in a backtick
fence's info string opens no fence, and only spaces and tabs may follow a closing fence.

**Before upgrading,** look at the inbox your last triage session froze (`frozen_snapshot`
in the triage state file, open or completed). If it holds a fence opened behind a list
marker with an entry after it, the new engine reads it differently: every entry,
`recover` included, holds with `frozen snapshot candidate index mismatch` or a held
recovery, and calls no tracker. With the old engine, finish that session, take the
marker off the fence's line in the inbox, and start one more session, which retires the
old state. If you have already upgraded, put the old engine back to do this. A state
frozen from any other inbox stays valid.
