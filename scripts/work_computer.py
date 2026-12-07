"""Measure the computers a new session can open on and pick one, with a one-line load for the starter.

The user's direction (2026-12-06 21:5x, 설정 관리 마스터): "원격을 주로 두되 모자라면 작업에 지장이 없도록 양쪽
자원을 가능하면 모두 활용하는거지". A new session opens on the remote work computer unless that computer reads short
or cannot be reached and the main computer has room, under the limits of the reviewed report
compute-placement-2026-12-06.md: memory pressure normal, no swapping since a logged reading, on power, lid open, no
thermal warning, and no task session open there. The main computer reads the remote one over ssh by running
work-computer.py --read there, so both computers read themselves with the same code. A computer whose settings file
names no remote computer reads itself and always picks itself. A value that cannot be read never counts as room on
the main computer, nor as a shortage on the remote one, since using the main computer is the exception.

The shell guard calls judge_starts with the Claude starts in Orca of one command line (plan-work-computer-tool v2,
2026-12-07). It never refuses or asks because the measurement failed: the user dropped asking before starts on
2026-11-29, so a failure gives the starter a line instead, an exception to the guard's rule that not knowing refuses.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any

READING_VERSION = 1
REASON_VARIABLE = "WORK_COMPUTER_REASON"
READ_OPTION = "--read"
SETTINGS_NAME = "work-computer.json"
CONFIG_DIRECTORY_VARIABLE = "CLAUDE_CONFIG_DIR"
DEFAULT_CONFIG_DIRECTORY = "~/.claude"
DEFAULT_LOG_FILE = "~/Documents/claude-work-data/ai-config/work-computer/placements.jsonl"
REMOTE_COMMAND = "python3 ~/.claude/scripts/work-computer.py " + READ_OPTION
CPU_WAIT_LIMIT_PERCENT = 50.0
MEMORY_FLOOR_BYTES = 4 * 1024**3
MAIN_SESSION_LIMIT = 1
NORMAL_PRESSURE = 1
SWAP_WINDOW_MIN_SECONDS = 60.0
SWAP_WINDOW_MAX_SECONDS = 1800.0
RETRY_SECONDS = 180.0
RECENT_START_SECONDS = 600.0
LOG_TAIL_BYTES = 65536
COMMAND_TIMEOUT_SECONDS = 3.0
ORCA_TIMEOUT_SECONDS = 6.0
SSH_TIMEOUT_SECONDS = 8.0
SSH_CONNECT_SECONDS = 4
LINUX = "linux"
MAC = "darwin"
GIB = 1024**3
_PRESSURE_FILE = Path("/proc/pressure/cpu")
_MEMORY_FILE = Path("/proc/meminfo")
_CPU_WAIT = re.compile(r"^some\b.*\bavg60=([0-9.]+)", re.MULTILINE)
_MEMORY_AVAILABLE = re.compile(r"^MemAvailable:\s+(\d+)\s+kB", re.MULTILINE)
_SWAPOUTS = re.compile(r"^Swapouts:\s+(\d+)\.", re.MULTILINE)
_LID = re.compile(r'"AppleClamshellState"\s*=\s*(Yes|No)')
_POWER_SOURCE = re.compile(r"Now drawing from '([^']+)'")
_SPEED_LIMIT = re.compile(r"CPU_Speed_Limit\s*=\s*(\d+)")
_AC_POWER = "AC Power"
_LID_OPEN = "No"
_NO_THERMAL_WARNING = "No thermal warning level has been recorded"
_THERMAL_WARNING_WORDS = "thermal warning level"
_FULL_SPEED = 100
_PRESSURE_UNKNOWN = "메모리 압력 모름"
_PRESSURE_NAMES = {1: "보통", 2: "경고", 4: "위험"}
_DEFAULT_THIS_LABEL = "이 컴퓨터"
_REMOTE_KEY = "remote"
_LABEL_KEY = "label"
_ENFORCE_KEY = "enforce"
_LOG_KEY = "log"
_SSH_HOST_KEY = "ssh_host"
_ENVIRONMENT_KEY = "orca_environment"
_VERSION_KEY = "version"
_CLAUDE_AGENT = "claude"
_LOCAL_HOST = "local"
_GIT_FILE = ".git"
_AT_KEY = "at"
_TIME_KEY = "time"
_PICKED_KEY = "picked"
_TARGET_KEY = "target"
_REASON_KEY = "reason"
_REFUSED_KEY = "refused"
_RAN_KEY = "ran"
_LINE_KEY = "line"
_THIS_KEY = "this"
_REMOTE_ERROR_KEY = "remote_error"
_RETRY_OF_KEY = "retry_of"
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S%z"
_TERMINAL_PLACE_KEY = "executionHostId"
_TERMINAL_FOLDER_KEY = "worktreePath"
_TERMINAL_AGENT_KEY = "agentIdentity"
FAILURE_LINE = "열 곳 도구가 재지 못했습니다({error}). 부하를 모르는 채 엽니다."
_RETRY_NOTE = " (3분 안의 다시 시도라 다시 재지 않음)"


class Computer(str, Enum):
    THIS = "this"
    REMOTE = "remote"


@dataclass(frozen=True)
class RemoteComputer:
    label: str
    ssh_host: str
    orca_environment: str


@dataclass(frozen=True)
class Settings:
    """This computer's settings file: its label, the remote computer it may open sessions on, and where to log."""

    this_label: str = _DEFAULT_THIS_LABEL
    remote: RemoteComputer | None = None
    enforce: bool = True
    log_file: str = DEFAULT_LOG_FILE


