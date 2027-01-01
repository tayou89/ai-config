from __future__ import annotations

import ast
import fcntl
import importlib
import itertools
import os
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import SCRIPTS_DIRECTORY, add_scripts_path, load_script

add_scripts_path()
command_deadline = importlib.import_module("command_deadline")
install = load_script("install")
ENCODING = "utf-8"
SHORT_SLICE_SECONDS = 0.1
READINGS_BEFORE_SLEEP = 2
SLEPT_SECONDS = 1000
# A script that takes a lock and waits on a command it started with the lock, as install.py does with its fetches.
LOCK_HOLDER = """
import fcntl, subprocess, sys
lock = open(sys.argv[1], "w")
fcntl.flock(lock, fcntl.LOCK_EX)
subprocess.Popen(sys.argv[2:], pass_fds=[lock.fileno()]).wait()
"""
# The command writes its process number only once it is ready, so a test passes the limit after that however slow the
# start; an ignored stop request stays ignored across exec.
READY_COMMAND = "{stop}printf %s $$ > {pid}.new && mv {pid}.new {pid}; exec sleep 30"
IGNORE_STOP = "trap '' TERM; "
# A caller that runs the command through command_deadline, so a test can end the caller's group from outside.
GROUP_CALLER = "import sys; sys.path.insert(0, sys.argv[1]); import command_deadline; command_deadline.run_within(['sh', '-c', sys.argv[2]], 120, text=True)"
READY_LIMIT_SECONDS = 15
MISSING_PROGRAM = "/nonexistent/ps"
LONG_SLEEP = ("sleep", "30")
START_WAIT_SECONDS = 10.0
START_POLL_SECONDS = 0.05
COPIED_FUNCTIONS = frozenset(
    {
        "read_sleep_counting_seconds",
        "communicate_within",
        "_end_command",
        "_read_started_processes",
        "_terminate_processes",
        "_wait_for_command_end",
        "_kill_matching_processes",
        "_wait_for_processes_gone",
        "_is_process_alive",
        "_signal_process",
        "_read_process_rows",
        "_read_process_row",
        "_communicate_slice",
    }
)
COPIED_CONSTANTS = frozenset(
    {
        "WAIT_SLICE_SECONDS",
        "STOP_GRACE_SECONDS",
        "_GROUP_POLL_SECONDS",
        "_REAP_SECONDS",
        "_PROCESS_LIST_SECONDS",
        "_PROCESS_LIST_COMMAND",
        "_PROCESS_LIST_ENCODING",
        "_PROCESS_LIST_ERRORS",
        "_PROCESS_LIST_LOCALE",
        "_SLEEP_COUNTING_CLOCK",
        "_Output",
    }
)


def is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    else:
        return True


def make_jumping_clock(read_seconds: Callable[[], float]) -> Callable[[], float]:
    """A sleep-counting clock that jumps ahead after its first readings, as when the computer slept during a wait."""
    readings = itertools.count()

    def read_jumping_seconds() -> float:
        return read_seconds() + (0 if next(readings) < READINGS_BEFORE_SLEEP else SLEPT_SECONDS)

    return read_jumping_seconds


def is_file_made_within_a_while(path: Path) -> bool:
    end = time.monotonic() + START_WAIT_SECONDS

    while not path.exists():
        if time.monotonic() < end:
            time.sleep(START_POLL_SECONDS)
        else:
            return False
    return True


def is_gone_within_a_while(pid: int) -> bool:
    end = time.monotonic() + START_WAIT_SECONDS

    while is_alive(pid):
        if time.monotonic() < end:
            time.sleep(START_POLL_SECONDS)
        else:
            return False
    return True


def end_if_running(process: subprocess.Popen[Any]) -> None:
    if process.poll() is None:
        process.kill()
        process.wait()


def start_ignoring_stop(ready: Path) -> subprocess.Popen[bytes]:
    """The command makes `ready` only once it ignores the request to stop."""
    return subprocess.Popen(["sh", "-c", f"{IGNORE_STOP}: > {shlex.quote(str(ready))}; exec sleep 30"])


