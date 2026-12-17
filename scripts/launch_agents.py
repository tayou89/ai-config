"""Write, load, and remove the per-user launchd agents that start this repository's scheduled jobs on macOS.

An agent runs unattended with this account's rights, so it names only a Python that the administrator alone can change,
and the folders that Python loads code from, as cron(8) requires of /etc/cron.d and sudo.conf(5) of its plugins before
running them: a python3 this account can replace, such as one in ~/.local/bin, would choose what every later run
executes. The check is the reviewed one from the repository's auto-install plan (2026-12-08), which keeps the same
module when it comes back. launchd(8) runs an agent at its calendar time, at load, and once on waking when the time
passed during sleep (launchd.plist(5), StartCalendarInterval).
"""

from __future__ import annotations

import errno
import json
import os
import plistlib
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from atomic_write import replace_file

# The installed scripts run on Python 3.9 and later, the version of macOS's own python3.
_MINIMUM_PYTHON = (3, 9)
MINIMUM_PYTHON_TEXT = f"Python {_MINIMUM_PYTHON[0]}.{_MINIMUM_PYTHON[1]} or later"
SYSTEM_PYTHON_FOLDER = "/usr/bin"
_PYTHON_COMMAND = "python3"
LAUNCH_AGENTS_DIRECTORY = Path(os.environ.get("AI_CONFIG_LAUNCH_AGENTS", Path.home() / "Library/LaunchAgents"))
LAUNCHCTL_COMMAND = os.environ.get("AI_CONFIG_LAUNCHCTL", "/bin/launchctl")
_LABEL_PREFIX = "local.ai-config."
AGENT_SUFFIX = ".plist"
_LABEL_KEY = "Label"
_PROGRAM_ARGUMENTS_KEY = "ProgramArguments"
_CALENDAR_KEY = "StartCalendarInterval"
_RUN_AT_LOAD_KEY = "RunAtLoad"
_STANDARD_OUT_KEY = "StandardOutPath"
_STANDARD_ERROR_KEY = "StandardErrorPath"
_HOUR_KEY = "Hour"
_MINUTE_KEY = "Minute"
_WEEKDAY_KEY = "Weekday"
# Run with -I -S, so no .pth file in a site folder runs while the folders are read; on macOS sys.executable names the
# Command Line Tools' interpreter that the /usr/bin/python3 shim starts.
_PYTHON_PROBE = (
    "import json, os, site, sys; print(json.dumps({'version': list(sys.version_info[:2]), "
    "'executable': sys.executable, 'folders': [sys.prefix, sys.base_prefix, *site.getsitepackages(), "
    "*(entry for entry in sys.path if entry and os.path.exists(entry))]}))"
)
_PYTHON_PROBE_PATH = "/usr/bin:/bin"
_PYTHON_CHECK_SECONDS = 20
_LAUNCHCTL_SECONDS = 30
_BOOTSTRAP_RETRY_SECONDS = 1
_WRITABLE_BY_OTHERS = stat.S_IWGRP | stat.S_IWOTH
_MAX_LINKS_FOLLOWED = 40
_ENCODING = "utf-8"


@dataclass(frozen=True)
class CalendarTime:
    hour: int
    minute: int
    weekday: int | None = None


@dataclass(frozen=True)
class Agent:
    """One job's agent; launchd's Weekday counts Sunday as 0."""

    name: str
    arguments: tuple[str, ...]
    start_time: CalendarTime
    log_file: Path

    @property
    def label(self) -> str:
        return _make_label(self.name)

    @property
    def path(self) -> Path:
        return _make_path(self.name)


def make_agent_text(agent: Agent) -> str:
    interval: dict[str, int] = {_HOUR_KEY: agent.start_time.hour, _MINUTE_KEY: agent.start_time.minute}

    if agent.start_time.weekday is not None:
        interval[_WEEKDAY_KEY] = agent.start_time.weekday
    content: dict[str, object] = {
        _LABEL_KEY: agent.label,
        _PROGRAM_ARGUMENTS_KEY: list(agent.arguments),
        _CALENDAR_KEY: interval,
        _RUN_AT_LOAD_KEY: True,
        _STANDARD_OUT_KEY: str(agent.log_file),
        _STANDARD_ERROR_KEY: str(agent.log_file),
    }

    return plistlib.dumps(content).decode(_ENCODING)


