"""Read each AI tool's hook input as the input the checks judge, and turn their answer into that tool's answer.

Every hook script judges the input Claude Code sends and answers in Claude Code's form. A hook command names the
tool that runs it with `--tool <name>` or `--tool=<name>` as its first argument. A hook that answers through
`hook_failure.run_hook` gets its input and its answer passed through that tool's protocol there. A notice hook with an
entry of its own (bulletin, config sync, project goal, report check) selects the protocol the same way, reads its
input with `read_input`, and prints its answer with `print_answer`, so it keeps its own input handling, error text,
and order of printing and recording. Without the option the tool is Claude Code, whose input is parsed as it is and
whose answer passes unchanged. Codex (`--tool codex`) sends the same input with its own session file, and takes a
narrower answer that it drops whole when one field is unsupported, so its protocol writes only the fields Codex reads.
tool-coverage.json records which checks run in which tool, and what each tool's runs showed.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from patch_files import PATCH_TOOL, ShellPatch, read_shell_patch

TOOL_OPTION = "--tool"
CLAUDE_CODE = "claude-code"
CODEX = "codex"
_INLINE_NAME_START = f"{TOOL_OPTION}="
_MISSING_NAME_ERROR = "{option} needs the name of the AI tool that runs this hook"
_UNKNOWN_TOOL_ERROR = "{option} names an AI tool these hooks do not know: {name} (known: {known})"
_TRANSCRIPT_KEY = "transcript_path"
_TOOL_NAME_KEY = "tool_name"
_TOOL_INPUT_KEY = "tool_input"
_COMMAND_KEY = "command"
_CWD_KEY = "cwd"
_CODEX_SHELL_TOOL = "Bash"
_HOOK_OUTPUT_KEY = "hookSpecificOutput"
_EVENT_NAME_KEY = "hookEventName"
_DECISION_KEY = "decision"
_REASON_KEY = "reason"
_PERMISSION_KEY = "permissionDecision"
PERMISSION_REASON_KEY = "permissionDecisionReason"
_CONTEXT_KEY = "additionalContext"
_SYSTEM_MESSAGE_KEY = "systemMessage"
_PERMISSION_KEYS = frozenset({_PERMISSION_KEY, PERMISSION_REASON_KEY})
_TEXT_FIELDS = frozenset({_REASON_KEY, PERMISSION_REASON_KEY, _CONTEXT_KEY, _SYSTEM_MESSAGE_KEY})
_BLOCK = "block"
_ALLOW = "allow"
_DENY = "deny"
_ASK = "ask"
_PERMISSIONS = frozenset({_ALLOW, _DENY, _ASK})
_ASK_AS_DENY_PREFIX = (
    "Codex cannot ask the user before a call, so this hook refuses what it would have asked about. The user decides it"
    " where they talk: they run it themselves, or the session that started this one takes it on as a step of its own and"
    " asks them first where an ask test holds. What was meant to run and why:\n"
)
_UNKNOWN_EVENT_ERROR = "Codex takes no answer these hooks know how to write for {event}"
_UNKNOWN_FIELD_ERROR = "Codex drops a {event} answer holding {fields}, which it does not read"
_SPECIFIC_SHAPE_ERROR = "the {event} answer's {key} is not an object"
_EVENT_NAME_ERROR = "the answer names the event {name}, not {event}"
_BLOCK_ERROR = "Codex blocks only with decision {block} and a reason, not {decision} with {reason}"
_LONE_REASON_ERROR = "the answer gives {key} without the decision it explains"
_PERMISSION_ERROR = "Codex takes no permission decision {decision}"
_DENY_REASON_ERROR = "Codex refuses a deny without a reason"
_TEXT_FIELD_ERROR = "Codex drops a {event} answer whose {fields} is not text"
_TWO_DECISIONS_ERROR = (
    "the answer gives both {decision} and {permission}, which Codex and Claude Code weigh differently"
)


class ToolProtocol(Protocol):
    """How one AI tool hands a hook its input and reads the hook's answer to an event, and whether it can show a
    dialog before a call."""

    shows_dialogs: bool

    def read_input(self, text: str) -> Any:
        """The JSON value the tool sent, in the shape Claude Code sends; the hook checks that shape itself."""
        ...

    def write_output(self, event: str, output: dict[str, Any] | None) -> dict[str, Any] | None:
        """The answer to `event` in the tool's form, or None when there is none to give."""
        ...


