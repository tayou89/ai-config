---
name: agent-usage
description: Rules for spawning and coordinating agents (sub-agents, team agents, parallel agents). Apply before using the Agent tool or creating any agent.
user-invocable: false
---

# Agent Usage Rules

Apply these rules before spawning any agent (sub-agent or team agent) and when coordinating multi-agent work, and section 1's last two paragraphs also before starting another session.

## 1. Plan Agents Before Starting Them

Start an agent only as part of a plan or step that `work-principles` 2 lets go on after its independent review, with its count, role/scope for each, and cost concerns in that plan, without waiting for approval (decision 2026-12-05). A stage subagent a main session or project master starts under `session-management` "Stages and subagents", such as the one that writes the plan, needs no earlier plan: its prompt holds that stage's scope, model, and effort (decision 2026-12-20). A user-invoked skill whose instructions spawn agents (e.g. `/domain-pass`) covers the agents it describes. A reviewer a rule requires needs no separate approval: the checklist reviewer of a large commit (`git-commit`) and a checkpoint reviewer (section 7), on Gemini or Codex or on a Claude model in its place; record that it ran in its packet or the pull request (user decisions, 2026-11-09 and 2026-11-18). Ask before max effort and before any Codex or Gemini run other than the reviews section 14 allows. An agent that only stands in for a tool the session lacks, such as the app's web-fetch agent reading a page, is a tool call: it needs no approval, and its prompt needs no skills (user decision, 2026-11-11). Starting another session follows the session rules in `collaboration-core` and `session-management` "Working alongside other sessions", not the agent-start rules above.

Carry the user's question into each agent prompt and session brief as they asked it, without reframing the task or adding sub-questions, options, or comparisons that change its direction, such as whether to do what they chose or posit; keep any risk check subordinate to their question (corrected 2026-12-22).

Put each review the work needs (a plan, code, or screen review, a check of the result) into the agent prompt's or session brief's numbered steps, as its own step at the point where it runs, never only in a sentence beside them, since a session follows its numbered steps: a design task session twice skipped a review its brief stated only outside them (2026-12-08).

## 2. Propose Delegation When It Improves the Work

For optional delegation, which a coordinating session's stage subagents are not, propose a split when the expected gain in correctness or completion outweighs the added context, coordination, and review work, and state that gain and the proposed scope under section 1.

## 3. Parallel Work Needs Independent Tracks

Propose parallel agents only for sizeable tracks that can proceed without each other's results, and show their ownership and dependencies in the split plan; a coordinating session's independent stage subagents need no such proposal. Agents that write files also follow the file-overlap, one-at-a-time merge, and test rules in `session-management` "Stages and subagents", since parallel writers to the same files conflict.

## 4. Keep Small Optional Tasks in the Current Session

Handle optional tasks that need only a handful of tool calls in the current session, apart from a coordinating session, which keeps only what `session-management` allows it, and use one agent when one is enough. These choices do not replace the reviews section 7 requires or agents the user asks for.

## 5. Token Budgeting

Before proposing agents, estimate token cost (file count × avg complexity) and remaining budget. Adjust agent count accordingly — fewer agents with broader scope when budget is tight, with the rationale for the count in the proposal.

## 6. Team Agents and Named Subagents

Create or delete team agents only as section 1 sets for agents. Start a subagent without `name` unless another agent must reach it by name, continue it with `SendMessage` to the agent ID its start returned, keeping that ID with the stage's record, and stop a named one with `TaskStop` once its result is recorded and nothing will message it again. In Claude Code a named subagent is a teammate that stays alive and idle after its result until stopped, while an unnamed one ends with its result and still runs in the background (Claude Code 2.1.351 Agent results `teammate_spawned` and `async_launched`, TeammateIdle hooks, ListAgents rows, observed 2026-12-23), and Orca lists each living teammate under its session and, after an Orca restart, kept stopped ones listed while another named one was alive (Orca 1.4.314 and 1.4.320 roster code and saved status, read 2026-12-23).

## 7. Independent Review