def install_agent(agent: Agent) -> None:
    """Replaces a loaded agent of the same name, so enabling twice leaves one. launchd can refuse a bootstrap for a
    moment right after a bootout of the same label, so it is tried once more after a short wait."""
    agent.log_file.parent.mkdir(parents=True, exist_ok=True)
    if is_agent_loaded(agent.name):
        run_launchctl(["bootout", _make_service_target(agent.name)])
    bootstrap = ["bootstrap", _make_domain_target(), str(agent.path)]

    replace_file(agent.path, make_agent_text(agent))
    if run_launchctl(bootstrap, check=False).returncode != 0:
        time.sleep(_BOOTSTRAP_RETRY_SECONDS)
        run_launchctl(bootstrap)


def remove_agent(name: str, kept_copy: Path) -> None:
    """Unloads the agent and moves its file aside rather than deleting it, so enabling again or reading it stays easy."""
    path = _make_path(name)

    if is_agent_loaded(name):
        run_launchctl(["bootout", _make_service_target(name)])
    if path.exists():
        kept_copy.parent.mkdir(parents=True, exist_ok=True)
        path.replace(kept_copy)


def start_agent_now(name: str) -> None:
    run_launchctl(["kickstart", _make_service_target(name)])


def _read_agent_state(name: str) -> str | None:
    """What launchctl prints about the loaded agent, or None when it is not loaded."""
    result = run_launchctl(["print", _make_service_target(name)], check=False)

    return result.stdout if result.returncode == 0 else None


def is_agent_loaded(name: str) -> bool:
    return _read_agent_state(name) is not None


def _make_domain_target() -> str:
    return f"gui/{os.getuid()}"


def _make_service_target(name: str) -> str:
    return f"{_make_domain_target()}/{_make_label(name)}"


def _make_label(name: str) -> str:
    return _LABEL_PREFIX + name


def _make_path(name: str) -> Path:
    return LAUNCH_AGENTS_DIRECTORY / f"{_make_label(name)}{AGENT_SUFFIX}"


def run_launchctl(arguments: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [LAUNCHCTL_COMMAND, *arguments],
        capture_output=True,
        text=True,
        timeout=_LAUNCHCTL_SECONDS,
        check=False,
    )

    if check and result.returncode != 0:
        raise OSError(
            f"예약을 바꾸지 못함(launchctl {' '.join(arguments)}): {(result.stderr or result.stdout).strip()}"
        )
    else:
        return result


@dataclass(frozen=True)
class PythonChoice:
    """The python3 a schedule may record, or None when no candidate qualifies; left_out names each candidate passed
    over and why, for enable to print."""

    path: str | None
    left_out: tuple[str, ...]


class PythonState(Enum):
    HELD = "held"
    CHANGED = "changed"
    UNREAD = "unread"


@dataclass(frozen=True)
class _PythonDetails:
    version: tuple[int, ...]
    executable: str
    folders: tuple[str, ...]


def find_held_python(search_path: str) -> PythonChoice:
    """The first python3 on the login PATH that runs a supported Python where only the administrator can change it or
    the folders it loads code from. A python3 this account can replace, such as one in ~/.local/bin, which this
    account's programs can write, would choose what every later run executes (handed over by the master, 2026-12-08). It
    records the interpreter the candidate reports, the candidate's own path on Linux and the Command Line Tools'
    interpreter behind the /usr/bin/python3 shim on macOS, so no run goes through a shim that a developer folder or
    variable can redirect (review of the Python choice, 2026-12-08). Candidates left out are never run."""
    left_out = []

    for candidate in _list_python_candidates(search_path):
        if not _is_held_by_administrator(candidate):
            left_out.append(f"{candidate}: this account can change it, a link it follows, or a folder on the way")
        else:
            details = _read_python_details(candidate)

            if details is None or details.version < _MINIMUM_PYTHON:
                left_out.append(f"{candidate}: it does not run {MINIMUM_PYTHON_TEXT}")
            elif not _is_python_held_by_administrator(details):
                left_out.append(
                    f"{candidate}: it runs {details.executable}, and this account can change that or a folder it loads code from"
                )
            else:
                return PythonChoice(details.executable, tuple(left_out))
    return PythonChoice(None, tuple(left_out))


