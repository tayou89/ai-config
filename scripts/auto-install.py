#!/usr/bin/env python3
"""Install the shared AI setup on this computer every 15 minutes, from a clone in the home folder.

A scheduled job (a systemd user timer on Linux, a launchd agent on macOS) runs
`auto-install.py run`. Each run moves a clone kept in
~/.ai-config-install/auto-install/repo to the tip of the repository's default
branch and calls that clone's `install.py --from-upstream --unattended --apply`,
which checks the installed commit, installs the tip, puts the installed commit
back when that fails, and ends with one JSON line. The job never reads the
original checkout, which macOS protects in folders such as the Desktop; the
session-start check brings that checkout up to the installed commit instead
(`install.py --check --catch-up-checkout`).

The job acts only on the result's notice action and its writers_unknown flag,
so a newer installer may add outcomes and fields: "none" goes on quietly,
"once" posts one bulletin line, "after-repeats" counts and posts on the fourth
in a row, and "stop" stops the job until a person runs `enable` again. A run
that ends without a readable result, or cut off before it wrote one, stops the
job and marks that a writer may remain, which `enable` checks for first.

Commands:
  run       one scheduled run (what the timer or agent starts)
  enable    record this computer's environment, prepare the clone, register and
            start the schedule
  disable   stop future runs; the installed setup stays as it is
  status    show the state, the last result, and the schedule
  approve   add parts of a line only this computer has to the list later runs
            accept (put -- before a part that starts with -)
"""

from __future__ import annotations

import argparse
import copy
import datetime
import fcntl
import json
import os
import plistlib
import pwd
import secrets
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, TextIO

from launch_agents import (
    LAUNCHCTL_COMMAND,
    MINIMUM_PYTHON_TEXT,
    PythonState,
    find_held_python,
    read_recorded_python_state,
)

STATE_DIRECTORY = ".ai-config-install"
JOB_DIRECTORY = "auto-install"
CLONE_DIRECTORY = "repo"
STATE_FILE = "state.json"
APPROVED_FILE = "approved-local-only"
APPROVED_COMMENT_MARK = "#"
JOB_LOCK_FILE = "job.lock"
ARCHIVE_DIRECTORY = "previous"
INSTALLED_RECORD_FILE = "installed.json"
CHECKOUT_RECORD_FILE = "checkout"
INSTALL_SCRIPT = Path("scripts") / "install.py"
# The job's own copy that the install puts in the Claude folder, which the schedule runs.
INSTALLED_JOB_SCRIPT = Path("scripts") / "auto-install.py"
BULLETIN_PATH = Path("Library") / "Application Support" / "Claude" / "side-session-notes" / "bulletin.md"
RUN_VARIABLE = "AI_CONFIG_AUTO_INSTALL_RUN"
# Git's own upkeep runs inside the command that starts it rather than detached, so nothing a run's or the clone's Git
# started outlives it under the job lock (Git 2.43 kept a detached one 0.8 s after a fetch returned, and with these
# settings none, 2026-12-07).
GIT_SETTINGS = (("gc.autoDetach", "false"), ("maintenance.autoDetach", "false"))
GIT_LOCK_SUFFIX = ".lock"
BROKEN_CLONE_SUFFIX = ".broken"
# The PATH a fresh login starts from, before its shell's profile adds to it, as su --login sets it.
LOGIN_START_PATH = "/usr/bin:/bin"
# A login shell runs the account's own startup and logout files, which may print before or after the PATH, even
# without a closing newline, so the PATH is the one line carrying this mark rather than the last line.
LOGIN_PATH_MARKER = "ai-config-login-path="
LOGIN_PATH_COMMAND = f'printf "\\n{LOGIN_PATH_MARKER}%s\\n" "$PATH"'
SYSTEM_FOLDERS = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
LOCAL_BIN = Path(".local") / "bin"
DEFAULT_SHELL = "/bin/sh"
CLAUDE_HOME_VARIABLE = "CLAUDE_CONFIG_DIR"
CODEX_HOME_VARIABLE = "CODEX_HOME"
DEFAULT_REMOTE = "origin"
STATE_FORMAT = 1
RESULT_FORMAT = 1
RECORD_FORMAT = 1
REQUIRED_COMMANDS = ("claude", "codex", "git", "gh", "node")
# Variables that make a library load code while the job's first process starts: glibc's list of those it drops for
# programs that gain privileges (unsecvars.h; read in this laptop's ld.so, 2026-12-08) and OpenSSL's, which hashlib
# loads. The user service manager passes its own variables to every service, so LD_PRELOAD or OPENSSL_CONF set there
# would run inside the administrator's Python; every later step gets an environment the job builds.
CODE_LOADING_VARIABLES = (
    "GCONV_PATH",
    "GETCONF_DIR",
    "GLIBC_TUNABLES",
    "HOSTALIASES",
    "LD_AUDIT",
    "LD_BIND_NOT",
    "LD_BIND_NOW",
    "LD_DEBUG",
    "LD_DEBUG_OUTPUT",
    "LD_DYNAMIC_WEAK",
    "LD_HWCAP_MASK",
    "LD_LIBRARY_PATH",
    "LD_ORIGIN_PATH",
    "LD_PRELOAD",
    "LD_PROFILE",
    "LD_SHOW_AUXV",
    "LD_VERBOSE",
    "LD_WARN",
    "LOCALDOMAIN",
    "LOCPATH",
    "MALLOC_ARENA_MAX",
    "MALLOC_ARENA_TEST",
    "MALLOC_MMAP_MAX_",
    "MALLOC_MMAP_THRESHOLD_",
    "MALLOC_PERTURB_",
    "MALLOC_TOP_PAD_",
    "MALLOC_TRACE",
    "MALLOC_TRIM_THRESHOLD_",
    "NIS_PATH",
    "NLSPATH",
    "OPENSSL_CONF",
    "OPENSSL_ENGINES",
    "OPENSSL_MODULES",
    "RESOLV_HOST_CONF",
    "RES_OPTIONS",
    "TMPDIR",
    "TZDIR",
)
UNIT_NAME = "ai-config-auto-install"
SERVICE_FILE = f"{UNIT_NAME}.service"
TIMER_FILE = f"{UNIT_NAME}.timer"
SYSTEMD_DIRECTORY = Path(".config") / "systemd" / "user"
AGENT_LABEL = "local.ai-config.auto-install"
AGENT_FILE = Path("Library") / "LaunchAgents" / f"{AGENT_LABEL}.plist"
AGENT_LOG = Path("Library") / "Logs" / "ai-config" / "auto-install.log"
BOOTSTRAP_RETRY_SECONDS = 1.0
# Ignore PYTHON* variables and the user site folder but keep the script's own folder on the import path, which -I
# drops, since the job imports the modules installed beside it (launch_agents, atomic_write).
ISOLATION_OPTIONS = ("-E", "-s")
LOG_LIMIT_BYTES = 1024 * 1024
INTERVAL_SECONDS = 15 * 60
INSTALL_SECONDS = 55 * 60
SERVICE_LIMIT = "70min"
GIT_SECONDS = 120.0
SHELL_SECONDS = 20.0
REGISTER_SECONDS = 30.0
JOB_LOCK_WAIT_SECONDS = 60 * 60
LOCK_POLL_SECONDS = 1.0
END_GRACE_SECONDS = 10.0
GROUP_POLL_SECONDS = 0.2
REAP_SECONDS = 5.0
OUTPUT_LINES_KEPT = 100
MISSES_BEFORE_NOTICE = 4
FETCH_MISS = "fetch"
PYTHON_MISS = "python"
# Replaced by the number of misses; a plain mark, since the result text may hold braces that str.format would read.
COUNT_MARK = "<count>"
NORMAL_EXIT_CODES = frozenset({0, 4, 8})
BULLETIN_SOURCE = "공용 설정 자동 설치"
BULLETIN_DETAILS = "자세히: python3 {script} status"
COMPUTER_NAMES = {"darwin": "맥", "linux": "리눅스"}
UNSUPPORTED_MESSAGE = "The scheduled install runs on Linux and macOS only."

