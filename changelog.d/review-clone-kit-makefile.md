## Writable-clone review tests skip on an install baseline

CHANGED: the five writable-clone review tests in `test_panel_prompt.py`
(`test_copying_linked_gitfile_shares_refs_worktree_admin_and_hooks` and the four
`test_documented_writable_clone_preserves_handed_git_administration` cases) copy the
repository root's `Makefile` and run its `install-hooks` target. In your repository that
`Makefile` is your own, so the tests failed whenever your target differs from the kit's.
They now skip in a tree that carries a recorded install baseline (`kit_commit` in
`kit-manifest.json`). Refresh `scripts/tests/test_panel_prompt.py`; if you patched
`_review_copy_source` locally to skip, drop the patch.
