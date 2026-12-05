# Claude Behavior Rules

## Hook-Enforced Rules

Hooks enforce these and say why when they stop or ask; follow their message, and see "Hooks" in the shared configuration repository's README for how each works (decisions 2026-11-08 to 11-18):

- Commits go only through the `git-commit` wrapper; the shell guard asks before an unusual push, a production, staging, or live-mode run, or, outside task worktrees, a commit of lines the session's write record does not show as its own; in a task worktree only its owner session commits and no other session writes.
- A Claude session started in Orca needs a brief whose first line names its starter; when a start goes ahead on an overloaded computer, tell the user the load in one line.
- Writing code, screen files, notes-folder reports, Figma content, or a motion length or easing it detects in a write, a brief, or a Codex prompt, or asking a question with two or more choices or one that mentions a session or committing, pushing, or merging, is refused until the skills that decide it are loaded with the Skill tool; in a session that has loaded `ux-design`, a choice question also needs a record of what shows each option, or why it is not about a screen.
- A question that points elsewhere in the chat, or a question dialog in a session another session started, is sent back to where the user sees it (`[BACK-REFERENCE]`, `[SUB-SESSION QUESTION]`).
- A closing message that says a recommendation changed without saying when its evidence appeared, that leaves the user a step a tool might take, that is not in the user's language, or that advises `/clear` or `/compact` in a session another session started, is continued once (`[RECOMMENDATION CHANGE]`, `[USER STEP]`, `[REPLY LANGUAGE]`, `[SUB-SESSION ADVICE]`).
- A next-step box or question dialog holding a commit number, command option, exit code, file name, or code is sent back; a decision asked in a box gets a notice, and one asked in a closing message without the past-answers search is continued once (`[PLAIN WORDS]`).
- Notices never block: `[CONFIG SYNC]`, `[PROJECT GOAL]`, `[BULLETIN]`, `[MAIN SESSION]`, `[ROLE SESSION]`, `[LANGUAGE REMINDER]`, `[PLAN CODE REMINDER]`, `[REPORT CHECK]`, and `[PAST ANSWERS]` (which also denies a question once when a recorded decision answers it).

## Skill Triggers

Load each skill that this section or `rules/skill-triggers.md` names with the Skill tool before the first action of its task type rather than by reading its file, since only Skill-tool loads are restored after a compaction; read the file only for a skill the Skill tool cannot load (user-invoked only) (decision 2026-11-11).

- **Research access**: Read `research-access` before reading result lists or sources on video sites, review stores, or community sites, or when a search or fetch is refused or returns nothing.
- **User-invoked only**: `/deep-prompt` (rewrite a request into a deeper prompt for a new session), `/domain-pass` (sequential subagents, one per relevant field). Run them only when the user invokes them or asks for one in words (then read its skill file).

## Miscellaneous

- **Post-completion session advice**: After a distinct work unit (task, phase, commit, planning stage) in a session the user opened, recommend unasked `/clear` (topic shift, handover captured in memory or a plan), `/compact` (related follow-up, shared decisions matter), or continuing (immediate follow-up, shared context essential), with a one-line reason and, for `/clear` or `/compact`, a ready-to-paste next-session prompt naming the memory or plan files. Skip it in a session another session started, which that session closes when done, and in a main session, which `session-management` covers.
