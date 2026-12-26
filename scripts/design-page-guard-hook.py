#!/usr/bin/env python3
"""Keep design-tool writes off a project's protected pages until the task's review is recorded.

A project's rules may keep some design pages, and the file-wide variables and
styles they use, unchanged until the task's independent review is finished
(a design project's protected pages, 2026-12-08); a design tab wrote to them first twice,
with the rule loaded. A call names its file but not the page it writes, so this
hook does not judge the call's code. For a file the session's repository lists
in `.agent-protected-pages.json`, it puts the page guard `design_pages` builds
before a `use_figma` call's code, and the guard refuses those writes inside the
design tool before they run; in auto mode, which may refuse a call a hook
changed, in plan mode, and in a mode it does not know, it refuses the call and shows the
guard to put first instead. Code that names `globalThis`, the way around the
guard, is refused, and so is code that carries an older guard. The other
canvas writers run only when the page input each one reads names an
unprotected page and no node is named. After the review,
`design-review-record.py` prints a marker line; after a shell call that ran
that tool, this hook reads the line and records the review for the session and
the agent that ran it, whose later calls on the file then pass as they are. A
protected-pages file the hook cannot read, or any error before a call, refuses
the call (`hook_failure.py`, user decision, 2026-11-24). Plan:
~/Documents/session-notes/ai-config/plans/plan-design-page-guard.md.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from design_pages import (
    MAIN_AGENT,
    RECORD_SCRIPT_NAME,
    ProtectedFile,
    ReviewClaim,
    append_review_record,
    build_guard,
    collapse_spacing,
    find_protected_file,
    has_review_record,
    is_review_packet,
    make_record_command,
    read_code_after_guard,
    read_page_id,
    read_record_lines,
)
from hook_failure import (
    OUTPUT_KEY,
    PRE_TOOL_USE,
    TOOL_INPUT_KEY,
    TOOL_NAME_KEY,
    Decision,
    FailurePolicy,
    make_decision,
    run_hook,
)
from tool_calls import COMMAND_KEY, list_line_calls

_HOOK_NAME = "design-page-guard-hook"
_TAG = "Design page guard:"
_EVENT_KEY = "hook_event_name"
_POST_TOOL_USE = "PostToolUse"
_EVENT_NAME_KEY = "hookEventName"
_UPDATED_INPUT_KEY = "updatedInput"
_CONTEXT_KEY = "additionalContext"
_CWD_KEY = "cwd"
_SESSION_KEY = "session_id"
_AGENT_ID_KEY = "agent_id"
_MODE_KEY = "permission_mode"
_RESPONSE_KEY = "tool_response"
_STDOUT_KEY = "stdout"
_INTERRUPTED_KEY = "interrupted"
_FILE_KEY_OPTION = "--file-key"
_FILE_KEY_JOINED = _FILE_KEY_OPTION + "="
_PYTHON_PROGRAM = "python"
_LIST_SEPARATOR = ", "
_RULE_PREFIX = "; rule: "
_NOTICE_SEPARATOR = "\n"
_SHELL_TOOL = "Bash"
_FILE_KEY_KEY = "fileKey"
_CODE_KEY = "code"
_CURRENT_PAGE_KEY = "currentPageId"
_NODE_KEYS = ("nodeId", "nodeIds", "parentNodeId", "repairFrom")
_MCP_PREFIX = "mcp"
_NAME_SEPARATOR = "__"
_NAME_PARTS = 3
_DESIGN_SERVER_WORD = "figma"
_CODE_TOOL = "use_figma"
# The page input each other canvas writer reads (tool descriptions, 2026-12-27). generate_image reads none and writes
# to its node or the current page; send_code_to_figma imports a whole app into a blank file and its description does
# not say what else it writes, so neither has a page this hook can check.
_CANVAS_PAGE_KEYS: dict[str, str | None] = {
    "upload_assets": _CURRENT_PAGE_KEY,
    "generate_vector_illustration": _CURRENT_PAGE_KEY,
    "send_code_to_figma": None,
    "generate_image": None,
}
_CANVAS_TOOLS = frozenset({_CODE_TOOL, *_CANVAS_PAGE_KEYS})
# Claude Code applied a hook's changed input in these modes, still asking or refusing where the mode would (a claude -p
# trial, 2026-12-27); auto mode may refuse a call whose input a hook changed after its review (hooks documentation,
# "PreToolUse updatedInput in auto mode", read 2026-12-27), plan mode runs no design-tool write, and a mode this list
# does not know gets the refusal that shows the guard instead.
_REWRITE_MODES = frozenset({"default", "acceptEdits", "bypassPermissions", "dontAsk"})
_RAW_API_WORD = "globalThis"
_GUARD_NAME = "guardProtectedPages"
_GUARD_SEPARATOR = "\n"
_PROTECTED_CAUSE = (
    "{tag} Design file {file_key} has protected pages {pages} ({sources}{rules}), which change, together with the"
    " file-wide variables, styles, annotation categories, and library imports, only after the task's independent"
    " review, and this agent has no review record for the file. Once the review is finished, record it by running `{command}` in this agent's"
    " Bash tool; its later calls on the file then run as they are."
)
_GUARDED_NOTICE = (
    "{tag} This use_figma call ran inside the page guard, since design file {file_key} protects pages {pages} until"
    " the task's review is recorded: a write to those pages or to file-wide variables, styles, annotation categories,"
    ' or library imports fails with "Page guard refused" before it runs, so build candidates on another page. The'
    " guard names figma for the code, so do not declare figma yourself. Once the review is finished, record it by"
    " running `{command}` in the Bash tool."
)
_CODE_STEP = (
    " Until then a use_figma call on this file must start with the page guard below, unchanged apart from spacing,"
    " followed by your code, which must not use globalThis or declare figma: the guard refuses writes to those pages"
    " and file-wide resources before they run, so build candidates on another page.\n\nPage guard:\n{guard}"
)
_OLD_GUARD_STEP = (
    " This call carries a page guard that differs from the current one, whose protected pages or text changed; send"
    " your code without it, and this hook puts the current guard first."
)
_RAW_API_STEP = (
    " Until then a use_figma call on this file may not name globalThis, which reaches the design tool around the page"
    " guard; use figma, which the guard gives the code."
)
_CANVAS_STEP = (
    " Until then {tool} runs here only with {page_key} naming a page outside {pages} and without nodeId, nodeIds,"
    " parentNodeId, or repairFrom, since this hook cannot tell which page a node is on; otherwise make the change"
    " with use_figma on another page."
)
_NO_PAGE_STEP = (
    " Until then {tool} does not run on this file, since it names no page whose writes this hook can confine; make"
    " the change with use_figma or upload_assets on a page outside {pages}, or on another file."
)
_RECORDED_NOTICE = (
    "{tag} Recorded the finished review {packet} for design file {file_key} for this agent in this session; its later"
    " design-tool calls on the file run without the page guard while that packet file exists."
)
_NO_SESSION_NOTICE = (
    "{tag} The shell call recorded the finished review {packet} for design file {file_key}, but the hook input names"
    " no session, so no review was recorded and the page guard stays."
)
_UNMATCHED_NOTICE = (
    "{tag} The shell output holds a finished-review line for design file {file_key}, but the call did not run the"
    " record tool for that file as `python3 <path>/design-review-record.py --file-key {file_key} --packet <file>`,"
    " so no review was recorded."
)
_MISSING_PACKET_NOTICE = (
    "{tag} The review packet {packet} named for design file {file_key} is not an existing file given by its full path,"
    " so no review was recorded; name the packet file of the finished review."
)
FAILURE_POLICY = FailurePolicy.blocking(
    _HOOK_NAME,
    Decision.DENY,
    "The design page guard hook could not check this design-tool call ({error}), so it refuses it. Fix the protected"
    ' pages file the error names, or tell the user; README "Hooks" (failure handling) says how to repair a hook.',
)


def main() -> int:
    return run_hook(_make_output, FAILURE_POLICY)


def _make_output(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    event = hook_input.get(_EVENT_KEY)

    if event == PRE_TOOL_USE:
        return _judge_design_call(hook_input)
    elif event == _POST_TOOL_USE and hook_input.get(TOOL_NAME_KEY) == _SHELL_TOOL:
        return _record_reviews(hook_input)
    else:
        return None


def _judge_design_call(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    tool = _read_canvas_tool(str(hook_input.get(TOOL_NAME_KEY) or ""))
    tool_input = hook_input.get(TOOL_INPUT_KEY) or {}
    file_key = tool_input.get(_FILE_KEY_KEY) if isinstance(tool_input, dict) else None
    protected = find_protected_file(hook_input.get(_CWD_KEY), file_key) if tool and isinstance(file_key, str) else None

    if tool and protected and not _has_review(hook_input, protected):
        return _guard_call(tool, tool_input, protected, hook_input.get(_MODE_KEY))
    else:
        return None


def _read_canvas_tool(tool_name: str) -> str | None:
    """The design tool's own name for a Figma server's canvas writer, whatever the server's connector calls itself."""
    parts = tool_name.split(_NAME_SEPARATOR)
    is_canvas_writer = (
        len(parts) == _NAME_PARTS
        and parts[0] == _MCP_PREFIX
        and _DESIGN_SERVER_WORD in parts[1].casefold()
        and parts[2] in _CANVAS_TOOLS
    )

    return parts[2] if is_canvas_writer else None


