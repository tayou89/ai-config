"""run_in_own_group, which runs Codex for the live checks, and remove_case_folder: a program Codex leaves running ends
before the run returns, so a case's folder can be removed at once (INDEX row of 2026-12-17: "Directory not empty:
'plugins'")."""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from codex_live_checks import remove_case_folder, run_in_own_group

_ENCODING = "utf-8"
_WRITER = """import os, pathlib, sys, time
work = pathlib.Path(sys.argv[1])
state = pathlib.Path(sys.argv[2])
target = work / "plugins" / "x"
target.mkdir(parents=True)
(state / "writer.tmp").write_text(str(os.getpid()), encoding="utf-8")
(state / "writer.tmp").replace(state / "writer.pid")
end = time.monotonic() + 30
while time.monotonic() < end:
    target.mkdir(parents=True, exist_ok=True)
    (target / "f").write_text("x", encoding="utf-8")
    time.sleep(0.002)
"""
_PARENT = """import os, pathlib, subprocess, sys, time
work, state, writer, mode = sys.argv[1:5]
pathlib.Path(state, "parent.pid").write_text(str(os.getpid()), encoding="utf-8")
detached = mode == "detached"
output = None if detached else subprocess.DEVNULL
subprocess.Popen(
    [sys.executable, "-c", writer, work, state],
    stdin=subprocess.DEVNULL,
    stdout=output,
    stderr=output,
    start_new_session=detached,
)
while not pathlib.Path(state, "writer.pid").exists():
    time.sleep(0.005)
print("parent done", flush=True)
if mode == "sleep":
    time.sleep(30)
"""
_KEPT = """import os, sys
print(os.getcwd())
print(os.environ["LIVE_CHECK_VALUE"])
print("err", file=sys.stderr)
sys.exit(7)
"""
_EXIT_MODE = "exit"
_SLEEP_MODE = "sleep"
_DETACHED_MODE = "detached"
_WRITER_ID_FILE = "writer.pid"
_PARENT_ID_FILE = "parent.pid"
_PARENT_DONE = "parent done\n"
_VALUE_VARIABLE = "LIVE_CHECK_VALUE"
_VALUE = "kept value"
_TIMEOUT_SECONDS = 20.0
_SHORT_TIMEOUT_SECONDS = 3.0
_ENDED_WAIT_SECONDS = 2.0
_POLL_SECONDS = 0.02
_LEFT_FILE = "left.txt"


