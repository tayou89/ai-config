#!/usr/bin/env python3
"""check-commit.py — pre-commit check for this repository.

Git runs it through .githooks/pre-commit, which the link install.py
writes in .git/hooks/pre-commit calls, for Claude's commit wrapper and
for plain git commit alike. Commits need no user approval (user decision,
2026-11-09), so these checks stand where that review was.

Several sessions share one checkout, so the working tree can hold other
sessions' unfinished edits. The hook runs this script from a copy of the
index being committed (the private one when GIT_INDEX_FILE is set), so
the list of checks and the token scan are the committed ones too. The
script copies the index out again and runs the checks on that copy, with
every GIT_ variable removed so the tests' own repositories never touch
the index being committed; the second copy takes a fraction of a second
and keeps a run by hand, or an older copy of this script that a commit
still holds, checking the index as well.

The checks run in the listed order after the token scan. Once the scan or
a check has failed, the test run, which takes minutes, is skipped and
named as not run, since the commit is refused anyway; a commit that passes
runs every check as before (user decision, 2026-11-30).

With --against <commit>, as the GitHub Actions `checks` job runs it on
every pull request and push, it runs the same checks on the checked-out
tree instead and scans the lines added since that commit for tokens. A
merge made on GitHub skips the local hook, so this job is the check that
the pull-request workflow requires before a merge (user decision,
2026-11-13).

With --parallel-tests, as only that job passes it, the tests run one file
per process, up to four files at once, since the job's one-process run
neared its 30-minute limit on GitHub's three-core Mac runners; the commit
hook keeps the one-process run (user decision, 2026-12-17: parallel tests
only on GitHub's check). A file with more than TESTS_PER_PART tests runs
as several parts, each a process taking an equal run of its tests in the
order unittest loads them, since the guard test files grow with each guard
change and came within three minutes of the limit as one process
(2026-12-28: 442 seconds). Each file or part runs in a process group of its
own under a 10-minute limit, so a stuck one is named and stopped with the
programs its tests started instead of using up the job. The files are the
ones `unittest discover -s tests` loads, read directly from tests/, so a
test package there stops the run rather than being left out.

Exit codes:
    0  every check passed
    1  a check failed or the index could not be copied (git stops the commit)
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from unittest.loader import VALID_MODULE_NAME

from secret_files import STAGED_DIFF_ARGUMENTS, find_added_secret_tokens

TESTS_CHECK = "tests"
TESTS_FOLDER = "tests"
CHECKS = (
    ("generated rule copies match shared-rules/", ["scripts/sync-shared-rules.py", "--check"]),
    ("references in the rule files resolve", ["scripts/check-references.py"]),
    ("always-loaded rules within their size budgets", ["scripts/check-rule-size.py"]),
    ("adapted Codex skills name their current Claude sources", ["scripts/check-codex-skills.py"]),
    ("no new comparisons of times other programs wrote", ["scripts/check-time-comparisons.py"]),
    (TESTS_CHECK, ["-m", "unittest", "discover", "-s", TESTS_FOLDER, "-q"]),
)
SLOW_CHECKS = frozenset({TESTS_CHECK})
GIT_VARIABLE_PREFIX = "GIT_"
CACHED_OPTION = "--cached"
COPY_FAILURE = "could not copy the index being committed"
DIFF_FAILURE = "could not read the changes for the token scan"
SECRET_FAILURE = "live-looking secret on an added line: {finding}"
SKIPPED_FAILURE = "{name}: not run, since a check above failed; fix it and commit again"
EXIT_PASSED = 0
EXIT_FAILED = 1
TEST_FILE_PATTERN = "test*.py"
PACKAGE_MARKER = "__init__.py"
MAXIMUM_TEST_WORKERS = 4
# Parts of 40 took at most 232 s on this Mac's slow cores with Python 3.9 (2026-12-29), about as slow as GitHub's
# runner; the file with the slowest tests, 10.4 s each, would take about 420 s at 40
TESTS_PER_PART = 40
TEST_METHOD_PREFIX = "test"
LOAD_TESTS_HOOK = "load_tests"
TEST_FILE_TIMEOUT_SECONDS = 600.0
WAIT_POLL_SECONDS = 0.05
SECONDS_PER_MINUTE = 60.0
SLOWEST_FILES_SHOWN = 5
FILE_TIMES_HEADING = "Time per file or part, slowest first:"
PART_NAME = "{name} ({number}/{count})"
OUTPUT_SUFFIX = ".out"
RECORD_SUFFIX = ".json"
ENCODING = "utf-8"
NO_COUNTS = (0, 0)
TEST_FILE_PROGRAM = """
import json
import os
import sys
import unittest

