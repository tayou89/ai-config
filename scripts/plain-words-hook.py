#!/usr/bin/env python3
"""Keep internal words out of what the user reads when a decision is asked.

A rule asks for everyday words, yet a session that had it loaded explained a
decision twice in labels from its brief and in names it had coined, and the
user could not answer. The next-step box is drawn before the closing message
is written, so a box or question dialog holding an identifier (a commit
number, a command option, an exit code, a file name or path, or code) is sent
back to be rewritten, and a next-step box that asks a decision carries a
notice to the closing message that follows it. The hook cannot tell a plain
word from an internal one, so the notice names the kinds of words that
confused the user instead of listing words: a replay showed that quoted
labels taken from briefs were mostly the user's own answers, screen copy, and
session names.

Apps without that box (Orca and other terminals) ask in the closing message,
where nothing checked the words, and the re-asks of 11-29 to 12-01 came from
there; the past-answers search a session runs before asking was skipped in 42
of 47 such asks on 12-01. So the search's result gets the same notice, with
the names this conversation used that the user never wrote as clues, and a
closing message that asks a decision in a turn with neither that search nor a
box or dialog is continued once with the search's result and the notice. The
continued reply follows the one already shown, so the notice before asking is
the main path and the continuation the fallback. Both quote the user's last
inputs, masked before they are cut, and say that a choice those words already
make goes ahead with its undo unless an ask test still holds, since on
2026-12-23 a session asked twice about a choice the user had just made in a
hedged sentence, and a continuation that offered only restating the question
kept it asked. Telling a question and its
names apart is in `plain_words.py`, which reads plain text so other tools'
hooks can use it.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import plain_words
import question_log
import tool_calls
from hook_failure import FailurePolicy, run_hook
from secret_prose import MASKED_ANSWER, asks_for_secret

FAILURE_POLICY = FailurePolicy.notice("plain-words-hook")
_PRE_TOOL_USE = "PreToolUse"
_POST_TOOL_USE = "PostToolUse"
_STOP = "Stop"
_WRAP_UP_TOOL = "mcp__ccd_turn__wrap_up"
_QUESTION_TOOL = question_log.QUESTION_TOOL
_HOOK_OUTPUT_KEY = "hookSpecificOutput"
_HOOK_EVENT_KEY = "hookEventName"
_ADDITIONAL_CONTEXT_KEY = "additionalContext"
_TYPE_KEY = "type"
_TEXT_KEY = "text"
_ASK_FIELD = "ask"
_LABEL_FIELD = "label"
_NOTICE_PREFIX = "[PLAIN WORDS]"
_RULE_NAME = '`collaboration-core` "Plain replies and labels"'
_MAXIMUM_LISTED = 8
_IDENTIFIER_PATTERNS = {
    "commit number": re.compile(
        r"(?<![0-9A-Za-z_/.#-])(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}(?![0-9A-Za-z_/-])(?!\.[0-9A-Za-z])"
    ),
    "command option": re.compile(r"(?<![0-9A-Za-z_-])--[a-z][a-z0-9-]+"),
    "exit code": re.compile(r"(?:\bexit(?:\s?code)?|종료)\s?(?:코드\s?)?\d+(?!\s?(?:분|초|시|개|번|줄|%))"),
    "file name": re.compile(
        r"(?<![0-9A-Za-z_/.~-])(?![A-Z][A-Za-z0-9]*\.js(?![0-9A-Za-z_]))"
        r"(?:~/|\.{1,2}/|/)?(?:[0-9A-Za-z_.-]+/)*"
        r"\.?[0-9A-Za-z_-]+(?:\.[0-9A-Za-z_-]+)*"
        r"\.(?:py|md|jsonl?|tsx?|jsx?|mjs|toml|ya?ml|sh|env|lock|cfg|ini)(?![0-9A-Za-z_/-])"
        r"|(?<![0-9A-Za-z_/.-])\.env(?![0-9A-Za-z_.-])"
    ),
    "code": re.compile(r"`[^`\n]+`"),
}
_IGNORED_SPANS = (
    re.compile(r"\[[^\]\n]*\]\([^)\n]*\)"),
    re.compile(r"https?://\S+"),
    re.compile(r"\blocal_[0-9a-f-]{8,}"),
)
_QUESTION_TOOLS = (_WRAP_UP_TOOL, _QUESTION_TOOL)
_ENCODING = "utf-8"
_USER_TYPE = "user"
_ASSISTANT_TYPE = "assistant"
_RECENT_MESSAGES = 5
_ITEM_SENTENCE = "Each item the user decides reads on its own when it says what the thing is in words about their work, why it is asked now (the request it came from), and what a yes and a no change"
_SETTLED_RULE = '`decisions-and-collaboration` "Handling decision status"'
_SETTLED_CASE = 'a choice that the user\'s own statements on that matter (not words that say they are still torn, muse, or ask your view, even while leaning toward an option) or a confirmed past answer for the same target, conditions, cost, audience, and effect already make, even against an earlier decision of theirs, unless test (1), (2), or (3) of `collaboration-core` "Tools and permissions" holds for a step, it changes those tests or stops an ask, or it departs from a recorded goal those words do not explicitly change'
_RECENT_INPUTS = 3
_INPUT_QUOTE_LIMIT = 200
_SEARCH_NOTICE = f"{_NOTICE_PREFIX} The user's last inputs, oldest first: {{inputs}}. A question to the user may follow this search; none is needed for {_SETTLED_CASE}, which goes ahead with its undo reported ({_SETTLED_RULE}). {_ITEM_SENTENCE}; names this conversation used that the user never wrote: {{names}}."
_CLOSING_REASON = f"{_NOTICE_PREFIX} This closing message asks the user to decide, in a turn that ran no past-answers search and showed no next-step box or question dialog. Past answers that share its words:\n{{answers}}\nThe user's last inputs, oldest first: {{inputs}}.\n{_ITEM_SENTENCE}; names this conversation used that the user never wrote: {{names}}. A short follow-up can restate only the question in everyday words, say in one line that it stands as written, or, for {_SETTLED_CASE}, withdraw the question and go ahead in this turn, reporting its undo ({_RULE_NAME}; {_SETTLED_RULE})."
_NO_NAMES = "none found"
_NO_INPUTS = "none typed in this session"
_UNKNOWN_TIME = "time unknown"
_TIMESTAMP = re.compile(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(Z|[+-]\d{2}:\d{2})?")
_UTC_ZONES = frozenset({"Z", "+00:00", "-00:00"})
_CUT_MARK = "…"
_NO_ANSWERS = "- none found"
_DECISION_NOTICE = f"{_NOTICE_PREFIX} The closing message comes next and asks the user to decide. Describe each choice by what it does, in words the user has used or everyday ones: a developer word (main, branch, pull request, hook), a label from a brief or another session's message, and a name coined earlier in this conversation, Korean renamings included, each need a plain sentence in its place ({_RULE_NAME})."


@dataclass
class _Conversation:
    entry_count: int = 0
    user_texts: list[str] = field(default_factory=list)
    user_quotes: list[str] = field(default_factory=list)
    assistant_texts: list[str] = field(default_factory=list)
    box_questions: list[str] = field(default_factory=list)
    closing_question: str = ""
    turn_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def is_secret_asked(self) -> bool:
        """Judged on the text the question log records, so the user's next words are quoted only as a mark, as that
        log keeps them."""
        return any(asks_for_secret(question) for question in [*self.box_questions, self.closing_question] if question)

    def is_checked_before_asking(self) -> bool:
        return any(
            name in _QUESTION_TOOLS or _runs_past_answers_search(name, tool_input)
            for name, tool_input in self.turn_calls
        )


def main() -> int:
    return run_hook(_make_output, FAILURE_POLICY)


def _make_output(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    event = hook_input.get("hook_event_name")
    tool_name = _to_text(hook_input.get("tool_name"))
    tool_input = hook_input.get("tool_input") or {}
    transcript = _to_text(hook_input.get("transcript_path"))

    if event == _PRE_TOOL_USE and tool_name in _QUESTION_TOOLS:
        return _make_box_output(tool_name, tool_input)
    elif event == _POST_TOOL_USE and _runs_past_answers_search(tool_name, tool_input):
        return _make_search_notice(_read_conversation(transcript))
    elif event == _STOP and not hook_input.get("stop_hook_active"):
        return _make_closing_decision(_to_text(hook_input.get("last_assistant_message")), transcript)
    else:
        return None


def _make_search_notice(conversation: _Conversation) -> dict[str, Any]:
    recent = [question_log.mask_secrets(text) for text in conversation.assistant_texts[-_RECENT_MESSAGES:]]
    names = plain_words.list_unshared_names(recent, conversation.user_texts, _MAXIMUM_LISTED)
    notice = _SEARCH_NOTICE.format(inputs=_join_recent_inputs(conversation), names=", ".join(names) or _NO_NAMES)

    return {
        _HOOK_OUTPUT_KEY: {_HOOK_EVENT_KEY: _POST_TOOL_USE, _ADDITIONAL_CONTEXT_KEY: question_log.mask_secrets(notice)}
    }


def _join_recent_inputs(conversation: _Conversation) -> str:
    return "; ".join(conversation.user_quotes[-_RECENT_INPUTS:]) or _NO_INPUTS


def _quote_user_input(text: str, timestamp: str, secret_asked: bool) -> str:
    """Masks before cutting, since a cut can split a secret from the label that lets the masker find it."""
    masked = MASKED_ANSWER if secret_asked else question_log.mask_secrets(text)
    words = " ".join(masked.split())
    mark = _CUT_MARK if len(words) > _INPUT_QUOTE_LIMIT else ""

    return f'{_format_time(timestamp)} "{mark}{words[-_INPUT_QUOTE_LIMIT:]}"'


def _format_time(timestamp: str) -> str:
    found = _TIMESTAMP.fullmatch(timestamp)

    if found:
        zone = " UTC" if found.group(3) in _UTC_ZONES else ""

        return f"{found.group(1)} {found.group(2)}{zone}"
    else:
        return _UNKNOWN_TIME


def _make_closing_decision(message: str, transcript: str) -> dict[str, Any] | None:
    conversation = _read_conversation(transcript) if plain_words.asks_decision(message) else _Conversation()

    if conversation.entry_count and not conversation.is_checked_before_asking():
        question = question_log.mask_secrets(message)[-plain_words.CLOSING_TAIL_LIMIT :]
        search = question_log.find_matches(question, question_log.CONTEXT_MINIMUM_SCORE, question_log.CONTEXT_LIMIT)
        answers = question_log.format_matches(search.matches, search.failures, question_log.CONTEXT_TEXT_LIMIT)
        names = plain_words.list_unshared_names([question], conversation.user_texts, _MAXIMUM_LISTED)
        reason = _CLOSING_REASON.format(
            answers=answers or _NO_ANSWERS,
            inputs=_join_recent_inputs(conversation),
            names=", ".join(names) or _NO_NAMES,
        )

        return {"decision": "block", "reason": question_log.mask_secrets(reason)}
    else:
        return None


def _read_conversation(transcript: str) -> _Conversation:
    conversation = _Conversation()
    unreadable = 0

    if transcript:
        with Path(transcript).open(encoding=_ENCODING, errors="replace") as lines:
            for line in lines:
                entry = _parse_entry(line)

                unreadable += entry is None and bool(line.strip())
                _add_entry(conversation, entry or {})
    if unreadable:
        raise ValueError(
            f"{unreadable} transcript lines are not JSON, so whether this turn searched past answers is unknown"
        )
    else:
        return conversation


def _parse_entry(line: str) -> dict[str, Any] | None:
    try:
        entry = json.loads(line)

        return entry if isinstance(entry, dict) else None
    except json.JSONDecodeError:
        return None


def _add_entry(conversation: _Conversation, entry: dict[str, Any]) -> None:
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    blocks = [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []
    is_main_chain = bool(entry) and not entry.get("isSidechain") and not entry.get("isMeta")
    is_user_entry = entry.get(_TYPE_KEY) == _USER_TYPE and not entry.get("isCompactSummary")
    is_prompt = is_user_entry and not any(block.get(_TYPE_KEY) == "tool_result" for block in blocks)

    conversation.entry_count += bool(entry)
    if is_main_chain and entry.get(_TYPE_KEY) == _ASSISTANT_TYPE:
        _add_assistant_blocks(conversation, blocks)
    elif is_main_chain:
        texts = question_log.list_content_texts(content) if is_user_entry else []
        queued_texts = question_log.list_queued_prompt_texts(entry)

        _add_user_texts(conversation, texts, is_prompt, queued_texts, _to_text(entry.get("timestamp")))


def _add_user_texts(
    conversation: _Conversation,
    texts: list[str],
    is_prompt: bool,
    queued_texts: list[str],
    timestamp: str,
) -> None:
    """A prompt with a part that opens a turn opens one, each part judged apart, since the desktop app puts a reminder
    part of its own before the user's message (re-review 2026-12-27: no turn opened in the desktop app); the user's
    words count from a prompt's parts, from what they typed into a permission dialog beside a tool's result, and from
    a message queued during a turn, which opens no turn. The notices quote them with their time from where the user's
    words start, as the question log reads a prompt, so a program's notice before them is never offered as theirs."""
    human_texts = [text for text in texts if question_log.is_human_text(text)]
    queued_words = [words for words in map(question_log.find_queued_human_text, queued_texts) if words]
    quoted_words = [
        question_log.find_queued_human_text(text) or question_log.remove_app_context(text) for text in human_texts
    ]
    secret_asked = conversation.is_secret_asked()

    if is_prompt and any(question_log.is_turn_input(text) for text in texts):
        conversation.turn_calls = []
    conversation.user_texts.extend([*map(question_log.remove_app_context, human_texts), *queued_words])
    conversation.user_quotes.extend(
        _quote_user_input(words, timestamp, secret_asked) for words in [*quoted_words, *queued_words]
    )
    if human_texts or queued_words:
        conversation.box_questions = []
        conversation.closing_question = ""


