"""Tests for scheduled-jobs.py: which period a start runs, the Orca tab it opens and closes, and how a run that could
not start or was cut off is reported once."""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Generator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import REPOSITORY_ROOT, load_script

# The module scheduled-jobs.py imported, so a patch on it is the one that script sees.
scheduled_jobs = load_script("scheduled-jobs")
launch_agents = scheduled_jobs.launch_agents

COPIED_SCRIPTS = (
    "scheduled-jobs.py",
    "launch_agents.py",
    "atomic_write.py",
    "bulletin_lines.py",
    "integration_lock.py",
)
FAKE_RUNNER = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path

record = {{"script": Path(sys.argv[0]).name, "arguments": sys.argv[1:]}}
with (Path(os.environ["FAKE_ROOT"]) / "runs.jsonl").open("a") as handle:
    handle.write(json.dumps(record) + "\\n")
sys.exit(int(os.environ.get("FAKE_RUNNER_EXIT", "0")))
"""
FAKE_ORCA = f"""#!{sys.executable}
import json, os, subprocess, sys
from pathlib import Path

root = Path(os.environ["FAKE_ROOT"])
with (root / "orca.jsonl").open("a") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\\n")
if (root / "orca-fails").exists():
    sys.exit(1)
elif sys.argv[1:3] == ["terminal", "create"]:
    command = sys.argv[sys.argv.index("--command") + 1]
    subprocess.run(command, shell=True, env={{**os.environ, "ORCA_TERMINAL_HANDLE": "term_test"}}, check=False)
    if (root / "orca-answer-lost").exists():
        sys.exit(1)
    print("{{}}")
"""
FAKE_CAFFEINATE = f"""#!{sys.executable}
import os, sys

os.execv(sys.argv[2], sys.argv[2:])
"""
FAKE_LAUNCHCTL = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path

with (Path(sys.argv[0]).parent / "launchctl.jsonl").open("a") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit(113 if sys.argv[1] == "print" else 0)
"""


class FindDueTimeTest(unittest.TestCase):
    def test_daily_time_is_today_once_passed_and_yesterday_before(self) -> None:
        daily = launch_agents.CalendarTime(hour=12, minute=0)

        self.assertEqual(
            scheduled_jobs._find_due_time(daily, datetime(2026, 12, 17, 12, 0)), datetime(2026, 12, 17, 12)
        )
        self.assertEqual(
            scheduled_jobs._find_due_time(daily, datetime(2026, 12, 17, 11, 59)), datetime(2026, 12, 16, 12)
        )

    def test_weekly_time_is_the_last_monday_nine_oclock(self) -> None:
        monday = launch_agents.CalendarTime(hour=9, minute=0, weekday=1)
        cases = {
            datetime(2026, 12, 21, 9, 0): datetime(2026, 12, 21, 9),
            datetime(2026, 12, 21, 8, 59): datetime(2026, 12, 14, 9),
            datetime(2026, 12, 20, 23, 0): datetime(2026, 12, 14, 9),
            datetime(2026, 12, 22, 0, 1): datetime(2026, 12, 21, 9),
        }

        for now, due in cases.items():
            with self.subTest(now=now):
                self.assertEqual(scheduled_jobs._find_due_time(monday, now), due)

    def test_sunday_counts_as_weekday_zero(self) -> None:
        sunday = launch_agents.CalendarTime(hour=9, minute=0, weekday=0)

        self.assertEqual(scheduled_jobs._find_due_time(sunday, datetime(2026, 12, 21, 9)), datetime(2026, 12, 20, 9))


class CutRecordTest(unittest.TestCase):
    def test_a_running_record_whose_lock_is_free_is_cut(self) -> None:
        self.assertTrue(scheduled_jobs._is_cut({"state": "running"}))

    def test_an_opening_record_waits_for_its_tab_a_while(self) -> None:
        recent = datetime.now().strftime("%Y-%m-%d %H:%M")
        old = (datetime.now() - timedelta(minutes=11)).strftime("%Y-%m-%d %H:%M")

        self.assertFalse(scheduled_jobs._is_cut({"state": "opening", "opened_at": recent}))
        self.assertTrue(scheduled_jobs._is_cut({"state": "opening", "opened_at": old}))
        self.assertTrue(scheduled_jobs._is_cut({"state": "opening"}))


