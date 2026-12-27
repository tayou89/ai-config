# Shared Configuration Project Rules

Rules for work on this repository itself. `global-instructions.md` and `codex/global-instructions.md` are the global Claude and Codex files that `scripts/install.py` installs for every project as `CLAUDE.md` and `AGENTS.md`, so rules that only this repository follows live here: Codex reads this file in this repository, Claude Code reads it through `.claude/CLAUDE.md`, and the session hooks read its role list through `scripts/project_rules.py`.

## Goal

This repository makes the user's rules and automatic checks apply the same way in whichever AI tool or model they work with, on every computer that installs it: Claude Code and Codex today, and any tool they add, such as Gemini, Antigravity, or Grok. A check counts as applied in a tool only once a test shows it works there; for a tool that cannot yet receive a rule or check, the install shows what it misses and the restriction that limits the risk, so no tool misses one silently (user decision, 2026-12-01: “코덱스든 클로드든 다른 모델이든 내가 여기서 어떤 에이아이를 쓰든 동일하게 적용되어야한다니까 다른 규칙도 모두?”, goal text approved the same day: “응 그방향으로 해줘”).

## Role sessions

- `ai-config master`: the project master. It gives each stage of work in both fields to a subagent, settles decisions between the fields with the user, and keeps the table of open sessions and what waits on the user.

The role sessions for the AI and Git fields are no longer listed, since they take no new work (decision 2026-12-20). The master uses this repository's original checkout as its folder, changing no file there, since the session hooks look for this list in the rules of the session's own repository; its subagents make the changes in their own worktrees.

## Where the two fields meet

- The AI field: shared rules, skills, hooks, and Claude and Codex settings other than their Git behavior; the app mods such as the usage panel, the Codex budget tool, the install, the rule sync, and the rule checks.
- The Git field: how every project uses Git: workflow records and their modes (direct commits in the original checkout, or task worktrees and pull requests), commits, merges, worktrees, worktree owners and session write records, the Git parts of the shell and worktree guards, keeping secrets out of commits, GitHub settings and the pull-request check, and the `git-commit`, `pr-create`, and `resolve-conflict` skills.
- Ownership follows the behavior a change makes, not the kind of file it is in: Git behavior belongs to the Git field even inside a shared rule, skill, hook, setting, or document, and other configuration behavior to the AI field. The stage that changes it changes the source together with its generated copies, tests, settings, and documentation, and each field owns the edits to a project's rules that its shared changes bring with them (user decision, 2026-11-19).
- For Git text in a shared rule or skill, the Git field's rules set the meaning, and the stage's independent reviewer checks how it fits the other rules, their loading and size budget, and the generated copies before the user sees it.
- Command parsing, reading the session tree and the role list, and the install stay in the AI field; for a change to their Git behavior, or to an interface the Git tools use (such as the start-session hook's shared-worktree check or the install's commit-hook setup), the stage's independent reviewer also checks the Git field's rules before the user sees it, and for a Git change that alters shared configuration behavior, the AI field's rules.
- In the commit check, the list of checks and the rule checks belong to the AI field, and copying out the content being committed and running it from Git hooks and the pull-request check belong to the Git field; each field owns the tests of its behavior.
- For a request that changes both fields' behavior, or whose owner is unclear, the master names the leading field and the review it needs in the stage's prompt; sharing a file alone does not make a request change both fields. Who writes where, overlapping work, and handovers follow `session-management` and `git-commit`.

## Stages under the master

The master gives each stage of new work in both fields to a subagent as `session-management` "Stages and subagents" sets (decision 2026-12-20: “오케이 그렇게 하고” and, for the parallel-work rules, “응 그렇게 하자”, both in `설정 관리 마스터` on the new MacBook). This ends the structure trial that began on 2026-11-26 and its rule that the master runs no helper (decision 2026-11-28); its plan and evaluation stay in `~/Documents/session-notes/ai-config/structure-trial-2026-11-25.md` and `structure-trial-eval-2026-12-03.md`.

- Each stage's prompt names the leading field and the reviews "Where the two fields meet" requires, and the task's independent reviewer also checks the other field's rules and open items.
- Before answering or asking the user about a piece of work, the master checks its row in the notes index and the latest result of its subagent or tab, settling any difference first, since on 2026-11-30 the master asked the user again about something already answered.
- No separate before-measurement is taken; a week after this text is installed, the master reruns the 2026-12-17 waste-audit measurement once to compare usage, elapsed time, and the 또갈래 check minutes, and tells the user in a line or two (its row is under "후속 일" in the notes index).

## Weekly vault results

- On its first turn after 09:00 each Monday, and when a weekly-runner notice reaches it on the bulletin, the master reads every entry added since its last check to ~/Documents/session-notes/second-brain/weekly-results.md, which the main computer's scheduled run writes (Mondays 09:00, launchd opens an Orca tab for it through `scheduled-jobs.py`; decisions 2026-12-02, 2026-12-15), and relays to the user in a line or two the unresolved questions, what is left (changed files, the weekly worktree, unpushed commits, the lock), each entry the runner marks "보류", "실패", or "끊김", and a Monday whose scheduled run left no entry (decision 2026-11-23). A start without a result, a missing run, or a run still waiting is not "no questions": keep its work open, read `python3 ~/.claude/scripts/scheduled-jobs.py status` (each job's schedule, last runs, cut runs, and log, the daily notes copy included) rather than the app's run state, and have the tab “second-brain master” open the run's record; when the Mac or Orca was off at the run's time, tell the user so and check again once a run follows. A replacement master takes over the last-checked entry and any open Monday check. Report-lesson gaps go to the affected project's sessions, vault work to the tab “second-brain master”, and vault-rule changes to the master.

## Replaying hooks

Replay hooks against real folders or records only with `scripts/hook_replay.py`, which runs them in a macOS sandbox that refuses writes outside its own folder and all network use; never pipe a payload into a hook script outside a test's disposable folders, since hooks write owner, gap, and log records as they judge (2026-12-07: a hand replay left a gap line that stopped another project's commit at a user dialog).

## Decisions

- 2026-11-19, in the main session then titled “Claude 설정 관리”: the user proposed “아니면 그러면 이세션을 마스터 세션으로 두고 하위에 ai 설정세션 그리고 깃 설정 세션이런식으로 두던가 나머지는 필요하면 그때 늘리고”, and after the main session recommended keeping one session for all of it, chose the split: “일단 내가 이야기한대로 나눠줘 그게 나한테는 편할것 같아”. The main session chose the three titles above in the project master format; the user may change them. The user approved this text, with the handover of the existing Git session, on 2026-11-20 (“네, 둘 다 이대로” in the main session, “네, 맞아요” here).
- 2026-12-20, in `설정 관리 마스터` on the new MacBook: the user proposed that the master give work to subagents instead of role and task tabs (“앞으로는 마스터 하위에 역할탭이나 작업탭을 따로 두지 않고 마스터가 직접 서브 에이전트를 두고 하는 방식으로 진행할까 하는데”, 17:33) and accepted the master's recommendation (“오케이 그렇게 하고”, 17:55), which replaces the 2026-11-19 split into role sessions; the AI and Git fields stay as areas.
