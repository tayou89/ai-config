---
name: raise-effort
description: Raise this Opus session to xhigh for the rest of the current turn, keeping the conversation cache, to redo a step after a verified failure in it (a failing check it could not fix, a reviewer finding that reproduces, or the user's correction of something missed). Only when `$CLAUDE_EFFORT` reads high and the user did not choose this session's level.
effort: xhigh
---

# Raise Effort

This turn now runs at xhigh, the raise after a verified failure that `decisions-and-collaboration` "Model and effort for runs you start" sets: a skill's `effort` lasts until the turn ends, then the session's own level returns, and `CLAUDE_CODE_EFFORT_LEVEL`, when set, overrides it (Claude Code skills docs; tested 2026-12-06, Claude Code 2.1.337).

Use it again on a later turn only while the same failure is still being fixed; the next task starts from the table again.
