#!/usr/bin/env python3
"""Record each question shown to the user and put the user's recorded answer in front of a session before it asks.

A rule told sessions to look for the user's earlier answer before asking, yet
the same questions came back (repeated-questions report, 2026-11-30): nothing
put those answers in front of a session at the moment it asked. Context added
before a tool runs reaches the model only with the tool's result, after the
dialog was shown (Claude Code hooks reference, read 2026-11-30), so when a
recorded decision matches a question dialog or next-step box, this hook denies
it once with that decision; the same question asked again in the session goes
through. It records each question once it was shown (after a dialog with its
answer, after a box, at the end of a closing message that asks) and the next
human input, and attaches matching leads when the user writes. Leads that are
not recorded decisions never stop anything, and an error here never does.
"""

from __future__ import annotations

import datetime
import json
import re
import sys
from typing import Any

import question_log
from hook_failure import FailurePolicy, run_hook

FAILURE_POLICY = FailurePolicy.notice("question-log-hook")
_PRE_TOOL_USE = "PreToolUse"
_POST_TOOL_USE = "PostToolUse"
_STOP = "Stop"
_USER_PROMPT_SUBMIT = "UserPromptSubmit"
_WRAP_UP_TOOL = "mcp__ccd_turn__wrap_up"
_QUESTION_TOOL = "AskUserQuestion"
_QUESTION_TOOLS = (_QUESTION_TOOL, _WRAP_UP_TOOL)
_TOOL_NAME_KEY = "tool_name"
_HOOK_OUTPUT_KEY = "hookSpecificOutput"
_HOOK_EVENT_KEY = "hookEventName"
_NOTICE_PREFIX = "[PAST ANSWERS]"
_CHANNEL_DIALOG = "question dialog"
_CHANNEL_BOX = "next-step box"
_CHANNEL_CLOSING = "closing message"
_MINIMUM_SCORE = 3
_SHOWN_LIMIT = 3
_SHOWN_TEXT_LIMIT = 240
_CLOSING_TAIL_LIMIT = 900
_MACHINE_PREFIXES = ("<", "[STARTED", "Background (from", "Caveat:")
_QUESTION_PATTERN = re.compile(r"\?|까요|주세요|주십시오|할지|실지")
_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")


def main() -> int:
    return run_hook(_make_output, FAILURE_POLICY)


def _make_output(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    event = hook_input.get("hook_event_name")
    session = _to_text(hook_input.get("session_id"))
    transcript = _to_text(hook_input.get("transcript_path"))
    is_question_tool = hook_input.get(_TOOL_NAME_KEY) in _QUESTION_TOOLS

    question_log.remove_old_observations(datetime.date.today())
    if event == _PRE_TOOL_USE and is_question_tool:
        return _check_recorded_decision(_read_question(hook_input), session)
    elif event == _POST_TOOL_USE and is_question_tool:
        _record_shown_question(hook_input, session, transcript)
        return None
    elif event == _STOP:
        _record_closing_question(_to_text(hook_input.get("last_assistant_message")), session, transcript)
        return None
    elif event == _USER_PROMPT_SUBMIT:
        return _record_user_input(_to_text(hook_input.get("prompt")), session)
    else:
        return None


def _check_recorded_decision(question: str, session: str) -> dict[str, Any] | None:
    search = question_log.find_matches(question, _MINIMUM_SCORE, _SHOWN_LIMIT)
    decisions = [match for match in search.matches if match.source == question_log.SOURCE_DECISION]

    if question.strip() and decisions and question_log.mark_checked(session, question_log.make_question_key(question)):
        reason = (
            f"{_NOTICE_PREFIX} The user already answered a question like this; read the recorded answer below "
            "and ask only what it does not cover (a different target, cost, audience, or effect, or a withdrawal). "
            "Asking the same question again goes through.\n" + _format_matches(decisions, search.failures)
        )

        return {
            _HOOK_OUTPUT_KEY: {
                _HOOK_EVENT_KEY: _PRE_TOOL_USE,
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
    else:
        return None


def _record_shown_question(hook_input: dict[str, Any], session: str, transcript: str) -> None:
    question = _read_question(hook_input)

    if question.strip():
        if hook_input.get(_TOOL_NAME_KEY) == _QUESTION_TOOL:
            answer = _read_dialog_answer(hook_input.get("tool_response"))

            question_log.add_answer(session, _CHANNEL_DIALOG, question, answer, transcript)
        else:
            question_log.add_question(session, _CHANNEL_BOX, question, transcript)


def _record_closing_question(message: str, session: str, transcript: str) -> None:
    paragraphs = [
        paragraph for paragraph in _PARAGRAPH_BREAK.split(message[-_CLOSING_TAIL_LIMIT:]) if paragraph.strip()
    ]
    asking = [paragraph for paragraph in paragraphs if _QUESTION_PATTERN.search(paragraph)]

    if asking:
        question_log.add_question(session, _CHANNEL_CLOSING, "\n\n".join(asking), transcript)


def _record_user_input(prompt: str, session: str) -> dict[str, Any] | None:
    if prompt.strip() and not prompt.lstrip().startswith(_MACHINE_PREFIXES):
        context = _make_context(prompt)

        question_log.add_input(session, prompt)
        return context
    else:
        return None


def _make_context(text: str) -> dict[str, Any] | None:
    search = question_log.find_matches(text, _MINIMUM_SCORE, _SHOWN_LIMIT)

    if search.matches or search.failures:
        context = (
            f"{_NOTICE_PREFIX} Past answers that share words with this: an observation pairs a question with the "
            "next input and is unconfirmed until its source is read.\n"
            + _format_matches(search.matches, search.failures)
        )

        return {_HOOK_OUTPUT_KEY: {_HOOK_EVENT_KEY: _USER_PROMPT_SUBMIT, "additionalContext": context}}
    else:
        return None


def _format_matches(matches: list[question_log.Match], failures: list[str]) -> str:
    lines = [
        f"- {match.source}, {match.date or 'undated'}: {match.terms} "
        f"{question_log.mask_secrets(match.text)[:_SHOWN_TEXT_LIMIT]} ({match.place})"
        for match in matches
    ]
    incomplete = (
        [f"- search incomplete, so a missing answer is not no answer: {'; '.join(failures)}"] if failures else []
    )

    return "\n".join([*lines, *incomplete])


def _read_question(hook_input: dict[str, Any]) -> str:
    tool_input = hook_input.get("tool_input") or {}

    if hook_input.get(_TOOL_NAME_KEY) == _QUESTION_TOOL:
        return "\n".join(_to_text(question.get("question")) for question in tool_input.get("questions") or [])
    else:
        return _to_text(tool_input.get("ask"))


def _read_dialog_answer(response: object) -> str:
    answers = response.get("answers") if isinstance(response, dict) else None

    if isinstance(answers, dict):
        return "\n".join(_to_text(answer) for answer in answers.values())
    else:
        return json.dumps(response, ensure_ascii=False) if response is not None else ""


def _to_text(value: object) -> str:
    return "" if value is None else str(value)


if __name__ == "__main__":
    sys.exit(main())
