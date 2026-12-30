#!/usr/bin/env python3
"""Tell a main or role session what it is, at each user turn and before it changes files or starts a long command.

A session is the main session once it has started another session while no
other session started it, or after it was moved to the top level
(`session-management` "Working alongside other sessions", user
decisions, 2026-11-08 and 2026-11-13), or when its project's rules name it at
the top level, as they do for a master that gives each stage to a subagent
and may never start a session (decision 2026-12-20). The rule lives in a skill, and a long
session can hold a copy loaded before the rule changed, since a compaction
restores each skill as it was loaded; a main session that worked on its own
and passed the replacement threshold without proposing it did so with that
rule missing from its context (2026-11-13). This hook puts the facts back:

- UserPromptSubmit, which also runs on turns another session's message
  starts: the role, the context's size against the context threshold, and
  whether the installed `session-management` skill differs from the text
  this session last loaded since its last compaction on its own branch,
  compared by content since file times cannot order a load and an install
  once the clock steps back (laptop, 2026-12-06); a load on a branch a
  rewind left behind does not count (follow-up 2026-12-07). Any other session, a terminal session with no
  app records included, gets one size sentence once its context is
  past the threshold, since `collaboration-core` has every session record
  its state there (user decision, 2026-11-25).
- PreToolUse on file edits and long commands (Edit, Write, NotebookEdit,
  Monitor, a terminal-tab command, a Bash command run in the background): one
  sentence that such work goes to a subagent or a session of its own.
- SessionStart after a compaction (matcher `compact`): a main or role
  session is told that it was just compacted, since `session-management`
  has it reload that skill, read its state record, and check it against the
  live session list before coordinating again (user decision, 2026-11-25).

Hook input carries no session lineage, so the hook reads the desktop app's
session records through `session_lineage`. A session outside the app, such as
one in Orca, is placed by its brief's first line (`[STARTED BY SESSION <id>]`
puts it under another session; none, or `[STARTED AS TOP-LEVEL BY SESSION
<id>]`, at the top) and titled by the `/rename` title Claude Code last wrote
to its transcript for this session, read from its last 8 MB only for a
top-level session where the project lists roles; a session whose app
variable is set but whose record is missing is not placed. A top-level session whose title its project's role list
names is main unless the list marks it `(not main)`, read through
`project_rules` from the hook input's folder, since the user set that role
apart (user decision, 2026-11-16). A role session gets a role sentence of its
own, the same size and skill sentences, and a tool sentence like a main
session's: it is a session whose title is in that role list and that is
either directly under a top-level session, as under a project master, or
top-level and marked `(not main)`; outside the app only the second kind is
found, since the starter's place is not read. A task session under a role
session is two levels down, so it gets no role sentence even when its title
matches. A role session still open takes no new work (`session-management`
"Project master and role sessions", decision 2026-12-20); the notice keeps
the role and the installed skill's state in view and blocks nothing.

The context's size is the input tokens of the last request after the
transcript's last compaction boundary, read from the transcript's end; it
matched the app's context reading within 1% on 2026-11-17, and right after
a compaction, before the next request, it is unknown and left out. The
threshold is 85% of the automatic compaction point the session's settings
give, read the way Claude Code documents it (model-config "Set the
auto-compact window", read 2026-11-25): `CLAUDE_CODE_AUTO_COMPACT_WINDOW` as a
literal token count, then the managed, project-local, project, and user
settings files, the project ones at the original checkout's root as the
desktop app reads them for a worktree, each file's `modelSettings` value for
the transcript's last model before its top-level `autoCompactWindow`; at least
100,000 tokens and at most the 1,000,000-token window of the models this
setup runs, lowered by `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`, and about 967,000
when nothing sets it or a model value is "auto". `autoCompactEnabled` false
or `DISABLE_AUTO_COMPACT` turns compaction off, and the notice says so. A
`--autocompact` launch option is not visible to a hook, so the sentence names
the point as what the settings give.
A subagent's tool calls get nothing, since it cannot start sessions, and an
unreadable transcript leaves out the size and skill sentences.
MAIN_SESSION_NOTICE=off in the settings env turns the notices off. The hook
never blocks; a failure adds no notice and shows a hook error notice instead
(`hook_failure.py`).
"""

from __future__ import annotations

import datetime
import json
import os
import re
import sys
from dataclasses import dataclass
from functools import lru_cache, partial
from pathlib import Path
from typing import Any

from handed_decisions import describe_handed_failure, make_handed_notice
from hook_failure import FailurePolicy, run_hook
from project_rules import list_not_main_role_titles, list_role_titles
from session_lineage import (
    HOST_SESSION_VARIABLE,
    count_brief_started_sessions,
    count_started_sessions,
    is_under_another_session,
    read_brief_mark,
    read_host_session_record,
    read_parent_record,
    read_session_title,
)
from workflow_policy import find_repository_root, read_original_checkout