@dataclass(frozen=True)
class Reading:
    """One computer's values at one moment; None is a value it could not read."""

    system: str
    read_at: float
    version: int = READING_VERSION
    load: float | None = None
    threads: int | None = None
    cpu_wait_percent: float | None = None
    memory_available_bytes: int | None = None
    pressure_level: int | None = None
    swapouts: int | None = None
    swapping: bool | None = None
    swap_window_seconds: float | None = None
    on_power: bool | None = None
    lid_open: bool | None = None
    thermal_warning: bool | None = None
    task_sessions: int | None = None


@dataclass(frozen=True)
class Placement:
    """Where a new session opens (None: nowhere until the remote computer is fixed), and the line that says why."""

    computer: Computer | None
    line: str
    this: Reading
    remote: Reading | None = None
    remote_error: str = ""


@dataclass(frozen=True)
class Measurement:
    """Both computers' readings for one command line; `this.task_sessions` is the tabs Orca lists."""

    this: Reading
    remote: Reading | None
    remote_error: str
    recent_main_starts: int


@dataclass(frozen=True)
class StartRequest:
    target: Computer | None
    reason: str
    makes_worktree: bool


@dataclass(frozen=True)
class StartJudgment:
    refuses: bool
    line: str
    picked: Computer | None = None


class SettingsError(Exception):
    """The settings file exists but cannot be used."""


def read_settings(path: Path | None = None) -> Settings:
    full_path = path if path is not None else _find_settings_path()

    if full_path.exists():
        return _parse_settings(full_path.read_text(encoding="utf-8"), full_path)
    else:
        return Settings()


def _find_settings_path() -> Path:
    folder = os.environ.get(CONFIG_DIRECTORY_VARIABLE) or DEFAULT_CONFIG_DIRECTORY

    return Path(os.path.expanduser(folder)) / SETTINGS_NAME


def find_target(settings: Settings, environment: str | None) -> Computer | None:
    """The computer an Orca start names: none or `local` is this one, the remote's saved name is the remote, and any
    other name, id, or pairing code is one this tool does not know."""
    if environment is None or environment == _LOCAL_HOST:
        return Computer.THIS
    elif settings.remote is not None and environment == settings.remote.orca_environment:
        return Computer.REMOTE
    else:
        return None


