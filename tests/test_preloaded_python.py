"""Tests for tests/preloaded_python.py: a call a fork of a preloaded Python serves gives what a new process gives.

Each check runs the same call both ways where it can and compares exit status, output, and errors, so the helper's
own idea of Python's behavior is never the reference.
"""

from __future__ import annotations

import ast
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import preloaded_python
from preloaded_python import OFF_VARIABLE, PreloadedPython
from steady_clock import COMMIT_DATE_VARIABLE, SteadyClock
from workflow_world import SCRIPTS_DIRECTORY, load_script

# The scripts the shell guard and folder-owner tests preload.
TESTED_SCRIPTS = [
    SCRIPTS_DIRECTORY / name
    for name in (
        "shell-guard-hook.py",
        "worktree-guard-hook.py",
        "claude-commit.py",
        "session-writes-hook.py",
        "folder_owner.py",
        "session_writes.py",
    )
]
PROBE_SCRIPT = """\
import json
import os
import sys

import __main__


def main():
    data = sys.stdin.read()
    shown = {
        "argv": sys.argv,
        "path0": sys.path[0],
        "cwd": os.getcwd(),
        "variable": os.environ.get("PROBE_VARIABLE"),
        "data": data,
        "file": __main__.__dict__.get("__file__"),
        "name": __name__,
        "globals": sorted(globals()),
        "loader": type(__main__.__loader__).__name__,
        "package": __package__,
        "spec": __spec__,
        "cached": __cached__,
    }
    print(json.dumps(shown))
    print("errors\\r\\nline", file=sys.stderr)
    sys.exit(int(os.environ.get("PROBE_EXIT", "0")))


if __name__ == "__main__":
    main()
"""
ECHO_SCRIPT = "import sys\nsys.stdout.buffer.write(sys.stdin.buffer.read())\n"
PROGRAMS = [
    "import sys\ndef fail():\n    raise ValueError('boom')\nfail()",
    "import sys\ntry:\n    1 / 0\nexcept ZeroDivisionError as error:\n    raise KeyError('x') from error",
    "import sys; sys.exit('bye')",
    "import sys; sys.exit(3)",
    "raise SystemExit(None)",
    "raise KeyboardInterrupt",
    "import os, signal; os.kill(os.getpid(), signal.SIGTERM)",
    "import atexit; atexit.register(print, 'at exit')",
    "class Held:\n    def __del__(self):\n        print('released')\nheld = Held()",
    "import threading, time\nthreading.Thread(target=lambda: (time.sleep(0.2), print('thread done'))).start()",
    "import os, sys; sys.stdout.write('lost'); os.close(1)",
    "import sys; sys.excepthook = lambda *a: print('own hook', a[0].__name__); raise ValueError",
    "import sys; print(sys.argv, repr(sys.path[0]), sorted(globals()))",
    "print(open('kept.txt', 'w').write('text'))",
    "x = (",
    "import sys; sys.stdout.write('x' * 100000); sys.stdout.flush()",
]
GRANDCHILD_PROGRAM = "import subprocess; subprocess.Popen(['sh', '-c', 'sleep 0.5; echo late'])"
TIMEOUT_PROGRAM = "import os, time; print(os.getpid(), flush=True); time.sleep(30)"
PARENT_PROGRAM = "import os; print(os.getppid())"
# Run in a served call, while its supervisor waits for it: the supervisor's parent is the server.
SERVER_PROGRAM = (
    "import os, subprocess; "
    "print(subprocess.run(['ps', '-o', 'ppid=', '-p', str(os.getppid())], capture_output=True, text=True).stdout)"
)
FAILING_SCRIPT = "def fail():\n    raise ValueError('relative')\n\n\nfail()\n"
BROKEN_SCRIPT = "x = (\n"
CLOSED_OUTPUTS_PROGRAM = "import os, time; os.close(1); os.close(2); time.sleep(30)"
HELD_OUTPUT_PROGRAM = "import subprocess; subprocess.Popen(['sleep', '5'])"
# Each of two calls marks its start and waits for the other's mark, so they pass only when both run at once.
MEETING_PROGRAM = (
    "import pathlib, sys, time\n"
    "pathlib.Path(sys.argv[1]).touch()\n"
    "deadline = time.monotonic() + 10\n"
    "while not pathlib.Path(sys.argv[2]).exists() and time.monotonic() < deadline:\n"
    "    time.sleep(0.01)\n"
    "print(pathlib.Path(sys.argv[2]).exists())\n"
)
POLL_SECONDS = 0.05
MAX_TIMEOUT_SECONDS = 10.0
SERVER_LIMIT_CALLS = 6
NOT_SERVED = "the helper ran this call as a new process"
HANDLE_VARIABLE = "ORCA_TERMINAL_HANDLE"
HANDLE_PROGRAM = "import time; time.sleep(30)"
PROCESS_WAIT_SECONDS = 5.0
LARGE_INPUT = bytes(range(256)) * 4096
THREAD_CALLS = 10
IMPURE_MODULES = {
    "a run-time variable": "import os\nSESSION = os.environ.get('CLAUDE_CODE_SESSION_ID')\n",
    "the whole environment": "import os\nVARIABLES = dict(os.environ)\n",
    "the working folder": "import os\nHERE = os.getcwd()\n",
    "a file": "from pathlib import Path\nTEXT = Path(__file__).with_name('data.txt').read_text()\n",
    "a folder": "import os\nNAMES = os.listdir(os.path.expanduser('~'))\n",
    "a process": "import subprocess\nsubprocess.run(['true'])\n",
    "a thread": "import threading, time\nthreading.Thread(target=time.sleep, args=(1,), daemon=True).start()\n",
    "an exit function": "import atexit\natexit.register(print)\n",
    "the import path": "import sys\nsys.path.append('/nowhere')\n",
    "a warning": "import warnings\nwarnings.warn('imported')\n",
    "printed output": "print('imported')\n",
}
# Calls whose results a module keeps from its import would hold the server's value in every fork; the recording sees
# files, folders, and the environment, and this list covers the clock, process numbers, randomness, and file checks.
IMPORT_TIME_CALLS = frozenset(
    {
        "time",
        "time_ns",
        "monotonic",
        "perf_counter",
        "process_time",
        "localtime",
        "gmtime",
        "ctime",
        "strftime",
        "now",
        "utcnow",
        "today",
        "getpid",
        "getppid",
        "urandom",
        "uuid1",
        "uuid4",
        "randint",
        "randrange",
        "token_hex",
        "gethostname",
        "getuser",
        "exists",
        "is_file",
        "is_dir",
        "isfile",
        "isdir",
        "islink",
        "lexists",
        "stat",
        "lstat",
        "access",
        "getmtime",
        "getsize",
        "listdir",
        "scandir",
        "iterdir",
        "walk",
        "glob",
        "rglob",
        "read_text",
        "read_bytes",
        "open",
        "readlink",
        "which",
        "getcwd",
        "cwd",
    }
)
MAIN_CHECK = "__main__"
integration_commands = load_script("integration_commands")


