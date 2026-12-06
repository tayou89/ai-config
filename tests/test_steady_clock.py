"""The steady clock fixtures give the test process and the processes it starts, so a clock set back mid-test
reorders nothing."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from steady_clock import COMMIT_DATE_VARIABLE, OFFSET_VARIABLE, SteadyClock, set_commit_date

BEHIND_NANOSECONDS = 1000 * 1_000_000_000
BEHIND_SECONDS = 1000.0
TOLERANCE_SECONDS = 10.0
GAP_SECONDS = 0.5
SET_DATE = 1_500_000_000
PYTHON_PATH_VARIABLE = "PYTHONPATH"
SITE_NAME = "sitecustomize"
MODULE_FORM = "module"
PACKAGE_FORM = "package"
CHILD_WAYS = ("inherited", "passed", "dropped")
KEPT_WAYS = ("inherited", "passed")
PRINT_TIME = "import time; print(time.time())"
COMMIT_FROM_CHILD = f"""import os, subprocess, sys
way = sys.argv[1]
environment = None if way == "inherited" else dict(os.environ)
if way == "dropped":
    del environment[{COMMIT_DATE_VARIABLE!r}]
subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", way], env=environment, check=True)
"""
GIT_CONFIG_TEXT = "[user]\n\tname = Clock Test\n\temail = clock@example.com\n"
HIDDEN_SITE_TEXT = "import os, sys\nos.environ['HIDDEN_SITE_RAN'] = sys.modules['sitecustomize'].__file__\n"
PRINT_HIDDEN_SITE = (
    "import os, sys; print(os.environ.get('HIDDEN_SITE_RAN', ''), sys.modules['sitecustomize'].__file__)"
)


def copy_environment_without_clock() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name != OFFSET_VARIABLE}


class SteadyClockTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()

        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.clock = SteadyClock(SteadyClock().offset_ns - BEHIND_NANOSECONDS)

    def make_environment(self, clock: SteadyClock) -> dict[str, str]:
        environment = copy_environment_without_clock()

        clock.update_environment(environment)
        return environment

    def make_repository(self, clock: SteadyClock) -> dict[str, str]:
        """A repository in the test folder, and an environment that commits there under the given clock."""
        environment = self.make_environment(clock)
        git_config = self.root / "gitconfig"

        environment.update({"GIT_CONFIG_GLOBAL": str(git_config), "GIT_CONFIG_NOSYSTEM": "1"})
        git_config.write_text(GIT_CONFIG_TEXT)
        subprocess.run(["git", "init", "-q"], cwd=self.root, env=environment, check=True)
        return environment

    def run_python(self, code: str, environment: dict[str, str], *arguments: str) -> str:
        result = subprocess.run(
            [sys.executable, "-c", code, *arguments],
            env=environment,
            cwd=self.root,
            capture_output=True,
            text=True,
            check=True,
        )

        return result.stdout.strip()

    def commit_from_child(self, environment: dict[str, str], way: str) -> int:
        """The committer time of a commit a started process makes, handing on its environment the given way."""
        self.run_python(COMMIT_FROM_CHILD, environment, way)
        result = subprocess.run(
            ["git", "log", "-1", "--format=%ct"], cwd=self.root, capture_output=True, text=True, check=True
        )

        return int(result.stdout)

    def write_hidden_site(self, form: str) -> Path:
        folder = self.root / form
        path = folder / f"{SITE_NAME}.py" if form == MODULE_FORM else folder / SITE_NAME / "__init__.py"

        path.parent.mkdir(parents=True)
        path.write_text(HIDDEN_SITE_TEXT)
        return path

    def test_a_started_process_reads_the_fixture_clock(self) -> None:
        child_time = float(self.run_python(PRINT_TIME, self.make_environment(self.clock)))

        self.assertLess(abs(child_time - self.clock.read_time()), TOLERANCE_SECONDS)
        self.assertGreater(time.time() - child_time, BEHIND_SECONDS - TOLERANCE_SECONDS)

    def test_processes_started_apart_read_times_apart(self) -> None:
        environment = self.make_environment(self.clock)
        first = float(self.run_python(PRINT_TIME, environment))

        time.sleep(GAP_SECONDS)
        second = float(self.run_python(PRINT_TIME, environment))

        self.assertGreaterEqual(second - first, GAP_SECONDS)

    def test_a_process_started_without_the_clock_keeps_the_computer_clock(self) -> None:
        child_time = float(self.run_python(PRINT_TIME, copy_environment_without_clock()))

        self.assertLess(abs(child_time - time.time()), TOLERANCE_SECONDS)

    def test_the_test_process_reads_the_clock_until_it_stops(self) -> None:
        self.addCleanup(self.clock.stop)
        self.clock.start()
        during = time.time()

        self.clock.stop()
        self.assertLess(abs(during - self.clock.read_time()), TOLERANCE_SECONDS)
        self.assertGreater(time.time() - during, BEHIND_SECONDS - TOLERANCE_SECONDS)

    def test_commits_a_started_process_makes_carry_its_clock_date(self) -> None:
        environment = self.make_repository(SteadyClock(self.clock.offset_ns - BEHIND_NANOSECONDS))

        environment[OFFSET_VARIABLE] = str(self.clock.offset_ns)
        for way in CHILD_WAYS:
            with self.subTest(way):
                committed = self.commit_from_child(environment, way)

                self.assertLess(abs(committed - self.clock.read_time()), TOLERANCE_SECONDS)

    def test_a_commit_date_the_test_sets_is_kept(self) -> None:
        environment = self.make_repository(SteadyClock(self.clock.offset_ns - BEHIND_NANOSECONDS))
        dates = (f"{SET_DATE} +0000", environment[COMMIT_DATE_VARIABLE])

        environment[OFFSET_VARIABLE] = str(self.clock.offset_ns)
        for date in dates:
            set_commit_date(environment, date)
            for way in KEPT_WAYS:
                with self.subTest(date=date, way=way):
                    committed = self.commit_from_child(environment, way)

                    self.assertEqual(committed, int(date.split()[0]))

    def test_a_sitecustomize_the_clock_hides_still_runs_as_sitecustomize(self) -> None:
        for form in (MODULE_FORM, PACKAGE_FORM):
            with self.subTest(form):
                hidden = self.write_hidden_site(form)
                environment = self.make_environment(self.clock)

                environment[PYTHON_PATH_VARIABLE] += os.pathsep + str(self.root / form)
                self.assertEqual(self.run_python(PRINT_HIDDEN_SITE, environment).split(), [str(hidden)] * 2)


if __name__ == "__main__":
    unittest.main()
