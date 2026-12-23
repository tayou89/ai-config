#!/usr/bin/env python3
"""Start this repository's scheduled jobs on macOS in Orca terminal tabs, at their time, once per period.

A job launchd(8) starts directly cannot read the Desktop or Documents folders, where the knowledge vault and the notes
live, without widening macOS's privacy settings for every job of that kind. launchd therefore only keeps the time: it
runs "start", which opens an Orca tab, and the job runs in the tab with the folder access Orca already has, as the
morning decision report's Orca automation does (tested 2026-12-17 10:32, plan-new-mac-schedules.md v2). "start" runs at
the job's time, at login, and once on waking when the time passed during sleep; it runs the latest scheduled time not
yet started, so a Mac that was off catches up once, and waits while Orca is closed or an earlier run still goes. Each
tab holds a kernel lock while its job runs, so a run that stopped with the Mac or Orca is told from one still going and
reported once. Enabling is per computer, by hand, so a second computer never runs the vault's check twice.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Generator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path

import launch_agents
from atomic_write import replace_file
from launch_agents import CalendarTime

_HOME = Path.home()
_STATE_ROOT = Path(os.environ.get("AI_CONFIG_JOBS_STATE", _HOME / ".local/state/ai-config-jobs"))
_LOG_ROOT = Path(os.environ.get("AI_CONFIG_JOBS_LOGS", _HOME / "Library/Logs/ai-config"))
_SCRIPTS_DIRECTORY = Path(os.environ.get("AI_CONFIG_JOBS_SCRIPTS", _HOME / ".claude/scripts"))
_BULLETIN_FILE = Path(
    os.environ.get(
        "AI_CONFIG_JOBS_BULLETIN", _HOME / "Library/Application Support/Claude/side-session-notes/bulletin.md"
    ),
)
_CAFFEINATE_COMMAND = os.environ.get("AI_CONFIG_JOBS_CAFFEINATE", "/usr/bin/caffeinate")
_RETRY_SECONDS = float(os.environ.get("AI_CONFIG_JOBS_RETRY_SECONDS", "300"))
_RETRY_LIMIT = int(os.environ.get("AI_CONFIG_JOBS_RETRY_LIMIT", "144"))
_ORCA_SECONDS = 60
# A tab Orca opened writes its record within seconds; one still marked opening after this never started its job.
_OPENING_GRACE = timedelta(minutes=10)
_PYTHON_OPTIONS = ("-E", "-s")
_SCRIPT_NAME = "scheduled-jobs.py"
_ORCA_DIRECTORY_VARIABLE = "ORCA_CLI_BIN_DIR"
_TERMINAL_HANDLE_VARIABLE = "ORCA_TERMINAL_HANDLE"
_ORCA_COMMAND = "orca"
_JOB_LOCK_FILE = "job.lock"
_TAB_LOCK_FILE = "tab.lock"
_IN_TAB_FILE = "in-tab.json"
_REHEARSAL_FILE = "rehearse-next"
_CUT_PENDING_FILE = "cut-pending"
_STARTED_PREFIX = "started-"
_GAVE_UP_PREFIX = "gave-up-"
_RESULT_PREFIX = "result-"
_CUT_PREFIX = "cut-"
_DISABLED_PREFIX = "disabled-"
_JSON_SUFFIX = ".json"
_SLOT_FORMAT = "%Y%m%dT%H%M"
_MINUTE_FORMAT = "%Y-%m-%d %H:%M"
_STAMP_FORMAT = "%Y%m%d%H%M%S"
_STATE_KEY = "state"
_SLOT_KEY = "slot"
_MODE_KEY = "mode"
_OPENED_AT_KEY = "opened_at"
_STARTED_AT_KEY = "started_at"
_ENDED_AT_KEY = "ended_at"
_EXIT_KEY = "exit"
_STARTED_AT_OPTION = "--started-at"
_ORCA_OPTION = "--orca"
_MODE_OPTION = "--mode"
_LOCK_SETTLE_ATTEMPTS = 25
_LOCK_SETTLE_SECONDS = 0.2
_ENABLED_MARK = "skipped when enabled"
_ENCODING = "utf-8"
_LOG_TAIL_LINES = 5


class _Command(str, Enum):
    START = "start"
    TAB_ENTRY = "tab-entry"
    ENABLE = "enable"
    DISABLE = "disable"
    RUN_NOW = "run-now"
    REHEARSE = "rehearse"
    STATUS = "status"


class _TabState(str, Enum):
    OPENING = "opening"
    RUNNING = "running"


class _Mode(str, Enum):
    """What a tab runs; every text form uses .value, since str() of a mixed-in enum differs between Python versions."""

    RUN = "run"
    REHEARSAL = "rehearsal"
    CUT_REPORT = "cut-report"


@dataclass(frozen=True)
class _Job:
    name: str
    label: str
    tab_title: str
    workspace: Path
    runner: tuple[str, ...]
    start_time: CalendarTime
    rehearsal_option: str | None
    cut_report: tuple[str, ...] | None

    @property
    def state_folder(self) -> Path:
        return _STATE_ROOT / self.name

    @property
    def log_file(self) -> Path:
        return _LOG_ROOT / f"{self.name}.log"

    @property
    def record_file(self) -> Path:
        return self.state_folder / _IN_TAB_FILE

    @property
    def tab_lock_file(self) -> Path:
        return self.state_folder / _TAB_LOCK_FILE

    def find_due(self) -> datetime:
        return _find_due_time(self.start_time, datetime.now())


_JOBS = {
    job.name: job
    for job in (
        _Job(
            name="vault-weekly",
            label="보관함 주간 점검",
            tab_title="vault weekly check",
            workspace=_HOME / "Desktop/project/second-brain",
            runner=("vault-weekly.py", "run"),
            start_time=CalendarTime(hour=9, minute=0, weekday=1),
            rehearsal_option="--rehearsal",
            cut_report=("vault-weekly.py", "report-interrupted"),
        ),
        _Job(
            name="notes-snapshot",
            label="노트 날마다 사본",
            tab_title="notes daily copy",
            workspace=_HOME,
            runner=("notes-snapshot.py",),
            start_time=CalendarTime(hour=12, minute=0),
            rehearsal_option=None,
            cut_report=None,
        ),
    )
}


class _JobError(Exception):
    """A step that cannot go on, said in words the person running it can act on."""


def main(arguments: Sequence[str] | None = None) -> int:
    parsed = _make_parser().parse_args(arguments)

    try:
        if parsed.command == _Command.STATUS.value:
            _print_status([_JOBS[parsed.job]] if parsed.job else list(_JOBS.values()))
            return 0
        else:
            return _run_job_command(parsed, _JOBS[parsed.job])
    except (_JobError, OSError) as error:
        print(f"멈춤: {error}", file=sys.stderr)
        return 1


def _run_job_command(parsed: argparse.Namespace, job: _Job) -> int:
    command = _Command(parsed.command)

    if command == _Command.START:
        return _start_job(job, Path(parsed.orca))
    elif command == _Command.TAB_ENTRY:
        return _run_in_tab(job, parsed.slot, _Mode(parsed.mode), Path(parsed.orca))
    elif command == _Command.ENABLE:
        _enable_job(job, parsed.catch_up)
        return 0
    elif command == _Command.DISABLE:
        _disable_job(job)
        return 0
    elif command == _Command.RUN_NOW:
        _run_now(job)
        return 0
    else:
        _rehearse(job)
        return 0


def _make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Start this repository's scheduled jobs in Orca tabs.")
    commands = parser.add_subparsers(dest="command", required=True)
    names = sorted(_JOBS)
    enable = commands.add_parser(_Command.ENABLE.value, help="register the job's launchd agent on this computer")
    start = commands.add_parser(_Command.START.value, help="what launchd runs: open a tab for the job when it is due")
    tab_entry = commands.add_parser(_Command.TAB_ENTRY.value, help="what the tab runs")
    status = commands.add_parser(_Command.STATUS.value, help="each job's agent, last runs, and log")

    enable.add_argument("job", choices=names)
    enable.add_argument("--catch-up", action="store_true", help="also run the period already due")
    for name in (_Command.DISABLE.value, _Command.RUN_NOW.value, _Command.REHEARSE.value):
        commands.add_parser(name).add_argument("job", choices=names)
    start.add_argument("job", choices=names)
    start.add_argument(_ORCA_OPTION, required=True)
    tab_entry.add_argument("job", choices=names)
    tab_entry.add_argument("slot")
    tab_entry.add_argument(_MODE_OPTION, choices=[mode.value for mode in _Mode], default=_Mode.RUN.value)
    tab_entry.add_argument(_ORCA_OPTION, required=True)
    status.add_argument("job", nargs="?", choices=names)
    return parser


def _enable_job(job: _Job, catch_up: bool) -> None:
    """Run in an Orca tab, whose environment names the orca command; launchd's PATH has no orca. Without --catch-up
    the period already due counts as started, since loading the agent runs it at once (RunAtLoad, seen 2026-12-17)."""
    orca = _find_orca()
    python = launch_agents.find_held_python(launch_agents.SYSTEM_PYTHON_FOLDER).path
    script = _find_own_script()

    _check_installed(job, python)
    print(f"해석기 {python}, 스크립트 {_SCRIPTS_DIRECTORY}")
    if not catch_up:
        _mark_started(job, _format_slot(job.find_due()), _ENABLED_MARK)
    arguments = (str(python), *_PYTHON_OPTIONS, str(script), _Command.START.value, job.name, _ORCA_OPTION, str(orca))
    agent = launch_agents.Agent(job.name, arguments, job.start_time, job.log_file)

    launch_agents.install_agent(agent)
    print(f"{job.label} 예약을 켰습니다: {agent.path}")
    _print_status([job])


def _check_installed(job: _Job, python: str | None) -> None:
    if python is None:
        raise _JobError(
            "관리자만 바꿀 수 있는 python3(3.9 이상)를 찾지 못함: xcode-select --install로 명령줄 도구를 깔 것"
        )
    elif not (_find_own_script()).is_file() or not (_SCRIPTS_DIRECTORY / job.runner[0]).is_file():
        raise _JobError(f"설치된 스크립트가 없음({_SCRIPTS_DIRECTORY}): 먼저 install.py --from-upstream --apply")
    else:
        return


def _disable_job(job: _Job) -> None:
    kept = job.state_folder / f"{_DISABLED_PREFIX}{_make_stamp()}{launch_agents.AGENT_SUFFIX}"

    launch_agents.remove_agent(job.name, kept)
    print(f"{job.label} 예약을 껐습니다. 예약 파일은 {kept}에 두었습니다.")


def _start_job(job: _Job, orca: Path) -> int:
    """What launchd runs. One start per job at a time; a second one launchd fires meanwhile ends at once."""
    try:
        with _hold_lock(job.state_folder / _JOB_LOCK_FILE):
            return _wait_and_open(job, orca)
    except BlockingIOError:
        _log(job, "다른 시작이 이미 기다리고 있어 끝냄")
        return 0


def _wait_and_open(job: _Job, orca: Path) -> int:
    """Retries count attempts, not clock time, so hours asleep do not use up the wait. The due period is read again
    each time, so a wait that crosses the next scheduled time runs that one; after a tab opens the loop goes on, so a
    cut report or a rehearsal never takes the place of a run still due. Each of those opens once per start, so one
    that fails waits for the next start rather than reopening every few minutes."""
    due = job.find_due()
    opened: set[_Mode] = set()

    for attempt in range(_RETRY_LIMIT):
        due = job.find_due()
        _report_cut_run(job)
        mode = _choose_mode(job, due, opened)

        if mode is None:
            _log(job, f"{_format_slot(due)} 몫은 이미 시작했고 할 일이 없음")
            return 0
        elif _is_tab_busy(job):
            _log(job, f"앞 실행이 아직 돌고 있어 기다림({attempt + 1}/{_RETRY_LIMIT})")
        elif _open_tab(job, due, mode, orca):
            opened.add(mode)
            continue
        else:
            _log(job, f"Orca가 탭을 열지 못해 기다림({attempt + 1}/{_RETRY_LIMIT})")
        time.sleep(_RETRY_SECONDS)
    _announce_gave_up(job, due)
    return 1


def _choose_mode(job: _Job, due: datetime, opened: set[_Mode]) -> _Mode | None:
    """A cut run is reported before anything else runs, so a later run's start cannot hide it."""
    pending = job.cut_report is not None and (job.state_folder / _CUT_PENDING_FILE).exists()

    if pending and _Mode.CUT_REPORT not in opened:
        return _Mode.CUT_REPORT
    elif (job.state_folder / _REHEARSAL_FILE).exists() and _Mode.REHEARSAL not in opened:
        return _Mode.REHEARSAL
    elif not _is_started(job, _format_slot(due)):
        return _Mode.RUN
    else:
        return None


