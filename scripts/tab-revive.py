#!/usr/bin/env python3
"""Reopen the Claude Code conversations that ran in Orca terminal tabs before this Linux computer restarted.

The laptop restarts most nights without a clean shutdown, and Orca reopens at most the tab the Mac window shows (none on
2026-12-10), so 20 tabs stayed closed for three days (2026-12-08 to 12-11). The Mac starts this computer's Orca server
over ssh, so nothing here can reopen a tab before it answers. A timer runs "record" every two minutes and writes the
open Claude tabs (workspace, folder, conversation, permission mode, model and effort arguments, tab title) for this boot;
at boot, "revive" waits until the Orca server answers, then reopens each conversation of the last boot that no Claude
process runs yet, one at a time, with "orca terminal create" and "claude --resume". It writes a table of each tab's old
and new handle beside the shared bulletin and a one-line bulletin entry pointing to it, since a reopened tab cannot
reply on its old message threads and the laptop cannot start one to a Mac tab. Tabs the revive has not settled stay in
this boot's record, so a second restart during the revive loses none (two boots two minutes apart on 2026-12-10).

"reopen" reopens one tab now with the options it ran with, since a reopen written by hand left out the bypass option
(2026-12-11). The record also keeps every conversation a tab ran in a list that outlives the tab, and a conversation no
record has, as on the Mac, opens only with every option given.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timedelta, timezone
from enum import Enum
from functools import partial
from pathlib import Path
from typing import Any, TypeVar

_HOME = Path.home()
_DEFAULT_STATE_DIRECTORY = _HOME / ".local/state/tab-revive"
_DEFAULT_BULLETIN_FILE = _HOME / "Library/Application Support/Claude/side-session-notes/bulletin.md"
_STATE_DIRECTORY = Path(os.environ.get("TAB_REVIVE_STATE_DIR", _DEFAULT_STATE_DIRECTORY))
_PROC_ROOT = Path(os.environ.get("TAB_REVIVE_PROC", "/proc"))
_CLAUDE_SESSIONS_DIRECTORY = Path(os.environ.get("TAB_REVIVE_CLAUDE_SESSIONS", _HOME / ".claude/sessions"))
_CLAUDE_PROJECTS_DIRECTORY = Path(os.environ.get("TAB_REVIVE_CLAUDE_PROJECTS", _HOME / ".claude/projects"))
_ORCA_COMMAND = os.environ.get("TAB_REVIVE_ORCA", str(_HOME / ".orca/cli/bin/orca"))
_BULLETIN_FILE = Path(os.environ.get("TAB_REVIVE_BULLETIN", _DEFAULT_BULLETIN_FILE))
_DEFAULT_USAGE_LIMITS_FILE = _HOME / "Library/Caches/usage-panel/claude-limits.json"
_USAGE_LIMITS_FILE = Path(os.environ.get("TAB_REVIVE_USAGE_LIMITS", _DEFAULT_USAGE_LIMITS_FILE))
_SYSTEMD_USER_DIRECTORY = Path(os.environ.get("TAB_REVIVE_SYSTEMD_DIR", _HOME / ".config/systemd/user"))
_SYSTEMCTL_COMMAND = os.environ.get("TAB_REVIVE_SYSTEMCTL", "systemctl")
_REPORT_DIRECTORY_NAME = "tab-revive"
_ENCODING = "utf-8"
_NULL_SEPARATOR = "\0"
_ASSIGNMENT_MARK = "="
_SESSION_ID_KEY = "sessionId"
_RESULTS_KEY = "results"
_TABS_KEY = "tabs"
_BOOT_ID_KEY = "boot_id"
_SEQUENCE_KEY = "sequence"
_WRITTEN_AT_KEY = "written_at"
_TERMINAL_COMMAND = "terminal"
_TERMINAL_OPTION = "--terminal"
_LIST_COMMAND = "list"
_WAIT_COMMAND = "wait"
_CLOSE_COMMAND = "close"
_TERMINALS_KEY = "terminals"
_TRUNCATED_KEY = "truncated"
_TOTAL_COUNT_KEY = "totalCount"
_MILLISECONDS_PER_SECOND = 1000
_COMMAND_SEPARATORS = frozenset({";", "&&", "||", "|", "&", "(", ")"})
_VARIABLE_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_REVIVE_HOLDER = "revive"
_HANDLES_SHOWN_LIMIT = 2
_REOPEN_HOLDER = "reopen"
_BULLETIN_HEADLINE = "노트북 재시작({boot_time}) 뒤 탭 되살리기"
_DETAIL_REFERENCE = "자세히: python3 ~/.claude/scripts/tab-revive.py status"
_COMMAND_LINE_FILE = "cmdline"
_STAT_FILE = "stat"
_NAME_FILE = "comm"
_ENVIRONMENT_FILE = "environ"
_BOOT_ID_FILE = "sys/kernel/random/boot_id"
_UPTIME_FILE = "uptime"
_SNAPSHOT_PREFIX = "snapshot-"
_REVIVE_PREFIX = "revive-"
_JSON_SUFFIX = ".json"
_TRANSCRIPT_SUFFIX = ".jsonl"
_REPORT_SUFFIX = ".md"
_SKIP_NEXT_FILE = "skip-next"
_LOCK_FILE = "revive.lock"
_CATALOG_FILE = "conversations.json"
_CATALOG_LOCK_FILE = "conversations.lock"
_CATALOG_KEY = "conversations"
_UPDATED_AT_KEY = "updated_at"
# This repository's settings keep conversations 90 days (cleanupPeriodDays), after which they cannot be reopened anyway.
_CATALOG_KEPT_SECONDS = 90 * 24 * 60 * 60
# An open tab's entry is renewed once a day, so a tab open for weeks is kept from when it closes at the cost of one write.
_CATALOG_RENEW_SECONDS = 24 * 60 * 60
_CATALOG_ERRORS = (OSError, ValueError, KeyError, TypeError)
_FORMAT_VERSION = 3
_KEPT_BOOTS = 10
_CLAUDE_PROCESS_NAME = "claude"
_ORCA_SERVER_PATTERN = re.compile(r"/orcad[^/\0]*\.js")
_ORCA_SHELL_MARK = "/.orca/shell-wrappers/"
_WORKTREE_SEPARATOR = "::"
_TERMINAL_HANDLE_VARIABLE = "ORCA_TERMINAL_HANDLE"
_WORKTREE_VARIABLE = "ORCA_WORKTREE_ID"
_BYPASS_OPTION = "--dangerously-skip-permissions"
_PERMISSION_MODE_OPTION = "--permission-mode"
_BYPASS_MODE = "bypassPermissions"
_MODEL_OPTION = "--model"
_EFFORT_OPTION = "--effort"
_CWD_OPTION = "--cwd"
_WORKTREE_OPTION = "--worktree"
_BYPASS_CHOICE_OPTION = "--bypass"
_NO_BYPASS_OPTION = "--no-bypass"
_RESUME_OPTION = "--resume"
_OPTIONS_END = "--"
_JSON_OPTION = "--json"
_USER_OPTION = "--user"
_TAB_ID_KEY = "tabId"
_HANDLE_KEY = "handle"
_PROCESS_ID_KEY = "pid"
_PROCESS_START_KEY = "procStart"
_INTERACTIVE_KIND = "interactive"
_COMMAND_LINE_ENTRYPOINT = "cli"
_BACKGROUND_TAB_PREFIX = "pty:"
_MASTER_WORD = "마스터"
_SHORT_TIME_FORMAT = "%m-%d %H:%M"
_REPORT_NAME_TIME_FORMAT = "%Y%m%d-%H%M"
_BOOT_ID_SHOWN_LENGTH = 8
_ERROR_TEXT_LIMIT = 120
_ORCA_TIMEOUT_SECONDS = 60
_IDLE_WAIT_LIMIT_SECONDS = 120
_IDLE_WAIT_EXTRA_SECONDS = 15
_CLOSE_WAIT_LIMIT_SECONDS = 30
_TRANSCRIPT_TAIL_BYTES = 64 * 1024
_TITLE_SHOWN_LIMIT = 40
_START_TIME_FIELD = 19
_REPAIRING_FILE = "repairing.json"
_DUPLICATES_FILE = "duplicates.json"
_LOCKS_FILE = "locks"
_FILE_LOCK_KIND = "FLOCK"
_REVIVE_TAG = "<tab-revive>"
_REVIVE_MARK_VARIABLE = "TAB_REVIVE_STARTED"
_REVIVE_MARK_VALUE = "1"
_LIMIT_REACHED_WORDS = "limit reached"
_INFORMATIONAL_SUBTYPE = "informational"
_LIMIT_CANCELLED_WORDS = "automatic continue cancelled"
_SYNTHETIC_MODEL = "<synthetic>"
_SYSTEM_ENTRY = "system"
_ASSISTANT_ENTRY = "assistant"
_FULL_PERCENT = 100
_STOPPED_TITLES_SHOWN_COUNT = 2
_LIMIT_READING_MAX_AGE_SECONDS = 7 * 24 * 60 * 60
_LIMIT_RESET_MAX_AHEAD_SECONDS = _LIMIT_READING_MAX_AGE_SECONDS
_MEASURED_AT_KEY = "at"
_LIMITS_KEY = "limits"
_PERCENT_USED_KEY = "percentUsed"
_RESETS_AT_KEY = "resetsAt"
_CLOCK_SKEW_LIMIT_SECONDS = 5 * 60
_FIRST_LIMIT_WAIT_SECONDS = 45
_LIMIT_CHECK_WAIT_SECONDS = 20
_LIMIT_POLL_SECONDS = 1
_STOPPED_AT_LIMIT_LABEL = "한도 메뉴에 멈춤"
_NOTICE_HELD_LABEL = "안내 미룸"
_AFTER_RESET = "한도가 풀린 뒤"
_MESSAGE_TO_DO = "각 마스터는 표에서 자기 탭의 새 손잡이를 찾아 메시지를 보낼 것(옛 스레드로는 답할 수 없음)"
_LIMIT_MESSAGE_TO_DO = "{after_reset}에 각 마스터가 새 손잡이로 메시지를 보낼 것(그 전엔 한도 메뉴가 뜸)"
_STOPPED_TO_DO = "멈춘 탭을 시작한 마스터는 풀린 뒤 메뉴에서 '기다림'을 골라도 될지 사용자께 한 번 여쭐 것(돈 내고 계속은 고르지 않음)"
_HELD_TO_DO = "안내 미룬 탭에는 풀린 뒤 메시지로 하던 일을 잇게 할 것"
_LIMIT_LINE = "{headline} 사용량 한도: {summary} · 할 일: {to_do}"
_TAB_SWITCH = "--tab"
_IDLE_STATE = "tui-idle"
_CLOSED_AT_KEY = "closed_at"
_CLOSED_BY_KEY = "closed_by"
_REPAIR_BOOT_KEY = "boot_id"
_REPAIR_TAB_KEY = "tab"
_ORCA_PROGRAM_NAMES = ("orca", "orca-ide", "orca-dev")
_SELF_HANDLE_WORDS = ("$ORCA_TERMINAL_HANDLE", "${ORCA_TERMINAL_HANDLE}")
_SHELL_TOOL_NAMES = ("Bash", "REPL")
_REPAIR_NOT_DONE = (
    "{missing} 옵션이 빠진 채 열려 있으나 {reason}: tab-revive.py reopen {session_id} {options} 로 다시 시도"
)
_REPAIRING_UNWRITABLE = "고칠 탭 목록을 쓰지 못함"
_NOT_SINGLE_PROCESS = "같은 대화를 도는 Claude가 하나가 아니라 닫지 않음"
_TAB_LIST_UNREADABLE = "Orca 탭 목록을 다 읽지 못해 닫지 않음"
_TAB_BUSY = "작업 중이거나 확인 창을 기다려 닫지 않음"
_CLOSE_FAILED = "Orca가 탭을 닫지 못함"
_STILL_RUNNING = f"닫은 뒤에도 대화가 {_CLOSE_WAIT_LIMIT_SECONDS}초 넘게 돎"
_RESURRECTION_NOTICE = "되살아난 탭: ‹{title}› 탭은 {closed_at}에 {closed_by} 뒤 Orca 옛 탭에서 다시 열림({handle}) · 할 일: 그 탭을 시작한 마스터는 일이 끝났으면 닫을 것(대화는 남음)"
_DUPLICATE_NOTICE = "같은 대화 두 탭: ‹{title}› 대화를 {handles}가 함께 열고 있음(Orca 옛 탭을 눌러 깨운 듯) · 할 일: 그 탭을 시작한 마스터는 나중 탭을 닫을 것(대화 기록이 겹쳐 쓰임)"
_CREATE_TIMEOUT_SECONDS = 180
_RUNTIME_POLL_SECONDS = 20
_RUNTIME_WAIT_LIMIT_SECONDS = 24 * 60 * 60
_SETTLE_SECONDS = 60
_LAUNCH_GAP_SECONDS = 20
_LOAD_WAIT_LIMIT_SECONDS = 90
_LOAD_POLL_SECONDS = 5
_CONVERSATION_POLL_SECONDS = 3
_CONVERSATION_WAIT_LIMIT_SECONDS = 120
_CONVERSATION_NOT_STARTED = "터미널은 열렸지만 대화가 2분 안에 시작되지 않음"
_TERMINAL_NOT_OPENED = "Orca가 터미널을 열지 못함"
_RUNNING_OUTSIDE_TABS = "Orca 탭 밖의 Claude가 이미 이 대화를 열고 있음"
_RUNNING_ELSEWHERE = "다른 Claude가 이미 이 대화를 열고 있음"
_REOPEN_NOT_FOUND = "기록에 없는 대화입니다. 옵션을 모르니 --cwd, --bypass 또는 --no-bypass, --model, --effort를 모두 적어 다시 실행하세요. 빠진 것: {missing}"
_REOPEN_NO_TRANSCRIPT = "이 컴퓨터에 대화 기록이 없어 다시 열 수 없습니다: {session_id}"
_REOPEN_AMBIGUOUS = "이 손잡이는 여러 대화에 쓰였습니다. 대화 번호로 다시 실행하세요:"
_REOPEN_RUNNING = "이미 열려 있습니다: {where}"
_REOPEN_BUSY = "부팅 뒤 탭 되살리기나 다른 다시 열기가 도는 중입니다. 끝난 뒤 다시 실행하세요."
_REOPEN_FAILED = "다시 열지 못했습니다: {detail}"
_UNKNOWN_HANDLE = "알 수 없는 손잡이"
_REOPEN_NOT_OPENED_EXIT = 1
_REOPEN_RUNNING_EXIT = 2
_REOPEN_BUSY_EXIT = 3
_RECORD_UNIT = "tab-revive-record"
_REVIVE_UNIT = "tab-revive"
_INSTALLED_SCRIPT = "%h/.claude/scripts/tab-revive.py"
# The tag marks the text as the machine's, so the question log never takes it for the user's answer to a question.
_NOTICE = "<tab-revive>노트북이 {boot_time}에 다시 켜져, 이 탭을 같은 대화로 저절로 다시 열었습니다. 탭 손잡이가 {old_handle}에서 바뀌어 예전 메시지 스레드로는 답할 수 없습니다. 지금 할 일: 새 손잡이(ORCA_TERMINAL_HANDLE 값)와 하던 일의 상태를 기억 파일에 적고, 누구의 답도 기다리지 않는 이미 승인된 일만 이어 가세요. 합치기·설치·푸시와 다른 탭에 알려야 하는 일은, 시작한 마스터가 새 손잡이로 메시지를 보낼 때까지 미루고 그 메시지에 답장으로 알리세요.</tab-revive>"
_REOPEN_HELP = "reopen one Claude tab now with the options it ran with; waits up to two minutes for it to start"
_REOPEN_NOTICE = "<tab-revive>이 탭을 같은 대화로 다시 열었습니다(tab-revive.py reopen). 탭 손잡이가 {old_handle}에서 바뀌어 예전 메시지 스레드로는 답할 수 없습니다. 새 손잡이(ORCA_TERMINAL_HANDLE 값)를 기억 파일에 적고 하던 일을 이어 가세요.</tab-revive>"
_FIRST_MESSAGE_TO_DO = (
    "각 탭을 시작한 마스터는 새 손잡이로 메시지 한 통을 보내 답장 길을 다시 엽니다(옛 스레드로는 답할 수 없음)."
)
_OLD_TAB_TO_DO = "맥 Orca에 남은 옛 탭은 같은 대화를 한 번 더 여니 누르지 말고 닫습니다."
_FAILED_TAB_TO_DO = "실패한 탭은 먼저 탭 목록에서 그 대화가 돌고 있는지 보고, 없을 때만 대화 번호로 엽니다."
_FAILED_TAB_LIMIT_TO_DO = "실패한 탭은 {after_reset}에 탭 목록에서 그 대화가 돌고 있는지 보고, 없을 때만 대화 번호로 엽니다(그 전엔 여는 안내가 한도 메뉴에 멈춤)."
_UNIT_FILES = {
    f"{_RECORD_UNIT}.service": f"""[Unit]