_HOOK_NAME = "main-session-hook"
FAILURE_POLICY = FailurePolicy.notice(_HOOK_NAME)
_SWITCH_VARIABLE = "MAIN_SESSION_NOTICE"
_SWITCH_OFF = "off"
_ENCODING = "utf-8"
_CONFIG_DIRECTORY_VARIABLE = "CLAUDE_CONFIG_DIR"
_DEFAULT_CONFIG_DIRECTORY = "~/.claude"
_LEAD_SKILL = "session-management"
_SKILL_FILE = Path("skills") / _LEAD_SKILL / "SKILL.md"
_SKILL_TOOL = "Skill"
_SKILL_INPUT_KEY = "skill"
_ARGUMENTS_KEY = "args"
_SKILL_BODY_HEAD = "Base directory for this skill: "
_FRONT_MATTER_PATTERN = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)
_ARGUMENTS_TAIL_PATTERN = re.compile(r"\s*\n\nARGUMENTS: .+", re.DOTALL)
_ELIDED_BODY_START = f"Skill /{_LEAD_SKILL} "
_SKILL_CALL_MARKER = f'"{_SKILL_INPUT_KEY}":"{_LEAD_SKILL}"'.encode()
_META_KEY = "isMeta"
_SOURCE_TOOL_KEY = "sourceToolUseID"
_ATTACHMENT_KEY = "attachment"
_INVOKED_SKILLS_TYPE = "invoked_skills"
_INVOKED_SKILLS_MARKER = f'"type":"{_INVOKED_SKILLS_TYPE}"'.encode()
_SKILLS_KEY = "skills"
_USER_TYPE = "user"
_ATTACHMENT_TYPE = "attachment"
_TOOL_RESULT_TYPE = "tool_result"
_TOOL_USE_ID_KEY = "tool_use_id"
_ID_KEY = "id"
_ERROR_KEY = "is_error"
_TEXT_KEY = "text"
_EVENT_KEY = "hook_event_name"
_AGENT_ID_KEY = "agent_id"
_TOOL_NAME_KEY = "tool_name"
_TOOL_INPUT_KEY = "tool_input"
_TRANSCRIPT_PATH_KEY = "transcript_path"
_SESSION_ID_KEY = "session_id"
_CWD_KEY = "cwd"
_BACKGROUND_KEY = "run_in_background"
_SOURCE_KEY = "source"
_USER_PROMPT_SUBMIT = "UserPromptSubmit"
_PRE_TOOL_USE = "PreToolUse"
_SESSION_START = "SessionStart"
_COMPACT_SOURCE = "compact"
_BASH_TOOL = "Bash"
_WRITING_TOOLS = ("Edit", "Write", "NotebookEdit", "Monitor", "mcp__terminal__run_in_terminal")
_RECORD_TYPE_KEY = "type"
_ASSISTANT_TYPE = "assistant"
_ASSISTANT_MARKER = b'"type":"assistant"'
_COMPACT_BOUNDARY = "compact_boundary"
_COMPACT_BOUNDARY_MARKER = f'"subtype":"{_COMPACT_BOUNDARY}"'.encode()
_SUBTYPE_KEY = "subtype"
_TAIL_START_BYTES = 1 << 20
_TITLE_TAIL_LIMIT_BYTES = 8 << 20
_TITLE_RECORD_TYPE = "custom-title"
_TITLE_MARKER = f'"type":"{_TITLE_RECORD_TYPE}"'.encode()
_CUSTOM_TITLE_KEY = "customTitle"
_RECORD_SESSION_KEY = "sessionId"
_SIDECHAIN_KEY = "isSidechain"
_UUID_KEY = "uuid"
_PARENT_UUID_KEY = "parentUuid"
_PARENT_UUID_MARKER = f'"{_PARENT_UUID_KEY}":'.encode()
_VIRTUAL_KEY = "isVirtual"
_COMPACT_SUMMARY_KEY = "isCompactSummary"
_TURN_TYPES = (_USER_TYPE, _ASSISTANT_TYPE)
_MODEL_KEY = "model"
_MESSAGE_KEY = "message"
_USAGE_KEY = "usage"
_CONTENT_KEY = "content"
_TOOL_USE_TYPE = "tool_use"
_NAME_KEY = "name"
_INPUT_KEY = "input"
_INPUT_TOKEN_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
_CONTEXT_WINDOW = 1_000_000
_DEFAULT_COMPACTION_POINT = 967_000
_MINIMUM_COMPACTION_POINT = 100_000
_THRESHOLD_PERCENT = 85
_PERCENT_SCALE = 100
_THOUSAND = 1_000
_WINDOW_VARIABLE = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
_PERCENT_OVERRIDE_VARIABLE = "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"
_DISABLE_VARIABLE = "DISABLE_AUTO_COMPACT"
_TRUE_VALUES = ("1", "true", "yes", "on")
_TOKEN_SUFFIXES = {"k": 1_000, "m": 1_000_000}
_WINDOW_KEY = "autoCompactWindow"
_ENABLED_KEY = "autoCompactEnabled"
_MODEL_SETTINGS_KEY = "modelSettings"
_AUTO_VALUE = "auto"
_LONG_CONTEXT_SUFFIX = "[1m]"
_MANAGED_SETTINGS = Path("/Library/Application Support/ClaudeCode/managed-settings.json")
_PROJECT_SETTINGS_FOLDER = ".claude"
_SETTINGS_FILE = "settings.json"
_PROJECT_SETTINGS_FILES = ("settings.local.json", _SETTINGS_FILE)
_NOTICE_TAG = "[MAIN SESSION]"
_LEAD_SUBJECT = "Its"
_OTHER_SUBJECT = "This session's"
_STARTED_REASON = "started {count} other {noun} and is not under another session"
_LISTED_REASON = "is not under another session and its project's role list names it `{title}`"
_ROLE_NOTICE = (
    f"{_NOTICE_TAG} This session {{reason}}, so it is "
    f'a main session, which {_LEAD_SKILL} "Working alongside other sessions" limits to '
    "conversation and managing subagents and sessions, apart from an exception its project's rules record with the user's "
    "approval, which holds within its stated scope."
)
_SIZE_NOTICE = (
    "{subject} context is about {size}k, {percent}% of the {point}k automatic compaction point its settings give, "
    "{position} the {threshold}% context threshold."
)
_COMPACTION_OFF_NOTICE = "Its context is about {size}k, and its settings turn automatic compaction off."
_COMPACTED_NOTICE = (
    f"This session was just compacted, and {_LEAD_SKILL} has a coordinating session reload that skill, read its "
    "state record, and check it against the live session list and waiting items before coordinating again."
)
_PAST_POSITION = "past"
_BELOW_POSITION = "below"
_SKILL_CHANGED_NOTICE = (
    f"The installed {_LEAD_SKILL} skill file differs from the text this session last loaded with the Skill tool "
    "since its last compaction."
)
_SKILL_COMPACTED_NOTICE = (
    f"Since its last compaction this session holds no whole text of the {_LEAD_SKILL} skill that matches the "
    "installed file: a compaction restores each skill only as it was loaded and may cut it short."
)
_SKILL_NOT_LOADED_NOTICE = f"This session has not loaded the {_LEAD_SKILL} skill with the Skill tool."
_SKILL_UNREADABLE_NOTICE = f"The installed {_LEAD_SKILL} skill file cannot be read, so it cannot be compared."
_SKILL_UNKNOWN_NOTICE = (
    f"This session's last Skill tool load of {_LEAD_SKILL} left no text this notice can read, so whether it matches "
    "the installed file is unknown; Claude Code may have changed how it records skills, which loading it again "
    "does not change."
)
_TOOL_NOTICE = (
    f"{_NOTICE_TAG} This is a main session, where file changes and long commands go to a subagent, or to a session "
    "of their own when the user asks to watch or talk to that work or the tool offers no subagent."
)
_ROLE_NOTICE_TAG = "[ROLE SESSION]"
_SMALL_JOB_TEXT = "small jobs, a few brief calls that create or modify no file or setting"
_ROLE_SESSION_NOTICE = f"{_ROLE_NOTICE_TAG} Its project's role list and its place in the session tree mark this session `{{title}}` as a role session; under {_LEAD_SKILL}, it takes no new work: it finishes the step it is on and hands its open items to its master, doing itself only {_SMALL_JOB_TEXT}, while file or setting changes, research, longer checks, and preparing a new estimate, analysis, comparison, or review belong to that step's task session or, as new work, to the master, other sessions' requests included."
_ROLE_TOOL_NOTICE = f"{_ROLE_NOTICE_TAG} This is a role session, which does itself only {_SMALL_JOB_TEXT}; file or setting changes and long commands go to the task session of the step it is finishing, or to its master as new work."