class _ClaudeCodeProtocol:
    """Claude Code sends the input the checks judge and reads their answer as it is."""

    shows_dialogs = True

    def read_input(self, text: str) -> Any:
        return json.loads(text)

    def write_output(self, event: str, output: dict[str, Any] | None) -> dict[str, Any] | None:
        return output


@dataclass(frozen=True)
class _CodexAnswerShape:
    """The answer fields Codex reads for one event, leaving out those it refuses whatever their value: `continue`,
    `stopReason`, and `suppressOutput` before a call, `suppressOutput` after one, and a changed input or output."""

    fields: frozenset[str]
    specific_fields: frozenset[str]


_CODEX_SHAPES = {
    "PreToolUse": _CodexAnswerShape(
        frozenset({_HOOK_OUTPUT_KEY, _DECISION_KEY, _REASON_KEY, _SYSTEM_MESSAGE_KEY}),
        frozenset({_EVENT_NAME_KEY, _PERMISSION_KEY, PERMISSION_REASON_KEY, _CONTEXT_KEY}),
    ),
    "PostToolUse": _CodexAnswerShape(
        frozenset({_HOOK_OUTPUT_KEY, _DECISION_KEY, _REASON_KEY, _SYSTEM_MESSAGE_KEY}),
        frozenset({_EVENT_NAME_KEY, _CONTEXT_KEY}),
    ),
    "UserPromptSubmit": _CodexAnswerShape(
        frozenset({_HOOK_OUTPUT_KEY, _DECISION_KEY, _REASON_KEY, _SYSTEM_MESSAGE_KEY}),
        frozenset({_EVENT_NAME_KEY, _CONTEXT_KEY}),
    ),
    "SessionStart": _CodexAnswerShape(
        frozenset({_HOOK_OUTPUT_KEY, _SYSTEM_MESSAGE_KEY}),
        frozenset({_EVENT_NAME_KEY, _CONTEXT_KEY}),
    ),
    "Stop": _CodexAnswerShape(frozenset({_DECISION_KEY, _REASON_KEY, _SYSTEM_MESSAGE_KEY}), frozenset()),
}


class _CodexProtocol:
    """Codex 0.163.0 sends Claude Code's input, and reads an answer against a schema per event that refuses unknown
    fields, dropping the whole answer when one field is unsupported (hooks schema.rs and output_parser.rs, tried in
    isolated runs on 2026-12-01). So an answer Codex would drop raises, and the hook's failure policy decides."""

    shows_dialogs = False

    def read_input(self, text: str) -> Any:
        """Codex names its own session file in `transcript_path`, whose lines differ from Claude Code's, so the
        checks get no transcript rather than misread one; a shell line Codex applies as a patch itself reaches them as
        that patch tool's call, and one it may apply so but that cannot be read exactly raises PatchError."""
        value = json.loads(text)

        if isinstance(value, dict):
            return _convert_codex_input({key: item for key, item in value.items() if key != _TRANSCRIPT_KEY})
        else:
            return value

    def write_output(self, event: str, output: dict[str, Any] | None) -> dict[str, Any] | None:
        """Codex cannot ask before a call, so an ask becomes a deny that tells the model to hand the call to the user;
        an allow is dropped, since Codex passes the call without it and refuses an allow on its own."""
        shape = _CODEX_SHAPES.get(event)

        if not output:
            return None
        elif shape is None:
            raise ValueError(_UNKNOWN_EVENT_ERROR.format(event=event))
        else:
            _check_codex_answer(event, shape, output)
            return _convert_codex_answer(output) or None


