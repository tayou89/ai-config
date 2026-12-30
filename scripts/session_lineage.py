"""Which session started this one, read from the desktop app's session records or from the session's brief.

Hook input carries no session lineage, so hooks read the app's records
(`claude-code-sessions/*/*/local_*.json` in the app's support folder):
`spawnedFrom` names the session that started a session, `lineageDetached`
marks one moved to the top level, `cliSessionId` names the Claude Code
session the write record files go by, and `isArchived` marks one the app
archived. These records are not a documented
interface; when they or the app's session variable are missing, as in a
terminal session, the record functions here report nothing.
list_open_session_branches is the strict one: the branch sweep deletes what
no session names, so a record it cannot read stops it instead of naming none.

A Claude session started from a terminal, such as Orca's `orca agent launch`
or `orca worktree create --agent claude`, has no such record, and Orca keeps
no session lineage either (`orca agent list` and `orca agent show`, read
2026-11-29), so its starter makes the first line of the brief `[STARTED BY SESSION <id>]`,
or `[STARTED AS TOP-LEVEL BY SESSION <id>]` for a session that leads on its
own, such as a new master, as the app's `lineageDetached` does
(`session-management`, user decision, 2026-11-30). The transcript keeps that first
user message through compactions, so the brief functions here read it there;
a session whose app record exists is judged by that record alone.
"""

from __future__ import annotations

import datetime
import functools
import glob
import itertools
import json
import os
import re
import string
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, TypeVar

from integration_commands import is_linux, is_process_running, list_processes_naming
from question_log import (
    QUEUED_COMMAND_TYPE,
    SESSION_TAB_COMMAND,
    find_queued_human_text,
    has_queued_words_beyond_commands,
    is_human_text,
    list_content_texts,
    list_queued_prompt_texts,
)

CLAUDE_SESSION_ID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
HOST_SESSION_VARIABLE = "CLAUDE_CODE_HOST_SESSION_ID"
CLI_SESSION_VARIABLE = "CLAUDE_CODE_SESSION_ID"
APP_SESSION_PREFIX = "local_"
_SESSION_RECORDS_PATH = Path("Library") / "Application Support" / "Claude" / "claude-code-sessions"
_SESSION_RECORD_PATTERN = "*/*/local_*.json"
_SESSION_RECORD_SUFFIX = ".json"
_SPAWNED_FROM_KEY = "spawnedFrom"
_SESSION_ID_KEY = "sessionId"
_DETACHED_KEY = "lineageDetached"
_TITLE_KEY = "title"
_CLI_SESSION_ID_KEY = "cliSessionId"
_ARCHIVED_KEY = "isArchived"
_WORKTREE_PATH_KEY = "worktreePath"
_BRANCH_KEY = "branch"
_WRITTEN_BRANCHES_KEY = "writtenBranches"
_WRITTEN_BRANCH_SEPARATOR = "\0"
_ENCODING = "utf-8"
_STARTED_WORDS = "STARTED BY SESSION"
_TOP_LEVEL_WORDS = "STARTED AS TOP-LEVEL BY SESSION"
_MARK_FORMAT = "[{words} {session_id}]"
_MARK_PATTERN = re.compile(rf"\[({_STARTED_WORDS}|{_TOP_LEVEL_WORDS}) ([0-9A-Za-z][0-9A-Za-z-]*)\]")
_WRAPPER_PATTERN = re.compile(r"<pasted_content\b[^>]*>")
_BRIEF_HEAD_LENGTH = 4_000
_MAX_BRIEF_LINKS = 6
_Value = TypeVar("_Value")
_TRANSCRIPT_HEAD_BYTES = 1 << 18
_CONFIG_DIRECTORY_VARIABLE = "CLAUDE_CONFIG_DIR"
_DEFAULT_CONFIG_DIRECTORY = "~/.claude"
_PROJECTS_FOLDER = "projects"
_TRANSCRIPT_SUFFIX = ".jsonl"
_TRANSCRIPT_PATTERN = f"{_PROJECTS_FOLDER}/*/*{_TRANSCRIPT_SUFFIX}"
# Each transcript's starter, kept by the file's identity (device, inode, size, and change times) and read again only
# when one of them differs; the version in the name changes when what is kept or how it is read changes.
_STARTERS_RECORD = Path(".ai-config-install") / "lineage-starters-v1.json"
_IDENTITY_FIELDS = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
_STARTER_ENTRY_LENGTH = len(_IDENTITY_FIELDS) + 1
_TEMPORARY_SUFFIX = ".tmp"
_ENTRY_TYPE_KEY = "type"
_USER_TYPE = "user"
_META_KEY = "isMeta"
_TOOL_RESULT_TYPE = "tool_result"
_TOOL_USE_ID_KEY = "tool_use_id"
_PERMISSION_DECISION_KEY = "permissionDecision"
_DECISION_KEY = "decision"
_REJECT_DECISION = "reject"
_SESSION_TRANSCRIPT_PATTERN = f"{_PROJECTS_FOLDER}/*/{{name}}{_TRANSCRIPT_SUFFIX}"
_SHORTEST_SESSION_ID_PREFIX = 8
_APP_SESSION_ID_PATTERN = re.compile(rf"{APP_SESSION_PREFIX}[0-9A-Za-z][0-9A-Za-z_-]*")
_SESSION_ID_SHAPE = "00000000-0000-0000-0000-000000000000"
_SESSION_ID_DASH = "-"
_MESSAGE_KEY = "message"
_CONTENT_KEY = "content"
_TIMESTAMP_KEY = "timestamp"
_UTC_SUFFIX = "Z"
_UTC_OFFSET = "+00:00"
_TOOL_USE_TYPE = "tool_use"
_ID_KEY = "id"
_NAME_KEY = "name"
_INPUT_KEY = "input"
_CWD_KEY = "cwd"
_RUNNING_SESSIONS_FOLDER = "sessions"
_RUNNING_FILE_SUFFIX = ".json"
_PID_KEY = "pid"
_PROCESS_START_KEY = "procStart"
_STATUS_KEY = "status"
_WORKING_STATUSES = frozenset({"busy", "waiting", "shell"})
_COMPACT_SUMMARY_KEY = "isCompactSummary"
_USER_WORDS_MARKS = (b'"user"', f'"{QUEUED_COMMAND_TYPE}"'.encode(_ENCODING))
_SHELL_INPUT_TAG = "<bash-input>"
_COMMAND_TAG = "<command-"
_COMMAND_NAME = re.compile(r"<command-name>\s*(/[^<\s]*)")
_PROC_STAT_PATH = "/proc/{pid}/stat"
_PROC_STAT_END = ")"
_PROC_STAT_START_FIELD = 19
_PS_PROGRAM = "/bin/ps"
_PS_TIMEOUT_SECONDS = 5
_PS_ENVIRONMENT = {"TZ": "UTC", "LC_ALL": "C"}
_PID_DOMAIN_KEY = "pidDomain"
_LINUX_DOMAIN = "linux"
_DOMAIN_SEPARATOR = ":"
_MACHINE_ID_PATH = Path("/etc/machine-id")
_PID_NAMESPACE_PATH = "/proc/self/ns/pid"
_IDLE_STATUS = "idle"
# The status Claude Code keeps during a turn and also, after the turn ended, while background tasks it started still
# run (2.1.350 to 2.1.357 on the Mac, 2026-12-29: two masters had ended their turns while their files said "busy").
_BUSY_STATUS = "busy"
_SIDECHAIN_KEY = "isSidechain"
_SUBTYPE_KEY = "subtype"
_SYSTEM_TYPE = "system"
_ASSISTANT_TYPE = "assistant"
_TURN_END_SUBTYPE = "turn_duration"
_PENDING_WORK_KEYS = ("pendingBackgroundAgentCount", "pendingWorkflowCount")
_VERSION_KEY = "version"
_VERSION_SEPARATOR = "."
# The first version whose turn-end line counts the background work still running (2.1.350 transcripts, 2026-12-29).
_COUNTING_VERSION = (2, 1, 350)
_DENIAL_AFTER_RUN_KEY = "toolDenialAfterRun"
_HOOK_TRANSCRIPT_KEY = "transcript_path"
_HOOK_SESSION_KEY = "session_id"
_HOOK_AGENT_KEY = "agent_id"
_SUBAGENTS_FOLDER = "subagents"
_AGENT_TRANSCRIPT_PREFIX = "agent-"
_CALL_FIELD = "call"
_CALL_TRANSCRIPT_FIELD = "transcript"
_TOOL_USE_RESULT_KEY = "toolUseResult"
_BACKGROUND_TASK_KEY = "backgroundTaskId"
_STDOUT_KEY = "stdout"
_STDERR_KEY = "stderr"
_INTERRUPTED_KEY = "interrupted"
_IS_ERROR_KEY = "is_error"
_SESSION_WORD_EDGE = "0-9A-Za-z-"
_SHORT_RESUME_OPTION = "-r"
DIALOG_SWITCH_VARIABLE = "SUB_SESSION_QUESTION"
DIALOG_SWITCH_OFF = "off"
# A person who wrote in a conversation this recently is taken to be watching it: in the records read for this check the
# user answered a dialog within two minutes of writing, while dialogs nobody watched waited for hours (2026-12-08, and
# three subagents of a master two hours each on 2026-12-23).
RECENT_WORDS_SECONDS = 600
_TRANSCRIPT_CHUNK_BYTES = 1 << 20
_TRANSCRIPT_TAIL_BYTES = 32 << 20
_TIMED_LINE_BYTES = 256 << 10
_LINE_BREAK_BYTES = b"\n"


