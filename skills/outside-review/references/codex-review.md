# Codex reviews

Read this before any review on Codex, which runs only while the user subscribes to it (not since 2026-12-11); `SKILL.md` section 1 says when. Everything else in `SKILL.md` applies to Codex too.

## Before running

- For design-tool work on Codex, give the reviewer the nodes as links to read itself: Codex reaches Figma through its Figma plugin, which `codex mcp list` does not show (codex-cli 0.163.0, checked 2026-11-16), so do not conclude from that list that it cannot, and do not send exported captures in place of the nodes.
- For a Codex review, reserve the review's share with `python3 ~/.claude/skills/agent-usage/codex-budget.py reserve --kind review --percent 3 --topic <topic> --session ${CLAUDE_SESSION_ID}`, which reads Codex's weekly quota without spending it. If it is refused, the read fails, or `python3 ~/.claude/skills/outside-review/codex-limits.py` shows a five-hour window 90% used or more, say so with the reset time and use the same-family fallback in `SKILL.md` section 2, since a review cut off by the limit wastes what it already spent. Close the reservation with `codex-budget.py update <id> --state done` when the review ends. If `codex-limits.py` reports `running_reviews` of 2 or more, wait with a Monitor until-loop on that count until one finishes, then read the quota again: reviews that start together, as after a quota reset or a plan change, spend the week at once, and the last ones risk being cut off.

## The run

On Codex, the script starts Codex only after the budget tool marks the brief's reservation running, which it does only for this session's unused, unexpired review reservation, and otherwise says why and starts nothing, so reserve again rather than reuse an id (decision 2026-12-06). It runs `codex exec` read-only on the model and effort `SKILL.md` section 2 names, with the brief after `--` so its text never becomes an option, `--skip-git-repo-check` outside a repository, and stdin closed. It writes the answer to `review-<topic>.md` and Codex's progress to `review-<topic>.log` beside the brief, masked a line at a time, creating both as new files and refusing a name that already exists or is a link, so give a rerun a new topic. It reports a failed review on a nonzero exit, an empty answer, or an answer or log it could not write whole (exit 4). Codex's own command rules and connected tools, such as its browser tool, still apply inside the run, as in any review.

## The brief

- on its first line, `Budget reservation: <id>` with the id the review's reservation printed, so the budget tool counts the run as review use wherever it runs;
- when the reviewer will drive `ego-browser` and `~/.codex/rules/` allows it, to pass each script as `ego-browser nodejs -e '<script>'` (multi-line inside the quotes is fine), or a longer script written to a file as `ego-browser nodejs -e 'await import("<absolute path>")'` (using `globalThis.taskSpace` inside it): that form matches the allow rule and runs directly, while a heredoc or `< file` is sandboxed, fails, and starts an automatic approval review run each time it is escalated, and to capture pages with it rather than starting Chrome, which aborts inside the sandbox and shows the user a crash dialog;