CLAUDE_CODE_PROTOCOL = _ClaudeCodeProtocol()
_PROTOCOLS: dict[str, ToolProtocol] = {CLAUDE_CODE: CLAUDE_CODE_PROTOCOL, CODEX: _CodexProtocol()}


def select_protocol(arguments: Sequence[str]) -> ToolProtocol:
    """The protocol of the tool the hook's first argument names, or Claude Code's without the option."""
    return _find_protocol(read_tool_name(arguments))


def read_tool_name(arguments: Sequence[str]) -> str:
    """The name the hook's first argument gives the tool running it, Claude Code's without the option, and "" when
    the option names none.

    Only the first argument is read, so a command a hook wraps after its own options keeps every word it holds.
    """
    first = arguments[0] if arguments else ""

    if first == TOOL_OPTION:
        return arguments[1] if len(arguments) > 1 else ""
    elif first.startswith(_INLINE_NAME_START):
        return first[len(_INLINE_NAME_START) :]
    else:
        return CLAUDE_CODE


def print_answer(protocol: ToolProtocol, event: str, output: dict[str, Any] | None) -> None:
    """Print the answer to `event` in the tool's form, and nothing when there is none."""
    answer = protocol.write_output(event, output)

    if answer:
        print(json.dumps(answer))


def _find_protocol(name: str) -> ToolProtocol:
    if not name:
        raise ValueError(_MISSING_NAME_ERROR.format(option=TOOL_OPTION))
    elif name in _PROTOCOLS:
        return _PROTOCOLS[name]
    else:
        known = ", ".join(sorted(_PROTOCOLS))

        raise ValueError(_UNKNOWN_TOOL_ERROR.format(option=TOOL_OPTION, name=name, known=known))


def _convert_codex_input(value: dict[str, Any]) -> dict[str, Any]:
    """Codex applies a lone here-document fed to `apply_patch` itself, in the folder a leading `cd` names joined as
    written, and runs no shell for it (experiment e13 and invocation.rs, 2026-12-01), so the checks judge the patch
    tool's call it makes in place of the shell line."""
    shell_patch = _read_codex_shell_patch(value)

    if shell_patch is None:
        return value
    else:
        patch_input = {_COMMAND_KEY: shell_patch.text}
        folder = _join_codex_folder(value.get(_CWD_KEY), shell_patch.folder)

        return {**value, _TOOL_NAME_KEY: PATCH_TOOL, _TOOL_INPUT_KEY: patch_input, _CWD_KEY: folder}


def _read_codex_shell_patch(value: dict[str, Any]) -> ShellPatch | None:
    tool_input = value.get(_TOOL_INPUT_KEY)
    command = tool_input.get(_COMMAND_KEY) if isinstance(tool_input, dict) else None

    if value.get(_TOOL_NAME_KEY) == _CODEX_SHELL_TOOL and isinstance(command, str):
        return read_shell_patch(command)
    else:
        return None


def _join_codex_folder(cwd: object, folder: str | None) -> object:
    """Without a folder of the call's own, a relative `cd` folder is known only when the call runs."""
    if folder is None:
        return cwd
    elif isinstance(cwd, str):
        return os.path.join(cwd, folder)
    elif os.path.isabs(folder):
        return folder
    else:
        return None


def _convert_codex_answer(output: dict[str, Any]) -> dict[str, Any]:
    specific = output.get(_HOOK_OUTPUT_KEY)
    converted = _convert_specific_answer(specific) if specific else {}
    answer = {key: value for key, value in output.items() if key != _HOOK_OUTPUT_KEY}

    return {**answer, _HOOK_OUTPUT_KEY: converted} if set(converted) - {_EVENT_NAME_KEY} else answer