@dataclass(frozen=True)
class _StarterEntry:
    """A transcript's identity when its starter was read, and that starter, "" for none."""

    identity: tuple[int, ...]
    starter: str


@dataclass(frozen=True)
class BriefMark:
    """The first line of a brief: which session started this one, and whether it was started to lead on its own."""

    starter_id: str
    is_top_level: bool


@dataclass(frozen=True)
class RecordedCall:
    """A tool call as the transcript records it: the tool's name, its input, and the folder the session worked in."""

    name: str
    tool_input: dict[str, Any]
    cwd: str | None


@dataclass(frozen=True)
class CallOutcome:
    """What a transcript records of one call: whether its permission step turned it down before it ran, the call
    itself, None when no line holds it, and whether it may be over: a result of the call, whatever it says, other than
    the one Claude Code writes as it moves a command to the background, which keeps running, or a line naming the call
    that cannot be read, which may be its result."""

    turned_down: bool
    recorded: RecordedCall | None
    may_be_over: bool = False


@dataclass(frozen=True)
class CallReference:
    """One tool call as its conversation's transcript names it: the call's id and that transcript, a subagent's own for
    its calls. A record a hook writes before a call keeps it, so whoever reads the record later can tell from the
    transcript whether the call still runs or has ended, turned down included, which no hook can know at that step:
    Claude Code runs a step's hooks in parallel and takes the strictest answer (hooks reference, read 2026-12-27), and
    the user answers after them."""

    call_id: str
    transcript: str

    @classmethod
    def read_fields(cls, data: dict[str, Any]) -> CallReference | None:
        """The call a record's fields name, or None for a record without both, such as one written before records
        kept the call."""
        call_id = data.get(_CALL_FIELD)
        transcript = data.get(_CALL_TRANSCRIPT_FIELD)

        if isinstance(call_id, str) and call_id and isinstance(transcript, str) and transcript:
            return cls(call_id, transcript)
        else:
            return None

    @classmethod
    def has_damaged_fields(cls, data: dict[str, Any]) -> bool:
        """Whether a record names a call in fields that do not read as one, so the record is damaged rather than one
        written before records kept the call."""
        is_named = _CALL_FIELD in data or _CALL_TRANSCRIPT_FIELD in data

        return is_named and cls.read_fields(data) is None

    def to_fields(self) -> dict[str, str]:
        return {_CALL_FIELD: self.call_id, _CALL_TRANSCRIPT_FIELD: self.transcript}


@dataclass(frozen=True)
class RunningSession:
    """A Claude Code process running a conversation now: its process id, its status, such as "idle" between turns,
    "busy" during one or while background work it started runs after it, and "waiting" or "shell" at other times
    (files read 2026-12-07 and 2026-12-29), and the conversation's id."""

    pid: int
    status: str
    session_id: str

    @property
    def is_idle(self) -> bool:
        """Between turns, waiting for its next message."""
        return self.status == _IDLE_STATUS

    @property
    def is_busy(self) -> bool:
        """In a turn, or between turns while background work it started runs: a turn's start does not write the file
        again while it reads busy (a master's file kept the time of its 08:46 turn through four later turns,
        2026-12-29), so the transcript tells the two apart."""
        return self.status == _BUSY_STATUS

    @property
    def is_working(self) -> bool:
        """In a turn, at a permission dialog, or running a command the user typed; a status this does not know is
        neither this nor idle (review, 2026-12-21)."""
        return self.status in _WORKING_STATUSES


def has_turn_ended(transcript_path: str) -> bool:
    """Whether the conversation's last turn ended with no background agent or workflow still running, by the line
    Claude Code writes when a turn ends, after its stop hooks (619 of 623 such lines in two masters' transcripts
    followed the stop-hook summary, read 2026-12-29); from 2.1.350 that line holds the count of background agents and
    workflows still running only when there are some (276 of 511 and 89 of 119 lines in two transcripts held an agent
    count, none a zero, read 2026-12-29). A later message of the user's, another session's, or Claude's starts or
    continues a turn, while a summary written when the conversation was compacted does not; a line from an earlier
    version, a last line Claude Code is still writing, or none within 32 MiB, does not show the turn ended (review of
    the code, 2026-12-29). Raises OSError when the transcript cannot be read."""
    lines = _read_lines_backwards(transcript_path)
    last = next(lines, b"")
    is_half_written = last is not None and bool(last) and _read_json_line(last) is None
    marks = (_read_line_mark(line) for line in itertools.chain([last], lines))

    if is_half_written:
        return False
    else:
        return next((mark for mark in marks if mark is not None), False)


def _read_line_mark(line: bytes | None) -> bool | None:
    return _read_turn_mark(_read_json_line(line)) if line is not None else False


def _read_turn_mark(entry: Any) -> bool | None:
    """True for a turn's end with nothing left running, False for a line inside a turn or an end that leaves work
    running or cannot tell, None for a line that is neither."""
    is_main = isinstance(entry, dict) and not entry.get(_SIDECHAIN_KEY)
    kind = entry.get(_ENTRY_TYPE_KEY) if is_main else None

    if kind == _SYSTEM_TYPE and entry.get(_SUBTYPE_KEY) == _TURN_END_SUBTYPE:
        return _has_counted_pending_work(entry) and not any(entry.get(key) for key in _PENDING_WORK_KEYS)
    elif kind == _ASSISTANT_TYPE or (kind == _USER_TYPE and not entry.get(_COMPACT_SUMMARY_KEY)):
        return False
    else:
        return None


def _has_counted_pending_work(entry: dict[str, Any]) -> bool:
    """Whether the turn's end comes from a version that counts the work still running."""
    version = entry.get(_VERSION_KEY)
    parts = version.split(_VERSION_SEPARATOR) if isinstance(version, str) else []

    return (
        all(part.isascii() and part.isdigit() for part in parts)
        and len(parts) == len(_COUNTING_VERSION)
        and tuple(int(part) for part in parts) >= _COUNTING_VERSION
    )


class LineageSource(str, Enum):
    """Where the record that another session started this one comes from."""

    APP_RECORD = "app record"
    BRIEF_LINE = "brief line"


def find_lineage_source(transcript_path: str | None) -> LineageSource | None:
    """Where this session's starter is recorded, or None for a top-level session, one moved to the top level, and
    one whose record or transcript cannot be read."""
    record = read_host_session_record()

    if record is not None:
        return LineageSource.APP_RECORD if is_under_another_session(record) else None
    else:
        mark = read_brief_mark(transcript_path)

        return LineageSource.BRIEF_LINE if mark is not None and not mark.is_top_level else None


class DialogPlace(str, Enum):
    """Whether a dialog shown now would reach someone; str and Enum rather than StrEnum, since the macOS check runs
    Python 3.9."""

    SEEN = "seen"
    UNSEEN = "unseen"
    UNREADABLE = "unreadable"


def find_dialog_place(transcript_path: str | None, is_subagent: bool, recent_seconds: int) -> DialogPlace:
    """Whether a dialog in this conversation would be seen. A session a brief started, not as top-level, and any
    subagent, whose dialog shows in its session's tab, are watched only when the user wrote in the session within
    `recent_seconds`; a top-level session's own calls, and a session whose start cannot be read, keep their dialogs,
    since turning them down would also stop the user's own tab. A hook judges once per run (`dialog_relay`), so a
    guard's records and its answer agree."""
    is_checked = os.environ.get(DIALOG_SWITCH_VARIABLE) != DIALOG_SWITCH_OFF

    if is_checked and (is_subagent or find_lineage_source(transcript_path) == LineageSource.BRIEF_LINE):
        return _read_words_place(transcript_path, time.time(), recent_seconds)
    else:
        return DialogPlace.SEEN