def _list_python_candidates(search_path: str) -> list[Path]:
    """python3 in each absolute folder of the PATH, in order; a relative folder would depend on where a run starts."""
    candidates = (Path(folder) / _PYTHON_COMMAND for folder in search_path.split(os.pathsep) if os.path.isabs(folder))

    return [path for path in candidates if path.is_file() and os.access(path, os.X_OK)]


def _is_held_by_administrator(path: Path) -> bool:
    """Whether every folder and link the system passes through to reach the path, and the file itself, belongs to the
    administrator and is writable by no one else, as cron(8) requires of /etc/cron.d and sudo.conf(5) of its plugins
    before running them unattended. The record is kept and every run checks it again, so a link in the middle of a
    chain counts as much as the first one."""
    try:
        return path.is_absolute() and all(
            _is_administrator_only(part, os.lstat(part)) for part in _list_traversed_paths(path)
        )
    except OSError:
        return False


def _is_python_held_by_administrator(details: _PythonDetails) -> bool:
    paths = (details.executable, *details.folders)

    return all(_is_held_by_administrator(Path(path)) for path in paths)


def _list_traversed_paths(path: Path) -> list[Path]:
    """Each folder and link the system passes through to reach the absolute path, one link at a time as namei -l lists
    them (review of the Python choice, 2026-12-08). It stops at the first part that does not exist, since only who can
    write the folder above it could create it."""
    current = Path("/")
    traversed = [current]
    remaining = list(path.parts[1:])
    links_followed = 0

    while remaining and links_followed <= _MAX_LINKS_FOLLOWED:
        part = remaining.pop(0)
        following = current / part

        if part == "..":
            current = current.parent
        elif not os.path.lexists(following):
            remaining = []
        elif os.path.islink(following):
            target = Path(os.readlink(following))

            traversed.append(following)
            links_followed += 1
            if target.is_absolute():
                remaining = [*target.parts[1:], *remaining]
                current = Path("/")
            else:
                remaining = [*target.parts, *remaining]
        else:
            traversed.append(following)
            current = following
    if links_followed > _MAX_LINKS_FOLLOWED:
        raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(path))
    else:
        return traversed


def _is_administrator_only(part: Path, status: os.stat_result) -> bool:
    """A link's own mode means nothing, so only its owner counts; for the rest, the access check also counts an access
    list that lets this account write whatever the mode says."""
    if stat.S_ISLNK(status.st_mode):
        return status.st_uid == 0
    else:
        return status.st_uid == 0 and not status.st_mode & _WRITABLE_BY_OTHERS and not os.access(part, os.W_OK)


def _read_python_details(path: Path) -> _PythonDetails | None:
    """Runs only a candidate already found held, with a clean environment, so neither a developer-folder variable nor
    a PATH entry chooses what the macOS shim starts."""
    try:
        result = subprocess.run(
            [str(path), "-I", "-S", "-c", _PYTHON_PROBE],
            env={"PATH": _PYTHON_PROBE_PATH},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_PYTHON_CHECK_SECONDS,
            check=False,
        )
        details = json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    else:
        return _make_python_details(details)


def _make_python_details(details: object) -> _PythonDetails | None:
    fields: dict[object, object] = details if isinstance(details, dict) else {}
    version = fields.get("version")
    executable = fields.get("executable")
    folders = fields.get("folders")

    if (
        isinstance(version, list)
        and all(isinstance(number, int) for number in version)
        and isinstance(executable, str)
        and isinstance(folders, list)
        and all(isinstance(folder, str) for folder in folders)
    ):
        return _PythonDetails(tuple(version), executable, tuple(folders))
    else:
        return None


def read_recorded_python_state(recorded: str) -> PythonState:
    """Whether this run's own Python is the one enable recorded and only the administrator can still change it or the
    folders it loads code from. An interpreter already replaced could answer anything, but this stops every run once a
    folder becomes changeable, before anything in it changes, as the cron and sudo checks run at each use."""
    if sys.executable == recorded:
        return _judge_python_details(_read_python_details(Path(sys.executable)))
    else:
        return PythonState.CHANGED


def _judge_python_details(details: _PythonDetails | None) -> PythonState:
    if details is None:
        return PythonState.UNREAD
    elif details.executable == sys.executable and _is_python_held_by_administrator(details):
        return PythonState.HELD
    else:
        return PythonState.CHANGED
