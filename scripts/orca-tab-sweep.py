#!/usr/bin/env python3
"""orca-tab-sweep.py — list the Orca tabs a coordinating session has to act on, here and on saved computers.

It only reads Orca. For this computer and each saved environment named, it runs `orca agent list`, `orca terminal
list`, and `orca worktree ps`, joins agents and terminals by pane on both sides, and sorts every pane: waiting on a
person (a blocked or waiting agent, an interrupted turn, a finished turn whose message asks, or a confirmation dialog
in the preview or on the screen), not known to be fine (anything not working recently or finished recently without
asking), finished and idle, a terminal with no agent, and a workspace with no live terminal. A coordinating session
learned a tab's state only from that tab's messages, and a tab stopped at a dialog cannot send one (user
correction, 2026-12-07). A list Orca cut short, a host it left out, or a command that failed names its environment
under "Could not read".

For this computer's Claude Code tabs it also reads each tab's conversation record, since Orca shows a turn an API error
ended (StopFailure) as done like any finished turn, and a tab cut off by a lost connection sat unnoticed for eight
hours (2026-12-15): such a tab is listed first. It keeps its own record of which terminal runs each conversation in
~/.local/state/orca-tab-sweep/ and notes a conversation that comes back after its tab closed, moves to a new terminal,
or runs in two tabs, with the Orca server's log lines from then, since closed tabs came back three or four times on
the laptop (2026-12-15) and nothing on the Mac watched for it. It never closes, opens, or types into a tab.

Usage:
    orca-tab-sweep.py [--environment <name>]... [--idle-minutes <n>] [--stale-minutes <n>] [--json]

Exit 0 when everything was read, 2 when some Orca list, this computer's Claude processes or conversation records, or
the sweep's own record could not be read or written.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any

from atomic_write import replace_file
from integration_commands import ENCODING, CommandError, read_process_variable
from integration_lock import LockTimeoutError, hold_file_lock

_ORCA_COMMAND = "orca"
LOCAL_ENVIRONMENT = "local"
_LIST_TIMEOUT_SECONDS = 90
_SCREEN_TIMEOUT_SECONDS = 30
_DEFAULT_IDLE_MINUTES = 30
_DEFAULT_STALE_MINUTES = 10
_MILLISECONDS_PER_MINUTE = 60_000
EXIT_PARTIAL = 2
_DETAIL_LIMIT = 120
_ROW_LIMIT = "100000"

_AGENTS = ("agent", "list", "--json")
_TERMINALS = ("terminal", "list", "--limit", _ROW_LIMIT, "--json")
_WORKTREES = ("worktree", "ps", "--limit", _ROW_LIMIT, "--json")
_SCREEN = ("terminal", "read", "--screen", "--json")
_LIST_KEYS = {_AGENTS: "agents", _TERMINALS: "terminals", _WORKTREES: "worktrees"}
_WAITING_STATES = frozenset({"blocked", "waiting"})
_DONE_STATE = "done"
_WORKING_STATE = "working"
_PANE_SEPARATOR = ":"
_QUESTION_MARKS = ("?", "\uff1f")
# Wording of a finished turn that waits on the user without a question mark; listing a tab for a look costs little.
_ASKING_WORDS = re.compile(
    r"답을 기다리|주세요|주시면|주실 수|let me know|should I|waiting (?:for|on) your? ", re.IGNORECASE
)
# Words of the confirmation dialogs Claude Code, Codex, and the guards show (Claude Code 2.1.337, Codex 0.163.0).
_DIALOG_WORDS = re.compile(
    r"Do you want to (?:proceed|make this edit|create|run)|requires confirmation|Allow (?:once|always)"
    r"|\u276f ?1\. Yes|Yes, and don't ask again|No, and tell Claude what to do differently"
    r"|Would you like to run the following command|Yes, proceed|\(y/n\)|Press Enter to continue",
)
_CONFIG_DIRECTORY_VARIABLE = "CLAUDE_CONFIG_DIR"
_CLAUDE_HOME = Path(os.environ.get(_CONFIG_DIRECTORY_VARIABLE) or "~/.claude").expanduser()
_SESSIONS_DIRECTORY = _CLAUDE_HOME / "sessions"
_PROJECTS_DIRECTORY = _CLAUDE_HOME / "projects"
_STATE_DIRECTORY = Path.home() / ".local" / "state" / "orca-tab-sweep"
_DAEMON_LOG = Path.home() / "Library" / "Application Support" / "orca" / "logs" / "daemon.log"
_CONVERSATIONS_FILE = "conversations.json"
_OBSERVATIONS_FILE = "observations.jsonl"
_LOCK_FILE = "lock"
_LOCK_WAIT_SECONDS = 10
_LOCK_POLL_SECONDS = 0.2
_FOLDER_MODE = 0o700
_FILE_MODE = 0o600
# Orca sets this in every process of a pane, as "<tabId>:<leafId>" (read from ps -E on the Mac, 2026-12-27).
_PANE_VARIABLE = "ORCA_AGENT_PANE"
_PS_PROGRAM = "/bin/ps"
_PS_ENVIRONMENT = {"TZ": "UTC", "LC_ALL": "C"}
_INTERACTIVE_KIND = "interactive"
_SESSION_ID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_TRANSCRIPT_SUFFIX = ".jsonl"
_TAIL_BYTES = 512 * 1024
_WIDE_TAIL_BYTES = 4 * 1024 * 1024
_DAEMON_TAIL_BYTES = 2 * 1024 * 1024
_DAEMON_LINE_LIMIT = 20
_SPAWN_WINDOW_MILLISECONDS = 5_000
_SERVER_MARGIN_MILLISECONDS = 60_000
_MILLISECONDS_PER_DAY = 24 * 60 * 60_000
# As long as this repository's settings keep conversations (cleanupPeriodDays), as the revive tool keeps them.
_KEEP_MILLISECONDS = 90 * _MILLISECONDS_PER_DAY
_SHOWN_OBSERVATIONS_MILLISECONDS = _MILLISECONDS_PER_DAY
_SIDE_ENTRY_FLAGS = ("isSidechain", "isMeta", "isVirtual")
_API_ERROR_FLAG = "isApiErrorMessage"
_TEXT_BLOCK = "text"
# How Claude Code 2.1 writes a command it runs itself and a shell line, as session_states.py reads them.
_LOCAL_COMMAND_MARKS = ("<command-name>", "<local-command-", "<bash-input>", "<bash-stdout>", "<bash-stderr>")
# Claude Code's usage-limit menu line, as the revive tool reads it.
_LIMIT_REACHED_WORDS = "limit reached"
_INFORMATIONAL_SUBTYPE = "informational"
_RATE_LIMIT_KIND = "rate_limit"
_UTC_SUFFIX = "Z"
_UTC_OFFSET = "+00:00"
_LINE_END = "\n"
_MILLISECONDS_PER_SECOND = 1000
_TYPE_KEY = "type"
_CONTENT_KEY = "content"
_EVENT_KEY = "event"
_CONVERSATIONS_KEY = "conversations"
_INSTANCES_KEY = "instances"
_LAST_SEEN_KEY = "last_seen"
_MISSING_SINCE_KEY = "missing_since"
_DOUBLED_KEY = "doubled"
_PTY_ID_KEY = "pty_id"
_OBSERVED_AT_KEY = "observed_at"
_OBSERVED_KEY = "observed"
_KIND_KEY = "kind"
_CONVERSATION_KEY = "conversation"
_TITLES_KEY = "titles"
_SESSION_ID_KEY = "sessionId"
_TIME_KEY = "ts"
_ERROR_KEY = "error"
_TEXT_KEY = "text"
_HANDLE_KEY = "handle"
_PROBLEM_KEY = "problem"
_PREVIOUS_INSTANCES_KEY = "previous_instances"
_LAST_SEEN_BEFORE_KEY = "last_seen_before"
_SERVER_LOG_KEY = "orca_server_log"
_ERROR_TEXT_LIMIT = 200
# The Orca server log fields an observation keeps (Orca 1.4.323 writes no command text in them, read 2026-12-27).
_SERVER_LOG_FIELDS = frozenset(
    {_TIME_KEY, _EVENT_KEY, _SESSION_ID_KEY, "declaredIntent", "decision", "cause", "code", "reason", "count", "pid"}
)


# str mix-ins rather than StrEnum, which needs Python 3.11: the macOS system Python that installs this is 3.9.
class _EntryType(str, Enum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"


class _ObservationKind(str, Enum):
    REOPENED = "reopened"
    DOUBLED = "doubled"
    DOUBLED_NOW = "doubled now"


class _ServerEvent(str, Enum):
    """Event names in the Orca server's log (Orca 1.4.323, read on the Mac 2026-12-27)."""

    SESSION_CREATED = "session-created"
    STARTUP_COMMAND_DELIVERY = "startup-command-delivery"
    SPAWN_ADMISSION = "spawn-admission"
    SESSION_EXITED = "session-exited"
    SESSION_KILLED = "session-killed"
    STARTUP = "startup"
    HANDOVER_IMPORTED = "handover-imported"