def make_starter_line(session_id: str) -> str:
    return _MARK_FORMAT.format(words=_STARTED_WORDS, session_id=session_id)


def make_top_level_line(session_id: str) -> str:
    return _MARK_FORMAT.format(words=_TOP_LEVEL_WORDS, session_id=session_id)


def find_brief_mark(brief: str) -> BriefMark | None:
    """The mark on a brief's first line, after the blank lines and the paste wrapper Orca may add around it."""
    lines = (line.strip() for line in brief[:_BRIEF_HEAD_LENGTH].splitlines())
    first = next((line for line in lines if line and not _WRAPPER_PATTERN.fullmatch(line)), "")
    match = _MARK_PATTERN.fullmatch(first)

    return BriefMark(match.group(2), match.group(1) == _TOP_LEVEL_WORDS) if match else None


def read_brief_mark(transcript_path: str | None) -> BriefMark | None:
    """The mark on the first line of this session's first prompt, read from its transcript."""
    head = _read_transcript_head(Path(transcript_path)) if transcript_path else None

    return _find_head_mark(head)


@dataclass
class BriefLinks:
    """The transcripts, brief marks, desktop-app records, and open state of the sessions one judgment meets, each read
    once, since the finished tabs one close lists often share the sessions above them (review, 2026-12-22). A lookup
    that raises is not kept, so it fails again for the next tab that needs it; one that finds nothing is."""

    _transcripts: dict[str, str | None] = field(default_factory=dict, init=False)
    _marks: dict[str, BriefMark | None] = field(default_factory=dict, init=False)
    _records: dict[str, dict[str, Any] | None] = field(default_factory=dict, init=False)
    _closed: dict[str, bool] = field(default_factory=dict, init=False)
    _app_records: list[dict[str, Any]] | None = field(default=None, init=False)

    def find_transcript(self, session_id: str) -> str | None:
        return _remember(self._transcripts, session_id, find_only_session_transcript)

    def find_chain(self, session_id: str, ancestors: Collection[str]) -> list[str] | None:
        """The sessions between this one and the first of these ancestors that started it through task briefs, the
        nearest first and none when an ancestor started it itself, or None when the brief marks lead to no ancestor: a
        link whose transcript is gone, found in more than one folder, or holds no mark, a session that leads on its own,
        this one included, by a brief mark that says so or by a desktop-app record that puts it under no session, such
        as another project's master, a loop, this session named as its own starter, or more than _MAX_BRIEF_LINKS
        sessions between, and a session whose desktop-app record puts it under a session other than the one its brief
        names. Ids compare in any case, as Claude Code reads them. Raises SessionRecordError when a desktop-app record
        or a folder of them cannot be read (review, 2026-12-22)."""
        wanted = {ancestor.casefold() for ancestor in ancestors}
        seen = {session_id.casefold()}
        chain: list[str] = []
        current = session_id
        mark = None if self._leads_on_its_own(session_id) else self._read_mark(session_id)

        while (
            mark is not None
            and not mark.is_top_level
            and mark.starter_id.casefold() not in seen
            and self._is_app_starter(current, mark.starter_id)
        ):
            if mark.starter_id.casefold() in wanted:
                return chain
            elif len(chain) < _MAX_BRIEF_LINKS and not self._leads_on_its_own(mark.starter_id):
                current = mark.starter_id
                chain.append(current)
                seen.add(current.casefold())
                mark = self._read_mark(current)
            else:
                return None
        return None

    def is_closed(self, session_id: str) -> bool:
        """No Claude Code process runs the conversation, by a running-session file or by a command line that names it,
        as one resuming it without such a file does (#158), and the desktop app, when it keeps a record of it, has
        archived it, since an app session stays open until then (folder_owner.read_owner_state). Raises OSError or
        CommandError when a running session or the processes cannot be read, and SessionRecordError for a record."""
        return _remember(self._closed, session_id, self._read_closed)

    def is_top_level(self, cli_session: str | None, transcript_path: str | None) -> bool:
        """Whether no recorded starter is above the session this process runs in, as for a project master or a main
        session: its desktop-app records, found by the app's id and by its Claude Code id, as for an app session
        resumed in a terminal, decide when there is one, and each must put it under no session; otherwise its
        transcript's first prompt names no starter or marks it started to lead on its own. A desktop session whose
        record cannot be found, and a transcript that cannot be read up to its first prompt, count as under another
        session, so a close asks rather than passes. The records are the ones this judgment reads anyway (master's
        check, 2026-12-22: reading them again made a two-level decision take 0.65 s). Raises SessionRecordError when a
        desktop-app record or a folder of them cannot be read, or several name the session (review, 2026-12-22)."""
        host_session = _get_host_session()
        records = self._list_app_records() if host_session or cli_session else []
        host_record = _find_app_record(host_session, records) if host_session else None
        cli_record = _find_app_record(cli_session, records) if cli_session else None
        found = [record for record in (host_record, cli_record) if record is not None]

        if host_session and host_record is None:
            return False
        elif found:
            return not any(is_under_another_session(record) for record in found)
        else:
            return _is_top_level_brief(transcript_path)

    def _read_mark(self, session_id: str) -> BriefMark | None:
        return _remember(self._marks, session_id, lambda name: read_brief_mark(self.find_transcript(name)))

    def _find_record(self, session_id: str) -> dict[str, Any] | None:
        return _remember(self._records, session_id, lambda name: _find_app_record(name, self._list_app_records()))

    def _list_app_records(self) -> list[dict[str, Any]]:
        if self._app_records is None:
            self._app_records = _read_app_records()
        return self._app_records

    def _read_closed(self, session_id: str) -> bool:
        record = self._find_record(session_id)
        is_app_open = record is not None and not is_archived(record)

        return not is_app_open and find_running_session(session_id) is None and not list_session_processes(session_id)

    def _leads_on_its_own(self, session_id: str) -> bool:
        """A session the desktop app keeps a record of and does not put under another one, such as one detached from
        its starter in the app; a session started in a terminal has no record."""
        record = self._find_record(session_id)

        return record is not None and not is_under_another_session(record)

    def _is_app_starter(self, session_id: str, starter_id: str) -> bool:
        """A session the desktop app keeps a record of is judged by that record alone, so the session it puts this one
        under must be the one the brief names (review, 2026-12-22); a session started in a terminal has no record."""
        record = self._find_record(session_id)
        spawned_from = record.get(_SPAWNED_FROM_KEY) if record is not None else None
        parent_id = spawned_from.get(_SESSION_ID_KEY) if isinstance(spawned_from, dict) else None
        starter = self._find_record(starter_id) if record is not None else None
        names = (starter_id, *((starter.get(_SESSION_ID_KEY), starter.get(_CLI_SESSION_ID_KEY)) if starter else ()))
        is_named = isinstance(parent_id, str) and any(_is_same_session(name, parent_id) for name in names)

        return record is None or is_named


def _remember(cache: dict[str, _Value], session_id: str, read: Callable[[str], _Value]) -> _Value:
    """Ids compare in any case, as Claude Code reads them."""
    key = session_id.casefold()

    if key not in cache:
        cache[key] = read(session_id)
    return cache[key]


def _is_top_level_brief(transcript_path: str | None) -> bool:
    """Every line up to the first prompt must read, since a line that does not could be the brief that names a
    starter (review, 2026-12-22: a first line over the read limit was taken as no brief)."""
    head = _read_transcript_head(Path(transcript_path)) if transcript_path else None
    entries = [_read_json_line(line) for line in head.splitlines()] if head is not None else []
    prompts = [index for index, entry in enumerate(entries) if _is_prompt_entry(entry)]
    first = prompts[0] if prompts else None

    if first is not None and None not in entries[:first]:
        text = _read_message_text(entries[first])
        mark = find_brief_mark(text) if text else None

        return mark is None or mark.is_top_level
    else:
        return False


def read_call_outcomes(transcript_path: str, call_ids: Collection[str]) -> dict[str, CallOutcome]:
    """What the transcript records of each call, read in one pass, since a transcript can hold hundreds of megabytes
    (review, 2026-12-07: 0.7–0.9 s for one of 181 MB). A call was turned down when its permission step said no before
    it ran: the user's no, a dialog closed unanswered, or a hook's or a setting's refusal, each of which Claude Code
    2.1.337 writes on the line holding the call's result as permissionDecision with decision "reject" (transcripts
    read 2026-12-06 and 2026-12-07). The call itself is its tool use, an inner call of a script included. Only lines
    that name one of the calls are parsed. A transcript that cannot be read raises OSError."""
    wanted = sorted(set(call_ids))

    if wanted:
        return _read_outcomes(Path(transcript_path), wanted)
    else:
        return {}


