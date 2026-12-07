## The config reader refuses a local overlay that Git tracks

BREAKING (gate semantics): Refresh `lib/kitconfig.py` and `pr_watch.py`. `load_config()` now refuses,
with a `ValueError`, to apply `config/dev-model.local.yaml` when Git's index holds it
in any letter case of its path, committed or staged in the default index. The overlay can set
`systemize.operator_logins`, and a committed one would set it for every checkout of
its branch. Until now the only guard was `test_kitconfig.py`, which an adopter can
decline. The loader runs two Git reads (`rev-parse` and `ls-files`), only when an overlay file exists. A
directory outside any Git repository tracks nothing, so the overlay applies there. A
Git read that fails for another reason, a repository Git cannot read (a gitfile whose
gitdir is missing, or a `.git` directory that is not empty or cannot be listed), or a missing
`git` refuses the overlay rather than applying it unchecked. If every engine now stops with `local config overlay is
tracked by Git`, run `git rm --cached config/dev-model.local.yaml`, keep
`config/*.local.yaml` in `.gitignore`, and commit that removal.
`pr_watch.py` then warns and reads the review policy from the tracked file alone,
rather than falling back to its built-in defaults.