@dataclass(frozen=True)
class _Lead:
    """What a session that leads others is told: its role sentence and its tool notice."""

    role_notice: str
    tool_notice: str
    is_main: bool


@dataclass(frozen=True)
class _Identity:
    """What a session's own records say of it: its title, "" when unknown, and whether it is under another session,
    None when unknown."""

    title: str
    is_under_another: bool | None


@dataclass(frozen=True)
class _ContextReading:
    """The last request after the transcript's last compaction: its input tokens and model, or None for each."""

    size: int | None
    model: str | None


@dataclass(frozen=True)
class _SkillText:
    """A whole text of the lead skill on a transcript line, the call that loaded it, None for a restored copy, and
    whether that call passed arguments."""

    number: int
    text: str
    tool_id: str | None
    has_arguments: bool = False


@dataclass(frozen=True)
class _ToolCall:
    """A tool call's transcript line and id."""

    number: int
    tool_id: str


@dataclass(frozen=True)
class _Branches:
    """A transcript part's records by id, the ids on the parent chain of its last message, whether that chain starts at
    a record with no parent, and, for each record an upward read passed, whether its parents reach the chain and
    whether a prompt lies on the way."""

    by_id: dict[str, dict[str, Any]]
    chain: set[str]
    is_rooted: bool
    known: dict[str, tuple[bool, bool]]


@dataclass(frozen=True)
class _SkillLoads:
    """The lead skill's text held since the last compaction, and whether its last Skill tool load left none to read."""

    held: _SkillText | None
    is_unknown: bool


@dataclass(frozen=True)
class _CallOutcomes:
    """Of some tool calls, those that ran and ended without an error mark, those a loaded-earlier line answered, and
    those whose input passed arguments."""

    successful: frozenset[str]
    elided: frozenset[str]
    given: frozenset[str]


def main() -> int:
    return run_hook(_make_hook_output, FAILURE_POLICY)


