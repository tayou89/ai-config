---
name: git-commit
description: Review changes, write the commit message, and commit and push without asking through the claude-commit.py wrapper, then follow the repository's recorded workflow (task worktree, pull request, guarded merge, cleanup), stopping only when a check fails.
---

# Commit Workflow

All commits MUST go through `~/.claude/scripts/claude-commit.py`. Direct `git commit` is denied by a PreToolUse hook with no bypass. The wrapper enforces the full checklist (subject prefix, line-length, body-lines, bullet-count, internal-terms, amend check, staged-stat review, stage-matches-argv) automatically, so no step can be skipped.

Routine commits and pushes need no user approval (user decision, 2026-11-09): this skill's self-check, the wrapper, the shell guard, and a repository's pre-commit check stand where that approval was. Changes to rules, skills, hooks, and shared settings follow `rule-writing` "Changing the shared configuration" (section 5).

## 1. Repository Workflow

Follow the workflow the repository records in `.agent-workflow.json`, which names its mode, base branch, and required checks or check commands for the tools below (user decision, 2026-11-13):

- **Pull request with a guarded merge** (`pull-request`, personal repositories with a GitHub remote): commit on the task branch, push it, open the pull request with `pr-create`, and merge it only with `~/.claude/scripts/pr-merge.py`, which merges one pull request at a time per repository and only when its head contains the current base branch and every required check passed on that head. A missing, pending, cancelled, or skipped check is not a pass. Once the pull request is open, run `~/.claude/scripts/pr-merge.py --wait` as one background command: it waits for the required checks, brings a base that moved meanwhile into the head through GitHub's update-branch when that merges cleanly, waits for the checks again, and merges, stopping with the reasons on a conflict or a failed check. It re-runs once, by itself, a required check GitHub cancelled because no hosted runner took it, and only where every workflow of the repository runs on GitHub's own machines with read-only access and no key, as `workflow_rerun.py` checks (decision 2026-12-01). Before re-running any other failed or cancelled check, read its log and give the reason in the report, and when a failure nothing fixed passes on the re-run, record the test as unreliable in the project's notes (decision 2026-12-01). After the merge it fast-forwards the task branch from the pull request's own ref, and runs the branch sweep (section 9), which also deletes the merged branch on GitHub unless it came from another repository, moved after the merge, an open pull request uses it, or the base no longer records the pull-request workflow (user decision, 2026-12-06). That one background wait is the only exception to the app's instruction not to poll checks; scheduled wake-ups, Monitor, and repeated commands stay barred (user decision, 2026-11-17). Never push the base branch, merge with administrator rights, or enable auto-merge.
- **Local integration** (`local-integration`, a repository without a remote): commit on the task branch and integrate it with `~/.claude/scripts/local-integrate.py`, which merges it onto the current base in a temporary worktree, runs the check commands there, and moves the base only when they pass.
- **Direct commits** (`direct`): commit to the base branch in the original checkout as section 6a describes, holding the repository's lock for the whole write, check, and commit where its rules keep one; record it only as the user's choice for that repository, not because few sessions are open.
- **Team workflow** (`team`): follow the team's rules; the shell guard asks before every merge. Keep the file out of the team's repository by listing it in `.git/info/exclude`.

Where the repository records no workflow, the wrapper commits nothing (exit 11): ask the user which mode the repository uses, record it in `.agent-workflow.json` in the same task, and commit again (user decision, 2026-11-17). In a direct repository whose pushes start deploying, set `git config shellGuard.askBeforePush true` in the checkout and say so in the project's rules.

Switch a repository to the pull-request mode through a pull request of its own: until that pull request lands, the base still records the old mode, so `pr-merge.py` refuses it and the shell guard does not know the repository as guarded. Open it and wait for its required checks. Just before merging it, ask the sessions that still commit directly in that repository's original checkout to stop until it lands, since a direct commit that arrives during the merge means fetching and checking the switch again (checked 2026-11-20). Then merge it with `gh pr merge <number> --squash --match-head-commit <head>`. The shell guard asks once, and that answer is the user's approval to turn the gate on, so just before running it tell the user in plain words that this one switch changes how the base branch is protected, so one approval question will appear and approving it is all they need to do. Landing the switch as a direct commit instead skips the checks and still asks, when the base branch is pushed (checked 2026-11-18).