def judge_starts(settings: Settings, requests: list[StartRequest]) -> list[StartJudgment]:
    """Measure once for a command line's starts, decide each, and log them; any failure gives a line and never
    refuses."""
    try:
        return _judge_starts(settings, requests)
    except Exception as error:
        line = FAILURE_LINE.format(error=f"{type(error).__name__}: {error}")

        return [StartJudgment(False, line) for _ in requests]


def place_session(settings: Settings) -> Placement:
    """Where a session would open now, for the command-line tool."""
    entries = read_log_tail(_find_log_path(settings)) if settings.remote is not None else []

    return decide(settings, measure(settings, entries))


def measure(settings: Settings, entries: list[dict[str, Any]]) -> Measurement:
    """Read this computer and the remote one at the same time; `entries` is the log's end, read once per line."""
    is_main = settings.remote is not None
    now = time.time()

    with ThreadPoolExecutor(max_workers=2) as pool:
        remote_future = pool.submit(_read_remote, settings.remote) if settings.remote is not None else None
        this = read_this_computer(is_main, _find_previous_reading(entries, now) if is_main else None)
        remote, remote_error = remote_future.result() if remote_future is not None else (None, "")
    return Measurement(this, remote, remote_error, _count_recent_main_starts(entries, now))


def decide(settings: Settings, measurement: Measurement, pending_main_starts: int = 0) -> Placement:
    """Pick a computer; `pending_main_starts` counts starts onto this computer earlier in the same line."""
    if settings.remote is None:
        this = measurement.this

        line = f"{settings.this_label}: {_describe_reading(this)} → {_describe_short(this)}"

        return Placement(Computer.THIS, line, this)
    else:
        sessions = _add_sessions(measurement.this.task_sessions, measurement.recent_main_starts, pending_main_starts)
        this = replace(measurement.this, task_sessions=sessions)

        return _decide_with_remote(settings, settings.remote, this, measurement.remote, measurement.remote_error)


def read_this_computer(is_main: bool = False, previous: Reading | None = None) -> Reading:
    """This computer's values; only the main computer reads what decides its room (swapping, power, lid, sessions)."""
    load, threads = _read_load()
    base = Reading(system=sys.platform, read_at=time.time(), load=load, threads=threads)

    if sys.platform == MAC:
        return _read_mac(base, is_main, previous)
    elif sys.platform.startswith(LINUX):
        return _read_linux(replace(base, system=LINUX), is_main)
    else:
        return base


def reading_to_json(reading: Reading) -> str:
    return json.dumps(asdict(reading), ensure_ascii=False)


def reading_from_mapping(values: dict[str, Any]) -> Reading:
    known = {name: values[name] for name in Reading.__dataclass_fields__ if name in values}

    return Reading(**known)


def read_log_tail(log_path: Path) -> list[dict[str, Any]]:
    """The log's last entries, read from its end only, skipping a line cut by the read or written badly."""
    try:
        with log_path.open("rb") as log:
            log.seek(0, os.SEEK_END)
            log.seek(max(0, log.tell() - LOG_TAIL_BYTES))
            lines = log.read().decode("utf-8", errors="replace").splitlines()
        return [entry for entry in (_parse_log_line(line) for line in lines) if entry is not None]
    except OSError:
        return []


def parse_linux_pressure(text: str) -> float | None:
    match = _CPU_WAIT.search(text)

    return float(match.group(1)) if match else None


def parse_linux_memory(text: str) -> int | None:
    match = _MEMORY_AVAILABLE.search(text)

    return int(match.group(1)) * 1024 if match else None


def parse_swapouts(text: str) -> int | None:
    match = _SWAPOUTS.search(text)

    return int(match.group(1)) if match else None


def parse_power(text: str) -> bool | None:
    match = _POWER_SOURCE.search(text)

    return match.group(1) == _AC_POWER if match else None


def parse_lid(text: str) -> bool | None:
    """A Mac without a lid shows no clamshell state, so it reads as unknown and never has room."""
    match = _LID.search(text)

    return match.group(1) == _LID_OPEN if match else None