def _make_hook_output(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    notice = _make_notice(hook_input)

    if notice is not None:
        return {"hookSpecificOutput": {"hookEventName": hook_input.get(_EVENT_KEY), "additionalContext": notice}}
    else:
        return None


def _make_notice(hook_input: dict[str, Any]) -> str | None:
    event = hook_input.get(_EVENT_KEY)

    if os.environ.get(_SWITCH_VARIABLE) == _SWITCH_OFF:
        return None
    elif hook_input.get(_AGENT_ID_KEY):
        # A subagent shares the session's variables but cannot start sessions, so the role is not its own.
        return None
    elif event == _USER_PROMPT_SUBMIT:
        return _make_turn_notice(hook_input)
    elif event == _PRE_TOOL_USE and _is_writing_call(hook_input):
        lead = _read_lead(hook_input)

        return lead.tool_notice if lead is not None else None
    elif event == _SESSION_START and hook_input.get(_SOURCE_KEY) == _COMPACT_SOURCE:
        lead = _read_lead(hook_input)

        return f"{lead.role_notice} {_COMPACTED_NOTICE}" if lead is not None else None
    else:
        return None


def _make_turn_notice(hook_input: dict[str, Any]) -> str | None:
    lead = _read_lead(hook_input)
    reading = _read_context_tail(hook_input.get(_TRANSCRIPT_PATH_KEY))

    if lead is not None:
        transcript = _read_transcript_lines(hook_input.get(_TRANSCRIPT_PATH_KEY))
        lines = [lead.role_notice]

        if transcript is not None and reading is not None:
            lines.extend(_list_size_notices(hook_input, reading))
            lines.extend(_list_skill_notices(transcript))
        if lead.is_main:
            lines.extend(_list_handed_notices(hook_input))
        return " ".join(lines)
    elif reading is not None and _is_possibly_past_threshold(reading.size):
        return _make_context_notice(hook_input, reading)
    else:
        return None


def _list_handed_notices(hook_input: dict[str, Any]) -> list[str]:
    """Auxiliary to the role sentence, so any failure of its own gives the failure sentence and keeps the rest."""
    try:
        session_id = hook_input.get(_SESSION_ID_KEY)
        folder = _get_session_folder(hook_input)
        today = datetime.date.today()
        notice = (
            make_handed_notice(partial(_find_settings_root, folder), session_id, _get_config_directory(), today)
            if isinstance(session_id, str) and session_id
            else None
        )

        return [notice] if notice is not None else []
    except Exception as error:
        return [describe_handed_failure(error)]


def _make_context_notice(hook_input: dict[str, Any], reading: _ContextReading) -> str | None:
    """The one sentence a session that leads none gets, only once its context is past the threshold."""
    point = _read_compaction_point(_get_session_folder(hook_input), reading.model)

    if reading.size is not None and point is not None and _is_past_threshold(reading.size, point):
        return _make_size_notice(reading.size, point, _OTHER_SUBJECT)
    else:
        return None


def _list_size_notices(hook_input: dict[str, Any], reading: _ContextReading) -> list[str]:
    if reading.size is None:
        return []
    else:
        point = _read_compaction_point(_get_session_folder(hook_input), reading.model)

        if point is None:
            return [_COMPACTION_OFF_NOTICE.format(size=round(reading.size / _THOUSAND))]
        else:
            return [_make_size_notice(reading.size, point, _LEAD_SUBJECT)]


def _is_possibly_past_threshold(size: int | None) -> bool:
    """Whether a size could pass the threshold of any compaction point, so smaller ones skip reading settings."""
    return size is not None and _is_past_threshold(size, _apply_percent_override(_MINIMUM_COMPACTION_POINT))


def _is_past_threshold(size: int, point: int) -> bool:
    return size * _PERCENT_SCALE > point * _THRESHOLD_PERCENT


def _read_lead(hook_input: dict[str, Any]) -> _Lead | None:
    """How this session leads others: as a main session, as a role session, or not at all.

    A title its project's rules mark `(not main)` is never main, and a main session is told only that role.
    """
    record = read_host_session_record()
    folder = _get_session_folder(hook_input)
    role_titles = list_role_titles(folder)
    identity = _read_identity(record, hook_input, role_titles)
    is_listed = bool(identity.title) and identity.title in role_titles
    is_set_apart = is_listed and identity.title in list_not_main_role_titles(folder)
    main_reason = _find_main_reason(record, identity, is_listed, hook_input) if not is_set_apart else None

    if main_reason is not None:
        return _Lead(role_notice=_ROLE_NOTICE.format(reason=main_reason), tool_notice=_TOOL_NOTICE, is_main=True)
    elif _is_role_session(record, identity, is_listed, is_set_apart):
        return _Lead(
            role_notice=_ROLE_SESSION_NOTICE.format(title=identity.title),
            tool_notice=_ROLE_TOOL_NOTICE,
            is_main=False,
        )
    else:
        return None


def _read_identity(record: dict[str, Any] | None, hook_input: dict[str, Any], role_titles: set[str]) -> _Identity:
    """From the app's record, or for a session outside the app, such as one in Orca, from its brief's first line and
    the title Claude Code last wrote to its transcript, read only for a top-level session with an id where the project
    lists roles. A session the app names whose record is missing is not judged, since its brief line does not decide
    its place."""
    transcript_path = hook_input.get(_TRANSCRIPT_PATH_KEY)
    session_id = hook_input.get(_SESSION_ID_KEY)

    if record is not None:
        return _Identity(read_session_title(record), is_under_another_session(record))
    elif os.environ.get(HOST_SESSION_VARIABLE) or not isinstance(transcript_path, str) or not transcript_path:
        return _Identity("", None)
    else:
        mark = read_brief_mark(transcript_path)
        is_under_another = mark is not None and not mark.is_top_level
        is_readable = not is_under_another and bool(role_titles)
        title = (
            _read_transcript_title(Path(transcript_path), session_id)
            if is_readable and isinstance(session_id, str) and session_id
            else ""
        )

        return _Identity(title, is_under_another)


def _find_main_reason(
    record: dict[str, Any] | None,
    identity: _Identity,
    is_listed: bool,
    hook_input: dict[str, Any],
) -> str | None:
    """Why this session is a main session: it started another session, or its project's rules name it at the top
    level, as they do for a master that gives its work to subagents and may never start a session (decision
    2026-12-20). Only a session known to be at the top level is judged."""
    if identity.is_under_another is False:
        count = _count_led_sessions(record, hook_input)

        if count:
            return _STARTED_REASON.format(count=count, noun="session" if count == 1 else "sessions")
        elif is_listed:
            return _LISTED_REASON.format(title=identity.title)
        else:
            return None
    else:
        return None


def _count_led_sessions(record: dict[str, Any] | None, hook_input: dict[str, Any]) -> int:
    """The sessions this one started, from the app's records, or for a session outside the app, such as one in Orca,
    from the briefs whose first line names it."""
    if record is not None:
        return count_started_sessions(record)
    else:
        session_id = hook_input.get(_SESSION_ID_KEY)
        transcript = hook_input.get(_TRANSCRIPT_PATH_KEY)

        return count_brief_started_sessions(
            session_id if isinstance(session_id, str) else None,
            transcript if isinstance(transcript, str) else None,
        )


def _is_role_session(
    record: dict[str, Any] | None,
    identity: _Identity,
    is_listed: bool,
    is_set_apart: bool,
) -> bool:
    """Whether the session tree puts a listed title at a role session's place, not at a task session's.

    A role session is directly under a top-level session such as its project master, or top-level and marked
    `(not main)`; a task session is under a role session, and a session whose parent record is missing is not judged.
    Outside the app the parent is not read, so only a top-level `(not main)` session is found there.
    """
    parent = read_parent_record(record) if is_listed and record is not None else None

    if parent is not None:
        return not is_under_another_session(parent)
    else:
        return is_set_apart and identity.is_under_another is False


def _read_transcript_title(path: Path, session_id: str) -> str:
    """The title Claude Code last recorded for this session (`/rename`), "" when there is none, it was cleared, or the
    file cannot be read.

    Claude Code writes the title again with the session's details after each `last-prompt` record (seen 2026-12-23:
    1,449 title records in a 104 MB transcript, at most 1.3 MB apart), so the read walks back from the end in
    separate pieces, 1 MB first and 8 MB in all, and a session with no title there reads as untitled. A record from
    another session, as a fork copies, does not count.
    """
    try:
        return _scan_transcript_title(path, session_id)
    except OSError:
        return ""


def _scan_transcript_title(path: Path, session_id: str) -> str:
    """Each piece is read once; the cut line at its start is carried into the next, earlier piece."""
    end = path.stat().st_size
    earliest_offset = max(end - _TITLE_TAIL_LIMIT_BYTES, 0)
    piece_size = _TAIL_START_BYTES
    carried = b""
    title: str | None = None

    with path.open("rb") as transcript:
        while title is None and end > earliest_offset:
            start = max(end - piece_size, earliest_offset)

            transcript.seek(start)
            lines = (transcript.read(end - start) + carried).splitlines()
            carried = lines[0] if start > 0 and lines else b""
            title = _find_last_title(lines[1:] if start > 0 else lines, session_id)
            end = start
            piece_size *= 2
    return title or ""


def _find_last_title(lines: list[bytes], session_id: str) -> str | None:
    """The last own title in these lines, None when they hold none; lines are picked by a byte marker and judged by
    their parsed fields, since a message can quote the marker."""
    candidates = (line for line in reversed(lines) if _TITLE_MARKER in line)
    records = (record for record in map(_parse_record, candidates) if record is not None)
    titles = (record.get(_CUSTOM_TITLE_KEY) for record in records if _is_own_title_record(record, session_id))

    return next((title.strip() for title in titles if isinstance(title, str)), None)


def _is_own_title_record(record: dict[str, Any], session_id: str) -> bool:
    """Ids compare in any case, as Claude Code reads them."""
    recorded = record.get(_RECORD_SESSION_KEY)

    return (
        record.get(_RECORD_TYPE_KEY) == _TITLE_RECORD_TYPE
        and isinstance(recorded, str)
        and recorded.casefold() == session_id.casefold()
    )


def _get_session_folder(hook_input: dict[str, Any]) -> Path:
    folder = hook_input.get(_CWD_KEY)

    return Path(folder).resolve() if isinstance(folder, str) and folder else Path.cwd()


def _is_writing_call(hook_input: dict[str, Any]) -> bool:
    tool_name = hook_input.get(_TOOL_NAME_KEY)
    tool_input = hook_input.get(_TOOL_INPUT_KEY) or {}

    if tool_name == _BASH_TOOL:
        return isinstance(tool_input, dict) and tool_input.get(_BACKGROUND_KEY) is True
    else:
        return tool_name in _WRITING_TOOLS


def _read_transcript_lines(transcript_path: Any) -> list[bytes] | None:
    """The transcript's lines, or None when there is no readable transcript."""
    try:
        if isinstance(transcript_path, str) and transcript_path:
            return Path(transcript_path).read_bytes().splitlines()
        else:
            return None
    except OSError:
        return None


def _list_main_records(lines: list[bytes], marker: bytes, *others: bytes) -> list[tuple[int, dict[str, Any]]]:
    """The main-chain records on lines holding the marker or any of the others, with their line numbers, in order.

    Only those lines are parsed, since a long transcript holds tens of megabytes.
    """
    markers = (marker, *others)
    records = (
        (number, _parse_record(line)) for number, line in enumerate(lines) if any(part in line for part in markers)
    )

    return [(number, record) for number, record in records if record is not None and not record.get(_SIDECHAIN_KEY)]


def _parse_record(line: bytes) -> dict[str, Any] | None:
    try:
        record = json.loads(line)

        return record if isinstance(record, dict) else None
    except (ValueError, RecursionError):
        return None


def _sum_input_tokens(record: dict[str, Any]) -> int | None:
    message = _get_assistant_message(record)
    usage = message.get(_USAGE_KEY) if message is not None else None

    if isinstance(usage, dict):
        return sum(value for value in (usage.get(key) for key in _INPUT_TOKEN_KEYS) if isinstance(value, int))
    else:
        return None


def _make_size_notice(size: int, point: int, subject: str) -> str:
    return _SIZE_NOTICE.format(
        subject=subject,
        size=round(size / _THOUSAND),
        percent=round(size * _PERCENT_SCALE / point),
        point=f"{point // _THOUSAND:,}",
        position=_PAST_POSITION if _is_past_threshold(size, point) else _BELOW_POSITION,
        threshold=_THRESHOLD_PERCENT,
    )


def _read_context_tail(transcript_path: Any) -> _ContextReading | None:
    """The last main-chain request after the last compaction boundary, read backward from the transcript's end.

    The read doubles from 1 MB until it finds that request, a boundary, or the file's start, so a long transcript
    is not read whole on every turn. None means there is no readable transcript.
    """
    try:
        if isinstance(transcript_path, str) and transcript_path:
            return _scan_transcript_tail(Path(transcript_path))
        else:
            return None
    except OSError:
        return None


def _scan_transcript_tail(path: Path) -> _ContextReading:
    file_size = path.stat().st_size
    length = _TAIL_START_BYTES
    reading = None

    with path.open("rb") as transcript:
        while reading is None:
            start = max(file_size - length, 0)

            transcript.seek(start)
            lines = transcript.read().splitlines()
            reading = _find_last_request(lines[1:] if start else lines, is_whole=start == 0)
            length *= 2
    return reading


def _find_last_request(lines: list[bytes], is_whole: bool) -> _ContextReading | None:
    """The reading from the last lines, or None when they hold neither a request nor a boundary and more lie before.

    Lines are picked by a byte marker and judged by their parsed fields, since a message can quote either marker.
    """
    candidates = (line for line in reversed(lines) if _ASSISTANT_MARKER in line or _COMPACT_BOUNDARY_MARKER in line)
    parsed = (record for record in map(_parse_record, candidates) if record is not None)
    records = (record for record in parsed if not record.get(_SIDECHAIN_KEY))
    found = next((record for record in records if _is_boundary(record) or _sum_input_tokens(record)), None)

    if found is not None and not _is_boundary(found):
        return _ContextReading(size=_sum_input_tokens(found), model=_read_model(found))
    elif found is not None or is_whole:
        return _ContextReading(size=None, model=None)
    else:
        return None


def _is_boundary(record: dict[str, Any]) -> bool:
    return record.get(_SUBTYPE_KEY) == _COMPACT_BOUNDARY


def _read_model(record: dict[str, Any]) -> str | None:
    message = _get_assistant_message(record)
    model = message.get(_MODEL_KEY) if message is not None else None

    return model if isinstance(model, str) else None


def _read_compaction_point(folder: Path, model: str | None) -> int | None:
    """The token count at which the session's settings compact it, or None when they turn compaction off."""
    settings = _read_settings_files(folder)

    if _is_compaction_off(settings):
        return None
    else:
        window = _read_window_variable() or _find_settings_window(settings, model) or _DEFAULT_COMPACTION_POINT
        point = min(max(window, _MINIMUM_COMPACTION_POINT), _CONTEXT_WINDOW)

        return _apply_percent_override(point)


def _read_settings_files(folder: Path) -> list[dict[str, Any]]:
    """The settings files from the highest scope down: managed, project-local, project, then user."""
    root = _find_settings_root(folder)
    project_files = [root / _PROJECT_SETTINGS_FOLDER / name for name in _PROJECT_SETTINGS_FILES]
    paths = [_MANAGED_SETTINGS, *project_files, _get_config_directory() / _SETTINGS_FILE]

    return [_read_json_object(path) for path in paths]


@lru_cache(maxsize=None)
def _find_settings_root(folder: Path) -> Path:
    """The folder whose `.claude` settings apply: the original checkout's root for a worktree, as the app reads it.

    Kept for the process, so the size sentence and the handed-decision check share one Git reading of a turn."""
    root = find_repository_root(folder)
    original = read_original_checkout(root) if root is not None else None

    return original or root or folder


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding=_ENCODING))

        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _is_compaction_off(settings: list[dict[str, Any]]) -> bool:
    if os.environ.get(_DISABLE_VARIABLE, "").strip().lower() in _TRUE_VALUES:
        return True
    else:
        switches = [value[_ENABLED_KEY] for value in settings if isinstance(value.get(_ENABLED_KEY), bool)]

        return bool(switches) and switches[0] is False