def _is_tab_busy(job: _Job) -> bool:
    """A record report_cut_run left in place belongs to a tab still opening or still running."""
    return (job.record_file).exists() or not _is_lock_free(job.tab_lock_file)


def _open_tab(job: _Job, due: datetime, mode: _Mode, orca: Path) -> bool:
    """The record is written before the tab opens, so a tab that never starts its job still shows as cut; a tab that
    started although orca's answer timed out counts as opened, so it never runs twice."""
    slot = _format_slot(due)
    command = [sys.executable, *_PYTHON_OPTIONS, str(_find_own_script()), _Command.TAB_ENTRY.value, job.name, slot]
    command += [_MODE_OPTION, mode.value, _ORCA_OPTION, str(orca)]
    title = job.tab_title if mode == _Mode.RUN else f"{job.tab_title} ({mode.value})"
    record = {_STATE_KEY: _TabState.OPENING.value, _SLOT_KEY: slot, _MODE_KEY: mode.value, _OPENED_AT_KEY: _now_text()}
    created = [str(orca), "terminal", "create", "--worktree", f"path:{job.workspace}", "--title", title]

    _write_json(job.record_file, record)
    if _run_orca([*created, "--command", shlex.join(command), "--json"]) or _has_tab_taken_over(job, slot, mode):
        _settle_opened_tab(job, slot, mode)
        _log(job, f"{slot} 몫을 Orca 탭에서 시작({mode.value})")
        return True
    else:
        _clear_unstarted_opening(job)
        return False