def parse_thermal_warning(text: str) -> bool | None:
    """`pmset -g therm` notes that no warning level was recorded, or prints the level and the CPU speed limit."""
    speed = _SPEED_LIMIT.search(text)

    if speed is not None and int(speed.group(1)) < _FULL_SPEED:
        return True
    elif _NO_THERMAL_WARNING in text:
        return False
    elif _THERMAL_WARNING_WORDS in text.lower():
        return True
    else:
        return None


def parse_pressure_level(text: str) -> int | None:
    stripped = text.strip()

    return int(stripped) if stripped.isdigit() else None


def compare_swapouts(
    current: int | None,
    previous: Reading | None,
    now: float,
) -> tuple[bool | None, float | None]:
    """Whether the count of pages swapped out grew since a reading one to thirty minutes old; a count that fell, as
    after a restart, or no such reading leaves it unknown."""
    if current is not None and previous is not None and previous.swapouts is not None:
        age = now - previous.read_at
        is_usable = _is_swap_window(age) and current >= previous.swapouts

        return (current > previous.swapouts, age) if is_usable else (None, None)
    else:
        return None, None


def count_task_sessions(terminals: list[Any]) -> int | None:
    """Claude tabs on this computer whose folder is a linked Git worktree, the folders `orca worktree create` makes for
    task sessions, since coordinating sessions work in an original checkout; a tab record without its place or folder
    makes the count unknown. A shell tab has no agent field at all (Orca 1.4.283, seen 2026-12-07)."""
    if all(_is_terminal_record(terminal) for terminal in terminals):
        return sum(1 for terminal in terminals if _is_task_session(terminal))
    else:
        return None


def _judge_starts(settings: Settings, requests: list[StartRequest]) -> list[StartJudgment]:
    """A refusal of the line's other start stops this one too, so each start is logged as run only when none is
    refused; another hook may still stop the line, which the count of recent starts cannot see."""
    log_path = _find_log_path(settings)
    entries = read_log_tail(log_path) if settings.remote is not None else []
    now = time.time()
    measurement: Measurement | None = None
    judgments: list[StartJudgment] = []
    records: list[dict[str, Any]] = []
    pending_main_starts = 0

    for request in requests:
        retry = _find_retry(entries, request.target, now) if settings.remote is not None else None

        if retry is not None:
            judgment = StartJudgment(False, str(retry.get(_LINE_KEY, "")) + _RETRY_NOTE, request.target)

            records.append({**_make_record_head(request, judgment, now), _RETRY_OF_KEY: retry.get(_AT_KEY)})
        else:
            measurement = measurement if measurement is not None else measure(settings, entries)
            placement = decide(settings, measurement, pending_main_starts)
            judgment = StartJudgment(_refuses(settings, request, placement), placement.line, placement.computer)

            records.append({**_make_record_head(request, judgment, now), **_make_readings(placement)})
        if request.target == Computer.THIS and not judgment.refuses:
            pending_main_starts += 1
        judgments.append(judgment)
    if settings.remote is not None:
        _log_records(log_path, records, not any(judgment.refuses for judgment in judgments))
    return judgments


def _refuses(settings: Settings, request: StartRequest, placement: Placement) -> bool:
    is_unreasoned_worktree = request.makes_worktree and not request.reason

    return settings.enforce and is_unreasoned_worktree and _is_off_pick(placement, request.target)


def _is_off_pick(placement: Placement, target: Computer | None) -> bool:
    """A start names a computer the tool did not pick; one aimed at an unreachable remote passes, since Orca reaches it
    by another route than ssh."""
    is_unreachable_remote = target == Computer.REMOTE and placement.remote is None

    return target is not None and target != placement.computer and not is_unreachable_remote


def _make_record_head(request: StartRequest, judgment: StartJudgment, now: float) -> dict[str, Any]:
    return {
        _AT_KEY: time.strftime(_TIME_FORMAT, time.localtime(now)),
        _TIME_KEY: now,
        _PICKED_KEY: _name_computer(judgment.picked),
        _TARGET_KEY: _name_computer(request.target),
        _REASON_KEY: request.reason,
        _REFUSED_KEY: judgment.refuses,
        _LINE_KEY: judgment.line,
    }


