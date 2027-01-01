"""Command time limits that count the time this computer sleeps.

subprocess measures a timeout with time.monotonic, which on macOS is mach_absolute_time and stops while the Mac
sleeps, so on 2027-01-01 a `git ls-remote` started as a lid-closed Mac fell asleep outlived its 120-second limit by
30 minutes. macOS counts sleep in CLOCK_MONOTONIC (man clock_gettime) and Linux in CLOCK_BOOTTIME (clock_gettime(2));
elsewhere time.monotonic stays. These seconds are a clock of their own: compare them only with each other.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import IO, Any, Literal, TypeVar, overload

WAIT_SLICE_SECONDS = 2.0
STOP_GRACE_SECONDS = 2.0
_GROUP_POLL_SECONDS = 0.05
_REAP_SECONDS = 5.0
_PROCESS_LIST_COMMAND = ("ps", "-A", "-o", "pid=,ppid=,lstart=")
# Reading the process table takes milliseconds; a ps past this is killed, and ending goes on without it.
_PROCESS_LIST_SECONDS = 5.0
_PROCESS_LIST_ENCODING = "utf-8"
_PROCESS_LIST_ERRORS = "replace"
_PROCESS_LIST_LOCALE = {"LC_ALL": "C"}
_SLEEP_COUNTING_CLOCK: int | None = getattr(time, "CLOCK_BOOTTIME", getattr(time, "CLOCK_MONOTONIC", None))
_Output = TypeVar("_Output", str, bytes)
_HAS_PROCESS_GROUPS = hasattr(os, "killpg")


def read_sleep_counting_seconds() -> float:
    if _SLEEP_COUNTING_CLOCK is None:
        return time.monotonic()
    else:
        return time.clock_gettime(_SLEEP_COUNTING_CLOCK)


@overload
def run_within(
    arguments: Sequence[str],
    seconds: float | None,
    *,
    text: Literal[True],
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
    stdin: int | IO[Any] | None = None,
    encoding: str | None = None,
    errors: str | None = None,
    pass_fds: Sequence[int] = (),
) -> subprocess.CompletedProcess[str]: ...


@overload
def run_within(
    arguments: Sequence[str],
    seconds: float | None,
    *,
    encoding: str,
    text: bool = False,
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
    stdin: int | IO[Any] | None = None,
    errors: str | None = None,
    pass_fds: Sequence[int] = (),
) -> subprocess.CompletedProcess[str]: ...


@overload
def run_within(
    arguments: Sequence[str],
    seconds: float | None,
    *,
    text: Literal[False] = False,
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
    stdin: int | IO[Any] | None = None,
    encoding: None = None,
    errors: None = None,
    pass_fds: Sequence[int] = (),
) -> subprocess.CompletedProcess[bytes]: ...


@overload
def run_within(
    arguments: Sequence[str],
    seconds: float | None,
    *,
    text: bool = False,
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
    stdin: int | IO[Any] | None = None,
    encoding: str | None = None,
    errors: str | None = None,
    pass_fds: Sequence[int] = (),
) -> subprocess.CompletedProcess[Any]: ...


def run_within(
    arguments: Sequence[str],
    seconds: float | None,
    *,
    text: bool = False,
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
    stdin: int | IO[Any] | None = None,
    encoding: str | None = None,
    errors: str | None = None,
    pass_fds: Sequence[int] = (),
) -> subprocess.CompletedProcess[Any]:
    """subprocess.run with captured output and a sleep-counting limit; standard input is inherited unless given, as
    subprocess.run does. The command stays in this process group, so a caller that ends the group ends it too (review,
    2027-01-01); past the limit or on any interruption it is asked to stop first (_end_command). A script that starts
    commands of its own runs with run_group_within instead."""
    options: dict[str, Any] = {
        "cwd": cwd,
        "env": env,
        "stdin": stdin,
        "text": text,
        "encoding": encoding,
        "errors": errors,
        "pass_fds": pass_fds,
    }

    return _run_ending_with(arguments, seconds, _end_command, options)


def run_group_within(
    arguments: Sequence[str],
    seconds: float | None,
    *,
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
    stdin: int | IO[Any] | None = None,
    encoding: str = "utf-8",
    errors: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """run_within, with text output, for a script that starts commands of its own: the script runs in a process group of
    its own, and past the limit or on any interruption the whole group is ended (_end_command_group), since ending only
    the script leaves the command it waits on running, holding any lock it inherited (review, 2027-01-01). A caller
    that ends its own group then no longer reaches the script, which goes on to its end; so a script run here limits
    each network command of its own, as install.py, worktree-cleanup.py, and branch_sweep.py do. Without process groups
    (Windows) only the script itself is ended, so a command it started can outlive it."""
    options: dict[str, Any] = {
        "cwd": cwd,
        "env": env,
        "stdin": stdin,
        "text": True,
        "encoding": encoding,
        "errors": errors,
    }

    if _HAS_PROCESS_GROUPS:
        return _run_ending_with(arguments, seconds, _end_command_group, {**options, "start_new_session": True})
    else:
        return _run_ending_with(arguments, seconds, _end_command, options)


def communicate_within(process: subprocess.Popen[_Output], seconds: float | None) -> tuple[_Output, _Output]:
    """Popen.communicate with its limit in sleep-counting seconds: each wait lasts at most WAIT_SLICE_SECONDS of
    awake time, so a limit that passed while the computer slept ends the command within seconds of waking. It takes no
    input: after a timed-out wait CPython cannot send the rest of it (3.9.6 and 3.12.16 hang or raise ValueError)."""
    if seconds is None:
        return process.communicate()
    else:
        end = read_sleep_counting_seconds() + seconds
        output = _communicate_slice(process, end, seconds)

        while output is None:
            output = _communicate_slice(process, end, seconds)
        return output


def _end_command(process: subprocess.Popen[Any]) -> None:
    """Ask the command and the processes it started to stop, then kill what is left of them and wait until they are
    gone: git 2.54.0 ended the git-remote-https it started when asked, but from 2.54.1 (git commit 8b44deebaf, a
    revert) it leaves it running, holding its connection and any lock it inherited, and git run in a process group of
    its own would no longer end with its caller's group. The processes it started are read once while the command is
    still unreaped, so its number cannot have been given to another process, and each is killed only while it keeps the
    start it had then, as psutil's process tree recipe does; one started after the read is not reached. The kill and
    the wait on the command run even if a second interruption comes (review, 2027-01-02)."""
    started: dict[int, str] = {}

    try:
        if process.poll() is None:
            started = _read_started_processes(process.pid)
            _terminate_processes(started)
            process.terminate()
            _wait_for_command_end(process, started, read_sleep_counting_seconds() + STOP_GRACE_SECONDS)
    finally:
        process.kill()
        process.wait()
        _wait_for_processes_gone(_kill_matching_processes(started), read_sleep_counting_seconds() + _REAP_SECONDS)


def _read_started_processes(pid: int) -> dict[int, str]:
    """Each process below the command, with its start as ps shows it, or none when ps cannot answer."""
    rows = _read_process_rows()
    children: dict[int, list[int]] = {}
    found: dict[int, str] = {}
    frontier = [pid]

    for child, (parent, _) in rows.items():
        children.setdefault(parent, []).append(child)
    while frontier:
        current = frontier.pop()

        for child in children.get(current, []):
            if child not in found and child != pid:
                found[child] = rows[child][1]
                frontier.append(child)
    return found


def _terminate_processes(started: dict[int, str]) -> None:
    """The request goes right after the read, so no number can have been given to another process in between."""
    for pid in started:
        _signal_process(pid, signal.SIGTERM)


def _wait_for_command_end(process: subprocess.Popen[Any], started: dict[int, str], end: float) -> None:
    """The processes it started get the same grace as the command, since git ends at once on the request while its
    helper may still be ending."""
    with suppress(subprocess.TimeoutExpired):
        process.wait(timeout=STOP_GRACE_SECONDS)
    _wait_for_processes_gone(list(started), end)


def _kill_matching_processes(started: dict[int, str]) -> list[int]:
    alive = {pid: start for pid, start in started.items() if _is_process_alive(pid)}
    killed: list[int] = []

    if alive:
        rows = _read_process_rows()

        for pid, start in alive.items():
            row = rows.get(pid)

            if row is not None and row[1] == start:
                _signal_process(pid, signal.SIGKILL)
                killed.append(pid)
    return killed


def _signal_process(pid: int, signal_number: int) -> None:
    """A process that ended or passed to another user since the read is no longer the command's to end."""
    with suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal_number)