Description=Record the Claude tabs open in Orca so a restart can reopen them (ai-config tab-revive.py)

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I {_INSTALLED_SCRIPT} record
TimeoutStartSec=2min
Nice=10
""",
    f"{_RECORD_UNIT}.timer": """[Unit]
Description=Record the Claude tabs open in Orca every two minutes (ai-config tab-revive.py)

[Timer]
OnBootSec=1min
# Counted from the end of the last run, whether it succeeded or failed, so a slow or failed run never stops the timer.
OnUnitInactiveSec=2min
AccuracySec=15s

[Install]
WantedBy=timers.target
""",
    f"{_REVIVE_UNIT}.service": f"""[Unit]
Description=Reopen the Claude tabs that ran in Orca before this computer restarted (ai-config tab-revive.py)

[Service]
# exec, not oneshot: the run waits for the Mac to start the Orca server, and default.target must not wait for it.
Type=exec
ExecStart=/usr/bin/python3 -I {_INSTALLED_SCRIPT} revive
Nice=5

[Install]
WantedBy=default.target
""",
}


# A str mix-in rather than StrEnum, which needs Python 3.11: the macOS system Python that installs this is 3.9.
class _Command(str, Enum):
    RECORD = "record"
    REVIVE = "revive"
    STATUS = "status"
    REOPEN = "reopen"
    INSTALL_UNITS = "install-units"
    UNINSTALL_UNITS = "uninstall-units"


class _Outcome(str, Enum):
    OPENED = "opened"
    ALREADY_RUNNING = "already-running"
    FAILED = "failed"
    SKIPPED = "skipped"
    RESTARTED = "restarted"


class _ClosedBy(str, Enum):
    SELF = "self"
    OTHER = "other"


_OUTCOME_LABELS = {
    _Outcome.OPENED: "다시 열림",
    _Outcome.RESTARTED: "옵션 되살려 다시 엶",
    _Outcome.ALREADY_RUNNING: "이미 열려 있었음",
    _Outcome.FAILED: "실패",
    _Outcome.SKIPPED: "건너뜀",
}
_OPENED_OUTCOMES = frozenset({_Outcome.OPENED, _Outcome.RESTARTED})
_CLOSED_BY_LABELS = {
    _ClosedBy.SELF: "스스로 닫음",
    _ClosedBy.OTHER: "다른 탭이나 사용자가 닫음",
}


# A field added later needs a default, so records written before it still read and their tabs reopen.
@dataclass(frozen=True)
class _Tab:
    session_id: str
    worktree_id: str
    worktree_path: str
    working_directory: str
    terminal_handle: str
    title: str
    bypass_permissions: bool
    model: str
    effort: str


_TAB_FIELDS = {tab_field.name for tab_field in fields(_Tab)}


@dataclass(frozen=True)
class _LiveTab:
    """A Claude process an Orca tab runs, with whether this tool started it and when, to tell duplicates apart."""

    tab: _Tab
    started_by_revive: bool
    start_time: int


@dataclass(frozen=True)
class _CatalogEntry:
    tab: _Tab
    updated_at: float
    closed_at: float | None = None
    closed_by: str = ""


@dataclass(frozen=True)
class _Snapshot:
    boot_id: str
    sequence: int
    written_at: float
    tabs: tuple[_Tab, ...]


@dataclass(frozen=True)
class _SnapshotFile:
    boot_id: str
    modified_at: float
    snapshot: _Snapshot | None


@dataclass(frozen=True)
class _TabResult:
    outcome: _Outcome
    at: float
    terminal_handle: str = ""
    tab_id: str = ""
    in_background: bool = False
    detail: str = ""
    late: bool = False
    repair_pending: bool = False
    notice_offset: int | None = None
    notice_held: bool = False
    stopped_at_limit: bool = False


@dataclass
class _ReviveRecord:
    boot_id: str
    source_boot_id: str
    started_at: float
    results: dict[str, _TabResult] = field(default_factory=dict)
    finished_at: float | None = None


@dataclass(frozen=True)
class _Timing:
    runtime_poll: float = _RUNTIME_POLL_SECONDS
    runtime_wait_limit: float = _RUNTIME_WAIT_LIMIT_SECONDS
    settle: float = _SETTLE_SECONDS
    launch_gap: float = _LAUNCH_GAP_SECONDS
    load_wait_limit: float = _LOAD_WAIT_LIMIT_SECONDS
    conversation_wait_limit: float = _CONVERSATION_WAIT_LIMIT_SECONDS
    idle_wait_limit: float = _IDLE_WAIT_LIMIT_SECONDS
    close_wait_limit: float = _CLOSE_WAIT_LIMIT_SECONDS
    first_limit_wait: float = _FIRST_LIMIT_WAIT_SECONDS
    limit_check_wait: float = _LIMIT_CHECK_WAIT_SECONDS


class _LimitState(str, Enum):
    WAITING = "waiting"
    ANSWERED = "answered"
    STOPPED = "stopped"


@dataclass(frozen=True)
class _LimitReading:
    """Only a reply in a Claude session on this computer refreshes it, so it can be days old while a limit stays used up."""

    measured_at: float
    is_used_up: bool
    resets_at: datetime | None


@dataclass
class _NoticeHold:
    """Whether tabs open without the wake notice, since a prompt sent while the usage limit is used up stops the tab on
    Claude Code's limit menu, which takes no messages until someone answers it."""

    hold_notice: bool
    resets_at: datetime | None
    has_waited: bool = False


@dataclass(frozen=True)
class _LimitNote:
    """What the table and the bulletin tell the masters once the usage limit stopped a tab or held its notice."""

    summary: str
    message_to_do: str
    menu_to_do: tuple[str, ...]
    report_to_do: tuple[str, ...]


_Value = TypeVar("_Value")


def main(arguments: Sequence[str]) -> int:
    options = _parse_arguments(arguments)

    if options.command == _Command.RECORD:
        return _record_tabs()
    elif options.command == _Command.REVIVE:
        return _run_revive_command(options)
    elif options.command == _Command.STATUS:
        return _show_status()
    elif options.command == _Command.REOPEN:
        return _reopen_with_lock(options)
    elif options.command == _Command.INSTALL_UNITS:
        return _install_units()
    else:
        return _uninstall_units()


def _run_revive_command(options: argparse.Namespace) -> int:
    if options.dry_run:
        return _show_planned_tabs(options.boot_id)
    else:
        return _revive_reporting_errors(_build_timing(options), options.boot_id)


def _read_boot_id() -> str:
    return (_PROC_ROOT / _BOOT_ID_FILE).read_text(encoding=_ENCODING).strip()


def _read_boot_time() -> datetime:
    uptime_seconds = float((_PROC_ROOT / _UPTIME_FILE).read_text(encoding=_ENCODING).split()[0])

    return datetime.fromtimestamp(time.time() - uptime_seconds)


def _read_process_text(process_directory: Path, name: str) -> str:
    return (process_directory / name).read_bytes().decode(_ENCODING, errors="replace")


def _read_stat_fields(process_directory: Path) -> list[str]:
    """The /proc stat fields after the process name, which may itself hold spaces and parentheses."""
    return _read_process_text(process_directory, _STAT_FILE).rsplit(")", 1)[1].split()


def _read_environment(process_directory: Path) -> dict[str, str]:
    text = _read_process_text(process_directory, _ENVIRONMENT_FILE)
    pairs = (item.split(_ASSIGNMENT_MARK, 1) for item in text.split(_NULL_SEPARATOR) if _ASSIGNMENT_MARK in item)

    return {name: value for name, value in pairs}


def _read_arguments(process_directory: Path) -> list[str]:
    return _read_process_text(process_directory, _COMMAND_LINE_FILE).split(_NULL_SEPARATOR)


def _list_options(arguments: Sequence[str]) -> list[str]:
    """The words Claude's option parser reads as options: none after the end-of-options mark."""
    return list(arguments[: arguments.index(_OPTIONS_END)]) if _OPTIONS_END in arguments else list(arguments)


def _read_option_value(arguments: Sequence[str], option: str) -> str:
    """The last value given, as the option parser keeps the last one."""
    options = _list_options(arguments)
    value = ""

    for index, argument in enumerate(options):
        if argument == option and index + 1 < len(options):
            value = options[index + 1]
        elif argument.startswith(f"{option}{_ASSIGNMENT_MARK}"):
            value = argument.split(_ASSIGNMENT_MARK, 1)[1]
    return value


def _list_process_directories() -> list[Path]:
    """Empty on macOS, which has no /proc; there the Claude session files alone show which conversations run."""
    paths = _PROC_ROOT.iterdir() if _PROC_ROOT.is_dir() else iter(())

    return sorted((path for path in paths if path.name.isdigit()), key=lambda path: int(path.name))


def _to_mapping(value: object) -> dict[str, Any]:
    """A JSON object, or an empty one where Orca or Claude wrote null or a list instead."""
    return value if isinstance(value, dict) else {}


def _has_transcript(session_id: str) -> bool:
    """A conversation Claude has written to; an empty one Orca opened on its own has none and is not worth reopening."""
    return any(_CLAUDE_PROJECTS_DIRECTORY.glob(f"*/{session_id}{_TRANSCRIPT_SUFFIX}"))


def _read_claude_session(process_directory: Path) -> dict[str, Any] | None:
    session_file = _CLAUDE_SESSIONS_DIRECTORY / f"{process_directory.name}{_JSON_SUFFIX}"
    session = _to_mapping(json.loads(session_file.read_text(encoding=_ENCODING)))
    is_same_process = _is_same_process(process_directory, session)
    is_typed_session = (
        session.get("kind") == _INTERACTIVE_KIND and session.get("entrypoint") == _COMMAND_LINE_ENTRYPOINT
    )

    if is_same_process and is_typed_session and session.get(_SESSION_ID_KEY):
        return session
    else:
        return None


def _read_tab(process_directory: Path) -> _Tab | None:
    """The Claude conversation an Orca tab runs in this process, or None for any other process or one that ended."""
    try:
        return _build_tab(process_directory)
    except (OSError, ValueError, IndexError):
        return None