def _make_readings(placement: Placement) -> dict[str, Any]:
    return {
        _THIS_KEY: asdict(placement.this),
        _REMOTE_KEY: asdict(placement.remote) if placement.remote is not None else None,
        _REMOTE_ERROR_KEY: placement.remote_error,
    }


def _name_computer(computer: Computer | None) -> str | None:
    return computer.value if computer is not None else None


def _log_records(log_path: Path, records: list[dict[str, Any]], ran: bool) -> None:
    """Keep each decision with its readings, for the review of the limits on 2026-12-13; logging never fails a start."""
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as log:
            log.write("".join(json.dumps({**record, _RAN_KEY: ran}, ensure_ascii=False) + "\n" for record in records))
    except (OSError, TypeError, ValueError) as error:
        print(f"work-computer: 기록을 남기지 못했습니다({error})", file=sys.stderr)


def _find_log_path(settings: Settings) -> Path:
    return Path(os.path.expanduser(settings.log_file))


def _find_previous_reading(entries: list[dict[str, Any]], now: float) -> Reading | None:
    """The newest logged reading of this computer that is one to thirty minutes old, to tell whether it swapped since;
    a newer one is skipped rather than leaving the answer unknown."""
    readings = [reading_from_mapping(entry[_THIS_KEY]) for entry in entries if _is_own_entry(entry)]
    usable = [
        reading for reading in readings if isinstance(reading.swapouts, int) and _is_swap_window(now - reading.read_at)
    ]

    return usable[-1] if usable else None


def _count_recent_main_starts(entries: list[dict[str, Any]], now: float) -> int:
    """Starts this computer let run onto itself in the last ten minutes, which Orca's tab list may not show yet."""
    return sum(1 for entry in entries if _is_recent_main_start(entry, now))


def _find_retry(entries: list[dict[str, Any]], target: Computer | None, now: float) -> dict[str, Any] | None:
    """A refusal in the last three minutes that picked the remote computer this start now names; a start onto this
    computer is measured again, since its tab limit may have filled meanwhile."""
    matches = [entry for entry in entries if _is_retry_of(entry, target, now)]

    return matches[-1] if matches else None


def _is_own_entry(entry: dict[str, Any]) -> bool:
    """A logged reading of this system whose time can be compared; a damaged entry is skipped, not raised."""
    this = entry.get(_THIS_KEY)

    if isinstance(this, dict):
        return this.get("system") == sys.platform and isinstance(this.get("read_at"), (int, float))
    else:
        return False


def _is_swap_window(age: float) -> bool:
    return SWAP_WINDOW_MIN_SECONDS <= age <= SWAP_WINDOW_MAX_SECONDS


def _is_recent_main_start(entry: dict[str, Any], now: float) -> bool:
    started_at = entry.get(_TIME_KEY)
    is_recent = isinstance(started_at, (int, float)) and 0 <= now - started_at <= RECENT_START_SECONDS

    return is_recent and entry.get(_TARGET_KEY) == Computer.THIS.value and entry.get(_RAN_KEY) is True


def _is_retry_of(entry: dict[str, Any], target: Computer | None, now: float) -> bool:
    refused_at = entry.get(_TIME_KEY)
    is_recent = isinstance(refused_at, (int, float)) and 0 <= now - refused_at <= RETRY_SECONDS
    is_remote_pick = target == Computer.REMOTE and entry.get(_PICKED_KEY) == Computer.REMOTE.value

    return is_recent and is_remote_pick and entry.get(_REFUSED_KEY) is True


def _parse_log_line(line: str) -> dict[str, Any] | None:
    try:
        entry = json.loads(line)
        return entry if isinstance(entry, dict) else None
    except ValueError:
        return None


def _add_sessions(listed: int | None, recent: int, pending: int) -> int | None:
    """Tabs Orca lists with the starts earlier in the same line, or the starts logged in the last ten minutes when
    more; the log does not hold the same line's earlier starts yet, so they are not counted twice."""
    return max(listed + pending, recent) if listed is not None else None