class PreloadedPythonTest(unittest.TestCase):
    def setUp(self) -> None:
        """These tests start forks themselves, so a run with forks turned off still tests them, and a test that
        stops a server never mistakes the test's own parent for one."""
        directory = tempfile.TemporaryDirectory()
        variables = mock.patch.dict(os.environ)

        variables.start()
        self.addCleanup(variables.stop)
        os.environ.pop(OFF_VARIABLE, None)
        self.addCleanup(directory.cleanup)
        self.root = Path(os.path.realpath(directory.name))
        self.probe = self.root / "probe.py"
        self.echo = self.root / "echo.py"
        self.probe.write_text(PROBE_SCRIPT, encoding="utf-8")
        self.echo.write_text(ECHO_SCRIPT, encoding="utf-8")
        self.python = PreloadedPython([self.probe, self.echo])
        self.addCleanup(self.python.close)

    def run_both(self, arguments: list[str], **options: Any) -> tuple[subprocess.CompletedProcess[Any], ...]:
        """The helper's call must be served by a fork, so a call it ran as a new process fails the test."""
        new = subprocess.run(arguments, check=False, **options)

        with mock.patch.object(subprocess, "run", side_effect=AssertionError(NOT_SERVED)):
            forked = self.python.run(arguments, **options)
        return new, forked

    def assert_same(self, arguments: list[str], **options: Any) -> None:
        new, forked = self.run_both(arguments, **options)

        self.assertEqual(
            (forked.args, forked.returncode, forked.stdout, forked.stderr),
            (new.args, new.returncode, new.stdout, new.stderr),
        )

    def test_a_script_sees_what_a_new_process_sees(self) -> None:
        environment = {**os.environ, "PROBE_VARIABLE": "는 value", "PROBE_EXIT": "3"}

        for cwd in (None, self.root, "/"):
            with self.subTest(cwd=cwd):
                self.assert_same(
                    [sys.executable, str(self.probe), "a b", "다"],
                    input="첫 줄\n",
                    env=environment,
                    cwd=cwd,
                    capture_output=True,
                    text=True,
                )

    def test_a_relative_script_path_is_read_from_the_calls_folder(self) -> None:
        (self.root / "failing.py").write_text(FAILING_SCRIPT, encoding="utf-8")
        (self.root / "broken.py").write_text(BROKEN_SCRIPT, encoding="utf-8")
        for name in (self.probe.name, "failing.py", "broken.py"):
            with self.subTest(name=name):
                self.assert_same([sys.executable, name], input="", cwd=self.root, capture_output=True, encoding="utf-8")

    def test_programs_end_as_a_new_process_ends(self) -> None:
        for program in PROGRAMS:
            with self.subTest(program=program):
                self.assert_same([sys.executable, "-c", program, "x"], cwd=self.root, capture_output=True, text=True)

    def test_bytes_pass_through_whole(self) -> None:
        self.assert_same([sys.executable, str(self.echo)], input=LARGE_INPUT, capture_output=True)

    def test_input_a_script_never_reads_ends_as_a_new_process_ends(self) -> None:
        self.assert_same([sys.executable, "-c", "pass"], input=LARGE_INPUT, capture_output=True)

    def test_a_grandchild_holding_the_output_is_waited_for(self) -> None:
        self.assert_same([sys.executable, "-c", GRANDCHILD_PROGRAM], capture_output=True, text=True)

    def test_a_timeout_kills_the_process_and_keeps_its_output(self) -> None:
        arguments = [sys.executable, "-c", TIMEOUT_PROGRAM]

        with self.assertRaises(subprocess.TimeoutExpired) as raised:
            self.python.run(arguments, capture_output=True, timeout=1)
        process = int(raised.exception.output.decode())

        self.assertEqual((raised.exception.cmd, raised.exception.timeout), (arguments, 1))
        self.assertTrue(wait_until_gone(process), process)

    def test_a_timeout_holds_after_the_outputs_close_or_the_process_ends(self) -> None:
        """A process that closed its outputs still has to end in time, and one that ended while its child holds the
        outputs leaves a timeout, not a lost connection."""
        for program in (CLOSED_OUTPUTS_PROGRAM, HELD_OUTPUT_PROGRAM):
            for run in (subprocess.run, self.python.run):
                with self.subTest(program=program, run=run.__qualname__):
                    started = time.monotonic()

                    with self.assertRaises(subprocess.TimeoutExpired):
                        run([sys.executable, "-c", program], capture_output=True, timeout=1)
                    self.assertLess(time.monotonic() - started, MAX_TIMEOUT_SECONDS)

    def test_check_raises_as_subprocess_does(self) -> None:
        arguments = [sys.executable, "-c", "import sys; print('out'); sys.exit(4)"]

        with self.assertRaises(subprocess.CalledProcessError) as new:
            subprocess.run(arguments, capture_output=True, text=True, check=True)
        with self.assertRaises(subprocess.CalledProcessError) as forked:
            self.python.run(arguments, capture_output=True, text=True, check=True)
        self.assertEqual(
            (forked.exception.returncode, forked.exception.cmd, forked.exception.output),
            (new.exception.returncode, new.exception.cmd, new.exception.output),
        )

    def test_calls_from_two_threads_run_at_once(self) -> None:
        results: list[str] = []
        marks = [str(self.root / "first"), str(self.root / "second")]

        def call(number: int) -> None:
            for _ in range(THREAD_CALLS):
                result = self.python.run(
                    [sys.executable, str(self.echo)], input=f"{number}", capture_output=True, text=True
                )

                results.append(result.stdout)

        def meet(own: str, other: str) -> None:
            result = self.python.run(
                [sys.executable, "-c", MEETING_PROGRAM, own, other], capture_output=True, text=True
            )

            results.append(result.stdout.strip())

        threads = [
            *(threading.Thread(target=call, args=(number,)) for number in (1, 2)),
            threading.Thread(target=meet, args=marks),
            threading.Thread(target=meet, args=marks[::-1]),
        ]

        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(results), ["1"] * THREAD_CALLS + ["2"] * THREAD_CALLS + ["True", "True"])

    def test_the_steady_clock_dates_a_forked_call_as_a_new_one(self) -> None:
        clock = SteadyClock()
        environment = dict(os.environ)

        clock.update_environment(environment)
        clock.start()
        self.addCleanup(clock.stop)
        for run in (subprocess.run, self.python.run):
            with self.subTest(run=run.__qualname__):
                program = f"import os; print(os.environ.get('{COMMIT_DATE_VARIABLE}'))"

                del environment[COMMIT_DATE_VARIABLE]
                result = run([sys.executable, "-c", program], env=environment, capture_output=True, text=True)

                self.assertEqual(result.stdout.strip(), environment.get(COMMIT_DATE_VARIABLE))
                self.assertIn(COMMIT_DATE_VARIABLE, environment)

    def test_a_server_shows_no_terminal_handle_to_the_guards_process_reading(self) -> None:
        """The worktree guard finds a terminal's processes by the handle in their starting environment, so a server
        started for one call must not hold that call's handle for the calls after it."""
        handle = f"probe-{os.getpid()}"
        environment = {**os.environ, HANDLE_VARIABLE: handle}

        self.python.run([sys.executable, "-c", "pass"], env=environment, capture_output=True)
        with subprocess.Popen([sys.executable, "-c", HANDLE_PROGRAM], env=environment) as holder:
            try:
                holders = wait_for_holders(handle)
            finally:
                holder.kill()
        self.assertEqual(holders, {holder.pid})

    def test_a_fork_serves_a_call_unless_turned_off(self) -> None:
        arguments = [sys.executable, "-c", PARENT_PROGRAM]
        served = self.python.run(arguments, capture_output=True, text=True)

        with mock.patch.dict(os.environ, {OFF_VARIABLE: "1"}):
            new = self.python.run(arguments, capture_output=True, text=True)
        self.assertNotEqual(int(served.stdout), os.getpid())
        self.assertEqual(int(new.stdout), os.getpid())

    def test_calls_it_cannot_serve_run_as_new_processes(self) -> None:
        cases = {
            "another program": (["echo", "x"], {"capture_output": True}),
            "a start option": ([sys.executable, "-I", "-c", PARENT_PROGRAM], {"capture_output": True}),
            "no captured output": ([sys.executable, "-c", PARENT_PROGRAM], {"stdout": subprocess.PIPE}),
            "a relative module path": (
                [sys.executable, "-c", PARENT_PROGRAM],
                {"capture_output": True, "env": {**os.environ, "PYTHONPATH": "relative"}},
            ),
        }

        for name, (arguments, options) in cases.items():
            with self.subTest(name=name):
                result = self.python.run(arguments, **options)

                self.assertEqual(result.returncode, 0)
                if arguments[0] == sys.executable:
                    self.assertEqual(int(result.stdout), os.getpid())

    def test_a_closed_helper_still_runs_calls_as_new_processes(self) -> None:
        self.python.close()
        result = self.python.run([sys.executable, "-c", PARENT_PROGRAM], capture_output=True, text=True)

        self.assertEqual(int(result.stdout), os.getpid())

    def test_a_call_whose_server_is_gone_runs_as_a_new_process(self) -> None:
        server = self.stop_server(signal.SIGKILL)

        os.waitpid(server, 0)
        result = self.python.run([sys.executable, "-c", PARENT_PROGRAM], capture_output=True, text=True)

        self.assertEqual(int(result.stdout), os.getpid())

    def test_a_call_queued_at_a_server_that_dies_runs_as_a_new_process(self) -> None:
        """The connection reaches the stopped server's queue; once the server is killed, no supervisor took it. The
        helper waits for the server it drops, so the test only checks that no server is left, whichever reaped it: a
        wait of its own raced the helper's, and on GitHub's slower runner the helper came first and the test's wait
        found no child (2026-12-23)."""
        server = self.stop_server(signal.SIGSTOP)
        entered = threading.Event()
        results: list[str] = []
        run_on_server = preloaded_python._run_on_server

        def enter(*arguments: Any) -> subprocess.CompletedProcess[Any]:
            entered.set()
            return run_on_server(*arguments)

        def call() -> None:
            result = self.python.run([sys.executable, "-c", PARENT_PROGRAM], capture_output=True, text=True)

            results.append(result.stdout.strip())

        with mock.patch.object(preloaded_python, "_run_on_server", enter):
            thread = threading.Thread(target=call)

            thread.start()
            self.assertTrue(entered.wait(MAX_TIMEOUT_SECONDS))
            os.kill(server, signal.SIGKILL)
            thread.join()
        self.assertFalse(is_running(server))
        self.assertEqual(results, [str(os.getpid())])

    def test_more_environments_than_servers_are_all_served(self) -> None:
        arguments = [sys.executable, "-c", PARENT_PROGRAM]

        for number in [*range(SERVER_LIMIT_CALLS), 0]:
            with self.subTest(number=number):
                environment = {**os.environ, "PROBE_VARIABLE": str(number)}
                result = self.python.run(arguments, env=environment, capture_output=True, text=True)

                self.assertNotEqual(int(result.stdout), os.getpid())

    def stop_server(self, signal_number: int) -> int:
        """Signal the server of a call this test made, after checking that it is this test's own child."""
        server = int(self.python.run([sys.executable, "-c", SERVER_PROGRAM], capture_output=True, text=True).stdout)
        parent = subprocess.run(["ps", "-o", "ppid=", "-p", str(server)], capture_output=True, text=True, check=True)

        self.assertEqual(int(parent.stdout), os.getpid())
        os.kill(server, signal_number)
        return server

    def test_imports_that_use_what_a_call_changes_are_not_preloaded(self) -> None:
        for name, module in IMPURE_MODULES.items():
            with self.subTest(name=name):
                script = self.write_importing_script(name, module)
                python = PreloadedPython([script])

                self.addCleanup(python.close)
                self.assertNotEqual(python.read_preload().problems, [])
                result = python.run([sys.executable, str(script)], capture_output=True, text=True)

                self.assertEqual((result.returncode, int(result.stdout.split()[-1])), (0, os.getpid()), result.stderr)

    def test_a_server_ends_with_the_test_process(self) -> None:
        program = (
            "import os, subprocess, sys\n"
            f"sys.path.insert(0, {str(Path(__file__).parent)!r})\n"
            "from preloaded_python import PreloadedPython\n"
            f"python = PreloadedPython([{str(self.probe)!r}])\n"
            f"call = python.run([sys.executable, '-c', {SERVER_PROGRAM!r}], capture_output=True, text=True)\n"
            "print(call.stdout.strip())\n"
            "sys.stdout.flush()\n"
            "os._exit(0)\n"
        )
        result = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, check=True)

        self.assertTrue(wait_until_gone(int(result.stdout)), result.stdout)

    def write_importing_script(self, name: str, module: str) -> Path:
        folder = self.root / name.replace(" ", "-")
        script = folder / "script.py"

        folder.mkdir()
        (folder / "data.txt").write_text("data", encoding="utf-8")
        (folder / "impure.py").write_text(module, encoding="utf-8")
        script.write_text("import os\nimport impure\nprint(os.getppid())\n", encoding="utf-8")
        return script