def _build_tab(process_directory: Path) -> _Tab | None:
    is_claude = _read_process_text(process_directory, _NAME_FILE).strip() == _CLAUDE_PROCESS_NAME
    environment = _read_environment(process_directory) if is_claude else {}
    is_tab = _TERMINAL_HANDLE_VARIABLE in environment and _is_orca_tab_process(process_directory)
    session = _read_claude_session(process_directory) if is_tab else None
    arguments = _read_arguments(process_directory) if session else []
    worktree_id = environment.get(_WORKTREE_VARIABLE, "")
    worktree_path = worktree_id.split(_WORKTREE_SEPARATOR, 1)[1] if _WORKTREE_SEPARATOR in worktree_id else ""
    working_directory = str(session.get("cwd") or "") if session else ""

    if session is not None and (worktree_path or working_directory):
        return _Tab(
            session_id=str(session[_SESSION_ID_KEY]),
            worktree_id=worktree_id,
            worktree_path=worktree_path or working_directory,
            working_directory=working_directory or worktree_path,
            terminal_handle=environment[_TERMINAL_HANDLE_VARIABLE],
            title=str(session.get("name") or ""),
            bypass_permissions=_is_bypass(arguments),
            model=_read_option_value(arguments, _MODEL_OPTION),
            effort=_read_option_value(arguments, _EFFORT_OPTION),
        )
    else:
        return None


def _read_live_tab(process_directory: Path) -> _LiveTab | None:
    tab = _read_tab(process_directory)

    try:
        return _build_live_tab(process_directory, tab) if tab is not None else None
    except (OSError, ValueError, IndexError):
        return None


def _build_live_tab(process_directory: Path, tab: _Tab) -> _LiveTab:
    """A tab opened without the notice has no tag to show the revive started it, so it is marked in its environment."""
    arguments = _read_arguments(process_directory)
    start_time = int(_read_stat_fields(process_directory)[_START_TIME_FIELD])
    is_marked = _read_environment(process_directory).get(_REVIVE_MARK_VARIABLE) == _REVIVE_MARK_VALUE

    return _LiveTab(tab, is_marked or any(_REVIVE_TAG in argument for argument in arguments), start_time)


def _list_all_live_tabs() -> dict[str, list[_LiveTab]]:
    """Every tab of each conversation, since a dead Orca pane woken by a click runs it a second time."""
    tabs: dict[str, list[_LiveTab]] = {}

    for process_directory in _list_process_directories():
        live = _read_live_tab(process_directory)

        if live is not None:
            tabs.setdefault(live.tab.session_id, []).append(live)
    return tabs


def _choose_live_tab(lives: Sequence[_LiveTab]) -> _LiveTab:
    """The tab this tool opened, else the newest, which a revive or reopen of a duplicate would have started."""
    return max(lives, key=lambda live: (live.started_by_revive, live.start_time))


def _list_live_tabs() -> list[_Tab]:
    return [_choose_live_tab(lives).tab for lives in _list_all_live_tabs().values()]


def _find_live_tab(session_id: str) -> _LiveTab | None:
    lives = _list_all_live_tabs().get(session_id, [])

    return _choose_live_tab(lives) if lives else None


def _run_orca(arguments: Sequence[str], timeout_seconds: float) -> dict[str, Any] | None:
    """Orca's JSON answer, or None when the CLI fails, times out, or prints no JSON (the server is not up)."""
    try:
        completed = subprocess.run(
            [_ORCA_COMMAND, *arguments],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        answer = _to_mapping(json.loads(completed.stdout)) if completed.returncode == 0 else {}

        return answer if answer.get("ok") is True else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def _extract_result(answer: dict[str, Any] | None) -> dict[str, Any]:
    return _to_mapping(answer.get("result")) if answer else {}


def _list_terminals() -> dict[str, Any]:
    """Orca's terminal list answer, its rows kept only when they are objects."""
    result = _extract_result(_run_orca([_TERMINAL_COMMAND, _LIST_COMMAND, _JSON_OPTION], _ORCA_TIMEOUT_SECONDS))
    terminals = result.get(_TERMINALS_KEY)
    rows = [_to_mapping(item) for item in terminals if isinstance(item, dict)] if isinstance(terminals, list) else []

    return {**result, _TERMINALS_KEY: rows}


def _read_titles() -> dict[str, str]:
    rows = _list_terminals()[_TERMINALS_KEY]

    return {str(item.get(_HANDLE_KEY)): str(item.get("title") or "") for item in rows}


def _is_runtime_ready() -> bool:
    answer = _run_orca(["status", _JSON_OPTION], _ORCA_TIMEOUT_SECONDS) if _is_orca_server_running() else None

    return _to_mapping(_extract_result(answer).get("runtime")).get("reachable") is True


def _snapshot_path(boot_id: str) -> Path:
    return _STATE_DIRECTORY / f"{_SNAPSHOT_PREFIX}{boot_id}{_JSON_SUFFIX}"


def _revive_path(boot_id: str) -> Path:
    return _STATE_DIRECTORY / f"{_REVIVE_PREFIX}{boot_id}{_JSON_SUFFIX}"


def _write_durably(path: Path, text: str) -> None:
    """Flushed to the disk before the rename: Windows restarts the laptop without a clean shutdown, and an unflushed
    file can come back empty."""
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")

    path.parent.mkdir(parents=True, exist_ok=True)
    with temporary.open("w", encoding=_ENCODING) as output:
        output.write(text)
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, path)
    _sync_directory(path.parent)


def _sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)

    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_json(path: Path, content: object) -> None:
    _write_durably(path, json.dumps(content, ensure_ascii=False, indent=2) + "\n")


