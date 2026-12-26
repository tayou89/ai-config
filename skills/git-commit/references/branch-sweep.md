# Branch sweep

Read from the `git-commit` skill, section 9, before deleting a branch by hand or explaining which branches the sweep deletes.

`pr-merge.py` runs `~/.claude/scripts/branch_sweep.py` after each merge in a process of its own, so a failed sweep never fails the merge (user decision, 2026-11-29): it deletes this computer's branches that no session uses once their work is merged, or once they have sat for an hour with no commits of their own, after writing a restore list to `branch-sweep/` in the repository's Git folder; the script's description lists what it keeps. By hand it deletes only a preview the user saw: save it with `--save-preview <file>`, show the list, then run `--apply --from-preview <file>`, adding `--remote` only when the user asks for GitHub's branches.
