# Claude-to-Codex Rule Migration

Updated: 2026-10-28. Source: the repository's CLAUDE.md and ten skills at the time of migration.

## Applied

`global-instructions.md`, installed as the global `AGENTS.md`, contains reusable engineering, ownership, planning, verification, Git, communication, and security preferences; the shared writing principles are in the `report-writing` skill since 2026-11-17. Ten skills retain task-specific rules: code-style, typescript, typescript-migration, code-plan, config-files, integration-testing, git-commit, resolve-conflict, pr-create, and agent-usage. The python skill was added to both tools on 2026-11-09; its Codex copy adds the authorization preamble and, like the Codex code-style, keeps intentional background-task contracts.

The detailed code style remains a personal preference: braces, positive conditions, explicit branching, private/protected naming, import/member order, async/error handling, provider ownership, and TypeScript type safety are retained where the language supports them. These rules are not represented as universal standards.

## Codex Adaptations

| Source behavior | Codex behavior and reason |
| --- | --- |
| Claude Skill/Agent tools and slash commands | Discoverable SKILL.md files and available Codex tools; no assumed Claude commands or model names. |
| Repeated plan/build/commit approvals | Preserve actual review checkpoints and explicit authorization; do not re-ask for an action already approved in the same scope. Read-only verification proceeds normally. |
| Claude commit wrapper and PreToolUse hooks | Preserve scoped staging, review, message checks, and push authorization as instructions. Since 2026-12-01 the install adds a Codex hook line for each check `tool-coverage.json` marks applied in Codex after a live Codex test, with the protocol in `scripts/tool_protocol.py` turning an ask into a refusal, since Codex cannot ask before a call; the checks still missing in Codex, and the restrictions that limit the risk meanwhile, are listed by the install and in that file. |
| `claude-plans/` plus global Git ignore changes | Use the project's established plan directory, otherwise `plans/`; the skill makes no global Git configuration changes (the shared install puts the global ignore lines on every computer). |
| Automatic stashing, rebase aborts, and cleanup | Inspect and preserve user/concurrent work; continue the appropriate Git operation instead of blindly resetting it. |
| Runtime test probes and remote fixes | Probe required authorized test endpoints; a blocked ping is not proof of failure. Other repositories and infrastructure need their own authorized scope. |
| Mandatory soak tests and automatic test-stash pop | Use bounded soak tests when in scope; inspect and apply only the specific authorized test patch. |
| PR prose split by line count | Keep the required plain-language parts (opening, 할 일, checks, risks, undo) and the developer record, but choose paragraphs/lists by meaning under the shared writing principles. |
| Automatic Claude settings sync, Discord forwarding, session commands | Not migrated: tool-specific behavior and unrelated external actions. No credentials are copied. Codex command rules in `codex/rules/` (one allow rule for the ego browser command, added 2026-11-11) are merged into `~/.codex/rules/` three ways. |
| `deep-prompt` and `domain-pass` (user-invoked) and `outside-review` (run at review checkpoints) skills (added 2026-11-05) | Not migrated yet: they are written for Claude slash commands and subagents, and `outside-review` calls Codex itself as the other model family. |
| `raise-effort` (added 2026-12-07), Claude's skill that raises a Claude Code session to xhigh for one turn after a verified failure | Not migrated: Codex skill front matter allows only name, description, license, allowed-tools, and metadata, and `agents/openai.yaml` only display text and invocation policy (codex-cli 0.163.0 skill-creator checker, read 2026-12-07), so no Codex skill can set a turn's effort; a Codex run raised after a failure starts again at the higher row. |

## Clarified Technical Assumptions

- Syntax-specific style does not impose braces, JavaScript equality, or TypeScript layout on unrelated languages.
- Type/interface declarations are one contiguous section; TypeScript follows the complete static/instance ordering from code-style.
- Direct callback references must preserve receiver binding. Intentional background work must not be converted to awaited work without checking its contract.
- Use the installed repository toolchain. Do not fetch ESLint implicitly or weaken lint rules to conceal real findings.
- A sibling `.js` file is treated as generated only after checking the build. Commit generated artifacts only when the repository tracks them. Module output follows actual compiler/package settings, not an assumed CommonJS target.
- Generic variance depends on all input/output uses, syntax, and compiler flags. The former blanket claim that a nested input callback implies invariance was corrected; verify actual assignments with the compiler.
- A library does not normally inject lexical variables into an existing callback. Migration checks the real callback signature, source, and scope before choosing values.

## Shared Rules

Updated: 2026-11-06. The design, decisions-and-collaboration, and planning rules were written as Claude user rules and are now shared through `shared-rules/`. Codex receives them as the generated `ux-design`, `decisions-and-collaboration`, and `product-planning` skills instead of embedded text, because embedding them would add about 24 KB to the global AGENTS.md, which Codex loads whole in every session; `project_doc_max_bytes` caps only the project instruction files (corrected 2026-11-17, see the size check's description). Only the short `collaboration-core.md` (principles every task needs, about 5.6 KB) is embedded with the writing principles. Since 2026-11-06 Claude loads the same three skills instead of three always-loaded rule files. Tool-specific wording in the source was made neutral, such as a one-line open command instead of a client's Run button.

## Verification and Limits

Validate skill frontmatter and local references, compare installed files with these sources, and verify discovery using the local Codex skill registry. This confirms installation and discovery, not guaranteed compliance in every future output. Only the hook lines in the Codex `hooks.json` enforce anything, and only for the checks a live Codex test marked applied: Codex runs a line once you trust it in its `/hooks` screen, the install never trusts one for you, and `scripts/install.py --check` lists each line that is not trusted, changed since it was trusted, or turned off, a `hooks.json` Codex would skip whole, a login shell that would change a check's answer, reason, or exit code, and a Codex version the checks were not tested with. A line's timeout is the Claude hook's. A check that fails or cannot start refuses the call only where its line ends with `exit 2` (the checks whose failure handling refuses), and the rest let it through; a check that runs past its timeout is stopped and Codex lets the call through whatever the line ends with (codex-cli 0.163.0 source, `hooks/src/engine/command_runner.rs` and `events/pre_tool_use.rs`). Input the model types into a command it started earlier (`write_stdin`), such as an interactive shell, gets no PreToolUse hook, so a command typed there is not checked before it runs (a PostToolUse hook for the first command may come once it ends), and a shell command given another folder (`workdir`) is judged in the session's folder, since Codex hands a hook only the command (live Codex tests, 2026-12-01). Restart Codex if changed skills do not appear; a new conversation provides a clean instruction-loading check.

GitHub and local copies do not synchronize automatically. Update both deliberately; `scripts/install.py --check` lists what differs in either direction. Preserve existing unrelated global instructions and skills when reinstalling.
