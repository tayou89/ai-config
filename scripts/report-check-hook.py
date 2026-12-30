#!/usr/bin/env python3
"""Notice the shape problems of a report right after it is written to a notes folder, and an oversized memory index.

A PostToolUse hook on Edit and Write, and on Codex's apply_patch and the shell
lines that run a patch program, whose patch may write several files. When a
written file is a Markdown
report in a project notes folder or in a session folder of the app's notes
folder (not an index), it
runs the checks in `report_check.py` and, if any finds a problem, adds a
`[REPORT CHECK]` notice with what it measured, so the session fixes the
report before handing it over (user decision, 2026-11-16); a document the
knowledge vault reads for lessons also gets a missing or empty lessons section
named (user decision, 2026-11-23). A written Claude
memory index (`~/.claude/projects/<project>/memory/MEMORY.md`) over its budget
gets the same notice, since the whole index rides along in every session of its
project and nothing else measures it. It never blocks, and any failure leaves
the write as it was.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from report_check import (
    INDEX_FILE_NAME,
    check_memory_index,
    check_report_file,
    format_findings,
    is_memory_index,
    is_notes_report,
)
from tool_calls import list_patch_results
from tool_protocol import print_answer, select_protocol

_TOOL_NAME_KEY = "tool_name"
_TOOL_INPUT_KEY = "tool_input"
_FILE_PATH_KEY = "file_path"
_CWD_KEY = "cwd"
_NOTICE_SEPARATOR = "\n"
_HOOK_OUTPUT_KEY = "hookSpecificOutput"
_HOOK_EVENT_KEY = "hookEventName"
_CONTEXT_KEY = "additionalContext"
_POST_TOOL_USE = "PostToolUse"
_ENCODING = "utf-8"
_NOTICE = "[REPORT CHECK] {findings}. The report-writing skill's limits cover these; a finding that stays gets its reason in the report."
_MEMORY_NOTICE = '[REPORT CHECK] {findings} The rule-writing skill\'s "Size" sets this budget.'


def main() -> int:
    try:
        protocol = select_protocol(sys.argv[1:])
        hook_input = protocol.read_input(sys.stdin.read())

        print_answer(protocol, _POST_TOOL_USE, make_output(hook_input))
    except Exception as error:
        # The notice is advisory: a failure must not disturb the write it follows.
        print(f"report-check-hook: {type(error).__name__}: {error}", file=sys.stderr)
    return 0


def make_output(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    notices = [
        notice
        for file_path in _list_written_files(hook_input)
        for notice in [*_make_report_notices(file_path), *_make_memory_notices(file_path)]
    ]

    if notices:
        return {_HOOK_OUTPUT_KEY: {_HOOK_EVENT_KEY: _POST_TOOL_USE, _CONTEXT_KEY: _NOTICE_SEPARATOR.join(notices)}}
    else:
        return None


def _list_written_files(hook_input: dict[str, Any]) -> list[str]:
    """A file tool's file, or each file a patch leaves written, from the patch tool or a patch program a shell line
    runs, placed in its call's folder; a deleted file has none."""
    tool_name = str(hook_input.get(_TOOL_NAME_KEY) or "")
    tool_input = hook_input.get(_TOOL_INPUT_KEY) or {}
    file_path = str(tool_input.get(_FILE_PATH_KEY) or "")
    cwd = hook_input.get(_CWD_KEY)

    if file_path:
        return [file_path]
    else:
        return list_patch_results(tool_name, tool_input, cwd if isinstance(cwd, str) else None)


def _make_report_notices(file_path: str) -> list[str]:
    """The path is made absolute and normal first, so a `..` in a patch path placed in its call's folder neither
    hides a notes report nor passes another file for one."""
    path = Path(os.path.abspath(os.path.expanduser(file_path)))
    is_report = is_notes_report(str(path)) and path.name != INDEX_FILE_NAME and path.is_file()
    findings = check_report_file(str(path), path.read_text(encoding=_ENCODING)) if is_report else []

    return [_NOTICE.format(findings=format_findings(path.name, findings))] if findings else []


def _make_memory_notices(file_path: str) -> list[str]:
    path = Path(file_path).expanduser()
    is_index = is_memory_index(file_path) and path.is_file()
    findings = check_memory_index(path.read_text(encoding=_ENCODING)) if is_index else []

    return [_MEMORY_NOTICE.format(findings=format_findings(path.name, findings))] if findings else []


if __name__ == "__main__":
    sys.exit(main())