def _read_agent(hook_input: dict[str, Any]) -> str:
    return str(hook_input.get(_AGENT_ID_KEY) or MAIN_AGENT)


def _read_session(hook_input: dict[str, Any]) -> str:
    return str(hook_input.get(_SESSION_KEY) or "")


def _has_review(hook_input: dict[str, Any], protected: ProtectedFile) -> bool:
    """Whether this agent itself recorded a review of the file; a fork or subagent records its own, since a review
    recorded by another agent, or before the fork's task, is not the review of this agent's task."""
    session_id = _read_session(hook_input)

    return has_review_record(session_id, _read_agent(hook_input), protected.file_key)


def _guard_call(tool: str, tool_input: dict[str, Any], protected: ProtectedFile, mode: Any) -> dict[str, Any] | None:
    if tool == _CODE_TOOL:
        return _guard_code(tool_input, protected, mode)
    else:
        return _guard_canvas_call(tool, tool_input, protected)


def _guard_code(tool_input: dict[str, Any], protected: ProtectedFile, mode: Any) -> dict[str, Any] | None:
    guard = collapse_spacing(build_guard(protected))
    code = tool_input.get(_CODE_KEY)
    after_guard = read_code_after_guard(code, guard) if isinstance(code, str) else None

    if after_guard is not None:
        return _refuse_raw_api(protected) if _RAW_API_WORD in after_guard else None
    elif isinstance(code, str) and mode in _REWRITE_MODES:
        return _rewrite_code(tool_input, code, guard, protected)
    else:
        return make_decision(Decision.DENY, [_describe_cause(protected) + _CODE_STEP.format(guard=guard)])


