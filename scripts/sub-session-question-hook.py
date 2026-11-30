#!/usr/bin/env python3
"""Keep a session another session started from treating the user as its starter.

- PreToolUse on a question dialog: an open dialog keeps the turn running, so
  a message the starting session sends meanwhile, such as the user's answer it
  relayed after asking the same question, waits in the queue, and stopping the
  session is refused while it waits for the user (seen 2026-11-13). The
  next-step box question in the desktop app, or the closing message in a
  terminal, ends the turn and still lets the user answer in this session
  (`session-management` "Working alongside other sessions", user decision,
  2026-11-13), so the dialog is denied.
- Stop: the starting session closes this one when its task is done, so the
  post-completion session advice in CLAUDE.md "Miscellaneous" leaves `/clear`
  and `/compact` advice out here; a session started in Orca gave it anyway on 2026-11-29. A
  closing message that names either, a Korean particle right after it
  included, is continued once, and one that only mentions them, such as the
  context-threshold proposal `collaboration-core` asks of every session, can
  stand. Claude Code marks a turn another Stop hook already continued the
  same way, so such a turn passes here too.

Lineage comes from `session_lineage`: the desktop app's session records, or,
for a session without one, the mark on the first line of its brief. A
top-level session, one moved to the top level or started as top-level, a
subagent's call, and a session whose lineage cannot be read pass.
SUB_SESSION_QUESTION=off in the settings env turns the hook off, and any
failure lets the call or the closing message through with a hook error notice
(`hook_failure.py`), since the user may be waiting to answer.
"""

from __future__ import annotations

import os
import re
import sys
from typing import Any

from hook_failure import FailurePolicy, run_hook
from session_lineage import LineageSource, find_lineage_source

_HOOK_NAME = "sub-session-question-hook"
FAILURE_POLICY = FailurePolicy.notice(_HOOK_NAME)
_SWITCH_VARIABLE = "SUB_SESSION_QUESTION"
_SWITCH_OFF = "off"
_EVENT_KEY = "hook_event_name"
_TOOL_NAME_KEY = "tool_name"
_AGENT_ID_KEY = "agent_id"
_TRANSCRIPT_PATH_KEY = "transcript_path"
_MESSAGE_KEY = "last_assistant_message"
_STOP_ACTIVE_KEY = "stop_hook_active"
_PRE_TOOL_USE = "PreToolUse"
_STOP = "Stop"
_QUESTION_TOOL = "AskUserQuestion"
_QUESTION_TAG = "[SUB-SESSION QUESTION]"
_QUESTION_CAUSE = (
    f"{_QUESTION_TAG} Another session started this one, and an open question dialog keeps this turn running, so an "
    "answer that session relays waits in the queue and it cannot stop this session."
)
_QUESTION_PLACES = {
    LineageSource.APP_RECORD: (
        "Ask as the mcp__ccd_turn__wrap_up question, with the options in the closing message, and end the turn; "
        "the user can still answer in this session."
    ),
    LineageSource.BRIEF_LINE: (
        "Ask in the closing message, with the options there, and end the turn; the user can still answer in this "
        "session."
    ),
}
_ADVICE_PATTERN = re.compile(r"(?<![A-Za-z0-9_/])/(?:clear|compact)(?![A-Za-z0-9_-])")
_ADVICE_REASON = (
    "[SUB-SESSION ADVICE] Another session started this one and closes it when its task is done, so CLAUDE.md "
    '"Post-completion session advice" leaves /clear and /compact advice out of its closing message. A message that '
    "only mentions them, such as the context-threshold proposal in collaboration-core, can stand as it is."
)


def main() -> int:
    return run_hook(_make_hook_output, FAILURE_POLICY)


def _make_hook_output(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    if _is_checked_question(hook_input):
        return _make_question_decision(find_lineage_source(_read_transcript_path(hook_input)))
    elif _is_checked_closing(hook_input):
        return _make_closing_decision(hook_input)
    else:
        return None


def _make_question_decision(source: LineageSource | None) -> dict[str, Any] | None:
    if source is not None:
        decision = {
            "hookEventName": _PRE_TOOL_USE,
            "permissionDecision": "deny",
            "permissionDecisionReason": f"{_QUESTION_CAUSE} {_QUESTION_PLACES[source]}",
        }

        return {"hookSpecificOutput": decision}
    else:
        return None


def _make_closing_decision(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    message = hook_input.get(_MESSAGE_KEY)

    if (
        isinstance(message, str)
        and _ADVICE_PATTERN.search(message)
        and find_lineage_source(_read_transcript_path(hook_input)) is not None
    ):
        return {"decision": "block", "reason": _ADVICE_REASON}
    else:
        return None


def _is_checked_question(hook_input: dict[str, Any]) -> bool:
    """A subagent shares the session's variables but its dialog is not the session's turn, so it is not checked."""
    return (
        _is_session_event(hook_input)
        and hook_input.get(_EVENT_KEY) == _PRE_TOOL_USE
        and hook_input.get(_TOOL_NAME_KEY) == _QUESTION_TOOL
    )


def _is_checked_closing(hook_input: dict[str, Any]) -> bool:
    """A closing message the hook already continued once passes, so the turn cannot loop."""
    is_stop = hook_input.get(_EVENT_KEY) == _STOP

    return _is_session_event(hook_input) and is_stop and not hook_input.get(_STOP_ACTIVE_KEY)


def _is_session_event(hook_input: dict[str, Any]) -> bool:
    return os.environ.get(_SWITCH_VARIABLE) != _SWITCH_OFF and not hook_input.get(_AGENT_ID_KEY)


def _read_transcript_path(hook_input: dict[str, Any]) -> str | None:
    path = hook_input.get(_TRANSCRIPT_PATH_KEY)

    return path if isinstance(path, str) and path else None


if __name__ == "__main__":
    sys.exit(main())