def _has_tab_taken_over(job: _Job, slot: str, mode: _Mode) -> bool:
    record = _read_json(job.record_file)
    finished = any(job.state_folder.glob(f"{_RESULT_PREFIX}*-{slot}-{mode.value}{_JSON_SUFFIX}"))

    return (
        finished
        or record.get(_STATE_KEY) == _TabState.RUNNING.value
        or not _is_lock_free(
            job.tab_lock_file,
        )
    )


def _clear_unstarted_opening(job: _Job) -> None:
    """Under the tab's lock, so a tab that starts meanwhile keeps its record."""
    record_file = job.record_file

    with contextlib.suppress(BlockingIOError), _hold_lock(job.tab_lock_file):
        if _read_json(record_file).get(_STATE_KEY) == _TabState.OPENING.value:
            record_file.unlink(missing_ok=True)


def _settle_opened_tab(job: _Job, slot: str, mode: _Mode) -> None:
    if mode == _Mode.REHEARSAL:
        (job.state_folder / _REHEARSAL_FILE).unlink(missing_ok=True)
    elif mode == _Mode.RUN:
        _mark_started(job, slot, _now_text())


def _run_in_tab(job: _Job, slot: str, mode: _Mode, orca: Path) -> int:
    """What the tab runs: the job under the tab's lock, kept awake, then the tab closes itself (tested 2026-12-17)."""
    exit_code = 1

    try:
        with _hold_lock(job.tab_lock_file):
            exit_code = _run_job_here(job, slot, mode)
    except BlockingIOError:
        print("이 일의 다른 탭이 아직 돌고 있어 끝냅니다.", file=sys.stderr)
    finally:
        _close_own_tab(orca)
    return exit_code