In the first two modes every writing task owns one worktree and one branch named `<prefix>/<topic>`. A session another session starts gets `use_worktree: true`; a session opened in the original checkout calls `EnterWorktree` before its first edit. Check that the worktree starts from the current `origin/<base>` and that no other task uses it. Each linked worktree has one owner session, recorded when it is made (`git worktree add`, `EnterWorktree`, or a worktree the app made for the session) or, for one made before owners were recorded, by the first session that writes there: only the owner commits there, and a hook refuses the writes of other sessions there that it can recognize (file tools, shell writes, Git, and programs not known to only read), so other sessions only read there (user decision, 2026-11-18). The hook does not see what a script does inside itself, so never run a writing script in another session's worktree. To pass a worktree on, its owner runs `python3 ~/.claude/scripts/folder_owner.py hand-over --to <session>`; a session taking over one runs `folder_owner.py take --from <session>`, and the hook asks the user while that session is open or its state is unknown, or when it left uncommitted changes. The original checkout stays read-only, and a hook refuses edits and Git commands that change it, except files Git ignores such as `claude-plans/`. Update a pushed task branch by merging the base into it, not by rebasing. Separate worktrees may change copies of the same file; agree overlapping behavior changes with the other task before integrating. Leave merged branches to the sweep rather than deleting them by hand (user decision, 2026-11-29). Never remove the Orca worktree you work in, since its terminal closes with it and cuts your last report (2026-11-26): say in your result line that it is merged and clean, and the session that started you removes it from outside after closing you.

Name a local tracking branch exactly as its remote branch (`git checkout -b feature/foo origin/feature/foo`), never shortened or prefix-stripped, unless the user asks otherwise, so pushes and pull requests stay unambiguous.

## 2. Review Changes (informational, before drafting message)

```bash
git status
git diff --stat
```

## 3. Code Review (before drafting message)

- **Logic errors/bugs**: race conditions, uninitialized vars, missing error handling
- **Commit scope**: no unrelated changes (test config, debug code, other features) mixed in
- **Security**: no hardcoded keys, tokens, passwords
- **Build artifact consistency**: if `.ts` changed with `.js`/`.js.map`, verify build output matches source
- **Build side effects**: check for unrelated file changes after `tsc` (LF/CRLF diffs etc). Restore unrelated changes with `git restore`. Exception: `tsbuildinfo` is always meaningful during TS migration.

Report: "Code review done — no issues" if clean. If issues found, fix those within the task, report each specifically, and ask the user only as section 5 says (user decision, 2026-11-18). Flag files that should be excluded.

## 3a. Release Commit Bundling

Before committing release preparation for a version (changelog, version manifest, lock snapshot), read [references/release-commits.md](references/release-commits.md): a release is one commit.

## 4. Commit Message Format

```
<Type>: <subject>

- <detail 1>
- <detail 2>
```

**Type** (capitalized): `Feat`, `Fix`, `Refactor`, `Chore`, `Merge`

**Subject**: English unless the project's rules choose another language (user decision, 2026-11-12), start with verb (add, fix, update, remove), no period, specific, **≤72 chars** (50 recommended).

**Body**: `- ` bullets in the subject's language after blank line. First bullet carries purpose (*why* + *what*). **3-5 bullets, ≤8 non-blank body lines, ≤72 chars/line**. Focus on context not visible from diff — delete bullets that restate the diff. **No internal terms**: write subject and body for a reader who has not seen the project's own documents, saying why the change was made rather than summarizing the changed document, and leave out internal shorthand (Step N, Phase N, Pattern N, document section numbers such as `0-16`, option or draft letters, session or tool nicknames) and the work's date or author, which git already records; the wrapper catches only the Step/Phase/Pattern forms and an upper-case document name followed by a section number (`HANDOFF 0-16`).

The wrapper rejects messages violating any of: type prefix, subject ≤72, line length ≤72, body lines 1-8, bullets 3-5, internal-term ban.

## 5. Self-Check Before Invoking Wrapper

Check on your own, in this order, and fix what fails before running the wrapper:

