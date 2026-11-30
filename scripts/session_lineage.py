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
import json
import os
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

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
_TRANSCRIPT_HEAD_BYTES = 1 << 18
_CONFIG_DIRECTORY_VARIABLE = "CLAUDE_CONFIG_DIR"
_DEFAULT_CONFIG_DIRECTORY = "~/.claude"
_TRANSCRIPT_PATTERN = "projects/*/*.jsonl"
_ENTRY_TYPE_KEY = "type"
_USER_TYPE = "user"
_META_KEY = "isMeta"
_MESSAGE_KEY = "message"
_CONTENT_KEY = "content"
_TEXT_KEY = "text"
_TIMESTAMP_KEY = "timestamp"
_UTC_SUFFIX = "Z"
_UTC_OFFSET = "+00:00"


@dataclass(frozen=True)
class BriefMark:
    """The first line of a brief: which session started this one, and whether it was started to lead on its own."""

    starter_id: str
    is_top_level: bool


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
    prompt = _find_first_prompt(head) if head is not None else None

    return find_brief_mark(prompt) if prompt else None


def count_brief_started_sessions(session_id: str | None, transcript_path: str | None) -> int:
    """How many sessions a brief marks as started by this one, or 0 when another session started this one.

    Only transcripts written to since this session began can hold such a brief, so the others are not opened.
    """
    if session_id and transcript_path:
        return _count_sessions_started_by(session_id, Path(transcript_path))
    else:
        return 0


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
    """The app's record of a session named by its app id (`local_…`) or its Claude Code id, or None when there is none.

    A terminal session has no app record, so it reads as None too.
    """
    records = _get_records_directory()

    if session_id.startswith(APP_SESSION_PREFIX):
        return _read_session_record(session_id, records)
    elif session_id and records.is_dir():
        matching = (path for path in records.glob(_SESSION_RECORD_PATTERN) if _is_cli_session_record(path, session_id))
        found = next(matching, None)
        record = _read_json(found) if found is not None else None

        return record if isinstance(record, dict) else None
    else:
        return None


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
    head = _read_transcript_head(own_path)
    prompt = _find_first_prompt(head) if head is not None else None
    mark = find_brief_mark(prompt) if prompt else None
    started_at = _find_first_time(head) if head is not None else None

    if started_at is not None and (mark is None or mark.is_top_level):
        resolved_path = own_path.resolve()
        line = make_starter_line(session_id).encode(_ENCODING)
        paths = _get_config_directory().resolve().glob(_TRANSCRIPT_PATTERN)

        return sum(1 for path in paths if _is_brief_started_by(path, resolved_path, line, session_id, started_at))
    else:
        return 0


def _is_brief_started_by(path: Path, own_path: Path, line: bytes, session_id: str, started_at: float) -> bool:
    """Search the bytes first, so only the few transcripts that name this session are parsed."""
    try:
        if path != own_path and path.stat().st_mtime >= started_at:
            head = _read_transcript_head(path)
            prompt = _find_first_prompt(head) if head is not None and line in head else None
            mark = find_brief_mark(prompt) if prompt else None

            return mark is not None and not mark.is_top_level and mark.starter_id == session_id
        else:
            return False
    except OSError:
        return False


def _read_transcript_head(path: Path) -> bytes | None:
    try:
        with path.open("rb") as stream:
            return stream.read(_TRANSCRIPT_HEAD_BYTES)
    except OSError:
        return None


def _find_first_prompt(head: bytes) -> str | None:
    """The text of the first user message that is not one Claude Code added itself."""
    entries = (_read_json_line(line) for line in head.splitlines())
    prompts = (entry for entry in entries if _is_prompt_entry(entry))
    prompt = next(prompts, None)

    return _read_message_text(prompt) if prompt is not None else None


def _find_first_time(head: bytes) -> float | None:
    """When the transcript's first timed entry was written, in seconds since the epoch."""
    entries = (_read_json_line(line) for line in head.splitlines())
    stamps = (entry.get(_TIMESTAMP_KEY) for entry in entries if isinstance(entry, dict))
    stamp = next((value for value in stamps if isinstance(value, str)), None)

    return _parse_time(stamp) if stamp is not None else None


def _parse_time(stamp: str) -> float | None:
    try:
        return datetime.datetime.fromisoformat(stamp.replace(_UTC_SUFFIX, _UTC_OFFSET)).timestamp()
    except ValueError:
        return None


def _is_prompt_entry(entry: Any) -> bool:
    return isinstance(entry, dict) and entry.get(_ENTRY_TYPE_KEY) == _USER_TYPE and entry.get(_META_KEY) is not True


def _read_message_text(entry: dict[str, Any]) -> str:
    message = entry.get(_MESSAGE_KEY)
    content = message.get(_CONTENT_KEY) if isinstance(message, dict) else None

    if isinstance(content, str):
        return content
    elif isinstance(content, list):
        texts = [part[_TEXT_KEY] for part in content if isinstance(part, dict) and isinstance(part.get(_TEXT_KEY), str)]

        return "\n".join(texts)
    else:
        return ""


def _read_json_line(line: bytes) -> Any:
    try:
        return json.loads(line)
    except (ValueError, RecursionError):
        return None


def _read_session_record(host_session: str, records: Path) -> dict[str, Any] | None:
    if host_session and records.is_dir():
        own_records = list(records.glob(f"*/*/{host_session}{_SESSION_RECORD_SUFFIX}"))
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