def _read_snapshot(path: Path) -> _Snapshot | None:
    try:
        content = _to_mapping(json.loads(path.read_text(encoding=_ENCODING)))
        tabs = tuple(_Tab(**item) for item in content[_TABS_KEY])

        return _Snapshot(
            boot_id=str(content[_BOOT_ID_KEY]),
            sequence=int(content[_SEQUENCE_KEY]),
            written_at=float(content[_WRITTEN_AT_KEY]),
            tabs=tabs,
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Could not read the tab record {path}: {error}", file=sys.stderr)
        return None


def _read_modified_at(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _read_snapshot_file(path: Path) -> _SnapshotFile:
    boot_id = path.name.removeprefix(_SNAPSHOT_PREFIX).removesuffix(_JSON_SUFFIX)

    return _SnapshotFile(boot_id=boot_id, modified_at=_read_modified_at(path), snapshot=_read_snapshot(path))


def _list_snapshot_files() -> list[_SnapshotFile]:
    paths = sorted(_STATE_DIRECTORY.glob(f"{_SNAPSHOT_PREFIX}*{_JSON_SUFFIX}")) if _STATE_DIRECTORY.is_dir() else []

    return [_read_snapshot_file(path) for path in paths]


def _get_snapshot_sequence(snapshot_file: _SnapshotFile) -> int:
    return snapshot_file.snapshot.sequence if snapshot_file.snapshot else 0


def _list_snapshots() -> list[_Snapshot]:
    files = sorted(_list_snapshot_files(), key=_get_snapshot_sequence)

    return [snapshot_file.snapshot for snapshot_file in files if snapshot_file.snapshot is not None]


def _find_source_file(boot_id: str) -> _SnapshotFile | None:
    """The record of the boot before this one, ordered by boot sequence rather than the clock, which can step back."""
    readable = [item for item in _list_snapshot_files() if item.boot_id != boot_id and item.snapshot is not None]

    return max(readable, key=_get_snapshot_sequence, default=None)


def _list_damaged_boots(boot_id: str, source: _SnapshotFile | None) -> list[str]:
    """Earlier boots whose record cannot be read and was written after the readable one, which is then stale."""
    readable_at = source.modified_at if source else 0.0

    return [
        item.boot_id
        for item in _list_snapshot_files()
        if item.boot_id != boot_id and item.snapshot is None and item.modified_at > readable_at
    ]


def _find_source_snapshot(boot_id: str) -> _Snapshot | None:
    """None also when a newer record is damaged, so the tabs of an older boot never reopen in its place."""
    source = _find_source_file(boot_id)

    return source.snapshot if source and not _list_damaged_boots(boot_id, source) else None


def _read_tab_result(content: object) -> _TabResult:
    item = _to_mapping(content)

    return _TabResult(**{**item, "outcome": _Outcome(item["outcome"])})


def _read_revive_record(boot_id: str) -> _ReviveRecord | None:
    try:
        path = _revive_path(boot_id)
        content = _to_mapping(json.loads(path.read_text(encoding=_ENCODING))) if path.exists() else {}
        results = {key: _read_tab_result(value) for key, value in _to_mapping(content.get(_RESULTS_KEY)).items()}

        return _ReviveRecord(**{**content, _RESULTS_KEY: results}) if content else None
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Could not read the revive record of boot {boot_id}: {error}", file=sys.stderr)
        return None


def _list_pending_tabs(source: _Snapshot | None, record: _ReviveRecord | None) -> list[_Tab]:
    """The earlier boot's tabs, and those closed for a repair, that this boot's revive has not tried yet, masters first;
    a tab being repaired opens with the options it was repaired for."""
    tried = set(record.results) if record is not None else set()
    tabs = {tab.session_id: tab for tab in (source.tabs if source is not None else ())} | _read_repairing_tabs()

    return _order_tabs(tab for key, tab in tabs.items() if key not in tried)


def _list_remaining_tabs(boot_id: str, live_session_ids: Iterable[str]) -> list[_Tab]:
    """Tabs of the earlier boot that no tab runs and this boot's revive has not settled, kept so a restart loses none.

    A failed open settles a tab only once the revive has finished and reported it; until then the next boot tries it again.
    """
    source = _find_source_snapshot(boot_id)
    record = _read_revive_record(boot_id)
    is_finished = record is not None and record.finished_at is not None
    results = record.results if record else {}
    settled = {key for key, result in results.items() if is_finished or result.outcome != _Outcome.FAILED}
    running = set(live_session_ids)

    return [tab for tab in source.tabs if tab.session_id not in settled | running] if source is not None else []


def _remove_old_records() -> None:
    """Keep the newest boots' records, and damaged ones only while they are newer than the oldest kept."""
    files = _list_snapshot_files()
    readable = sorted((item for item in files if item.snapshot is not None), key=_get_snapshot_sequence)
    kept_since = readable[-_KEPT_BOOTS].modified_at if len(readable) >= _KEPT_BOOTS else 0.0
    damaged = [item for item in files if item.snapshot is None and item.modified_at < kept_since]

    for item in [*readable[:-_KEPT_BOOTS], *damaged]:
        _snapshot_path(item.boot_id).unlink(missing_ok=True)
        _revive_path(item.boot_id).unlink(missing_ok=True)


def _catalog_path() -> Path:
    return _STATE_DIRECTORY / _CATALOG_FILE


def _build_tab_from_fields(item: dict[str, Any]) -> _Tab:
    return _Tab(**{key: value for key, value in item.items() if key in _TAB_FIELDS})


def _read_catalog_entry(content: object) -> _CatalogEntry:
    """A list written before the closed marks existed reads too, its entries counted as not closed."""
    item = _to_mapping(content)
    tab = _build_tab_from_fields(item)
    closed_at = item.get(_CLOSED_AT_KEY)

    return _CatalogEntry(
        tab=tab,
        updated_at=float(item[_UPDATED_AT_KEY]),
        closed_at=float(closed_at) if closed_at is not None else None,
        closed_by=str(item.get(_CLOSED_BY_KEY) or ""),
    )


def _load_catalog() -> dict[str, _CatalogEntry]:
    path = _catalog_path()
    content = _to_mapping(json.loads(path.read_text(encoding=_ENCODING))) if path.exists() else {}

    return {key: _read_catalog_entry(value) for key, value in _to_mapping(content.get(_CATALOG_KEY)).items()}


def _read_catalog() -> dict[str, _CatalogEntry]:
    try:
        return _load_catalog()
    except _CATALOG_ERRORS as error:
        print(f"Could not read the conversation list {_catalog_path()}: {error}", file=sys.stderr)
        return {}


def _update_catalog(tabs: Sequence[_Tab]) -> None:
    """Every conversation a tab ran, kept after its tab closes so it can be reopened later in the same boot.

    Written only when something changed, since the record runs every two minutes; an entry no tab changed for as long as
    Claude Code keeps a conversation goes. A failure is only reported, since the tab record or the reopen it follows
    already succeeded, and a damaged list is left as it is rather than replaced by the tabs open now.
    """
    try:
        _STATE_DIRECTORY.mkdir(parents=True, exist_ok=True)
        with (_STATE_DIRECTORY / _CATALOG_LOCK_FILE).open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            entries = _load_catalog()
            now = time.time()
            changed = {
                tab.session_id: _CatalogEntry(tab, now)
                for tab in tabs
                if tab.session_id not in entries
                or entries[tab.session_id].tab != tab
                or now - entries[tab.session_id].updated_at > _CATALOG_RENEW_SECONDS
            }
            kept = {
                session_id: entry
                for session_id, entry in {**entries, **changed}.items()
                if now - entry.updated_at <= _CATALOG_KEPT_SECONDS
            }

            if kept != entries:
                _write_catalog(kept)
    except _CATALOG_ERRORS as error:
        print(f"Could not update the conversation list {_catalog_path()}, left as it is: {error}", file=sys.stderr)


def _write_catalog(entries: dict[str, _CatalogEntry]) -> None:
    content = {
        "version": _FORMAT_VERSION,
        _CATALOG_KEY: {
            session_id: {
                **asdict(entry.tab),
                _UPDATED_AT_KEY: entry.updated_at,
                _CLOSED_AT_KEY: entry.closed_at,
                _CLOSED_BY_KEY: entry.closed_by,
            }
            for session_id, entry in entries.items()
        },
    }

    _write_json(_catalog_path(), content)


def _update_closed_marks(boot_id: str, live_tabs: dict[str, list[_LiveTab]], protected: set[str]) -> list[str]:
    """Mark the conversations whose tab closed, and return a bulletin line for each one an old Orca pane ran again.

    A close is marked only while no revive or reopen runs, since they close and open tabs on purpose; one skipped then
    is marked by a later record. A tab carried to a later revive, being repaired, or failed or skipped by this boot's
    revive is not closed, and neither is a conversation whose last tab still runs another one after /clear or /resume.
    """
    try:
        _STATE_DIRECTORY.mkdir(parents=True, exist_ok=True)
        with (_STATE_DIRECTORY / _CATALOG_LOCK_FILE).open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            entries = _load_catalog()
            record = _read_revive_record(boot_id)
            results = record.results if record is not None else {}
            unsettled = {key for key, result in results.items() if _is_unsettled(result, entries.get(key))}
            live_handles = {live.tab.terminal_handle for lives in live_tabs.values() for live in lives}
            can_mark = not _is_revive_lock_held()
            notices = [
                _build_resurrection_notice(entry, live)
                for session_id, entry in entries.items()
                for live in [_find_resurrected_tab(entry, live_tabs.get(session_id, []))]
                if live is not None
            ]
            markable = {
                session_id
                for session_id, entry in entries.items()
                if can_mark
                and session_id not in protected | unsettled
                and entry.tab.terminal_handle not in live_handles
            }
            updated = {
                session_id: _update_closed_mark(entry, session_id in live_tabs, session_id in markable)
                for session_id, entry in entries.items()
            }

            if updated != entries:
                _write_catalog(updated)
            return notices
    except _CATALOG_ERRORS as error:
        print(
            f"Could not mark closed conversations in {_catalog_path()}: {error}",
            file=sys.stderr,
        )
        return []


def _is_unsettled(result: _TabResult, entry: _CatalogEntry | None) -> bool:
    """A tab this boot's revive failed or skipped is not counted closed, until a tab runs it again after that."""
    is_run_since = entry is not None and entry.updated_at > result.at

    return result.outcome in (_Outcome.FAILED, _Outcome.SKIPPED) and not is_run_since


def _update_closed_mark(entry: _CatalogEntry, is_live: bool, may_close: bool) -> _CatalogEntry:
    if is_live:
        return replace(entry, closed_at=None, closed_by="")
    elif may_close and entry.closed_at is None and not _is_conversation_running(entry.tab.session_id):
        return replace(entry, closed_at=time.time(), closed_by=_detect_closed_by(entry.tab).value)
    else:
        return entry


def _find_resurrected_tab(entry: _CatalogEntry, lives: Sequence[_LiveTab]) -> _LiveTab | None:
    """A tab running a closed conversation that neither this tool nor its own old tab started: an old Orca pane."""
    resurrected = [
        live for live in lives if not live.started_by_revive and live.tab.terminal_handle != entry.tab.terminal_handle
    ]

    return resurrected[0] if entry.closed_at is not None and resurrected else None


def _shorten_title(tab: _Tab) -> str:
    return _build_tab_label(tab)[:_TITLE_SHOWN_LIMIT]


def _read_closed_by(value: str) -> _ClosedBy:
    """An unknown value, as from a newer version of this tool, reads as closed by something else."""
    return next((member for member in _ClosedBy if member.value == value), _ClosedBy.OTHER)


def _build_resurrection_notice(entry: _CatalogEntry, live: _LiveTab) -> str:
    closed_at = datetime.fromtimestamp(entry.closed_at or 0.0).strftime(_SHORT_TIME_FORMAT)
    closed_by = _CLOSED_BY_LABELS[_read_closed_by(entry.closed_by)]

    return _RESURRECTION_NOTICE.format(
        title=_shorten_title(entry.tab),
        closed_at=closed_at,
        closed_by=closed_by,
        handle=live.tab.terminal_handle,
    )


def _detect_closed_by(tab: _Tab) -> _ClosedBy:
    """SELF when the conversation's last turn closed its own tab, read from the end of its transcript only, since a
    session that closes itself ends at once and an earlier turn or a quoted rule must not count."""
    calls = _list_last_turn_commands(tab.session_id)

    return _ClosedBy.SELF if any(_is_self_close(call, tab.terminal_handle) for call in calls) else _ClosedBy.OTHER


def _list_last_turn_commands(session_id: str) -> list[str]:
    entries = [entry for entry in map(_parse_transcript_line, _read_transcript_tail(session_id)) if entry]
    prompt_indexes = [index for index, entry in enumerate(entries) if _is_prompt(entry)]
    last_turn = entries[prompt_indexes[-1] + 1 :] if prompt_indexes else entries

    return [command for entry in last_turn for command in _list_shell_commands(entry)]


def _find_transcript(session_id: str) -> Path | None:
    paths = sorted(_CLAUDE_PROJECTS_DIRECTORY.glob(f"*/{session_id}{_TRANSCRIPT_SUFFIX}"))

    return paths[-1] if paths else None


def _read_transcript(session_id: str, read: Callable[[Path], _Value], default: _Value) -> _Value:
    try:
        path = _find_transcript(session_id)

        return read(path) if path is not None else default
    except OSError:
        return default


def _read_transcript_tail(session_id: str) -> list[str]:
    return _read_transcript(session_id, _read_tail_lines, [])


def _read_transcript_size(session_id: str) -> int:
    return _read_transcript(session_id, _read_file_size, 0)


def _read_file_size(path: Path) -> int:
    return path.stat().st_size


def _read_transcript_lines_after(session_id: str, offset: int) -> list[str]:
    return _read_transcript(session_id, partial(_read_lines_from, offset=offset), [])


def _read_lines_from(path: Path, offset: int) -> list[str]:
    with path.open("rb") as transcript:
        transcript.seek(offset)
        return _decode_lines(transcript.read())


def _decode_lines(content: bytes) -> list[str]:
    return content.decode(_ENCODING, errors="replace").splitlines()


def _read_limit_state(session_id: str, offset: int) -> _LimitState:
    """What the conversation last showed after the wake notice: a reply, the usage-limit menu, or nothing yet.

    Only lines written after the offset count, so a limit line from an earlier night or from the pane closed for a
    repair is not taken for this one; no clock is compared, since this computer's clock can step back.
    """
    events = [
        _read_limit_event(_parse_transcript_line(line)) for line in _read_transcript_lines_after(session_id, offset)
    ]
    known = [event for event in events if event != _LimitState.WAITING]

    return known[-1] if known else _LimitState.WAITING


def _read_limit_event(entry: dict[str, Any]) -> _LimitState:
    if _is_limit_line(entry):
        return _LimitState.STOPPED
    elif _is_reply(entry) or _is_limit_cancelled(entry):
        return _LimitState.ANSWERED
    else:
        return _LimitState.WAITING


def _read_system_text(entry: dict[str, Any]) -> str:
    content = entry.get("content")

    return content.lower() if entry.get("type") == _SYSTEM_ENTRY and isinstance(content, str) else ""


def _is_limit_line(entry: dict[str, Any]) -> bool:
    return entry.get("subtype") == _INFORMATIONAL_SUBTYPE and _LIMIT_REACHED_WORDS in _read_system_text(entry)


def _is_limit_cancelled(entry: dict[str, Any]) -> bool:
    return _LIMIT_CANCELLED_WORDS in _read_system_text(entry)


def _is_reply(entry: dict[str, Any]) -> bool:
    """A model's answer; Claude Code writes its own notes as assistant lines with the synthetic model."""
    model = _to_mapping(entry.get("message")).get("model")

    return entry.get("type") == _ASSISTANT_ENTRY and isinstance(model, str) and model not in ("", _SYNTHETIC_MODEL)


def _read_tail_lines(path: Path) -> list[str]:
    """The whole lines in the last part of the file; the first may be cut and is dropped unless the file is short."""
    with path.open("rb") as transcript:
        size = transcript.seek(0, os.SEEK_END)

        transcript.seek(max(0, size - _TRANSCRIPT_TAIL_BYTES))
        lines = _decode_lines(transcript.read())

    return lines if size <= _TRANSCRIPT_TAIL_BYTES else lines[1:]


def _parse_transcript_line(line: str) -> dict[str, Any]:
    try:
        return _to_mapping(json.loads(line))
    except ValueError:
        return {}


def _list_content_blocks(entry: dict[str, Any]) -> list[dict[str, Any]]:
    content = _to_mapping(entry.get("message")).get("content")

    return [_to_mapping(block) for block in content] if isinstance(content, list) else []


def _is_prompt(entry: dict[str, Any]) -> bool:
    """A message that starts a turn: typed, relayed, or a notice, but not a tool's answer or a reminder."""
    blocks = _list_content_blocks(entry)
    is_tool_result = any(block.get("type") == "tool_result" for block in blocks)

    return entry.get("type") == "user" and not entry.get("isMeta") and not is_tool_result


def _list_shell_commands(entry: dict[str, Any]) -> list[str]:
    blocks = _list_content_blocks(entry) if entry.get("type") == "assistant" else []

    return [
        str(_to_mapping(block.get("input")).get("command") or _to_mapping(block.get("input")).get("code") or "")
        for block in blocks
        if block.get("type") == "tool_use" and block.get("name") in _SHELL_TOOL_NAMES
    ]


def _is_self_close(command: str, handle: str) -> bool:
    """An Orca close of this tab: by its handle, by the variable that holds it, or with no handle, which closes the
    caller's own pane. Only a call in command position counts, not the same words quoted in a message or a search."""
    return any(_is_own_close_call(call, handle) for line in command.splitlines() for call in _list_shell_calls(line))


def _list_shell_calls(line: str) -> list[list[str]]:
    calls: list[list[str]] = [[]]

    for word in _split_shell_words(line):
        if word in _COMMAND_SEPARATORS:
            calls.append([])
        else:
            calls[-1].append(word)
    return calls


def _split_shell_words(line: str) -> list[str]:
    """Quoted text stays one word; a line the shell could not read either gives no words."""
    try:
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)

        lexer.whitespace_split = True
        return list(lexer)
    except ValueError:
        return []


def _is_own_close_call(call: Sequence[str], handle: str) -> bool:
    start = next((index for index, word in enumerate(call) if not _VARIABLE_ASSIGNMENT.match(word)), len(call))
    program = call[start].rsplit("/", 1)[-1] if start < len(call) else ""
    is_close = program in _ORCA_PROGRAM_NAMES and list(call[start + 1 : start + 3]) == [
        _TERMINAL_COMMAND,
        _CLOSE_COMMAND,
    ]

    return is_close and _is_own_close_target(call[start + 3 :], handle)


def _is_own_close_target(words: Sequence[str], handle: str) -> bool:
    option_prefix = f"{_TERMINAL_OPTION}="
    options = [part for word in words for part in (word.split("=", 1) if word.startswith(option_prefix) else [word])]
    targets = [options[index + 1] for index, word in enumerate(options[:-1]) if word == _TERMINAL_OPTION]
    own_names = {*_SELF_HANDLE_WORDS, *([handle] if handle else [])}

    return any(target in own_names for target in targets) if targets else _TERMINAL_OPTION not in options


def _report_duplicates(live_tabs: dict[str, list[_LiveTab]]) -> list[str]:
    """A bulletin line once for each conversation two tabs run at the same time, kept until it runs in one tab again.

    A failure is only reported, since the tab record it runs beside matters more.
    """
    try:
        path = _STATE_DIRECTORY / _DUPLICATES_FILE
        duplicates = {
            session_id: sorted(live.tab.terminal_handle for live in lives)
            for session_id, lives in live_tabs.items()
            if len(lives) > 1
        }
        reported = _read_reported_duplicates(path)
        notices = [
            _build_duplicate_notice(live_tabs[key], handles)
            for key, handles in duplicates.items()
            if reported.get(key) != handles
        ]

        if duplicates != reported:
            _write_json(path, duplicates)
        return notices
    except OSError as error:
        print(f"Could not record the conversations two tabs run: {error}", file=sys.stderr)
        return []


def _read_reported_duplicates(path: Path) -> dict[str, Any]:
    try:
        return _to_mapping(json.loads(path.read_text(encoding=_ENCODING))) if path.exists() else {}
    except (OSError, ValueError):
        return {}


def _build_duplicate_notice(lives: Sequence[_LiveTab], handles: Sequence[str]) -> str:
    hidden_count = len(handles) - _HANDLES_SHOWN_LIMIT
    shown = ", ".join(handles[:_HANDLES_SHOWN_LIMIT]) + (f" 외 {hidden_count}개" if hidden_count > 0 else "")

    return _DUPLICATE_NOTICE.format(title=_shorten_title(_choose_live_tab(lives).tab), handles=shown)


def _is_revive_lock_held() -> bool:
    """Whether the boot revive, not a single reopen, holds the lock; read from the kernel's lock table and the holder
    written in the lock file, since trying the lock itself could make a starting revive find it busy."""
    try:
        inode = str((_STATE_DIRECTORY / _LOCK_FILE).stat().st_ino)
        lines = (_PROC_ROOT / _LOCKS_FILE).read_text(encoding=_ENCODING).splitlines()
        holder = (_STATE_DIRECTORY / _LOCK_FILE).read_text(encoding=_ENCODING).strip()
    except OSError:
        return False
    lock_rows = [line.split() for line in lines]
    is_held = any(
        _FILE_LOCK_KIND in items and items[-3].rsplit(":", 1)[-1] == inode for items in lock_rows if len(items) >= 4
    )

    return is_held and holder == _REVIVE_HOLDER


def _repairing_path() -> Path:
    return _STATE_DIRECTORY / _REPAIRING_FILE


def _read_repairing() -> dict[str, Any]:
    try:
        path = _repairing_path()

        return _to_mapping(json.loads(path.read_text(encoding=_ENCODING))) if path.exists() else {}
    except (OSError, ValueError) as error:
        print(f"Could not read the tabs being repaired: {error}", file=sys.stderr)
        return {}


def _read_repairing_tabs() -> dict[str, _Tab]:
    built = {key: _build_repairing_tab(value) for key, value in _read_repairing().items()}

    return {key: tab for key, tab in built.items() if tab is not None}


def _build_repairing_tab(value: object) -> _Tab | None:
    """A damaged entry is skipped rather than stopping the record or the revive."""
    try:
        return _build_tab_from_fields(_to_mapping(_to_mapping(value).get(_REPAIR_TAB_KEY)))
    except _CATALOG_ERRORS as error:
        print(f"Skipped a damaged entry of the tabs being repaired: {error}", file=sys.stderr)
        return None


def _change_repairing(change: Callable[[dict[str, Any]], dict[str, Any]]) -> bool:
    """Changed under the conversation list's lock, since the revive, a reopen, and the two-minute record all write it."""
    try:
        _STATE_DIRECTORY.mkdir(parents=True, exist_ok=True)
        with (_STATE_DIRECTORY / _CATALOG_LOCK_FILE).open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            repairing = _read_repairing()
            changed = change(repairing)

            if changed != repairing:
                _write_json(_repairing_path(), changed)
            return True
    except OSError as error:
        print(f"Could not update the tabs being repaired {_repairing_path()}: {error}", file=sys.stderr)
        return False


def _add_repairing(tab: _Tab, boot_id: str) -> bool:
    """Written before a running tab is closed to reopen it, so a restart in between still reopens it."""
    entry = {_REPAIR_BOOT_KEY: boot_id, _REPAIR_TAB_KEY: asdict(tab)}

    return _change_repairing(lambda repairing: {**repairing, tab.session_id: entry})


def _remove_repairing(session_ids: Iterable[str]) -> bool:
    removed = set(session_ids)

    return _change_repairing(lambda repairing: {key: value for key, value in repairing.items() if key not in removed})


def _list_repairing_tabs(boot_id: str, live_tabs: dict[str, list[_LiveTab]]) -> list[_Tab]:
    """Tabs closed for a repair and not yet running with their options again, the old pane waiting to be closed
    included; one a later boot's finished revive tried is let go, as that revive reported it, and so is a damaged one."""
    record = _read_revive_record(boot_id)
    tried = set(record.results) if record is not None and record.finished_at is not None else set()
    boots = {key: _to_mapping(value).get(_REPAIR_BOOT_KEY) for key, value in _read_repairing().items()}
    repairing = _read_repairing_tabs()
    done = {
        key
        for key, tab in repairing.items()
        if _is_repaired(tab, live_tabs.get(key, [])) or (boots.get(key) != boot_id and key in tried)
    }

    _remove_repairing(done | (set(boots) - set(repairing)))
    return [tab for key, tab in repairing.items() if key not in done]


def _is_repaired(wanted: _Tab, lives: Sequence[_LiveTab]) -> bool:
    return any(not _list_missing_options(wanted, live.tab) for live in lives)


def _record_tabs() -> int:
    boot_id = _read_boot_id()
    snapshots = _list_snapshots()
    previous = next((snapshot for snapshot in snapshots if snapshot.boot_id == boot_id), None)
    sequence = previous.sequence if previous else max((snapshot.sequence for snapshot in snapshots), default=0) + 1
    previous_titles = {tab.session_id: tab.title for tab in previous.tabs} if previous else {}
    all_live_tabs = {key: lives for key, lives in _list_all_live_tabs().items() if _has_transcript(key)}
    repairing_tabs = _list_repairing_tabs(boot_id, all_live_tabs)
    repairing_by_session = {tab.session_id: tab for tab in repairing_tabs}
    live_tabs = _keep_recorded_options(
        boot_id,
        [_choose_live_tab(lives) for lives in all_live_tabs.values()],
        repairing_by_session,
    )
    titles = _read_titles() if live_tabs and _is_orca_server_running() else {}
    named_tabs = [replace(tab, title=_choose_title(tab, titles, previous_titles)) for tab in live_tabs]
    remaining_tabs = [
        tab for tab in _list_remaining_tabs(boot_id, all_live_tabs) if tab.session_id not in repairing_by_session
    ]
    carried_tabs = [*remaining_tabs, *(tab for tab in repairing_tabs if tab.session_id not in all_live_tabs)]
    notices = [
        *_update_closed_marks(
            boot_id, all_live_tabs, {tab.session_id for tab in carried_tabs} | set(repairing_by_session)
        ),
        *_report_duplicates(all_live_tabs),
    ]
    tabs = (*named_tabs, *carried_tabs)
    content = {
        "version": _FORMAT_VERSION,
        _BOOT_ID_KEY: boot_id,
        _SEQUENCE_KEY: sequence,
        _WRITTEN_AT_KEY: time.time(),
        _TABS_KEY: [asdict(tab) for tab in tabs],
    }

    _write_json(_snapshot_path(boot_id), content)
    _remove_old_records()
    _update_catalog(named_tabs)
    for notice in notices:
        _append_bulletin(notice)
    if previous is None or previous.tabs != tabs:
        print(f"Recorded {len(named_tabs)} open tabs and {len(carried_tabs)} not yet reopened.")
    return 0


def _keep_recorded_options(boot_id: str, lives: Sequence[_LiveTab], repairing: dict[str, _Tab]) -> list[_Tab]:
    """The options to record for each running tab: what it runs, except for a pane Orca restored by itself before this
    boot's revive could repair it, or one waiting to be closed for a repair, which keeps the options it is to reopen with
    until it runs with them."""
    source = _find_source_snapshot(boot_id)
    source_tabs = {**({tab.session_id: tab for tab in source.tabs} if source is not None else {}), **repairing}
    record = _read_revive_record(boot_id)
    results = record.results if record else {}
    is_revive_running = _is_revive_lock_held()

    return [
        _choose_recorded_options(
            live,
            source_tabs.get(live.tab.session_id),
            results.get(live.tab.session_id),
            is_revive_running or live.tab.session_id in repairing,
        )
        for live in lives
    ]


def _choose_recorded_options(
    live: _LiveTab,
    source_tab: _Tab | None,
    result: _TabResult | None,
    is_revive_running: bool,
) -> _Tab:
    is_unrepaired = (is_revive_running and result is None) or (
        result is not None and result.repair_pending and result.terminal_handle == live.tab.terminal_handle
    )

    if source_tab is not None and not live.started_by_revive and is_unrepaired:
        return replace(
            live.tab,
            bypass_permissions=live.tab.bypass_permissions or source_tab.bypass_permissions,
            model=source_tab.model or live.tab.model,
            effort=source_tab.effort or live.tab.effort,
        )
    else:
        return live.tab


def _choose_title(tab: _Tab, titles: dict[str, str], previous_titles: dict[str, str]) -> str:
    return titles.get(tab.terminal_handle) or tab.title or previous_titles.get(tab.session_id, "")


def _order_tabs(tabs: Iterable[_Tab]) -> list[_Tab]:
    return sorted(tabs, key=lambda tab: _MASTER_WORD not in tab.title)


def _build_tab_label(tab: _Tab) -> str:
    return tab.title or tab.session_id


def _build_boot_notice(tab: _Tab, boot_time: datetime) -> str:
    return _NOTICE.format(boot_time=boot_time.strftime(_SHORT_TIME_FORMAT), old_handle=tab.terminal_handle)


def _build_claude_command(tab: _Tab, notice: str) -> str:
    """Without a notice the environment mark goes right before claude, after any change of folder, so claude gets it."""
    words = [
        *([] if notice else [f"{_REVIVE_MARK_VARIABLE}={_REVIVE_MARK_VALUE}"]),
        _CLAUDE_PROCESS_NAME,
        *([_BYPASS_OPTION] if tab.bypass_permissions else []),
        *([_MODEL_OPTION, tab.model] if tab.model else []),
        *([_EFFORT_OPTION, tab.effort] if tab.effort else []),
        _RESUME_OPTION,
        tab.session_id,
        *([notice] if notice else []),
    ]
    is_elsewhere = bool(tab.working_directory) and tab.working_directory != tab.worktree_path
    change_directory = f"cd -- {shlex.quote(tab.working_directory)} && " if is_elsewhere else ""

    return change_directory + shlex.join(words)


def _build_worktree_selector(tab: _Tab) -> str:
    """Orca's own workspace id when the tab had one, since a folder path can belong to more than one workspace."""
    return f"id:{tab.worktree_id}" if _WORKTREE_SEPARATOR in tab.worktree_id else f"path:{tab.worktree_path}"


def _find_text_value(content: object, key: str) -> str:
    """The first text under this key anywhere in Orca's answer, whose nesting differs between commands."""
    if isinstance(content, dict):
        found = content.get(key)
        values = [
            found if isinstance(found, str) else "",
            *(_find_text_value(value, key) for value in content.values()),
        ]
    elif isinstance(content, list):
        values = [_find_text_value(value, key) for value in content]
    else:
        values = []
    return next((value for value in values if value), "")


def _find_running_handle(session_id: str) -> str:
    live = _find_live_tab(session_id)

    return live.tab.terminal_handle if live is not None else ""


def _find_started_handle(session_id: str, created_handle: str) -> str:
    """Without /proc (macOS) the conversation's session file shows it started, and Orca's answer names the tab."""
    if _PROC_ROOT.is_dir():
        return _find_running_handle(session_id)
    elif _is_session_file_running(session_id):
        return created_handle or _UNKNOWN_HANDLE
    else:
        return ""


def _wait_for_conversation(session_id: str, wait_limit: float, created_handle: str) -> str:
    """The handle of the tab that runs this conversation once it starts, or "" when it does not start in time."""
    deadline = time.monotonic() + wait_limit
    handle = ""

    while not handle and time.monotonic() < deadline:
        time.sleep(_CONVERSATION_POLL_SECONDS)
        handle = _find_started_handle(session_id, created_handle)
    return handle


def _reopen_tab(tab: _Tab, boot_time: datetime, timing: _Timing, hold_notice: bool) -> _TabResult:
    notice = "" if hold_notice else _build_boot_notice(tab, boot_time)
    result = _open_or_repair_tab(tab, notice, timing)

    return replace(result, notice_held=hold_notice)


def _open_or_repair_tab(tab: _Tab, notice: str, timing: _Timing) -> _TabResult:
    """Open the tab unless a Claude process already runs its conversation, since a second one would write it twice; a
    tab Orca restored by itself without some of the recorded options is repaired instead.

    A process given the conversation counts even before it writes its session file, as when Orca restores a pane.
    """
    is_starting = _find_live_tab(tab.session_id) is None and _is_conversation_running(tab.session_id)
    started_handle = _wait_for_conversation(tab.session_id, timing.conversation_wait_limit, "") if is_starting else ""
    live = _find_live_tab(tab.session_id)

    if live is not None:
        return _repair_running_tab(tab, live.tab, notice, timing)
    elif _is_conversation_running(tab.session_id):
        return _TabResult(
            _Outcome.ALREADY_RUNNING,
            time.time(),
            started_handle,
            detail=_RUNNING_OUTSIDE_TABS,
        )
    else:
        return _open_tab(tab, notice, timing)


def _list_missing_options(wanted: _Tab, running: _Tab) -> list[str]:
    missing = [
        _BYPASS_OPTION if wanted.bypass_permissions and not running.bypass_permissions else "",
        f"{_MODEL_OPTION} {wanted.model}" if wanted.model and wanted.model != running.model else "",
        f"{_EFFORT_OPTION} {wanted.effort}" if wanted.effort and wanted.effort != running.effort else "",
    ]

    return [option for option in missing if option]


def _repair_running_tab(wanted: _Tab, running: _Tab, notice: str, timing: _Timing) -> _TabResult:
    """Close a running tab that lacks options the conversation ran with and open it again with them."""
    missing = _list_missing_options(wanted, running)

    if missing:
        return _restart_tab(wanted, running.terminal_handle, " ".join(missing), notice, timing)
    else:
        return _TabResult(outcome=_Outcome.ALREADY_RUNNING, at=time.time(), terminal_handle=running.terminal_handle)


def _restart_tab(wanted: _Tab, handle: str, missing: str, notice: str, timing: _Timing) -> _TabResult:
    reason = _close_for_repair(wanted, handle, timing)

    if reason:
        options = _build_reopen_options(wanted)
        detail = _REPAIR_NOT_DONE.format(missing=missing, reason=reason, session_id=wanted.session_id, options=options)

        return _TabResult(_Outcome.ALREADY_RUNNING, time.time(), handle, detail=detail, repair_pending=True)
    else:
        return _finish_repair(wanted.session_id, _open_tab(wanted, notice, timing))


def _build_reopen_options(tab: _Tab) -> str:
    options = [
        _BYPASS_CHOICE_OPTION if tab.bypass_permissions else "",
        f"{_MODEL_OPTION} {tab.model}" if tab.model else "",
        f"{_EFFORT_OPTION} {tab.effort}" if tab.effort else "",
    ]

    return " ".join(option for option in options if option)


def _finish_repair(session_id: str, result: _TabResult) -> _TabResult:
    """A failed open keeps the closed tab in the repair list, so the next record carries it to a later revive."""
    if result.outcome == _Outcome.OPENED:
        _remove_repairing([session_id])
        return replace(result, outcome=_Outcome.RESTARTED)
    else:
        return result


def _close_for_repair(wanted: _Tab, handle: str, timing: _Timing) -> str:
    """ "" once the tab is closed and its Claude has ended, otherwise why not.

    Nothing is closed unless one Claude runs the conversation, Orca's tab list is whole, and the turn has ended, since a
    close mid-turn asks the user. The tab joins the repair list just before the close and stays there until it runs
    with its options again, so a failed open, a slow exit, or a restart in between still reopens it.
    """
    if _count_conversation_processes(wanted.session_id) == 1:
        return _close_single_process_tab(wanted, handle, timing)
    else:
        return _NOT_SINGLE_PROCESS


def _close_single_process_tab(wanted: _Tab, handle: str, timing: _Timing) -> str:
    is_alone = _find_pane_alone(handle)

    if is_alone is None:
        return _TAB_LIST_UNREADABLE
    elif not _wait_for_idle(handle, timing):
        return _TAB_BUSY
    elif not _add_repairing(wanted, _read_boot_id()):
        return _REPAIRING_UNWRITABLE
    elif not _close_terminal(handle, is_alone):
        return _CLOSE_FAILED
    elif not _wait_until_stopped(wanted.session_id, timing.close_wait_limit):
        return _STILL_RUNNING
    else:
        return ""


def _count_conversation_processes(session_id: str) -> int:
    given = {
        process_directory.name
        for process_directory in _list_process_directories()
        if _is_claude_process_given(process_directory, session_id)
    }
    named = {
        str(session.get(_PROCESS_ID_KEY))
        for session in _list_session_files()
        if session.get(_SESSION_ID_KEY) == session_id and _is_session_process_alive(session)
    }

    return len(given | named)


def _find_pane_alone(handle: str) -> bool | None:
    """Whether the pane is alone in its tab, so closing the whole tab ends no other session; None when the list is cut
    short or does not show the pane. Orca keeps a closed tab only as a closed mark in its saved layout (seen 12-14)."""
    result = _list_terminals()
    terminals = result[_TERMINALS_KEY]
    total = result.get(_TOTAL_COUNT_KEY, len(terminals))
    is_whole = result.get(_TRUNCATED_KEY) is not True and isinstance(total, int) and total <= len(terminals)
    tab_ids = [item.get(_TAB_ID_KEY) for item in terminals if item.get(_HANDLE_KEY) == handle]
    tab_id = tab_ids[0] if tab_ids and isinstance(tab_ids[0], str) else ""

    if is_whole and tab_id:
        return not any(item.get(_TAB_ID_KEY) == tab_id and item.get(_HANDLE_KEY) != handle for item in terminals)
    else:
        return None


def _wait_for_idle(handle: str, timing: _Timing) -> bool:
    arguments = [
        _TERMINAL_COMMAND,
        _WAIT_COMMAND,
        _TERMINAL_OPTION,
        handle,
        "--for",
        _IDLE_STATE,
        "--timeout-ms",
        str(int(timing.idle_wait_limit * _MILLISECONDS_PER_SECOND)),
        _JSON_OPTION,
    ]

    return _run_orca(arguments, timing.idle_wait_limit + _IDLE_WAIT_EXTRA_SECONDS) is not None


def _close_terminal(handle: str, closes_tab: bool) -> bool:
    arguments = [
        _TERMINAL_COMMAND,
        _CLOSE_COMMAND,
        _TERMINAL_OPTION,
        handle,
        *([_TAB_SWITCH] if closes_tab else []),
        _JSON_OPTION,
    ]

    return _run_orca(arguments, _ORCA_TIMEOUT_SECONDS) is not None


def _wait_until_stopped(session_id: str, wait_limit: float) -> bool:
    deadline = time.monotonic() + wait_limit
    is_running = _is_conversation_running(session_id)

    while is_running and time.monotonic() < deadline:
        time.sleep(_CONVERSATION_POLL_SECONDS)
        is_running = _is_conversation_running(session_id)
    return not is_running


def _open_tab(tab: _Tab, notice: str, timing: _Timing) -> _TabResult:
    """The transcript's size is read just before the tab opens, after any repair closed the old one, so only what the
    notice brings is read for the usage limit."""
    notice_offset = _read_transcript_size(tab.session_id) if notice else None
    arguments = [
        _TERMINAL_COMMAND,
        "create",
        "--worktree",
        _build_worktree_selector(tab),
        "--command",
        _build_claude_command(tab, notice),
        *(["--title", tab.title] if tab.title else []),
        _JSON_OPTION,
    ]
    answer = _run_orca(arguments, _CREATE_TIMEOUT_SECONDS)
    created_handle = _find_text_value(answer, _HANDLE_KEY)
    handle = _wait_for_conversation(tab.session_id, timing.conversation_wait_limit, created_handle) if answer else ""
    tab_id = _find_text_value(answer, _TAB_ID_KEY)
    in_background = tab_id.startswith(_BACKGROUND_TAB_PREFIX)

    if handle:
        return _TabResult(_Outcome.OPENED, time.time(), handle, tab_id, in_background, notice_offset=notice_offset)
    elif answer:
        return _TabResult(
            _Outcome.FAILED,
            time.time(),
            "",
            tab_id,
            in_background,
            _CONVERSATION_NOT_STARTED,
            notice_offset=notice_offset,
        )
    else:
        return _TabResult(_Outcome.FAILED, time.time(), detail=_TERMINAL_NOT_OPENED)


def _wait_for_runtime(timing: _Timing, deadline: float) -> bool:
    is_ready = _is_runtime_ready()

    while not is_ready and time.monotonic() < deadline:
        time.sleep(timing.runtime_poll)
        is_ready = _is_runtime_ready()
    return is_ready


def _wait_for_load(timing: _Timing) -> None:
    time.sleep(timing.launch_gap)
    _wait_while_busy(time.monotonic() + timing.load_wait_limit)


def _wait_while_busy(deadline: float) -> None:
    processor_count = os.cpu_count() or 1

    while os.getloadavg()[0] >= processor_count and time.monotonic() < deadline:
        time.sleep(_LOAD_POLL_SECONDS)


def _save_revive_record(record: _ReviveRecord) -> None:
    _write_json(_revive_path(record.boot_id), asdict(record))


def _reopen_tabs(
    record: _ReviveRecord,
    tabs: Sequence[_Tab],
    timing: _Timing,
    boot_time: datetime,
    deadline: float,
    hold: _NoticeHold,
) -> None:
    """One tab at a time. An open that failed because the Orca server went away is tried again once it answers, until
    the deadline; tabs left then stay untried for the next boot.

    The first tab given the notice is followed until it replies or meets the usage limit, so the next tabs do not send
    theirs into a used-up limit; every tab given the notice is read again after each open.
    """
    remaining = list(tabs)

    while remaining and _wait_for_runtime(timing, deadline):
        tab = remaining[0]
        result = _reopen_tab(tab, boot_time, timing, hold.hold_notice)
        is_server_lost = result.detail == _TERMINAL_NOT_OPENED and not _is_runtime_ready()

        if is_server_lost:
            print(f"{_build_tab_label(tab)}: the Orca server stopped answering; trying again once it answers.")
        else:
            record.results[tab.session_id] = result
            _save_revive_record(record)
            print(f"{_build_tab_label(tab)}: {result.outcome.value}")
            remaining.pop(0)
        if remaining and result.outcome != _Outcome.ALREADY_RUNNING:
            _wait_for_load(timing)
        if _is_first_answer_due(hold) and result.notice_offset is not None:
            hold.has_waited = True
            _wait_for_limit_answer(tab.session_id, result.notice_offset, timing.first_limit_wait)
        _mark_stopped_tabs(record, hold)


def _is_first_answer_due(hold: _NoticeHold) -> bool:
    """Only the first tab given the notice is waited for; once one answered or stopped, the others are only read."""
    return not (hold.hold_notice or hold.has_waited)


def _wait_for_limit_answer(session_id: str, offset: int, wait_limit: float) -> None:
    deadline = time.monotonic() + wait_limit

    while _read_limit_state(session_id, offset) == _LimitState.WAITING and time.monotonic() < deadline:
        time.sleep(_LIMIT_POLL_SECONDS)


def _read_notice_states(record: _ReviveRecord) -> dict[str, _LimitState]:
    return {
        key: _read_limit_state(key, result.notice_offset)
        for key, result in record.results.items()
        if result.notice_offset is not None
    }


def _mark_stopped_tabs(record: _ReviveRecord, hold: _NoticeHold) -> None:
    """Saved at once, so a revive cut short still holds notices when it goes on. Only a stop first seen now holds the
    next notices, since one saved earlier was weighed against the limit reading when this revive started."""
    states = _read_notice_states(record)
    updated = {
        key: replace(record.results[key], stopped_at_limit=state == _LimitState.STOPPED)
        for key, state in states.items()
    }
    changed = {key: result for key, result in updated.items() if result != record.results[key]}

    record.results.update(changed)
    if changed:
        _save_revive_record(record)
    hold.hold_notice = hold.hold_notice or any(result.stopped_at_limit for result in changed.values())


def _has_unanswered_notice(record: _ReviveRecord) -> bool:
    return _LimitState.WAITING in _read_notice_states(record).values()


def _mark_last_stopped_tabs(record: _ReviveRecord, hold: _NoticeHold, timing: _Timing) -> None:
    """The last tabs get one more look, since their limit line can come after the revive opened them, and a tab the
    recheck found started late has not been read at all."""
    _mark_stopped_tabs(record, hold)
    if _has_unanswered_notice(record):
        time.sleep(timing.limit_check_wait)
        _mark_stopped_tabs(record, hold)


def _decide_notice_hold(results: Iterable[_TabResult]) -> _NoticeHold:
    """A revive cut short after a tab stopped on the limit menu holds notices until a later reading shows room."""
    reading = _read_limit_reading()
    last_stop = max((result.at for result in results if result.stopped_at_limit), default=None)

    if reading is not None and reading.is_used_up:
        return _NoticeHold(True, reading.resets_at)
    elif last_stop is not None:
        return _NoticeHold(reading is None or reading.measured_at <= last_stop, None)
    else:
        return _NoticeHold(False, None)


def _read_limit_reading() -> _LimitReading | None:
    """Auxiliary: the usage panel's last reading, or None when it is missing, damaged, or older than a week."""
    try:
        content = _to_mapping(json.loads(_USAGE_LIMITS_FILE.read_text(encoding=_ENCODING)))

        return _build_limit_reading(content, datetime.now(timezone.utc))
    except (OSError, ValueError, ArithmeticError):
        return None


def _build_limit_reading(content: dict[str, Any], now: datetime) -> _LimitReading | None:
    """A weekly limit can stay used up for days with no reply to refresh the reading, so a week-old one still counts;
    the panel writes its time in milliseconds."""
    measured_at = content.get(_MEASURED_AT_KEY)
    limits = content.get(_LIMITS_KEY)

    if isinstance(measured_at, (int, float)) and isinstance(limits, list):
        return _build_recent_reading(measured_at / _MILLISECONDS_PER_SECOND, limits, now)
    else:
        return None


def _build_recent_reading(measured_at: float, limits: list[Any], now: datetime) -> _LimitReading | None:
    """A used-up limit without a readable reset still holds notices; a reset more than a week ahead cannot belong to a
    weekly limit, so it is read as damage rather than as a used-up limit."""
    age = now.timestamp() - measured_at
    latest_reset = now + timedelta(seconds=_LIMIT_RESET_MAX_AHEAD_SECONDS)
    used_up_resets = [_read_reset(limit) for limit in map(_to_mapping, limits) if _is_used_up(limit)]
    resets = [reset for reset in used_up_resets if reset is not None and now < reset <= latest_reset]
    is_used_up = bool(resets) or None in used_up_resets

    if -_CLOCK_SKEW_LIMIT_SECONDS <= age <= _LIMIT_READING_MAX_AGE_SECONDS:
        return _LimitReading(measured_at, is_used_up, max(resets) if resets else None)
    else:
        return None


def _read_reset(limit: dict[str, Any]) -> datetime | None:
    resets_at = limit.get(_RESETS_AT_KEY)

    return _parse_utc_time(resets_at) if isinstance(resets_at, str) else None


def _is_used_up(limit: dict[str, Any]) -> bool:
    percent = limit.get(_PERCENT_USED_KEY)

    return isinstance(percent, (int, float)) and percent >= _FULL_PERCENT


def _parse_utc_time(text: str) -> datetime | None:
    """Python 3.9 cannot read the "Z" the panel writes; a time without its zone is not compared."""
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))

        return parsed if parsed.tzinfo is not None else None
    except ValueError:
        return None