class PreloadedScriptsTest(unittest.TestCase):
    def test_the_tested_scripts_import_cleanly(self) -> None:
        python = PreloadedPython(TESTED_SCRIPTS)

        self.addCleanup(python.close)
        preload = python.read_preload()
        findings = [finding for file in preload.files for finding in find_import_time_calls(Path(file))]

        self.assertEqual(preload.problems, [])
        self.assertIn(str((SCRIPTS_DIRECTORY / "shell_command.py").resolve()), preload.files)
        self.assertEqual(findings, [])


def find_import_time_calls(path: Path) -> list[str]:
    """Calls a module makes while it is imported: everything outside function bodies and the main block, with
    decorators and default values, which run at import too."""
    findings: list[str] = []

    def visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for child in [*getattr(node, "decorator_list", []), *node.args.defaults, *node.args.kw_defaults]:
                if child is not None:
                    visit(child)
        elif isinstance(node, ast.If) and is_main_check(node.test):
            for child in node.orelse:
                visit(child)
        else:
            if isinstance(node, ast.Call) and read_called_name(node.func) in IMPORT_TIME_CALLS:
                findings.append(f"{path.name}:{node.lineno} {read_called_name(node.func)}")
            for child in ast.iter_child_nodes(node):
                visit(child)

    visit(ast.parse(path.read_bytes(), str(path)))
    return findings