def _read_window_variable() -> int | None:
    """The variable's token count: a bare number is literal tokens, a k or M suffix multiplies; unusable is skipped."""
    text = os.environ.get(_WINDOW_VARIABLE, "").strip().lower()
    multiplier = _TOKEN_SUFFIXES.get(text[-1:], 1)
    number = text[:-1] if multiplier != 1 else text

    try:
        tokens = int(float(number) * multiplier)

        return tokens if tokens > 0 else None
    except (ValueError, OverflowError):
        return None


def _find_settings_window(settings: list[dict[str, Any]], model: str | None) -> int | None:
    """The first window the settings files set, each file's value for the model before its top-level value."""
    windows = (_read_model_window(value, model) or _read_token_count(value.get(_WINDOW_KEY)) for value in settings)

    return next((window for window in windows if window is not None), None)


def _read_model_window(settings: dict[str, Any], model: str | None) -> int | None:
    """A file's `modelSettings` window for the model, matched on the transcript's model id with or without `[1m]`.

    "auto" gives the tuned default, which also outranks the file's top-level value; a key written as an alias such
    as `opus` does not match, so the top-level value then applies.
    """
    model_settings = settings.get(_MODEL_SETTINGS_KEY)

    if model is None or not isinstance(model_settings, dict):
        return None
    else:
        entries = [entry for key, entry in model_settings.items() if _is_same_model(key, model)]
        windows = [entry.get(_WINDOW_KEY) for entry in entries if isinstance(entry, dict)]

        if _AUTO_VALUE in windows:
            return _DEFAULT_COMPACTION_POINT
        else:
            return next((count for count in map(_read_token_count, windows) if count is not None), None)