_TURN_ENTRIES = frozenset({_EntryType.USER, _EntryType.ASSISTANT})
_CREATED_EVENTS = frozenset({_ServerEvent.SESSION_CREATED})
_NEW_TERMINAL_EVENTS = frozenset({_ServerEvent.SESSION_CREATED, _ServerEvent.STARTUP_COMMAND_DELIVERY})
_ENDED_EVENTS = frozenset({_ServerEvent.SESSION_EXITED, _ServerEvent.SESSION_KILLED})
_SERVER_EVENTS = frozenset({_ServerEvent.STARTUP, _ServerEvent.HANDOVER_IMPORTED})


@dataclass(frozen=True)
class _Tab:
    environment: str
    handle: str
    title: str
    workspace_path: str
    state: str
    minutes_since_change: int | None
    detail: str


@dataclass(frozen=True)
class _Workspace:
    environment: str
    name: str
    repository: str
    path: str
    agents: list[str]


@dataclass
class _Sweep:
    stopped_by_error: list[_Tab] = field(default_factory=list)
    reopened_or_doubled: list[dict[str, Any]] = field(default_factory=list)
    needs_person: list[_Tab] = field(default_factory=list)
    unknown: list[_Tab] = field(default_factory=list)
    idle: list[_Tab] = field(default_factory=list)
    without_agent: list[_Tab] = field(default_factory=list)
    without_terminal: list[_Workspace] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)


