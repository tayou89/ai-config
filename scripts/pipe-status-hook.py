#!/usr/bin/env python3
"""Before a shell command whose pipeline ends in `tail` or `head` after a program that does more than read, note that
the line's exit status is the trimmer's.

A pipeline's exit status is its last stage's unless `pipefail` is on, so `npm test 2>&1 | tail -5` exits 0 when the
tests fail. A session that judged a folder handover by such a status took a failure for success (2026-12-08), and
about 3,800 of 43,000 distinct shell commands of the week to 2026-12-27 had this shape, most of them test, lint, and
check runs. The notice reaches the session with the command's result, so it corrects how that result is read, not
what the same line runs after the pipe.

The hook reads the line with the shell guard's reader only when it holds a pipe and a trimmer's name, since reading
starts two shells. It leaves out pipelines of readers and text filters such as `rg … | sort | head`, trimmers that
feed another stage, and lines that turn `pipefail` on before the pipe or read the pipe's statuses. Pipes inside a
compound command that ends in a reader, and command substitutions in a trimmer's own arguments, are not followed.
It only adds the notice, so its own error lets the call through with a hook error notice (`hook_failure.py`).
"""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence
from typing import Any

from command_reading import is_cleanup_preview, is_reading_call
from hook_failure import OUTPUT_KEY, PRE_TOOL_USE, TOOL_INPUT_KEY, FailurePolicy, run_hook
from shell_command import CommandCall, expand_bare_command

_CONTEXT_KEY = "additionalContext"
_EVENT_NAME_KEY = "hookEventName"
_COMMAND_KEY = "command"
_PIPE = "|"
_TAIL = "tail"
_HEAD = "head"
_TRIMMERS = (_TAIL, _HEAD)
_TEXT_FILTERS = frozenset(
    {"awk", "gawk", "sed", "gsed", "sort", "uniq", "cut", "tr", "jq", "column", "wc", "tee", "nl", "fold", "rev"},
)
_INFORMATION_OPTIONS = frozenset({"--help", "--version", "-V"})
_SET_PROGRAM = "set"
_SHELL_PROGRAMS = frozenset({"bash", "sh", "zsh"})
_SETOPT_PROGRAM = "setopt"
_UNSETOPT_PROGRAM = "unsetopt"
_PIPEFAIL_OPTION = "pipefail"
_NO_PIPEFAIL_OPTION = "nopipefail"
_SET_ON_PREFIX = "-"
_SET_OFF_PREFIX = "+"
_SET_NAME_LETTER = "o"
_STATUS_ARRAY_PATTERN = re.compile(r"\$\{?(?:PIPESTATUS|pipestatus)\b")
_PROGRAM_OUTPUT = ""
_TAIL_NOTICE = "Pipe status: this line pipes {producer} into tail, so its exit status is tail's and stays 0 when {producer} fails. Turning on pipefail before the pipe, or shortening the saved output after the command ends, keeps {producer}'s own status."
_HEAD_NOTICE = "Pipe status: this line pipes {producer} into head, so its exit status is head's and stays 0 when {producer} fails. Shortening the saved output after the command ends keeps {producer}'s own status; pipefail with head can turn a success into 141 when head stops reading early."
FAILURE_POLICY = FailurePolicy.notice("pipe-status-hook")


def main() -> int:
    return run_hook(_make_output, FAILURE_POLICY)


def _make_output(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    command = str((hook_input.get(TOOL_INPUT_KEY) or {}).get(_COMMAND_KEY) or "")
    hidden_pipe = _find_hidden_pipe(command) if _has_trimmed_pipe_text(command) else None

    if hidden_pipe is not None:
        producer, trimmer = hidden_pipe
        template = _HEAD_NOTICE if trimmer == _HEAD else _TAIL_NOTICE

        return {OUTPUT_KEY: {_EVENT_NAME_KEY: PRE_TOOL_USE, _CONTEXT_KEY: template.format(producer=producer)}}
    else:
        return None


def _has_trimmed_pipe_text(command: str) -> bool:
    has_trimmer = any(trimmer in command for trimmer in _TRIMMERS)

    return _PIPE in command and has_trimmer and _STATUS_ARRAY_PATTERN.search(command) is None


def _find_hidden_pipe(command: str) -> tuple[str, str] | None:
    """The producer and trimmer of the first pipeline that ends in tail or head while pipefail is off; the reader lists
    calls in the order the line writes them, a pipeline's stages next to each other."""
    calls = expand_bare_command(command)
    pipefail_on = False

    for index, call in enumerate(calls):
        program = call.read_program_name()
        pipefail_on = _read_pipefail_state(call, pipefail_on)
        is_final_trimmer = program in _TRIMMERS and not _is_piped_onward(calls, index)
        producer = _find_producer(calls, index) if is_final_trimmer and not pipefail_on else None

        if producer is not None:
            return producer.read_program_name(), program
    return None


def _is_piped_onward(calls: Sequence[CommandCall], index: int) -> bool:
    return index + 1 < len(calls) and _is_fed_by_program(calls[index + 1])


def _find_producer(calls: Sequence[CommandCall], trimmer_index: int) -> CommandCall | None:
    """The leftmost stage before the trimmer that does more than read or filter text, walking back while each stage
    takes the previous one's output."""
    producer = None
    position = trimmer_index

    while position > 0 and _is_fed_by_program(calls[position]):
        position -= 1
        producer = producer if _is_reader(calls[position]) else calls[position]
    return producer


def _is_reader(call: CommandCall) -> bool:
    is_filter = call.read_program_name() in _TEXT_FILTERS and _is_fed_by_program(call)
    asks_information = any(argument in _INFORMATION_OPTIONS for argument in call.argv[1:])

    return is_filter or asks_information or is_reading_call(call) or is_cleanup_preview(call)


def _is_fed_by_program(call: CommandCall) -> bool:
    """Whether the call's input is another program's output: the reader gives that input as an empty text, and a call
    fed by a file through `<` names the file instead."""
    return _PROGRAM_OUTPUT in call.stdin_texts and not call.input_files


def _read_pipefail_state(call: CommandCall, pipefail_on: bool) -> bool:
    """Whether pipefail is on after the call, reading its words in order: bash `set -o pipefail` or `bash -o pipefail`
    turn it on and `+o` off, and zsh `setopt pipefail` or `PIPE_FAIL` turn it on and `unsetopt` or `no_pipefail` off."""
    program = call.read_program_name()
    state = pipefail_on
    previous = ""

    for argument in call.argv[1:]:
        state = _apply_pipefail_word(program, previous, argument.replace("_", "").lower(), state)
        previous = argument
    return state


def _apply_pipefail_word(program: str, previous: str, name: str, pipefail_on: bool) -> bool:
    takes_set_name = program == _SET_PROGRAM or program in _SHELL_PROGRAMS
    follows_name_option = previous.startswith((_SET_ON_PREFIX, _SET_OFF_PREFIX)) and _SET_NAME_LETTER in previous[1:]

    if takes_set_name and follows_name_option and name == _PIPEFAIL_OPTION:
        return previous.startswith(_SET_ON_PREFIX)
    elif program == _SETOPT_PROGRAM and name in (_PIPEFAIL_OPTION, _NO_PIPEFAIL_OPTION):
        return name == _PIPEFAIL_OPTION
    elif program == _UNSETOPT_PROGRAM and name == _PIPEFAIL_OPTION:
        return False
    else:
        return pipefail_on


if __name__ == "__main__":
    sys.exit(main())