MODE_KEY = "mode"
STOP_REASON_KEY = "stop_reason"
WRITERS_UNKNOWN_KEY = "writers_unknown"
# The running mark of the run that may have left a writer, so only processes that could be that run's are checked.
WRITERS_RUN_KEY = "writers_run"
# Where a running mark says the run's processes live on Linux (RunPlace).
BOOT_KEY = "boot"
START_TICKS_KEY = "start_ticks"
CONTROL_GROUP_KEY = "control_group"
PID_NAMESPACE_KEY = "pid_namespace"
PROC = Path("/proc")
BOOT_ID_FILE = Path("sys") / "kernel" / "random" / "boot_id"
PID_NAMESPACE_LINK = Path("self") / "ns" / "pid"
# The line of /proc/<pid>/cgroup that names the process's group under cgroup v2 (cgroups(7)).
UNIFIED_CONTROL_GROUP_PREFIX = "0::"
# Fields of /proc/<pid>/stat counted after the command name: the state and the start in clock ticks after boot (proc(5)
# fields 3 and 22).
STAT_STATE_FIELD = 0
# The states proc(5) gives a process that has ended and waits for its parent, or is going away.
ENDED_STATES = frozenset({"Z", "X", "x"})
STAT_START_FIELD = 19
PROCESS_LOOKS = 3
PROCESS_LOOK_PAUSE_SECONDS = 1.0
RUNNING_KEY = "running"
LAST_KEY = "last"
CHECK_KEY = "check"
PENDING_KEY = "pending_notices"
ANNOUNCED_KEY = "announced"
MISSES_KEY = "misses"
NOTICED_MISSES_KEY = "noticed_misses"
ENVIRONMENT_KEY = "environment"
OUTPUT_KEY = "output_tail"
FORMAT_KEY = "format"
RUN_ID_KEY = "run_id"
AT_KEY = "at"
TEXT_KEY = "text"
KIND_KEY = "kind"
OUTCOME_KEY = "outcome"
NOTICE_KEY = "notice"
SELECTED_KEY = "selected"
INSTALLED_KEY = "installed"
COMMIT_KEY = "commit"
PYTHON_KEY = "python"
PATH_KEY = "path"
CLAUDE_HOME_KEY = "claude_home"
CODEX_HOME_KEY = "codex_home"
REMOTE_KEY = "remote"
JOB_KEY = "job"
# Read once at enable and given to every run, since install.py picks the login shell it checks and the global Git
# ignore file by them: the shell from the account database, the config folder empty when enable's environment had none.
SHELL_KEY = "shell"
XDG_CONFIG_HOME_KEY = "xdg_config_home"
# What enable prints of what it recorded, by name.
SHOWN_ENVIRONMENT = (
    ("Python", PYTHON_KEY),
    ("Job", JOB_KEY),
    ("Claude folder", CLAUDE_HOME_KEY),
    ("Codex folder", CODEX_HOME_KEY),
    ("Repository", REMOTE_KEY),
)


class Mode(str, Enum):
    OFF = "off"
    ON = "on"
    STOPPED = "stopped"


# A stopped job keeps its schedule, whose runs only say they have nothing to do, so its files stay registered.
REGISTERED_MODES = frozenset({Mode.ON.value, Mode.STOPPED.value})


class Notice(str, Enum):
    NONE = "none"
    ONCE = "once"
    AFTER_REPEATS = "after-repeats"
    STOP = "stop"


class JobError(Exception):
    """A step of enable, disable, or status could not be done; the message says which and why."""


class ScheduleRestoreError(JobError):
    """A failed registration whose earlier schedule could not be put back either, so what is registered is unknown."""


@dataclass(frozen=True)
class Paths:
    home: Path

    @property
    def job(self) -> Path:
        return self.home / STATE_DIRECTORY / JOB_DIRECTORY

    @property
    def clone(self) -> Path:
        return self.job / CLONE_DIRECTORY

    @property
    def state(self) -> Path:
        return self.job / STATE_FILE

    @property
    def lock(self) -> Path:
        return self.job / JOB_LOCK_FILE

    @property
    def archive(self) -> Path:
        return self.job / ARCHIVE_DIRECTORY

    @property
    def approved(self) -> Path:
        return self.job / APPROVED_FILE

    @property
    def installed_record(self) -> Path:
        return self.home / STATE_DIRECTORY / INSTALLED_RECORD_FILE

    @property
    def bulletin(self) -> Path:
        return self.home / BULLETIN_PATH

    @property
    def systemd(self) -> Path:
        return self.home / SYSTEMD_DIRECTORY

    @property
    def agent(self) -> Path:
        return self.home / AGENT_FILE

    @property
    def agent_log(self) -> Path:
        return self.home / AGENT_LOG


@dataclass(frozen=True)
class RunResult:
    """The fields of the installer's result line the job acts on or keeps for the session-start check."""

    notice: Notice
    writers_unknown: bool
    outcome: str
    text: str
    selected: str | None
    installed: str | None
    check: dict[str, Any] | None


@dataclass(frozen=True)
class StepResult:
    """output is what the installer wrote to standard output, where its result line is, and errors what it wrote to
    standard error, kept apart so a warning written last cannot take that line's place."""

    exit_code: int | None
    timed_out: bool
    output: str
    group_empty: bool = True
    errors: str = ""


@dataclass(frozen=True)
class RunPlace:
    """Where a run's processes live on Linux, read from /proc when the run starts: the boot it ran in, when its job
    process started in clock ticks after that boot, its control group, and the process id namespace whose processes
    its /proc lists; a field is None where it was not read."""

    boot: str | None
    start_ticks: int | None
    control_group: str | None
    pid_namespace: str | None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=("run", "enable", "disable", "status", "approve"))
    parser.add_argument(
        "parts",
        nargs="*",
        help="with approve: parts of a line only this computer has, which later runs then accept; put -- before a part that starts with -",
    )
    parser.add_argument(
        "--remote", help="with enable: the repository to install from (default: the recorded checkout's origin)"
    )
    options = parser.parse_args()
    paths = Paths(Path.home())

    if bool(options.parts) != (options.command == "approve"):
        parser.error("approve takes one or more parts of a line, and the other commands take none")
    elif options.remote is not None and options.command != "enable":
        parser.error("--remote goes only with enable")
    elif sys.platform not in COMPUTER_NAMES:
        print(UNSUPPORTED_MESSAGE, file=sys.stderr)
        return 2
    elif options.command == "run":
        return run_job(paths)
    else:
        return run_command(paths, options.command, options.remote, options.parts)


def run_command(paths: Paths, command: str, remote: str | None, parts: Sequence[str]) -> int:
    try:
        if command == "enable":
            enable(paths, remote)
        elif command == "disable":
            disable(paths)
        elif command == "approve":
            approve(paths, parts)
        else:
            print_status(paths)
        return 0
    except JobError as error:
        print(f"auto-install {command}: {error}", file=sys.stderr)
        return 1


def run_job(paths: Paths) -> int:
    """One scheduled run; another run, enable, or disable holding the job lock means this one has nothing to do."""
    paths.job.mkdir(parents=True, exist_ok=True)
    with open_lock(paths.lock) as descriptor:
        if take_lock_if_free(descriptor):
            ScheduledRun(paths).run()
        else:
            log("Another run, enable, or disable holds the job lock; nothing to do.")
    return 0