def _build_after_reset(resets_at: datetime | None) -> str:
    return f"{_AFTER_RESET}({resets_at.astimezone():{_SHORT_TIME_FORMAT}})" if resets_at is not None else _AFTER_RESET


def _recheck_failures(record: _ReviveRecord) -> None:
    """A tab slow to start under load may have started after its wait ended; opening it by hand again would double it."""
    for session_id, result in record.results.items():
        handle = _find_running_handle(session_id) if result.outcome == _Outcome.FAILED else ""

        if handle:
            record.results[session_id] = replace(result, outcome=_Outcome.OPENED, terminal_handle=handle, late=True)


def _skip_tabs(record: _ReviveRecord, tabs: Sequence[_Tab]) -> None:
    for tab in tabs:
        record.results[tab.session_id] = _TabResult(_Outcome.SKIPPED, time.time())
    (_STATE_DIRECTORY / _SKIP_NEXT_FILE).unlink()
    _save_revive_record(record)


def _build_headline(boot_time: datetime) -> str:
    return _BULLETIN_HEADLINE.format(boot_time=boot_time.strftime(_SHORT_TIME_FORMAT))


def _format_home_path(path: Path) -> str:
    """The path from the home folder, which names the same synced file on the Mac."""
    return f"~/{path.relative_to(_HOME)}" if path.is_relative_to(_HOME) else str(path)