def read_call_reference(hook_input: dict[str, Any]) -> CallReference | None:
    """The call a hook runs for, or None when the input names no call id or no transcript that exists."""
    call_id = hook_input.get(_TOOL_USE_ID_KEY)
    transcript = _find_call_transcript(hook_input)

    if isinstance(call_id, str) and call_id and transcript is not None:
        return CallReference(call_id, str(transcript))
    else:
        return None


def list_running_calls(calls: Iterable[CallReference]) -> set[CallReference]:
    """The calls whose transcripts hold no result for them yet, so they may still run, each transcript read once. A
    record a hook wrote before its call is read by a program that call runs, which finds the call running; a call
    that ended, or was turned down in any way, has a result line whatever it says, and is left out, as is a call named
    on a line that cannot be read or in a transcript that cannot be read. A command Claude Code moved to the
    background keeps running after its result and gets no later one, so it counts even once it has ended, and so does
    a call whose result never comes, such as one whose conversation stopped while its dialog waited, so a reader that
    must not count it twice keeps what it used. Claude Code writes a transcript behind the conversation (hooks
    reference), and writes the results of a Code Mode script's inner calls only when the script ends (transcripts read
    2026-12-27), so a result written a moment ago, or a refusal inside a script still running, may not be there yet."""
    groups: dict[str, set[str]] = {}

    for call in calls:
        groups.setdefault(call.transcript, set()).add(call.call_id)
    return {
        CallReference(call_id, transcript)
        for transcript, call_ids in groups.items()
        for call_id in _list_running_ids(transcript, call_ids)
    }


def find_running_session(session_id: str) -> RunningSession | None:
    """The Claude Code process running the conversation now, from the file each one keeps in the config folder's
    sessions folder while it runs, named after its process id (Claude Code 2.1.337, files read 2026-12-07), or None
    when none runs it. A file whose process ended, or whose process id the system gave to a program that started at
    another moment, as after a restart, names no running session. Raises OSError when the folder cannot be listed,
    when a file whose process still runs cannot be read, since it may name the conversation, and when a file naming
    the conversation was written where process ids differ from here, as in a container sharing the config folder,
    which Claude Code itself counts as running and this computer cannot check (review, 2026-12-07)."""
    folder = _get_config_directory() / _RUNNING_SESSIONS_FOLDER

    try:
        paths = sorted(folder.iterdir())
    except FileNotFoundError:
        return None
    else:
        rows = [_read_running_file(path) for path in paths if path.suffix == _RUNNING_FILE_SUFFIX]
        named = [row for row in rows if row is not None and _is_same_session(row.get(_SESSION_ID_KEY), session_id)]
        sessions = [_prove_running(row) for row in named]

        return next((session for session in sessions if session is not None), None)


def find_process_session(pid: int) -> RunningSession | None:
    """The conversation the Claude Code process with this id runs now, from the running-session file named after it,
    or None when the process keeps no such file, as a program other than Claude Code does, or when the file is left
    from an ended process or names another. Raises OSError as find_running_session does for a file that cannot be
    read while its process runs or that was written where process ids differ from here."""
    path = _get_config_directory() / _RUNNING_SESSIONS_FOLDER / f"{pid}{_RUNNING_FILE_SUFFIX}"
    row = _read_running_file(path)
    session_id = row.get(_SESSION_ID_KEY) if row is not None else None
    is_named = isinstance(session_id, str) and bool(session_id)

    if row is not None and type(row[_PID_KEY]) is int and row[_PID_KEY] == pid and is_named:
        return _prove_running(row)
    else:
        return None


def _is_same_session(recorded: object, session_id: str) -> bool:
    """Claude Code checks a session id in any case (`/…/i`, binary read 2026-12-07), and a file system that ignores
    case, as the Mac's does, finds the same transcript for it (review, 2026-12-08)."""
    return isinstance(recorded, str) and recorded.casefold() == session_id.casefold()


def list_session_processes(session_id: str) -> list[int]:
    """The processes, other than this one and those above it, whose command line names the conversation by its id,
    as a Claude Code process resuming it does (`--resume <id>`), one that keeps no running-session file included,
    since Claude Code 2.1.337 writes that file only for some kinds of run (binary read 2026-12-07). The id may follow
    `-r` in one word, and it matches in any case, as Claude Code reads it (review, 2026-12-08). Raises CommandError
    when the processes cannot be listed."""
    start = rf"(?:(?<![{_SESSION_WORD_EDGE}])|(?<=\s{_SHORT_RESUME_OPTION}))"
    pattern = re.compile(rf"{start}{re.escape(session_id)}(?![{_SESSION_WORD_EDGE}])", re.IGNORECASE)

    return list_processes_naming(pattern)


def has_user_words(transcript_path: str) -> bool:
    """Whether the user wrote in this conversation: a message typed, pasted, picked from a suggestion, or queued
    during a turn, a turn they stopped, or a command they ran in the tab, as opposed to a started brief, another
    program's notice, another session's or agent's message, a summary, a tool's own result, or a session's `/rename`
    of its own tab, told apart as the question log tells the user's words (question_log.is_human_text, PR #179). A
    command counts here, since a tab whose words are missed closes without a question. A line that is cut off or holds
    no entry is skipped. Raises OSError when the transcript cannot be read."""
    with open(transcript_path, "rb") as stream:
        entries = (_read_json_line(line) for line in stream if any(mark in line for mark in _USER_WORDS_MARKS))

        return any(_holds_user_words_or_commands(entry) for entry in entries)


def _holds_user_words(entry: Any) -> bool:
    """Whether an entry holds words only the user writes, as the unseen-dialog check reads them: a prompt's text parts
    (`_list_prompt_texts`) or a message queued during a turn, where every slash command may be one the session typed
    into its own pane, so no command counts and a dialog is never kept for a user who is not there."""
    return any(is_human_text(text) for text in _list_prompt_texts(entry)) or any(
        has_queued_words_beyond_commands(text) for text in list_queued_prompt_texts(entry)
    )


def _holds_user_words_or_commands(entry: Any) -> bool:
    """Whether an entry holds the user's words or a command they ran, as tab closing reads them: the prompt parts
    `_holds_user_words` reads or a command recorded in one, and a message queued during a turn with only a session's
    `/rename` taken as the session's."""
    prompt_texts = _list_prompt_texts(entry)

    return any(is_human_text(text) or _is_user_command(text) for text in prompt_texts) or any(
        find_queued_human_text(text) for text in list_queued_prompt_texts(entry)
    )


def _list_prompt_texts(entry: Any) -> list[str]:
    """A prompt's text parts, each judged apart, since the desktop app puts a reminder part of its own before the
    user's message; also those beside a tool's result, where Claude Code 2.1.332 puts what the user typed into a
    permission dialog; none for a summary or another entry. A message typed during a turn, which Claude Code 2.1.333
    records only as a queued command attachment (master's check, 2026-12-22), is read through
    `question_log.list_queued_prompt_texts`."""
    message = (
        entry.get(_MESSAGE_KEY) if _is_prompt_entry(entry) and entry.get(_COMPACT_SUMMARY_KEY) is not True else None
    )

    return list_content_texts(message.get(_CONTENT_KEY) if isinstance(message, dict) else None)


def _is_user_command(text: str) -> bool:
    """Whether a prompt's text records a command the user ran in the tab: a `!` shell command, which Claude Code
    records as a bash-input block (marked as the user's in 2.1.317), or a slash command other than the `/rename` a
    session types into its own tab (re-survey 2026-12-27: 282 shell and 40 slash commands in top-level tabs read as no
    words, so a finished tab the user only ran commands in could close without a question)."""
    stripped = text.lstrip()
    command = _COMMAND_NAME.search(stripped) if stripped.startswith(_COMMAND_TAG) else None

    return stripped.startswith(_SHELL_INPUT_TAG) or (command is not None and command.group(1) != SESSION_TAB_COMMAND)


def find_session_transcript(session_id: str) -> str | None:
    """The transcript of the Claude Code session with this id in any project folder, or None when none is there."""
    pattern = _SESSION_TRANSCRIPT_PATTERN.format(name=glob.escape(session_id))
    found = sorted(_get_config_directory().glob(pattern))

    return str(found[0]) if found else None