def _decide_with_remote(
    settings: Settings,
    remote_computer: RemoteComputer,
    this: Reading,
    remote: Reading | None,
    remote_error: str,
) -> Placement:
    this_room = _describe_room(this)
    this_state = "여유 없음(" + ", ".join(this_room) + ")" if this_room else "여유 있음"
    this_line = f"{settings.this_label}: {_describe_reading(this)} → {this_state}"

    if remote is None:
        remote_part = f"{remote_computer.label}: 닿지 않음({remote_error}), 먼저 고칠 고장"
        computer = None if this_room else Computer.THIS
    else:
        remote_part = f"{remote_computer.label}: {_describe_reading(remote)} → {_describe_remote(remote)}"
        computer = Computer.THIS if _is_short(remote) and not this_room else Computer.REMOTE
    target = _describe_target(computer, settings.this_label, remote_computer.label)

    return Placement(computer, f"열 곳: {target} · {remote_part} · {this_line}", this, remote, remote_error)


def _describe_room(reading: Reading) -> list[str]:
    """Why the main computer has no room for a task session, or nothing when it has; an unread value is a reason."""
    if reading.system == MAC:
        return [*_list_mac_shortfalls(reading), *_list_session_shortfalls(reading)]
    else:
        return [*_list_short_reasons(reading), *_list_unread_linux(reading), *_list_session_shortfalls(reading)]


def _is_short(reading: Reading) -> bool:
    return bool(_list_short_reasons(reading))


def _describe_reading(reading: Reading) -> str:
    if reading.system == MAC:
        parts = [_describe_load(reading), *_describe_mac_values(reading)]
    else:
        parts = [_describe_load(reading), *_describe_linux_values(reading)]
    return ", ".join(part for part in parts if part)


def _read_remote(remote: RemoteComputer) -> tuple[Reading | None, str]:
    """The remote computer's own reading over ssh, or None with what went wrong."""
    arguments = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={SSH_CONNECT_SECONDS}",
        remote.ssh_host,
        REMOTE_COMMAND,
    ]

    try:
        result = subprocess.run(arguments, capture_output=True, text=True, timeout=SSH_TIMEOUT_SECONDS, check=False)
        return _parse_remote_answer(result)
    except (OSError, subprocess.SubprocessError) as error:
        return None, f"ssh 실패({type(error).__name__})"


def _describe_target(computer: Computer | None, this_label: str, remote_label: str) -> str:
    if computer == Computer.THIS:
        return this_label
    elif computer == Computer.REMOTE:
        return remote_label
    else:
        return f"없음({remote_label}에 닿지 않고 {this_label}도 여유 없음)"


def _describe_remote(reading: Reading) -> str:
    unread = _list_unread_linux(reading)
    version_note = [] if reading.version == READING_VERSION else [f"도구 판 {reading.version}, 이쪽 {READING_VERSION}"]
    notes = [*unread, *version_note]
    state = _describe_short(reading)

    return f"{state}; {', '.join(notes)}" if notes else state


def _describe_short(reading: Reading) -> str:
    reasons = _list_short_reasons(reading)

    return "모자람(" + ", ".join(reasons) + ")" if reasons else "여유 있음"


def _list_short_reasons(reading: Reading) -> list[str]:
    """A computer is short when tasks wait for its CPU or its free memory runs low, as read; an unread value is not."""
    reasons = []

    if reading.cpu_wait_percent is not None and reading.cpu_wait_percent >= CPU_WAIT_LIMIT_PERCENT:
        reasons.append(f"CPU 기다림 {reading.cpu_wait_percent:.0f}% ≥ {CPU_WAIT_LIMIT_PERCENT:.0f}%")
    if reading.memory_available_bytes is not None and reading.memory_available_bytes < MEMORY_FLOOR_BYTES:
        reasons.append(f"남은 메모리 {reading.memory_available_bytes / GIB:.1f}GB < {MEMORY_FLOOR_BYTES // GIB}GB")
    return reasons