def _rewrite_code(tool_input: dict[str, Any], code: str, guard: str, protected: ProtectedFile) -> dict[str, Any]:
    if _GUARD_NAME in code:
        return make_decision(Decision.DENY, [_describe_cause(protected) + _OLD_GUARD_STEP])
    elif _RAW_API_WORD in code:
        return _refuse_raw_api(protected)
    else:
        return _make_guarded_input(tool_input, code, guard, protected)


def _refuse_raw_api(protected: ProtectedFile) -> dict[str, Any]:
    return make_decision(Decision.DENY, [_describe_cause(protected) + _RAW_API_STEP])


def _make_guarded_input(
    tool_input: dict[str, Any],
    code: str,
    guard: str,
    protected: ProtectedFile,
) -> dict[str, Any]:
    notice = _GUARDED_NOTICE.format(
        tag=_TAG,
        file_key=protected.file_key,
        pages=_join_pages(protected),
        command=make_record_command(protected.file_key),
    )
    payload = {
        _EVENT_NAME_KEY: PRE_TOOL_USE,
        _UPDATED_INPUT_KEY: {**tool_input, _CODE_KEY: guard + _GUARD_SEPARATOR + code},
        _CONTEXT_KEY: notice,
    }

    return {OUTPUT_KEY: payload}