def find_only_session_transcript(session_id: str) -> str | None:
    """The transcript of the session with this id, or None when no project folder holds one, more than one does, or a
    folder cannot be listed, since a copy made under the same id, in any letter case, could then stand in for the real
    one, and a glob skips a folder it cannot read without a word (review, 2026-12-22)."""
    wanted = f"{session_id.casefold()}{_TRANSCRIPT_SUFFIX}"

    try:
        folders = _list_transcript_folder(_get_config_directory() / _PROJECTS_FOLDER)
        found = [
            entry
            for folder in folders
            for entry in _list_transcript_folder(folder)
            if entry.name.casefold() == wanted and entry.is_file()
        ]
    except (SessionIdError, OSError):
        return None
    else:
        return str(found[0]) if len(found) == 1 else None


def complete_session_id(text: str) -> str:
    """The whole id of the session a text names, for a handover to record: a whole Claude Code id in lower case, as
    Claude Code writes it, and the start of one, at least eight characters of it, as the one id on this computer that
    a transcript or a running session's file names and that starts with it, as Git takes a unique abbreviation of a
    commit id and refuses an ambiguous one (git-rev-parse, "Specifying Revisions"); the app's id (`local_…`) stays as
    given. Raises SessionIdError for a start of an id that is shorter, names no session here or several, or cannot be
    checked because a folder of sessions cannot be read, and for any other text, such as a session's title, an Orca
    terminal handle, a shortened id ending in dots, or a made-up name, which would record an owner no session is
    (2026-12-14: a handover recorded the first eight characters of the receiver's id, so the receiver could not clean
    up its own folder; follow-up of 2026-12-08: only a whole id or the app's id is taken)."""
    lowered = text.lower()

    if CLAUDE_SESSION_ID_PATTERN.fullmatch(lowered):
        return lowered
    elif _is_session_id_start(lowered):
        return _find_only_session_id(lowered)
    elif _is_app_session_id(text):
        return text
    else:
        raise SessionIdError(
            f"{text!r} is not a session id: give the app's id (local_…), the whole Claude Code id, or its first {_SHORTEST_SESSION_ID_PREFIX} characters or more"
        )


def complete_recorded_session_id(text: str) -> str:
    """The whole id a recorded or looked-up text names, since a handover before 2026-12-14 could record only the first
    characters of one; a text that names no session here, or several, or whose sessions cannot all be listed, stays
    as written, so it still matches none. Completing an old record is a migration, unlike Git, which never stores an
    abbreviation: a terminal owner's next call the folder check judges there stores its whole id with its process,
    while an app owner's record keeps the text and is completed at each read."""
    try:
        return complete_session_id(text)
    except SessionIdError:
        return text


def _is_session_id_start(text: str) -> bool:
    """Whether a text is the start of a Claude Code id, shorter than the whole id: hexadecimal digits with dashes where
    the id has them."""
    return 0 < len(text) < len(_SESSION_ID_SHAPE) and all(
        letter == shape if shape == _SESSION_ID_DASH else letter in string.hexdigits
        for letter, shape in zip(text, _SESSION_ID_SHAPE)
    )


def _find_only_session_id(prefix: str) -> str:
    _check_session_id_prefix_length(prefix)
    found = _list_session_ids(prefix)

    if len(found) == 1:
        return found[0]
    elif found:
        raise SessionIdError(f"{prefix!r} starts the ids of {len(found)} sessions on this computer: give the whole id")
    else:
        raise SessionIdError(f"no session on this computer has an id starting with {prefix!r}: give the whole id")


def _check_session_id_prefix_length(prefix: str) -> None:
    if len(prefix) < _SHORTEST_SESSION_ID_PREFIX:
        raise SessionIdError(
            f"{prefix!r} is too short to name a session: give its whole id or its first {_SHORTEST_SESSION_ID_PREFIX} characters or more"
        )


def _is_app_session_id(text: str) -> bool:
    """Whether a text has the shape of the app's id of a session, `local_` and letters, digits, and dashes, so a
    shortened id ending in dots, a file name pattern, or a path is refused rather than recorded or matched against
    the app's record files (review, 2026-12-29)."""
    return _APP_SESSION_ID_PATTERN.fullmatch(text) is not None


def _list_session_ids(prefix: str) -> list[str]:
    """The ids starting with this text of the sessions on this computer: those with a transcript, and those running,
    since a session that has not finished its first turn may have none yet (review, 2026-12-14)."""
    names = _list_transcript_session_ids() | _list_running_session_ids()

    return sorted(name for name in names if name.startswith(prefix) and CLAUDE_SESSION_ID_PATTERN.fullmatch(name))


def _list_transcript_session_ids() -> set[str]:
    """The ids, in lower case, of the sessions with a transcript here."""
    folders = _list_transcript_folder(_get_config_directory() / _PROJECTS_FOLDER)

    return {
        entry.stem.lower()
        for folder in folders
        for entry in _list_transcript_folder(folder)
        if entry.suffix == _TRANSCRIPT_SUFFIX
    }


def _list_transcript_folder(folder: Path) -> list[Path]:
    """What a folder of transcripts or of project folders holds; nothing for one that is gone or is a file. Raises
    SessionIdError when it cannot be listed, since a transcript there could share the start being completed, while a
    glob skips such a folder without a word (review, 2026-12-14)."""
    try:
        return sorted(folder.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError as error:
        raise SessionIdError(
            f"the session transcripts here cannot all be listed ({error}): give the whole id"
        ) from error


def _list_running_session_ids() -> set[str]:
    """The ids of the sessions running here. Raises SessionIdError when a running session's file cannot be read, since
    its id could share the start being completed."""
    folder = _get_config_directory() / _RUNNING_SESSIONS_FOLDER

    try:
        rows = [_read_running_file(path) for path in sorted(folder.iterdir()) if path.suffix == _RUNNING_FILE_SUFFIX]
    except FileNotFoundError:
        return set()
    except OSError as error:
        raise SessionIdError(f"the running sessions here cannot all be read ({error}): give the whole id") from error
    else:
        ids = (row.get(_SESSION_ID_KEY) for row in rows if row is not None)

        return {session_id.lower() for session_id in ids if isinstance(session_id, str)}


def count_brief_started_sessions(session_id: str | None, transcript_path: str | None) -> int:
    """How many sessions a brief marks as started by this one, or 0 when another session started this one."""
    if session_id and transcript_path:
        return _count_sessions_started_by(session_id, Path(transcript_path))
    else:
        return 0


class SessionIdError(Exception):
    """A text that names no session on this computer, or several, where one session must be named."""


class SessionRecordError(Exception):
    """A desktop app session record exists but cannot be read, so the sessions that use a branch are unknown."""


def read_host_session_record() -> dict[str, Any] | None:
    """This session's own record, or None outside the desktop app or when the record is missing."""
    return _read_session_record(_get_host_session(), _get_records_directory())


def count_started_sessions(record: dict[str, Any]) -> int:
    """How many sessions the session with this record started, or 0 when it is under another session."""
    session_id = record.get(_SESSION_ID_KEY)

    if isinstance(session_id, str) and session_id and not is_under_another_session(record):
        paths = _get_records_directory().glob(_SESSION_RECORD_PATTERN)

        return sum(1 for path in paths if _is_started_by(path, session_id))
    else:
        return 0


def find_session_record(session_id: str) -> dict[str, Any] | None:
    """The app's record of a session named by its app id (`local_…`), its Claude Code id, or enough of that id to name
    one session here, or None when there is none.

    A terminal session has no app record, so it reads as None too.
    """
    records = _get_records_directory()
    whole = complete_recorded_session_id(session_id)

    if whole.startswith(APP_SESSION_PREFIX):
        return _read_session_record(whole, records)
    elif whole and records.is_dir():
        matching = (path for path in records.glob(_SESSION_RECORD_PATTERN) if _is_cli_session_record(path, whole))
        found = next(matching, None)
        record = _read_json(found) if found is not None else None

        return record if isinstance(record, dict) else None
    else:
        return None


def _find_app_record(session_id: str, records: Collection[dict[str, Any]]) -> dict[str, Any] | None:
    """The one app record among these that names this Claude Code or app id in any case, or None when none does.
    Raises SessionRecordError when several name it, since either could put the session under another one or none."""
    found = [record for record in records if _names_session(record, session_id)]

    if len(found) <= 1:
        return found[0] if found else None
    else:
        raise SessionRecordError(f"{len(found)} app records name the session {session_id}")


def _read_app_records() -> list[dict[str, Any]]:
    """Every app record, each parsed whole, since a half-written one, even one not naming the id yet, or a folder that
    cannot be listed could be the record that decides a session (review, 2026-12-22: a byte search skipped such a
    record, and a glob an unreadable folder). Raises SessionRecordError when one cannot be listed or read."""
    return [_read_strict_record(path) for path in _list_record_files()]


def _list_record_files() -> list[Path]:
    records = _get_records_directory()

    try:
        groups = sorted(records.iterdir()) if records.is_dir() else []
        folders = [folder for group in groups if group.is_dir() for folder in sorted(group.iterdir())]
        entries = [entry for folder in folders if folder.is_dir() for entry in sorted(folder.iterdir())]
        paths = [entry for entry in entries if _is_record_name(entry.name) and entry.is_file()]
    except OSError as error:
        raise SessionRecordError(f"the app session records cannot all be listed ({error})") from error
    else:
        return paths


def _read_strict_record(path: Path) -> dict[str, Any]:
    try:
        record: dict[str, Any] = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError) as error:
        raise SessionRecordError(f"the app session record {path} cannot be read ({error})") from error
    else:
        _check_record_object(path, record)
        return record