1. **Scope:** list each file you changed by name, from your own edits, never from `git status` output; leave out other sessions' changes and other topics, and in a shared checkout, when a file also holds another session's edits, commit only your own changes in it. The shell guard refuses a file list known only at run time. In a task worktree the owner commits the listed files whole. Inside a file Git cannot tell whose lines are whose, so in a shared checkout commit with `--own-lines` (6a), which stages only the lines your session's write record shows as yours; `python3 ~/.claude/scripts/session_writes.py report <file>...` lists the lines it would leave out.
2. **Secrets:** no `.env`, keys, or tokens. The wrapper refuses credential files and live-looking tokens on added lines.
3. **Checks:** type, lint, and test runs pass when code changed. Where a pre-commit check runs the whole test suite on the exact content being committed and stops the commit when it fails, as the shared configuration repository's does, do not run the whole suite again just before the wrapper, which repeated it for several minutes per commit (checked 2026-11-30); the checks a plan or review needs earlier stay, and a repository without such a check finishes its checks before committing.
4. **Message:** the rules in section 4, including those the wrapper cannot check (why rather than what, no shorthand a reader cannot decode).
5. **Large change:** when the staged change touches 200 or more lines outside documents and lock files, run a checklist review of the staged diff against this skill and `code-style` in a subagent at the checklist-review row of the model table (smaller model, high effort), fix what it finds, and pass `--reviewed`. The wrapper refuses a large change without it (exit 7). Pass `--reviewed` only after that review has run. A large commit is also an independent-review checkpoint (`agent-usage` section 7), so run that review too, without asking, unless an independent review already covered the change being committed (the same diff, or one that differs only by fixes for that review's findings or the user's revisions within its agreed scope), and never offer committing without a review as a choice (user decisions, 2026-11-18 and 2026-11-25).

