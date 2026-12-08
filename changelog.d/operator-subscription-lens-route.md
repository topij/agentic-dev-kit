## Fallback panel: an opt-in subscription route for the operator's own pull requests

ADDED: `review.fallback_panel.subscription_route.operator_logins`, shipped empty.
While it is empty nothing changes. When it names logins, a pull request whose author
is one of them may have its fallback lenses run as subagents in the operator's own
session, with no credential-free boundary. To qualify, the author must be a user
account with `OWNER`, `MEMBER` or `COLLABORATOR` association, and the head must be in
the base repository. The list is read as committed at the pull request's base. The
untracked `config/dev-model.local.yaml` may also set it: the key is overlayable.

ADDED: `pr_watch.py --record-review ... --route subscription`. It refuses a pull
request that does not qualify. The receipt and its disposition comment record
`boundary: none (operator-authored, subscription)`, and a composed delta carries
that boundary forward. The poll report gains `review_evidence.boundary`,
`review_evidence.route_problem` and a top-level `subscription_route`
(`{qualifies, problem}`), which the cockpit reads before dispatching route lenses.
Every poll now checks the route. While it is off, that check costs one local
`git show` of the config at the base, plus a config load when a local overlay
exists. While it is on, it adds one forge read. A receipt that records the route is evidence only
while the pull request still qualifies, which every poll checks again. A
`boundary` value other than the one the engine writes makes composed coverage
invalid.

ADDED: `panel_prompt.py --route subscription --pr <N>` renders the route's rules
into a lens or verifier prompt in place of the credential-free runner instruction.
It checks the same eligibility first and refuses a pull request that does not
qualify, or a `--head` the forge does not report as that pull request's head. It
also refuses without `--pr`, and with `--launch` or
`--agent-definition`. For that check, `panel_prompt.py` now imports `pr_watch.py`,
and `kit_doctor.py` reports `pr_watch.py` as its dependency. An installation that
took `panel_prompt.py` without `pr_watch.py` must install `pr_watch.py` too.

CHANGED: when no boundary is configured but the login list is filled,
`kit_doctor.py`'s `lens_boundary_problem` also names those logins as able to use
the route.

CHANGED: the generated Claude lens definitions allow Bash on the subscription route
when the launch prompt names it. Their text changes, so the doctor reports existing
definitions as stale: regenerate them with `panel_prompt.py --agent-definition`.

`init.sh` adds `review.fallback_panel` only to a config that lacks the whole
block. An existing adopter therefore does not get `subscription_route`, and the
route stays off. To opt in, add this under `review.fallback_panel:` by hand:

```yaml
    subscription_route:
      operator_logins: []
```

Then add the operator's forge login to the list. The kit's
`fallback-review-panel.md`, *Operator subscription route*, lists the risks you
accept by doing so. An adopter that does not opt in has nothing to do.
