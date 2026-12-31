#!/usr/bin/env python3
"""Run the knowledge vault's weekly check on this Mac, in an Orca terminal tab the scheduled-jobs tool opens.

The vault's own rules and the check's instructions are the vault's; this runner only gives the check a place and a
lock. It takes the vault's lock, makes a linked worktree from the checkout's main branch, runs the check there with
Claude Code, and then fast-forwards the checkout to the check's commits, pushes them, releases the lock, and has the
shared cleanup tool (worktree-cleanup.py beside it) remove the worktree and its branch once it shows the commits are in
the checkout's main branch and nothing left there would be lost. Python writes its caches for the check outside the
worktree, so no unmarked cache keeps it (2026-12-26). In the worktree a Claude session's commit is judged by the
folder's owner, not by other sessions' commands at the same moment, which stopped the check's records in the shared
checkout twice (2026-12-06, 2026-12-07). The vault hook writes the run's start and end entries; this runner adds entries for what the hook cannot
see: a run held off before it started, a run that ended with an error or without an end entry, work it could not bring
in, push, or remove, and a run cut off before it finished. Work not yet in the checkout stays in the worktree under
the lock until second-brain master settles it and runs "vault-weekly.py finish".

It ran as a bash script under a systemd timer on the Linux laptop until 2026-12-17 and keeps that script's behavior,
with three changes the Mac needs (plan-new-mac-schedules.md v2): a kernel lock tells a run still going from one cut off,
since a process number can be reused after a restart; the three-hour limit is the runner's own and never brings a cut
run's half work into the checkout; and the tools and instructions are checked before the vault is locked.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from types import FrameType

from atomic_write import replace_file
from bulletin_lines import BULLETIN_PATH, add_bulletin_line, make_minute_stamp
from integration_lock import LockTimeoutError, hold_file_lock

_HOME = Path.home()
_VAULT_DIRECTORY = Path(os.environ.get("VAULT_WEEKLY_VAULT", _HOME / "Desktop/project/second-brain"))
_WORKTREE_DIRECTORY = Path(os.environ.get("VAULT_WEEKLY_WORKTREE", _HOME / ".local/share/second-brain-weekly"))
_STATE_DIRECTORY = Path(os.environ.get("VAULT_WEEKLY_STATE", _HOME / ".local/state/vault-weekly"))
_INSTRUCTIONS_FILE = Path(
    os.environ.get("VAULT_WEEKLY_INSTRUCTIONS", _HOME / ".claude/scheduled-tasks/second-brain-weekly/SKILL.md"),
)
_RESULTS_FILE = Path(
    os.environ.get("VAULT_WEEKLY_RESULTS", _HOME / "Documents/session-notes/second-brain/weekly-results.md"),
)
_BULLETIN_FILE = Path(os.environ.get("VAULT_WEEKLY_BULLETIN", _HOME / BULLETIN_PATH))
_TIME_LIMIT_SECONDS = float(os.environ.get("VAULT_WEEKLY_TIME_LIMIT", "10800"))
_STOP_GRACE_SECONDS = float(os.environ.get("VAULT_WEEKLY_STOP_GRACE", "30"))
_MERGE_RETRY_SECONDS = float(os.environ.get("VAULT_WEEKLY_MERGE_RETRY", "10"))
_PUSH_LIMIT_SECONDS = 120
_TOOL_LIMIT_SECONDS = 60
_MERGE_ATTEMPTS = 3
_WORKTREE_BRANCH = "weekly-run"
_BASE_BRANCH = "main"
_REMOTE = "origin"
_LOCK_DIRECTORY_NAME = ".vault-lock"
_LOCK_OWNER_FILE = "owner"
_LOCK_OWNER_PREFIX = "weekly runner, "
_LOCK_OWNER_WORKTREE = ": worktree "
_END_TOOL = Path("도구") / "weekly_run_end.py"
_ASK_BEFORE_PUSH_KEY = "shellGuard.askBeforePush"
_GIT_CONFIG_UNSET_EXIT = 1
_CLEANUP_TOOL = Path(__file__).resolve().parent / "worktree-cleanup.py"
_CLEANUP_LIMIT_SECONDS = 900
_CLEANUP_RETRY_SECONDS = float(os.environ.get("VAULT_WEEKLY_CLEANUP_RETRY", "15"))
_CLEANUP_NOT_READY = 2
_CLEANUP_REASON_LIMIT = 200
_CLEANUP_REASON_LINES = 4
_CLEANUP_BUSY_MARK = "processes still work in it"
_CLEANUP_HEADERS = ("Not removed:", "Stopped:")
_PYCACHE_VARIABLE = "PYTHONPYCACHEPREFIX"
_PYCACHE_FOLDER = "pycache"
_RUN_ID_LENGTH = 8
_TASK_NAME = "second-brain-weekly"
_MODEL = "claude-opus-5-5"
_EFFORT = "high"
_DENIED_TOOLS = (
    "Bash(git push)",
    "Bash(git push *)",
    "Bash(mkdir .vault-lock)",
    "Bash(rm -r .vault-lock)",
    "Edit(/.vault-lock/owner)",
)
_REQUIRED_COMMANDS = ("claude", "uv", "git", "gh", "lsof", "ps", "env")
_CLAUDE_VARIABLE_PREFIXES = ("CLAUDECODE", "CLAUDE_CODE_")
_CLAUDE_SESSION_VARIABLES = ("CLAUDE_PROJECT_DIR", "CLAUDE_PID", "CLAUDE_EFFORT")
_RUNNING_LOCK_FILE = "running.lock"
_RUNNING_RECORD_FILE = "running.json"
_NO_WAIT_SECONDS = 0.0
_LOCK_POLL_SECONDS = 0.05
_INTERRUPTED_PREFIX = "interrupted-"
_INSTRUCTIONS_NOTE = (
    "The weekly run's instructions arrive as the first prompt and are kept in {path}; after the conversation is"
    " summarized, read that file again with the file-reading tool before going on, rather than searching the"
    " conversation records."
)
_STARTED_AT_KEY = "started_at"
_RUN_ID_KEY = "run_id"
_PROCESS_KEY = "process"
_ENCODING = "utf-8"
_STAMP_FORMAT = "%Y%m%d%H%M%S"
_DETAIL_REFERENCE = "자세히: python3 ~/.claude/scripts/scheduled-jobs.py status vault-weekly"
_TODO_NOTE = (
    "할 일: second-brain master가 잠금·작업 사본·안 올린 저장을 확인해 마무리하고"
    "(python3 ~/.claude/scripts/vault-weekly.py finish) 이번 주 점검을 다시 돌릴 것"
)
_RUNNER_NAME = "주간 점검 실행기"
_REHEARSAL_PROMPT = "예약 경로 시험입니다. 아무 파일도 바꾸지 말고 OK라고만 답하세요."
_REHEARSAL_MARK = "(예약 시험)"
_UNKNOWN_OWNER = "주인 모름"
_UNREADABLE_STATUS = "상태를 읽지 못함"
_NON_INTERACTIVE_GIT = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
_BATCH_SSH = {"GIT_SSH_COMMAND": "ssh -o BatchMode=yes"}
_STOP_SIGNALS = (signal.SIGHUP, signal.SIGTERM, signal.SIGINT)


class _Command(str, Enum):
    RUN = "run"
    FINISH = "finish"
    REPORT_INTERRUPTED = "report-interrupted"


class _Kind(str, Enum):
    """What the vault master looks for in the results file; text forms use .value."""

    HELD = "보류"
    FAILED = "실패"
    CUT = "끊김"


@dataclass
class _Announcements:
    """A rehearsal's notices go to the bulletin only, marked, so the results file the vault master reads on Monday
    holds real runs only."""

    rehearsal: bool = False


_ANNOUNCEMENTS = _Announcements()


class _StoppedBySignalError(BaseException):
    """Raised from a stop signal, as when the tab closes or the Mac shuts down, so Claude's process group, which a
    new session keeps from the tab's hangup, is stopped before this runner's lock is released; the run record stays,
    so the next start reports the run as cut."""


@dataclass(frozen=True)
class _RunOptions:
    rehearsal: bool


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the knowledge vault's weekly check on this Mac.")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser(_Command.RUN.value, help="run this week's check")

    run_parser.add_argument("--rehearsal", action="store_true", help="go through every step with a short prompt")
    commands.add_parser(_Command.FINISH.value, help="bring in, push, and remove what a stopped run left")
    interrupted_parser = commands.add_parser(
        _Command.REPORT_INTERRUPTED.value, help="report a run cut off before it finished"
    )

    interrupted_parser.add_argument("--started-at", help="when the cut tab started, for a run that left no record")
    parsed = parser.parse_args(arguments)

    _ANNOUNCEMENTS.rehearsal = False
    if parsed.command == _Command.RUN.value:
        return _run_check(_RunOptions(rehearsal=parsed.rehearsal))
    elif parsed.command == _Command.FINISH.value:
        return _finish_leftover()
    else:
        return _report_interrupted_alone(parsed.started_at)


def _run_check(options: _RunOptions) -> int:
    """A record a stopped run left is reported as a real run's before this run's own notices take its rehearsal mark."""
    try:
        with _hold_runner_lock():
            _report_interrupted_run()
            _ANNOUNCEMENTS.rehearsal = options.rehearsal
            return 0 if _run_ready_check(options) else 1
    except LockTimeoutError:
        _ANNOUNCEMENTS.rehearsal = options.rehearsal
        _announce(_Kind.HELD, "다른 주간 점검 실행이 아직 돌고 있어 시작하지 않음")
        return 1


def _run_ready_check(options: _RunOptions) -> bool:
    problem = _find_start_problem()

    if problem is None:
        return _run_locked_check(options)
    else:
        _announce(_Kind.HELD, problem)
        return False


def _finish_leftover() -> int:
    try:
        with _hold_runner_lock():
            _report_interrupted_run()
            if _WORKTREE_DIRECTORY.is_dir():
                return 0 if _hold_vault_lock_again() and _integrate_worktree() else 1
            else:
                print(f"남은 작업 사본이 없습니다: {_WORKTREE_DIRECTORY}", file=sys.stderr)
                return 1
    except LockTimeoutError:
        print("다른 주간 점검 실행이 아직 돌고 있습니다.", file=sys.stderr)
        return 1


def _report_interrupted_alone(tab_started_at: str | None) -> int:
    """A run still going holds the lock, so its record is not reported; only a record whose run is gone is."""
    try:
        with _hold_runner_lock():
            _report_interrupted_run(tab_started_at)
            return 0
    except LockTimeoutError:
        print("주간 점검이 아직 돌고 있어 끊긴 실행으로 보지 않습니다.", file=sys.stderr)
        return 0


def _hold_runner_lock() -> contextlib.AbstractContextManager[None]:
    """Raises LockTimeoutError rather than waiting while another run holds it. The kernel releases the lock the moment the process
    ends, crash and restart included, so a record found while holding it belongs to a run that is gone; a process number
    cannot tell that once a restart reuses it. Python does not pass the descriptor on to Claude, so a process Claude
    leaves behind does not keep the lock."""
    _STATE_DIRECTORY.mkdir(parents=True, exist_ok=True)
    return hold_file_lock(_STATE_DIRECTORY / _RUNNING_LOCK_FILE, _NO_WAIT_SECONDS, _LOCK_POLL_SECONDS)


def _find_start_problem() -> str | None:
    missing = [command for command in _REQUIRED_COMMANDS if shutil.which(command) is None]

    if missing:
        return f"이 탭의 실행 경로에서 {', '.join(missing)} 명령을 찾지 못해 시작하지 않음"
    elif not _read_instructions():
        return f"점검 지시문({_INSTRUCTIONS_FILE})이 없거나 비어 있어 시작하지 않음"
    else:
        return None


def _run_locked_check(options: _RunOptions) -> bool:
    if _take_vault_lock():
        problem = _find_checkout_problem() or _make_worktree()

        if problem is None:
            return _run_in_worktree(options)
        else:
            _announce(_Kind.HELD, problem)
            _release_vault_lock()
            return False
    else:
        return False


def _run_in_worktree(options: _RunOptions) -> bool:
    session = str(uuid.uuid4())
    record = {_STARTED_AT_KEY: make_minute_stamp(), _RUN_ID_KEY: session, _PROCESS_KEY: os.getpid()}

    _write_running_record(record)
    exit_code = _run_claude(session, options)

    if exit_code is None:
        _announce(
            _Kind.CUT, f"{_TIME_LIMIT_SECONDS / 3600:g}시간 제한을 넘겨 Claude를 멈춤, 작업 사본과 잠금은 그대로 둠"
        )
        _remove_running_record()
        return False
    else:
        exit_problem = None if exit_code == 0 else f"Claude 실행이 종료 코드 {exit_code}로 끝남({_DETAIL_REFERENCE})"
        entry_problem = None if options.rehearsal else _find_end_entry_problem(session)

        for problem in (exit_problem, entry_problem):
            if problem is not None:
                _announce(_Kind.FAILED, problem)
        integrated = _integrate_worktree()

        _remove_running_record()
        return exit_problem is None and entry_problem is None and integrated


def _run_claude(session: str, options: _RunOptions) -> int | None:
    """None when the time limit stopped it; the whole process group goes, as systemd's limit stopped the unit."""
    arguments = [
        "claude",
        "-p",
        _make_prompt(options),
        "--session-id",
        session,
        "--permission-mode",
        "dontAsk",
        "--model",
        _MODEL,
        "--effort",
        _EFFORT,
        "--disallowedTools",
        *_DENIED_TOOLS,
        *_make_instruction_note(options),
    ]
    previous_handlers = {number: signal.getsignal(number) for number in _STOP_SIGNALS}
    process: subprocess.Popen[bytes] | None = None

    for number in _STOP_SIGNALS:
        signal.signal(number, _raise_stop)
    try:
        process = subprocess.Popen(
            arguments,
            cwd=_WORKTREE_DIRECTORY,
            env=_make_claude_environment(),
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        return process.wait(timeout=_TIME_LIMIT_SECONDS)
    except subprocess.TimeoutExpired:
        return None
    finally:
        for number, handler in previous_handlers.items():
            signal.signal(number, handler)
        if process is not None:
            _end_process_group(process)


def _raise_stop(signal_number: int, _frame: FrameType | None) -> None:
    raise _StoppedBySignalError(signal_number)


def _stop_process_group(process: subprocess.Popen[bytes]) -> None:
    _send_group_signal(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=_STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        _send_group_signal(process.pid, signal.SIGKILL)
        process.wait()


def _end_process_group(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        _stop_process_group(process)
    else:
        _end_leftover_processes(process.pid)


def _end_leftover_processes(group: int) -> None:
    """A program Claude started in its group may outlive it for a moment with its working folder in the worktree, which
    keeps the cleanup tool from removing it; an empty group is the usual case and says nothing. A signal that cannot be
    sent is reported, not raised, since the run's work still has to be brought in."""
    try:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(group, signal.SIGTERM)
            print(f"Claude가 남긴 프로세스 묶음({group})에 종료 신호를 보냈습니다.")
    except OSError as error:
        print(f"Claude가 남긴 프로세스 묶음({group})에 종료 신호를 보내지 못했습니다: {error}", file=sys.stderr)


def _send_group_signal(group: int, signal_number: int) -> None:
    try:
        os.killpg(group, signal_number)
    except ProcessLookupError:
        print("Claude 프로세스 묶음이 이미 끝났습니다.", file=sys.stderr)


def _make_prompt(options: _RunOptions) -> str:
    """The vault hook writes the start and end entries only for a prompt that opens with the scheduled-task tag, so the
    rehearsal's prompt, which lacks it, leaves the results file alone."""
    if options.rehearsal:
        return _REHEARSAL_PROMPT
    else:
        return f'<scheduled-task name="{_TASK_NAME}">\n{_read_instructions()}\n</scheduled-task>'


def _make_instruction_note(options: _RunOptions) -> list[str]:
    """A summary keeps the system prompt but may drop the first prompt, and the 2026-12-28 run, after losing it, searched
    its own conversation record with commands the don't-ask mode refused."""
    if options.rehearsal:
        return []
    else:
        return ["--append-system-prompt", _INSTRUCTIONS_NOTE.format(path=_INSTRUCTIONS_FILE)]


def _read_instructions() -> str:
    """The body after the front matter, as the laptop runner's awk read it."""
    try:
        lines = _INSTRUCTIONS_FILE.read_text(encoding=_ENCODING).splitlines()
        separators = [index for index, line in enumerate(lines) if line == "---"]
        body = lines[separators[1] + 1 :] if len(separators) >= 2 else []

        return "\n".join(body).strip()
    except OSError:
        return ""


def _make_claude_environment() -> dict[str, str]:
    """A run started from a Claude Code session would otherwise pass on that session's markers, which make the new
    session refuse to start or write into the starting session's records. Python and pytest write their compiled
    caches under the runner's state folder instead of __pycache__ folders in the worktree, which carry no cache tag and
    would keep the cleanup tool from removing it."""
    kept = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(_CLAUDE_VARIABLE_PREFIXES) and name not in _CLAUDE_SESSION_VARIABLES
    }

    return {**_BATCH_SSH, **kept, **_NON_INTERACTIVE_GIT, _PYCACHE_VARIABLE: str(_STATE_DIRECTORY / _PYCACHE_FOLDER)}


def _hold_vault_lock_again() -> bool:
    """A stopped run leaves its lock for "finish"; a run whose worktree alone the cleanup kept released it already, so
    "finish" takes it again before it touches the checkout, and holds off like a run when another session has it."""
    if _is_runner_lock_owner(_read_lock_owner(_VAULT_DIRECTORY / _LOCK_DIRECTORY_NAME)):
        return True
    else:
        return _take_vault_lock()


def _take_vault_lock() -> bool:
    lock = _VAULT_DIRECTORY / _LOCK_DIRECTORY_NAME

    try:
        lock.mkdir()
    except FileExistsError:
        _announce(_Kind.HELD, f"보관함이 잠겨 있어 시작하지 않음(잠금 주인: {_read_lock_owner(lock)})")
        return False
    except OSError as error:
        _announce(_Kind.HELD, f"보관함 잠금을 만들지 못해 시작하지 않음({error})")
        return False
    else:
        return _write_lock_owner(lock)


def _write_lock_owner(lock: Path) -> bool:
    """A lock without its owner would leave the vault master no way to tell whose it is, so it is released."""
    taken_at = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    owner = f"{_LOCK_OWNER_PREFIX}{taken_at}{_LOCK_OWNER_WORKTREE}{_WORKTREE_DIRECTORY}\n"

    try:
        (lock / _LOCK_OWNER_FILE).write_text(owner, encoding=_ENCODING)
        return True
    except OSError as error:
        shutil.rmtree(lock, ignore_errors=True)
        _announce(_Kind.HELD, f"보관함 잠금의 주인을 적지 못해 잠금을 풀고 시작하지 않음({error})")
        return False


def _read_lock_owner(lock: Path) -> str:
    try:
        return (lock / _LOCK_OWNER_FILE).read_text(encoding=_ENCODING).strip() or _UNKNOWN_OWNER
    except OSError:
        return _UNKNOWN_OWNER


def _release_vault_lock() -> None:
    """Removes the lock only while its owner file names this runner and its worktree, since a lock removed by hand
    during the push may have been taken again. Only one run of this runner holds its own lock at a time, so a lock
    naming it is this run's or the stopped run's that "finish" completes. A lock already gone is not an error: the vault
    is free either way."""
    lock = _VAULT_DIRECTORY / _LOCK_DIRECTORY_NAME
    owner = _read_lock_owner(lock)

    if _is_runner_lock_owner(owner):
        shutil.rmtree(lock, ignore_errors=True)
    elif lock.exists():
        print(f"보관함 잠금이 주간 점검 실행기의 것이 아니라 그대로 둡니다(잠금 주인: {owner}).", file=sys.stderr)


def _find_checkout_problem() -> str | None:
    changes = _read_changes(_VAULT_DIRECTORY)

    if not _is_base_branch_checked_out():
        return f"보관함 체크아웃이 {_BASE_BRANCH} 가지에 있지 않거나 가지를 읽지 못해 시작하지 않음"
    elif changes != "":
        shown = " ".join((changes or _UNREADABLE_STATUS).splitlines())

        return f"보관함 체크아웃에 저장 안 된 변경이 있거나 상태를 읽지 못해 시작하지 않음: {shown}"
    elif _WORKTREE_DIRECTORY.exists() or _has_worktree_branch():
        return f"지난 점검의 작업 사본({_WORKTREE_DIRECTORY})이나 가지({_WORKTREE_BRANCH})가 남아 있어 시작하지 않음"
    else:
        return None


def _make_worktree() -> str | None:
    arguments = ["worktree", "add", "--quiet", "-b", _WORKTREE_BRANCH, str(_WORKTREE_DIRECTORY), _BASE_BRANCH]

    if _run_git(_VAULT_DIRECTORY, arguments).returncode == 0:
        return None
    else:
        return f"작업 사본을 만들지 못해 시작하지 않음({_DETAIL_REFERENCE})"


def _find_end_entry_problem(session: str) -> str | None:
    run = session[:_RUN_ID_LENGTH]
    arguments = [
        "uv",
        "run",
        "--no-python-downloads",
        "--offline",
        "--script",
        str(_VAULT_DIRECTORY / _END_TOOL),
        "is-closed",
        "--run",
        run,
    ]

    if _run_quietly(arguments, _TOOL_LIMIT_SECONDS):
        return None
    else:
        return f"점검(실행 {run})의 끝 항목이 결과 파일에 없거나 확인하지 못함: 보관함 훅이 돌지 않았을 수 있음"


def _integrate_worktree() -> bool:
    """The push and removal are tried even when one fails, as the laptop runner did, so the notice names each."""
    problem = _find_integration_problem()

    if problem is None:
        push_problem = _find_push_problem()

        if push_problem is not None:
            _announce(_Kind.FAILED, push_problem)
        _release_vault_lock()
        removal_problem = _remove_worktree()

        if removal_problem is not None:
            _announce(_Kind.FAILED, removal_problem)
        return push_problem is None and removal_problem is None
    else:
        _announce(_Kind.FAILED, problem)
        return False


def _find_integration_problem() -> str | None:
    """The checkout is the vault lock's to guard, so nothing is brought in or pushed while the lock is not the runner's."""
    owner = _read_lock_owner(_VAULT_DIRECTORY / _LOCK_DIRECTORY_NAME)

    if not _is_runner_lock_owner(owner):
        return f"보관함 잠금이 주간 점검 실행기의 것이 아니어서(잠금 주인: {owner}) 체크아웃을 건드리지 않고 작업 사본을 그대로 둠"
    elif _read_changes(_WORKTREE_DIRECTORY) != "":
        return (
            f"작업 사본({_WORKTREE_DIRECTORY})에 저장 안 된 변경이 있거나 상태를 읽지 못해 작업 사본과 잠금을 그대로 둠"
        )
    elif not _is_base_branch_checked_out() or not _merge_worktree_branch():
        return (
            f"점검이 저장한 내용을 체크아웃의 {_BASE_BRANCH} 가지에 앞으로 감아 넣지 못해 작업 사본과 잠금을 그대로 둠"
        )
    else:
        return None


def _merge_worktree_branch() -> bool:
    """A session's command may hold the checkout's index for a moment, so a fast-forward is tried three times."""
    arguments = ["merge", "--ff-only", "--no-overwrite-ignore", "--quiet", _WORKTREE_BRANCH]

    for attempt in range(_MERGE_ATTEMPTS):
        if _run_git(_VAULT_DIRECTORY, arguments).returncode == 0:
            return True
        elif attempt + 1 < _MERGE_ATTEMPTS:
            time.sleep(_MERGE_RETRY_SECONDS)
        else:
            print("앞으로 감기를 세 번 모두 하지 못했습니다.", file=sys.stderr)
    return False


def _find_push_problem() -> str | None:
    """A push setting that cannot be read counts as asking, so an unattended run never pushes past it."""
    asked = _run_git(_VAULT_DIRECTORY, ["config", "--bool", "--get", _ASK_BEFORE_PUSH_KEY])
    unpushed = _run_git(_VAULT_DIRECTORY, ["rev-list", f"{_REMOTE}/{_BASE_BRANCH}..{_BASE_BRANCH}"])

    if asked.returncode not in (0, _GIT_CONFIG_UNSET_EXIT):
        return f"올리기 확인 설정({_ASK_BEFORE_PUSH_KEY})을 읽지 못해 점검 내용을 체크아웃에만 넣고 올리지 않음"
    elif asked.stdout.strip() == "true":
        return "이 저장소는 올릴 때마다 묻도록 정해 두어 점검 내용을 체크아웃에만 넣고 올리지 않음"
    elif unpushed.returncode != 0:
        return "점검 내용을 체크아웃에 넣었으나 올리지 않은 저장을 확인하지 못함"
    elif not unpushed.stdout.strip() or _push_base_branch():
        return None
    else:
        return "점검 내용을 체크아웃에 넣었으나 원격에 올리지 못함"


def _push_base_branch() -> bool:
    try:
        result = _run_git(_VAULT_DIRECTORY, ["push", "--quiet", _REMOTE, _BASE_BRANCH], _PUSH_LIMIT_SECONDS)

        return result.returncode == 0
    except subprocess.TimeoutExpired:
        print(f"올리기가 {_PUSH_LIMIT_SECONDS}초 안에 끝나지 않았습니다.", file=sys.stderr)
        return False


def _remove_worktree() -> str | None:
    """The shared cleanup tool removes the worktree and its branch only once it shows the commits are in the checkout's
    main branch and nothing left there would be lost. A process that outlives Claude for a moment keeps them, so a
    refusal over a process still working there is tried once more after a pause; a process that stays longer keeps
    them, and the reasons go into the notice and the whole output into the log."""
    result = _run_cleanup_tool()

    if _is_refused_over_process(result):
        print(f"정리 도구가 작업 사본을 남겨 {_CLEANUP_RETRY_SECONDS:g}초 뒤 한 번 더 해 봅니다.")
        time.sleep(_CLEANUP_RETRY_SECONDS)
        result = _run_cleanup_tool()
    return _read_cleanup_result(result)


def _is_refused_over_process(result: subprocess.CompletedProcess[str] | str) -> bool:
    return (
        isinstance(result, subprocess.CompletedProcess)
        and result.returncode == _CLEANUP_NOT_READY
        and _CLEANUP_BUSY_MARK in result.stderr
    )


def _run_cleanup_tool() -> subprocess.CompletedProcess[str] | str:
    """The completed run, or why it could not run; each of the tool's own commands has a time limit shorter than this
    one, so the tool reports a hung network call itself rather than being stopped halfway through a removal."""
    arguments = [sys.executable, str(_CLEANUP_TOOL), str(_WORKTREE_DIRECTORY)]

    try:
        result = subprocess.run(
            arguments,
            cwd=_VAULT_DIRECTORY,
            env={**_BATCH_SSH, **os.environ, **_NON_INTERACTIVE_GIT},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding=_ENCODING,
            errors="replace",
            timeout=_CLEANUP_LIMIT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return f"정리 도구가 {_CLEANUP_LIMIT_SECONDS}초 안에 끝나지 않음"
    except OSError as error:
        return f"정리 도구를 실행하지 못함({error})"
    else:
        print(result.stdout, end="")
        print(result.stderr, end="", file=sys.stderr)
        return result


def _read_cleanup_result(result: subprocess.CompletedProcess[str] | str) -> str | None:
    prefix = f"점검 내용은 넣었으나 작업 사본({_WORKTREE_DIRECTORY})과 가지({_WORKTREE_BRANCH})를 지우지 않음"

    if isinstance(result, str):
        return f"{prefix}: {result}"
    elif result.returncode == 0:
        return None
    else:
        reasons = [reason for line in result.stderr.splitlines() if (reason := _shorten_reason(line))]
        shown = reasons[:_CLEANUP_REASON_LINES] + (["…"] if len(reasons) > _CLEANUP_REASON_LINES else [])

        return f"{prefix}: 정리 도구 종료 코드 {result.returncode}, {' / '.join(shown) or '까닭 없음'}"


def _shorten_reason(line: str) -> str:
    """One of the tool's reasons without its header or list mark, cut short, since the notice reaches every master's
    bulletin; the log keeps the whole text."""
    reason = line.strip().removeprefix("- ")

    for header in _CLEANUP_HEADERS:
        reason = reason.removeprefix(header).strip()
    return reason if len(reason) <= _CLEANUP_REASON_LIMIT else reason[:_CLEANUP_REASON_LIMIT] + "…"


def _report_interrupted_run(tab_started_at: str | None = None) -> None:
    """Called with the runner's lock held, so a record left is a run that ended before it finished. A tab cut before
    the record was written, as while the runner checked its tools or made the worktree, is reported from the time the
    scheduling tool gives."""
    record_file = _STATE_DIRECTORY / _RUNNING_RECORD_FILE

    if record_file.is_file():
        started = _read_running_record(record_file).get(_STARTED_AT_KEY, "시각 모름")

        _announce(
            _Kind.CUT, f"{started}에 시작한 실행이 끝나기 전에 멈춤(맥이나 Orca 꺼짐), 작업 사본과 잠금은 그대로 둠"
        )
        record_file.replace(_STATE_DIRECTORY / f"{_INTERRUPTED_PREFIX}{datetime.now().strftime(_STAMP_FORMAT)}.json")
    elif tab_started_at is not None:
        detail = f"{tab_started_at}에 연 탭이 Claude를 띄우기 전이나 준비하는 중에 멈춤(맥이나 Orca 꺼짐)"

        _announce(_Kind.CUT, f"{detail}, 보관함 잠금과 작업 사본이 남았는지 확인할 것")


def _read_running_record(record_file: Path) -> dict[str, object]:
    try:
        record = json.loads(record_file.read_text(encoding=_ENCODING))

        return record if isinstance(record, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_running_record(record: dict[str, object]) -> None:
    """Renamed into place, so a crash never leaves a cut-off record that would hide the run."""
    replace_file(_STATE_DIRECTORY / _RUNNING_RECORD_FILE, json.dumps(record, ensure_ascii=False))


def _remove_running_record() -> None:
    (_STATE_DIRECTORY / _RUNNING_RECORD_FILE).unlink(missing_ok=True)


def _announce(kind: _Kind, detail: str) -> None:
    """The results file is what the vault master reads on Monday; the bulletin reaches every master at once."""
    mark = f" {_REHEARSAL_MARK}" if _ANNOUNCEMENTS.rehearsal else ""
    entry = f"\n## {make_minute_stamp()} · {kind.value} · {_RUNNER_NAME}\n\n결과: {detail}\n{_TODO_NOTE}\n"
    line = f"보관함 주간 점검{mark} {kind.value} · {detail} · {_TODO_NOTE} · {_DETAIL_REFERENCE}"

    if not _ANNOUNCEMENTS.rehearsal:
        _append_text(_RESULTS_FILE, entry)
    add_bulletin_line(_BULLETIN_FILE, line)
    print(f"{kind.value}{mark}: {detail}", file=sys.stderr)


def _append_text(path: Path, text: str) -> None:
    """Auxiliary: one place that cannot be written must not hide the notice from the other."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding=_ENCODING) as handle:
            handle.write(text)
    except OSError as error:
        print(f"{path}에 쓰지 못했습니다: {error}", file=sys.stderr)


def _read_changes(folder: Path) -> str | None:
    result = _run_git(folder, ["--no-optional-locks", "status", "--porcelain"], local=True)

    return result.stdout.strip() if result.returncode == 0 else None


def _is_base_branch_checked_out() -> bool:
    result = _run_git(_VAULT_DIRECTORY, ["symbolic-ref", "--quiet", "--short", "HEAD"])

    return result.returncode == 0 and result.stdout.strip() == _BASE_BRANCH


def _has_worktree_branch() -> bool:
    return (
        _run_git(_VAULT_DIRECTORY, ["show-ref", "--verify", "--quiet", f"refs/heads/{_WORKTREE_BRANCH}"]).returncode
        == 0
    )


def _run_git(
    folder: Path,
    arguments: Sequence[str],
    timeout: float | None = None,
    local: bool = False,
) -> subprocess.CompletedProcess[str]:
    """No run waits on a password prompt while it holds the vault's lock: a prompt fails at once instead."""
    command = ["git", *arguments] if local else ["git", "-C", str(folder), *arguments]
    environment = {**_BATCH_SSH, **os.environ, **_NON_INTERACTIVE_GIT}

    return subprocess.run(
        command,
        cwd=folder if local else None,
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _run_quietly(arguments: Sequence[str], timeout: float) -> bool:
    try:
        return subprocess.run(arguments, capture_output=True, timeout=timeout, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _is_runner_lock_owner(owner: str) -> bool:
    return owner.startswith(_LOCK_OWNER_PREFIX) and owner.endswith(f"{_LOCK_OWNER_WORKTREE}{_WORKTREE_DIRECTORY}")


if __name__ == "__main__":
    sys.exit(main())
