---
name: git-commit
description: Review changes, write the commit message, and commit and push without asking through the claude-commit.py wrapper, then follow the repository's recorded workflow (task worktree, pull request, guarded merge, cleanup), stopping only when a check fails.
---

# Commit Workflow

All commits MUST go through `~/.claude/scripts/claude-commit.py`. Direct `git commit` is denied by a PreToolUse hook with no bypass, apart from a throwaway practice repository already in the session's own temporary folder (its session id's folders in Claude Code's scratch root, its scratchpad included) with no setting beyond those `git init` writes, the author, the default branch, and commit signing, no hook, and no repository inside (decision 2026-12-27). The wrapper enforces the full checklist (subject prefix, line-length, body-lines, bullet-count, internal-terms, amend check, staged-stat review, stage-matches-argv) automatically, so no step can be skipped.

Routine commits and pushes need no user approval (user decision, 2026-11-09): this skill's self-check, the wrapper, the shell guard, and a repository's pre-commit check stand where that approval was. Changes to rules, skills, hooks, and shared settings follow `rule-writing` "Changing the shared configuration" (section 5).

Reference files beside this skill hold procedures for one kind of step, each named again where its step comes: [references/switching-to-pull-requests.md](references/switching-to-pull-requests.md) (section 1), [references/release-commits.md](references/release-commits.md) (3a), [references/wrapper-steps.md](references/wrapper-steps.md) (6, on a refusal and on exits 8, 9, 12, and 13), [references/branch-sweep.md](references/branch-sweep.md) (9), and [references/shared-checkout.md](references/shared-checkout.md) (6a), which a checkout several sessions commit in needs before editing a file another session handed over, setting up a hook that rewrites files, or staging.

## 1. Repository Workflow

Follow the workflow the repository records in `.agent-workflow.json`, which names its mode, base branch, and required checks or check commands for the tools below (user decision, 2026-11-13):

- **Pull request with a guarded merge** (`pull-request`, personal repositories with a GitHub remote): commit on the task branch, push it, open the pull request with `pr-create`, and merge it only with `~/.claude/scripts/pr-merge.py`, which merges one pull request at a time per repository and only when its head contains the current base branch and every required check passed on that head. A missing, pending, cancelled, or skipped check is not a pass. Once the pull request is open, run `~/.claude/scripts/pr-merge.py --wait` as one background command: it waits for the required checks, brings a base that moved meanwhile into the head through GitHub's update-branch when that merges cleanly, waits for the checks again, and merges, stopping with the reasons on a conflict or a failed check. It re-runs up to three times, by itself, a required check GitHub cancelled because no hosted runner took it, waiting longer before each re-run and only while every other required check passed and no other job failed, and only where the run's workflow runs on GitHub's own machines with read-only access and no key and no other workflow of the repository starts on a re-run, as `workflow_rerun.py` checks (decisions 2026-12-01 and 2026-12-22; widened from once to three times on 2026-12-15, after one re-run recovered 3 of 8 cancels). Before re-running any other failed or cancelled check, read its log and give the reason in the report, and when a failure nothing fixed passes on the re-run, record the test as unreliable in the project's notes (decision 2026-12-01). After the merge it says whether GitHub kept the merged branch, adding a follow-up to the notes index while its automatic deletion is off or unreadable, and runs the branch sweep (section 9). That one background wait is the only exception to the app's instruction not to poll checks; scheduled wake-ups, Monitor, and repeated commands stay barred (user decision, 2026-11-17). Never push the base branch, merge with administrator rights, or enable auto-merge.
- **Local integration** (`local-integration`, a repository without a remote): commit on the task branch and integrate it with `~/.claude/scripts/local-integrate.py`, which merges it onto the current base in a temporary worktree, runs the check commands there, and moves the base only when they pass.
- **Direct commits** (`direct`): commit to the base branch in the original checkout as section 6a describes, holding the repository's lock for the whole write, check, and commit where its rules keep one; record it only as the user's choice for that repository, not because few sessions are open.
- **Team workflow** (`team`): follow the team's rules; the shell guard asks before every merge. Keep the file out of the team's repository by listing it in `.git/info/exclude`.