def _is_same_model(key: Any, model: str) -> bool:
    return isinstance(key, str) and key.removesuffix(_LONG_CONTEXT_SUFFIX) == model.removesuffix(_LONG_CONTEXT_SUFFIX)


def _read_token_count(value: Any) -> int | None:
    """A settings window, which the settings reference gives as a number of tokens; anything else is skipped."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    else:
        return None


def _apply_percent_override(point: int) -> int:
    text = os.environ.get(_PERCENT_OVERRIDE_VARIABLE, "").strip()

    if text.isdecimal() and text.isascii() and 1 <= int(text) <= _PERCENT_SCALE:
        return point * int(text) // _PERCENT_SCALE
    else:
        return point


def _list_skill_notices(transcript: list[bytes]) -> list[str]:
    """Compare the lead skill's text this session holds since its last compaction with the installed file.

    The text held is the last whole body a successful call recorded, the Skill tool's or a script's, or the copy the
    compaction restored, whichever is later, since a re-invocation of text already held records only a line saying it
    was loaded earlier (Claude Code 2.1.337). A Skill tool load that leaves neither shows the records changed form.
    """
    start = _find_last_boundary(transcript)
    since = _blank_abandoned_branches(transcript if start is None else transcript[start:])
    loads = _read_skill_loads(since, _list_skill_heads())
    installed = _read_installed_skill_text()

    if loads.is_unknown:
        return [_SKILL_UNKNOWN_NOTICE]
    elif loads.held is None:
        return [_SKILL_NOT_LOADED_NOTICE if start is None else _SKILL_COMPACTED_NOTICE]
    elif installed is None:
        return [_SKILL_UNREADABLE_NOTICE]
    elif _is_installed_text(loads.held, installed):
        return []
    elif loads.held.tool_id is None:
        return [_SKILL_COMPACTED_NOTICE]
    else:
        return [_SKILL_CHANGED_NOTICE]


def _list_skill_heads() -> tuple[str, ...]:
    """The first line Claude Code writes before the lead skill's body, naming its folder as given or resolved."""
    folder = _get_config_directory() / _SKILL_FILE.parent

    return tuple(dict.fromkeys(f"{_SKILL_BODY_HEAD}{path}" for path in (folder, folder.resolve())))


def _find_last_boundary(transcript: list[bytes]) -> int | None:
    records = _list_main_records(transcript, _COMPACT_BOUNDARY_MARKER)
    boundaries = [number for number, record in records if _is_boundary(record)]

    return boundaries[-1] if boundaries else None


def _blank_abandoned_branches(lines: list[bytes]) -> list[bytes]:
    """The lines with those of conversation branches a rewind left behind blanked, so line numbers stay in place.

    A rewind writes the new prompt under an earlier record, and Claude Code then builds the conversation from the
    parent chain of its last message; records off that chain stay in the file. Off the chain only a part that holds a
    person's prompt was left behind: restored skill copies, hook attachments, and tool results also hang beside the
    chain while the session holds them (on this Mac, 2026-12-30: 94 of 1,007 skill bodies after the last compaction
    in 400 transcripts sat in such side parts and 3 on a branch a rewind left, while the two rewinds found each began
    with a prompt). A record whose parents cannot be followed to the chain, or to the parentless record it starts
    from, is kept, as it was before.
    """
    records = _list_chain_records(lines)
    by_id = {record[_UUID_KEY]: record for _, record in records}
    leaf = next((record for _, record in reversed(records) if _is_conversation_record(record)), None)
    ancestors = _list_ancestors(leaf, by_id) if leaf is not None else []
    is_rooted = bool(ancestors) and _is_root(ancestors[-1])
    branches = _Branches(by_id, {record[_UUID_KEY] for record in ancestors}, is_rooted, {})
    abandoned = {number for number, record in records if ancestors and _is_left_behind(record, branches)}

    return [b"" if number in abandoned else line for number, line in enumerate(lines)]


def _list_chain_records(lines: list[bytes]) -> list[tuple[int, dict[str, Any]]]:
    """The main-chain records that carry an id, from the lines that name a parent."""
    records = ((number, _parse_record(line)) for number, line in enumerate(lines) if _PARENT_UUID_MARKER in line)

    return [
        (number, record)
        for number, record in records
        if record is not None and not record.get(_SIDECHAIN_KEY) and _read_own_id(record)
    ]


