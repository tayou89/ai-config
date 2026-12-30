"""Tests for scripts/check-commit.py and .githooks/pre-commit.

Each test builds a small repository with the real check script, the real
hook, a stand-in sync script, and a one-file test suite that reads
value.txt from the copied index. Commits go through plain git and the
link install.py writes in the repository's Git hooks folder, as they do in
the shared checkout. The parallel test run that only GitHub's check uses is
tested on small test folders of its own.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from workflow_world import load_script

install = load_script("install")
REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
RUNNER = "scripts/check-commit.py"
HOOK_FILE = ".githooks/pre-commit"
LINK_FILE = ".git/hooks/pre-commit"
COPIED_FILES = (RUNNER, "scripts/secret_files.py", HOOK_FILE)
PRIVATE_INDEX_VARIABLE = "GIT_INDEX_FILE"
GOOD_VALUE = "good\n"
BAD_VALUE = "bad\n"
FAKE_GITHUB_TOKEN = "gh" + "p_" + "B" * 36
PASSING_STAND_IN = "import sys\nsys.exit(0)\n"
FAILING_STAND_IN = "import sys\nsys.exit(1)\n"
STAND_IN_SCRIPTS = (
    "sync-shared-rules.py",
    "check-references.py",
    "check-rule-size.py",
    "check-codex-skills.py",
    "check-time-comparisons.py",
)
PARALLEL_TESTS_OPTION = "--parallel-tests"
SYNC_STAND_IN = "scripts/sync-shared-rules.py"
SAMPLE_TEST_NAME = "test_value_in_the_copied_index"
SYSTEM_PYTHON = "/usr/bin/python3"
SYSTEM_PYTHON_LINE = f"python={SYSTEM_PYTHON}"
HOOK_RUN_LINE = '"$python" "$copy/scripts/check-commit.py"'
HOOK_COMMENT = "#"
FALLBACK_NOTE = "is missing, so the check runs python3 from PATH"
DECOY_FOLDER = "decoy-bin"
DECOY_PYTHON = "#!/bin/sh\necho 'ran python3 from PATH instead of the system Python' >&2\nexit 99\n"
EXECUTABLE_MODE = 0o755
WORKFLOW_FILE = ".github/workflows/checks.yml"
PRINT_VERSION_PROGRAM = "import sys; sys.stdout.write(sys.version)"
VERSION_TEST_PATH = "tests/test_version.py"
VERSION_TEST = """import sys
import unittest


class VersionTest(unittest.TestCase):
    def test_runs_on_the_expected_python(self):
        self.assertEqual(sys.version, {expected!r})