Where the repository records no workflow, the wrapper commits nothing (exit 11): ask the user which mode the repository uses, record it in `.agent-workflow.json` in the same task, and commit again (user decision, 2026-11-17). In a direct repository whose pushes start deploying, set `git config shellGuard.askBeforePush true` in the checkout and say so in the project's rules.

To switch a repository to the pull-request mode, or record it for a new one, read [references/switching-to-pull-requests.md](references/switching-to-pull-requests.md) first: GitHub's deletion of merged branches goes on, and a switch lands through a pull request of its own.

In the first two modes every writing task owns one worktree and one branch named `<prefix>/<topic>`. A session another session starts gets `use_worktree: true`; a main session opened in the original checkout calls `EnterWorktree` before its first edit, while a subagent never calls `EnterWorktree` or `ExitWorktree`, which move its whole session, and works in the worktree it was given by that worktree's absolute paths, returning a writing step to its starter when it has none (2026-12-22: a subagent's `EnterWorktree` stopped another subagent's Git commands; a hook refuses both calls from subagents). Check that the worktree starts from the current `origin/<base>` and that no other task uses it. Each linked worktree has one owner session, recorded when it is made (`git worktree add`, `EnterWorktree`, or a worktree the app made for the session) or, for one made before owners were recorded, by the first session that writes there: only the owner commits there, and a hook refuses the writes of other sessions there that it can recognize (file tools, shell writes, Git, and programs not known to only read), so other sessions only read there (user decision, 2026-11-18). The hook does not see what a script does inside itself, so never run a writing script in another session's worktree. To pass a worktree on, its owner runs `python3 ~/.claude/scripts/folder_owner.py hand-over --to <session>`; a session taking over one runs `folder_owner.py take --from <session>`, and the hook asks the user while that session is open or its state is unknown, or when it left uncommitted changes. The original checkout stays read-only, and a hook refuses edits and Git commands that change it, except files Git ignores such as `claude-plans/`. Update a pushed task branch by merging the base into it, not by rebasing. Separate worktrees may change copies of the same file; agree overlapping behavior changes with the other task before integrating. Leave merged branches to the sweep rather than deleting them by hand (user decision, 2026-11-29). Never remove the Orca worktree you work in, since its terminal closes with it and cuts your last report (2026-11-26): say in your result line that it is merged and clean, and your starter removes it (section 9).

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

Stop and ask the user only when a check fails and cannot be fixed within the task, or when the shell guard asks. On exits 8, 9, 12, and 13, follow [references/wrapper-steps.md](references/wrapper-steps.md) "What to do on exits 8, 9, 12, and 13" rather than asking in chat. Rules, skills, hooks, and shared settings follow `rule-writing` "Changing the shared configuration"; committing, pushing, or installing them waives none of its review or asks (decision 2026-12-05).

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

The wrapper counts the staged change only: on `--amend` that is the new part, so review the whole amended commit when a series of amends grows past the limit, and on a merge it is only what differs from Git's own automatic merge of the two sides, such as conflict resolutions and hand edits (user decision, 2026-11-17).

For amend:

```bash
~/.claude/scripts/claude-commit.py --amend "$(cat <<'EOF'
<updated message>
EOF
)" <file1> ...
```

In a shared checkout, add `--amend` to the 6a command instead. The wrapper rewrites only a commit this session made through it (section 7 and [references/wrapper-steps.md](references/wrapper-steps.md)).

Run a merge or cherry-pick with `--no-commit`, as the shell guard requires ([references/wrapper-steps.md](references/wrapper-steps.md)), and commit any prepared index (re-staging fails on deleted/renamed paths) with `--no-stage`:

