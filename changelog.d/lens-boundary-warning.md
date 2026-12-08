## `kit_doctor` names a lens panel that has no credential-free boundary

ADDED (report shape): `kit_doctor.py --json` gains `lens_boundary_problem`. It is null
when `review.fallback_panel.lenses` is empty, or when a boundary is configured: an
absolute `worker_launcher.claude`, or an empty one with a `host_sandbox` that passes
these checks: macOS; a set `claude_version`; absolute `read_paths` and `command_dirs`,
each command directory under a read path; an absolute `control_root` listed in
`scratch.roots`, using only the `{uid}` and `{repo_slug}` placeholders; a positive
integer `max_control_path_bytes`. Otherwise it names the first setting that fails.
These are a subset of what `panel_prompt.py --launch` refuses, so a null value does not
promise a launch will pass. The text
report prints it as a `⚠ lens boundary:` line. While it is set, the report's missing or
stale lens-definition remedy says to configure a boundary first. It is advisory and does
not change the exit status.

If your doctor prints that line, definitions generated at this kit version leave your
fallback panel unavailable: each grants Bash only and stops before its first command.
Configure one boundary before you regenerate them or rely on the panel. `upgrade.md` now asks the operator before regenerating
lens definitions for a config with neither boundary.