class ScheduledRun:
    def __init__(self, paths: Paths):
        self._paths = paths
        self._state = read_state(paths.state)

    def run(self) -> None:
        """The result and the notices it queued are saved together before any is posted, and posted ones are taken off
        the queue only afterwards, so a notice is posted at least once even when the run ends between the two."""
        rotate_agent_log(self._paths)
        mode = self._state.get(MODE_KEY)

        if mode != Mode.ON.value:
            log(f"The job is {mode or Mode.OFF.value}; nothing to do.")
        elif self._state.get(RUNNING_KEY):
            self._stop_cut_off_run()
        else:
            self._install()
        write_state(self._paths.state, self._state)
        self._post_pending_notices()
        write_state(self._paths.state, self._state)

    def _install(self) -> None:
        environment = self._state.get(ENVIRONMENT_KEY)

        if not isinstance(environment, dict) or not is_environment(environment):
            self._stop("작업 환경 기록이 없거나 읽을 수 없어 아무것도 바꾸지 않고", False)
        else:
            self._install_on_held_python(environment)

    def _install_on_held_python(self, environment: Mapping[str, str]) -> None:
        """A check that could not run, such as one past its time limit on a busy computer, only skips this run; a
        Python that is not the recorded one or that this account can now change stops the job."""
        python = read_recorded_python_state(environment[PYTHON_KEY])

        if python is PythonState.CHANGED:
            self._stop(
                "이 작업을 돌리는 Python이 켤 때 기록한 것과 다르거나 이 계정이 바꿀 수 있게 되어 아무것도 바꾸지 않고",
                False,
            )
        elif python is PythonState.UNREAD:
            self._count_miss(
                PYTHON_MISS,
                f"Checking {sys.executable} failed; this run installs nothing",
                f"이 작업을 돌리는 Python 확인이 {COUNT_MARK}번 이어서 돌지 못해 설치를 쉬는 중(15분마다 다시 시도) · 할 일: 컴퓨터가 바쁜지, 그 Python이 그대로인지 볼 것",
            )
        else:
            self._clear_miss(PYTHON_MISS)
            if self._update_clone(environment):
                self._run_installer(environment)

    def _update_clone(self, environment: Mapping[str, str]) -> bool:
        problem = update_clone(self._paths, environment)

        if problem is None:
            self._clear_miss(FETCH_MISS)
            return True
        else:
            self._count_miss(
                FETCH_MISS,
                f"Fetching into {self._paths.clone} failed: {problem}",
                f"저장소에서 받아 오기가 {COUNT_MARK}번 이어서 실패해 설치를 쉬는 중(15분마다 다시 시도) · 할 일: 망과 저장소 읽기 권한을 볼 것",
            )
            return False

    def _run_installer(self, environment: Mapping[str, str]) -> None:
        run_id = secrets.token_hex(8)

        self._state[RUNNING_KEY] = {RUN_ID_KEY: run_id, AT_KEY: now_text(), **describe_run_place(PROC)}
        write_state(self._paths.state, self._state)
        step = run_step(make_installer_arguments(self._paths), make_environment(environment, self._paths.home, run_id))
        text = join_step_output(step)

        self._state[OUTPUT_KEY] = text.splitlines()[-OUTPUT_LINES_KEPT:]
        if text:
            print(text)
        self._take_result(step)
        self._state[RUNNING_KEY] = None

    def _take_result(self, step: StepResult) -> None:
        result = read_run_result(step.output)
        problem = describe_result_problem(step, result)

        if result is None or problem is not None:
            self._stop(f"설치 도구의 결과를 믿을 수 없어({problem}) 더 돌리지 않고", True)
        else:
            self._act_on(result)

    def _act_on(self, result: RunResult) -> None:
        self._state[LAST_KEY] = {
            OUTCOME_KEY: result.outcome,
            NOTICE_KEY: result.notice.value,
            TEXT_KEY: result.text,
            SELECTED_KEY: result.selected,
            INSTALLED_KEY: result.installed,
            AT_KEY: now_text(),
        }
        if result.check is not None:
            self._state[CHECK_KEY] = result.check
        log(f"{result.outcome}: {result.text}")
        if result.notice is Notice.STOP or result.writers_unknown:
            self._stop(f"{result.text} 그래서", result.writers_unknown)
        elif result.notice is Notice.AFTER_REPEATS:
            self._count_miss(
                result.outcome,
                result.text,
                f"설치가 {COUNT_MARK}번 이어서 쉬었음({result.outcome}: {result.text}) · 할 일: 설치 잠금을 쥔 프로세스가 멈췄는지 볼 것",
            )
        else:
            self._clear_all_misses()
            self._announce(result)

    def _announce(self, result: RunResult) -> None:
        """A "once" notice is posted again only after a run with no notice, so a drift that stays is said once."""
        key = f"{result.outcome}\t{result.text}"

        if result.notice is Notice.NONE:
            self._state[ANNOUNCED_KEY] = None
        elif self._state.get(ANNOUNCED_KEY) != key:
            self._state[ANNOUNCED_KEY] = key
            queue_notice(self._state, result.outcome, f"{result.text} · 할 일: 저장소 설정을 맡은 세션이 볼 것")

    def _stop_cut_off_run(self) -> None:
        """Stopped before the running mark is cleared, so the stop keeps when that run started."""
        started = read_run_start(self._state)

        self._stop(f"지난 실행({started or '시각 모름'})이 결과 없이 끊긴 흔적이 있어 아무것도 바꾸지 않고", True)
        self._state[RUNNING_KEY] = None

    def _stop(self, reason: str, writers_unknown: bool) -> None:
        self._state[MODE_KEY] = Mode.STOPPED.value
        self._state[STOP_REASON_KEY] = reason
        if writers_unknown and not self._state.get(WRITERS_UNKNOWN_KEY):
            self._state[WRITERS_RUN_KEY] = self._state.get(RUNNING_KEY) or make_unplaced_mark()
        self._state[WRITERS_UNKNOWN_KEY] = bool(self._state.get(WRITERS_UNKNOWN_KEY)) or writers_unknown
        remain = " · 남은 프로세스가 있을 수 있어 다시 켜기 전에 enable이 확인함" if writers_unknown else ""
        queue_notice(
            self._state,
            Notice.STOP.value,
            f"{reason} 자동 설치를 멈춤{remain} · 할 일: 저장소 설정을 맡은 세션이 status와 기록을 보고 고친 뒤 enable로 다시 켤 것",
        )
        log(f"Stopped: {reason}")

    def _count_miss(self, name: str, log_text: str, notice: str) -> None:
        misses = self._read_misses()
        count = misses.get(name, 0) + 1
        noticed = self._read_noticed_misses()

        misses[name] = count
        self._state[MISSES_KEY] = misses
        log(f"{log_text} ({count} in a row)")
        if count >= MISSES_BEFORE_NOTICE and name not in noticed:
            self._state[NOTICED_MISSES_KEY] = [*noticed, name]
            queue_notice(self._state, name, notice.replace(COUNT_MARK, str(count)))

    def _clear_miss(self, name: str) -> None:
        self._state[MISSES_KEY] = {key: value for key, value in self._read_misses().items() if key != name}
        self._state[NOTICED_MISSES_KEY] = [key for key in self._read_noticed_misses() if key != name]

    def _clear_all_misses(self) -> None:
        fetch = self._read_misses().get(FETCH_MISS)

        self._state[MISSES_KEY] = {} if fetch is None else {FETCH_MISS: fetch}
        self._state[NOTICED_MISSES_KEY] = [key for key in self._read_noticed_misses() if key == FETCH_MISS]

    def _read_misses(self) -> dict[str, int]:
        misses = self._state.get(MISSES_KEY)

        if isinstance(misses, dict):
            return {str(key): value for key, value in misses.items() if type(value) is int}
        else:
            return {}

    def _read_noticed_misses(self) -> list[str]:
        noticed = self._state.get(NOTICED_MISSES_KEY)

        return [str(name) for name in noticed] if isinstance(noticed, list) else []

    def _post_pending_notices(self) -> None:
        pending = read_pending_notices(self._state)
        left = [entry for entry in pending if not post_bulletin(self._paths.bulletin, entry[TEXT_KEY])]

        self._state[PENDING_KEY] = left


def make_installer_arguments(paths: Paths) -> list[str]:
    """The installer runs on this run's own Python, which the run has just checked against the record."""
    script = paths.clone / INSTALL_SCRIPT

    return [sys.executable, *ISOLATION_OPTIONS, str(script), "--from-upstream", "--unattended", "--apply"]


def make_environment(environment: Mapping[str, str], home: Path, run_id: str | None) -> dict[str, str]:
    """The environment recorded at enable, not the login shell's, so a slow or asking shell setup cannot stop a run. Only
    a run's own steps carry its mark, so the clone's Git outside one is never taken for a run's leftover."""
    variables = {
        "HOME": str(home),
        "PATH": environment[PATH_KEY],
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "GIT_TERMINAL_PROMPT": "0",
        "GCM_INTERACTIVE": "never",
        CLAUDE_HOME_VARIABLE: environment[CLAUDE_HOME_KEY],
        CODEX_HOME_VARIABLE: environment[CODEX_HOME_KEY],
        **make_git_settings(),
    }

    if run_id:
        variables[RUN_VARIABLE] = run_id
    for name in ("USER", "LOGNAME", "TMPDIR", "XDG_RUNTIME_DIR", "SSH_AUTH_SOCK"):
        if name in os.environ:
            variables[name] = os.environ[name]
    for name, key in (("SHELL", SHELL_KEY), ("XDG_CONFIG_HOME", XDG_CONFIG_HOME_KEY)):
        if environment.get(key):
            variables[name] = environment[key]
    return variables


def make_git_settings() -> dict[str, str]:
    """GIT_SETTINGS as Git reads them from the environment (git-config(1), Git 2.31 and later); an older Git ignores
    them and detaches its upkeep as before."""
    settings = {"GIT_CONFIG_COUNT": str(len(GIT_SETTINGS))}

    for index, (key, value) in enumerate(GIT_SETTINGS):
        settings[f"GIT_CONFIG_KEY_{index}"] = key
        settings[f"GIT_CONFIG_VALUE_{index}"] = value
    return settings


def update_clone(paths: Paths, environment: Mapping[str, str]) -> str | None:
    """Point the job's own clone at the recorded remote, fetch, and move it to the tip of the default branch; None when
    that worked. The recorded environment is the clone's only source, so an enable that failed after changing the
    clone cannot leave it fetching elsewhere."""
    clone = paths.clone
    git_environment = make_environment(environment, paths.home, None)
    commands = (
        ["git", "-C", str(clone), "remote", "set-url", DEFAULT_REMOTE, environment[REMOTE_KEY]],
        ["git", "-C", str(clone), "fetch", "--quiet", "--prune", DEFAULT_REMOTE],
        ["git", "-C", str(clone), "remote", "set-head", DEFAULT_REMOTE, "--auto"],
        ["git", "-C", str(clone), "checkout", "--quiet", "--force", "--detach", f"refs/remotes/{DEFAULT_REMOTE}/HEAD"],
    )

    try:
        removed = remove_stale_git_locks(clone)
    except OSError as error:
        return f"lock files a stopped Git left in {clone} could not be removed ({error})"
    if removed:
        log(f"Removed lock files a stopped Git left in the clone: {', '.join(removed)}")
    for command in commands:
        result = run_git(command, git_environment)

        if result.returncode != 0:
            return f"{' '.join(command[3:5])} ended with exit code {result.returncode}: {result.stderr.strip()[-300:]}"
    return None