@dataclass
class _Lists:
    agents: list[dict[str, Any]] = field(default_factory=list)
    terminals: list[dict[str, Any]] = field(default_factory=list)
    worktrees: list[dict[str, Any]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Pane:
    terminal: dict[str, Any] | None
    agent: dict[str, Any] | None


@dataclass(frozen=True)
class _Limits:
    now_milliseconds: float
    idle_minutes: int
    stale_minutes: int


@dataclass(frozen=True)
class _Conversation:
    session_id: str
    process_id: int
    started_at: float
    transcript: Path | None


@dataclass
class _ClaudeTabs:
    """This computer's Claude Code conversations by Orca pane; not whole when the process list could not be read."""

    by_pane: dict[str, list[_Conversation]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    is_whole: bool = True


@dataclass(frozen=True)
class _ErrorStop:
    text: str
    kind: str
    stopped_at: float | None


@dataclass(frozen=True)
class _Instance:
    pane: str
    handle: str
    pty_id: str
    title: str
    workspace: str


class _ListError(Exception):
    pass


class _RecordError(Exception):
    """The sweep's own record could not be read as written, so it is left as it is."""


def main(arguments: Sequence[str]) -> int:
    options = _parse_options(arguments)
    environments = [LOCAL_ENVIRONMENT, *(name for name in options.environment if name != LOCAL_ENVIRONMENT)]
    limits = _Limits(time.time() * _MILLISECONDS_PER_SECOND, options.idle_minutes, options.stale_minutes)
    sweep = _Sweep()

    with ThreadPoolExecutor(max_workers=len(environments)) as pool:
        for environment, lists in zip(environments, pool.map(_read_lists, environments)):
            claude = _read_claude_tabs() if environment == LOCAL_ENVIRONMENT else _ClaudeTabs()

            _add_environment(sweep, environment, lists, limits, claude)
            if environment == LOCAL_ENVIRONMENT:
                _add_conversation_observations(sweep, lists, claude, limits.now_milliseconds)
    print(json.dumps(asdict(sweep), ensure_ascii=False, indent=1) if options.json else _format_sweep(sweep))
    return EXIT_PARTIAL if sweep.unread else 0


def _parse_options(arguments: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="List Orca tabs that need a coordinating session's action.")
    parser.add_argument("--environment", action="append", default=[], help="a saved Orca environment besides this one")
    parser.add_argument("--idle-minutes", type=int, default=_DEFAULT_IDLE_MINUTES, help="finished this long is idle")
    parser.add_argument("--stale-minutes", type=int, default=_DEFAULT_STALE_MINUTES, help="working unchanged this long")
    parser.add_argument("--json", action="store_true", help="print the lists as JSON")
    return parser.parse_args(arguments)


def _read_lists(environment: str) -> _Lists:
    """Each list that could be read in full, and why any other could not."""
    with ThreadPoolExecutor(max_workers=len(_LIST_KEYS)) as pool:
        (agents, agent_problem), (terminals, terminal_problem), (worktrees, worktree_problem) = pool.map(
            lambda command: _read_list(command, environment), _LIST_KEYS
        )
    problems = [problem for problem in (agent_problem, terminal_problem, worktree_problem) if problem]

    return _Lists(agents, terminals, worktrees, [f"{environment}: {problem}" for problem in problems])


def _read_list(command: tuple[str, ...], environment: str) -> tuple[list[dict[str, Any]], str | None]:
    name = " ".join(command[:2])

    try:
        result = _run_orca(command, environment)
    except _ListError as error:
        return [], f"{name}: {error}"
    rows = result.get(_LIST_KEYS[command])
    omitted = (result.get("hostScope") or {}).get("omittedHostIds") or []

    if not isinstance(rows, list):
        return [], f"{name} gave no list"
    elif result.get("truncated") or omitted:
        return rows, f"{name} left rows out (cut short: {bool(result.get('truncated'))}, hosts not covered: {omitted})"
    else:
        return rows, None


def _run_orca(command: tuple[str, ...], environment: str, timeout: int = _LIST_TIMEOUT_SECONDS) -> dict[str, Any]:
    selector = () if environment == LOCAL_ENVIRONMENT else ("--environment", environment)

    try:
        completed = subprocess.run(
            [_ORCA_COMMAND, *command, *selector],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise _ListError(f"did not finish: {error}") from error
    return _read_result(completed)


def _read_result(completed: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    """Orca answers on standard output, its error included, and exits 1 on an error."""
    try:
        answer = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise _ListError(f"exited {completed.returncode} with no JSON: {completed.stderr.strip()[:200]}") from error
    if isinstance(answer, dict) and answer.get("ok") and isinstance(answer.get("result"), dict):
        result: dict[str, Any] = answer["result"]

        return result
    else:
        failure = answer.get("error") if isinstance(answer, dict) else None
        reason = failure.get("message") if isinstance(failure, dict) else None
        raise _ListError(f"exited {completed.returncode}: {reason or 'no result'}")


def _add_environment(sweep: _Sweep, environment: str, lists: _Lists, limits: _Limits, claude: _ClaudeTabs) -> None:
    sweep.unread.extend(lists.problems)
    sweep.unread.extend(claude.problems)
    for key, pane in _join_panes(environment, lists, sweep.unread).items():
        stop = _find_pane_error_stop(claude.by_pane.get(key, []), pane.agent or {}, sweep.unread)

        _add_pane(sweep, environment, pane, limits, stop)
    sweep.without_terminal.extend(_find_workspaces_without_terminal(environment, lists))


def _join_panes(environment: str, lists: _Lists, unread: list[str]) -> dict[str, _Pane]:
    """Every pane a terminal or an agent names, with the agent's rows from `agent list` and `worktree ps` merged;
    a row without a pane is named under unread and skipped, so it does not hide the other rows."""
    agents: dict[str, dict[str, Any]] = {}
    terminals: dict[str, dict[str, Any]] = {}
    nested = [agent for worktree in lists.worktrees for agent in worktree.get("agents") or []]

    for agent in [*nested, *lists.agents]:
        key = agent.get("paneKey") if isinstance(agent, dict) else None
        if isinstance(key, str):
            agents[key] = {**agents.get(key, {}), **agent}
        else:
            unread.append(f"{environment}: an agent row without a pane: {str(agent)[:_DETAIL_LIMIT]}")
    for terminal in lists.terminals:
        key = _make_pane_key(terminal) if isinstance(terminal, dict) else None
        if key:
            terminals[key] = terminal
        else:
            unread.append(f"{environment}: a terminal row without a pane: {str(terminal)[:_DETAIL_LIMIT]}")
    return {key: _Pane(terminals.get(key), agents.get(key)) for key in [*terminals, *agents]}


def _add_pane(sweep: _Sweep, environment: str, pane: _Pane, limits: _Limits, stop: _ErrorStop | None) -> None:
    tab = _make_tab(environment, pane, limits.now_milliseconds)
    agent = pane.agent or {}
    program_state = (agent.get("programStatus") or {}).get("state")
    minutes = tab.minutes_since_change

    if stop is not None:
        sweep.stopped_by_error.append(_make_stopped_tab(tab, stop, limits.now_milliseconds))
    elif pane.agent is None and pane.terminal is not None and not pane.terminal.get("agentIdentity"):
        sweep.without_agent.append(tab)
    elif (
        tab.state in _WAITING_STATES
        or program_state in _WAITING_STATES
        or agent.get("interrupted")
        or _DIALOG_WORDS.search(tab.detail)
        or (tab.state == _DONE_STATE and _is_asking(agent.get("lastAssistantMessage")))
    ):
        sweep.needs_person.append(tab)
    elif tab.state == _DONE_STATE and minutes is not None and minutes >= limits.idle_minutes:
        sweep.idle.append(tab)
    elif _is_known_fine(tab, limits):
        pass
    elif pane.terminal is not None and _shows_dialog(environment, tab.handle):
        sweep.needs_person.append(tab)
    else:
        sweep.unknown.append(tab)


def _is_known_fine(tab: _Tab, limits: _Limits) -> bool:
    """Finished recently without asking, or working with a change within the stale minutes."""
    minutes = tab.minutes_since_change

    return minutes is not None and (
        tab.state == _DONE_STATE or (tab.state == _WORKING_STATE and minutes < limits.stale_minutes)
    )


def _is_asking(message: object) -> bool:
    """Whether a finished turn's message asks the user anything, its question often coming first (reply rules)."""
    text = str(message or "")

    return bool(_ASKING_WORDS.search(text)) or any(mark in text for mark in _QUESTION_MARKS)


def _shows_dialog(environment: str, handle: str) -> bool:
    """Whether the terminal's rendered screen shows a confirmation dialog; a screen that cannot be read does not."""
    try:
        result = _run_orca((*_SCREEN, "--terminal", handle), environment, _SCREEN_TIMEOUT_SECONDS)
    except _ListError:
        return False
    lines = (result.get("terminal") or {}).get("tail") or []

    return bool(_DIALOG_WORDS.search("\n".join(str(line) for line in lines)))


def _read_claude_tabs() -> _ClaudeTabs:
    """Each Orca pane's Claude Code conversations: a process's pane comes from its environment, and its conversation
    from the session file Claude Code keeps for it, used only when the file's start time matches the process's, so a
    file a crashed process left behind is not read for another process that took its number."""
    tabs = _ClaudeTabs()

    try:
        panes = read_process_variable(_PANE_VARIABLE)
        starts = _read_process_starts(list(panes))
    except (CommandError, OSError) as error:
        tabs.problems.append(f"{LOCAL_ENVIRONMENT}: Claude processes: {error}")
        tabs.is_whole = False
    else:
        for process_id, pane in panes.items():
            conversation = _read_conversation(process_id, starts.get(process_id, ""), tabs)

            if conversation is not None:
                tabs.by_pane.setdefault(pane, []).append(conversation)
    return tabs


def _read_process_starts(process_ids: list[int]) -> dict[int, str]:
    """Each process's start as `ps` prints it in UTC, the form Claude Code writes as `procStart`; `ps` exits 1 when
    some process has ended and still lists the rest, and a failure that lists none is an error."""
    if process_ids:
        command = [_PS_PROGRAM, "-o", "pid=,lstart=", "-p", ",".join(str(number) for number in process_ids)]
        result = _run_utc_listing(command)
        starts = {}

        for line in result.stdout.split(_LINE_END):
            process_text, _, start = line.strip().partition(" ")

            if process_text.isdigit():
                starts[int(process_text)] = _collapse_spaces(start)
        if starts or result.returncode == 0:
            return starts
        else:
            reason = result.stderr.strip()[:_ERROR_TEXT_LIMIT]

            raise CommandError(f"`{' '.join(command)}` exited {result.returncode}: {reason}")
    else:
        return {}


def _run_utc_listing(command: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            env={**os.environ, **_PS_ENVIRONMENT},
            timeout=_SCREEN_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CommandError(f"`{' '.join(command)}` could not run: {error}") from error


def _read_conversation(process_id: int, start: str, tabs: _ClaudeTabs) -> _Conversation | None:
    """Most processes in a pane are shells with no session file; one that cannot be read makes the list not whole."""
    record = _read_session_file(_SESSIONS_DIRECTORY / f"{process_id}.json", tabs)
    session_id = record.get(_SESSION_ID_KEY)
    started_at = record.get("startedAt")

    if (
        start
        and record.get(_KIND_KEY) == _INTERACTIVE_KIND
        and _collapse_spaces(record.get("procStart")) == start
        and isinstance(session_id, str)
        and _SESSION_ID_PATTERN.match(session_id)
    ):
        started_milliseconds = float(started_at) if isinstance(started_at, (int, float)) else 0.0

        return _Conversation(session_id, process_id, started_milliseconds, _find_transcript(session_id, tabs))
    else:
        return None


def _read_session_file(path: Path, tabs: _ClaudeTabs) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding=ENCODING))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        tabs.problems.append(f"{LOCAL_ENVIRONMENT}: Claude session file {path.name}: {error}")
        tabs.is_whole = False
        return {}
    else:
        record: dict[str, Any] = value if isinstance(value, dict) else {}

        return record


def _collapse_spaces(value: object) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _find_transcript(session_id: str, tabs: _ClaudeTabs) -> Path | None:
    """The conversation's record; of copies in two project folders (a resume from another folder), the newest."""
    matches = []

    try:
        for path in _PROJECTS_DIRECTORY.glob(f"*/{session_id}{_TRANSCRIPT_SUFFIX}"):
            matches.append((path.stat().st_mtime, path))
    except OSError as error:
        tabs.problems.append(f"{LOCAL_ENVIRONMENT}: conversation records of {session_id}: {error}")
        return None
    else:
        return max(matches)[1] if matches else None


def _find_pane_error_stop(
    conversations: list[_Conversation],
    agent: dict[str, Any],
    unread: list[str],
) -> _ErrorStop | None:
    """Whether the conversation in front, the one started last when one runs inside another, ended its last turn on an
    API error; a working agent Orca saw change after the error has started a new turn its record has not shown yet."""
    front = max(conversations, key=lambda conversation: conversation.started_at) if conversations else None
    stop = _read_error_stop(front.transcript, unread) if front is not None and front.transcript is not None else None
    changed = agent.get("updatedAt")

    if (
        stop is not None
        and agent.get("state") == _WORKING_STATE
        and isinstance(changed, (int, float))
        and stop.stopped_at is not None
        and changed > stop.stopped_at
    ):
        return None
    else:
        return stop


def _read_error_stop(transcript: Path, unread: list[str]) -> _ErrorStop | None:
    try:
        last = _find_last_turn_entry(_read_tail_entries(transcript, _TAIL_BYTES))

        if last is None and transcript.stat().st_size > _TAIL_BYTES:
            last = _find_last_turn_entry(_read_tail_entries(transcript, _WIDE_TAIL_BYTES))
    except OSError as error:
        unread.append(f"{LOCAL_ENVIRONMENT}: conversation record {transcript.name}: {error}")
        return None
    else:
        return _make_error_stop(last) if last is not None else None


def _read_tail_entries(path: Path, size: int) -> list[dict[str, Any]]:
    """The JSON objects on the lines in the last `size` bytes, leaving out the first line when the read began inside
    it. Lines end only at a newline: JSON text may hold the other characters str.splitlines breaks at."""
    with path.open("rb") as handle:
        start = max(handle.seek(0, os.SEEK_END) - size, 0)

        handle.seek(start)
        lines = handle.read().decode(ENCODING, errors="replace").split(_LINE_END)
    whole_lines = lines[1:] if start > 0 else lines

    return [entry for entry in map(_parse_entry, whole_lines) if entry is not None]


def _parse_entry(line: str) -> dict[str, Any] | None:
    try:
        value = json.loads(line)
    except ValueError:
        return None
    else:
        entry: dict[str, Any] | None = value if isinstance(value, dict) else None

        return entry


def _find_last_turn_entry(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The last line of the main conversation that a person or the model wrote, or Claude Code's usage-limit line."""
    return next((entry for entry in reversed(entries) if _is_turn_entry(entry)), None)


def _is_turn_entry(entry: dict[str, Any]) -> bool:
    return (
        not any(entry.get(flag) for flag in _SIDE_ENTRY_FLAGS)
        and not _is_local_command(entry)
        and (entry.get(_TYPE_KEY) in _TURN_ENTRIES or _is_limit_line(entry))
    )


def _is_local_command(entry: dict[str, Any]) -> bool:
    """A command such as /usage that Claude Code answers itself is written as a user line but starts no turn."""
    texts = _read_entry_texts(entry)

    return (
        entry.get(_TYPE_KEY) == _EntryType.USER
        and bool(texts)
        and all(text.lstrip().startswith(_LOCAL_COMMAND_MARKS) for text in texts)
    )


def _is_limit_line(entry: dict[str, Any]) -> bool:
    content = entry.get(_CONTENT_KEY)

    return (
        entry.get(_TYPE_KEY) == _EntryType.SYSTEM
        and entry.get("subtype") == _INFORMATIONAL_SUBTYPE
        and isinstance(content, str)
        and _LIMIT_REACHED_WORDS in content.lower()
    )


def _make_error_stop(entry: dict[str, Any]) -> _ErrorStop | None:
    stopped_at = _parse_timestamp(entry.get("timestamp"))

    if entry.get(_TYPE_KEY) == _EntryType.ASSISTANT and entry.get(_API_ERROR_FLAG) is True:
        return _ErrorStop(" ".join(_read_entry_texts(entry)), str(entry.get(_ERROR_KEY) or ""), stopped_at)
    elif _is_limit_line(entry):
        return _ErrorStop(str(entry.get(_CONTENT_KEY)), _RATE_LIMIT_KIND, stopped_at)
    else:
        return None


def _read_entry_texts(entry: dict[str, Any]) -> list[str]:
    message = entry.get("message")
    content = message.get(_CONTENT_KEY) if isinstance(message, dict) else None
    blocks = content if isinstance(content, list) else []

    if isinstance(content, str):
        return [content]
    else:
        return [
            str(block.get(_TEXT_KEY, ""))
            for block in blocks
            if isinstance(block, dict) and block.get(_TYPE_KEY) == _TEXT_BLOCK
        ]


def _parse_timestamp(value: object) -> float | None:
    """Milliseconds from an ISO time; Python 3.9 reads no "Z" suffix, so it is written as the offset it stands for."""
    if isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value.replace(_UTC_SUFFIX, _UTC_OFFSET))
        except ValueError:
            return None
        else:
            return moment.timestamp() * _MILLISECONDS_PER_SECOND if moment.tzinfo is not None else None
    else:
        return None


def _make_stopped_tab(tab: _Tab, stop: _ErrorStop, now_milliseconds: float) -> _Tab:
    # clock-order: shown to a person; a stop that reads as later than now shows no minutes rather than a negative count
    minutes = (
        int((now_milliseconds - stop.stopped_at) // _MILLISECONDS_PER_MINUTE)
        if stop.stopped_at is not None and now_milliseconds >= stop.stopped_at
        else None
    )
    detail = f"{stop.kind or 'error'}: {' '.join(stop.text.split())}"

    return replace(tab, minutes_since_change=minutes, detail=detail[:_DETAIL_LIMIT])


def _add_conversation_observations(sweep: _Sweep, lists: _Lists, claude: _ClaudeTabs, now_milliseconds: float) -> None:
    """Record where each conversation runs and list what came back or runs twice, writing nothing when this
    computer's lists or processes were not read whole, since a part read would mark every unseen conversation as
    closed and the next sweep would note them all as reopened."""
    instances, unmatched = _collect_instances(lists, claude)

    if claude.is_whole and not lists.problems:
        _write_records(sweep, instances, unmatched, now_milliseconds)
    recent = _read_recent_observations(now_milliseconds, sweep.unread)
    noted = {entry.get(_CONVERSATION_KEY) for entry in recent if entry.get(_KIND_KEY) == _ObservationKind.DOUBLED}
    doubled_now = [
        _describe_conversation(_ObservationKind.DOUBLED_NOW, session_id, found, now_milliseconds)
        for session_id, found in sorted(instances.items())
        if _list_doubled_panes(found) and session_id not in noted
    ]

    sweep.reopened_or_doubled.extend([*recent, *doubled_now])


def _write_records(
    sweep: _Sweep,
    instances: dict[str, list[_Instance]],
    unmatched: set[str],
    now_milliseconds: float,
) -> None:
    lock = _STATE_DIRECTORY / _LOCK_FILE

    try:
        _STATE_DIRECTORY.mkdir(mode=_FOLDER_MODE, parents=True, exist_ok=True)
        _STATE_DIRECTORY.chmod(_FOLDER_MODE)
        os.close(os.open(lock, os.O_WRONLY | os.O_CREAT, _FILE_MODE))
        lock.chmod(_FILE_MODE)
        with hold_file_lock(lock, _LOCK_WAIT_SECONDS, _LOCK_POLL_SECONDS):
            _update_records(instances, unmatched, now_milliseconds)
    except LockTimeoutError:
        sweep.unread.append(f"{LOCAL_ENVIRONMENT}: another tab sweep held its record over {_LOCK_WAIT_SECONDS} seconds")
    except (OSError, _RecordError) as error:
        sweep.unread.append(f"{LOCAL_ENVIRONMENT}: the sweep's conversation record: {error}")


def _collect_instances(lists: _Lists, claude: _ClaudeTabs) -> tuple[dict[str, list[_Instance]], set[str]]:
    """Each conversation's places in a terminal Orca listed; a conversation whose pane Orca did not list, as when a tab
    opened or closed between the two reads, is returned apart and its record is left as it was."""
    terminals = {_make_pane_key(terminal): terminal for terminal in lists.terminals if isinstance(terminal, dict)}
    instances: dict[str, list[_Instance]] = {}
    unmatched: set[str] = set()

    for pane, conversations in claude.by_pane.items():
        terminal = terminals.get(pane) or {}
        pty_id = str(terminal.get("ptyId") or "")

        for conversation in conversations:
            if pty_id:
                instance = _Instance(
                    pane=pane,
                    handle=str(terminal.get(_HANDLE_KEY) or ""),
                    pty_id=pty_id,
                    title=str(terminal.get("title") or ""),
                    workspace=str(terminal.get("worktreePath") or ""),
                )

                instances.setdefault(conversation.session_id, []).append(instance)
            else:
                unmatched.add(conversation.session_id)
    return instances, unmatched - set(instances)


def _update_records(instances: dict[str, list[_Instance]], unmatched: set[str], now_milliseconds: float) -> None:
    """Observations are written before the record, so a stop between the two notes an event twice, never not at all."""
    records = _read_records()
    observations: list[dict[str, Any]] = []
    daemon = _DaemonLog()

    for session_id, found in instances.items():
        record = records.get(session_id) or {}
        doubled = _list_doubled_panes(found)

        observations.extend(_compare_record(session_id, found, doubled, record, now_milliseconds, daemon))
        records[session_id] = {
            _INSTANCES_KEY: _list_instance_records(found),
            _LAST_SEEN_KEY: now_milliseconds,
            _MISSING_SINCE_KEY: None,
            _DOUBLED_KEY: doubled,
        }
    for session_id in [key for key in records if key not in instances and key not in unmatched]:
        _mark_missing(records, session_id, now_milliseconds)
    _append_observations(observations)
    replace_file(_STATE_DIRECTORY / _CONVERSATIONS_FILE, json.dumps({_CONVERSATIONS_KEY: records}, ensure_ascii=False))


def _read_records() -> dict[str, Any]:
    path = _STATE_DIRECTORY / _CONVERSATIONS_FILE

    try:
        value = json.loads(path.read_text(encoding=ENCODING))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise _RecordError(f"{path} could not be read and was left as it is ({error})") from error
    else:
        records = value.get(_CONVERSATIONS_KEY) if isinstance(value, dict) else None

        if isinstance(records, dict) and all(_is_record(record) for record in records.values()):
            return records
        else:
            raise _RecordError(f"{path} holds a conversation list this tool did not write and was left as it is")


def _is_record(record: object) -> bool:
    return (
        isinstance(record, dict)
        and isinstance(record.get(_INSTANCES_KEY), list)
        and all(isinstance(item, dict) for item in record[_INSTANCES_KEY])
        and isinstance(record.get(_DOUBLED_KEY), list)
    )


def _mark_missing(records: dict[str, Any], session_id: str, now_milliseconds: float) -> None:
    """A conversation gone from every tab is marked once and loses its doubled panes, and is dropped after the keeping
    time; a clock that went back drops nothing."""
    record = records[session_id]
    last_seen = record.get(_LAST_SEEN_KEY)

    if isinstance(last_seen, (int, float)) and last_seen <= now_milliseconds - _KEEP_MILLISECONDS:
        del records[session_id]
    elif record.get(_MISSING_SINCE_KEY) is None:
        records[session_id] = {**record, _MISSING_SINCE_KEY: now_milliseconds, _DOUBLED_KEY: []}
    else:
        records[session_id] = record


def _compare_record(
    session_id: str,
    found: list[_Instance],
    doubled: list[str],
    record: dict[str, Any],
    now_milliseconds: float,
    daemon: _DaemonLog,
) -> list[dict[str, Any]]:
    """A conversation now running only in terminals it did not run in before came back, whether a sweep saw it gone or
    it closed and reopened between two sweeps; one resumed in the terminal it ran in, which stayed open, moved
    nothing. One in a new set of two or more panes runs twice."""
    before_terminals = _read_terminal_ids(record)
    terminals = {instance.pty_id for instance in found}
    kinds = [
        *([_ObservationKind.REOPENED] if before_terminals and not (terminals & before_terminals) else []),
        *([_ObservationKind.DOUBLED] if doubled and doubled != record.get(_DOUBLED_KEY) else []),
    ]
    server_lines = (
        daemon.pick_lines(
            terminals - before_terminals, before_terminals - terminals, _read_last_seen(record, now_milliseconds)
        )
        if kinds
        else []
    )

    return [_make_observation(kind, session_id, found, record, now_milliseconds, server_lines) for kind in kinds]


def _read_terminal_ids(record: dict[str, Any]) -> set[str]:
    """The terminals a record names; an entry without one, as written before the record had it, compares as unknown."""
    return {str(item.get(_PTY_ID_KEY)) for item in record.get(_INSTANCES_KEY) or [] if item.get(_PTY_ID_KEY)}


def _read_last_seen(record: dict[str, Any], now_milliseconds: float) -> float:
    last_seen = record.get(_LAST_SEEN_KEY)

    return float(last_seen) if isinstance(last_seen, (int, float)) else now_milliseconds


def _list_doubled_panes(found: list[_Instance]) -> list[str]:
    panes = sorted({instance.pane for instance in found})

    return panes if len(panes) > 1 else []


def _make_observation(
    kind: _ObservationKind,
    session_id: str,
    found: list[_Instance],
    record: dict[str, Any],
    now_milliseconds: float,
    server_lines: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        **_describe_conversation(kind, session_id, found, now_milliseconds),
        _PREVIOUS_INSTANCES_KEY: record.get(_INSTANCES_KEY) or [],
        _LAST_SEEN_BEFORE_KEY: _format_time(record.get(_LAST_SEEN_KEY)),
        _MISSING_SINCE_KEY: _format_time(record.get(_MISSING_SINCE_KEY)),
        _SERVER_LOG_KEY: server_lines,
    }


def _describe_conversation(
    kind: _ObservationKind,
    session_id: str,
    found: list[_Instance],
    now_milliseconds: float,
) -> dict[str, Any]:
    return {
        _OBSERVED_AT_KEY: now_milliseconds,
        _OBSERVED_KEY: _format_time(now_milliseconds),
        _KIND_KEY: kind,
        _CONVERSATION_KEY: session_id,
        _TITLES_KEY: sorted({instance.title for instance in found}),
        _INSTANCES_KEY: _list_instance_records(found),
    }


def _list_instance_records(found: list[_Instance]) -> list[dict[str, Any]]:
    return [asdict(instance) for instance in found]


def _append_observations(observations: list[dict[str, Any]]) -> None:
    if observations:
        path = _STATE_DIRECTORY / _OBSERVATIONS_FILE
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, _FILE_MODE)

        os.fchmod(descriptor, _FILE_MODE)
        with os.fdopen(descriptor, "a", encoding=ENCODING) as handle:
            handle.write("".join(json.dumps(item, ensure_ascii=False) + _LINE_END for item in observations))
            handle.flush()
            os.fsync(handle.fileno())


def _read_recent_observations(now_milliseconds: float, unread: list[str]) -> list[dict[str, Any]]:
    """The last day's observations, so a sweep another session ran first does not take them from the next one."""
    path = _STATE_DIRECTORY / _OBSERVATIONS_FILE

    try:
        entries = _read_tail_entries(path, _WIDE_TAIL_BYTES)
    except FileNotFoundError:
        return []
    except OSError as error:
        unread.append(f"{LOCAL_ENVIRONMENT}: the sweep's observations: {error}")
        return []
    else:
        return [entry for entry in entries if _is_recent(entry.get(_OBSERVED_AT_KEY), now_milliseconds)]


def _is_recent(moment: object, now_milliseconds: float) -> bool:
    return isinstance(moment, (int, float)) and now_milliseconds - _SHOWN_OBSERVATIONS_MILLISECONDS <= moment


def _format_time(value: object) -> str | None:
    """A time from the record, which a person may have edited; one no clock can show reads as none."""
    try:
        moment = (
            datetime.fromtimestamp(float(value) / _MILLISECONDS_PER_SECOND) if isinstance(value, (int, float)) else None
        )
    except (OverflowError, OSError, ValueError):
        return None
    else:
        return moment.astimezone().isoformat(timespec="seconds") if moment is not None else None


class _DaemonLog:
    """The Orca server's log on this computer, read once and only when an observation needs it."""

    def __init__(self) -> None:
        self._entries: list[dict[str, Any]] | None = None
        self._problem = ""

    def pick_lines(self, new_terminals: set[str], old_terminals: set[str], since: float) -> list[dict[str, Any]]:
        """Up to the limit, in this order: the new terminals' creation and start lines with the spawn admission just
        before each creation (a user resume or an automatic one), the old terminals' end lines, and the newest of the
        server's starts and handovers from a minute before the conversation was last seen; sorted by time."""
        entries = self._read_entries()
        created = [
            _read_entry_time(entry) for entry in entries if _is_terminal_event(entry, _CREATED_EVENTS, new_terminals)
        ]
        server = [entry for entry in entries if _is_server_event(entry, since - _SERVER_MARGIN_MILLISECONDS)]
        picked = [
            *(
                entry
                for entry in entries
                if entry.get(_EVENT_KEY) == _ServerEvent.SPAWN_ADMISSION and _is_just_before(entry, created)
            ),
            *(entry for entry in entries if _is_terminal_event(entry, _NEW_TERMINAL_EVENTS, new_terminals)),
            *(entry for entry in entries if _is_terminal_event(entry, _ENDED_EVENTS, old_terminals)),
            *reversed(server),
        ]
        kept = picked[:_DAEMON_LINE_LIMIT]

        if self._problem:
            return [{_PROBLEM_KEY: self._problem}]
        else:
            return [_keep_log_fields(entry) for entry in sorted(kept, key=lambda entry: _read_entry_time(entry) or 0.0)]

    def _read_entries(self) -> list[dict[str, Any]]:
        if self._entries is None:
            try:
                self._entries = _read_tail_entries(_DAEMON_LOG, _DAEMON_TAIL_BYTES)
            except OSError as error:
                self._entries = []
                self._problem = f"the Orca server log could not be read: {error}"
        return self._entries


def _keep_log_fields(entry: dict[str, Any]) -> dict[str, Any]:
    """Only the fields that tell what happened, so no later Orca field (a command's text, say) reaches the record."""
    return {key: value for key, value in entry.items() if key in _SERVER_LOG_FIELDS}


def _read_entry_time(entry: dict[str, Any]) -> float | None:
    return _parse_timestamp(entry.get(_TIME_KEY))


def _is_terminal_event(entry: dict[str, Any], events: frozenset[_ServerEvent], terminals: set[str]) -> bool:
    return entry.get(_EVENT_KEY) in events and entry.get(_SESSION_ID_KEY) in terminals


def _is_server_event(entry: dict[str, Any], since: float) -> bool:
    moment = _read_entry_time(entry)

    return entry.get(_EVENT_KEY) in _SERVER_EVENTS and moment is not None and moment >= since


def _is_just_before(entry: dict[str, Any], created: list[float | None]) -> bool:
    moment = _read_entry_time(entry)

    return moment is not None and any(
        other is not None and 0 <= other - moment <= _SPAWN_WINDOW_MILLISECONDS for other in created
    )


def _make_tab(environment: str, pane: _Pane, now_milliseconds: float) -> _Tab:
    terminal = pane.terminal or {}
    agent = pane.agent or {}
    changed: object = agent.get("updatedAt") or terminal.get("lastOutputAt")
    # clock-order: shown to a person and compared with minutes they chose; a step back reads as a recent change
    minutes = (
        int((now_milliseconds - changed) // _MILLISECONDS_PER_MINUTE) if isinstance(changed, (int, float)) else None
    )
    detail = terminal.get("preview") or agent.get("lastAssistantMessage") or ""

    return _Tab(
        environment=environment,
        handle=terminal.get("handle") or agent.get("address") or "",
        title=terminal.get("title") or agent.get("title") or agent.get("conversationName") or "",
        workspace_path=terminal.get("worktreePath") or agent.get("workspace") or "",
        state=agent.get("state", ""),
        minutes_since_change=minutes,
        detail=" ".join(str(detail).split())[-_DETAIL_LIMIT:],
    )


def _make_pane_key(terminal: dict[str, Any]) -> str | None:
    tab_id, leaf_id = terminal.get("tabId"), terminal.get("leafId")

    return f"{tab_id}{_PANE_SEPARATOR}{leaf_id}" if tab_id and leaf_id else None


def _find_workspaces_without_terminal(environment: str, lists: _Lists) -> list[_Workspace]:
    open_workspaces = {terminal.get("worktreeId") for terminal in lists.terminals}

    return [
        _Workspace(
            environment=environment,
            name=worktree.get("displayName", ""),
            repository=worktree.get("repo", ""),
            path=worktree.get("path", ""),
            agents=[agent.get("conversationName") or "" for agent in worktree.get("agents") or []],
        )
        for worktree in lists.worktrees
        if not worktree.get("isArchived") and worktree.get("worktreeId") not in open_workspaces
    ]


def _format_sweep(sweep: _Sweep) -> str:
    sections = [
        (
            "Turn ended by an error (check before resending; a usage limit waits for its reset)",
            _format_tabs(sweep.stopped_by_error),
        ),
        (
            "Reopened or doubled conversations (observation; ask the tab's starter before closing)",
            [_format_observation(entry) for entry in sweep.reopened_or_doubled],
        ),
        ("Waiting on a person (dialog, blocked, interrupted, or asked)", _format_tabs(sweep.needs_person)),
        ("Not known to be fine (silent, not reported, or unmatched)", _format_tabs(sweep.unknown)),
        ("Finished and idle", _format_tabs(sweep.idle)),
        ("Terminals with no agent", _format_tabs(sweep.without_agent)),
        ("Workspaces with no live terminal", [_format_workspace(workspace) for workspace in sweep.without_terminal]),
        ("Could not read", sweep.unread),
    ]

    return "\n".join(
        f"{title} ({len(lines)}):\n" + "".join(f"  {line}\n" for line in lines) for title, lines in sections
    )


def _format_tabs(tabs: list[_Tab]) -> list[str]:
    return [
        f"[{tab.environment}] {tab.title} · {tab.state or '-'} · {_format_age(tab)} · {tab.handle} · "
        f"{tab.workspace_path} · {tab.detail}"
        for tab in tabs
    ]


def _format_age(tab: _Tab) -> str:
    return "?" if tab.minutes_since_change is None else f"{tab.minutes_since_change}m"


def _format_observation(entry: dict[str, Any]) -> str:
    """A line of the observations file, which another tool or a person may have changed, is read defensively."""
    instances = _as_list(entry.get(_INSTANCES_KEY))
    handles = ", ".join(
        str(item.get(_HANDLE_KEY) or item.get("pane") or "") for item in instances if isinstance(item, dict)
    )
    titles = ", ".join(str(title) for title in _as_list(entry.get(_TITLES_KEY)))
    observed, kind, conversation = (entry.get(key) for key in (_OBSERVED_KEY, _KIND_KEY, _CONVERSATION_KEY))

    return f"[{observed}] {kind} · {titles} · {conversation} · {handles}"


def _as_list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _format_workspace(workspace: _Workspace) -> str:
    agents = f" · {', '.join(workspace.agents)}" if workspace.agents else ""

    return f"[{workspace.environment}] {workspace.repository}/{workspace.name} · {workspace.path}{agents}"


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