Stop and ask the user only when a check fails and cannot be fixed within the task, or when the shell guard asks. When the wrapper refuses lines it cannot show as yours (exit 8: lines marked `?` or `!`, or listed as not this session's), do not ask in chat: if another session can commit its tangled lines first, message it and wait; otherwise rerun once with `--include-unrecorded <file>` for every file the refusal lists, and the shell guard's one dialog, which lists those lines, is the user's decision (user decisions, 2026-11-11 and 2026-11-16). If the user declines it, commit without that file and say so. When the wrapper refuses a task worktree this session does not own (exit 12), do not take it over to commit: tell its owner, or take it only as section 1 says. When it reports calls the folder hook could not match to the folder's owner there (exit 13), rerun once with `--accept-gaps`; the hook's one dialog, which lists them, is the user's decision, and an approved list is not asked again after a later failure. The owner's own calls there after it took the folder are not listed. When it says the gap record cannot be read, `--accept-gaps` cannot help, so tell the user. Rules, skills, hooks, and shared settings follow `rule-writing` "Changing the shared configuration"; committing, pushing, or installing them waives none of its review or asks (decision 2026-12-05).

After pushing, say in the closing message what was saved, in everyday words, and, when a commit left another session's changes in the same files out, that those changes are still in the files, uncommitted (user correction, 2026-11-18); give each commit's file count in the pull request or report, and the short hash only where a reader looks it up, such as a report or the session bulletin (user decision, 2026-11-17).

## 6. Run the Wrapper

```bash
~/.claude/scripts/claude-commit.py "$(cat <<'EOF'
<Type>: <subject>

- <bullet 1>
- <bullet 2>
- <bullet 3>
EOF
)" <file1> <file2> ...
```

For a large change, after the checklist review, add `--reviewed` before the message:

```bash
~/.claude/scripts/claude-commit.py --reviewed "<message>" <file1> ...
```

The wrapper counts the staged change only: on `--amend` that is the new part, so review the whole amended commit when a series of amends grows past the limit, and on a merge it is only what differs from Git's own automatic merge of the two sides, such as conflict resolutions and hand edits, since the merged branch's lines passed their checks there (user decision, 2026-11-17).

For amend:

```bash
~/.claude/scripts/claude-commit.py --amend "$(cat <<'EOF'
<updated message>
EOF
)" <file1> ...
```

In a shared checkout, add `--amend` to the 6a command instead. The wrapper rewrites only a commit this session made through it (section 7).

For merge / cherry-pick / other commits where the index is already prepared (re-staging would fail on deleted/renamed paths), use `--no-stage`:

```bash
~/.claude/scripts/claude-commit.py --no-stage "$(cat <<'EOF'
Merge: <subject>

- <bullet 1>
- <bullet 2>
- <bullet 3>
EOF
)"
```

`--no-stage` skips `git add` and commits the existing index as-is. File args are optional with `--no-stage`; when given, the wrapper still checks that only those files are staged. Stage that index only with the paths this commit should take, named one by one (`git add -A` and `git add .` also take unrelated changes), and check `git diff --cached --stat` before running the wrapper.

The wrapper checks the message, waits for this checkout's commit lock, stages exactly the listed files, enforces the scope, secret, and large-change checks of section 5, and commits; run it with a timeout long enough for the lock wait and the pre-commit check, or in the background. On `FAIL exit <n>`, read [references/wrapper-steps.md](references/wrapper-steps.md) for each step and exit code before retrying.

Right after a successful commit that completes a task from a plan, apply `code-plan` "After Each Commit" before anything else.

## 6a. Shared Checkout (several sessions in one folder)

Git's default index is shared by every session in the checkout: another session's commit can take what you staged, and if the index is left stale after your commit, its next commit silently reverts yours. So stage in a private index. It records file contents, not the commit it was read from, so one built before another session's commit holds that commit's files in their old state, and committing it reverts them. Record the commit you build from and pass it to the wrapper, which refuses when HEAD has moved since, like `git update-ref <ref> <new> <old>` and `git push --force-with-lease=<ref>:<expect>`:

```bash
git rev-parse HEAD
```

```bash
~/.claude/scripts/claude-commit.py --private-index --expect-head <base> --own-lines "<message>" <file1> <file2>
```

`<base>` is the full sha the first command printed. `--private-index` makes the wrapper stage in an index of its own read from `<base>`, remove it afterwards, and point the shared index's entries for your files at the new commit; it needs `--expect-head` and the file list. Keep the wrapper alone in that command: a command of nothing but reading programs and the wrapper takes no write-record snapshot, so it does not hold up other sessions' commits while the shell guard's dialog waits; where commit hooks may change files, the wrapper records only their run (user decision, 2026-11-17). A hand-built index (`GIT_INDEX_FILE` set, `git read-tree <base>`) still works, as with `--no-stage` for partial-file content, and then the wrapper requires `--expect-head` and the file list and afterwards points the shared index's entries for those files at the new commit, as `--private-index` does. Git cannot tell which session wrote a line, so a hook records every file this session writes (`scripts/session-writes-hook.py`), and `--own-lines` stages each file as `<base>` plus only the lines that record shows as yours; a change that came after one of your writes and that no other session's recorded writes lead to, such as a project hook rewriting your line or a person's edit, counts as not proven, so the wrapper asks about it instead of leaving it out (user decision, 2026-11-16). A project hook that rewrites the file after an Edit or Write, such as a formatter, has its change recorded as yours when its command runs through `python3 "$HOME/.claude/scripts/session-writes-hook.py" --around <hook command>`, unless another session's call overlapped it, so wrap such a hook when you set it up; an unwrapped one keeps asking (user decision, 2026-11-16). Without it, the wrapper refuses (exit 8) a staged file that holds lines the record does not show as yours, and lists them. Command writes that overlap another session's call count as possibly theirs, also when that call's snapshot failed (it moved a repository away, say); writes after the call ended do not, and neither do writes beside a command that cannot change working trees, which takes no snapshot (reading programs, git index work, a `git push` to network remotes in a repository without push hooks, `gh auth`, and gh commands that only show pull requests and runs; user decision, 2026-11-16), or after the result of a call that a hook or the user stopped before it ran. So change files other sessions also edit with Edit or Write rather than shell commands or scripts: an Edit or Write whose reported change explains its snapshots is yours whatever runs meanwhile. The wrapper also refuses your lines that change or split uncommitted lines the record does not show as yours, since they cannot be committed apart; if another session wrote them it can commit first, or the dialog decides (section 5). Add `--include-unrecorded <file>` for lines the record cannot show as yours; the shell guard lists them and asks the user, so do not ask in chat first. Keep `--no-stage` for an index that a merge or cherry-pick prepared. In a linked worktree a Claude session's commit reads the folder's owner instead (section 1): the owner commits whole files, since every change there is the task's whoever made it (Codex, a formatter, a person at a terminal there), and `--own-lines` and `--include-unrecorded` only print a note there (user decision, 2026-11-18).

A commit that lands after `<base>` on the same branch and leaves your files as they were needs nothing from you: the wrapper waits for it while it runs through the wrapper or an integration tool, rebuilds your private index on it (a hand-built one by Git's three-way index merge), and the pre-commit check runs once, on the tree that is committed. On exit 6 nothing was committed: another commit landed after `<base>` and changed a file you commit, or the index could not be rebuilt on it (another branch, `--amend`, or a path outside your files that both changed, in which case a hand-built index is left as you built it), and the wrapper names the commits and the files they share with yours. Take the new HEAD it names as `<base>` and run the wrapper again (with a hand-built index, rebuild it and any partial-file content from that commit first); show the user the staged diff again if a shared file changed. When the wrapper instead says your commit was not undone because another commit already sits on it, do not push; tell the user.

Then, as its own command before `git push` and never chained with it, run `git show --stat <sha>` for the commit the wrapper printed under `=== Done ===` (HEAD may already be another session's later commit) and confirm it has your subject and only your files; if your changes landed in someone else's commit, report it instead of rewriting pushed history.

When you take over another session's uncommitted changes to files in the original checkout, run `python3 ~/.claude/scripts/session_writes.py adopt --from <session> <file> ...` there before you edit them, with the session id the handover names (its `local_…` app id or its Claude Code id). That session's recorded writes to those files up to then count as yours; lines of any other session, and what that session writes later, stay theirs. The shell guard asks once when that session is not archived (user decision, 2026-11-17). In a task worktree take the folder instead, as section 1 says; `adopt` there does the same.

## 7. Amend Check

Before drafting a new commit, check `git log --oneline -3`. When the current changes continue your own previous commit (same file and purpose, filling its gaps, same plan or feature) and that commit is not pushed yet, amend it with `--amend` instead of adding a commit. Never amend a pushed commit or someone else's: rewriting pushed history needs a force push, which the shell guard asks the user about.

The wrapper enforces this, since sessions in one checkout commit as the same person and another session's commit can land seconds before yours: it lists each commit it makes for the session and refuses `--amend` (exit 9) unless HEAD is on that list and on no remote-tracking branch. `--expect-head` alone does not catch it, because a base read inside the amend command is that other commit. On exit 9 nothing was committed; commit the change as a new commit on top instead. A commit made outside a Claude session, or before the wrapper listed commits, cannot be amended through it either.

## 8. Push

Push once per task, after its last commit rather than after each commit, and run `git push` as a command of its own, not chained with the commit or other steps (user decision, 2026-11-09). A routine push, the current branch to its own remote, runs without asking (user decision, 2026-11-09). The shell guard still asks before force pushes, deletions, mirror and tag pushes, pushes to another remote or ref, and every push in a repository where `git config shellGuard.askBeforePush true` is set; if the user rejects it, stop and report. In a pull-request repository the shell guard asks before a push of the base branch. Where the hook is not installed, push routine pushes the same way and ask before the others yourself. On a push authentication failure, set up the SSH key or credential helper yourself.

## 9. Cleanup

Remove a task's worktree only with `~/.claude/scripts/worktree-cleanup.py`, after its last change is merged or the user abandons the task. The script refuses while the worktree holds uncommitted, untracked, or unlisted ignored files, while another process works in it, or while the branch has commits the merge did not take; an abandoned task keeps its branch. Closing a pull request is not abandonment. Confirm the merge apart from cleanup, so a failed cleanup never repeats a merge, and keep the app's auto-archive on pull-request close off during the pilot (user decision, 2026-11-13).

`pr-merge.py` runs `~/.claude/scripts/branch_sweep.py` after each merge in a process of its own, so a failed sweep never fails the merge (user decision, 2026-11-29): it deletes this computer's branches that no session uses once their work is merged, or once they have sat for an hour with no commits of their own, after writing a restore list to `branch-sweep/` in the repository's Git folder, and the merged pull request's head branch on GitHub, listed there first (user decision, 2026-12-06); the script's description lists what it keeps. By hand it deletes only a preview the user saw: save it with `--save-preview <file>`, show the list, then run `--apply --from-preview <file>`, adding `--remote` only when the user asks for GitHub's other merged branches, such as those merged on GitHub's website.

## Rules

- Never commit `.env`, auth keys, passwords
- In a folder you will commit that is not yet a repository, run `git init` before writing its first file: the write record covers only files inside a repository, so lines written earlier count as not yours and the first commit asks about them
- Use `git add -A` / `git add .` with caution (the wrapper stages exactly what argv specifies)
- **No `Co-Authored-By`**, `Generated with ...`, or other auto-generated attribution in commit messages or pull request bodies, even when the tool or harness suggests it; `settings.json` sets `attribution` to empty strings to turn off the harness default
- Commit only portable entries to the shared `settings.json`: no machine-specific paths, one-off commands, or catch-all allows such as `Bash(*)`. A machine that needs its own entries installs a copy instead of using a checkout.