def _run_job_here(job: _Job, slot: str, mode: _Mode) -> int:
    """A run marks its period itself too, so a tab orca opened without answering still counts once. A cut report
    stays pending until its runner has written it."""
    record = {_STATE_KEY: _TabState.RUNNING.value, _SLOT_KEY: slot, _MODE_KEY: mode.value, _STARTED_AT_KEY: _now_text()}
    pending_file = job.state_folder / _CUT_PENDING_FILE
    command = _make_job_command(job, mode, _read_json(pending_file))

    if mode == _Mode.RUN:
        _mark_started(job, slot, _now_text())
    _write_json(job.record_file, record)
    exit_code = subprocess.run(command, check=False).returncode
    result = {_SLOT_KEY: slot, _MODE_KEY: mode.value, _EXIT_KEY: exit_code, _ENDED_AT_KEY: _now_text()}
    result_name = f"{_RESULT_PREFIX}{_make_stamp()}-{slot}-{mode.value}{_JSON_SUFFIX}"

    if mode == _Mode.CUT_REPORT and exit_code == 0:
        pending_file.unlink(missing_ok=True)
    _write_json(job.state_folder / result_name, result)
    (job.record_file).unlink(missing_ok=True)
    _log(job, f"{slot} 몫 끝남({mode.value}, 종료 코드 {exit_code})")
    return exit_code


