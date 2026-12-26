## triage: fences are read through the shared scanner

CHANGED (new required file, #1171): `lib/triage/inbox.py` and `lib/triage/model.py` now
import `lib/markdown_fences.py`, and need the copy whose `Scanner` takes `fences_only`.
Copy it beside your other engine libraries (`<paths.engines>/lib/`) together with the
triage engine, or triage fails. Triage reads the friction inbox, its archive and tracker
read-backs as before.
