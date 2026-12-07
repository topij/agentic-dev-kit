## panel_prompt.py --launch: the review rules come from the trusted installation

CHANGED: `--launch` used to read the lens roster and focus from the checkout under
review's `config/dev-model.yaml`, and the lens and verifier contracts and the narrative
preflight section from its `docs/agentic-dev-kit/fallback-review-panel.md`. Without
`--base` or `--base-branch` it also resolved the base from that config's
`vcs.protected_branch`. A pull request that changed them changed the rules its own
review ran under. It now reads all of them from the trusted installation, the
deployment that owns the running engine, which already supplied the worker launcher
and compute. The scratch settings and the narrative preflight checker still come
from the checkout under review; pass `--preflight-rev` to pin the checker elsewhere.

The trusted installation must hold `docs/agentic-dev-kit/fallback-review-panel.md`
and list every lens you launch under `review.fallback_panel.lenses`. `--launch`
refuses a lens its roster lacks, as the plain prompt does for the candidate's. The
prompt without `--launch` is unchanged.
