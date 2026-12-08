## session_cleanup.py: an inventory loads again after a root is added to `scratch.roots`

CHANGED: an inventory whose recorded `scratch.roots` are all still configured is no
longer refused with `policy roots (stored …, current …)` when the current policy
adds a root. `list` reports it as available, and `preview`, `apply` and `reconcile`
accept it. Reordering the roots, or a duplicated recorded root, is no longer a
difference either. Removing, renaming or rewriting a recorded root still refuses
with the same reason, and so does a recorded `roots` value that is not a list of
strings.

CHANGED: such an inventory's authority stays its recorded roots. `allocate` refuses
a root added since the inventory was started (`review round root is not one of this
inventory's recorded scratch.roots`); start a new session to use it. `preview` and
`apply`, and their `--round` forms, refuse a round outside the recorded roots with
the same reason. Retirement's protection checks read the current, wider roots.

CHANGED: `reconcile` now accepts an inventory whose only other difference is an
added root, as well as its changed device number.

Inventories left unavailable by an earlier added root need no action: run `list`
and `preview` again, under the usual authorization.