def _guard_canvas_call(tool: str, tool_input: dict[str, Any], protected: ProtectedFile) -> dict[str, Any] | None:
    page_key = _CANVAS_PAGE_KEYS[tool]
    page = read_page_id(tool_input.get(page_key)) if page_key else None
    names_node = any(tool_input.get(key) not in (None, "", []) for key in _NODE_KEYS)
    pages = _join_pages(protected)

    if page and page not in protected.pages and not names_node:
        return None
    else:
        step_text = _CANVAS_STEP if page_key else _NO_PAGE_STEP
        step = step_text.format(tool=tool, page_key=page_key, pages=pages)

        return make_decision(Decision.DENY, [_describe_cause(protected) + step])


def _join_pages(protected: ProtectedFile) -> str:
    return _LIST_SEPARATOR.join(protected.pages)


def _describe_cause(protected: ProtectedFile) -> str:
    return _PROTECTED_CAUSE.format(
        tag=_TAG,
        file_key=protected.file_key,
        pages=_join_pages(protected),
        sources=_LIST_SEPARATOR.join(str(source) for source in protected.sources),
        rules=_RULE_PREFIX + _LIST_SEPARATOR.join(protected.rules) if protected.rules else "",
        command=make_record_command(protected.file_key),
    )


def _record_reviews(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    """Record each finished review the record tool printed in this shell call, for the agent that ran it."""
    response = hook_input.get(_RESPONSE_KEY)
    output = response.get(_STDOUT_KEY) if isinstance(response, dict) else None
    is_finished = isinstance(response, dict) and not response.get(_INTERRUPTED_KEY)
    file_keys = _list_recorded_file_keys(hook_input.get(TOOL_INPUT_KEY))
    claims = read_record_lines(output) if is_finished and isinstance(output, str) else []
    notices = [_record_review(hook_input, claim, file_keys) for claim in claims]

    return (
        {OUTPUT_KEY: {_EVENT_NAME_KEY: _POST_TOOL_USE, _CONTEXT_KEY: _NOTICE_SEPARATOR.join(notices)}}
        if notices
        else None
    )


def _list_recorded_file_keys(tool_input: Any) -> set[str]:
    """The file keys the shell call gave the record tool, so that a marker line the call only printed from a file or
    an earlier output, without running the tool for that file, records nothing."""
    command = tool_input.get(COMMAND_KEY) if isinstance(tool_input, dict) else None
    calls = list_line_calls(command, None) if isinstance(command, str) and RECORD_SCRIPT_NAME in command else []

    return {key for call in calls for key in _read_file_key_options(call.argv)}


def _read_file_key_options(argv: list[str]) -> list[str]:
    script_index = _find_record_script(argv)
    arguments = argv[script_index + 1 :] if script_index is not None else []
    spaced = [arguments[index + 1] for index, word in enumerate(arguments[:-1]) if word == _FILE_KEY_OPTION]
    joined = [word[len(_FILE_KEY_JOINED) :] for word in arguments if word.startswith(_FILE_KEY_JOINED)]

    return [*spaced, *joined]


def _find_record_script(argv: list[str]) -> int | None:
    """Where the record tool stands in a call that runs it: as the program itself, or as the script a Python
    interpreter runs; a call that only names it, such as echo or grep, does not run it."""
    program = Path(argv[0]).name if argv else ""

    if program == RECORD_SCRIPT_NAME:
        return 0
    elif program.startswith(_PYTHON_PROGRAM) and len(argv) > 1 and Path(argv[1]).name == RECORD_SCRIPT_NAME:
        return 1
    else:
        return None


def _record_review(hook_input: dict[str, Any], claim: ReviewClaim, file_keys: set[str]) -> str:
    session_id = _read_session(hook_input)
    is_packet = is_review_packet(claim.packet)

    if claim.file_key not in file_keys:
        return _UNMATCHED_NOTICE.format(tag=_TAG, file_key=claim.file_key)
    elif session_id and is_packet:
        append_review_record(session_id, _read_agent(hook_input), claim)
        return _RECORDED_NOTICE.format(tag=_TAG, packet=claim.packet, file_key=claim.file_key)
    elif is_packet:
        return _NO_SESSION_NOTICE.format(tag=_TAG, packet=claim.packet, file_key=claim.file_key)
    else:
        return _MISSING_PACKET_NOTICE.format(tag=_TAG, packet=claim.packet, file_key=claim.file_key)


if __name__ == "__main__":
    sys.exit(main())