"""
SKIPPED_TESTS = "tests: not run"
TESTS_CHECK_LINE = "    (TESTS_CHECK,"
ADDED_CHECK_NAME = "a check only the edited runner lists"
ADDED_CHECK_LINE = f'    ("{ADDED_CHECK_NAME}", ["scripts/added-check.py"]),\n'
SIZE_SCRIPT = "scripts/check-rule-size.py"
SIZE_RECORD = "always-loaded-sizes.json"
SIZE_GLOBAL_FILE = "global-instructions.md"
SIZE_RULE_FILES = {
    SIZE_GLOBAL_FILE: 1_000,
    "CLAUDE.md": 1_000,
    "rules/core.md": 1_000,
    "codex/global-instructions.md": 1_000,
}
SIZE_SETTINGS = '{"config": {"project_doc_max_bytes": 65536}}\n'
CODEX_HOME_VARIABLE = "CODEX_HOME"
CHILD_PID_FILE = "child.pid"
TESTS_FOLDER = "tests"
EXTRA_FOLDER = "extra"
PACKAGE_MARKER = "__init__.py"
LONG_SLEEP_SECONDS = 300
PASSING_NAME = "test_passing.py"
HELPER_NAME = "helper_value.py"
SKIPPING_NAME = "test_skipping.py"
FILE_TIME_LINE = r"\n +\d+\.\ds +2 tests  {name}\n"
HELPER_TEXT = "VALUE = 1\n"
PASSING_FILE = '''import unittest

import helper_value


class PassingTest(unittest.TestCase):
    def test_reads_a_helper_beside_it(self):
        self.assertEqual(helper_value.VALUE, 1)

    def test_passes(self):
        self.assertTrue(True)
'''
SKIPPING_FILE = '''import unittest


class SkippingTest(unittest.TestCase):
    @unittest.skip("not here")
    def test_skipped(self):
        pass

    def test_passes(self):
        self.assertTrue(True)
'''
FAILING_FILE = '''import unittest


class FailingTest(unittest.TestCase):
    def test_fails(self):
        self.fail("failure-marker")
'''
MISSING_MODULE = "module_that_does_not_exist_zz"
BROKEN_IMPORT_FILE = f"import {MISSING_MODULE}\n"
PARTED_LOG = "ran.log"
SET_UP_LINE = "set up FirstTest"
EARLY_EXIT_FILE = '''import os
import unittest


class EarlyExitTest(unittest.TestCase):
    def test_leaves_without_a_result(self):
        os._exit(0)
'''
DELEGATING_FILE = '''import os
import unittest


class DelegatingTest(unittest.TestCase):
    def test_passes(self):
        self.assertTrue(True)


def load_tests(loader, tests, pattern):
    extra = os.path.join(os.path.dirname(__file__), "extra")
    tests.addTests(loader.discover(extra, pattern=pattern, top_level_dir=extra))
    return tests
'''
DELEGATED_FILE = '''import unittest


class DelegatedTest(unittest.TestCase):
    def test_passes(self):
        self.assertTrue(True)
'''
STUCK_FILE = f'''import subprocess
import time
import unittest
from pathlib import Path


class StuckTest(unittest.TestCase):
    def test_hangs(self):
        child = subprocess.Popen(["sleep", "{LONG_SLEEP_SECONDS}"])
        Path("{CHILD_PID_FILE}").write_text(str(child.pid))
        time.sleep({LONG_SLEEP_SECONDS})
'''
LEFT_RUNNING_FILE = f'''import subprocess
import unittest
from pathlib import Path


class LeftRunningTest(unittest.TestCase):
    def test_leaves_a_program_running(self):
        child = subprocess.Popen(["sleep", "{LONG_SLEEP_SECONDS}"])
        Path("{CHILD_PID_FILE}").write_text(str(child.pid))
'''
PARTED_FILE = f'''import unittest
from pathlib import Path


def note(line):
    with Path("{PARTED_LOG}").open("a") as log:
        log.write(line + "\\n")


class FirstTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        note("{SET_UP_LINE}")

    def test_one(self):
        note(self.id())

    def test_two(self):
        note(self.id())

    def test_three(self):
        note(self.id())

    def test_four(self):
        note(self.id())

    def test_five(self):
        note(self.id())


class SecondTest(unittest.TestCase):
    def test_six(self):
        note(self.id())

    def test_seven(self):
        note(self.id())

    def test_eight(self):
        note(self.id())
'''
PARTED_NAME = "test_parted.py"
PARTED_TESTS = 8
SMALL_PART = 3
PARTED_PARTS = 3
PARTED_SET_UPS = 2
FAILING_PART_SIZE = 2
PART_SIZE_SETTING = "TESTS_PER_PART"
PART_FAILING_NAME = "test_part_failing.py"
PARTED_BROKEN_NAME = "test_parted_broken.py"
PART_FAILING_FILE = '''import unittest


class PartFailingTest(unittest.TestCase):
    def test_a(self):
        pass

    def test_b(self):
        pass

    def test_c(self):
        pass

    def test_d(self):
        self.fail("failure-marker")
'''
UNPARSABLE_FILE = "def broken(:\n"
PARTED_BROKEN_FILE = BROKEN_IMPORT_FILE + PART_FAILING_FILE
STUCK_NAME = "test_stuck.py"
SHORT_TEST_LIMIT_SECONDS = 4.0
QUICK_RUN_SECONDS = 60.0
PROCESS_WAIT_SECONDS = 5.0
PROCESS_POLL_SECONDS = 0.1
SAMPLE_TEST = '''import os
import unittest
from pathlib import Path


class SampleTest(unittest.TestCase):
    def test_value_in_the_copied_index(self):
        self.assertEqual(Path("value.txt").read_text(), "good\\n")
        self.assertNotIn("GIT_INDEX_FILE", os.environ)
        self.assertNotIn("GIT_DIR", os.environ)
'''


def make_many_tests_file(count: int, helper_prefix: str) -> str:
    """A file of one class with `count` tests, each followed by a method named with `helper_prefix` when one is given,
    which the part count must not take for a test."""
    helpers = [
        f"    def {helper_prefix}{index}(self):\n        pass\n\n" if helper_prefix else "" for index in range(count)
    ]
    tests = [f"    def test_{index}(self):\n        pass\n\n{helpers[index]}" for index in range(count)]

    return "import unittest\n\n\nclass ManyTest(unittest.TestCase):\n" + "".join(tests)


class CheckCommitFixture:
    def __init__(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.repository = self.root / "repository"
        self.private_index = self.root / "private-index"
        self.git_config = self.root / "gitconfig"
        self.temporary = self.root / "tmp"
        self.codex_home = self.root / "codex-home"

    def create(self) -> None:
        self.git_config.write_text("[user]\n\tname = Check Test\n\temail = check@example.com\n")
        self.temporary.mkdir()
        for relative in COPIED_FILES:
            target = self.repository / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPOSITORY_ROOT / relative, target)
        for stand_in in STAND_IN_SCRIPTS:
            (self.repository / "scripts" / stand_in).write_text(PASSING_STAND_IN)
        (self.repository / TESTS_FOLDER).mkdir()
        (self.repository / TESTS_FOLDER / "test_sample.py").write_text(SAMPLE_TEST)
        (self.repository / "value.txt").write_text(GOOD_VALUE)
        self.run_git("init", "-q", "-b", "main")
        install.write_executable_text(self.repository / LINK_FILE, install.COMMIT_HOOK_TEXT)
        self.run_git("add", ".")
        self.run_git("commit", "-q", "-m", "Chore: seed")

    def environment(self, index: Path | None = None, path_prefix: Path | None = None) -> dict[str, str]:
        environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        isolation = {
            "GIT_CONFIG_GLOBAL": str(self.git_config),
            "GIT_CONFIG_NOSYSTEM": "1",
            "TMPDIR": str(self.temporary),
            CODEX_HOME_VARIABLE: str(self.codex_home),
        }

        environment.update(isolation)
        if index is not None:
            environment[PRIVATE_INDEX_VARIABLE] = str(index)
        if path_prefix is not None:
            environment["PATH"] = f"{path_prefix}{os.pathsep}{environment['PATH']}"
        return environment

    def run_git(
        self,
        *arguments: str,
        index: Path | None = None,
        check: bool = True,
        path_prefix: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *arguments],
            env=self.environment(index, path_prefix),
            cwd=self.repository,
            capture_output=True,
            text=True,
            check=check,
        )

    def write(self, path: str, text: str) -> None:
        target = self.repository / path

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def add_real_size_check(self) -> None:
        shutil.copy2(REPOSITORY_ROOT / SIZE_SCRIPT, self.repository / SIZE_SCRIPT)
        for path, size in SIZE_RULE_FILES.items():
            self.write(path, "x" * size)
        self.write("codex/settings.json", SIZE_SETTINGS)
        self.write(SIZE_RECORD, '{"claude": 2000, "claude_project": 1000, "codex_global": 1000}\n')
        (self.codex_home / "sessions").mkdir(parents=True)
        self.run_git("add", ".")
        self.run_git("commit", "-q", "-m", "Chore: add the real size check")

    def read_head(self) -> str:
        return self.run_git("rev-parse", "HEAD").stdout.strip()

    def make_runner_with_added_check(self) -> str:
        runner = (self.repository / RUNNER).read_text()

        return runner.replace(TESTS_CHECK_LINE, ADDED_CHECK_LINE + TESTS_CHECK_LINE, 1)

    def make_decoy_python(self) -> Path:
        """A python3 that fails, first on PATH, so a hook that runs python3 from PATH fails wherever it runs."""
        folder = self.root / DECOY_FOLDER
        decoy = folder / "python3"

        folder.mkdir()
        decoy.write_text(DECOY_PYTHON)
        decoy.chmod(EXECUTABLE_MODE)
        return folder

    def commit_private_index(
        self,
        path: str,
        text: str,
        path_prefix: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        blob = subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],
            input=text,
            env=self.environment(),
            cwd=self.repository,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

        self.run_git("read-tree", "HEAD", index=self.private_index)
        self.run_git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", index=self.private_index)
        return self.run_git(
            "commit",
            "-q",
            "-m",
            "Fix: change the value",
            index=self.private_index,
            check=False,
            path_prefix=path_prefix,
        )


class CheckCommitTest(unittest.TestCase):
    fixture: CheckCommitFixture

    def setUp(self) -> None:
        self.fixture = CheckCommitFixture()
        self.fixture.create()

    def tearDown(self) -> None:
        self.fixture.directory.cleanup()

    def test_checks_the_index_not_the_working_tree(self) -> None:
        self.fixture.write("value.txt", BAD_VALUE)
        result = self.fixture.commit_private_index("other.txt", "another session's line\n")

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_runner_edit_left_in_the_working_tree_does_not_decide_the_checks(self) -> None:
        self.fixture.write(RUNNER, self.fixture.make_runner_with_added_check())
        result = self.fixture.commit_private_index("other.txt", "another session's line\n")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(ADDED_CHECK_NAME, result.stderr)

    def test_committed_runner_decides_the_checks(self) -> None:
        base = self.fixture.read_head()
        result = self.fixture.commit_private_index(RUNNER, self.fixture.make_runner_with_added_check())

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(ADDED_CHECK_NAME, result.stderr)
        self.assertEqual(self.fixture.read_head(), base)

    def test_hook_leaves_no_copy_behind(self) -> None:
        passed = self.fixture.commit_private_index("other.txt", "fine\n")
        failed = self.fixture.commit_private_index("value.txt", BAD_VALUE)

        self.assertEqual(passed.returncode, 0, passed.stderr)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(list(self.fixture.temporary.iterdir()), [])

    def test_failing_content_stops_the_commit(self) -> None:
        base = self.fixture.read_head()
        result = self.fixture.commit_private_index("value.txt", BAD_VALUE)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pre-commit check failed", result.stderr)
        self.assertIn("tests", result.stderr)
        self.assertEqual(self.fixture.read_head(), base)

    def test_default_index_commit_is_checked(self) -> None:
        self.fixture.write("value.txt", BAD_VALUE)
        self.fixture.run_git("add", "value.txt")
        result = self.fixture.run_git("commit", "-q", "-m", "Fix: change the value", check=False)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tests", result.stderr)

    def test_failing_sync_check_stops_the_commit(self) -> None:
        result = self.fixture.commit_private_index("scripts/sync-shared-rules.py", FAILING_STAND_IN)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("generated rule copies", result.stderr)

    def test_failing_quick_check_skips_the_tests(self) -> None:
        self.fixture.write("value.txt", BAD_VALUE)
        self.fixture.write(SYNC_STAND_IN, FAILING_STAND_IN)
        self.fixture.run_git("add", "value.txt", SYNC_STAND_IN)
        result = self.fixture.run_git("commit", "-q", "-m", "Fix: change the value", check=False)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("generated rule copies", result.stderr)
        self.assertIn(SKIPPED_TESTS, result.stderr)
        self.assertNotIn(SAMPLE_TEST_NAME, result.stderr)

    def test_added_token_skips_the_tests(self) -> None:
        self.fixture.write("value.txt", BAD_VALUE)
        self.fixture.write("notes.txt", f"token {FAKE_GITHUB_TOKEN}\n")
        self.fixture.run_git("add", "value.txt", "notes.txt")
        result = self.fixture.run_git("commit", "-q", "-m", "Fix: change the value", check=False)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("notes.txt: GitHub token", result.stderr)
        self.assertIn(SKIPPED_TESTS, result.stderr)
        self.assertNotIn(SAMPLE_TEST_NAME, result.stderr)

    def test_failing_size_check_stops_the_commit(self) -> None:
        result = self.fixture.commit_private_index("scripts/check-rule-size.py", FAILING_STAND_IN)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("size budgets", result.stderr)

    def test_size_record_is_read_from_the_index(self) -> None:
        self.fixture.add_real_size_check()
        self.fixture.write(SIZE_GLOBAL_FILE, "x" * 1_100)
        self.fixture.write(SIZE_RECORD, '{"claude": 2100, "claude_project": 1000, "codex_global": 1000}\n')
        self.fixture.run_git("add", SIZE_GLOBAL_FILE)
        rules_only = self.fixture.run_git("commit", "-q", "-m", "Feat: grow the rules", check=False)

        self.fixture.run_git("add", SIZE_RECORD)
        with_record = self.fixture.run_git("commit", "-q", "-m", "Feat: grow the rules", check=False)

        self.assertNotEqual(rules_only.returncode, 0)
        self.assertIn("grew to 2,100 bytes", rules_only.stderr)
        self.assertEqual(with_record.returncode, 0, with_record.stderr)

    def test_added_token_stops_the_commit(self) -> None:
        base = self.fixture.read_head()
        result = self.fixture.commit_private_index("notes.txt", f"token {FAKE_GITHUB_TOKEN}\n")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("notes.txt: GitHub token", result.stderr)
        self.assertNotIn(FAKE_GITHUB_TOKEN, result.stderr)
        self.assertEqual(self.fixture.read_head(), base)

    @unittest.skipUnless(os.path.isfile(SYSTEM_PYTHON) and os.access(SYSTEM_PYTHON, os.X_OK), "no system Python here")
    def test_hook_runs_the_checks_on_the_system_python(self) -> None:
        system_version = subprocess.run(
            [SYSTEM_PYTHON, "-c", PRINT_VERSION_PROGRAM],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        test_text = VERSION_TEST.format(expected=system_version)
        result = self.fixture.commit_private_index(VERSION_TEST_PATH, test_text, self.fixture.make_decoy_python())

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_hook_without_the_system_python_says_it_runs_python3_from_path(self) -> None:
        hook = self.fixture.repository / HOOK_FILE
        missing = self.fixture.root / "missing" / "python3"

        hook.write_text(hook.read_text().replace(SYSTEM_PYTHON_LINE, f"python={missing}", 1))
        result = self.fixture.commit_private_index("other.txt", "fine\n")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"{missing} {FALLBACK_NOTE}", result.stderr)


def read_command_lines(text: str) -> list[str]:
    stripped = (line.strip() for line in text.splitlines())

    return [line for line in stripped if line and not line.startswith(HOOK_COMMENT)]


class CommitPythonTest(unittest.TestCase):
    """The commit hook and the pull-request check must run the same Python, or code one passes the other refuses."""

    def test_hook_and_pull_request_check_name_one_python(self) -> None:
        hook = read_command_lines((REPOSITORY_ROOT / HOOK_FILE).read_text())
        workflow = read_command_lines((REPOSITORY_ROOT / WORKFLOW_FILE).read_text())
        assignments = [line for line in hook if line.startswith("python=")]
        workflow_runs = [line.split()[0] for line in workflow if RUNNER in line]

        self.assertEqual(assignments[:1], [SYSTEM_PYTHON_LINE])
        self.assertEqual([line for line in hook if RUNNER in line], [HOOK_RUN_LINE])
        self.assertEqual(workflow_runs, [SYSTEM_PYTHON])


class CheckAgainstTest(unittest.TestCase):
    """The --against form the GitHub Actions job runs on a checked-out pull request."""

    fixture: CheckCommitFixture

    def setUp(self) -> None:
        self.fixture = CheckCommitFixture()
        self.fixture.create()
        self.base = self.fixture.read_head()

    def tearDown(self) -> None:
        self.fixture.directory.cleanup()

    def run_check(self, *options: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, RUNNER, "--against", self.base, *options],
            env=self.fixture.environment(),
            cwd=self.fixture.repository,
            capture_output=True,
            text=True,
            check=False,
        )

    def commit(self, path: str, text: str) -> None:
        self.fixture.write(path, text)
        self.fixture.run_git("add", path)
        self.fixture.run_git("-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "Fix: change something")

    def test_passing_tree_passes(self) -> None:
        self.commit("other.txt", "fine\n")
        result = self.run_check()

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_checks_run_on_the_checked_out_tree(self) -> None:
        self.commit("value.txt", BAD_VALUE)
        result = self.run_check()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tests", result.stderr)

    def test_parallel_tests_run_the_checked_out_tree(self) -> None:
        self.commit("other.txt", "fine\n")
        passing = self.run_check(PARALLEL_TESTS_OPTION)

        self.commit("value.txt", BAD_VALUE)
        failing = self.run_check(PARALLEL_TESTS_OPTION)

        self.assertEqual(passing.returncode, 0, passing.stderr)
        self.assertIn("Ran 1 tests (0 skipped) in 1 files", passing.stderr)
        self.assertNotEqual(failing.returncode, 0)
        self.assertIn("FAILED: test_sample.py", failing.stderr)

    def test_failing_quick_check_skips_the_tests(self) -> None:
        self.commit("value.txt", BAD_VALUE)
        self.commit(SYNC_STAND_IN, FAILING_STAND_IN)
        result = self.run_check()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("generated rule copies", result.stderr)
        self.assertIn(SKIPPED_TESTS, result.stderr)
        self.assertNotIn(SAMPLE_TEST_NAME, result.stderr)

    def test_token_added_since_the_base_fails(self) -> None:
        self.commit("notes.txt", f"token {FAKE_GITHUB_TOKEN}\n")
        result = self.run_check()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("notes.txt: GitHub token", result.stderr)

    def test_unknown_base_fails_instead_of_skipping_the_scan(self) -> None:
        self.base = "0" * 40
        result = self.run_check()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("token scan", result.stderr)


class ParallelTestsTest(unittest.TestCase):
    """The one-process-per-file run that `check-commit.py --parallel-tests` uses on GitHub's check."""

    check_commit = load_script("check-commit")

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.tests = self.root / TESTS_FOLDER
        self.tests.mkdir()

    def tearDown(self) -> None:
        self.stop_child()
        self.directory.cleanup()

    def write_test(self, name: str, text: str) -> None:
        (self.tests / name).write_text(text)

    def write_passing_files(self) -> None:
        self.write_test(PASSING_NAME, PASSING_FILE)
        self.write_test(HELPER_NAME, HELPER_TEXT)

    def run_tests(self) -> tuple[bool, str]:
        stream = io.StringIO()

        with contextlib.redirect_stderr(stream):
            passed = self.check_commit.run_parallel_tests(str(self.root))
        return passed, stream.getvalue()

    def read_child(self) -> int:
        return int((self.root / CHILD_PID_FILE).read_text())

    def stop_child(self) -> None:
        with contextlib.suppress(FileNotFoundError, ProcessLookupError, ValueError):
            os.kill(self.read_child(), signal.SIGKILL)

    def wait_for_child(self) -> None:
        deadline = time.monotonic() + PROCESS_WAIT_SECONDS

        while time.monotonic() < deadline and not (self.root / CHILD_PID_FILE).is_file():
            time.sleep(PROCESS_POLL_SECONDS)

    def is_child_gone(self) -> bool:
        deadline = time.monotonic() + PROCESS_WAIT_SECONDS

        alive = self.is_child_alive()

        while alive and time.monotonic() < deadline:
            time.sleep(PROCESS_POLL_SECONDS)
            alive = self.is_child_alive()
        return not alive

    def is_child_alive(self) -> bool:
        try:
            os.kill(self.read_child(), 0)
            return True
        except ProcessLookupError:
            return False

    def test_counts_every_file_with_its_skips_and_helpers(self) -> None:
        self.write_passing_files()
        self.write_test(SKIPPING_NAME, SKIPPING_FILE)
        passed, output = self.run_tests()

        self.assertTrue(passed, output)
        self.assertIn("Ran 4 tests (1 skipped) in 2 files, 2 at once", output)
        self.assertIn("slowest:", output)
        self.assertIn(f"{self.check_commit.FILE_TIMES_HEADING}\n", output)
        for name in (PASSING_NAME, SKIPPING_NAME):
            self.assertRegex(output, FILE_TIME_LINE.format(name=re.escape(name)))

    def test_lists_every_file_slowest_first_with_ties_by_name(self) -> None:
        make_result = self.check_commit.TestFileResult
        results = [
            make_result("test_fast.py", "test_fast.py", 1, 0, True, False, 0.4, ""),
            make_result("test_tie_b.py", "test_tie_b.py", 12, 0, True, False, 5.2, ""),
            make_result("test_tie_a.py", "test_tie_a.py", 3, 1, True, False, 5.2, ""),
            make_result("test_slow.py", "test_slow.py", 109, 0, False, False, 120.3, ""),
        ]
        passing = self.check_commit.describe_test_run(results[:3], 3, 5.6)
        failing = self.check_commit.describe_test_run(results, 3, 120.4)
        summary = "Ran 16 tests (1 skipped) in 3 files, 3 at once, 6s"
        slowest = "slowest: test_tie_a.py 5s, test_tie_b.py 5s, test_fast.py 0s"
        heading = self.check_commit.FILE_TIMES_HEADING
        listed = (
            "      5.2s     3 tests  test_tie_a.py\n"
            "      5.2s    12 tests  test_tie_b.py\n"
            "      0.4s     1 tests  test_fast.py\n"
        )
        failing_end = f"{heading}\n    120.3s   109 tests  test_slow.py\n{listed}FAILED: test_slow.py"

        self.assertEqual(passing, f"{summary}; {slowest}\n{heading}\n{listed}OK")
        self.assertTrue(failing.endswith(failing_end), failing)

    def test_a_load_tests_hook_gets_the_suite_pattern(self) -> None:
        self.write_test("test_delegating.py", DELEGATING_FILE)
        (self.tests / EXTRA_FOLDER).mkdir()
        (self.tests / EXTRA_FOLDER / "test_delegated.py").write_text(DELEGATED_FILE)
        passed, output = self.run_tests()

        self.assertTrue(passed, output)
        self.assertIn("Ran 2 tests", output)

    def test_a_folder_that_is_not_a_package_may_hold_one(self) -> None:
        self.write_passing_files()
        (self.tests / "fixtures" / "package").mkdir(parents=True)
        (self.tests / "fixtures" / "package" / PACKAGE_MARKER).write_text("")
        passed, output = self.run_tests()

        self.assertTrue(passed, output)

    def test_a_test_package_stops_the_run_before_any_file(self) -> None:
        self.write_passing_files()
        (self.tests / "more").mkdir()
        (self.tests / "more" / PACKAGE_MARKER).write_text("")
        passed, output = self.run_tests()

        self.assertFalse(passed)
        self.assertIn("stops at the packages", output)
        self.assertNotIn("Ran ", output)

    def test_a_failing_file_fails_the_run_and_shows_its_output(self) -> None:
        self.write_passing_files()
        self.write_test("test_failing.py", FAILING_FILE)
        passed, output = self.run_tests()

        self.assertFalse(passed)
        self.assertIn("[test_failing.py]", output)
        self.assertIn("failure-marker", output)
        self.assertIn("FAILED: test_failing.py", output)

    def test_a_file_that_cannot_load_fails_the_run(self) -> None:
        self.write_test("test_broken.py", BROKEN_IMPORT_FILE)
        passed, output = self.run_tests()

        self.assertFalse(passed)
        self.assertIn("FAILED: test_broken.py", output)

    def test_a_file_that_ends_without_its_record_fails(self) -> None:
        self.write_test("test_early_exit.py", EARLY_EXIT_FILE)
        passed, output = self.run_tests()

        self.assertFalse(passed)
        self.assertIn("FAILED: test_early_exit.py", output)

    def test_no_test_fails_the_run(self) -> None:
        self.write_test(HELPER_NAME, HELPER_TEXT)
        passed, output = self.run_tests()

        self.assertFalse(passed)
        self.assertIn("FAILED: no test ran", output)

    def test_a_file_past_its_limit_is_stopped_with_the_programs_it_started(self) -> None:
        self.write_test(STUCK_NAME, STUCK_FILE)
        started = time.monotonic()

        with mock.patch.object(self.check_commit, "TEST_FILE_TIMEOUT_SECONDS", SHORT_TEST_LIMIT_SECONDS):
            passed, output = self.run_tests()
        self.assertFalse(passed)
        self.assertLess(time.monotonic() - started, QUICK_RUN_SECONDS)
        self.assertIn(f"{STUCK_NAME} ran past", output)
        self.assertTrue(self.is_child_gone())

    def test_a_stopped_run_stops_its_files_and_the_programs_they_started(self) -> None:
        self.write_test(STUCK_NAME, STUCK_FILE)

        with tempfile.TemporaryDirectory() as records:
            processes = self.check_commit.TestFileProcesses(str(self.root), Path(records))
            results = []
            part = self.check_commit.TestPart(self.tests / STUCK_NAME, 1, 2)
            runner = threading.Thread(target=lambda: results.append(processes.run(part)))

            runner.start()
            self.wait_for_child()
            stopped = processes.stop()
            runner.join(QUICK_RUN_SECONDS)
            late = processes.run(part)
        self.assertEqual(stopped, [f"{STUCK_NAME} (2/2)"])
        self.assertFalse(results[0].passed)
        self.assertTrue(self.is_child_gone())
        self.assertFalse(late.passed)
        self.assertEqual(late.tests, 0)

    def test_a_large_file_runs_each_test_once_in_parts_with_its_class_set_up(self) -> None:
        self.write_test(PARTED_NAME, PARTED_FILE)

        with mock.patch.object(self.check_commit, PART_SIZE_SETTING, SMALL_PART):
            passed, output = self.run_tests()
        lines = (self.root / PARTED_LOG).read_text().splitlines()
        tests = [line for line in lines if line.startswith(PARTED_NAME.removesuffix(".py"))]
        set_ups = lines.count(SET_UP_LINE)

        self.assertTrue(passed, output)
        self.assertIn(f"Ran {PARTED_TESTS} tests (0 skipped) in 1 files as {PARTED_PARTS} parts", output)
        self.assertEqual(len(tests), PARTED_TESTS)
        self.assertEqual(len(set(tests)), PARTED_TESTS)
        for number in range(1, PARTED_PARTS + 1):
            self.assertIn(f"  {PARTED_NAME} ({number}/{PARTED_PARTS})\n", output)
        self.assertEqual(set_ups, PARTED_SET_UPS)

    def test_a_failure_in_a_part_is_named_by_its_part(self) -> None:
        self.write_test(PART_FAILING_NAME, PART_FAILING_FILE)

        with mock.patch.object(self.check_commit, PART_SIZE_SETTING, FAILING_PART_SIZE):
            passed, output = self.run_tests()
        self.assertFalse(passed)
        self.assertIn(f"[{PART_FAILING_NAME} (2/2)]", output)
        self.assertIn("failure-marker", output)
        self.assertIn(f"FAILED: {PART_FAILING_NAME} (2/2)", output)
        self.assertNotIn(f"FAILED: {PART_FAILING_NAME} (1/2)", output)

    def test_a_large_file_that_cannot_load_fails_the_run(self) -> None:
        self.write_test(PARTED_BROKEN_NAME, PARTED_BROKEN_FILE)

        with mock.patch.object(self.check_commit, PART_SIZE_SETTING, FAILING_PART_SIZE):
            passed, output = self.run_tests()
        self.assertFalse(passed)
        self.assertIn(MISSING_MODULE, output)
        self.assertIn(f"FAILED: {PARTED_BROKEN_NAME} (", output)

    def test_parts_follow_the_test_methods_and_a_file_unittest_may_run_its_own_way_runs_whole(self) -> None:
        many = make_many_tests_file(self.check_commit.TESTS_PER_PART * 2 + 1, "helper_")
        cases = {
            "test_many.py": (many, 3),
            "test_many_hooked.py": (many + DELEGATING_FILE.split("\n\n\n")[-1], 1),
            "test_many_imported_hook.py": (many + "from helper_value import VALUE as load_tests\n", 1),
            "test_many_assigned_hook.py": (many + "load_tests = None\n", 1),
            "test_unparsable.py": (UNPARSABLE_FILE, 1),
            PASSING_NAME: (PASSING_FILE, 1),
        }

        for name, (text, count) in cases.items():
            with self.subTest(name=name):
                self.write_test(name, text)
                self.assertEqual(self.check_commit.count_test_parts(self.tests / name), count)

    def test_the_largest_share_of_a_file_starts_first(self) -> None:
        many = make_many_tests_file(self.check_commit.TESTS_PER_PART * 2 + 1, "")
        self.write_test("test_many.py", many)
        self.write_test(PASSING_NAME, PASSING_FILE + "#" * (len(many) // 2) + "\n")
        names = [part.name for part in self.check_commit.list_test_parts(self.tests)]

        self.assertEqual(names, [PASSING_NAME, "test_many.py (1/3)", "test_many.py (2/3)", "test_many.py (3/3)"])

    def test_a_program_a_test_leaves_running_does_not_hold_the_run(self) -> None:
        self.write_test("test_left_running.py", LEFT_RUNNING_FILE)
        started = time.monotonic()
        passed, output = self.run_tests()

        self.assertTrue(passed, output)
        self.assertLess(time.monotonic() - started, QUICK_RUN_SECONDS)


if __name__ == "__main__":
    unittest.main()