def _names_session(record: dict[str, Any], session_id: str) -> bool:
    names = (record.get(_CLI_SESSION_ID_KEY), record.get(_SESSION_ID_KEY))

    return any(_is_same_session(name, session_id) for name in names)


def _is_record_name(name: str) -> bool:
    return name.startswith(APP_SESSION_PREFIX) and name.endswith(_SESSION_RECORD_SUFFIX)


def read_cli_session_id(record: dict[str, Any]) -> str | None:
    """The Claude Code session id an app record names, which the write record files go by."""
    cli_session_id = record.get(_CLI_SESSION_ID_KEY)

    return cli_session_id if isinstance(cli_session_id, str) and cli_session_id else None


def read_app_session_id(record: dict[str, Any]) -> str | None:
    """The desktop-app id (`local_…`) an app record belongs to."""
    session_id = record.get(_SESSION_ID_KEY)

    return session_id if isinstance(session_id, str) and session_id else None


def read_worktree_path(record: dict[str, Any]) -> str | None:
    """The worktree the app made for the session, which its record names only for a session started in one."""
    worktree_path = record.get(_WORKTREE_PATH_KEY)

    return worktree_path if isinstance(worktree_path, str) and worktree_path else None


def is_archived(record: dict[str, Any] | None) -> bool:
    """Whether the app has archived the session, so it no longer runs; a session with no record does not count."""
    return record is not None and record.get(_ARCHIVED_KEY) is True


def list_open_session_branches() -> set[str]:
    """Branches that sessions not archived name; none on a computer without the desktop app's records.

    A record names the branch its session works on (`branch`) and every
    folder and branch it wrote in (`writtenBranches`, folder and branch
    joined by a NUL character). Raises SessionRecordError for a record that
    cannot be read, such as one the app is still writing.
    """
    records = _get_records_directory()

    if records.is_dir():
        return {name for path in records.glob(_SESSION_RECORD_PATTERN) for name in _read_open_record_branches(path)}
    else:
        return set()


def read_session_title(record: dict[str, Any]) -> str:
    title = record.get(_TITLE_KEY)

    return title.strip() if isinstance(title, str) else ""


def is_under_another_session(record: dict[str, Any]) -> bool:
    return bool(record.get(_SPAWNED_FROM_KEY)) and record.get(_DETACHED_KEY) is not True


def read_parent_record(record: dict[str, Any]) -> dict[str, Any] | None:
    """The record of the session this one is still under, or None for a top-level session or a missing record."""
    spawned_from = record.get(_SPAWNED_FROM_KEY)
    parent_id = spawned_from.get(_SESSION_ID_KEY) if isinstance(spawned_from, dict) else None

    if isinstance(parent_id, str) and parent_id and is_under_another_session(record):
        return find_session_record(parent_id)
    else:
        return None


def _read_open_record_branches(path: Path) -> set[str]:
    try:
        record = json.loads(path.read_text(encoding=_ENCODING))
    except (OSError, ValueError, RecursionError) as error:
        raise SessionRecordError(f"could not read the app session record {path}: {error}") from error
    else:
        _check_record_object(path, record)
        return set() if is_archived(record) else _list_record_branches(record)


def _list_record_branches(record: dict[str, Any]) -> set[str]:
    branch = record.get(_BRANCH_KEY)
    written = record.get(_WRITTEN_BRANCHES_KEY)
    entries = written if isinstance(written, list) else []
    written_names = {entry.rpartition(_WRITTEN_BRANCH_SEPARATOR)[2] for entry in entries if isinstance(entry, str)}

    return ({branch} | written_names if isinstance(branch, str) else written_names) - {""}


def _get_host_session() -> str:
    return os.environ.get(HOST_SESSION_VARIABLE, "")


def _get_records_directory() -> Path:
    return Path.home() / _SESSION_RECORDS_PATH


def _get_config_directory() -> Path:
    return Path(os.environ.get(_CONFIG_DIRECTORY_VARIABLE) or _DEFAULT_CONFIG_DIRECTORY).expanduser()


def _count_sessions_started_by(session_id: str, own_path: Path) -> int:
    """Every other transcript whose brief names this session counts, whatever its file time: choosing them by time
    counted none once the clock stepped back before a child was written (laptop, 2026-12-06)."""
    head = _read_transcript_head(own_path)
    mark = _find_head_mark(head)

    if head is not None and (mark is None or mark.is_top_level):
        resolved_path = own_path.resolve()
        paths = [path for path in _get_config_directory().resolve().glob(_TRANSCRIPT_PATTERN) if path != resolved_path]
        wanted = session_id.casefold()

        return sum(1 for starter in _read_brief_starters(paths).values() if starter.casefold() == wanted)
    else:
        return 0


def _read_brief_starters(paths: list[Path]) -> dict[str, str]:
    """Each readable transcript's starter, "" for none, taken from the record beside the transcripts where the file's
    identity is unchanged, so a hook that runs on many calls reads again only the transcripts written since."""
    record_path = _get_config_directory() / _STARTERS_RECORD
    kept = _load_starters(record_path)
    fresh: dict[str, _StarterEntry] = {}

    for path in paths:
        entry = _read_starter_entry(path, kept.get(str(path)))

        if entry is not None:
            fresh[str(path)] = entry
    if fresh != kept:
        _save_starters(record_path, fresh)
    return {name: entry.starter for name, entry in fresh.items()}


def _read_brief_starter(path: Path) -> str | None:
    """The session a transcript's brief names as its starter, "" when its first prompt has no such brief or lies
    beyond the head, and None when the transcript cannot be read."""
    head = _read_transcript_head(path)
    mark = _find_head_mark(head)

    if head is None:
        return None
    elif mark is not None and not mark.is_top_level:
        return mark.starter_id
    else:
        return ""


def _read_starter_entry(path: Path, kept: _StarterEntry | None) -> _StarterEntry | None:
    """The transcript's starter with its identity, the kept one while the file is unchanged; none for a file that
    cannot be read or holds no starter line."""
    identity = _read_identity(path)

    if identity is None:
        return None
    elif kept is not None and kept.identity == identity:
        return kept
    else:
        starter = _read_brief_starter(path)

        return _StarterEntry(identity=identity, starter=starter) if starter is not None else None


def _read_identity(path: Path) -> tuple[int, ...] | None:
    """The file's identity before its head is read, so a write after the reading shows as a changed identity."""
    try:
        status = path.stat()

        return tuple(getattr(status, field) for field in _IDENTITY_FIELDS)
    except OSError:
        return None


def _load_starters(path: Path) -> dict[str, _StarterEntry]:
    """The kept starters, or none when the record is missing or not in this version's shape, which reads all again."""
    try:
        value = json.loads(path.read_text(encoding=_ENCODING))
    except (OSError, ValueError):
        return {}
    else:
        is_valid = isinstance(value, dict) and all(_is_starter_entry(entry) for entry in value.values())
        entries = value.items() if is_valid else []

        return {name: _StarterEntry(identity=tuple(entry[:-1]), starter=entry[-1]) for name, entry in entries}


def _is_starter_entry(entry: Any) -> bool:
    return (
        isinstance(entry, list)
        and len(entry) == _STARTER_ENTRY_LENGTH
        and all(type(part) is int for part in entry[:-1])
        and isinstance(entry[-1], str)
    )


def _save_starters(path: Path, starters: dict[str, _StarterEntry]) -> None:
    """Replaces the record whole, so a reader never sees half of it; another hook's write meanwhile may be lost, which
    only means reading those transcripts again."""
    temporary = path.with_name(f"{path.name}.{os.getpid()}{_TEMPORARY_SUFFIX}")
    entries = {name: [*entry.identity, entry.starter] for name, entry in starters.items()}

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _remove_ended_temporaries(path)
        temporary.write_text(json.dumps(entries), encoding=_ENCODING)
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)


