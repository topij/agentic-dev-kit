## `kit_doctor` names a lens panel that has no credential-free boundary

ADDED (report shape): `kit_doctor.py --json` gains `lens_boundary_problem`. It is null
when `review.fallback_panel.lenses` is empty, or when a boundary is configured: an
absolute `worker_launcher.claude`, or an empty one with a `host_sandbox` that names
`claude_version`, `read_paths` and `command_dirs`. Otherwise it says which keys are
missing. The text report prints it as a `⚠ lens boundary:` line. It is advisory and does
not change the exit status.

If your doctor prints that line, definitions generated at this kit version leave your
fallback panel unavailable: each grants Bash only and stops before its first command.
Configure one boundary before you regenerate them or rely on the panel. `upgrade.md` now asks the operator before regenerating
lens definitions for a config with neither boundary.