def _escape_cell(text: str) -> str:
    return text.replace("|", "/")


def _describe_result(result: _TabResult) -> str:
    marks = [
        ", 숨은 탭" if result.in_background else "",
        f", {_STOPPED_AT_LIMIT_LABEL}" if result.stopped_at_limit else "",
        f", {_NOTICE_HELD_LABEL}" if _is_held(result) else "",
    ]
    label = _OUTCOME_LABELS[result.outcome] + "".join(marks)

    return f"{label}: {result.detail}" if result.detail else label


def _is_held(result: _TabResult) -> bool:
    return result.notice_held and result.outcome in _OPENED_OUTCOMES


def _build_limit_summary(record: _ReviveRecord, source: _Snapshot) -> str:
    """Empty when the usage limit neither stopped a tab nor held a notice."""
    tabs = {tab.session_id: tab for tab in source.tabs}
    stopped = [tabs[key] for key, result in record.results.items() if result.stopped_at_limit and key in tabs]
    held_count = sum(1 for result in record.results.values() if _is_held(result))
    titles = ", ".join(f"‹{_shorten_title(tab)}›" for tab in stopped[:_STOPPED_TITLES_SHOWN_COUNT])
    more = f" 외 {len(stopped) - _STOPPED_TITLES_SHOWN_COUNT}개" if len(stopped) > _STOPPED_TITLES_SHOWN_COUNT else ""
    parts = [
        f"{_STOPPED_AT_LIMIT_LABEL} {len(stopped)}개({titles}{more})" if stopped else "",
        f"{_NOTICE_HELD_LABEL} {held_count}개" if held_count else "",
    ]

    return " · ".join(part for part in parts if part)