class StartTest(unittest.TestCase):
    """The whole start, through a stand-in orca that runs the tab's command at once, as Orca runs it in a new tab."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self._root = Path(directory.name)
        self._home = self._root / "home"
        self._scripts = self._root / "scripts"
        self._state = self._root / "state"
        self._bulletin = self._root / "bulletin.md"
        self._orca = self._write_command("orca", FAKE_ORCA)

        self.addCleanup(directory.cleanup)
        self._home.mkdir()
        self._scripts.mkdir()
        for name in COPIED_SCRIPTS:
            shutil.copy2(REPOSITORY_ROOT / "scripts" / name, self._scripts / name)
        for name in ("vault-weekly.py", "notes-snapshot.py"):
            self._write_command(f"scripts/{name}", FAKE_RUNNER)
        self._environment = {
            **os.environ,
            "HOME": str(self._home),
            "FAKE_ROOT": str(self._root),
            "AI_CONFIG_JOBS_STATE": str(self._state),
            "AI_CONFIG_JOBS_LOGS": str(self._root / "logs"),
            "AI_CONFIG_JOBS_SCRIPTS": str(self._scripts),
            "AI_CONFIG_JOBS_BULLETIN": str(self._bulletin),
            "AI_CONFIG_JOBS_CAFFEINATE": str(self._write_command("caffeinate", FAKE_CAFFEINATE)),
            "AI_CONFIG_JOBS_RETRY_SECONDS": "0",
            "AI_CONFIG_JOBS_RETRY_LIMIT": "2",
        }

    def test_a_due_period_opens_one_tab_that_runs_the_job_and_closes_itself(self) -> None:
        self.assertEqual(self._start("notes-snapshot").returncode, 0)
        self.assertEqual(self._start("notes-snapshot").returncode, 0)
        slot = self._find_slot("notes-snapshot")
        result = self._read_result("notes-snapshot", f"{slot}-run")
        create, close = self._read_lines("orca.jsonl")

        self.assertEqual(self._read_lines("runs.jsonl"), [{"script": "notes-snapshot.py", "arguments": []}])
        self.assertEqual(
            create[:6], ["terminal", "create", "--worktree", f"path:{self._home}", "--title", "notes daily copy"]
        )
        self.assertIn("tab-entry notes-snapshot", create[create.index("--command") + 1])
        self.assertEqual(close, ["terminal", "close", "--terminal", "term_test"])
        self.assertEqual(result["exit"], 0)
        self.assertTrue((self._state / "notes-snapshot" / f"started-{slot}").is_file())
        self.assertFalse((self._state / "notes-snapshot" / "in-tab.json").exists())
        self.assertIn("할 일이 없음", (self._root / "logs" / "notes-snapshot.log").read_text(encoding="utf-8"))

    def test_a_failing_job_is_recorded_and_its_period_still_counts(self) -> None:
        self._environment["FAKE_RUNNER_EXIT"] = "3"
        self._start("notes-snapshot")
        slot = self._find_slot("notes-snapshot")
        result = self._read_result("notes-snapshot", f"{slot}-run")

        self.assertEqual(result["exit"], 3)
        self.assertTrue((self._state / "notes-snapshot" / f"started-{slot}").is_file())

    def test_orca_closed_gives_up_once_and_leaves_the_period_for_the_next_start(self) -> None:
        (self._root / "orca-fails").touch()

        self.assertEqual(self._start("notes-snapshot").returncode, 1)
        self.assertEqual(self._start("notes-snapshot").returncode, 1)
        self.assertEqual(len(self._read_lines("orca.jsonl")), 4)
        self.assertEqual(self._bulletin.read_text(encoding="utf-8").count("노트 날마다 사본 보류"), 1)
        self.assertFalse((self._state / "notes-snapshot" / f"started-{self._find_slot('notes-snapshot')}").exists())
        self.assertFalse((self._state / "notes-snapshot" / "in-tab.json").exists())

    def test_a_tab_still_running_is_waited_for_and_never_doubled(self) -> None:
        with self._hold(self._state / "notes-snapshot" / "tab.lock"):
            self.assertEqual(self._start("notes-snapshot").returncode, 1)
        self.assertFalse((self._root / "orca.jsonl").exists())
        self.assertIn("보류", self._bulletin.read_text(encoding="utf-8"))

    def test_a_second_start_while_one_waits_ends_at_once(self) -> None:
        with self._hold(self._state / "notes-snapshot" / "job.lock"):
            self.assertEqual(self._start("notes-snapshot").returncode, 0)
        self.assertFalse((self._root / "orca.jsonl").exists())

    def test_a_cut_notes_copy_is_reported_on_the_bulletin_once(self) -> None:
        self._mark_started("notes-snapshot")
        self._write_record("notes-snapshot", {"state": "running", "started_at": "2026-12-17 12:00"})

        self._start("notes-snapshot")
        self._start("notes-snapshot")
        self.assertEqual(self._bulletin.read_text(encoding="utf-8").count("노트 날마다 사본 끊김"), 1)
        self.assertEqual(len(list((self._state / "notes-snapshot").glob("cut-*.json"))), 1)
        self.assertFalse((self._root / "orca.jsonl").exists())

    def test_a_cut_weekly_check_is_reported_from_a_tab_by_its_runner(self) -> None:
        self._mark_started("vault-weekly")
        self._write_record("vault-weekly", {"state": "running", "started_at": "2026-12-14 09:00"})

        self._start("vault-weekly")
        create = self._read_lines("orca.jsonl")[0]

        self.assertEqual(
            self._read_lines("runs.jsonl")[0]["arguments"],
            ["report-interrupted", "--started-at", "2026-12-14 09:00"],
        )
        self.assertEqual(create[create.index("--title") + 1], "vault weekly check (cut-report)")
        self.assertFalse((self._state / "vault-weekly" / "cut-pending").exists())
        self.assertFalse(self._bulletin.exists())

    def test_a_cut_report_that_fails_stays_pending_and_opens_once_per_start(self) -> None:
        self._environment["FAKE_RUNNER_EXIT"] = "1"
        self._mark_started("vault-weekly")
        self._write_record("vault-weekly", {"state": "running", "started_at": "2026-12-14 09:00"})

        self._start("vault-weekly")
        self.assertEqual(len(self._read_lines("runs.jsonl")), 1)
        self.assertTrue((self._state / "vault-weekly" / "cut-pending").exists())
        self._environment["FAKE_RUNNER_EXIT"] = "0"
        self._start("vault-weekly")
        self.assertEqual(len(self._read_lines("runs.jsonl")), 2)
        self.assertFalse((self._state / "vault-weekly" / "cut-pending").exists())

    def test_a_cut_report_comes_before_the_due_run_and_neither_is_lost(self) -> None:
        (self._state / "vault-weekly").mkdir(parents=True)
        self._write_record("vault-weekly", {"state": "opening", "opened_at": "2026-12-14 09:00"})

        self._start("vault-weekly")
        runs = [line["arguments"] for line in self._read_lines("runs.jsonl")]

        self.assertEqual(runs, [["report-interrupted", "--started-at", "2026-12-14 09:00"], ["run"]])
        self.assertTrue((self._state / "vault-weekly" / f"started-{self._find_slot('vault-weekly')}").is_file())

    def test_a_tab_that_started_although_orca_answered_with_an_error_runs_once(self) -> None:
        (self._root / "orca-answer-lost").touch()

        self.assertEqual(self._start("notes-snapshot").returncode, 0)
        self.assertEqual(len(self._read_lines("runs.jsonl")), 1)
        self.assertTrue((self._state / "notes-snapshot" / f"started-{self._find_slot('notes-snapshot')}").is_file())

    def test_a_record_of_a_tab_still_running_is_not_cut(self) -> None:
        self._mark_started("notes-snapshot")
        self._write_record("notes-snapshot", {"state": "running", "started_at": "2026-12-17 12:00"})

        with self._hold(self._state / "notes-snapshot" / "tab.lock"):
            self._start("notes-snapshot")
        self.assertFalse(self._bulletin.exists())
        self.assertTrue((self._state / "notes-snapshot" / "in-tab.json").exists())

    def test_a_rehearsal_runs_the_route_without_counting_the_period(self) -> None:
        self._mark_started("vault-weekly", "skipped when enabled\n")
        (self._state / "vault-weekly" / "rehearse-next").touch()

        self._start("vault-weekly")
        slot = self._find_slot("vault-weekly")

        self.assertEqual(
            self._read_lines("runs.jsonl"), [{"script": "vault-weekly.py", "arguments": ["run", "--rehearsal"]}]
        )
        self.assertFalse((self._state / "vault-weekly" / "rehearse-next").exists())
        self.assertEqual(
            (self._state / "vault-weekly" / f"started-{slot}").read_text(encoding="utf-8"), "skipped when enabled\n"
        )

    def test_a_rehearsal_left_waiting_never_takes_the_place_of_a_due_run(self) -> None:
        (self._state / "vault-weekly").mkdir(parents=True)
        (self._state / "vault-weekly" / "rehearse-next").touch()

        self._start("vault-weekly")
        runs = [line["arguments"] for line in self._read_lines("runs.jsonl")]

        self.assertEqual(runs, [["run", "--rehearsal"], ["run"]])
        self.assertTrue((self._state / "vault-weekly" / f"started-{self._find_slot('vault-weekly')}").is_file())

    def test_run_now_waits_its_turn_behind_a_scheduled_start(self) -> None:
        self._environment["ORCA_CLI_BIN_DIR"] = str(self._root)

        with self._hold(self._state / "notes-snapshot" / "job.lock"):
            waiting = self._run_command("run-now", "notes-snapshot")
        self.assertEqual(waiting.returncode, 1)
        self.assertIn("기다리고 있음", waiting.stderr)
        self.assertFalse((self._root / "orca.jsonl").exists())
        self.assertEqual(self._run_command("run-now", "notes-snapshot").returncode, 0)
        self.assertEqual(len(self._read_lines("runs.jsonl")), 1)

    def test_run_now_reports_a_cut_run_before_starting(self) -> None:
        self._environment["ORCA_CLI_BIN_DIR"] = str(self._root)
        self._mark_started("notes-snapshot")
        self._write_record("notes-snapshot", {"state": "running", "started_at": "2026-12-17 12:00"})

        self.assertEqual(self._run_command("run-now", "notes-snapshot").returncode, 0)
        self.assertEqual(self._bulletin.read_text(encoding="utf-8").count("노트 날마다 사본 끊김"), 1)
        self.assertEqual(len(self._read_lines("runs.jsonl")), 1)

    def _start(self, job: str) -> subprocess.CompletedProcess[str]:
        return self._run_command("start", job, "--orca", str(self._orca))

    def _run_command(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, str(self._scripts / "scheduled-jobs.py"), *arguments]

        return subprocess.run(command, env=self._environment, capture_output=True, text=True, timeout=60, check=False)

    def _read_result(self, job: str, ending: str) -> dict[str, Any]:
        (found,) = (self._state / job).glob(f"result-*-{ending}.json")
        content: dict[str, Any] = json.loads(found.read_text(encoding="utf-8"))

        return content

    def _find_slot(self, job: str) -> str:
        due = scheduled_jobs._find_due_time(scheduled_jobs._JOBS[job].start_time, datetime.now())

        return str(scheduled_jobs._format_slot(due))

    def _mark_started(self, job: str, note: str = "") -> None:
        (self._state / job).mkdir(parents=True, exist_ok=True)
        (self._state / job / f"started-{self._find_slot(job)}").write_text(note, encoding="utf-8")

    def _write_record(self, job: str, record: dict[str, str]) -> None:
        (self._state / job / "in-tab.json").write_text(json.dumps(record), encoding="utf-8")

    def _write_command(self, name: str, text: str) -> Path:
        path = self._root / name

        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
        return path

    def _read_lines(self, name: str) -> list[Any]:
        return [json.loads(line) for line in (self._root / name).read_text(encoding="utf-8").splitlines()]

    @contextlib.contextmanager
    def _hold(self, path: Path) -> Generator[None, None, None]:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield


class EnableTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self._root = Path(directory.name)
        launchctl = self._root / "launchctl"
        orca_folder = self._root / "orca-bin"

        self.addCleanup(directory.cleanup)
        launchctl.write_text(FAKE_LAUNCHCTL, encoding="utf-8")
        launchctl.chmod(0o755)
        orca_folder.mkdir()
        (orca_folder / "orca").write_text("#!/bin/sh\n", encoding="utf-8")
        (orca_folder / "orca").chmod(0o755)
        (self._root / "scripts").mkdir()
        for name in ("scheduled-jobs.py", "notes-snapshot.py"):
            (self._root / "scripts" / name).touch()
        for patch in (
            mock.patch.object(scheduled_jobs, "_STATE_ROOT", self._root / "state"),
            mock.patch.object(scheduled_jobs, "_LOG_ROOT", self._root / "logs"),
            mock.patch.object(scheduled_jobs, "_SCRIPTS_DIRECTORY", self._root / "scripts"),
            mock.patch.object(launch_agents, "LAUNCH_AGENTS_DIRECTORY", self._root / "agents"),
            mock.patch.object(launch_agents, "LAUNCHCTL_COMMAND", str(launchctl)),
            mock.patch.object(
                launch_agents, "find_held_python", return_value=launch_agents.PythonChoice("/usr/bin/python3", ())
            ),
            mock.patch.dict(os.environ, {"ORCA_CLI_BIN_DIR": str(orca_folder)}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_enabling_counts_the_due_period_and_names_only_fixed_paths(self) -> None:
        job = scheduled_jobs._JOBS["notes-snapshot"]
        slot = scheduled_jobs._format_slot(scheduled_jobs._find_due_time(job.start_time, datetime.now()))

        with contextlib.redirect_stdout(io.StringIO()):
            scheduled_jobs._enable_job(job, catch_up=False)
        content = plistlib.loads((self._root / "agents" / "local.ai-config.notes-snapshot.plist").read_bytes())
        arguments = ["/usr/bin/python3", "-E", "-s", str(self._root / "scripts" / "scheduled-jobs.py"), "start"]

        self.assertEqual(
            content["ProgramArguments"], [*arguments, "notes-snapshot", "--orca", str(self._root / "orca-bin" / "orca")]
        )
        self.assertEqual(content["StandardOutPath"], str(self._root / "logs" / "notes-snapshot.log"))
        self.assertTrue((self._root / "state" / "notes-snapshot" / f"started-{slot}").is_file())
        self.assertIn("bootstrap", (self._root / "launchctl.jsonl").read_text(encoding="utf-8"))

    def test_catch_up_leaves_the_due_period_to_run(self) -> None:
        job = scheduled_jobs._JOBS["notes-snapshot"]

        with contextlib.redirect_stdout(io.StringIO()):
            scheduled_jobs._enable_job(job, catch_up=True)
        self.assertEqual(list((self._root / "state" / "notes-snapshot").glob("started-*")), [])

    def test_enabling_before_the_install_stops(self) -> None:
        (self._root / "scripts" / "notes-snapshot.py").unlink()

        with self.assertRaisesRegex(scheduled_jobs._JobError, "install.py"):
            scheduled_jobs._enable_job(scheduled_jobs._JOBS["notes-snapshot"], catch_up=False)
        self.assertFalse((self._root / "agents").exists())

    def test_enabling_outside_an_orca_tab_stops(self) -> None:
        with (
            mock.patch.dict(os.environ, {"ORCA_CLI_BIN_DIR": "", "PATH": "/nonexistent"}),
            self.assertRaisesRegex(scheduled_jobs._JobError, "orca"),
        ):
            scheduled_jobs._enable_job(scheduled_jobs._JOBS["notes-snapshot"], catch_up=False)


class LogTest(unittest.TestCase):
    def test_a_line_launchd_already_sends_to_the_log_is_not_written_twice(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            job = scheduled_jobs._JOBS["notes-snapshot"]

            with mock.patch.object(scheduled_jobs, "_LOG_ROOT", Path(directory)):
                job.log_file.touch()
                with job.log_file.open("a", encoding="utf-8") as output, contextlib.redirect_stdout(output):
                    scheduled_jobs._log(job, "한 줄")
                with contextlib.redirect_stdout(io.StringIO()):
                    scheduled_jobs._log(job, "두 줄")
                lines = job.log_file.read_text(encoding="utf-8").splitlines()

            self.assertEqual(len(lines), 2, lines)


if __name__ == "__main__":
    unittest.main()