def _wait_for_processes_gone(pids: Sequence[int], end: float) -> None:
    """A killed process holds the lock it inherited until it is gone."""
    while any(_is_process_alive(pid) for pid in pids):
        if read_sleep_counting_seconds() < end:
            time.sleep(_GROUP_POLL_SECONDS)
        else:
            break


def _is_process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    else:
        return True


def _read_process_rows() -> dict[int, tuple[int, str]]:
    """Every process's parent and start in the C locale, so the start reads the same on macOS and Linux and decodes
    in any locale, or none where ps is missing, fails, or prints rows it cannot read."""
    try:
        listing = subprocess.run(
            _PROCESS_LIST_COMMAND,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding=_PROCESS_LIST_ENCODING,
            errors=_PROCESS_LIST_ERRORS,
            env={**os.environ, **_PROCESS_LIST_LOCALE},
            timeout=_PROCESS_LIST_SECONDS,
            check=True,
        ).stdout
        rows = [_read_process_row(line) for line in listing.splitlines() if line.strip()]

        return {row[0]: row[1] for row in rows if row is not None}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def _read_process_row(line: str) -> tuple[int, tuple[int, str]] | None:
    parts = line.split(None, 2)

    if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
        return int(parts[0]), (int(parts[1]), parts[2].strip())
    else:
        return None


