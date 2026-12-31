# Codex skill adaptations

The thirteen Codex skills adapted by hand from Claude skills, which `scripts/check-codex-skills.py` lists, leave out or change parts of their Claude sources on purpose. This file records each such part and why under the skill's name, so a later reader can tell a deliberate difference from a missed port (user decision, 2026-11-24). Each copy still names the Claude files it was adapted from in its `Adapted from` comment; the records sit here rather than in the copies since only people porting a change read them, while a skill file's every character counts toward the 20,000 the size check allows (2026-12-31).

## agent-usage

Audited 2026-11-24.

- The copy is a short rewrite, not a section-by-section port: Claude's Agent and team-agent tools, slash commands, and model names do not exist in Codex (codex/MIGRATION.md, "Claude Skill/Agent tools and slash commands").
- Sections 1 to 6 are joined into the opening paragraph; section 6's team agents and named subagents are left out, since Codex has neither the team-agent tool nor the Agent tool's names and stop tool (2026-12-23).
- Section 7 keeps one reviewer at the checkpoints and points to decisions-and-collaboration; running outside-review is Claude's side, since Codex is that reviewer when Gemini cannot run, while the user subscribes to it (2026-12-07, 2026-12-11).
- Section 12's model override and Section 13's Claude model names, session tools, Agent and fork options, and its desktop-app and Orca start lines, the Orca surface and self-change steps included, become "choose from the work-type table with Codex's own options", since Codex starts neither Claude sessions nor Orca launches and is not a Claude Code terminal session (re-audited 2026-12-01).
- Section 13's Gemini line, the `/outside-review` fallback and subscription note in section 13's Codex line, and section 14's Gemini-then-Codex clause are left out too: Claude chooses and starts the `outside-review` runs, and Codex starts neither (2026-12-07, 2026-12-11).
- Section 14 and the codex-implementation reference are left out: they are Claude's procedure for handing work to Codex, which Codex does not do (the 2026-11-17 plan that added them left the copy's content as it was for this reason; Codex has run only reviews since 2026-11-23).
- Section 7's sentence on a stage subagent spawning its own same-family reviewer keeps only its hand-back clause, since Claude Code's nesting depth, `Agent` tool, and spawner's model are Claude's (2026-12-23).
- Codex adds that it uses its own collaboration tools for subtasks and opens or messages another chat only when the user asks.
- Sections 2 to 4 narrow optional delegation proposals in Claude because Anthropic's migration guidance says Claude Opus 5 and later spawn subagents readily (prompt audit of 2026-11-24, item M1); the copy keeps its splitting and parallel-audit proposal, since that guidance is about Claude models and the copy already starts no subagent without the user's explicit authorization.
- The stage-subagent lines of sections 1 to 4 (decision 2026-12-20) become one sentence that keeps the user's explicit authorization of delegation, which Codex requires, and point to session-management, whose "Stages and subagents" opens a tab instead when the tool offers no subagent.

## code-plan

Audited 2026-11-24.

- The opening authorization line, and sections 7 and 9 reuse existing answers instead of asking again: Codex permissions (codex/MIGRATION.md, "Repeated plan/build/commit approvals"). Section 10 also asks to confirm the commit is your own and unpushed before amending, which Claude's commit wrapper checks.
- Section 1 uses the project's plan folder or plans/ and leaves global Git ignore settings to the shared install: codex/MIGRATION.md, "claude-plans/ plus global Git ignore changes".
- Section 3 names typescript for .ts only: the Codex code-style keeps the rules JavaScript and TypeScript share.
- Section 3b adds how a review applies the check, since Codex reviews plans and installs nothing (user decision, 2026-11-24).
- Section 3c says "command guards and approval reviews": Codex has no shell guard hook (codex/MIGRATION.md, "Claude commit wrapper and PreToolUse hooks").
- Section 9 lets work that does not depend on the halted design go on, and section 12 names the session's status record instead of memory alone: Codex wording kept on restoring the Claude text (user decision, 2026-11-24).
- Section 4a item 5 points at the root-cause principle in the global instructions, where Codex keeps the work principles.

## code-style

Audited 2026-11-24.

