"""A wall clock for the processes a test starts, which a change of the computer's clock cannot move.

The WSL laptop set its clock back by a second or two during long test runs (kernel log "Time jumped backwards",
2026-12-06), and the session-write record and folder-owner tests compare times that separate processes read, so a
step between two readings reordered the events the test set up. A test's clock starts at the computer's clock when
the fixture makes it and from then on counts the system's monotonic clock, which no adjustment steps. The test
process reads it while the fixture lives, the Python processes started with the fixture's environment read it from
start to end, and the git commits either of them starts are dated by it. File times the system writes, datetime.now()
and time.gmtime() without an argument still read the computer's clock, so a step during a fixture's life sets them
apart from this clock by its size.

Loading it adds a few milliseconds to the start of each Python process that carries the clock (1 to 4 ms measured on
the laptop's Python 3.9 and 3.12, 2026-12-06).
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, MutableMapping

OFFSET_VARIABLE = "STEADY_CLOCK_OFFSET"
COMMIT_DATE_VARIABLE = "GIT_COMMITTER_DATE"
_DATE_MARK_VARIABLE = "STEADY_CLOCK_COMMIT_DATE"
_PYTHON_PATH_VARIABLE = "PYTHONPATH"
_SITE_DIRECTORY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "steady_clock_site")
_PROCESS_START_EVENT = "subprocess.Popen"
_ENVIRONMENT_ARGUMENT = 3
_NANOSECONDS_PER_SECOND = 1_000_000_000
_COMPUTER_TIME = time.time
_COMPUTER_TIME_NS = time.time_ns
_process_hooks: list[Callable[[str, tuple[object, ...]], None]] = []


class SteadyClock:
    """The computer's time when the clock was made, moved on by the monotonic clock since."""

    def __init__(self, offset_ns: int | None = None) -> None:
        self.offset_ns = _COMPUTER_TIME_NS() - _read_monotonic_ns() if offset_ns is None else offset_ns

    def start(self) -> None:
        """Read this clock in this process until stop(), and date the commits of the processes started with it
        meanwhile: a test process starts it so the times a test writes itself agree with those its processes write,
        and a started process's sitecustomize starts it for good."""
        time.time = self.read_time
        time.time_ns = self._read_time_ns
        _add_process_hook()

    def stop(self) -> None:
        """Back to the computer's clock, also when a test whose set-up failed left another clock running."""
        time.time = _COMPUTER_TIME
        time.time_ns = _COMPUTER_TIME_NS

    def read_time(self) -> float:
        return self._read_time_ns() / _NANOSECONDS_PER_SECOND

    def update_environment(self, environment: MutableMapping[str, str]) -> None:
        """Give the clock to the processes started with this environment, and date their commits now."""
        paths = [_SITE_DIRECTORY, *filter(None, [environment.get(_PYTHON_PATH_VARIABLE)])]

        environment[_PYTHON_PATH_VARIABLE] = os.pathsep.join(paths)
        environment[OFFSET_VARIABLE] = str(self.offset_ns)
        _date_commits(environment, self.offset_ns)

    def _read_time_ns(self) -> int:
        return self.offset_ns + _read_monotonic_ns()


def set_commit_date(environment: MutableMapping[str, str], date: str) -> None:
    """Give the commits a date of the test's own, which the clock then leaves as it is."""
    environment[COMMIT_DATE_VARIABLE] = date
    environment.pop(_DATE_MARK_VARIABLE, None)


def install_from_environment() -> None:
    offset = os.environ.get(OFFSET_VARIABLE)

    if offset:
        SteadyClock(int(offset)).start()


def _read_monotonic_ns() -> int:
    """The system's monotonic clock, whose origin every process shares: time.monotonic() counts from each process's
    own start on macOS before Python 3.10, and the Mac checks run /usr/bin/python3, which is 3.9."""
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def _add_process_hook() -> None:
    """Audit hooks stay for the life of the process, so a process adds this one once however many clocks it starts."""
    if not _process_hooks:
        _process_hooks.append(_date_started_process)
        sys.addaudithook(_date_started_process)


def _date_started_process(event: str, arguments: tuple[object, ...]) -> None:
    """Date the commits of a process about to start, since git reads the computer's clock.

    subprocess raises this event before it copies the environment, so the date reaches the process; an environment
    given as a mapping that cannot be changed keeps the date it has.
    """
    if event == _PROCESS_START_EVENT:
        given = arguments[_ENVIRONMENT_ARGUMENT]
        environment = os.environ if given is None else given

        if isinstance(environment, MutableMapping) and _is_dated_by_clock(environment):
            _date_commits(environment, _read_offset(environment))


def _date_commits(environment: MutableMapping[str, str], offset_ns: int) -> None:
    """Date by the clock, marked so a later start knows the date is the clock's and moves it on."""
    date = f"{(offset_ns + _read_monotonic_ns()) // _NANOSECONDS_PER_SECOND} +0000"

    environment[COMMIT_DATE_VARIABLE] = date
    environment[_DATE_MARK_VARIABLE] = date


def _read_offset(environment: MutableMapping[str, str]) -> int:
    """The clock the environment carries, or this process's own for an environment a started process made anew."""
    return int(environment.get(OFFSET_VARIABLE) or os.environ[OFFSET_VARIABLE])


def _is_dated_by_clock(environment: MutableMapping[str, str]) -> bool:
    """Whether the clock dates the commits: it reaches the environment, which holds no date or the clock's own, so a
    date set with set_commit_date stays and one removed with the other git variables comes back."""
    date = environment.get(COMMIT_DATE_VARIABLE)
    has_clock = bool(environment.get(OFFSET_VARIABLE) or os.environ.get(OFFSET_VARIABLE))

    return has_clock and (date is None or date == environment.get(_DATE_MARK_VARIABLE))