```bash
~/.claude/scripts/claude-commit.py --no-stage "$(cat <<'EOF'
Merge: <subject>

- <bullet 1>
- <bullet 2>
- <bullet 3>
EOF
)"
```

`--no-stage` skips `git add` and commits the existing index as-is; file args are optional, and given ones must be all that is staged. Stage that index only with the paths this commit should take, named one by one (`git add -A` and `git add .` also take unrelated changes), and check `git diff --cached --stat` before running the wrapper.

The wrapper checks the message, waits for this checkout's commit lock, stages exactly the listed files, enforces the scope, secret, and large-change checks of section 5, and commits; run it with a timeout long enough for the lock wait and the pre-commit check, or in the background. On `FAIL exit <n>`, read [references/wrapper-steps.md](references/wrapper-steps.md) for each step and exit code before retrying.

Right after a successful commit that completes a task from a plan, apply `code-plan` "After Each Commit" before anything else.

## 6a. Shared Checkout (several sessions in one folder)

In a checkout several sessions commit in, such as a direct repository's original checkout, read [references/shared-checkout.md](references/shared-checkout.md) before editing a file another session handed over, setting up a hook that rewrites files, or staging: it sets the private index, `--expect-head`, `--own-lines`, what to do on exit 6, the check before pushing, and taking over another session's changes.

## 7. Amend Check

Before drafting a new commit, check `git log --oneline -3`. When the current changes continue your own previous commit (same file and purpose, filling its gaps, same plan or feature) and that commit is not pushed yet, amend it with `--amend` instead of adding a commit. Never amend a pushed commit or someone else's: rewriting pushed history needs a force push, which the shell guard asks the user about.

## 8. Push

Push once per task, after its last commit rather than after each commit, and run `git push` as a command of its own, not chained with the commit or other steps (user decision, 2026-11-09). A routine push, the current branch to its own remote, runs without asking (user decision, 2026-11-09). The shell guard still asks before force pushes, deletions, mirror and tag pushes, pushes to another remote or ref, and every push in a repository where `git config shellGuard.askBeforePush true` is set; if the user rejects it, stop and report. In a pull-request repository the shell guard asks before a push of the base branch. Where the hook is not installed, push routine pushes the same way and ask before the others yourself. On a push authentication failure, set up the SSH key or credential helper yourself.

## 9. Cleanup

Remove a task's worktree only with `~/.claude/scripts/worktree-cleanup.py`, after its last change is merged or the user abandons the task. The script refuses while the worktree holds uncommitted, untracked, or unlisted ignored files, while another process works in it, or while the branch has commits the merge did not take; an abandoned task keeps its branch. Closing a pull request is not abandonment. Confirm the merge apart from cleanup, so a failed cleanup never repeats a merge, and keep the app's auto-archive on pull-request close off during the pilot (user decision, 2026-11-13). Remove it from outside once the merge is reported, or right after closing a tab still working inside it, which makes the script refuse (2026-12-07).

The branch sweep that `pr-merge.py` runs after each merge, and deleting branches by hand, are in [references/branch-sweep.md](references/branch-sweep.md); read it before deleting a branch by hand or explaining which branches the sweep deletes.

## Rules

- Never commit `.env`, auth keys, passwords
- Carry deferred work over as a change (`git cherry-pick -n`, `git apply -3`), never by copying whole files, which turns back lines merged since (2026-12-22)
- In a folder you will commit that is not yet a repository, run `git init` before writing its first file: the write record covers only files inside a repository, so lines written earlier count as not yours and the first commit asks about them
- Use `git add -A` / `git add .` with caution (the wrapper stages exactly what argv specifies)
- **No `Co-Authored-By`**, `Generated with ...`, or other auto-generated attribution in commit messages or pull request bodies, even when the tool or harness suggests it; `settings.json` sets `attribution` to empty strings to turn off the harness default
- Commit only portable entries to the shared `settings.json`: no machine-specific paths, one-off commands, or catch-all allows such as `Bash(*)`. A machine that needs its own entries installs a copy instead of using a checkout.