- The opening authorization line, and the scope paragraph that limits syntax rules to languages that have them and leaves unrelated code alone: Codex permissions and codex/MIGRATION.md, "Clarified Technical Assumptions".
- The rules JavaScript and TypeScript share, apart from "Imports at File Top Only", sit in this skill's references/javascript-and-typescript.md rather than in typescript, which Codex loads for TypeScript only.
- "File Top Structure" makes type aliases and interfaces one section, "Direct Method Reference for Callbacks" keeps receiver binding, and "Await Only Thenables" keeps intentional background work: codex/MIGRATION.md, "Clarified Technical Assumptions".
- "Avoid Redundant State Checks" allows only value-returning early returns, which "No Early Void Return / Guard Throw" requires.
- "Post-Change Verification" uses the linter already installed and reuses an existing authorization for an output build: codex/MIGRATION.md, "Clarified Technical Assumptions" and "Repeated plan/build/commit approvals".

## config-files

Audited 2026-11-24.

- The opening authorization line only: Codex permissions (codex/MIGRATION.md, "Repeated plan/build/commit approvals"). The rules are otherwise the same.

## git-commit

Audited 2026-11-24.

- Commits go through Claude's commit wrapper; the shell guard lets a direct commit through only in a throwaway practice repository already in the calling Claude session's own temporary folder in Claude Code's scratch root `/tmp/claude-<uid>` (decision 2026-12-27), so a Codex session, whose own session id names no folder Claude Code made there, has its direct commits refused. Run from Codex alone it finds no Claude session, so it skips own-lines staging and refuses `--amend` (live run, 2026-12-01); a Codex started from a Claude session's command inherits that session's id, since Codex passes the whole environment to its commands by default, so the wrapper reads its commit as that session's, and such runs are told not to commit (Claude's Codex implementation briefs). The shell guard runs in Codex once the user trusts its lines in Codex's /hooks screen, and `tool-coverage.json` lists which of its checks apply there. The worktree guard, the folder-owner and write-record tools, own-lines staging, and the wrapper-steps and shared-checkout references are left out: none runs for Codex (codex/MIGRATION.md, "Claude commit wrapper and PreToolUse hooks"). The copy keeps as instructions what they enforce: the worktree owner rule, the checkout lock, and the push and large-change limits.
- Every command the shell guard would ask the user about (force, deletion, another remote, a push that deploys, the merge that switches a repository to pull requests, every merge in a team repository) is refused in Codex once its lines are trusted, since a Codex hook cannot ask: Codex asks the user itself and, after they approve, hands the command to the user or a Claude session to run.
- Creating a task worktree uses git worktree add, since EnterWorktree and the app's worktree sessions are Claude's; the app's auto-archive setting is Claude's too, and so is the rule that a subagent never calls EnterWorktree or ExitWorktree.
- The build side-effect step does not restore unrelated files: codex/MIGRATION.md, "Automatic stashing, rebase aborts, and cleanup". The release reference is kept as two lines, since it is short, and the switch to pull requests and the branch sweep, references in the Claude skill, are kept inline; the Git commands that commit by themselves, a list in the Claude skill's wrapper reference, are kept as one sentence, leaving out practice repositories, which a Codex session has none of.
- Setting up an SSH key or credential helper on a push authentication failure is left out: the Codex global instructions say not to change authentication because a Claude workflow did.
- The attribution rule keeps an exception for the user's own words or a team repository's rules, which the Claude text leaves to the team workflow and the user's request (Git role, 2026-11-24).

## integration-testing

Audited 2026-11-24.

- The opening authorization line: Codex permissions (codex/MIGRATION.md, "Repeated plan/build/commit approvals").
- Section 1 probes only the endpoints the test needs, through authorized checks, and does not treat a blocked ping as down; section 4 fixes other repositories only within their own authorized scope: codex/MIGRATION.md, "Runtime test probes and remote fixes".
- Section 8 runs a bounded soak test only when it is in scope, and section 11 applies only the specific labeled test stash instead of popping one at session start: codex/MIGRATION.md, "Mandatory soak tests and automatic test-stash pop".
- Section 13 pauses and inspects on user concern instead of reverting at once, keeping files that may hold concurrent work: codex/MIGRATION.md, "Automatic stashing, rebase aborts, and cleanup".
- Section 11 documents test patches in AGENTS.md, the Codex instruction file, where Claude uses CLAUDE.md.

## knowledge-vault

Audited 2026-12-31.

- The opening line says how Codex receives the variable (its config.toml shell environment), which Claude gets from its own settings.
- "Read only" comes first and replaces "Writing"'s edit-lock line: Codex only reads the vault (user decision, 2026-11-13); the lesson lines are kept.
- "Reading" says which sections of the vault's CLAUDE.md are for the vault's own sessions, since Codex never writes there.
- A place the vault has not registered is told to the user when Codex has no way to message the vault's session.

## milestone-delivery

Audited 2026-11-24.

- "Milestone report" keeps the report in the project's report folder and points at knowledge-vault "Read only": Codex only reads the vault (user decision, 2026-11-13).

## pr-create

Audited 2026-11-24.

- The opening authorization line, and section 4 reuses an existing authorization outside guarded repositories instead of always showing the body first: Codex permissions (codex/MIGRATION.md, "Repeated plan/build/commit approvals").
- The opening and section 5 work through the GitHub connector, CLI, or browser and pass the body as a file, not a heredoc: Codex reaches GitHub through whichever of these is connected, and a file keeps the body's newlines out of shell quoting.
- Section 6 attaches the pull request to the Codex task where that tool exists, and applies the reviewers, labels, or milestone the user asked for instead of asking about them: a Codex adaptation from 2026-10-28 with no recorded reason beyond reusing authorization (codex/MIGRATION.md, "Repeated plan/build/commit approvals").

## python

Audited 2026-11-24.

- The opening paragraph adds the installed-toolchain line, and "Tooling" limits uv add and uvx to authorized scope: codex/MIGRATION.md, "Applied", says the Codex copy adds the authorization preamble.
- The JavaScript rules point to code-style's references/javascript-and-typescript.md instead of typescript, and the overrides heading says "Overrides of code-style": the Codex code-style keeps the rules JavaScript and TypeScript share there, with "Imports at File Top Only" in its SKILL.md.
- "Mis-declared sync functions" keeps intentional background work as it is and demotes an async def only when the public return contract allows: codex/MIGRATION.md, "Applied" and "Clarified Technical Assumptions".

## resolve-conflict

Audited 2026-11-24.

- The opening authorization line: Codex permissions (codex/MIGRATION.md, "Repeated plan/build/commit approvals").
- The steps are written as paragraphs. Recorded: inspecting and preserving concurrent work and continuing the Git operation instead of resetting it (codex/MIGRATION.md, "Automatic stashing, rebase aborts, and cleanup"). Added in the 2026-10-28 copy from that principle, with no record of their own: naming the actual upstream branch, staging only resolved paths, and checking the remote head before a push.
- Force pushes and history rewrites wait for explicit authorization and go through git-commit, since Codex has no shell guard to ask for it.

## typescript-migration

Audited 2026-11-24.

- The opening authorization line: Codex permissions (codex/MIGRATION.md, "Repeated plan/build/commit approvals").
- "Library Callback Undeclared Variables" is worded for Codex but says the same as the Claude text: a library cannot add a variable to a callback's own scope, so find the real runtime source (codex/MIGRATION.md, "Clarified Technical Assumptions").

## typescript

Audited 2026-11-24.

- The opening authorization line, and the scope paragraph that covers TSX, uses the installed toolchain, and lets typescript-migration lead on behavior preservation: Codex permissions and codex/MIGRATION.md, "Clarified Technical Assumptions".
- The "JavaScript and TypeScript" rules stay in code-style: its references/javascript-and-typescript.md holds them, with "Imports at File Top Only" in its SKILL.md. This skill's reference examples sit beside their rules.
- "Build Quality" adjusts a lint rule only for a demonstrated false positive, "Source and Build Artifacts" checks the build before treating a .js file as generated, and "ESModule Syntax" checks the real module output: codex/MIGRATION.md, "Clarified Technical Assumptions".
- "Build Procedure" runs an output build within authorized scope instead of asking each time: codex/MIGRATION.md, "Repeated plan/build/commit approvals".
- "Generic Variance — Plan-Time Check" is a shorter Codex wording of the same rule and its reference example (codex/MIGRATION.md, "Clarified Technical Assumptions").
- "Honest Nullability + Guard Narrowing" narrows with guards that keep valid falsy values, which "Nullish Checks" requires.