def _list_ancestors(leaf: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The leaf and its parents in order, up to the first record whose parent is not in this part."""
    ancestors: list[dict[str, Any]] = []
    seen: set[str] = set()
    record: dict[str, Any] | None = leaf

    while record is not None and record[_UUID_KEY] not in seen:
        ancestors.append(record)
        seen.add(record[_UUID_KEY])
        record = by_id.get(_read_parent_id(record) or "")
    return ancestors


def _is_left_behind(record: dict[str, Any], branches: _Branches) -> bool:
    """Whether the record's parents reach the chain with a prompt on the way, the record itself included. Each record
    read keeps in `branches.known` whether its parents reach the chain and whether a prompt lies on the way, so every
    record is read once."""
    path: list[dict[str, Any]] = []
    on_path: set[str] = set()
    current: dict[str, Any] | None = record

    while current is not None and current[_UUID_KEY] not in branches.chain and current[_UUID_KEY] not in branches.known:
        if current[_UUID_KEY] in on_path:
            current = None
        else:
            path.append(current)
            on_path.add(current[_UUID_KEY])
            current = branches.by_id.get(_read_parent_id(current) or "")
    is_reached, has_prompt = _read_known_way(current, path, branches)

    for step in reversed(path):
        has_prompt = has_prompt or _is_prompt_record(step)

        branches.known[step[_UUID_KEY]] = (is_reached, has_prompt)
    is_reached, has_prompt = branches.known.get(record[_UUID_KEY], (True, False))

    return is_reached and has_prompt


def _read_known_way(
    current: dict[str, Any] | None,
    path: list[dict[str, Any]],
    branches: _Branches,
) -> tuple[bool, bool]:
    """Where an upward read stopped: at the chain, at a record already read, or past the path's last record. A record
    with no parent there sits beside the chain's own first one when that has none either, as a rewind of the first
    prompt leaves it; a parent missing from this part, or a loop, reaches nothing."""
    if current is not None and current[_UUID_KEY] in branches.chain:
        return (True, False)
    elif current is not None:
        return branches.known[current[_UUID_KEY]]
    else:
        return (branches.is_rooted and _is_root(path[-1]), False)


def _read_own_id(record: dict[str, Any]) -> str | None:
    own = record.get(_UUID_KEY)

    return own if isinstance(own, str) and own else None


def _read_parent_id(record: dict[str, Any]) -> str | None:
    """The parent's id, none for a record with no parent or a value that is not an id."""
    parent = record.get(_PARENT_UUID_KEY)

    return parent if isinstance(parent, str) and parent else None


def _is_root(record: dict[str, Any]) -> bool:
    """Whether the record states it has no parent, as the first of a conversation or a compaction does; a parent value
    that is not an id is unknown rather than none."""
    return record.get(_PARENT_UUID_KEY) is None


def _is_conversation_record(record: dict[str, Any]) -> bool:
    """Whether the record is a message of the conversation: a user or assistant record that is neither one Claude Code
    added beside it nor a step a script ran inside a tool call (on this Mac, 2026-12-30: the last user or assistant
    record of 31 of 400 transcripts was such an added one, off the conversation's chain)."""
    return (
        record.get(_RECORD_TYPE_KEY) in _TURN_TYPES
        and record.get(_META_KEY) is not True
        and record.get(_VIRTUAL_KEY) is not True
    )


def _is_prompt_record(record: dict[str, Any]) -> bool:
    """Whether the record is a person's prompt: a message of the conversation from the user that is neither a
    compaction's summary nor tool results."""
    blocks = _list_content_blocks(record)

    return (
        record.get(_RECORD_TYPE_KEY) == _USER_TYPE
        and _is_conversation_record(record)
        and record.get(_COMPACT_SUMMARY_KEY) is not True
        and not any(block.get(_RECORD_TYPE_KEY) == _TOOL_RESULT_TYPE for block in blocks)
    )


def _read_skill_loads(since: list[bytes], heads: tuple[str, ...]) -> _SkillLoads:
    """The lead skill's loads since the compaction, from lines picked by their bytes, so a long transcript and the
    other skills' bodies in it are scanned once rather than parsed."""
    bodies = _list_skill_bodies(since, heads)
    calls = _list_lead_skill_calls(since)
    tool_ids = [body.tool_id for body in bodies if body.tool_id is not None] + [call.tool_id for call in calls]
    outcomes = _read_call_outcomes(since, tool_ids)
    loaded = [
        _SkillText(
            number=body.number, text=body.text, tool_id=body.tool_id, has_arguments=body.tool_id in outcomes.given
        )
        for body in bodies
        if body.tool_id in outcomes.successful
    ]
    restored = [
        _SkillText(number=number, text=text, tool_id=None)
        for number, record in _list_main_records(since, _INVOKED_SKILLS_MARKER)
        for text in _list_restored_skill_texts(record, heads)
    ]
    successful_calls = [call for call in calls if call.tool_id in outcomes.successful]
    held = max(loaded + restored, key=lambda text: text.number, default=None)
    last_call = max(successful_calls, key=lambda call: call.number, default=None)

    return _SkillLoads(held=held, is_unknown=_is_load_unread(held, last_call, outcomes.elided))


def _is_load_unread(held: _SkillText | None, last_call: _ToolCall | None, elided: frozenset[str]) -> bool:
    """Whether the last successful Skill tool load came after the text held and left no line this hook reads: no body,
    and, while a text is held, not the line a re-invocation of the same text leaves."""
    if last_call is None:
        return False
    elif held is None:
        return True
    else:
        return held.number < last_call.number and last_call.tool_id not in elided


def _list_skill_bodies(since: list[bytes], heads: tuple[str, ...]) -> list[_SkillText]:
    """The lead skill's bodies recorded after calls, picked by the bytes of their first line as JSON holds it."""
    marks = [_encode_json_text(head) for head in heads]
    bodies: list[_SkillText] = []

    for number, record in _list_main_records(since, *marks):
        tool_id = record.get(_SOURCE_TOOL_KEY)
        text = _read_skill_body(_read_message_text(record), heads) if _is_meta_body(record) else None

        if isinstance(tool_id, str) and tool_id and text is not None:
            bodies.append(_SkillText(number=number, text=text, tool_id=tool_id))
    return bodies


def _encode_json_text(text: str) -> bytes:
    """The text's bytes inside a JSON string as Claude Code writes it, with letters beyond ASCII kept as they are."""
    return json.dumps(text, ensure_ascii=False)[1:-1].encode(_ENCODING)


def _list_lead_skill_calls(since: list[bytes]) -> list[_ToolCall]:
    """The Skill tool calls that load the lead skill, picked by the bytes of their input as JSON holds it."""
    return [
        _ToolCall(number=number, tool_id=block[_ID_KEY])
        for number, record in _list_main_records(since, _SKILL_CALL_MARKER)
        if record.get(_RECORD_TYPE_KEY) == _ASSISTANT_TYPE
        for block in _list_content_blocks(record)
        if _is_lead_skill_call(block) and isinstance(block.get(_ID_KEY), str)
    ]


def _read_call_outcomes(since: list[bytes], tool_ids: list[str]) -> _CallOutcomes:
    """Which calls ran and ended without an error mark, and which a loaded-earlier line answered, from one scan."""
    marks = [tool_id.encode(_ENCODING) for tool_id in tool_ids]
    records = [record for _, record in _list_main_records(since, *marks)] if marks else []
    blocks = [block for record in records for block in _list_content_blocks(record)]
    calls = [block for block in blocks if block.get(_RECORD_TYPE_KEY) == _TOOL_USE_TYPE]
    called = {block.get(_ID_KEY) for block in calls}
    given = {block.get(_ID_KEY) for block in calls if _has_arguments(block)}
    results = [block for block in blocks if block.get(_RECORD_TYPE_KEY) == _TOOL_RESULT_TYPE]
    ended = {block.get(_TOOL_USE_ID_KEY) for block in results}
    failed = {block.get(_TOOL_USE_ID_KEY) for block in results if block.get(_ERROR_KEY) is True}
    elided = {
        record.get(_SOURCE_TOOL_KEY)
        for record in records
        if _is_meta_body(record) and _read_message_text(record).startswith(_ELIDED_BODY_START)
    }

    return _CallOutcomes(
        successful=frozenset(tool_id for tool_id in tool_ids if tool_id in (called & ended) - failed),
        elided=frozenset(tool_id for tool_id in tool_ids if tool_id in elided),
        given=frozenset(tool_id for tool_id in tool_ids if tool_id in given),
    )


def _has_arguments(block: dict[str, Any]) -> bool:
    tool_input = block.get(_INPUT_KEY)

    return isinstance(tool_input, dict) and bool(tool_input.get(_ARGUMENTS_KEY))


def _is_installed_text(loaded: _SkillText, installed: str) -> bool:
    """Whether the loaded text is the installed file's, followed, only when its call passed arguments, by the block
    Claude Code 2.1.337 adds after a blank line to a skill that has no place for them. The block is matched by its form
    rather than its value, since Claude Code may rewrite the arguments it fills in."""
    if loaded.text == installed:
        return True
    elif loaded.has_arguments and loaded.text.startswith(installed):
        return _ARGUMENTS_TAIL_PATTERN.fullmatch(loaded.text, len(installed)) is not None
    else:
        return False


def _is_meta_body(record: dict[str, Any]) -> bool:
    return record.get(_RECORD_TYPE_KEY) == _USER_TYPE and record.get(_META_KEY) is True


def _list_content_blocks(record: dict[str, Any]) -> list[dict[str, Any]]:
    message = record.get(_MESSAGE_KEY)
    content = message.get(_CONTENT_KEY) if isinstance(message, dict) else None

    return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []


def _read_message_text(record: dict[str, Any]) -> str:
    message = record.get(_MESSAGE_KEY)
    content = message.get(_CONTENT_KEY) if isinstance(message, dict) else None

    if isinstance(content, str):
        return content
    else:
        texts = (block.get(_TEXT_KEY) for block in _list_content_blocks(record))

        return "".join(text for text in texts if isinstance(text, str))


def _list_restored_skill_texts(record: dict[str, Any], heads: tuple[str, ...]) -> list[str]:
    attachment = record.get(_ATTACHMENT_KEY) if record.get(_RECORD_TYPE_KEY) == _ATTACHMENT_TYPE else None

    if isinstance(attachment, dict) and attachment.get(_RECORD_TYPE_KEY) == _INVOKED_SKILLS_TYPE:
        skills = attachment.get(_SKILLS_KEY)
        entries = [skill for skill in skills if isinstance(skill, dict)] if isinstance(skills, list) else []
        contents = [entry.get(_CONTENT_KEY) for entry in entries if entry.get(_NAME_KEY) == _LEAD_SKILL]
        texts = (_read_skill_body(content, heads) for content in contents if isinstance(content, str))

        return [text for text in texts if text is not None]
    else:
        return []


def _read_skill_body(text: str, heads: tuple[str, ...]) -> str | None:
    """The body after the first line when that line names the lead skill's folder, without surrounding blank space."""
    head, _, body = text.partition("\n")

    return body.strip() if head in heads else None


def _read_installed_skill_text() -> str | None:
    try:
        text = (_get_config_directory() / _SKILL_FILE).read_text(encoding=_ENCODING)

        return _FRONT_MATTER_PATTERN.sub("", text, count=1).strip()
    except (OSError, UnicodeDecodeError):
        return None


def _get_config_directory() -> Path:
    return Path(os.environ.get(_CONFIG_DIRECTORY_VARIABLE) or _DEFAULT_CONFIG_DIRECTORY).expanduser()


def _get_assistant_message(record: dict[str, Any]) -> dict[str, Any] | None:
    message = record.get(_MESSAGE_KEY) if record.get(_RECORD_TYPE_KEY) == _ASSISTANT_TYPE else None

    return message if isinstance(message, dict) else None


def _is_lead_skill_call(block: Any) -> bool:
    tool_input = block.get(_INPUT_KEY) if isinstance(block, dict) else None

    return (
        isinstance(tool_input, dict)
        and block.get(_RECORD_TYPE_KEY) == _TOOL_USE_TYPE
        and block.get(_NAME_KEY) == _SKILL_TOOL
        and tool_input.get(_SKILL_INPUT_KEY) == _LEAD_SKILL
    )


if __name__ == "__main__":
    sys.exit(main())