def _end_command_group(process: subprocess.Popen[Any]) -> None:
    """Ask the whole group to stop, then kill what is left of it even when the script ended at once, since a command it
    started may ignore the request, and wait until the group is empty: a killed member holds its lock until it is gone,
    and the script was reaped while the group was asked, so waiting on the script alone returns at once (review,
    2027-01-01). The script is waited on even if a second interruption comes. A member that left the group is not
    reached, as in install.py's end_process_group."""
    try:
        _stop_command_group(process)
    finally:
        process.wait()


def _stop_command_group(process: subprocess.Popen[Any]) -> None:
    """A group seen empty is not asked about or signalled again, since its number can be given to a new process; an
    interruption before that still sends the kill."""
    is_empty = False

    try:
        _signal_group(process.pid, signal.SIGTERM)
        is_empty = _wait_for_empty_group(process, read_sleep_counting_seconds() + STOP_GRACE_SECONDS)
    finally:
        if not is_empty:
            _signal_group(process.pid, signal.SIGKILL)
            _wait_for_empty_group(process, read_sleep_counting_seconds() + _REAP_SECONDS)


def _run_ending_with(
    arguments: Sequence[str],
    seconds: float | None,
    end: Callable[[subprocess.Popen[Any]], None],
    options: dict[str, Any],
) -> subprocess.CompletedProcess[Any]:
    with subprocess.Popen(list(arguments), stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options) as process:
        try:
            output, error_output = communicate_within(process, seconds)
        except BaseException:
            end(process)
            raise
    return subprocess.CompletedProcess(process.args, process.returncode, output, error_output)


def _communicate_slice(
    process: subprocess.Popen[_Output],
    end: float,
    seconds: float,
) -> tuple[_Output, _Output] | None:
    """One short wait: the output once the command ended, None while time is left, TimeoutExpired once it is not."""
    left = end - read_sleep_counting_seconds()

    try:
        return process.communicate(timeout=max(0.0, min(left, WAIT_SLICE_SECONDS)))
    except subprocess.TimeoutExpired as error:
        if read_sleep_counting_seconds() < end:
            return None
        else:
            raise subprocess.TimeoutExpired(process.args, seconds, error.output, error.stderr) from None


def _wait_for_empty_group(process: subprocess.Popen[Any], end: float) -> bool:
    while _is_group_alive(process):
        if read_sleep_counting_seconds() < end:
            time.sleep(_GROUP_POLL_SECONDS)
        else:
            return False
    return True


def _signal_group(group: int, signal_number: int) -> None:
    """macOS answers EPERM rather than ESRCH for a group whose members have all ended but are not yet reaped (install.py
    signal_group, 2026-12-17), so neither means a member is left to signal."""
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(group, signal_number)


def _is_group_alive(process: subprocess.Popen[Any]) -> bool:
    """Reaping the script first keeps its zombie from counting as a live member; EPERM after a second reap counts as
    alive, as in install.py's is_group_alive."""
    process.poll()
    try:
        os.killpg(process.pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        process.poll()
        return _is_group_signalable(process.pid)
    else:
        return True


def _is_group_signalable(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    else:
        return True