def _make_job_command(job: _Job, mode: _Mode, pending: Mapping[str, object]) -> list[str]:
    runner = job.cut_report if mode == _Mode.CUT_REPORT and job.cut_report else job.runner
    started_at = pending.get(_STARTED_AT_KEY)
    options: tuple[str, ...] = ()

    if mode == _Mode.REHEARSAL and job.rehearsal_option:
        options = (job.rehearsal_option,)
    elif mode == _Mode.CUT_REPORT and started_at:
        options = (_STARTED_AT_OPTION, str(started_at))
    script = str(_SCRIPTS_DIRECTORY / runner[0])

    return [_CAFFEINATE_COMMAND, "-i", sys.executable, *_PYTHON_OPTIONS, script, *runner[1:], *options]


def _close_own_tab(orca: Path) -> None:
    """Closing ends this process with the tab, so it comes last; outside an Orca tab there is nothing to close."""
    handle = os.environ.get(_TERMINAL_HANDLE_VARIABLE)

    if handle:
        _run_orca([str(orca), "terminal", "close", "--terminal", handle])


def _report_cut_run(job: _Job) -> None:
    """A record whose tab lock is free belongs to a run that stopped with the Mac or Orca, or a tab that never started.
    The lock is held while the record is read and moved, so a tab finishing meanwhile is never taken for cut. A job
    with its own report runs it next in a tab, as the vault's results file is only writable there; others are reported
    here, once."""
    record_file = job.record_file

    with contextlib.suppress(BlockingIOError), _hold_lock(job.tab_lock_file):
        record = _read_json(record_file) if record_file.exists() else None

        if record is not None and _is_cut(record):
            started = str(record.get(_STARTED_AT_KEY) or record.get(_OPENED_AT_KEY) or "시각 모름")
            archived = f"{_CUT_PREFIX}{_make_stamp()}{_JSON_SUFFIX}"

            record_file.replace(job.state_folder / archived)
            if job.cut_report is not None:
                _write_json(job.state_folder / _CUT_PENDING_FILE, {_STARTED_AT_KEY: started})
            else:
                _append_bulletin(f"{job.label} 끊김 · {started}에 시작한 실행이 끝나기 전에 멈춤(맥이나 Orca 꺼짐)")
            _log(job, f"끊긴 실행을 찾음: {record}")


def _is_cut(record: Mapping[str, object]) -> bool:
    """Called with the tab's lock free; an empty or damaged record counts as cut."""
    opened = _parse_time(str(record.get(_OPENED_AT_KEY, "")))

    if record.get(_STATE_KEY) == _TabState.OPENING.value and opened is not None:
        return datetime.now() - opened > _OPENING_GRACE
    else:
        return True


def _run_now(job: _Job) -> None:
    """This period's run now, from an Orca tab, counted as the period's run, under the same lock as a scheduled start."""
    orca = _find_orca()

    try:
        with _hold_lock(job.state_folder / _JOB_LOCK_FILE):
            due = job.find_due()

            _report_cut_run(job)
            if _is_tab_busy(job):
                raise _JobError("이 일의 탭이 열리는 중이거나 앞 실행이 아직 돌고 있음")
            elif not _open_tab(job, due, _Mode.RUN, orca):
                raise _JobError("Orca가 탭을 열지 못함")
            else:
                print(f"{job.label} 이번 몫을 Orca 탭에서 시작했습니다.")
    except BlockingIOError:
        raise _JobError("예약 시작이 이미 기다리고 있음: 잠시 뒤 status로 확인해 주세요") from None


