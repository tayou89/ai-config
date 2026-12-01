"""Read each AI tool's hook input as the input the checks judge, and turn their answer into that tool's answer.

Every hook script judges the input Claude Code sends and answers in Claude Code's form. A hook command names the
tool that runs it with `--tool <name>` or `--tool=<name>` as its first argument. A hook that answers through
`hook_failure.run_hook` gets its input and its answer passed through that tool's protocol there. A notice hook with an
entry of its own (bulletin, config sync, project goal, report check) selects the protocol the same way, reads its
input with `read_input`, and prints its answer with `print_answer`, so it keeps its own input handling, error text,
and order of printing and recording. Without the option the tool is Claude Code, whose input is parsed as it is and
whose answer passes unchanged. tool-coverage.json records which checks run in which tool, and what each tool's runs
showed.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, Protocol

TOOL_OPTION = "--tool"
CLAUDE_CODE = "claude-code"
_INLINE_NAME_START = f"{TOOL_OPTION}="
_MISSING_NAME_ERROR = "{option} needs the name of the AI tool that runs this hook"
_UNKNOWN_TOOL_ERROR = "{option} names an AI tool these hooks do not know: {name} (known: {known})"


class ToolProtocol(Protocol):
    """How one AI tool hands a hook its input and reads the hook's answer to an event."""

    def read_input(self, text: str) -> Any:
        """The JSON value the tool sent, in the shape Claude Code sends; the hook checks that shape itself."""
        ...

    def write_output(self, event: str, output: dict[str, Any] | None) -> dict[str, Any] | None:
        """The answer to `event` in the tool's form, or None when there is none to give."""
        ...


class _ClaudeCodeProtocol:
    """Claude Code sends the input the checks judge and reads their answer as it is."""

    def read_input(self, text: str) -> Any:
        return json.loads(text)

    def write_output(self, event: str, output: dict[str, Any] | None) -> dict[str, Any] | None:
        return output


CLAUDE_CODE_PROTOCOL = _ClaudeCodeProtocol()
_PROTOCOLS: dict[str, ToolProtocol] = {CLAUDE_CODE: CLAUDE_CODE_PROTOCOL}


def select_protocol(arguments: Sequence[str]) -> ToolProtocol:
    """The protocol of the tool the hook's first argument names, or Claude Code's without the option.

    Only the first argument is read, so a command a hook wraps after its own options keeps every word it holds.
    """
    first = arguments[0] if arguments else ""

    if first == TOOL_OPTION:
        return _find_protocol(arguments[1] if len(arguments) > 1 else "")
    elif first.startswith(_INLINE_NAME_START):
        return _find_protocol(first[len(_INLINE_NAME_START) :])
    else:
        return CLAUDE_CODE_PROTOCOL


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