def _remove_ended_temporaries(path: Path) -> None:
    """A hook stopped at its time limit leaves its temporary record behind; one whose process has ended is removed."""
    for temporary in path.parent.glob(f"{path.name}.*{_TEMPORARY_SUFFIX}"):
        pid = temporary.name.removeprefix(f"{path.name}.").removesuffix(_TEMPORARY_SUFFIX)

        if pid.isascii() and pid.isdecimal() and not is_process_running(int(pid)):
            temporary.unlink(missing_ok=True)


def _read_words_place(transcript_path: str | None, now: float, recent_seconds: int) -> DialogPlace:
    try:
        is_recent = _find_user_words_recency(transcript_path, now, recent_seconds) if transcript_path else None
    except OSError:
        is_recent = None
    if is_recent is None:
        return DialogPlace.UNREADABLE
    elif is_recent:
        return DialogPlace.SEEN
    else:
        return DialogPlace.UNSEEN


def _find_user_words_recency(transcript_path: str, now: float, recent_seconds: int) -> bool | None:
    """Whether the latest of the user's words, told apart as `_holds_user_words` tells them, came within
    `recent_seconds` of now, either side, so a clock that stepped back keeps a dialog no longer than the window. The
    transcript is read backwards and the reading stops at the user's words, at an entry whose own time is older than
    the window (the time inside a file snapshot or a tool's result is not the entry's), or at the transcript's start;
    None when 32 MiB hold neither. A line too long to parse cheaply is read only when it may hold the user's words.
    Raises OSError when it cannot be read."""
    for line in _read_lines_backwards(transcript_path):
        found = _settle_words_recency(line, now, recent_seconds) if line is not None else None

        if line is None or found is not None:
            return found
    return False


def _settle_words_recency(line: bytes, now: float, recent_seconds: int) -> bool | None:
    """True or False once the line holds the user's words or an entry older than the window, None when it does not."""
    is_parsed = len(line) <= _TIMED_LINE_BYTES or any(mark in line for mark in _USER_WORDS_MARKS)
    entry = _read_json_line(line) if is_parsed else None
    sent_at = _read_entry_time(entry) if isinstance(entry, dict) else None

    if sent_at is not None and sent_at < now - recent_seconds:
        return False
    elif entry is not None and _holds_user_words(entry):
        return _is_recent(sent_at, now, recent_seconds)
    else:
        return None


def _read_lines_backwards(transcript_path: str) -> Iterator[bytes | None]:
    """The transcript's lines, the last first, read a megabyte at a time and carrying a line cut at a chunk's start
    into the next; after 32 MiB without reaching the start it gives None once and stops, so a reader can tell a cut
    reading from a whole one. Raises OSError when the transcript cannot be read."""
    with Path(transcript_path).open("rb") as stream:
        position = stream.seek(0, os.SEEK_END)
        end = position
        carried = b""

        while position > 0 and end - position < _TRANSCRIPT_TAIL_BYTES:
            size = min(_TRANSCRIPT_CHUNK_BYTES, position)

            position -= size
            stream.seek(position)
            lines = (stream.read(size) + carried).split(_LINE_BREAK_BYTES)
            carried = lines.pop(0) if position > 0 else b""
            yield from reversed(lines)
        if position > 0:
            yield None


def _is_recent(sent_at: float | None, now: float, recent_seconds: int) -> bool:
    return sent_at is not None and abs(now - sent_at) <= recent_seconds


def _read_entry_time(entry: dict[str, Any]) -> float | None:
    stamp = entry.get(_TIMESTAMP_KEY)

    return _parse_time(stamp) if isinstance(stamp, str) else None


def _read_transcript_head(path: Path) -> bytes | None:
    try:
        with path.open("rb") as stream:
            return stream.read(_TRANSCRIPT_HEAD_BYTES)
    except OSError:
        return None


def _find_head_mark(head: bytes | None) -> BriefMark | None:
    """The mark on the first prompt within a transcript's head, None when the head is unreadable or has none."""
    prompt = _find_first_prompt(head) if head is not None else None

    return find_brief_mark(prompt) if prompt else None


def _find_first_prompt(head: bytes) -> str | None:
    """The text of the first user message that is not one Claude Code added itself."""
    entries = (_read_json_line(line) for line in head.splitlines())
    prompts = (entry for entry in entries if _is_prompt_entry(entry))
    prompt = next(prompts, None)

    return _read_message_text(prompt) if prompt is not None else None


def _parse_time(stamp: str) -> float | None:
    try:
        return datetime.datetime.fromisoformat(stamp.replace(_UTC_SUFFIX, _UTC_OFFSET)).timestamp()
    except ValueError:
        return None


def _is_prompt_entry(entry: Any) -> bool:
    return isinstance(entry, dict) and entry.get(_ENTRY_TYPE_KEY) == _USER_TYPE and entry.get(_META_KEY) is not True


def _list_result_parts(entry: dict[str, Any]) -> list[dict[str, Any]]:
    return [part for part in _list_content_parts(entry) if part.get(_ENTRY_TYPE_KEY) == _TOOL_RESULT_TYPE]


def _find_recorded_call(entry: Any, call_id: str) -> RecordedCall | None:
    uses = [part for part in _list_content_parts(entry) if _is_call_part(part, call_id)]
    cwd = entry.get(_CWD_KEY) if uses else None
    folder = cwd if isinstance(cwd, str) else None

    return RecordedCall(uses[0][_NAME_KEY], uses[0][_INPUT_KEY], folder) if uses else None


def _list_content_parts(entry: Any) -> list[dict[str, Any]]:
    message = entry.get(_MESSAGE_KEY) if isinstance(entry, dict) else None
    content = message.get(_CONTENT_KEY) if isinstance(message, dict) else None
    parts = content if isinstance(content, list) else []

    return [part for part in parts if isinstance(part, dict)]


def _read_outcomes(path: Path, call_ids: list[str]) -> dict[str, CallOutcome]:
    """The longest ids come first in the pattern, since a regular expression takes the first alternative that matches
    and an id that begins another would hide it (2026-12-11)."""
    longest_first = sorted(call_ids, key=len, reverse=True)
    pattern = re.compile(b"|".join(re.escape(call_id.encode(_ENCODING)) for call_id in longest_first))
    turned_down: set[str] = set()
    over: set[str] = set()
    recorded: dict[str, RecordedCall] = {}

    with path.open("rb") as stream:
        for line in stream:
            named = {match.decode(_ENCODING) for match in pattern.findall(line)}
            entry = _read_json_line(line) if named else None

            turned_down.update(call_id for call_id in named if _is_turned_down_result(entry, call_id))
            over.update(call_id for call_id in named if entry is None or _is_ending_result(entry, call_id))
            recorded.update(_find_new_calls(entry, named - recorded.keys()))
    return {
        call_id: CallOutcome(call_id in turned_down, recorded.get(call_id), call_id in over) for call_id in call_ids
    }


def _list_running_ids(transcript: str, call_ids: set[str]) -> list[str]:
    try:
        outcomes = read_call_outcomes(transcript, call_ids)
    except OSError:
        return []
    else:
        return [call_id for call_id, outcome in outcomes.items() if not outcome.may_be_over]


def _find_call_transcript(hook_input: dict[str, Any]) -> Path | None:
    """The transcript that records the hook's call, or None when it does not exist. The input's transcript path names
    the session's own, and a subagent, which the input names by its id, keeps its calls in a transcript of its own
    beside it (hooks reference, read 2026-12-27; a subagent's running call was in its own transcript and not in the
    session's, checked 2026-12-27). An agent id that is not text names no transcript; where an in-process teammate,
    which the reference also gives an agent id, keeps its calls is not checked, so it names none unless it keeps them
    there too. An id that is not a plain name names none either."""
    transcript_path = _read_text_field(hook_input, _HOOK_TRANSCRIPT_KEY)
    agent = hook_input.get(_HOOK_AGENT_KEY)
    session_id = _read_text_field(hook_input, _HOOK_SESSION_KEY)
    main_transcript = Path(transcript_path) if transcript_path else None

    if main_transcript is not None and isinstance(agent, str) and _is_name(agent) and _is_name(session_id):
        agent_name = f"{_AGENT_TRANSCRIPT_PREFIX}{agent}{_TRANSCRIPT_SUFFIX}"

        return _find_file(main_transcript.parent / session_id / _SUBAGENTS_FOLDER / agent_name)
    elif main_transcript is not None and agent is None:
        return _find_file(main_transcript)
    else:
        return None