When, how many, and which model family follow `decisions-and-collaboration` "Independent review": one reviewer for each piece of work at the checkpoint it sets, and none only for the small edits it exempts. At that checkpoint, run the `outside-review` skill (another model family, read-only) without asking (user decisions, 2026-11-18 and 2026-11-25). Spawn a same-family reviewer subagent in its place only when neither Gemini nor Codex can run it, as `outside-review` sets, saying why with the reset times, or when the user asks for one. A stage subagent that needs it spawns it itself, in the foreground at the reviews row's model and effort, since a Claude Code subagent can spawn its own down to three layers below the main conversation by default and a nested one otherwise runs on its spawner's model (docs "Let subagents spawn their own subagents", read 2026-12-23 with Claude Code 2.1.352); where it cannot, at that depth limit, where `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH` or its tool list withholds `Agent`, or in a tool without nesting, it returns the review brief to its starter, which runs the review as a stage of its own. A checklist review gets a short brief and a smaller model; a reviewer standing in for the other family gets the `outside-review` brief and a model strong enough for that full review. The review completes **before anything relies on** what it covers.

## 8. Plan Rigor = Code Rigor

Apply the same verification depth to plans as to code. Every classification ("fixable", "unavoidable", "redundant") must cite concrete evidence (line numbers, type resolution trace, actual compile/test output). Never trust agent summaries without verifying key claims against the actual code, document, or source they summarize. For type-related issues, trace the full type resolution chain step by step before classifying.

## 9. Reviewer Scope

A reviewer covers the **full change scope**, not a file range. File-range splitting misses cross-cutting issues.

## 10. Rule-Based Checklist Review

Review agents must **load all applicable skills** (code-style, typescript, etc.) with the Skill tool and read the project CLAUDE.md, then check each rule against the changed code, document, or screen systematically. Never review from memory or general impression — always verify rule-by-rule against the loaded text.

## 11. Verification Depth

Verification agents must trace actual runtime variable values step-by-step, not just check code existence. "The code exists" ≠ "the code is correct."

## 12. Exhaustive Audits Need the Right Agent Config

Never use fast-and-shallow exploration agents for exhaustive audits — they estimate/sample instead of checking every occurrence. Unlike checklist reviews (section 7), audits that must count every occurrence need a strong model. For exhaustive work, use general-purpose subagent with an explicit strong model override, and include "Do not estimate. Check every single occurrence individually. Report exact counts, not approximations." in the prompt. If agent results look round-numbered or include phrases like "approximately" or "roughly", re-verify manually or re-run with stricter prompt.

## 13. Model and Effort for Subagents and Sessions

Apply the work-type table in `decisions-and-collaboration` "Model and effort for runs you start" (user decision, 2026-11-08). In Claude, "strongest" is Opus 5.5 (alias `opus`, id `claude-opus-5-5`), which Anthropic's guidance keeps as the default for most work, and "smaller" is Sonnet 5.5 (alias `sonnet`, id `claude-sonnet-5-5`). Fable 5.2 (alias `fable`), which Claude Code calls its most capable model, is not in the table and runs only when the user picks it (decision 2026-11-23; docs checked 2026-11-30).

