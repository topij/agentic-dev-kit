## Tests: `test_kitconfig.py` no longer runs engines an adopter can decline

CHANGED: `test_kitconfig.py` held tests that ran `archive_plan_sessions.py` and
`check_doc_budget.py`, so installing it for the config overlay guards failed the suite
of an adopter that had declined either engine. The `archive_plan_sessions.py` test now
lives in `test_archive_plan_sessions.py`, and the `check_doc_budget.py` tests in a new
`test_check_doc_budget.py`.

What to do: if you declined `check_doc_budget.py`, decline
`scripts/tests/test_check_doc_budget.py` too. Nothing links a test file to its engine,
so the upgrade offers the new file as `new-upstream` even when the engine is declined,
and accepting it then fails your suite.