def _is_name(text: str) -> bool:
    """Whether the text names one entry of a folder, so joining it to a folder stays inside that folder."""
    return bool(text) and text not in (".", "..") and Path(text).name == text


def _read_text_field(data: dict[str, Any], key: str) -> str:
    value = data.get(key)

    return value if isinstance(value, str) else ""


def _find_file(path: Path) -> Path | None:
    return path if path.is_file() else None


def _find_new_calls(entry: Any, call_ids: set[str]) -> dict[str, RecordedCall]:
    found = {call_id: _find_recorded_call(entry, call_id) for call_id in call_ids}

    return {call_id: call for call_id, call in found.items() if call is not None}


def _read_running_file(path: Path) -> dict[str, Any] | None:
    """A running-session file's fields, or None for one that is gone, or that cannot be read while no process of its
    name runs, as one a process left when it ended. One that cannot be read while that process runs raises OSError."""
    try:
        value = json.loads(path.read_text(encoding=_ENCODING))
    except FileNotFoundError:
        return None
    except (OSError, RecursionError, ValueError):
        value = None
    if isinstance(value, dict) and isinstance(value.get(_PID_KEY), int):
        return value
    elif _is_named_process_running(path):
        raise OSError(f"the running-session file {path} cannot be read while its process runs")
    else:
        return None


def _is_named_process_running(path: Path) -> bool:
    return path.stem.isdigit() and is_process_running(int(path.stem))


def _prove_running(row: dict[str, Any]) -> RunningSession | None:
    pid = row[_PID_KEY]
    status = row.get(_STATUS_KEY)
    domain = row.get(_PID_DOMAIN_KEY)

    if domain is not None and domain != _read_pid_domain():
        raise OSError(f"process {pid} recorded the conversation where process ids differ from this computer's")
    elif is_process_running(pid) and _is_recorded_start(pid, row.get(_PROCESS_START_KEY)):
        return RunningSession(pid, status if isinstance(status, str) else "", str(row.get(_SESSION_ID_KEY, "")))
    else:
        return None


@functools.cache
def _read_pid_domain() -> str:
    """The process-id space this process sees, built as Claude Code builds the pidDomain of its running-session files:
    on Linux the machine id and the pid namespace, each empty when it cannot be read (2.1.337 binary, read
    2026-12-07), and elsewhere the platform's name: every Mac file of 2.1.332 to 2.1.346 records "darwin", as Python
    names macOS too (read on the Mac on 2026-12-14, after "linux" here made every Mac close of a child's terminal and
    every reopen ask); other systems are not checked. A value built otherwise makes every file with one count as
    foreign, which asks rather than passes."""
    if is_linux():
        return _DOMAIN_SEPARATOR.join([_LINUX_DOMAIN, _read_machine_id(), _read_pid_namespace()])
    else:
        return sys.platform


def _read_machine_id() -> str:
    try:
        return _MACHINE_ID_PATH.read_text(encoding=_ENCODING).strip()
    except OSError:
        return ""


def _read_pid_namespace() -> str:
    try:
        return os.readlink(_PID_NAMESPACE_PATH)
    except OSError:
        return ""


def _is_recorded_start(pid: int, recorded: object) -> bool:
    """Whether the process started when the file records, in Claude Code's form: boot ticks on Linux, `ps`'s start
    time in UTC on macOS. A start that is missing or cannot be read counts as the same, since taking a running session
    for an ended one would run its conversation twice."""
    actual = _read_process_start(pid) if isinstance(recorded, str) else None

    return actual is None or " ".join(str(recorded).split()) == actual


def _read_process_start(pid: int) -> str | None:
    if is_linux():
        return _read_boot_ticks(pid)
    else:
        return _read_ps_start(pid)


def _read_boot_ticks(pid: int) -> str | None:
    try:
        stat = Path(_PROC_STAT_PATH.format(pid=pid)).read_text(encoding=_ENCODING)
    except OSError:
        return None
    else:
        fields = stat.rpartition(_PROC_STAT_END)[2].split()

        return fields[_PROC_STAT_START_FIELD] if len(fields) > _PROC_STAT_START_FIELD else None


def _read_ps_start(pid: int) -> str | None:
    command = [_PS_PROGRAM, "-o", "lstart=", "-p", str(pid)]

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            env={**os.environ, **_PS_ENVIRONMENT},
            timeout=_PS_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    else:
        start = " ".join(result.stdout.split())

        return start if result.returncode == 0 and start else None


def _is_call_part(part: dict[str, Any], call_id: str) -> bool:
    is_call = part.get(_ENTRY_TYPE_KEY) == _TOOL_USE_TYPE and part.get(_ID_KEY) == call_id

    return is_call and isinstance(part.get(_NAME_KEY), str) and isinstance(part.get(_INPUT_KEY), dict)


def _has_result(entry: Any, call_id: str) -> bool:
    return any(part.get(_TOOL_USE_ID_KEY) == call_id for part in _list_result_parts(entry))


def _is_ending_result(entry: Any, call_id: str) -> bool:
    return _has_result(entry, call_id) and not _is_background_start(entry)


def _is_background_start(entry: Any) -> bool:
    """The one result Claude Code writes as it moves a shell command to the background, while the command keeps
    running: a single result part, no error, no refusal, not interrupted, with the shell's output fields and the task
    it names (all 152 such results of 2026-12-23 to 12-27, Claude Code 2.1.350 and 2.1.351). Any other result, such as
    a refusal or another tool's, ends the call, so a shape this misreads only asks the user again."""
    tool_result = entry.get(_TOOL_USE_RESULT_KEY) if isinstance(entry, dict) else None
    fields = tool_result if isinstance(tool_result, dict) else {}
    task = fields.get(_BACKGROUND_TASK_KEY)
    parts = _list_result_parts(entry)

    return (
        isinstance(task, str)
        and bool(task)
        and isinstance(fields.get(_STDOUT_KEY), str)
        and isinstance(fields.get(_STDERR_KEY), str)
        and fields.get(_INTERRUPTED_KEY) is False
        and len(parts) == 1
        and parts[0].get(_IS_ERROR_KEY) is not True
        and not _is_rejection(entry)
    )


def _is_turned_down_result(entry: Any, call_id: str) -> bool:
    """A refusal Claude Code marks as coming after the call ran, as it marks the result of a script whose earlier calls
    may have run (binary read 2026-12-07), is not a call that never ran."""
    is_rejected = _is_rejection(entry) and not entry.get(_DENIAL_AFTER_RUN_KEY)

    return is_rejected and _has_result(entry, call_id)


def _is_rejection(entry: Any) -> bool:
    decision = entry.get(_PERMISSION_DECISION_KEY) if isinstance(entry, dict) else None

    return isinstance(decision, dict) and decision.get(_DECISION_KEY) == _REJECT_DECISION


def _read_message_text(entry: dict[str, Any]) -> str:
    message = entry.get(_MESSAGE_KEY)

    return "\n".join(list_content_texts(message.get(_CONTENT_KEY) if isinstance(message, dict) else None))


def _read_json_line(line: bytes) -> Any:
    try:
        return json.loads(line)
    except (ValueError, RecursionError):
        return None


def _read_session_record(host_session: str, records: Path) -> dict[str, Any] | None:
    if host_session and records.is_dir():
        own_records = list(records.glob(f"*/*/{glob.escape(host_session)}{_SESSION_RECORD_SUFFIX}"))
        record = _read_json(own_records[0]) if own_records else None

        return record if isinstance(record, dict) else None
    else:
        return None


def _is_started_by(path: Path, host_session: str) -> bool:
    """Search the bytes first, so only the few records that name this session are parsed."""
    try:
        if host_session.encode(_ENCODING) in path.read_bytes():
            record = _read_json(path)
            spawned_from = record.get(_SPAWNED_FROM_KEY) if isinstance(record, dict) else None

            return isinstance(spawned_from, dict) and spawned_from.get(_SESSION_ID_KEY) == host_session
        else:
            return False
    except OSError:
        return False


def _is_cli_session_record(path: Path, cli_session_id: str) -> bool:
    """Search the bytes first, so only the few records that name the id are parsed."""
    try:
        if cli_session_id.encode(_ENCODING) in path.read_bytes():
            record = _read_json(path)

            return isinstance(record, dict) and record.get(_CLI_SESSION_ID_KEY) == cli_session_id
        else:
            return False
    except OSError:
        return False


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding=_ENCODING))
    except (OSError, ValueError, RecursionError):
        return None


def _check_record_object(path: Path, record: Any) -> None:
    if not isinstance(record, dict):
        raise SessionRecordError(f"the app session record {path} is not an object")
