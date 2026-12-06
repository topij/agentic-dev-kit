## lane_usage: a lane directory it cannot list is reported, and `--strict` fails on it

CHANGED — report shape and gate semantics: Refresh `lane_usage.py` and the shared
`parallel.md`. Receipt discovery used a wildcard scan, which skips a lane directory it
cannot list without a word, so the report looked complete with that lane missing and
`--strict` could exit 0. The `--json` report now carries `unlisted_dirs`, a list of
`{path, reason}` for every directory that could not be listed (the sessions directory
itself included), and the text report names them under `incomplete:`. `--strict` now
exits 1 when that list is not empty, as well as when no lane had usage. A consumer
that reads the report must accept the new key; a CI step running `--strict` over a
directory it cannot fully list now fails where it used to pass.
