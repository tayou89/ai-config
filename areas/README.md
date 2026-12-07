# Category folders

These folders group this repository's task tabs in the Orca sidebar under the project master, as a project's role folders do: each new task worktree takes as its Orca parent the folder its work mainly serves ([project rules](../AGENTS.md) "Category folders"). The parent only groups the list; it changes no field, owner, review, or routing, which [AGENTS.md](../AGENTS.md) sets.

The folders hold only their READMEs. One guard file serves several categories, and the install, the generated copies, and the tests assume today's paths, so the files stay in their type folders and the table below points to them. The categories came from the structure trial's records of where work and coordination gathered (2026-12-06), and may change when the trial ends.

| Folder | Shown as | Work it groups | Main files |
| --- | --- | --- | --- |
| [guards-git](guards-git/README.md) | 감시·Git | Git workflow, worktrees and their owners, the command, secret, and other-tool guards | [shell guard](../scripts/shell-guard-hook.py), [commit wrapper](../scripts/claude-commit.py), [worktree cleanup](../scripts/worktree-cleanup.py), [secret read guard](../scripts/secret-read-guard-hook.py), [git-commit](../skills/git-commit/SKILL.md) |
| [install-computers](install-computers/README.md) | 설치·컴퓨터 | The install, the two computers, their sync and load | [install](../scripts/install.py), [settings](../settings.json), [Codex settings](../codex/settings.json) |
| [rules-sessions](rules-sessions/README.md) | 규칙·세션 | Rules, skills, rule checks, and running sessions and tabs | [shared rules](../shared-rules/), [rule sync](../scripts/sync-shared-rules.py), [reference check](../scripts/check-references.py), [session-management](../skills/session-management/SKILL.md) |
| [notes-apps](notes-apps/README.md) | 노트·앱 | Notes and reports, the knowledge vault, and the app mods | [report check](../scripts/report_check.py), [knowledge-vault](../skills/knowledge-vault/SKILL.md), [usage panel](../mods/usage-panel/) |

Each computer's Orca registrations of these folders and their ids are kept in the notes folder's category folders record, not here, since they differ per computer.