def read_called_name(function: ast.expr) -> str:
    if isinstance(function, ast.Attribute):
        return function.attr
    elif isinstance(function, ast.Name):
        return function.id
    else:
        return ""


def is_main_check(test: ast.expr) -> bool:
    return (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__name__"
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.Eq)
        and any(isinstance(item, ast.Constant) and item.value == MAIN_CHECK for item in test.comparators)
    )


def wait_until_gone(process: int) -> bool:
    deadline = time.monotonic() + PROCESS_WAIT_SECONDS

    while is_running(process) and time.monotonic() < deadline:
        time.sleep(POLL_SECONDS)
    return not is_running(process)


def is_running(process: int) -> bool:
    try:
        os.kill(process, 0)
        return True
    except ProcessLookupError:
        return False


def wait_for_holders(handle: str) -> set[int]:
    """The processes whose starting environment holds the handle, once the one this test started shows."""
    deadline = time.monotonic() + PROCESS_WAIT_SECONDS
    holders = read_holders(handle)

    while len(holders) < 1 and time.monotonic() < deadline:
        time.sleep(POLL_SECONDS)
        holders = read_holders(handle)
    return holders


def read_holders(handle: str) -> set[int]:
    return {
        pid for pid, value in integration_commands.read_process_variable(HANDLE_VARIABLE).items() if value == handle
    }


if __name__ == "__main__":
    unittest.main()