- **Subagents**: pass `model` (alias) and `effort` on every Agent call that starts a fresh subagent; this rule is the explicit instruction the tool needs before it passes `effort`. Without `effort`, the level may come from the agent's definition, the environment, or a model default rather than the table, and `CLAUDE_CODE_EFFORT_LEVEL`, when set, overrides the value given; a fork uses its parent's model, so use a fresh subagent when the work needs its own values (Claude Code docs, checked 2026-11-30). Built-in search agents keep their own model and count as mechanical work. To raise one, run or resume it again with the higher value.
- **Sessions you start in the Claude desktop app**: pass `model` (full id) and `effort` on the session-start tool with fresh context; the app starts or proposes no session above the starting session's level, and a fresh one started without them usually inherits it, though a saved preset or the user's choice on a proposal card can supply them. A fork inherits the starting session's values, so when its row is lower, lower it right after the start with the session-effort tool. Raise a running session with the session-effort and session-model tools, which usually need no prompt up to the starting session's own level.
- **Sessions you start in Orca**: pass `--surface terminal`, `--model` (full id), and `--effort` on `orca worktree create` or `orca agent launch` with a Claude agent, since a chat tab runs Claude Code without its terminal features such as code mode (decision 2026-12-01); the shell guard refuses a Claude start it cannot tell opens as a terminal. Orca does not compare them with the starting session's level and fills an omitted value from its own saved launch choices and default arguments, or leaves it to Claude Code's settings, and Orca itself refuses `--effort` without `--model` (Orca 1.4.283 launch code, read 2026-11-30). The desktop app's session tools do not reach a running Orca session; a Claude Code session in an Orca terminal changes its own level for itself only, so ask it by `orca orchestration send` or start it again. To change its own, it sends `/model` or `/effort` with no value to its own pane with `orca terminal send --terminal "$ORCA_TERMINAL_HANDLE"`, reads the pane with `orca terminal read --screen` before each key, moves to the target with the arrow keys (up and down pick the model, left and right the effort), sends `s` only while the picker shows "s to use this session only", answers `1` to the "Switch model?" confirmation, and then checks the effect: `$CLAUDE_EFFORT` for effort, and the "for this session only" line and the next reply's model for a model. It stops at any screen it does not expect instead of sending more keys. A value after the command, or Enter in the picker, also saves it as the default for later sessions, so it never uses those (tested 2026-12-01, Claude Code 2.1.333; decision 2026-12-01). It sends each key without `--enter`, as text the shell turns into the byte, such as `--text $'\x1b[D'` or `--text "$(printf '\033[D')"`, never as a raw control character in the command or a value passed into it, and reads each send's result before the screen, since Claude Code's shell tool refuses any command holding a control character ("command contains control characters that would be hidden in the approval dialog"; refusal checked 2026-12-27, Claude Code 2.1.350, and every arrow and Esc send of 2026-12-06 was refused so; the picker route itself last ran 2026-12-01). When a key that ran leaves the screen unchanged, the session closes the picker with `s`, which keeps its level for this session only, sends no more keys, and asks its starter to start it again with the values.
- **Requested and effective values**: process arguments and saved launch choices show what was requested; call a model or effort the one in effect only when the running session reports its current setting, naming where you read it, and otherwise mark it unverified, since an environment variable, an in-session change, or an organization limit can override the request.
- **Gemini runs**: `/outside-review` sets them: Gemini 4 Neon at xhigh (`gemini-4-neon-xhigh`) through the Antigravity CLI by default, and Gemini 4 Carbon at high (`gemini-4-carbon-high`) only in the cases that skill lists; each is that model's deepest thinking level and stands for xhigh in the table (`agy models`, checked 2026-12-15). Neon is the user's exception to the reviews row's strongest model, to save the Gemini share (decision 2026-12-15).
- **Codex runs**: `/outside-review` sets review runs when Gemini cannot run them, while the user subscribes to Codex (not since 2026-12-11); a run the user approves under section 14 takes the work-type row of its work (Codex's smaller model `gpt-6.1-sol` at medium for an exact edit already decided and for collecting or counting records, its strongest model `gpt-6-astra` at high for other code changes, research, and code with many hidden edge cases, and at xhigh for a run started again after a verified failure; checked 2026-11-17, edge-case row 2026-12-07). A project's own review command comes first.
- **Not reachable by these options**: your own session (in an Orca terminal, change it yourself as above; elsewhere propose instead, apart from a one-turn `raise-effort` after a verified failure), cloud sessions (the values do not apply there), and sessions the user opens, whose values come from the app's model and effort picker or a saved environment; a main session runs at xhigh.

## 14. Gemini and Codex Run Only Reviews

Gemini, then Codex when Gemini cannot and while the user subscribes to it (decision 2026-12-07; not subscribed since 2026-12-11), runs only the independent reviews of section 7, and Claude does the work itself, research, record collection, and measurement included (user decision, 2026-11-23). Run Codex for other work only when the user asks for or approves that Codex run in words, since approving the work alone does not approve handing it to Codex, and then follow [references/codex-implementation.md](references/codex-implementation.md).