def _list_unread_linux(reading: Reading) -> list[str]:
    names = [("CPU 기다림", reading.cpu_wait_percent), ("남은 메모리", reading.memory_available_bytes)]

    return [f"{name} 모름" for name, value in names if value is None]


def _list_mac_shortfalls(reading: Reading) -> list[str]:
    checks: list[tuple[bool | None, str, str]] = [
        (_is_pressure_normal(reading.pressure_level), _describe_pressure(reading.pressure_level), _PRESSURE_UNKNOWN),
        (_negate(reading.swapping), "메모리 밀려남 있음", "밀려남 모름"),
        (reading.on_power, "배터리 사용", "전원 모름"),
        (reading.lid_open, "덮개 닫힘", "덮개 모름"),
        (_negate(reading.thermal_warning), "발열 경고", "발열 모름"),
    ]

    return [unknown if passed is None else failed for passed, failed, unknown in checks if passed is not True]


def _list_session_shortfalls(reading: Reading) -> list[str]:
    if reading.task_sessions is None:
        return ["작업 탭 수 모름"]
    elif reading.task_sessions >= MAIN_SESSION_LIMIT:
        return [f"작업 탭 {reading.task_sessions}개(한도 {MAIN_SESSION_LIMIT})"]
    else:
        return []


def _is_pressure_normal(level: int | None) -> bool | None:
    return None if level is None else level == NORMAL_PRESSURE


def _negate(value: bool | None) -> bool | None:
    return None if value is None else not value


def _describe_pressure(level: int | None) -> str:
    if level is None:
        return _PRESSURE_UNKNOWN
    else:
        return f"메모리 압력 {_PRESSURE_NAMES.get(level, str(level))}"


def _describe_load(reading: Reading) -> str:
    if reading.load is not None and reading.threads:
        return f"코어당 부하 {reading.load / reading.threads:.1f}({reading.load:.0f}/{reading.threads})"
    else:
        return "부하 모름"


def _describe_linux_values(reading: Reading) -> list[str]:
    wait = f"CPU 기다림 {reading.cpu_wait_percent:.0f}%" if reading.cpu_wait_percent is not None else ""
    memory = (
        f"남은 메모리 {reading.memory_available_bytes / GIB:.0f}GB"
        if reading.memory_available_bytes is not None
        else ""
    )

    return [wait, memory, _describe_sessions(reading)]


def _describe_mac_values(reading: Reading) -> list[str]:
    power = _describe_flag(reading.on_power, "전원 연결", "배터리")
    lid = _describe_flag(reading.lid_open, "덮개 열림", "덮개 닫힘")

    return [_describe_pressure(reading.pressure_level), power, lid, _describe_sessions(reading)]


def _describe_sessions(reading: Reading) -> str:
    return f"작업 탭 {reading.task_sessions}개" if reading.task_sessions is not None else ""


def _describe_flag(value: bool | None, when_true: str, when_false: str) -> str:
    if value is None:
        return ""
    elif value:
        return when_true
    else:
        return when_false


def _read_load() -> tuple[float | None, int | None]:
    try:
        return os.getloadavg()[0], os.cpu_count()
    except (OSError, AttributeError):
        return None, os.cpu_count()


def _read_linux(base: Reading, is_main: bool) -> Reading:
    sessions = _read_task_sessions() if is_main else None

    return replace(
        base,
        cpu_wait_percent=parse_linux_pressure(_read_text_file(_PRESSURE_FILE)),
        memory_available_bytes=parse_linux_memory(_read_text_file(_MEMORY_FILE)),
        task_sessions=sessions,
    )