def _add_assistant_blocks(conversation: _Conversation, blocks: list[dict[str, Any]]) -> None:
    for block in blocks:
        tool_name = _to_text(block.get("name"))
        tool_input = _to_input(block.get("input"))

        if block.get(_TYPE_KEY) == _TEXT_KEY:
            conversation.assistant_texts.append(_to_text(block.get(_TEXT_KEY)))
            conversation.closing_question = question_log.read_asking_paragraphs(conversation.assistant_texts[-1])
        elif block.get(_TYPE_KEY) == "tool_use":
            conversation.turn_calls.append((tool_name, tool_input))
            if tool_name in _QUESTION_TOOLS:
                conversation.box_questions.append(question_log.read_box_question(tool_name, tool_input))


def _runs_past_answers_search(tool_name: str, tool_input: dict[str, Any]) -> bool:
    command = _to_text(tool_input.get(tool_calls.COMMAND_KEY))

    if tool_name in tool_calls.SHELL_TOOLS and question_log.PAST_ANSWERS_SCRIPT in command:
        return any(_is_search_call(call.argv) for call in tool_calls.list_line_calls(command, None))
    else:
        return False


def _is_search_call(argv: list[str]) -> bool:
    return any(
        Path(word).name == question_log.PAST_ANSWERS_SCRIPT
        and argv[index + 1 : index + 2] == [question_log.FIND_COMMAND]
        for index, word in enumerate(argv)
    )