def end_group_if_running(process: subprocess.Popen[Any]) -> None:
    """Only while its leader is unreaped, so the group's number cannot have gone to a new process."""
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def is_lock_free(path: Path) -> bool:
    with path.open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        else:
            return True


def list_descendants(pid: int) -> list[int]:
    rows = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, check=True).stdout
    parents = {int(child): int(parent) for child, parent in (row.split() for row in rows.splitlines())}
    found: list[int] = []
    frontier = [pid]

    while frontier:
        current = frontier.pop()
        children = [child for child, parent in parents.items() if parent == current]

        found.extend(children)
        frontier.extend(children)
    return found


class SilentServer:
    """Accepts connections and never answers, as a connection left open across sleep does."""

    def __init__(self) -> None:
        self._socket = socket.socket()
        self._accepted: list[socket.socket] = []
        self._connected = threading.Event()

        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(8)
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        """The listening socket closes first, so no connection is accepted after the others are closed."""
        self._socket.close()
        for connection in self._accepted:
            connection.close()

    @property
    def url(self) -> str:
        return f"https://127.0.0.1:{self._socket.getsockname()[1]}/x.git"

    def is_connected(self) -> bool:
        return self._connected.is_set()

    def _accept(self) -> None:
        with suppress(OSError):
            while True:
                connection, _ = self._socket.accept()

                self._accepted.append(connection)
                self._connected.set()


class RunWithinTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        short_slices = mock.patch.object(command_deadline, "WAIT_SLICE_SECONDS", SHORT_SLICE_SECONDS)

        self.folder = Path(folder.name)
        self.addCleanup(folder.cleanup)
        short_slices.start()
        self.addCleanup(short_slices.stop)

    def test_output_and_errors_are_kept(self) -> None:
        result = command_deadline.run_within(["sh", "-c", "printf out; printf err >&2"], 5, text=True)

        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "out", "err"))

    def test_bytes_stay_bytes(self) -> None:
        self.assertEqual(command_deadline.run_within(["printf", "a"], 5).stdout, b"a")

    def test_output_larger_than_a_pipe_survives_several_waits(self) -> None:
        script = "sleep 1; yes x | tr -d '\\n' | head -c 300000"
        result = command_deadline.run_within(["sh", "-c", script], 10, text=True)

        self.assertEqual(result.stdout, "x" * 300000)

    def test_a_character_split_across_waits_is_whole(self) -> None:
        script = "printf '\\352'; sleep 0.5; printf '\\260\\200'"
        result = command_deadline.run_within(["sh", "-c", script], 10, text=True, encoding=ENCODING)

        self.assertEqual(result.stdout, "\uac00")

    def test_output_closed_before_a_long_wait_is_kept(self) -> None:
        script = "printf done; exec 1>&- 2>&-; sleep 1"
        result = command_deadline.run_within(["sh", "-c", script], 10, text=True)

        self.assertEqual((result.returncode, result.stdout), (0, "done"))

    def test_undecodable_output_raises(self) -> None:
        with self.assertRaises(UnicodeDecodeError):
            command_deadline.run_within(["printf", "\\377"], 5, text=True, encoding=ENCODING)

    def test_a_command_past_its_limit_is_stopped(self) -> None:
        started = time.monotonic()

        with self.assertRaises(subprocess.TimeoutExpired) as raised:
            command_deadline.run_within(LONG_SLEEP, 0.5, text=True)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(raised.exception.timeout, 0.5)

    def test_a_limit_passed_during_sleep_ends_at_the_next_wait(self) -> None:
        read_jumping_seconds = make_jumping_clock(command_deadline.read_sleep_counting_seconds)
        started = time.monotonic()

        with (
            mock.patch.object(command_deadline, "read_sleep_counting_seconds", read_jumping_seconds),
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            command_deadline.run_within(LONG_SLEEP, 120, text=True)
        self.assertLess(time.monotonic() - started, 5)

    def test_git_past_its_limit_leaves_no_helper(self) -> None:
        """The clock jumps only once git's helper has connected, so a slow start cannot end git before the helper
        exists (review, 2027-01-01). git 2.54.0 ends its helper itself; later versions leave it to _end_command, as
        git 2.56.1 did on GitHub's runner (2027-01-01)."""
        server = SilentServer()
        environment = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
        }
        seen: list[int] = []
        real_end = command_deadline._end_command
        real_clock: Callable[[], float] = command_deadline.read_sleep_counting_seconds
        readings = itertools.count()

        def read_clock_jumping_once_connected() -> float:
            return real_clock() + (SLEPT_SECONDS if next(readings) > 0 and server.is_connected() else 0)

        def record_then_end(process: subprocess.Popen[str]) -> None:
            seen.extend(list_descendants(process.pid))
            real_end(process)

        def kill_left_helpers() -> None:
            for pid in seen:
                with suppress(ProcessLookupError, PermissionError):
                    os.kill(pid, signal.SIGKILL)

        self.addCleanup(kill_left_helpers)
        self.addCleanup(server.close)
        with (
            mock.patch.object(command_deadline, "read_sleep_counting_seconds", read_clock_jumping_once_connected),
            mock.patch.object(command_deadline, "_end_command", record_then_end),
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            command_deadline.run_within(
                ["git", "ls-remote", server.url], READY_LIMIT_SECONDS, text=True, env=environment
            )
        self.assertTrue(seen)
        self.assertTrue(all(is_gone_within_a_while(pid) for pid in seen))

    def test_a_command_past_its_limit_leaves_no_process_it_started(self) -> None:
        """A shell asked to stop leaves the command it waits on running, as git from 2.54.1 leaves git-remote-https, so
        the processes a command started are ended with it, and one that ignores the request is killed and gone when
        the runner returns."""
        for name, stop in (("asked", ""), ("ignoring", IGNORE_STOP)):
            with self.subTest(name):
                child_pid = self._run_past_limit_leaving_child(name, stop)

                self.assertFalse(is_alive(child_pid))

    def test_a_process_number_given_to_a_new_process_is_left_alone(self) -> None:
        process = subprocess.Popen(LONG_SLEEP)

        self.addCleanup(end_if_running, process)
        command_deadline._kill_matching_processes({process.pid: "another start"})
        with self.assertRaises(subprocess.TimeoutExpired):
            process.wait(timeout=SHORT_SLICE_SECONDS)
        started = command_deadline._read_started_processes(os.getpid())

        command_deadline._kill_matching_processes({process.pid: started[process.pid]})
        self.assertEqual(process.wait(timeout=START_WAIT_SECONDS), -signal.SIGKILL)

    def test_an_ended_command_is_not_looked_up_again(self) -> None:
        """Its number may already belong to another process."""
        process = subprocess.Popen(["true"])

        process.wait()
        with mock.patch.object(command_deadline, "_read_started_processes") as read:
            command_deadline._end_command(process)
        read.assert_not_called()

    def test_an_interruption_while_reading_the_processes_still_kills(self) -> None:
        ready = self.folder / "ready"
        process = start_ignoring_stop(ready)

        self.addCleanup(end_if_running, process)
        self.assertTrue(is_file_made_within_a_while(ready))
        with (
            mock.patch.object(command_deadline, "_read_started_processes", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            command_deadline._end_command(process)
        self.assertEqual(process.returncode, -signal.SIGKILL)

    def test_a_process_list_keeps_only_the_rows_it_can_read(self) -> None:
        cases: tuple[tuple[str, tuple[str, ...], dict[int, tuple[int, str]]], ...] = (
            ("missing", (MISSING_PROGRAM,), {}),
            ("header and short rows", ("printf", "PID PPID STARTED\\n12 x\\n"), {}),
            ("undecodable", ("printf", "12 1 \\377\\n"), {12: (1, "\ufffd")}),
        )

        for name, command, expected in cases:
            with self.subTest(name), mock.patch.object(command_deadline, "_PROCESS_LIST_COMMAND", command):
                self.assertEqual(command_deadline._read_process_rows(), expected)

    def test_a_missing_process_list_still_ends_the_command(self) -> None:
        with (
            mock.patch.object(command_deadline, "_PROCESS_LIST_COMMAND", (MISSING_PROGRAM,)),
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            command_deadline.run_within(LONG_SLEEP, SHORT_SLICE_SECONDS, text=True)

    def test_an_interruption_stops_the_command(self) -> None:
        real: Callable[[], float] = command_deadline.read_sleep_counting_seconds
        calls = iter(range(1_000_000))

        def read_interrupting_clock() -> float:
            if next(calls) == 4:
                raise KeyboardInterrupt
            else:
                return real()

        with (
            mock.patch.object(command_deadline, "read_sleep_counting_seconds", read_interrupting_clock),
            mock.patch.object(command_deadline, "_end_command", wraps=command_deadline._end_command) as ended,
            self.assertRaises(KeyboardInterrupt),
        ):
            command_deadline.run_within(LONG_SLEEP, 120, text=True)
        self.assertIsNotNone(ended.call_args.args[0].returncode)

    def test_a_second_interruption_while_stopping_still_kills(self) -> None:
        ready = self.folder / "ready"
        process = start_ignoring_stop(ready)

        self.addCleanup(end_if_running, process)
        self.assertTrue(is_file_made_within_a_while(ready))
        with (
            mock.patch.object(process, "wait", side_effect=[KeyboardInterrupt, None]),
            self.assertRaises(KeyboardInterrupt),
        ):
            command_deadline._end_command(process)
        process.wait()
        self.assertEqual(process.returncode, -signal.SIGKILL)

    def test_a_caller_ending_its_group_ends_the_command(self) -> None:
        pid_file = self.folder / "inner.pid"
        command = READY_COMMAND.format(stop="", pid=shlex.quote(str(pid_file)))
        outer = subprocess.Popen(
            [sys.executable, "-c", GROUP_CALLER, str(SCRIPTS_DIRECTORY), command],
            start_new_session=True,
        )

        self.addCleanup(end_group_if_running, outer)
        self.assertTrue(is_file_made_within_a_while(pid_file))
        os.killpg(outer.pid, signal.SIGTERM)
        outer.wait()
        self.assertTrue(is_gone_within_a_while(int(pid_file.read_text())))

    def _run_past_limit_leaving_child(self, name: str, stop: str) -> int:
        """The child writes its number only once it ignores the request, so the clock jumps after that."""
        child_path = self.folder / f"{name}.pid"
        child = READY_COMMAND.format(stop=stop, pid=shlex.quote(str(child_path)))
        script = f"sh -c {shlex.quote(child)} & wait"
        real_clock: Callable[[], float] = command_deadline.read_sleep_counting_seconds
        readings = itertools.count()

        def read_clock_jumping_once_started() -> float:
            return real_clock() + (SLEPT_SECONDS if next(readings) > 0 and child_path.exists() else 0)

        def kill_left_child() -> None:
            with suppress(ProcessLookupError, PermissionError, FileNotFoundError):
                os.kill(int(child_path.read_text()), signal.SIGKILL)

        self.addCleanup(kill_left_child)
        with (
            mock.patch.object(command_deadline, "read_sleep_counting_seconds", read_clock_jumping_once_started),
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            command_deadline.run_within(["sh", "-c", script], READY_LIMIT_SECONDS, text=True)
        return int(child_path.read_text())


class RunGroupWithinTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        short_slices = mock.patch.object(command_deadline, "WAIT_SLICE_SECONDS", SHORT_SLICE_SECONDS)

        self.folder = Path(folder.name)
        self.lock_path = self.folder / "lock"
        self.pid_path = self.folder / "pid"
        self.addCleanup(folder.cleanup)
        short_slices.start()
        self.addCleanup(short_slices.stop)

    def test_a_script_runs_in_a_group_of_its_own(self) -> None:
        result = command_deadline.run_group_within([sys.executable, "-c", "import os; print(os.getpgrp())"], 5)

        self.assertNotEqual(int(result.stdout), os.getpgrp())

    def test_a_script_past_its_limit_ends_with_the_command_holding_its_lock(self) -> None:
        with self.assertRaises(subprocess.TimeoutExpired):
            self._run_holder_past_its_limit_once_ready("")
        self._assert_command_gone_with_its_lock()

    def test_a_command_ignoring_the_stop_request_is_killed_before_the_run_returns(self) -> None:
        with (
            mock.patch.object(command_deadline, "_signal_group", wraps=command_deadline._signal_group) as signalled,
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            self._run_holder_past_its_limit_once_ready(IGNORE_STOP)
        self.assertIn(mock.call(mock.ANY, signal.SIGKILL), signalled.call_args_list)
        self._assert_command_gone_with_its_lock()

    def test_an_interruption_during_the_stop_request_still_kills_the_group(self) -> None:
        real: Callable[[subprocess.Popen[str], float], bool] = command_deadline._wait_for_empty_group
        waits = itertools.count()

        def interrupt_the_first_wait(process: subprocess.Popen[str], end: float) -> bool:
            if next(waits) == 0:
                raise KeyboardInterrupt
            else:
                return real(process, end)

        with (
            mock.patch.object(command_deadline, "_wait_for_empty_group", interrupt_the_first_wait),
            self.assertRaises(KeyboardInterrupt),
        ):
            self._run_holder_past_its_limit_once_ready(IGNORE_STOP)
        self._assert_command_gone_with_its_lock()

    def _run_holder_past_its_limit_once_ready(self, stop: str) -> None:
        command = READY_COMMAND.format(stop=stop, pid=shlex.quote(str(self.pid_path)))
        arguments = [sys.executable, "-c", LOCK_HOLDER, str(self.lock_path), "sh", "-c", command]
        real: Callable[[], float] = command_deadline.read_sleep_counting_seconds
        readings = itertools.count()

        def read_clock_jumping_once_ready() -> float:
            """The first reading sets the limit, so it never jumps, even when the command was ready before it."""
            return real() + (SLEPT_SECONDS if next(readings) > 0 and self.pid_path.exists() else 0)

        with mock.patch.object(command_deadline, "read_sleep_counting_seconds", read_clock_jumping_once_ready):
            command_deadline.run_group_within(arguments, READY_LIMIT_SECONDS)

    def _assert_command_gone_with_its_lock(self) -> None:
        self.assertFalse(is_alive(int(self.pid_path.read_text())))
        self.assertTrue(is_lock_free(self.lock_path))


class InstallCopyTest(unittest.TestCase):
    """install.py runs alone and reads no other module, so it keeps a copy of the waiting; the copy stays the same."""

    def test_install_keeps_the_same_waiting(self) -> None:
        copied = read_copied_parts("install.py")

        self.assertEqual(set(copied), COPIED_FUNCTIONS | COPIED_CONSTANTS)
        self.assertEqual(copied, read_copied_parts("command_deadline.py"))


class InstallGroupedStepTest(unittest.TestCase):
    """install.py's own step runner waits with the copy, so a step past its limit while the computer slept is cut off."""

    def test_a_grouped_step_past_its_limit_during_sleep_is_cut_off(self) -> None:
        read_jumping_seconds = make_jumping_clock(install.read_sleep_counting_seconds)

        with (
            mock.patch.object(install, "WAIT_SLICE_SECONDS", SHORT_SLICE_SECONDS),
            mock.patch.object(install, "read_sleep_counting_seconds", read_jumping_seconds),
        ):
            result = install.run_grouped_step(LONG_SLEEP, 120, None)
        self.assertTrue(result.timed_out)
        self.assertTrue(result.group_empty)


def read_copied_parts(file_name: str) -> dict[str, str]:
    """Each copied definition's syntax tree by name, so a difference in layout or comments does not count and a
    definition missing from either file does."""
    source = (SCRIPTS_DIRECTORY / file_name).read_text(encoding=ENCODING)
    found: dict[str, str] = {}

    for node in ast.parse(source).body:
        name = read_definition_name(node)

        if name in COPIED_FUNCTIONS | COPIED_CONSTANTS:
            found[name] = ast.dump(node)
    return found


def read_definition_name(node: ast.stmt) -> str:
    if isinstance(node, ast.FunctionDef):
        return node.name
    elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return node.target.id
    else:
        return ""


if __name__ == "__main__":
    unittest.main()