def remove_stale_git_locks(clone: Path) -> list[str]:
    """Only the job writes in its clone, every Git there runs under the job lock this caller holds, and none of them
    leaves its upkeep running (GIT_SETTINGS), so a lock file found now was left by a Git stopped mid-command, by a time
    limit or a shutdown, and would fail every later run (review of the code r3, 2026-12-07)."""
    git_folder = clone / ".git"
    locks = [*git_folder.glob(f"*{GIT_LOCK_SUFFIX}"), *(git_folder / "refs").rglob(f"*{GIT_LOCK_SUFFIX}")]
    removed = []

    for lock in locks:
        with suppress(FileNotFoundError):
            lock.unlink()
            removed.append(str(lock.relative_to(clone)))
    return removed


def run_git(arguments: Sequence[str], environment: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(arguments),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_SECONDS,
            env=dict(environment),
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(list(arguments), 124, "", f"it took longer than {GIT_SECONDS:.0f} seconds")


def run_step(arguments: Sequence[str], environment: Mapping[str, str]) -> StepResult:
    """The installer runs in a process group of its own, so a run past its time is ended whole."""
    process = subprocess.Popen(
        list(arguments),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=dict(environment),
        start_new_session=True,
    )

    try:
        output, errors = process.communicate(timeout=INSTALL_SECONDS)
    except subprocess.TimeoutExpired:
        is_empty = end_process_group(process, END_GRACE_SECONDS)
        output, errors = read_remaining_output(process)

        return StepResult(None, True, output, is_empty, errors)
    else:
        return StepResult(process.returncode, False, output, errors=errors)


def end_process_group(process: subprocess.Popen[str], grace_seconds: float) -> bool:
    """Ask the whole group to stop, then kill what is left of it; True only when the group is seen empty."""
    deadline = time.monotonic() + grace_seconds

    signal_group(process.pid, signal.SIGTERM)
    while is_group_alive(process) and time.monotonic() < deadline:
        time.sleep(GROUP_POLL_SECONDS)
    signal_group(process.pid, signal.SIGKILL)
    deadline = time.monotonic() + REAP_SECONDS
    while is_group_alive(process) and time.monotonic() < deadline:
        time.sleep(GROUP_POLL_SECONDS)
    return not is_group_alive(process)


def signal_group(group: int, signal_number: int) -> None:
    """macOS answers EPERM rather than ESRCH for a group whose members have all ended but are not yet reaped (seen
    2026-12-17 on Python 3.9 and 3.12), so neither means a member is left to signal."""
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(group, signal_number)


def is_group_alive(process: subprocess.Popen[str]) -> bool:
    """macOS answers EPERM while ended members, such as a grandchild the system has not reaped yet, are left; the direct
    child may also have ended between the reap and the question, so the question is asked once more after reaping
    again, and EPERM then counts as alive and the caller keeps polling until they are gone."""
    process.poll()
    try:
        os.killpg(process.pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        process.poll()
        return is_group_signalable(process.pid)
    else:
        return True


def is_group_signalable(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    else:
        return True


def read_remaining_output(process: subprocess.Popen[str]) -> tuple[str, str]:
    try:
        output, errors = process.communicate(timeout=REAP_SECONDS)
    except subprocess.TimeoutExpired:
        return "", ""
    else:
        return output, errors


def join_step_output(step: StepResult) -> str:
    """Both channels for a person, standard error last, where an installer says why it stopped."""
    return "\n".join(part.strip() for part in (step.output, step.errors) if part.strip())


def read_run_result(output: str) -> RunResult | None:
    """Only the last line of standard output counts, split at newlines only, since JSON written with ensure_ascii=False
    keeps U+2028, U+2029, and U+0085 as they are and splitlines() would split it there (#207); an action the job does
    not know, or a field of the wrong type, reads as no result."""
    lines = [line for line in output.split("\n") if line.strip()]

    try:
        document = json.loads(lines[-1]) if lines else None
    except ValueError:
        return None
    else:
        return make_run_result(document)


def make_run_result(document: object) -> RunResult | None:
    if isinstance(document, dict) and is_result_document(document):
        check = document.get(CHECK_KEY)

        return RunResult(
            notice=Notice(document[NOTICE_KEY]),
            writers_unknown=document[WRITERS_UNKNOWN_KEY],
            outcome=document[OUTCOME_KEY],
            text=document[TEXT_KEY],
            selected=read_optional_text(document.get(SELECTED_KEY)),
            installed=read_optional_text(document.get(INSTALLED_KEY)),
            check=check if isinstance(check, dict) else None,
        )
    else:
        return None


def is_result_document(document: Mapping[str, Any]) -> bool:
    """The format must be the integer 1, since True and 1.0 compare equal to it in Python."""
    return (
        type(document.get(FORMAT_KEY)) is int
        and document[FORMAT_KEY] == RESULT_FORMAT
        and document.get(NOTICE_KEY) in {notice.value for notice in Notice}
        and isinstance(document.get(WRITERS_UNKNOWN_KEY), bool)
        and isinstance(document.get(OUTCOME_KEY), str)
        and isinstance(document.get(TEXT_KEY), str)
    )


def read_optional_text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def describe_result_problem(step: StepResult, result: RunResult | None) -> str | None:
    """A result that disagrees with how the installer ended is not trusted: a failure exit with no notice, or none."""
    if step.timed_out:
        return f"it ran past {INSTALL_SECONDS // 60} minutes and was ended"
    elif result is None:
        return f"exit code {step.exit_code} with no result line it could read"
    elif step.exit_code != 0 and result.notice is Notice.NONE:
        return f"exit code {step.exit_code} with a result that needs no notice"
    else:
        return None


def enable(paths: Paths, remote: str | None) -> None:
    """Take the job lock, check that no writer of an earlier run remains, record the environment, prepare the clone,
    and mark the job on; then, with the lock released, register the schedule. launchd starts the agent as it loads it
    (RunAtLoad), and that run must find the lock free and the job on to be the first run, so macOS needs no separate
    start (review of the code, 2026-12-17); systemd's timer waits its interval, so Linux starts the service once."""
    paths.job.mkdir(parents=True, exist_ok=True)
    with hold_job_lock(paths):
        state = read_state(paths.state)
        check_no_writers_left(state)
        check_installed_record(paths)
        check_account_home(paths)
        environment = record_environment(paths, remote)
        prepare_clone(paths, environment)
        earlier = copy.deepcopy(state)

        state.update(
            {
                MODE_KEY: Mode.ON.value,
                STOP_REASON_KEY: None,
                WRITERS_UNKNOWN_KEY: False,
                WRITERS_RUN_KEY: None,
                RUNNING_KEY: None,
                MISSES_KEY: {},
                NOTICED_MISSES_KEY: [],
                ENVIRONMENT_KEY: environment,
            },
        )
        write_state(paths.state, state)
    print_recorded_environment(environment)
    register_or_put_back(paths, environment, earlier)
    try:
        start_first_run()
    except JobError as error:
        print(f"The scheduled install is on, but its first run did not start ({error}); it runs within 15 minutes.")
    else:
        print(f"The scheduled install is on and its first run has started; see the result with `{sys.argv[0]} status`.")


def check_account_home(paths: Paths) -> None:
    """The schedule runs as this account, so enable works only in the account's own home, whatever HOME the line that
    ran it set (review of the code r3, 2026-12-07)."""
    home = Path(read_account().pw_dir)

    if paths.home.resolve() != home.resolve():
        raise JobError(f"enable works only in this account's home {home}, not in {paths.home}")


def read_account() -> pwd.struct_passwd:
    """This account's entry in the account database, which no variable of the calling line changes."""
    return pwd.getpwuid(os.getuid())


def print_recorded_environment(environment: Mapping[str, str]) -> None:
    """What every later run uses, said once, so a person sees where it installs and which programs it runs."""
    for name, key in SHOWN_ENVIRONMENT:
        print(f"{name}: {environment[key]}")


def register_or_put_back(paths: Paths, environment: Mapping[str, str], earlier: dict[str, Any]) -> None:
    """A registration that fails puts the earlier state back, as its schedule files were; when the earlier schedule
    could not be put back either, what runs is unknown, so the job is left stopped, with a notice queued for the
    bulletin, before the error goes on (review of the code, 2026-12-07)."""
    try:
        register_schedule(paths, environment, earlier.get(MODE_KEY) in REGISTERED_MODES)
    except ScheduleRestoreError as error:
        with hold_job_lock(paths):
            state = read_state(paths.state)
            state.update({MODE_KEY: Mode.STOPPED.value, STOP_REASON_KEY: f"예약 되살리기 실패: {error}"})
            queue_notice(
                state,
                Notice.STOP.value,
                "예약을 바꾸다 실패했고 이전 예약을 되살리지도 못해 자동 설치를 멈춤 · 할 일: 저장소 설정을 맡은 세션이 status를 보고 enable로 다시 켤 것",
            )
            write_state(paths.state, state)
        raise
    except JobError:
        with hold_job_lock(paths):
            write_state(paths.state, earlier)
        raise


def disable(paths: Paths) -> None:
    """Stop future runs only: the installed setup, the state, and the clone stay as they are."""
    paths.job.mkdir(parents=True, exist_ok=True)
    with hold_job_lock(paths):
        state = read_state(paths.state)
        state[MODE_KEY] = Mode.OFF.value
        write_state(paths.state, state)
        unregister_schedule(paths)
    print("The scheduled install is off; what it installed stays as it is.")


def approve(paths: Paths, parts: Sequence[str]) -> None:
    """Add parts of a line only this computer has to the list the unattended install accepts. Approving one is the
    person's decision, which the bypass guard asks about, and the list lies in the folder the settings and the guard keep
    tools from writing, so this command is how a session records it (review of the code, 2026-12-07)."""
    check_approvable_parts(parts)
    paths.job.mkdir(parents=True, exist_ok=True)
    with hold_job_lock(paths):
        text = read_approved_text(paths.approved)
        listed = {line.strip() for line in text.splitlines()}
        given = list(dict.fromkeys(part.strip() for part in parts))
        added = [part for part in given if part not in listed]
        start = text if not text or text.endswith("\n") else f"{text}\n"

        if added:
            write_atomically(paths.approved, (start + "".join(f"{part}\n" for part in added)).encode())
    print(f"Approved {len(added)} new part(s) in {paths.approved}; {len(given) - len(added)} already listed.")


def check_approvable_parts(parts: Sequence[str]) -> None:
    """Each part must come back from the install's list reader as exactly the one line it was given, and match as the
    question asking about it shows it, so a character that splits a line (str.splitlines splits at eight more than the
    newline) or does not print is refused, as is a line the reader skips as a comment (review of the code r3,
    2026-12-07)."""
    for part in parts:
        if not is_approvable_part(part):
            raise JobError(f"{part!r} cannot be approved: give one line of visible text that does not start with #")


def is_approvable_part(part: str) -> bool:
    stripped = part.strip()

    return bool(stripped) and stripped.isprintable() and not stripped.startswith(APPROVED_COMMENT_MARK)


def read_approved_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except (OSError, ValueError) as error:
        raise JobError(f"{path} could not be read as text ({error})") from error


def check_no_writers_left(state: Mapping[str, Any]) -> None:
    """A run that left its running mark, or whose result could not rule out a step still writing, may have left a
    writer, which must end before a new run; the marks are cleared only after this check passes."""
    if state.get(WRITERS_UNKNOWN_KEY) or state.get(RUNNING_KEY):
        place = read_run_place(state.get(WRITERS_RUN_KEY) or state.get(RUNNING_KEY))
        writers = find_job_processes(place)

        if writers is None:
            raise JobError(describe_unknown_writers(place))
        elif writers:
            raise JobError(f"processes of an earlier run are still running ({', '.join(map(str, writers))})")


def describe_unknown_writers(place: RunPlace) -> str:
    """Without where the run lived, a process this login always hides, such as the user manager, counts, so on Linux
    only a restart clears it (review of the code r3, 2026-12-07)."""
    if sys.platform != "darwin" and (place.start_ticks is None or place.control_group is None):
        return "an earlier run ended without a result and where it ran is not recorded (the state file was damaged, say), so a process it left cannot be ruled out before a restart; run enable again after restarting the computer, which ends every process a run started"
    else:
        return "an earlier run ended without a result, and a process that could be its own hides its environment or cannot be seen from here (a sandbox, say); try again once it ends, from an ordinary terminal, or after restarting the computer, which ends every process a run started"


def make_unplaced_mark() -> dict[str, str | None]:
    """A mark that keeps only the boot, for writers of a run whose place is not known, which only a restart clears."""
    return {AT_KEY: now_text(), BOOT_KEY: read_boot_id(PROC)}


def read_run_start(state: Mapping[str, Any]) -> str | None:
    running = state.get(RUNNING_KEY)

    return running.get(AT_KEY) if isinstance(running, dict) and isinstance(running.get(AT_KEY), str) else None


def describe_run_place(proc: Path) -> dict[str, str | int | None]:
    """This process's place, kept in the running mark; on macOS, which has no /proc, every field is None."""
    this = proc / "self"

    return {
        BOOT_KEY: read_boot_id(proc),
        START_TICKS_KEY: read_own_start_ticks(this),
        CONTROL_GROUP_KEY: read_control_group(this),
        PID_NAMESPACE_KEY: read_pid_namespace(proc),
    }


def read_own_start_ticks(entry: Path) -> int | None:
    try:
        return read_start_ticks(read_stat_fields(entry))
    except OSError:
        return None


def read_run_place(mark: object) -> RunPlace:
    """The place a running mark kept; a field it lacks, or one of the wrong type, reads as unknown."""
    fields = mark if isinstance(mark, dict) else {}
    boot = fields.get(BOOT_KEY)
    start_ticks = fields.get(START_TICKS_KEY)
    control_group = fields.get(CONTROL_GROUP_KEY)
    pid_namespace = fields.get(PID_NAMESPACE_KEY)

    return RunPlace(
        boot=boot if isinstance(boot, str) else None,
        start_ticks=start_ticks if type(start_ticks) is int else None,
        control_group=control_group if isinstance(control_group, str) else None,
        pid_namespace=pid_namespace if isinstance(pid_namespace, str) else None,
    )


def find_job_processes(place: RunPlace) -> list[int] | None:
    """Processes that carry a run's id in their environment, found by the id alone without keeping the rest; None when
    the list, or a process that could be the run's, could not be read. On macOS a process whose environment ps cannot
    show is not seen; on Linux one that hides its environment counts only when it could be the run's. For a scheduled
    run, systemd also ends every process the run left on Linux, and launchd those left in its process group on macOS."""
    if sys.platform == "darwin":
        return find_marked_processes_with_ps()
    else:
        return find_settled_marked_processes(PROC, place)


def find_settled_marked_processes(proc: Path, place: RunPlace) -> list[int] | None:
    """Nothing a run started outlives a restart, so a run of another boot left none. A /proc of another process id
    namespace than the run's, as inside a sandbox, may not list the run's processes, so it clears none (review of the
    code r3, 2026-12-07). Otherwise it looks again a moment later while a hidden process could be the run's, since the
    sandboxes other sessions start hide their environment and end within seconds (1 look in 60 on the laptop,
    2026-12-06), while a run's leftover is still there at the last look."""
    boot = read_boot_id(proc)

    if place.boot is not None and boot is not None and place.boot != boot:
        return []
    elif place.pid_namespace is not None and read_pid_namespace(proc) != place.pid_namespace:
        return None
    else:
        looks = 1
        found = find_marked_processes_in_proc(proc, place)

        while found is None and looks < PROCESS_LOOKS:
            time.sleep(PROCESS_LOOK_PAUSE_SECONDS)
            found = find_marked_processes_in_proc(proc, place)
            looks += 1
        return found


class ProcessReading(Enum):
    MARKED = "marked"
    UNMARKED = "unmarked"
    UNREADABLE = "unreadable"
    # Another user's process, or one that ended while the list was read.
    OTHER = "other"


def find_marked_processes_in_proc(proc: Path, place: RunPlace) -> list[int] | None:
    """This user's processes carrying a run's mark. Some of this user's processes always hide their environment, such
    as the user manager, an ssh login, a key agent, and the sandboxes other sessions start, so one that does counts as
    unknown only when it could be the run's."""
    marker = f"{RUN_VARIABLE}=".encode()
    uid = os.getuid()
    found = []

    try:
        entries = [entry for entry in proc.iterdir() if entry.name.isdigit() and int(entry.name) != os.getpid()]
    except OSError:
        return None
    for entry in entries:
        reading = read_process_mark(entry, marker, uid)

        if reading is ProcessReading.MARKED:
            found.append(int(entry.name))
        elif reading is ProcessReading.UNREADABLE and could_be_run_process(entry, place):
            return None
    return sorted(found)


def read_process_mark(entry: Path, marker: bytes, uid: int) -> ProcessReading:
    """A process whose owner cannot be read is unreadable, not another user's, so only its place can clear it (review of
    the code r3, 2026-12-07)."""
    try:
        owner = read_real_uid(entry)
    except (OSError, ValueError, IndexError, StopIteration):
        return ProcessReading.UNREADABLE
    else:
        return read_environment_mark(entry, marker) if owner == uid else ProcessReading.OTHER


def read_environment_mark(entry: Path, marker: bytes) -> ProcessReading:
    try:
        variables = (entry / "environ").read_bytes().split(b"\0")
    except (FileNotFoundError, ProcessLookupError):
        return ProcessReading.OTHER
    except OSError:
        return ProcessReading.UNREADABLE
    else:
        return ProcessReading.MARKED if any(item.startswith(marker) for item in variables) else ProcessReading.UNMARKED


def read_real_uid(entry: Path) -> int | None:
    """The real user id from the status file, which every user may read; None when the process has ended, and any other
    failure to read it raised."""
    try:
        lines = (entry / "status").read_text(encoding="utf-8", errors="replace").splitlines()
    except (FileNotFoundError, ProcessLookupError):
        return None
    else:
        return next(int(line.split()[1]) for line in lines if line.startswith("Uid:"))


def could_be_run_process(entry: Path, place: RunPlace) -> bool:
    """Still running, not started before the run's job process, and in the run's control group or one below it, since a
    child starts in its parent's group and only a service manager moves it. The kernel keeps both for a process that
    hides its environment, and neither moves with the clock, while the user manager, its key agents, and the processes
    of other terminals lie in groups of their own (review of the code, 2026-12-07). A process that ended while the list
    was read hides its environment too, and writes nothing more (seen on the laptop with other test runs going,
    2026-12-06). A stat file that is there but cannot be read clears nothing (review of the code r3, 2026-12-07)."""
    try:
        fields = read_stat_fields(entry)
    except (FileNotFoundError, ProcessLookupError):
        return False
    except OSError:
        return True
    else:
        started = read_start_ticks(fields)
        has_ended = bool(fields) and fields[STAT_STATE_FIELD] in ENDED_STATES
        is_older = place.start_ticks is not None and started is not None and started < place.start_ticks

        return not (has_ended or is_older) and is_in_control_group(read_control_group(entry), place.control_group)


def is_in_control_group(group: str | None, run_group: str | None) -> bool:
    """A group that could not be read, on either side, counts as inside, so it never clears a process."""
    return run_group is None or group is None or group == run_group or group.startswith(f"{run_group.rstrip('/')}/")


def read_stat_fields(entry: Path) -> list[str]:
    """The fields of the stat file after the command name, which may itself hold spaces and parentheses."""
    text = (entry / "stat").read_text(encoding="utf-8", errors="replace")

    return text[text.rfind(")") + 1 :].split()


def read_start_ticks(fields: Sequence[str]) -> int | None:
    """When the process started, in clock ticks after boot."""
    try:
        return int(fields[STAT_START_FIELD])
    except (ValueError, IndexError):
        return None


def read_pid_namespace(proc: Path) -> str | None:
    """The process id namespace this process is in, such as pid:[4026531836] (pid_namespaces(7))."""
    try:
        return os.readlink(proc / PID_NAMESPACE_LINK)
    except OSError:
        return None


def read_boot_id(proc: Path) -> str | None:
    """The kernel's id for this boot, new at every start of the computer (proc(5))."""
    try:
        return (proc / BOOT_ID_FILE).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def read_control_group(entry: Path) -> str | None:
    """The process's cgroup v2 group, which every user may read, even for a process that hides its environment."""
    try:
        lines = (entry / "cgroup").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    else:
        groups = [
            line.removeprefix(UNIFIED_CONTROL_GROUP_PREFIX)
            for line in lines
            if line.startswith(UNIFIED_CONTROL_GROUP_PREFIX)
        ]
        return groups[0] if groups else None


def find_marked_processes_with_ps() -> list[int] | None:
    """ps -E adds each process's environment to its command line; -x includes processes without a terminal."""
    try:
        result = subprocess.run(
            ["ps", "-xE", "-ww", "-o", "pid=,command="],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=REGISTER_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    else:
        return read_marked_pids(result.stdout)


def read_marked_pids(listing: str) -> list[int]:
    marker = f"{RUN_VARIABLE}="
    found = []

    for line in listing.splitlines():
        pid, _, command = line.strip().partition(" ")
        if pid.isdigit() and marker in command and int(pid) != os.getpid():
            found.append(int(pid))
    return sorted(found)


def check_installed_record(paths: Paths) -> None:
    """The first install is by hand, which records the installed commit the scheduled run starts from."""
    try:
        record = json.loads(paths.installed_record.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise JobError(
            f"{paths.installed_record} is missing or unreadable ({error}); install once by hand with `install.py --from-upstream --apply` first",
        ) from error
    if not (
        isinstance(record, dict) and type(record.get(FORMAT_KEY)) is int and isinstance(record.get(COMMIT_KEY), str)
    ):
        raise JobError(f"{paths.installed_record} has no installed commit; install once by hand first")


def record_environment(paths: Paths, remote: str | None) -> dict[str, str]:
    """PATH from a fresh login of this account and the Python it finds, the Claude and Codex folders, the job's installed
    copy, and the remote, read once here. Python and the job come from that login and the Claude folder, not from
    whatever ran enable, so the schedule never keeps running another program or a worktree's copy (review of the code,
    2026-12-07); find_held_python says which interpreter is kept."""
    account = read_account()
    search_path = make_job_path(read_login_path(account), Path(account.pw_dir))
    found = {command: shutil.which(command, path=search_path) for command in REQUIRED_COMMANDS}
    missing = [command for command, path in found.items() if path is None]
    python = find_held_python(search_path)
    claude_home = os.path.expanduser(os.environ.get(CLAUDE_HOME_VARIABLE) or "~/.claude")
    codex_home = os.path.expanduser(os.environ.get(CODEX_HOME_VARIABLE) or "~/.codex")
    job = Path(claude_home) / INSTALLED_JOB_SCRIPT

    for note in python.left_out:
        print(f"Left out {note}", file=sys.stderr)
    if missing:
        raise JobError(f"the login shell's PATH does not find {', '.join(missing)}, which the setup needs")
    elif python.path is None:
        raise JobError(
            f"no python3 on the login shell's PATH runs {MINIMUM_PYTHON_TEXT} from places only the administrator can change; install the system's own (the python3 package on Linux, the Command Line Tools on macOS with xcode-select --install) and enable again",
        )
    elif not job.is_file():
        raise JobError(f"{job} is not installed; install once by hand with `install.py --from-upstream --apply` first")
    else:
        return {
            PYTHON_KEY: python.path,
            PATH_KEY: search_path,
            CLAUDE_HOME_KEY: claude_home,
            CODEX_HOME_KEY: codex_home,
            REMOTE_KEY: remote or read_checkout_remote(Path(claude_home)),
            JOB_KEY: str(job),
            SHELL_KEY: account.pw_shell or DEFAULT_SHELL,
            XDG_CONFIG_HOME_KEY: os.environ.get("XDG_CONFIG_HOME", ""),
        }


def make_job_path(login_path: str, home: Path) -> str:
    """The administrator's system folders first, so git and the system python3 come from places no session can change,
    then the account's ~/.local/bin, where the official claude and codex installers put those commands, before any
    other login folder such as Homebrew's, which this account can write and no guard watches (master's requirement and
    decision, 2026-12-17; review of the code, 2026-12-17); the settings and the bypass guard keep sessions from writing
    ~/.local/bin and the folders its claude and codex lead to unasked."""
    fixed = (*SYSTEM_FOLDERS, str(home / LOCAL_BIN))
    login_folders = (folder.rstrip(os.sep) or os.sep for folder in login_path.split(os.pathsep) if folder)
    rest = dict.fromkeys(folder for folder in login_folders if folder not in fixed)

    return os.pathsep.join((*fixed, *rest))


def read_login_path(account: pwd.struct_passwd) -> str:
    """The PATH a fresh login of this account gets: the shell and home come from the account database and the shell
    starts with a clean environment, as su --login starts one, so no variable set on the line that runs enable (SHELL,
    HOME, ZDOTDIR, BASH_ENV, ENV) chooses the Python every later run keeps running (review of the code r3,
    2026-12-07)."""
    shell = account.pw_shell or DEFAULT_SHELL
    login_environment = {
        "HOME": account.pw_dir,
        "SHELL": shell,
        "USER": account.pw_name,
        "LOGNAME": account.pw_name,
        "PATH": LOGIN_START_PATH,
    }

    try:
        result = subprocess.run(
            [shell, "-l", "-c", LOGIN_PATH_COMMAND],
            env=login_environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=SHELL_SECONDS,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise JobError(f"the login shell {shell} could not give its PATH ({error})") from error
    marked = [
        line.removeprefix(LOGIN_PATH_MARKER) for line in result.stdout.split("\n") if line.startswith(LOGIN_PATH_MARKER)
    ]

    if result.returncode == 0 and len(marked) == 1 and marked[0]:
        return marked[0]
    else:
        raise JobError(f"the login shell {shell} gave no PATH (exit code {result.returncode})")


def read_checkout_remote(claude_home: Path) -> str:
    """The remote of the checkout the last install recorded, read once here, inside a session that may read it."""
    try:
        checkout = (claude_home / STATE_DIRECTORY / CHECKOUT_RECORD_FILE).read_text(encoding="utf-8").strip()
    except OSError as error:
        raise JobError(f"no checkout is recorded ({error}); give the repository with --remote") from error
    result = run_git(["git", "-C", checkout, "remote", "get-url", DEFAULT_REMOTE], os.environ)
    if result.returncode != 0 or not result.stdout.strip():
        raise JobError(f"{checkout} names no {DEFAULT_REMOTE}; give the repository with --remote")
    else:
        return result.stdout.strip()


def prepare_clone(paths: Paths, environment: Mapping[str, str]) -> None:
    """enable is how a person repairs the job, so a clone that cannot be brought to the default branch is set aside,
    replacing one set aside before, and made again once (review of the code r3, 2026-12-07)."""
    problem = make_or_update_clone(paths, environment)

    if problem is not None and paths.clone.exists():
        set_clone_aside(paths.clone)
        problem = make_or_update_clone(paths, environment)
    if problem is not None:
        raise JobError(f"the clone {paths.clone} could not be brought to the default branch: {problem}")


def make_or_update_clone(paths: Paths, environment: Mapping[str, str]) -> str | None:
    clone = paths.clone
    made = None if (clone / ".git").is_dir() else make_clone(clone, environment, paths.home)

    if made is not None and made.returncode != 0:
        return f"clone ended with exit code {made.returncode}: {made.stderr.strip()[-300:]}"
    else:
        return update_clone(paths, environment)


def make_clone(clone: Path, environment: Mapping[str, str], home: Path) -> subprocess.CompletedProcess[str]:
    clone.parent.mkdir(parents=True, exist_ok=True)
    return run_git(
        ["git", "clone", "--quiet", "--no-checkout", environment[REMOTE_KEY], str(clone)],
        make_environment(environment, home, None),
    )


def set_clone_aside(clone: Path) -> None:
    """The clone is the job's own copy of the repository, which a new clone rebuilds, so only the last one set aside is
    kept, for a person to look into."""
    aside = clone.with_name(f"{clone.name}{BROKEN_CLONE_SUFFIX}")

    try:
        if aside.exists():
            shutil.rmtree(aside)
        os.replace(clone, aside)
    except OSError as error:
        raise JobError(f"the clone {clone} could not be set aside ({error})") from error


def register_schedule(paths: Paths, environment: Mapping[str, str], was_registered: bool) -> None:
    """Write the schedule files, keeping the earlier ones, and register them; a failure at any file or at the
    registration puts back the earlier files and the registration they had, and says so when that fails too."""
    kept: list[tuple[Path, Path | None]] = []

    try:
        for path, content in make_schedule_files(paths, environment).items():
            kept.append((path, archive_file(paths, path)))
            write_atomically(path, content)
        load_schedule(paths)
    except (JobError, OSError) as error:
        problem = restore_schedule(paths, kept, was_registered)

        if problem is None:
            raise JobError(str(error)) from error
        else:
            raise ScheduleRestoreError(
                f"{error}; putting the earlier schedule back failed too ({problem}), so see `{sys.argv[0]} status` before trying again"
            ) from error


def restore_schedule(paths: Paths, kept: Sequence[tuple[Path, Path | None]], was_registered: bool) -> str | None:
    """None when the earlier files and registration are back; otherwise what failed."""
    try:
        if was_registered:
            restore_schedule_files(kept)
            load_schedule(paths)
        else:
            unload_schedule(allow_failure=True)
            restore_schedule_files(kept)
    except (JobError, OSError) as error:
        return str(error)
    else:
        return None


def make_schedule_files(paths: Paths, environment: Mapping[str, str]) -> dict[Path, bytes]:
    command = [environment[PYTHON_KEY], *ISOLATION_OPTIONS, environment[JOB_KEY], "run"]

    if sys.platform == "darwin":
        return {paths.agent: make_agent(paths, command)}
    else:
        return {
            paths.systemd / SERVICE_FILE: make_service(command).encode(),
            paths.systemd / TIMER_FILE: make_timer().encode(),
        }


def make_service(command: Sequence[str]) -> str:
    """One run at a time; systemd ends the whole control group past the limit, grandchildren included. UnsetEnvironment
    also drops what systemctl --user set-environment put in the manager's own block (systemd.exec(5))."""
    return (
        "[Unit]\n"
        "Description=Install the shared AI setup from its default branch (auto-install.py run)\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart={' '.join(quote_systemd(part) for part in command)}\n"
        f"UnsetEnvironment={' '.join(CODE_LOADING_VARIABLES)}\n"
        f"TimeoutStartSec={SERVICE_LIMIT}\n"
        "KillMode=control-group\n"
        "Nice=10\n"
    )


def make_timer() -> str:
    return (
        "[Unit]\n"
        "Description=Run auto-install.py every 15 minutes\n\n"
        "[Timer]\n"
        "OnStartupSec=3min\n"
        f"OnUnitActiveSec={INTERVAL_SECONDS // 60}min\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


def quote_systemd(part: str) -> str:
    escaped = part.replace("\\", "\\\\").replace('"', '\\"')

    return f'"{escaped}"'


def make_agent(paths: Paths, command: Sequence[str]) -> bytes:
    """Every 15 minutes and once at login, at low priority, writing to its own log."""
    agent = {
        "Label": AGENT_LABEL,
        "ProgramArguments": list(command),
        "StartInterval": INTERVAL_SECONDS,
        "RunAtLoad": True,
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "Nice": 10,
        "StandardOutPath": str(paths.agent_log),
        "StandardErrorPath": str(paths.agent_log),
    }

    return plistlib.dumps(agent)


def archive_file(paths: Paths, path: Path) -> Path | None:
    if path.exists():
        kept = paths.archive / f"{path.name}.{time.strftime('%Y%m%d-%H%M%S')}"

        kept.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, kept)
        return kept
    else:
        return None


def restore_schedule_files(files: Sequence[tuple[Path, Path | None]]) -> None:
    for path, kept in files:
        if kept is None:
            with suppress(FileNotFoundError):
                path.unlink()
        else:
            shutil.copy2(kept, path)


def load_schedule(paths: Paths) -> None:
    """launchd does not create the log's folder and does not start an agent whose log it cannot open, and it can refuse
    a bootstrap for a moment right after a bootout of the same label, so the folder is made first and the bootstrap is
    tried once more, as launch_agents.install_agent does (review of the code, 2026-12-17)."""
    if sys.platform == "darwin":
        domain = f"gui/{os.getuid()}"
        bootstrap = [LAUNCHCTL_COMMAND, "bootstrap", domain, str(paths.agent)]

        paths.agent_log.parent.mkdir(parents=True, exist_ok=True)
        run_schedule_command([LAUNCHCTL_COMMAND, "bootout", f"{domain}/{AGENT_LABEL}"], allow_failure=True)
        try:
            run_schedule_command(bootstrap)
        except JobError:
            time.sleep(BOOTSTRAP_RETRY_SECONDS)
            run_schedule_command(bootstrap)
        run_schedule_command([LAUNCHCTL_COMMAND, "print", f"{domain}/{AGENT_LABEL}"])
    else:
        run_schedule_command(["systemctl", "--user", "daemon-reload"])
        run_schedule_command(["systemctl", "--user", "enable", "--now", TIMER_FILE])
        run_schedule_command(["systemctl", "--user", "is-active", "--quiet", TIMER_FILE])


def unregister_schedule(paths: Paths) -> None:
    """On macOS the agent file moves aside, since launchd loads every agent in that folder at the next login."""
    unload_schedule(allow_failure=False)
    if sys.platform == "darwin":
        archive_file(paths, paths.agent)
        with suppress(FileNotFoundError):
            paths.agent.unlink()


def unload_schedule(allow_failure: bool) -> None:
    """Stops the schedule; a restore after a failed first enable allows failure, since the unit may never have been
    loaded, and launchd's bootout fails for an agent that is not loaded."""
    if sys.platform == "darwin":
        run_schedule_command([LAUNCHCTL_COMMAND, "bootout", f"gui/{os.getuid()}/{AGENT_LABEL}"], allow_failure=True)
    else:
        run_schedule_command(["systemctl", "--user", "disable", "--now", TIMER_FILE], allow_failure=allow_failure)


def start_first_run() -> None:
    """On macOS the run launchd starts as it loads the agent is the first run (see enable)."""
    if sys.platform != "darwin":
        run_schedule_command(["systemctl", "--user", "start", "--no-block", SERVICE_FILE])


def run_schedule_command(arguments: Sequence[str], allow_failure: bool = False) -> None:
    try:
        result = subprocess.run(
            list(arguments),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=REGISTER_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise JobError(f"`{' '.join(arguments)}` could not run ({error})") from error
    if result.returncode != 0 and not allow_failure:
        raise JobError(f"`{' '.join(arguments)}` failed: {(result.stderr or result.stdout).strip()[-300:]}")


def print_status(paths: Paths) -> None:
    """Without the job lock, so it reads only, even a damaged state."""
    state = read_saved_state(paths.state) or make_damaged_state(paths.state)
    last = read_section(state, LAST_KEY)
    check = read_section(state, CHECK_KEY)
    lines = [
        f"Mode: {state.get(MODE_KEY) or Mode.OFF.value}",
        f"Stopped because: {state.get(STOP_REASON_KEY) or '-'}",
        f"A writer may remain: {'yes' if state.get(WRITERS_UNKNOWN_KEY) else 'no'}",
        f"Running now: {state.get(RUNNING_KEY) or 'no'}",
        f"Last result: {last.get(OUTCOME_KEY, '-')} at {last.get(AT_KEY, '-')}: {last.get(TEXT_KEY, '')}",
        f"Last check: {check.get('verdict', '-')} of {check.get(COMMIT_KEY, '-')} at {check.get(AT_KEY, '-')}",
        f"Misses in a row: {state.get(MISSES_KEY) or {}}",
        f"Notices not posted yet: {len(read_pending_notices(state))}",
        f"Schedule: {describe_schedule(paths)}",
    ]

    print("\n".join(lines))
    for line in state.get(OUTPUT_KEY) or []:
        print(f"  {line}")


def read_section(state: Mapping[str, Any], key: str) -> dict[str, Any]:
    section = state.get(key)

    return section if isinstance(section, dict) else {}


def describe_schedule(paths: Paths) -> str:
    if sys.platform == "darwin":
        arguments = [LAUNCHCTL_COMMAND, "print", f"gui/{os.getuid()}/{AGENT_LABEL}"]
    else:
        arguments = ["systemctl", "--user", "is-active", TIMER_FILE]
    try:
        result = subprocess.run(arguments, capture_output=True, text=True, timeout=REGISTER_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"could not be read ({error})"
    return (
        "registered" if result.returncode == 0 else f"not registered ({' '.join(arguments)} exit {result.returncode})"
    )


def read_state(path: Path) -> dict[str, Any]:
    """Under the job lock. A missing state is an off job; a damaged one, or one of another format, is kept aside and
    replaced by a stopped job whose writer is unknown, so a damaged file cannot turn the job back on by itself, and the
    boot it was found in is kept, so a restart clears that writer (review of the code, 2026-12-07)."""
    saved = read_saved_state(path)

    if saved is not None:
        return saved
    else:
        stopped = make_damaged_state(path)

        keep_damaged_state(path)
        with suppress(OSError):
            write_state(path, stopped)
        return stopped


def keep_damaged_state(path: Path) -> None:
    """Each damaged file is kept under the time it was found, so a second one does not replace the first."""
    found = datetime.datetime.now().strftime("%Y%m%dT%H%M%S")

    with suppress(OSError):
        shutil.copy2(path, path.with_name(f"{path.name}.unreadable-{found}"))


def read_saved_state(path: Path) -> dict[str, Any] | None:
    """The saved state, or an off job when there is none; None when it is damaged or of another format."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {FORMAT_KEY: STATE_FORMAT, MODE_KEY: Mode.OFF.value}
    except (OSError, ValueError):
        return None
    if isinstance(document, dict) and type(document.get(FORMAT_KEY)) is int and document[FORMAT_KEY] == STATE_FORMAT:
        return document
    else:
        return None


def make_damaged_state(path: Path) -> dict[str, Any]:
    reason = f"{path} could not be read or has another format"

    return {
        FORMAT_KEY: STATE_FORMAT,
        MODE_KEY: Mode.STOPPED.value,
        STOP_REASON_KEY: reason,
        WRITERS_UNKNOWN_KEY: True,
        WRITERS_RUN_KEY: make_unplaced_mark(),
        PENDING_KEY: [
            {
                KIND_KEY: Notice.STOP.value,
                TEXT_KEY: f"상태 파일 {path}을 읽을 수 없거나 형식이 달라 자동 설치를 멈춤 · 할 일: {describe_restart_step()}저장소 설정을 맡은 세션이 status를 보고 enable로 다시 켤 것",
            },
        ],
    }


def describe_restart_step() -> str:
    """On Linux a run whose place is not known is cleared only by a restart; macOS finds a run's processes by its mark."""
    return "" if sys.platform == "darwin" else "컴퓨터를 다시 켠 뒤 "


def write_state(path: Path, state: Mapping[str, Any]) -> None:
    write_atomically(
        path, (json.dumps({**state, FORMAT_KEY: STATE_FORMAT}, ensure_ascii=False, indent=1) + "\n").encode()
    )


def write_atomically(path: Path, content: bytes) -> None:
    partial = path.with_name(f"{path.name}.partial")

    path.parent.mkdir(parents=True, exist_ok=True)
    partial.write_bytes(content)
    os.replace(partial, path)


def queue_notice(state: dict[str, Any], kind: str, text: str) -> None:
    """Queued only: a run saves the queue before it posts, and a notice that could not be posted stays queued for the
    next run."""
    pending = read_pending_notices(state)

    if all(entry != {KIND_KEY: kind, TEXT_KEY: text} for entry in pending):
        pending.append({KIND_KEY: kind, TEXT_KEY: text})
    state[PENDING_KEY] = pending


def read_pending_notices(state: Mapping[str, Any]) -> list[dict[str, str]]:
    pending = state.get(PENDING_KEY)
    entries = pending if isinstance(pending, list) else []

    return [
        {KIND_KEY: str(entry[KIND_KEY]), TEXT_KEY: str(entry[TEXT_KEY])}
        for entry in entries
        if isinstance(entry, dict) and KIND_KEY in entry and TEXT_KEY in entry
    ]


def describe_status_command() -> str:
    """The job runs from the copy installed in this computer's Claude folder, which need not be ~/.claude."""
    script = Path(__file__).absolute()
    home = Path.home()

    return BULLETIN_DETAILS.format(script=f"~/{script.relative_to(home)}" if script.is_relative_to(home) else script)


def post_bulletin(bulletin: Path, text: str) -> bool:
    """One line in the shared session bulletin, as the other jobs write; False when it could not be written."""
    computer = COMPUTER_NAMES.get(sys.platform, sys.platform)
    line = f"- {time.strftime('%Y-%m-%d %H:%M')} · {computer} {BULLETIN_SOURCE} · {one_line(text)} · {describe_status_command()}\n"

    try:
        with open(bulletin, "a", encoding="utf-8") as handle:
            handle.write(line)
        return True
    except OSError as error:
        log(f"Could not write the bulletin {bulletin} ({error}): {text}")
        return False


def one_line(text: str) -> str:
    return " ".join(text.split())


def rotate_agent_log(paths: Paths) -> None:
    """launchd only appends to the agent's log, so past 1 MB the job keeps one older file and starts a new one."""
    if sys.platform == "darwin":
        with suppress(OSError):
            if paths.agent_log.stat().st_size > LOG_LIMIT_BYTES:
                os.replace(paths.agent_log, paths.agent_log.with_name(f"{paths.agent_log.name}.1"))


@contextmanager
def hold_job_lock(paths: Paths) -> Iterator[None]:
    """enable, disable, and approve wait for a scheduled run that holds the job lock, while a run gives way to them."""
    with open_lock(paths.lock) as descriptor:
        wait_for_lock(descriptor, JOB_LOCK_WAIT_SECONDS)
        yield


@contextmanager
def open_lock(path: Path) -> Iterator[int]:
    with open_lock_file(path) as handle:
        yield handle.fileno()


def open_lock_file(path: Path) -> TextIO:
    path.parent.mkdir(parents=True, exist_ok=True)
    return open(path, "a", encoding="utf-8")


def take_lock_if_free(descriptor: int) -> bool:
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    else:
        return True


def wait_for_lock(descriptor: int, seconds: float) -> None:
    """Says once that it waits, since a run may hold the lock for most of an hour."""
    deadline = time.monotonic() + seconds
    is_free = take_lock_if_free(descriptor)

    if not is_free:
        print(f"A scheduled run holds the job lock; waiting up to {seconds / 60:.0f} minutes for it.", file=sys.stderr)
    while not is_free:
        if time.monotonic() > deadline:
            raise JobError(f"a run held the job lock for more than {seconds / 60:.0f} minutes; nothing was changed")
        time.sleep(LOCK_POLL_SECONDS)
        is_free = take_lock_if_free(descriptor)


def is_environment(environment: Mapping[str, Any]) -> bool:
    keys = (PYTHON_KEY, PATH_KEY, CLAUDE_HOME_KEY, CODEX_HOME_KEY, REMOTE_KEY, JOB_KEY)

    return all(isinstance(environment.get(key), str) and environment[key] for key in keys)


def now_text() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def log(text: str) -> None:
    print(f"[{now_text()}] {text}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