def _list_limit_to_do(record: _ReviveRecord) -> list[str]:
    results = record.results.values()
    to_do = [
        _STOPPED_TO_DO if any(result.stopped_at_limit for result in results) else "",
        _HELD_TO_DO if any(_is_held(result) for result in results) else "",
    ]

    return [item for item in to_do if item]


def _build_report(
    record: _ReviveRecord,
    source: _Snapshot,
    boot_time: datetime,
    unopened: Sequence[_Tab],
    note: _LimitNote,
) -> str:
    tabs = {tab.session_id: tab for tab in source.tabs}
    rows = [
        f"| {_escape_cell(_build_tab_label(tabs[key]))} | {_describe_result(result)} | {tabs[key].terminal_handle} | "
        f"{result.terminal_handle or '-'} | {key} | {tabs[key].worktree_path} |"
        for key, result in record.results.items()
        if key in tabs
    ]
    unopened_rows = [
        f"| {_escape_cell(_build_tab_label(tab))} | 아직 안 열림(다음 부팅에 다시 시도) | {tab.terminal_handle} | - | "
        f"{tab.session_id} | {tab.worktree_path} |"
        for tab in unopened
    ]
    to_do = [f"- {item}" for item in note.report_to_do]
    lines = [
        f"# {_build_headline(boot_time)}",
        "",
        _count_results(record, len(unopened)),
        "",
        *([f"사용량 한도: {note.summary}", ""] if note.summary else []),
        "## 할 일",
        "",
        *to_do,
        "",
        "## 탭마다 옛 손잡이와 새 손잡이",
        "",
        "| 탭 | 결과 | 옛 손잡이 | 새 손잡이 | 대화 | 작업 폴더 |",
        "| --- | --- | --- | --- | --- | --- |",
        *rows,
        *unopened_rows,
        "",
        f"노트북에서 자세히: {_DETAIL_REFERENCE}",
        "",
    ]

    return "\n".join(lines)


def _count_results(record: _ReviveRecord, unopened_count: int) -> str:
    """Outcomes no tab had are left out, so the bulletin line stays within its length."""
    counts = Counter(result.outcome for result in record.results.values())
    parts = [f"{counts[outcome]}개 {label}" for outcome, label in _OUTCOME_LABELS.items() if counts[outcome]]
    unopened = [f"{unopened_count}개는 Orca 서버가 도중에 끊겨 못 엶(다음 부팅에 다시 시도)"] if unopened_count else []

    return ", ".join([*parts, *unopened])


def _write_report(
    record: _ReviveRecord,
    source: _Snapshot,
    boot_time: datetime,
    unopened: Sequence[_Tab],
    note: _LimitNote,
) -> str:
    """Auxiliary: the table masters need to message each reopened tab; where it went, or how to see it if not written."""
    try:
        name = f"{boot_time:{_REPORT_NAME_TIME_FORMAT}}-{record.boot_id[:_BOOT_ID_SHOWN_LENGTH]}{_REPORT_SUFFIX}"
        path = _BULLETIN_FILE.parent / _REPORT_DIRECTORY_NAME / name

        _write_durably(path, _build_report(record, source, boot_time, unopened, note))
        return _format_home_path(path)
    except OSError as error:
        print(f"Could not write the revive table: {error}", file=sys.stderr)
        return f"노트북에서 {_DETAIL_REFERENCE}"


def _append_bulletin(line: str) -> None:
    """Auxiliary: the masters read the bulletin; a failure to write it must not undo the reopened tabs.

    One entry is one line of the Markdown list, so the line is joined and starts on a line of its own.
    """
    try:
        existing = _BULLETIN_FILE.read_bytes() if _BULLETIN_FILE.is_file() else b""
        line_break = "\n" if existing and not existing.endswith(b"\n") else ""
        entry = f"{line_break}- {datetime.now():%Y-%m-%d %H:%M} · {' '.join(line.split())}\n"

        _BULLETIN_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _BULLETIN_FILE.open("a", encoding=_ENCODING) as bulletin:
            bulletin.write(entry)
            bulletin.flush()
            os.fsync(bulletin.fileno())
    except OSError as error:
        print(f"Could not add the bulletin line: {error}", file=sys.stderr)


def _finish_revive(record: _ReviveRecord, source: _Snapshot, boot_time: datetime, after_reset: str) -> int:
    """Report the revive; one cut short by the Orca server stays unfinished, so its failures are tried at the next boot.

    While the usage limit holds, a message to a reopened tab would stop it on the limit menu, so the masters wait.
    """
    unopened = _list_pending_tabs(source, record)
    note = _build_limit_note(record, source, after_reset)
    report = _write_report(record, source, boot_time, unopened, note)
    headline = _build_headline(boot_time)
    limit_line = _LIMIT_LINE.format(headline=headline, summary=note.summary, to_do="; ".join(note.menu_to_do))

    record.finished_at = None if unopened else time.time()
    _save_revive_record(record)
    _append_bulletin(
        f"{headline}: {_count_results(record, len(unopened))} · 표: {report} · 할 일: {note.message_to_do}"
    )
    if note.summary:
        _append_bulletin(limit_line)
    return 1 if unopened else 0


def _build_limit_note(record: _ReviveRecord, source: _Snapshot, after_reset: str) -> _LimitNote:
    summary = _build_limit_summary(record, source)
    menu_to_do = tuple(_list_limit_to_do(record))
    message_to_do = _LIMIT_MESSAGE_TO_DO.format(after_reset=after_reset)
    failed_tab_to_do = _FAILED_TAB_LIMIT_TO_DO.format(after_reset=after_reset)
    limit_report_to_do = (message_to_do, *menu_to_do, _OLD_TAB_TO_DO, failed_tab_to_do)
    report_to_do = (_FIRST_MESSAGE_TO_DO, _OLD_TAB_TO_DO, _FAILED_TAB_TO_DO)

    if summary:
        return _LimitNote(summary, message_to_do, menu_to_do, limit_report_to_do)
    else:
        return _LimitNote(summary, _MESSAGE_TO_DO, menu_to_do, report_to_do)


def _revive_tabs(timing: _Timing, boot_id_override: str) -> int:
    boot_id = boot_id_override or _read_boot_id()
    source_file = _find_source_file(boot_id)
    damaged_boots = _list_damaged_boots(boot_id, source_file)
    source = source_file.snapshot if source_file and not damaged_boots else None
    record = _read_revive_record(boot_id) or _ReviveRecord(boot_id, source.boot_id if source else "", time.time())
    pending = _list_pending_tabs(source, record)
    boot_time = _read_boot_time()
    deadline = time.monotonic() + timing.runtime_wait_limit
    damaged_names = ", ".join(damaged[:_BOOT_ID_SHOWN_LENGTH] for damaged in damaged_boots)

    if damaged_boots:
        _append_bulletin(
            f"{_build_headline(boot_time)} 멈춤: 직전 부팅의 탭 기록({damaged_names})을 읽을 수 없어, 더 오래된 기록으로 탭을 열지 않음 · 할 일: ai-config master는 노트북 탭을 직접 다시 열 것 · 자세히: {_DETAIL_REFERENCE}"
        )
        return 1
    elif source is None or not pending:
        print("Nothing to reopen.")
        return 0
    elif (_STATE_DIRECTORY / _SKIP_NEXT_FILE).exists():
        _skip_tabs(record, pending)
        print(f"Skipped {len(pending)} tabs, as the skip-next file asked.")
        return 0
    elif _wait_for_runtime(timing, deadline):
        time.sleep(timing.settle)
        hold = _decide_notice_hold(record.results.values())
        _mark_stopped_tabs(record, hold)
        _reopen_tabs(record, pending, timing, boot_time, deadline, hold)
        _recheck_failures(record)
        _mark_last_stopped_tabs(record, hold, timing)
        return _finish_revive(record, source, boot_time, _build_after_reset(hold.resets_at))
    else:
        _append_bulletin(
            f"{_build_headline(boot_time)} 실패: Orca 서버가 {timing.runtime_wait_limit / 3600:.0f}시간 동안 응답하지 않아 탭 {len(pending)}개를 열지 못함(다음 부팅에 다시 시도) · 할 일: ai-config master는 맥 Orca가 노트북에 붙는지 볼 것 · 자세히: {_DETAIL_REFERENCE}"
        )
        return 1


def _run_holding_revive_lock(action: Callable[[], int], holder: str, busy_message: str, busy_exit: int) -> int:
    """One opener at a time: a boot revive and a single reopen must not both open the same conversation. The holder is
    written in the lock file only once the lock is taken, so a busy opener does not erase it."""
    _STATE_DIRECTORY.mkdir(parents=True, exist_ok=True)
    with (_STATE_DIRECTORY / _LOCK_FILE).open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(busy_message, file=sys.stderr)
            return busy_exit
        else:
            lock.truncate(0)
            lock.write(holder)
            lock.flush()
            return action()


def _revive_with_lock(timing: _Timing, boot_id_override: str) -> int:
    return _run_holding_revive_lock(
        lambda: _revive_tabs(timing, boot_id_override),
        _REVIVE_HOLDER,
        "Another revive is running.",
        1,
    )


def _reopen_with_lock(options: argparse.Namespace) -> int:
    return _run_holding_revive_lock(lambda: _reopen_one(options), _REOPEN_HOLDER, _REOPEN_BUSY, _REOPEN_BUSY_EXIT)


def _reopen_one(options: argparse.Namespace) -> int:
    """A handle that several conversations used opens none, since a guess could open the wrong conversation."""
    candidates = _find_recorded_tabs(options.target)
    session_ids = sorted({tab.session_id for tab in candidates})

    if len(session_ids) > 1:
        print(_REOPEN_AMBIGUOUS, *session_ids, sep="\n", file=sys.stderr)
        return _REOPEN_NOT_OPENED_EXIT
    elif candidates:
        newest = _find_recorded_tabs(session_ids[0])[0]

        return _open_one_tab(_apply_overrides(newest, options))
    else:
        return _open_unrecorded_tab(options)


def _find_recorded_tabs(target: str) -> list[_Tab]:
    """Newest first: the conversation list, then every kept boot record, matched by conversation id or old handle."""
    entries = sorted(_read_catalog().values(), key=lambda entry: entry.updated_at, reverse=True)
    snapshot_tabs = [tab for snapshot in reversed(_list_snapshots()) for tab in snapshot.tabs]
    tabs = [*(entry.tab for entry in entries), *snapshot_tabs]

    return [tab for tab in tabs if target in (tab.session_id, tab.terminal_handle)]


def _apply_overrides(tab: _Tab, options: argparse.Namespace) -> _Tab:
    return replace(
        tab,
        bypass_permissions=tab.bypass_permissions if options.bypass is None else options.bypass,
        model=options.model or tab.model,
        effort=options.effort or tab.effort,
    )