def _rehearse(job: _Job) -> None:
    """The scheduled route end to end, launchd included, without counting as the period's run where the job has a
    rehearsal; a job without one runs for real. A kickstart while a start still runs, as right after enable, does
    nothing, so it waits for that start to end."""
    if not launch_agents.is_agent_loaded(job.name):
        raise _JobError("예약이 켜져 있지 않음: 먼저 enable")
    elif not _wait_for_free_lock(job.state_folder / _JOB_LOCK_FILE):
        raise _JobError("예약 시작이 아직 돌고 있어 시험을 걸지 않음: 잠시 뒤 다시 해 주세요")
    else:
        job.state_folder.mkdir(parents=True, exist_ok=True)
        (job.state_folder / _REHEARSAL_FILE).write_text(_now_text(), encoding=_ENCODING)
        launch_agents.start_agent_now(job.name)
        print(f"{job.label} 예약 길 시험을 시작했습니다. 기록: {job.log_file}")


def _wait_for_free_lock(path: Path) -> bool:
    for _ in range(_LOCK_SETTLE_ATTEMPTS):
        if _is_lock_free(path):
            return True
        time.sleep(_LOCK_SETTLE_SECONDS)
    return False


def _print_status(jobs: list[_Job]) -> None:
    for job in jobs:
        due = job.find_due()
        record = _read_json(job.record_file)
        results = sorted(job.state_folder.glob(f"{_RESULT_PREFIX}*{_JSON_SUFFIX}"))
        cuts = sorted(job.state_folder.glob(f"{_CUT_PREFIX}*{_JSON_SUFFIX}"))
        pending = (job.state_folder / _CUT_PENDING_FILE).exists()

        print(f"## {job.label} ({job.name})")
        print(f"- 예약: {'켜짐' if launch_agents.is_agent_loaded(job.name) else '꺼짐'}")
        print(f"- 이번 몫({_format_slot(due)}): {'시작함' if _is_started(job, _format_slot(due)) else '아직'}")
        print(f"- 지금 탭에서 도는 중: {record if record else '없음'}")
        print(f"- 마지막 결과: {_read_json(results[-1]) if results else '없음'}")
        print(f"- 끊긴 실행: {cuts[-1].name if cuts else '없음'}{' (알림 기다림)' if pending else ''}")
        print("- 기록 끝:")
        for line in _read_log_tail(job):
            print(f"  {line}")


def _find_due_time(start_time: CalendarTime, now: datetime) -> datetime:
    """The latest scheduled time at or before now, so a run missed while the Mac was off is caught up once."""
    today_time = now.replace(hour=start_time.hour, minute=start_time.minute, second=0, microsecond=0)

    if start_time.weekday is None:
        period = timedelta(days=1)
        due = today_time
    else:
        period = timedelta(days=7)
        due = today_time - timedelta(days=(now.isoweekday() % 7 - start_time.weekday) % 7)
    if due > now:
        return due - period
    else:
        return due


def _find_orca() -> Path:
    folder = os.environ.get(_ORCA_DIRECTORY_VARIABLE)
    found = Path(folder) / _ORCA_COMMAND if folder else Path(shutil.which(_ORCA_COMMAND) or "")

    if found.is_absolute() and found.is_file() and os.access(found, os.X_OK):
        return found
    else:
        raise _JobError("orca 명령을 찾지 못함: Orca 탭 안에서 돌려 주세요")


def _run_orca(arguments: list[str]) -> bool:
    """A failure's reason goes to the output, which launchd sends to the job's log."""
    try:
        result = subprocess.run(arguments, capture_output=True, text=True, timeout=_ORCA_SECONDS, check=False)

        if result.returncode == 0:
            return True
        else:
            print(f"orca 실패({result.returncode}): {(result.stderr or result.stdout).strip()}", flush=True)
            return False
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"orca 실패: {error}", flush=True)
        return False