def _convert_specific_answer(specific: dict[str, Any]) -> dict[str, Any]:
    decision = specific.get(_PERMISSION_KEY)
    reason = str(specific.get(PERMISSION_REASON_KEY) or "")
    rest = {key: value for key, value in specific.items() if key not in _PERMISSION_KEYS}

    if decision == _DENY:
        return {**rest, _PERMISSION_KEY: _DENY, PERMISSION_REASON_KEY: reason}
    elif decision == _ASK:
        return {**rest, _PERMISSION_KEY: _DENY, PERMISSION_REASON_KEY: _ASK_AS_DENY_PREFIX + reason}
    else:
        return rest


def _check_codex_fields(event: str, fields: Iterable[str], known: frozenset[str]) -> None:
    unknown = sorted(set(fields) - known)

    if unknown:
        raise ValueError(_UNKNOWN_FIELD_ERROR.format(event=event, fields=", ".join(unknown)))


def _check_codex_texts(event: str, fields: dict[str, Any]) -> None:
    """Codex reads these fields only as text and drops an answer holding anything else in one."""
    wrong = sorted(key for key in _TEXT_FIELDS & set(fields) if not isinstance(fields[key], str))

    if wrong:
        raise TypeError(_TEXT_FIELD_ERROR.format(event=event, fields=", ".join(wrong)))


def _check_codex_block(output: dict[str, Any]) -> None:
    decision = output.get(_DECISION_KEY)
    reason = output.get(_REASON_KEY)

    if decision is None and reason is not None:
        raise ValueError(_LONE_REASON_ERROR.format(key=_REASON_KEY))
    elif decision is not None and (decision != _BLOCK or not _is_filled(reason)):
        raise ValueError(_BLOCK_ERROR.format(block=_BLOCK, decision=decision, reason=repr(reason)))


def _check_one_decision(output: dict[str, Any]) -> None:
    """Codex follows a permission decision and ignores the old-form decision beside it, so Codex and Claude Code
    could part on an answer holding both."""
    specific = output.get(_HOOK_OUTPUT_KEY)
    has_permission = isinstance(specific, dict) and _PERMISSION_KEY in specific

    if _DECISION_KEY in output and has_permission:
        raise ValueError(_TWO_DECISIONS_ERROR.format(decision=_DECISION_KEY, permission=_PERMISSION_KEY))


def _check_codex_permission(specific: dict[str, Any]) -> None:
    decision = specific.get(_PERMISSION_KEY)

    if decision is None and PERMISSION_REASON_KEY in specific:
        raise ValueError(_LONE_REASON_ERROR.format(key=PERMISSION_REASON_KEY))
    elif decision is not None and decision not in _PERMISSIONS:
        raise ValueError(_PERMISSION_ERROR.format(decision=decision))
    elif decision == _DENY and not _is_filled(specific.get(PERMISSION_REASON_KEY)):
        raise ValueError(_DENY_REASON_ERROR)


def _check_codex_specific(event: str, shape: _CodexAnswerShape, specific: Any) -> None:
    if not isinstance(specific, dict):
        raise TypeError(_SPECIFIC_SHAPE_ERROR.format(event=event, key=_HOOK_OUTPUT_KEY))
    elif specific.get(_EVENT_NAME_KEY) != event:
        raise ValueError(_EVENT_NAME_ERROR.format(name=specific.get(_EVENT_NAME_KEY), event=event))
    else:
        _check_codex_fields(event, specific, shape.specific_fields)
        _check_codex_texts(event, specific)
        _check_codex_permission(specific)


def _check_codex_answer(event: str, shape: _CodexAnswerShape, output: dict[str, Any]) -> None:
    _check_codex_fields(event, output, shape.fields)
    _check_codex_texts(event, output)
    _check_codex_block(output)
    _check_one_decision(output)
    if _HOOK_OUTPUT_KEY in output:
        _check_codex_specific(event, shape, output[_HOOK_OUTPUT_KEY])


def _is_filled(text: Any) -> bool:
    """Codex trims a reason before taking it, so one of spaces alone counts as none."""
    return isinstance(text, str) and bool(text.strip())