def _open_unrecorded_tab(options: argparse.Namespace) -> int:
    """A conversation no record has, as on macOS or for a tab closed within two minutes: every option must be given."""
    given = {
        _CWD_OPTION: options.cwd,
        f"{_BYPASS_CHOICE_OPTION}/{_NO_BYPASS_OPTION}": options.bypass,
        _MODEL_OPTION: options.model,
        _EFFORT_OPTION: options.effort,
    }
    missing = [name for name, value in given.items() if value is None or value == ""]
    has_transcript = _has_transcript(options.target)
    tab = _Tab(
        session_id=options.target,
        worktree_id="",
        worktree_path=options.worktree or options.cwd or "",
        working_directory=options.cwd or "",
        terminal_handle="",
        title="",
        bypass_permissions=options.bypass is True,
        model=options.model or "",
        effort=options.effort or "",
    )

    if has_transcript and missing:
        print(_REOPEN_NOT_FOUND.format(missing=", ".join(missing)), file=sys.stderr)
        return _REOPEN_NOT_OPENED_EXIT
    elif has_transcript:
        return _open_one_tab(tab)
    else:
        print(_REOPEN_NO_TRANSCRIPT.format(session_id=tab.session_id), file=sys.stderr)
        return _REOPEN_NOT_OPENED_EXIT


def _open_one_tab(tab: _Tab) -> int:
    """A tab running without some of the wanted options is repaired; without /proc (macOS) its options cannot be read,
    so any running conversation is refused as before."""
    live = _find_live_tab(tab.session_id)
    running_handle = live.tab.terminal_handle if live is not None else ""

    if live is not None and _list_missing_options(tab, live.tab):
        return _report_reopen(
            tab, _repair_running_tab(tab, live.tab, _build_reopen_notice(tab, running_handle), _Timing())
        )
    elif running_handle or _is_conversation_running(tab.session_id):
        elsewhere = _RUNNING_OUTSIDE_TABS if _PROC_ROOT.is_dir() else _RUNNING_ELSEWHERE

        print(_REOPEN_RUNNING.format(where=running_handle or elsewhere), file=sys.stderr)
        return _REOPEN_RUNNING_EXIT
    elif _has_transcript(tab.session_id):
        return _report_reopen(tab, _open_tab(tab, _build_reopen_notice(tab, running_handle), _Timing()))
    else:
        print(_REOPEN_NO_TRANSCRIPT.format(session_id=tab.session_id), file=sys.stderr)
        return _REOPEN_NOT_OPENED_EXIT


def _build_reopen_notice(tab: _Tab, running_handle: str) -> str:
    return _REOPEN_NOTICE.format(old_handle=tab.terminal_handle or running_handle or _UNKNOWN_HANDLE)


def _report_reopen(tab: _Tab, result: _TabResult) -> int:
    if result.outcome in (_Outcome.OPENED, _Outcome.RESTARTED):
        known_handle = "" if result.terminal_handle == _UNKNOWN_HANDLE else result.terminal_handle

        _update_catalog([replace(tab, terminal_handle=known_handle)])
        print(result.terminal_handle)
        return 0
    else:
        print(_REOPEN_FAILED.format(detail=result.detail), file=sys.stderr)
        return _REOPEN_NOT_OPENED_EXIT


def _revive_reporting_errors(timing: _Timing, boot_id_override: str) -> int:
    """The revive runs unattended at boot, so an unexpected error must reach the bulletin rather than only the journal."""
    try:
        return _revive_with_lock(timing, boot_id_override)
    except Exception as error:
        _append_bulletin(
            f"노트북 재시작 뒤 탭 되살리기가 오류로 멈춤({type(error).__name__}: {str(error)[:_ERROR_TEXT_LIMIT]}) · 할 일: ai-config master는 노트북에서 journalctl --user -u {_REVIVE_UNIT}를 볼 것 · 자세히: {_DETAIL_REFERENCE}"
        )
        raise


def _show_planned_tabs(boot_id_override: str) -> int:
    """A dry run: reads the records only, takes no lock, and opens nothing, so it works beside a running revive."""
    boot_id = boot_id_override or _read_boot_id()
    record = _read_revive_record(boot_id)
    pending = _list_pending_tabs(_find_source_snapshot(boot_id), record)
    boot_time = _read_boot_time()
    hold = _decide_notice_hold(record.results.values() if record is not None else [])
    message = f"The Claude usage limit is used up: tabs open without the notice, {_build_after_reset(hold.resets_at)}."

    if hold.hold_notice and pending:
        print(message)
    for tab in pending:
        notice = "" if hold.hold_notice else _build_boot_notice(tab, boot_time)
        command = _build_claude_command(tab, notice)
        live = _find_live_tab(tab.session_id)
        missing = _list_missing_options(tab, live.tab) if live is not None else []

        if live is not None and missing:
            print(
                f"Would restart {_build_tab_label(tab)} ({live.tab.terminal_handle}, missing: {' '.join(missing)}): {command}"
            )
        elif live is not None:
            print(f"Already open: {_build_tab_label(tab)} ({live.tab.terminal_handle})")
        elif _is_conversation_running(tab.session_id):
            print(f"Already running outside the tabs: {_build_tab_label(tab)}")
        else:
            print(f"Would reopen {_build_tab_label(tab)} with {_build_worktree_selector(tab)}: {command}")
    if not pending:
        print("Nothing to reopen.")
    return 0


def _read_unit_states() -> dict[str, str]:
    states = {}

    for unit in (f"{_RECORD_UNIT}.timer", f"{_REVIVE_UNIT}.service"):
        completed = subprocess.run(
            [_SYSTEMCTL_COMMAND, _USER_OPTION, "is-enabled", unit],
            capture_output=True,
            text=True,
            check=False,
        )

        states[unit] = completed.stdout.strip() or completed.stderr.strip()
    return states


def _show_status() -> int:
    boot_id = _read_boot_id()
    current = next((snapshot for snapshot in _list_snapshots() if snapshot.boot_id == boot_id), None)
    source_file = _find_source_file(boot_id)
    record = _read_revive_record(boot_id)
    report = {
        "boot_id": boot_id,
        "units": _read_unit_states(),
        "recorded_tabs": [asdict(tab) for tab in current.tabs] if current else [],
        "earlier_boot": source_file.boot_id if source_file else None,
        "damaged_earlier_boots": _list_damaged_boots(boot_id, source_file),
        "revive": asdict(record) if record else None,
    }

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _run_systemctl(arguments: Sequence[str]) -> None:
    subprocess.run([_SYSTEMCTL_COMMAND, _USER_OPTION, *arguments], check=True)


def _disable_unit(unit: str) -> None:
    """Also stops it; disabling a unit already gone fails, and uninstalling twice must still remove the rest."""
    subprocess.run([_SYSTEMCTL_COMMAND, _USER_OPTION, "disable", "--now", unit], check=False)


def _install_units() -> int:
    if sys.platform.startswith("linux"):
        for name, content in _UNIT_FILES.items():
            target = _SYSTEMD_USER_DIRECTORY / name

            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding=_ENCODING)
        _run_systemctl(["daemon-reload"])
        _run_systemctl(["enable", "--now", f"{_RECORD_UNIT}.timer"])
        _run_systemctl(["enable", f"{_REVIVE_UNIT}.service"])
        print("Installed: the record timer runs every two minutes, and the revive runs at each boot.")
        return 0
    else:
        print("These are systemd units for Linux; nothing was installed on this computer.", file=sys.stderr)
        return 1


def _uninstall_units() -> int:
    _disable_unit(f"{_RECORD_UNIT}.timer")
    _disable_unit(f"{_REVIVE_UNIT}.service")
    for name in _UNIT_FILES:
        (_SYSTEMD_USER_DIRECTORY / name).unlink(missing_ok=True)
    _run_systemctl(["daemon-reload"])
    print(f"Removed the units; the records stay in {_STATE_DIRECTORY}.")
    return 0


def _build_timing(options: argparse.Namespace) -> _Timing:
    return _Timing(
        runtime_poll=options.runtime_poll_seconds,
        runtime_wait_limit=options.runtime_wait_seconds,
        settle=options.settle_seconds,
        launch_gap=options.launch_gap_seconds,
        load_wait_limit=options.load_wait_seconds,
    )


def _parse_arguments(arguments: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    commands = parser.add_subparsers(dest="command", required=True)
    revive = commands.add_parser(
        _Command.REVIVE.value, help="reopen the earlier boot's tabs once the Orca server answers"
    )

    commands.add_parser(_Command.RECORD.value, help="record the Claude tabs open now")
    commands.add_parser(_Command.STATUS.value, help="show the units, this boot's record, and its revive")
    _add_reopen_parser(commands.add_parser(_Command.REOPEN.value, help=_REOPEN_HELP))
    commands.add_parser(_Command.INSTALL_UNITS.value, help="install and enable the systemd user units (Linux)")
    commands.add_parser(_Command.UNINSTALL_UNITS.value, help="stop, disable, and remove the systemd user units")
    revive.add_argument("--dry-run", action="store_true", help="print what would reopen without waiting or opening")
    revive.add_argument("--boot-id", default="", help="treat this as the current boot (to try a dry run now)")
    revive.add_argument("--settle-seconds", type=float, default=_SETTLE_SECONDS)
    revive.add_argument("--launch-gap-seconds", type=float, default=_LAUNCH_GAP_SECONDS)
    revive.add_argument("--runtime-poll-seconds", type=float, default=_RUNTIME_POLL_SECONDS)
    revive.add_argument("--runtime-wait-seconds", type=float, default=_RUNTIME_WAIT_LIMIT_SECONDS)
    revive.add_argument("--load-wait-seconds", type=float, default=_LOAD_WAIT_LIMIT_SECONDS)
    return parser.parse_args(arguments)


def _add_reopen_parser(reopen: argparse.ArgumentParser) -> None:
    permission = reopen.add_mutually_exclusive_group()

    reopen.add_argument("target", help="the conversation id, or the tab's old terminal handle")
    reopen.add_argument(_MODEL_OPTION, help="open with this model instead of the recorded one")
    reopen.add_argument(_EFFORT_OPTION, help="open with this effort instead of the recorded one")
    reopen.add_argument(_CWD_OPTION, help="the folder the conversation ran in, needed when no record has it")
    reopen.add_argument(
        _WORKTREE_OPTION, help="the Orca workspace folder when it is not --cwd, for a conversation no record has"
    )
    permission.add_argument(
        _BYPASS_CHOICE_OPTION, dest="bypass", action="store_const", const=True, help="open in bypass mode"
    )
    permission.add_argument(_NO_BYPASS_OPTION, dest="bypass", action="store_const", const=False, help="open without it")


def _is_bypass(arguments: Sequence[str]) -> bool:
    is_bypass_mode = _read_option_value(arguments, _PERMISSION_MODE_OPTION) == _BYPASS_MODE

    return _BYPASS_OPTION in _list_options(arguments) or is_bypass_mode


def _is_orca_tab_process(process_directory: Path) -> bool:
    parent_directory = process_directory.parent / _read_stat_fields(process_directory)[1]

    return _ORCA_SHELL_MARK in _read_process_text(parent_directory, _COMMAND_LINE_FILE)


def _is_orca_server_running() -> bool:
    """Checked before asking the CLI, so polling does not start a Node process every time while the Mac is away."""
    return any(_is_orca_server_process(process_directory) for process_directory in _list_process_directories())


def _is_orca_server_process(process_directory: Path) -> bool:
    try:
        return _ORCA_SERVER_PATTERN.search(_read_process_text(process_directory, _COMMAND_LINE_FILE)) is not None
    except OSError:
        return False


def _is_conversation_running(session_id: str) -> bool:
    """Any Claude process given this conversation, also one outside the Orca tabs or not yet in its session file, and
    any whose session file names it, as one opened by a picker or with --resume=<id> does."""
    is_given = any(
        _is_claude_process_given(process_directory, session_id) for process_directory in _list_process_directories()
    )

    return is_given or _is_session_file_running(session_id)


def _is_session_file_running(session_id: str) -> bool:
    """A live Claude process wrote this conversation in its session file, however its arguments named it."""
    return any(
        session.get(_SESSION_ID_KEY) == session_id and _is_session_process_alive(session)
        for session in _list_session_files()
    )


def _list_session_files() -> list[dict[str, Any]]:
    """Only the .json files: the folder also holds key files, which this never reads."""
    directory = _CLAUDE_SESSIONS_DIRECTORY
    paths = sorted(directory.glob(f"*{_JSON_SUFFIX}")) if directory.is_dir() else []

    return [session for session in map(_read_session_file, paths) if session]


def _read_session_file(path: Path) -> dict[str, Any]:
    try:
        return _to_mapping(json.loads(path.read_text(encoding=_ENCODING)))
    except (OSError, ValueError):
        return {}


def _is_session_process_alive(session: dict[str, Any]) -> bool:
    """Matched by start time where /proc has it, since a session file outlives its process and the pid comes back."""
    process_id = str(session.get(_PROCESS_ID_KEY, ""))

    if process_id.isdigit() and int(process_id) > 0 and _PROC_ROOT.is_dir():
        return _is_same_process(_PROC_ROOT / process_id, session)
    elif process_id.isdigit() and int(process_id) > 0:
        return _is_process_alive(int(process_id))
    else:
        return False


def _is_same_process(process_directory: Path, session: dict[str, Any]) -> bool:
    try:
        return str(session.get(_PROCESS_START_KEY, "")) == _read_stat_fields(process_directory)[_START_TIME_FIELD]
    except (OSError, IndexError):
        return False


def _is_process_alive(process_id: int) -> bool:
    """A process this user may not signal belongs to another user, so it is not this user's Claude."""
    try:
        os.kill(process_id, 0)
    except (ProcessLookupError, PermissionError):
        return False
    else:
        return True


def _is_claude_process_given(process_directory: Path, session_id: str) -> bool:
    try:
        is_claude = _read_process_text(process_directory, _NAME_FILE).strip() == _CLAUDE_PROCESS_NAME

        return is_claude and session_id in _read_arguments(process_directory)
    except OSError:
        return False


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