top, name, suite_pattern, record, part, parts = sys.argv[1:]
partial = record + ".part"
sys.path[0] = os.getcwd()


class OneFileLoader(unittest.TestLoader):
    def loadTestsFromModule(self, module, *args, pattern=None, **keywords):
        passed = suite_pattern if pattern == name else pattern
        return super().loadTestsFromModule(module, *args, pattern=passed, **keywords)


def flatten(tests):
    for test in tests:
        if isinstance(test, unittest.TestSuite):
            yield from flatten(test)
        else:
            yield test


suite = OneFileLoader().discover(top, pattern=name, top_level_dir=top)
index, count = int(part), int(parts)

if count > 1:
    tests = list(flatten(suite))
    suite = unittest.TestSuite(tests[len(tests) * index // count : len(tests) * (index + 1) // count])
result = unittest.TextTestRunner(verbosity=0, warnings=None if sys.warnoptions else "default").run(suite)
with open(partial, "w", encoding="utf-8") as stream:
    json.dump([result.testsRun, len(result.skipped)], stream)
os.replace(partial, record)
sys.exit(0 if result.wasSuccessful() else 1)
"""
LAYOUT_FAILURE = "the parallel test run reads only test files directly in tests/, so it stops at the packages {paths}"
NO_TESTS_FAILURE = "no test ran"
TIMED_OUT_NOTE = "{name} ran past {minutes:.0f} minutes and was stopped"
STOPPED_NOTE = "the test run was stopped; these files or parts were running and were stopped too: {files}"


@dataclass(frozen=True)
class CheckOptions:
    against: str | None
    parallel_tests: bool


@dataclass(frozen=True)
class TestPart:
    """A test file, or one of the equal runs of its tests that a large file is run in."""

    path: Path
    index: int
    count: int

    @property
    def name(self) -> str:
        if self.count == 1:
            return self.path.name
        else:
            return PART_NAME.format(name=self.path.name, number=self.index + 1, count=self.count)

    @property
    def record_name(self) -> str:
        return f"{self.path.name}.{self.index}"


@dataclass(frozen=True)
class TestFileResult:
    """What one test file, or one part of it, ran."""

    file_name: str
    name: str
    tests: int
    skipped: int
    passed: bool
    timed_out: bool
    seconds: float
    output: str


class TestFileProcesses:
    """Runs one test file, or one part of a file, per process, each in a process group of its own, so that a file past
    its limit or a stopped run also stops the programs its tests started. A file's output goes to a file rather than a
    pipe, so a program a test leaves running cannot hold the run open; such a program outlives a file that ends by
    itself, since its group id may already belong to another process once the file is reaped. A process is reaped under
    the same lock that stop() holds, so stop() never signals a group whose leader is gone and whose id the system may
    have given to another process."""

    def __init__(self, directory: str, records: Path) -> None:
        self._directory = directory
        self._records = records
        self._environment = make_clean_environment()
        self._lock = threading.Lock()
        self._running: dict[int, str] = {}
        self._stopped = False

    def run(self, part: TestPart) -> TestFileResult:
        started = time.monotonic()
        output = self._records / f"{part.record_name}{OUTPUT_SUFFIX}"
        record = self._records / f"{part.record_name}{RECORD_SUFFIX}"
        process = self._start(part, output, record)
        code, timed_out = (None, False) if process is None else self._wait(process)

        return read_test_file_result(part, output, record, code, timed_out, time.monotonic() - started)

    def stop(self) -> list[str]:
        """Stops the running files or parts with the programs they started, keeps further ones from starting, and
        returns the names of those it stopped."""
        with self._lock:
            self._stopped = True
            for group in self._running:
                stop_process_group(group)
            return sorted(self._running.values())

    def _start(self, part: TestPart, output: Path, record: Path) -> subprocess.Popen[bytes] | None:
        arguments = [
            sys.executable,
            "-c",
            TEST_FILE_PROGRAM,
            str(part.path.parent),
            part.path.name,
            TEST_FILE_PATTERN,
            str(record),
            str(part.index),
            str(part.count),
        ]

        with self._lock:
            if self._stopped:
                return None
            else:
                with output.open("wb") as stream:
                    process = subprocess.Popen(
                        arguments,
                        cwd=self._directory,
                        env=self._environment,
                        stdin=subprocess.DEVNULL,
                        stdout=stream,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
                self._running[process.pid] = part.name
                return process

    def _wait(self, process: subprocess.Popen[bytes]) -> tuple[int | None, bool]:
        """The file's exit code, or None once it ran past its limit and was stopped, and whether it did."""
        deadline = time.monotonic() + TEST_FILE_TIMEOUT_SECONDS
        outcome = self._poll(process, deadline)

        while outcome is None:
            time.sleep(WAIT_POLL_SECONDS)
            outcome = self._poll(process, deadline)
        return outcome

    def _poll(self, process: subprocess.Popen[bytes], deadline: float) -> tuple[int | None, bool] | None:
        """The outcome once the file ended or ran past its limit, or None while it still runs."""
        with self._lock:
            code = process.poll()

            if code is not None:
                del self._running[process.pid]
                return code, False
            elif time.monotonic() >= deadline:
                stop_process_group(process.pid)
                process.wait()
                del self._running[process.pid]
                return None, True
            else:
                return None


def main(arguments: Sequence[str]) -> int:
    options = parse_options(arguments)

    if options.against:
        diff_arguments = make_range_diff_arguments(options.against)
        failures = run_checks(os.getcwd(), find_secret_failures(diff_arguments), options.parallel_tests)
    else:
        failures = run_checks_on_index(find_secret_failures(list(STAGED_DIFF_ARGUMENTS)), options.parallel_tests)
    if failures:
        print("pre-commit check failed:\n" + "\n".join(f"  - {failure}" for failure in failures), file=sys.stderr)
        return EXIT_FAILED
    else:
        return EXIT_PASSED


def parse_options(arguments: Sequence[str]) -> CheckOptions:
    parser = argparse.ArgumentParser(description="Run this repository's commit checks.")

    parser.add_argument("--against", help="check the working tree and the lines added since this commit")
    parser.add_argument("--parallel-tests", action="store_true", help="run the test files in several processes")
    options = parser.parse_args(arguments)

    return CheckOptions(against=options.against, parallel_tests=options.parallel_tests)


def make_range_diff_arguments(against: str) -> list[str]:
    return [argument for argument in STAGED_DIFF_ARGUMENTS if argument != CACHED_OPTION] + [f"{against}...HEAD"]


def find_secret_failures(diff_arguments: list[str]) -> list[str]:
    diff = subprocess.run(["git", *diff_arguments], capture_output=True, text=True, check=False)

    if diff.returncode == 0:
        return [SECRET_FAILURE.format(finding=finding) for finding in find_added_secret_tokens(diff.stdout)]
    else:
        return [DIFF_FAILURE]


def run_checks_on_index(earlier_failures: list[str], parallel_tests: bool) -> list[str]:
    with tempfile.TemporaryDirectory() as directory:
        if copy_index(directory):
            return run_checks(directory, earlier_failures, parallel_tests)
        else:
            return [*earlier_failures, COPY_FAILURE]


def run_checks(directory: str, earlier_failures: list[str], parallel_tests: bool) -> list[str]:
    failures = list(earlier_failures)

    for name, arguments in CHECKS:
        if failures and name in SLOW_CHECKS:
            failures.append(SKIPPED_FAILURE.format(name=name))
        elif not run_named_check(name, arguments, directory, parallel_tests):
            failures.append(name)
    return failures


def run_named_check(name: str, arguments: list[str], directory: str, parallel_tests: bool) -> bool:
    if parallel_tests and name == TESTS_CHECK:
        return run_parallel_tests(directory)
    else:
        return run_check(arguments, directory)


def copy_index(directory: str) -> bool:
    result = subprocess.run(["git", "checkout-index", "--all", f"--prefix={directory}{os.sep}"], check=False)

    return result.returncode == 0


def run_check(arguments: list[str], directory: str) -> bool:
    result = subprocess.run([sys.executable, *arguments], cwd=directory, env=make_clean_environment(), check=False)

    return result.returncode == 0


def make_clean_environment() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if not name.startswith(GIT_VARIABLE_PREFIX)}


def run_parallel_tests(directory: str) -> bool:
    folder = Path(directory, TESTS_FOLDER)
    packages = list_test_packages(folder)

    if packages:
        print(LAYOUT_FAILURE.format(paths=", ".join(packages)), file=sys.stderr)
        return False
    else:
        return run_test_parts(directory, list_test_parts(folder))


def list_test_packages(folder: Path) -> list[str]:
    """The folders that make `unittest discover -s tests` load a package, which the one-file runs would leave out:
    tests/ itself or a folder directly in it holding __init__.py, links followed as discover follows them."""
    folders = [folder, *(entry for entry in folder.iterdir() if entry.is_dir())]

    return sorted(str(candidate) for candidate in folders if (candidate / PACKAGE_MARKER).is_file())


def list_test_parts(folder: Path) -> list[TestPart]:
    """Each test file's parts, those with the largest share of a file first, so that a large file of quick tests run
    as many parts does not start before a heavier part."""
    parts = [
        TestPart(path, index, count)
        for path in list_test_files(folder)
        for count in [count_test_parts(path)]
        for index in range(count)
    ]

    return sorted(parts, key=lambda part: -part.path.stat().st_size / part.count)


def count_test_parts(path: Path) -> int:
    """How many parts of about TESTS_PER_PART tests a file runs in, counting the test methods its classes define
    without importing it; the process of each part splits the tests it loads by this count, so a count that differs
    from what unittest loads changes only the parts' sizes, and every test still runs once. A file that cannot be
    read as Python runs whole and shows its error, and so does one with a `load_tests` hook, whose suite may run its
    tests its own way."""
    try:
        tree = ast.parse(path.read_text(encoding=ENCODING))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return 1
    else:
        return 1 if has_load_tests_hook(tree) else max(1, -(-count_test_methods(tree) // TESTS_PER_PART))


def has_load_tests_hook(tree: ast.Module) -> bool:
    """Whether the module binds `load_tests` at its top, by a definition, an assignment, or an import."""
    defined = [node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    assigned = [
        target.id
        for node in tree.body
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name)
    ]
    imported = [
        alias.asname or alias.name
        for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    ]

    return LOAD_TESTS_HOOK in [*defined, *assigned, *imported]


def count_test_methods(tree: ast.Module) -> int:
    return sum(
        isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and statement.name.startswith(TEST_METHOD_PREFIX)
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef)
        for statement in node.body
    )


def list_test_files(folder: Path) -> list[Path]:
    """The files `unittest discover` loads from a folder without packages, largest first so that the longest file
    is unlikely to start last."""
    files = [path for path in folder.glob(TEST_FILE_PATTERN) if path.is_file() and VALID_MODULE_NAME.match(path.name)]

    return sorted(files, key=lambda path: (-path.stat().st_size, path.name))


def run_test_parts(directory: str, parts: list[TestPart]) -> bool:
    """A stop from GitHub (SIGTERM after SIGINT) counts as an interrupt, so the parts it leaves running are stopped."""
    workers = max(1, min(MAXIMUM_TEST_WORKERS, os.cpu_count() or 1, len(parts)))
    started = time.monotonic()
    earlier_handler = signal.signal(signal.SIGTERM, signal.default_int_handler)

    try:
        results = run_test_parts_at_once(directory, parts, workers)
    finally:
        signal.signal(signal.SIGTERM, earlier_handler)
    print(describe_test_run(results, workers, time.monotonic() - started), file=sys.stderr)
    return is_test_run_passed(results)


def run_test_parts_at_once(directory: str, parts: list[TestPart], workers: int) -> list[TestFileResult]:
    """Prints each failing file or part as it ends; on an interrupt or any error, stops the running ones, names them,
    and starts no more."""
    with tempfile.TemporaryDirectory() as records, ThreadPoolExecutor(max_workers=workers) as executor:
        processes = TestFileProcesses(directory, Path(records))
        results = []

        try:
            futures = [executor.submit(processes.run, part) for part in parts]

            for future in as_completed(futures):
                result = future.result()

                if not result.passed:
                    print(result.output, file=sys.stderr, flush=True)
                results.append(result)
        except BaseException:
            print(STOPPED_NOTE.format(files=", ".join(processes.stop())), file=sys.stderr, flush=True)
            executor.shutdown(wait=False, cancel_futures=True)
            raise
        return results


def read_test_file_result(
    part: TestPart,
    output: Path,
    record: Path,
    code: int | None,
    timed_out: bool,
    seconds: float,
) -> TestFileResult:
    text = output.read_text(encoding=ENCODING, errors="replace") if output.is_file() else ""
    counts = read_counts(record)
    tests, skipped = counts or NO_COUNTS

    return TestFileResult(
        file_name=part.path.name,
        name=part.name,
        tests=tests,
        skipped=skipped,
        passed=code == EXIT_PASSED and counts is not None,
        timed_out=timed_out,
        seconds=seconds,
        output=f"[{part.name}]\n{text}",
    )


def read_counts(record: Path) -> tuple[int, int] | None:
    """The tests a file ran and skipped as its process recorded them, or None when it recorded nothing whole."""
    try:
        tests, skipped = json.loads(record.read_text(encoding=ENCODING))

        return int(tests), int(skipped)
    except (OSError, ValueError, TypeError):
        return None


def describe_test_run(results: list[TestFileResult], workers: int, seconds: float) -> str:
    tests = sum(result.tests for result in results)
    skipped = sum(result.skipped for result in results)
    by_time = sorted(results, key=lambda result: (-result.seconds, result.name))
    slowest_text = ", ".join(f"{result.name} {result.seconds:.0f}s" for result in by_time[:SLOWEST_FILES_SHOWN])
    file_times = "\n".join([FILE_TIMES_HEADING, *map(describe_file_time, by_time)])
    failed = sorted(describe_failed_file(result) for result in results if not result.passed)
    files = len({result.file_name for result in results})
    parts = "" if len(results) == files else f" as {len(results)} parts"
    summary = f"Ran {tests} tests ({skipped} skipped) in {files} files{parts}, {workers} at once, {seconds:.0f}s"

    if failed:
        return f"{summary}; slowest: {slowest_text}\n{file_times}\nFAILED: {', '.join(failed)}"
    elif tests == 0:
        return f"{summary}\nFAILED: {NO_TESTS_FAILURE}"
    else:
        return f"{summary}; slowest: {slowest_text}\n{file_times}\nOK"


def describe_file_time(result: TestFileResult) -> str:
    """Every file's time, so the file whose time grows shows in the next check's log."""
    return f"  {result.seconds:7.1f}s {result.tests:5d} tests  {result.name}"


def describe_failed_file(result: TestFileResult) -> str:
    if result.timed_out:
        return TIMED_OUT_NOTE.format(name=result.name, minutes=TEST_FILE_TIMEOUT_SECONDS / SECONDS_PER_MINUTE)
    else:
        return result.name


def is_test_run_passed(results: list[TestFileResult]) -> bool:
    return all(result.passed for result in results) and sum(result.tests for result in results) > 0


def stop_process_group(group: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(group, signal.SIGKILL)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