class RunInOwnGroupTest(unittest.TestCase):
    def setUp(self) -> None:
        self._work = Path(tempfile.mkdtemp(prefix="own-group-work-")).resolve()
        self._state = Path(tempfile.mkdtemp(prefix="own-group-state-")).resolve()

        self.addCleanup(shutil.rmtree, self._state, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self._work, ignore_errors=True)
        self.addCleanup(self._stop_processes)

    def test_a_program_left_writing_ends_before_the_run_returns(self) -> None:
        result = run_in_own_group(self._make_parent(_EXIT_MODE), self._work, os.environ, _TIMEOUT_SECONDS)

        shutil.rmtree(self._work)
        self.assertEqual((result.returncode, result.stdout), (0, _PARENT_DONE))
        self.assertTrue(_wait_process_ended(self._read_process_id(_WRITER_ID_FILE)))

    def test_a_timeout_ends_the_whole_group(self) -> None:
        with self.assertRaises(subprocess.TimeoutExpired):
            run_in_own_group(self._make_parent(_SLEEP_MODE), self._work, os.environ, _SHORT_TIMEOUT_SECONDS)
        shutil.rmtree(self._work)
        self.assertTrue(_wait_process_ended(self._read_process_id(_PARENT_ID_FILE)))
        self.assertTrue(_wait_process_ended(self._read_process_id(_WRITER_ID_FILE)))

    def test_a_timeout_after_the_program_ended_is_still_a_timeout(self) -> None:
        """The program ends while a program in a session of its own keeps the output open: its group then holds only
        that ended program, which macOS answers with a permission error the run must not raise in place of the
        timeout."""
        with self.assertRaises(subprocess.TimeoutExpired):
            run_in_own_group(self._make_parent(_DETACHED_MODE), self._work, os.environ, _SHORT_TIMEOUT_SECONDS)
        self.assertTrue(_wait_process_ended(self._read_process_id(_PARENT_ID_FILE)))

    def test_an_interruption_ends_the_whole_group(self) -> None:
        def interrupt(*_arguments: object, **_options: object) -> tuple[str, str]:
            _wait_file(self._state / _WRITER_ID_FILE)
            raise KeyboardInterrupt

        with mock.patch.object(subprocess.Popen, "communicate", interrupt), self.assertRaises(KeyboardInterrupt):
            run_in_own_group(self._make_parent(_SLEEP_MODE), self._work, os.environ, _TIMEOUT_SECONDS)
        shutil.rmtree(self._work)
        self.assertTrue(_wait_process_ended(self._read_process_id(_PARENT_ID_FILE)))
        self.assertTrue(_wait_process_ended(self._read_process_id(_WRITER_ID_FILE)))

    def test_exit_code_outputs_folder_and_environment_are_kept(self) -> None:
        environment = {**os.environ, _VALUE_VARIABLE: _VALUE}
        result = run_in_own_group([sys.executable, "-c", _KEPT], self._work, environment, _TIMEOUT_SECONDS)

        self.assertEqual(
            (result.returncode, result.stdout, result.stderr),
            (7, f"{os.path.realpath(self._work)}\n{_VALUE}\n", "err\n"),
        )

    def _make_parent(self, mode: str) -> list[str]:
        return [sys.executable, "-c", _PARENT, str(self._work), str(self._state), _WRITER, mode]

    def _read_process_id(self, name: str) -> int:
        return int((self._state / name).read_text(encoding=_ENCODING))

    def _stop_processes(self) -> None:
        """A program the code under test left running would write for 30 seconds more; stop it so no test leaks one."""
        for name in (_PARENT_ID_FILE, _WRITER_ID_FILE):
            path = self._state / name

            if path.exists():
                process_id = int(path.read_text(encoding=_ENCODING))

                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.kill(process_id, signal.SIGKILL)
                _wait_process_ended(process_id)


class RemoveCaseFolderTest(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="case-folder-")
        self._directory = Path(self._temporary.name).resolve()

        self.addCleanup(self._temporary.cleanup)
        (self._directory / _LEFT_FILE).write_text("x", encoding=_ENCODING)

    def test_a_folder_is_removed(self) -> None:
        remove_case_folder(self._temporary, self._directory, True)

        self.assertFalse(self._directory.exists())

    def test_a_folder_left_after_a_finished_case_fails_naming_what_stayed(self) -> None:
        with mock.patch.object(self._temporary, "cleanup", side_effect=OSError("busy")), self.assertRaisesRegex(
            RuntimeError, _LEFT_FILE
        ):
            remove_case_folder(self._temporary, self._directory, True)

    def test_a_folder_left_after_a_failed_case_is_only_printed(self) -> None:
        printed = io.StringIO()

        with mock.patch.object(self._temporary, "cleanup", side_effect=OSError("busy")), contextlib.redirect_stderr(printed):
            remove_case_folder(self._temporary, self._directory, False)
        self.assertIn(_LEFT_FILE, printed.getvalue())


def _wait_process_ended(process_id: int) -> bool:
    """Whether the process ended; one just ended can stay a few moments until the system collects it, so this waits
    briefly for that, never for one that keeps running."""
    deadline = time.monotonic() + _ENDED_WAIT_SECONDS
    is_present = _is_process_present(process_id)

    while is_present and time.monotonic() < deadline:
        time.sleep(_POLL_SECONDS)
        is_present = _is_process_present(process_id)
    return not is_present


def _is_process_present(process_id: int) -> bool:
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
        return False
    else:
        return True


def _wait_file(path: Path) -> None:
    deadline = time.monotonic() + _TIMEOUT_SECONDS

    while not path.exists() and time.monotonic() < deadline:
        time.sleep(_POLL_SECONDS)


if __name__ == "__main__":
    unittest.main()