@contextlib.contextmanager
def _hold_lock(path: Path) -> Generator[None, None, None]:
    """The kernel releases it when the process ends, so it also tells a live run from one that stopped."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding=_ENCODING) as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _is_lock_free(path: Path) -> bool:
    try:
        with _hold_lock(path):
            return True
    except BlockingIOError:
        return False


def _is_started(job: _Job, slot: str) -> bool:
    return (job.state_folder / f"{_STARTED_PREFIX}{slot}").exists()


def _mark_started(job: _Job, slot: str, note: str) -> None:
    marker = job.state_folder / f"{_STARTED_PREFIX}{slot}"

    if not marker.exists():
        job.state_folder.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"{note}\n", encoding=_ENCODING)


def _announce_gave_up(job: _Job, due: datetime) -> None:
    """Once per period; the period stays unstarted, so the next login or wake tries again."""
    marker = job.state_folder / f"{_GAVE_UP_PREFIX}{_format_slot(due)}"

    _log(job, f"{_RETRY_LIMIT}번 기다려도 열지 못해 이번 시작을 그만둠")
    if not marker.exists():
        marker.write_text(_now_text(), encoding=_ENCODING)
        _append_bulletin(
            f"{job.label} 보류 · {_format_slot(due)} 몫을 Orca가 꺼져 있거나 앞 실행이 끝나지 않아 시작하지 못함"
        )


def _append_bulletin(text: str) -> None:
    """Auxiliary: a bulletin that cannot be written is reported on this run's error output and the job goes on."""
    line = f"- {_now_text()} · {text} · 자세히: python3 ~/.claude/scripts/{_SCRIPT_NAME} status\n"

    try:
        _BULLETIN_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _BULLETIN_FILE.open("a", encoding=_ENCODING) as handle:
            handle.write(line)
    except OSError as error:
        print(f"게시판에 쓰지 못했습니다: {error}", file=sys.stderr)


def _log(job: _Job, text: str) -> None:
    """launchd sends the start's output to the job's log; from a tab or a terminal the line is also added there."""
    line = f"{_now_text()} {job.name}: {text}"

    print(line, flush=True)
    if not _is_output_log(job):
        _append_log(job, line)


def _append_log(job: _Job, line: str) -> None:
    """Auxiliary: the job goes on when its log cannot be written."""
    try:
        job.log_file.parent.mkdir(parents=True, exist_ok=True)
        with job.log_file.open("a", encoding=_ENCODING) as handle:
            handle.write(f"{line}\n")
    except OSError as error:
        print(f"기록에 쓰지 못했습니다: {error}", file=sys.stderr)


def _is_output_log(job: _Job) -> bool:
    try:
        output = os.fstat(sys.stdout.fileno())
        logged = os.stat(job.log_file)

        return (output.st_dev, output.st_ino) == (logged.st_dev, logged.st_ino)
    except (OSError, ValueError):
        return False


def _read_log_tail(job: _Job) -> list[str]:
    try:
        return job.log_file.read_text(encoding=_ENCODING).splitlines()[-_LOG_TAIL_LINES:]
    except OSError:
        return ["(기록 없음)"]


def _read_json(path: Path) -> dict[str, object]:
    try:
        content = json.loads(path.read_text(encoding=_ENCODING))

        return content if isinstance(content, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, content: Mapping[str, object]) -> None:
    """Written under a new name and renamed, so a crash never leaves a cut-off record."""
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_file(path, json.dumps(content, ensure_ascii=False))


def _parse_time(text: str) -> datetime | None:
    try:
        return datetime.strptime(text, _MINUTE_FORMAT)
    except ValueError:
        return None


def _format_slot(due: datetime) -> str:
    return due.strftime(_SLOT_FORMAT)


def _make_stamp() -> str:
    return datetime.now().strftime(_STAMP_FORMAT)


def _find_own_script() -> Path:
    return _SCRIPTS_DIRECTORY / _SCRIPT_NAME


def _now_text() -> str:
    return datetime.now().strftime(_MINUTE_FORMAT)


if __name__ == "__main__":
    sys.exit(main())