def _read_mac(base: Reading, is_main: bool, previous: Reading | None) -> Reading:
    """The macOS values, each from its own command run at the same time."""
    pressure = parse_pressure_level(_run_text(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"]))

    if is_main:
        return _read_mac_room(replace(base, pressure_level=pressure), previous)
    else:
        return replace(base, pressure_level=pressure)


def _read_mac_room(base: Reading, previous: Reading | None) -> Reading:
    with ThreadPoolExecutor(max_workers=5) as pool:
        swap = pool.submit(_run_text, ["vm_stat"])
        power = pool.submit(_run_text, ["pmset", "-g", "batt"])
        lid = pool.submit(_run_text, ["ioreg", "-r", "-k", "AppleClamshellState", "-d", "1"])
        thermal = pool.submit(_run_text, ["pmset", "-g", "therm"])
        sessions = pool.submit(_read_task_sessions)
        swapouts = parse_swapouts(swap.result())
        swapping, window = compare_swapouts(swapouts, previous, base.read_at)

        return replace(
            base,
            swapouts=swapouts,
            swapping=swapping,
            swap_window_seconds=window,
            on_power=parse_power(power.result()),
            lid_open=parse_lid(lid.result()),
            thermal_warning=parse_thermal_warning(thermal.result()),
            task_sessions=sessions.result(),
        )


def _read_task_sessions() -> int | None:
    try:
        result = subprocess.run(
            ["orca", "terminal", "list", "--json"],
            capture_output=True,
            text=True,
            timeout=ORCA_TIMEOUT_SECONDS,
            check=False,
        )
        terminals = json.loads(result.stdout)["result"]["terminals"] if result.returncode == 0 else None

        return count_task_sessions(terminals) if isinstance(terminals, list) else None
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None


def _is_terminal_record(terminal: Any) -> bool:
    return isinstance(terminal, dict) and _TERMINAL_PLACE_KEY in terminal and _TERMINAL_FOLDER_KEY in terminal


def _is_task_session(terminal: dict[str, Any]) -> bool:
    folder = terminal[_TERMINAL_FOLDER_KEY]
    is_claude = terminal.get(_TERMINAL_AGENT_KEY) == _CLAUDE_AGENT
    is_claude_here = is_claude and terminal[_TERMINAL_PLACE_KEY] == _LOCAL_HOST

    return is_claude_here and isinstance(folder, str) and bool(folder) and (Path(folder) / _GIT_FILE).is_file()


def _run_text(arguments: list[str]) -> str:
    """A reading command's output, or "" when it cannot run, so the value reads as unknown."""
    try:
        result = subprocess.run(
            arguments,
            capture_output=True,
            text=True,
            timeout=COMMAND_TIMEOUT_SECONDS,
            check=False,
        )

        return result.stdout if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _read_text_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _parse_remote_answer(result: subprocess.CompletedProcess[str]) -> tuple[Reading | None, str]:
    if result.returncode == 0:
        return _parse_remote_reading(result.stdout)
    else:
        detail = (result.stderr.strip().splitlines() or [f"종료 번호 {result.returncode}"])[-1]

        return None, f"ssh 실패: {detail[:120]}"


def _parse_remote_reading(text: str) -> tuple[Reading | None, str]:
    try:
        values = json.loads(text)

        return (reading_from_mapping(values), "") if isinstance(values, dict) else (None, "읽은 값이 JSON이 아님")
    except (ValueError, TypeError) as error:
        return None, f"읽은 값을 풀지 못함({type(error).__name__})"


def _parse_settings(text: str, path: Path) -> Settings:
    try:
        return _build_settings(json.loads(text))
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise SettingsError(f"{path}을 읽지 못했습니다({type(error).__name__}: {error})") from error


def _build_settings(values: dict[str, Any]) -> Settings:
    remote_values = values.get(_REMOTE_KEY)
    remote = (
        RemoteComputer(
            label=str(remote_values[_LABEL_KEY]),
            ssh_host=str(remote_values[_SSH_HOST_KEY]),
            orca_environment=str(remote_values[_ENVIRONMENT_KEY]),
        )
        if isinstance(remote_values, dict)
        else None
    )

    return Settings(
        this_label=str(values.get(_LABEL_KEY, _DEFAULT_THIS_LABEL)),
        remote=remote,
        enforce=values.get(_ENFORCE_KEY, True) is not False,
        log_file=str(values.get(_LOG_KEY, DEFAULT_LOG_FILE)),
    )