def _find_identifiers(text: str) -> list[str]:
    prose = text

    for pattern in _IGNORED_SPANS:
        prose = pattern.sub(" ", prose)
    found = [
        f"{match.group(0)} ({kind})"
        for kind, pattern in _IDENTIFIER_PATTERNS.items()
        for match in pattern.finditer(prose)
    ]

    return list(dict.fromkeys(found))


def _make_box_output(tool_name: str, tool_input: dict[str, Any]) -> dict[str, Any] | None:
    identifiers = _find_identifiers("\n".join(_read_box_fields(tool_name, tool_input)))

    if identifiers:
        listed = ", ".join(identifiers[:_MAXIMUM_LISTED])
        reason = f"{_NOTICE_PREFIX} The user reads these fields: {listed}. Say what each one is or does in everyday words, or leave it out, then call the tool again ({_RULE_NAME})."

        return {
            _HOOK_OUTPUT_KEY: {
                _HOOK_EVENT_KEY: _PRE_TOOL_USE,
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            },
        }
    elif _asks_decision(tool_name, tool_input):
        return {_HOOK_OUTPUT_KEY: {_HOOK_EVENT_KEY: _PRE_TOOL_USE, _ADDITIONAL_CONTEXT_KEY: _DECISION_NOTICE}}
    else:
        return None


def _read_box_fields(tool_name: str, tool_input: dict[str, Any]) -> list[str]:
    if tool_name == _WRAP_UP_TOOL:
        actions = tool_input.get("actions") or []
        labels = [_to_text(action.get(_LABEL_FIELD)) for action in actions if not action.get("action")]

        return [_to_text(tool_input.get("recap")), _to_text(tool_input.get(_ASK_FIELD)), *labels]
    else:
        fields = []

        for question in tool_input.get("questions") or []:
            fields.extend([_to_text(question.get("question")), _to_text(question.get("header"))])
            for option in question.get("options") or []:
                fields.extend([_to_text(option.get(_LABEL_FIELD)), _to_text(option.get("description"))])
        return fields


def _asks_decision(tool_name: str, tool_input: dict[str, Any]) -> bool:
    return tool_name == _WRAP_UP_TOOL and bool(_to_text(tool_input.get(_ASK_FIELD)).strip())


def _to_input(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _to_text(value: object) -> str:
    return "" if value is None else str(value)


if __name__ == "__main__":
    sys.exit(main())
