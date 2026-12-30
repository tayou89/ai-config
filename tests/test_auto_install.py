#!/usr/bin/env python3
"""Tests for scripts/auto-install.py and the installer's unattended run.

Two layers. The job's schedule, state, and notices run against a temporary
home and a stand-in installer committed to a temporary remote, which prints
the result line a test sets. The unattended run itself uses this
repository's real install.py, committed to a temporary remote and installed
into a temporary home with stand-ins for the commands the setup calls, while
the recorded original checkout cannot be read, so the tests show that the
scheduled install never reads it. Nothing on this computer outside the
temporary folders is read or changed, and no network is used.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable, Sequence
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

import workflow_world

auto_install = workflow_world.load_script("auto-install")
launch_agents = workflow_world.load_script("launch_agents")

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
JOB_SCRIPT = REPOSITORY_ROOT / "scripts" / "auto-install.py"
SYSTEM_PLATFORM = sys.platform
STAND_IN_COMMANDS = ("claude", "codex", "gh", "node")
ANSWER_FILE = "installer-answer.json"
STAND_IN_INSTALLER = """import json, pathlib, sys, time
answer = json.loads((pathlib.Path.home() / "installer-answer.json").read_text())
for line in answer.get("lines", []):
    print(line)
sys.stdout.flush()
for line in answer.get("errors", []):
    print(line, file=sys.stderr, flush=True)
time.sleep(answer.get("sleep", 0))
sys.exit(answer.get("exit", 0))
"""
FAILING_MAIN = '    _code = main(sys.argv[1:])\n    _copy_apply = "--apply" in sys.argv and "--unattended" not in sys.argv\n    sys.exit(5 if _copy_apply else _code)'
ORIGINAL_MAIN = "    sys.exit(main(sys.argv[1:]))"
RULE_FILE = Path("rules") / "work-principles.md"
STUB_COMMIT = "0123456789abcdef0123456789abcdef01234567"
LATE_WARNING = "a late warning"
# Text holding a line separator, which json.dumps(ensure_ascii=False) leaves as it is and splitlines() splits at.
SEPARATED_TEXT = "a\u2028b"
COPY_FOLDER = Path("copy")
INSTALLED_RULE = Path(".claude") / "rules" / "work-principles.md"
ADDED_SKILL = Path("skills") / "added-by-a-failed-commit" / "SKILL.md"
GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def make_result(notice: str, outcome: str = "installed", text: str = "Installed.", **fields: Any) -> str:
    document = {
        "format": 1,
        "outcome": outcome,
        "notice": notice,
        "writers_unknown": False,
        "text": text,
        "selected": "a" * 40,
        "previous": "b" * 40,
        "installed": "a" * 40,
        "check": {"commit": "a" * 40, "at": "2026-12-06T10:00:00+09:00", "verdict": "passed", "lines": []},
    }

    return json.dumps({**document, **fields})


def make_git_environment(root: Path) -> dict[str, str]:
    return {**GIT_IDENTITY, "GIT_CONFIG_GLOBAL": str(root / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1"}


def run_git(folder: Path, *arguments: str, environment: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        ["git", "-C", str(folder), *arguments],
        capture_output=True,
        text=True,
        env=environment,
        check=True,
    )

    return result.stdout.strip()


class ResultLineTest(unittest.TestCase):
    """The job reads only the result's last line and only the fields it acts on."""

    def test_reads_the_last_line(self):
        result = auto_install.read_run_result(f"step output\n{make_result('once', 'drift')}\n")

        self.assertEqual(result.notice, auto_install.Notice.ONCE)
        self.assertEqual(result.outcome, "drift")

    def test_a_newer_installer_may_add_fields_and_outcomes(self):
        result = auto_install.read_run_result(make_result("none", "a-new-outcome", extra={"x": 1}))

        self.assertEqual(result.notice, auto_install.Notice.NONE)

    def test_format_must_be_the_integer_one(self):
        for value in (True, 1.0, 2, "1", None):
            with self.subTest(value=value):
                self.assertIsNone(auto_install.read_run_result(make_result("none", format=value)))

    def test_an_unknown_notice_or_wrong_type_is_no_result(self):
        self.assertIsNone(auto_install.read_run_result(make_result("sometimes")))
        self.assertIsNone(auto_install.read_run_result(make_result("none", writers_unknown="no")))
        self.assertIsNone(auto_install.read_run_result(make_result("none", text=3)))
        self.assertIsNone(auto_install.read_run_result("not json"))
        self.assertIsNone(auto_install.read_run_result(""))

    def test_a_failure_exit_with_no_notice_is_not_trusted(self):
        step = auto_install.StepResult(4, False, "")
        result = auto_install.read_run_result(make_result("none"))

        self.assertIsNotNone(auto_install.describe_result_problem(step, result))
        self.assertIsNone(auto_install.describe_result_problem(auto_install.StepResult(0, False, ""), result))

    @unittest.skipIf(sys.platform == "win32", "process groups")
    def test_the_result_is_read_from_standard_output_whatever_standard_error_says_last(self) -> None:
        """The result was the last line of both channels together, so a warning written after it stopped the job
        (follow-up, 2026-12-23)."""
        code = (
            "import sys; "
            f"print({make_result('none')!r}, flush=True); "
            f"print({LATE_WARNING!r}, file=sys.stderr, flush=True)"
        )
        step = auto_install.run_step([sys.executable, "-c", code], dict(os.environ))

        self.assertEqual(auto_install.read_run_result(step.output).notice, auto_install.Notice.NONE)
        self.assertEqual(auto_install.join_step_output(step).splitlines()[-1], LATE_WARNING)

    def test_a_result_holding_a_line_separator_is_still_one_line(self) -> None:
        """json.dumps(ensure_ascii=False) keeps U+2028 as it is, and splitlines() split the result there (#207)."""
        line = json.dumps(json.loads(make_result("none", text=SEPARATED_TEXT)), ensure_ascii=False)
        result = auto_install.read_run_result(f"installing\n{line}\n")

        self.assertEqual(result.text, SEPARATED_TEXT)


class JobTestCase(unittest.TestCase):
    """A temporary home whose job clone comes from a temporary remote holding a stand-in installer."""

    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self._root = Path(self._directory.name)
        self._home = self._root / "home"
        self._remote = self._root / "remote.git"
        self._source = self._root / "source"
        self._paths = auto_install.Paths(self._home)
        self._git_environment = {**os.environ, **make_git_environment(self._root)}
        environment = mock.patch.dict(os.environ, make_git_environment(self._root))

        environment.start()
        self.addCleanup(environment.stop)
        held = mock.patch.object(auto_install, "read_recorded_python_state", return_value=auto_install.PythonState.HELD)
        held.start()
        self.addCleanup(held.stop)
        self._home.mkdir()
        self._paths.bulletin.parent.mkdir(parents=True)
        self._make_remote()
        self._environment = {
            "python": sys.executable,
            "path": os.environ["PATH"],
            "claude_home": str(self._home / ".claude"),
            "codex_home": str(self._home / ".codex"),
            "remote": str(self._remote),
            "job": str(JOB_SCRIPT),
        }
        auto_install.prepare_clone(self._paths, self._environment)

    def tearDown(self):
        self._directory.cleanup()

    def _make_remote(self) -> None:
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self._remote)], check=True)
        (self._source / "scripts").mkdir(parents=True)
        (self._source / "scripts" / "install.py").write_text(STAND_IN_INSTALLER, encoding="utf-8")
        run_git(self._source.parent, "init", "-q", "-b", "main", str(self._source))
        run_git(self._source, "add", "-A")
        run_git(self._source, "commit", "-q", "-m", "stand-in", environment=self._git_environment)
        run_git(self._source, "push", "-q", str(self._remote), "main")

    def _write_state(self, **fields: Any) -> None:
        state = {"format": 1, "mode": "on", "environment": self._environment, **fields}

        auto_install.write_state(self._paths.state, state)

    def _answer(self, *lines: str, exit_code: int = 0, sleep: float = 0, errors: Sequence[str] = ()) -> None:
        answer = {"lines": list(lines), "exit": exit_code, "sleep": sleep, "errors": list(errors)}

        (self._home / ANSWER_FILE).write_text(json.dumps(answer), encoding="utf-8")

    def _run(self) -> dict[str, Any]:
        with mock.patch("sys.stdout"):
            self.assertEqual(auto_install.run_job(self._paths), 0)
        return json.loads(self._paths.state.read_text(encoding="utf-8"))

    def _read_bulletin(self) -> list[str]:
        if self._paths.bulletin.exists():
            return self._paths.bulletin.read_text(encoding="utf-8").splitlines()
        else:
            return []


class ScheduledRunTest(JobTestCase):
    def test_a_quiet_result_is_kept_for_the_session_start_check(self):
        self._write_state()
        self._answer("installing", make_result("none"))
        state = self._run()

        self.assertEqual(state["mode"], "on")
        self.assertEqual(state["last"]["outcome"], "installed")
        self.assertEqual(state["check"]["verdict"], "passed")
        self.assertIsNone(state["running"])
        self.assertIn("installing", state["output_tail"])
        self.assertEqual(self._read_bulletin(), [])

    def test_the_installers_standard_error_is_kept_after_its_result(self) -> None:
        """The result is read from standard output alone, and a person still reads both channels (follow-up,
        2026-12-23)."""
        self._write_state()
        self._answer("installing", make_result("none"), errors=[LATE_WARNING])
        state = self._run()

        self.assertEqual(state["last"]["outcome"], "installed")
        self.assertEqual(state["output_tail"][-1], LATE_WARNING)

    def test_a_run_past_its_time_keeps_both_channels(self) -> None:
        code = "import sys, time; print('out', flush=True); print('err', file=sys.stderr, flush=True); time.sleep(30)"

        with mock.patch.object(auto_install, "INSTALL_SECONDS", 5):
            step = auto_install.run_step([sys.executable, "-c", code], dict(os.environ))
        self.assertTrue(step.timed_out)
        self.assertEqual((step.output, step.errors), ("out\n", "err\n"))

    def test_a_python_that_is_no_longer_held_stops_the_job_before_the_clone_is_touched(self):
        self._write_state()
        self._answer(make_result("none"))
        head = run_git(self._paths.clone, "rev-parse", "HEAD")

        with mock.patch.object(
            auto_install, "read_recorded_python_state", return_value=auto_install.PythonState.CHANGED
        ):
            state = self._run()
        self.assertEqual(state["mode"], "stopped")
        self.assertIn("Python", state["stop_reason"])
        self.assertNotIn("last", state)
        self.assertEqual(run_git(self._paths.clone, "rev-parse", "HEAD"), head)

    def test_a_python_check_that_could_not_run_skips_the_run_and_tells_after_four(self):
        self._write_state()
        self._answer(make_result("none"))

        with mock.patch.object(
            auto_install, "read_recorded_python_state", return_value=auto_install.PythonState.UNREAD
        ):
            for _ in range(4):
                state = self._run()
        self.assertEqual(state["mode"], "on")
        self.assertNotIn("last", state)
        self.assertEqual(state["misses"], {"python": 4})
        self.assertEqual(len(self._read_bulletin()), 1)
        self.assertEqual(self._run()["misses"], {})

    def test_an_off_job_runs_nothing(self):
        self._write_state(mode="off")
        self._answer(make_result("stop"))
        state = self._run()

        self.assertEqual(state["mode"], "off")
        self.assertNotIn("last", state)

    def test_a_stop_result_stops_the_job_and_posts_once(self):
        self._write_state()
        self._answer(make_result("stop", "rolled-back", "Installing x failed; y was put back."), exit_code=4)
        state = self._run()

        self.assertEqual(state["mode"], "stopped")
        self.assertFalse(state["writers_unknown"])
        self.assertEqual(len(self._read_bulletin()), 1)
        self.assertIn("Installing x failed", self._read_bulletin()[0])
        self._answer(make_result("none"))
        self._run()
        self.assertEqual(len(self._read_bulletin()), 1)

    def test_a_once_notice_is_posted_again_only_after_a_quiet_run(self):
        self._write_state()
        self._answer(make_result("once", "drift", "Files differ."))
        self._run()
        self._run()
        self.assertEqual(len(self._read_bulletin()), 1)
        self._answer(make_result("none"))
        self._run()
        self._answer(make_result("once", "drift", "Files differ."))
        self._run()
        self.assertEqual(len(self._read_bulletin()), 2)

    def test_repeated_waits_post_on_the_fourth_in_a_row(self):
        self._write_state()
        self._answer(make_result("after-repeats", "locked", "Another install {held} the lock."), exit_code=8)
        for _ in range(3):
            self._run()
        self.assertEqual(self._read_bulletin(), [])
        state = self._run()
        self.assertEqual(state["misses"]["locked"], 4)
        self.assertEqual(len(self._read_bulletin()), 1)
        self.assertIn("4번", self._read_bulletin()[0])
        self._run()
        self.assertEqual(len(self._read_bulletin()), 1)
        self._answer(make_result("none"))
        self.assertEqual(self._run()["misses"], {})

    def test_repeated_fetch_failures_post_on_the_fourth(self):
        self._write_state(environment={**self._environment, "remote": str(self._root / "gone.git")})
        run_git(self._paths.clone, "remote", "set-url", "origin", str(self._root / "gone.git"))
        self._answer(make_result("none"))
        for _ in range(4):
            state = self._run()
        self.assertEqual(state["misses"]["fetch"], 4)
        self.assertEqual(len(self._read_bulletin()), 1)
        self.assertNotIn("last", state)

    def test_no_result_stops_and_marks_writers_unknown(self):
        self._write_state()
        self._answer("Traceback (most recent call last):", exit_code=1)
        state = self._run()

        self.assertEqual(state["mode"], "stopped")
        self.assertTrue(state["writers_unknown"])

    def test_a_failure_exit_with_a_quiet_result_stops_with_writers_unknown(self):
        """An exit code the result line does not explain cannot rule out a step still writing (review of the code,
        2026-12-06)."""
        self._write_state()
        self._answer(make_result("none"), exit_code=4)
        state = self._run()

        self.assertEqual(state["mode"], "stopped")
        self.assertTrue(state["writers_unknown"])
        self.assertEqual(
            auto_install.read_run_place(state["writers_run"]),
            auto_install.read_run_place(auto_install.describe_run_place(auto_install.PROC)),
        )

    def test_a_result_that_cannot_rule_out_writers_stops_whatever_its_notice(self):
        self._write_state()
        self._answer(make_result("once", "drift", "Files differ.", writers_unknown=True))
        state = self._run()

        self.assertEqual(state["mode"], "stopped")
        self.assertTrue(state["writers_unknown"])

    def test_the_result_and_its_notice_are_saved_before_the_notice_is_posted(self):
        """A run that ends between posting and saving still has the notice queued (review of the code,
        2026-12-06)."""
        saved_at_posting: list[dict[str, Any]] = []

        def post(bulletin, text):
            saved_at_posting.append(json.loads(self._paths.state.read_text(encoding="utf-8")))
            return False

        self._write_state()
        self._answer(make_result("stop", "rolled-back", "Installing x failed; y was put back."), exit_code=4)
        with mock.patch.object(auto_install, "post_bulletin", post):
            state = self._run()
        self.assertEqual(saved_at_posting[0]["mode"], "stopped")
        self.assertIsNone(saved_at_posting[0]["running"])
        self.assertEqual(len(saved_at_posting[0]["pending_notices"]), 1)
        self.assertEqual(len(state["pending_notices"]), 1)
        self._run()
        self.assertEqual(len(self._read_bulletin()), 1)

    def test_the_clone_fetches_from_the_recorded_remote_only(self):
        """An enable that failed after pointing the clone elsewhere cannot leave it fetching from there (review of
        the code, 2026-12-06)."""
        run_git(self._paths.clone, "remote", "set-url", "origin", str(self._root / "elsewhere"))
        self._write_state()
        self._answer(make_result("none"))
        state = self._run()
        url = run_git(self._paths.clone, "remote", "get-url", "origin").strip()

        self.assertEqual(state["mode"], "on")
        self.assertEqual(url, str(self._remote))

    def test_a_run_cut_off_before_its_result_stops_the_next(self):
        self._write_state(running={"run_id": "x", "at": "2026-12-06T10:00:00+09:00"})
        self._answer(make_result("none"))
        state = self._run()

        self.assertEqual(state["mode"], "stopped")
        self.assertTrue(state["writers_unknown"])
        self.assertNotIn("last", state)

    def test_an_unreadable_state_reads_as_stopped(self):
        self._paths.state.write_text("{half", encoding="utf-8")
        self._answer(make_result("none"))
        state = self._run()

        self.assertEqual(state["mode"], "stopped")
        self.assertEqual(len(list(self._paths.job.glob("state.json.unreadable-*"))), 1)

    def test_a_held_job_lock_means_another_run_is_going(self):
        self._write_state()
        self._answer(make_result("none"))
        with auto_install.open_lock(self._paths.lock) as descriptor:
            self.assertTrue(auto_install.take_lock_if_free(descriptor))
            self._run()
        self.assertNotIn("last", json.loads(self._paths.state.read_text(encoding="utf-8")))

    def test_a_notice_that_could_not_be_posted_waits_for_the_next_run(self):
        self._write_state()
        self._answer(make_result("stop", "needs-person", "Nothing was installed."), exit_code=4)
        shutil.rmtree(self._paths.bulletin.parent)
        self._paths.bulletin.parent.write_text("", encoding="utf-8")
        state = self._run()

        self.assertEqual(len(state["pending_notices"]), 1)
        self._paths.bulletin.parent.unlink()
        self._paths.bulletin.parent.mkdir(parents=True)
        self.assertEqual(self._run()["pending_notices"], [])
        self.assertEqual(len(self._read_bulletin()), 1)

    def test_the_installer_gets_the_recorded_environment_and_a_run_id(self):
        self._write_state()
        installer = (
            "import json, os, pathlib\n"
            "keys = ('PATH', 'CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'AI_CONFIG_AUTO_INSTALL_RUN', 'HOME')\n"
            "print(json.dumps({key: os.environ.get(key) for key in keys}))\n"
            f"print({make_result('none')!r})\n"
        )
        (self._source / "scripts" / "install.py").write_text(installer, encoding="utf-8")
        run_git(self._source, "commit", "-q", "-am", "print the environment", environment=self._git_environment)
        run_git(self._source, "push", "-q", str(self._remote), "main")
        seen = json.loads(self._run()["output_tail"][0])

        self.assertEqual(seen["CLAUDE_CONFIG_DIR"], self._environment["claude_home"])
        self.assertEqual(seen["CODEX_HOME"], self._environment["codex_home"])
        self.assertEqual(seen["HOME"], str(self._home))
        self.assertTrue(seen["AI_CONFIG_AUTO_INSTALL_RUN"])


class EnableTest(JobTestCase):
    def setUp(self):
        super().setUp()
        self._commands: list[list[str]] = []
        self._failing: set[str] = set()
        self._installed_job = self._home / ".claude" / "scripts" / "auto-install.py"
        record = {"format": 1, "commit": "a" * 40}
        folders = {"CLAUDE_CONFIG_DIR": str(self._home / ".claude"), "CODEX_HOME": str(self._home / ".codex")}

        (self._home / ".ai-config-install").mkdir(exist_ok=True)
        (self._home / ".ai-config-install" / "installed.json").write_text(json.dumps(record), encoding="utf-8")
        self._installed_job.parent.mkdir(parents=True)
        shutil.copyfile(JOB_SCRIPT, self._installed_job)
        for patch in (
            mock.patch.dict(os.environ, folders),
            mock.patch.object(auto_install, "run_schedule_command", self._record_command),
            mock.patch.object(auto_install, "read_login_path", lambda account: os.environ["PATH"]),
            mock.patch.object(auto_install, "read_account", lambda: make_account(self._home, "/bin/sh")),
            mock.patch.object(auto_install.shutil, "which", lambda command, path=None: f"/bin/{command}"),
            mock.patch.object(
                auto_install, "find_held_python", lambda path: launch_agents.PythonChoice("/bin/python3", ())
            ),
            mock.patch.object(sys, "platform", "linux"),
            mock.patch("sys.stdout"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def _record_command(self, arguments, allow_failure=False):
        self._commands.append(list(arguments))
        if arguments[-1] in self._failing and not allow_failure:
            raise auto_install.JobError(f"{arguments} failed")

    def test_enable_records_the_environment_and_registers_the_timer(self):
        auto_install.enable(self._paths, str(self._remote))
        state = json.loads(self._paths.state.read_text(encoding="utf-8"))
        service = (self._paths.systemd / "ai-config-auto-install.service").read_text(encoding="utf-8")

        self.assertEqual(state["mode"], "on")
        self.assertEqual(state["environment"]["remote"], str(self._remote))
        self.assertEqual(state["environment"]["python"], "/bin/python3")
        self.assertEqual(state["environment"]["job"], str(self._installed_job))
        self.assertIn("Type=oneshot", service)
        self.assertIn("KillMode=control-group", service)
        self.assertIn("TimeoutStartSec=70min", service)
        self.assertIn(f'"{self._installed_job}" "run"', service)
        self.assertIn("OnUnitActiveSec=15min", (self._paths.systemd / "ai-config-auto-install.timer").read_text())
        self.assertIn(["systemctl", "--user", "start", "--no-block", "ai-config-auto-install.service"], self._commands)

    def test_on_macos_the_job_is_on_and_its_lock_free_when_launchd_loads_the_agent(self):
        """The run launchd starts at the bootstrap is the first run, so it must find the job on and the lock free; no
        kickstart follows (review of the code, 2026-12-17)."""
        seen = []

        def record(arguments, allow_failure=False):
            self._commands.append(list(arguments))
            if arguments[1] == "bootstrap":
                with auto_install.open_lock(self._paths.lock) as descriptor:
                    seen.append(auto_install.take_lock_if_free(descriptor))
                seen.append(json.loads(self._paths.state.read_text(encoding="utf-8"))["mode"])

        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(auto_install, "run_schedule_command", record),
        ):
            auto_install.enable(self._paths, str(self._remote))
        self.assertEqual(seen, [True, "on"])
        self.assertNotIn("kickstart", [command[1] for command in self._commands])

    def test_enable_refuses_without_an_installed_record(self):
        (self._home / ".ai-config-install" / "installed.json").unlink()

        with self.assertRaisesRegex(auto_install.JobError, "install once by hand"):
            auto_install.enable(self._paths, str(self._remote))
        self.assertFalse(self._paths.state.exists())

    def test_enable_refuses_without_the_installed_job(self):
        """The schedule runs the installed copy, never the checkout or worktree enable ran from (review of the code,
        2026-12-07)."""
        self._installed_job.unlink()

        with self.assertRaisesRegex(auto_install.JobError, "is not installed"):
            auto_install.enable(self._paths, str(self._remote))
        self.assertFalse(self._paths.state.exists())

    def test_enable_refuses_when_a_command_is_missing(self):
        with (
            mock.patch.object(auto_install.shutil, "which", lambda command, path=None: None),
            self.assertRaisesRegex(auto_install.JobError, "does not find"),
        ):
            auto_install.enable(self._paths, str(self._remote))

    def test_a_failed_registration_puts_the_earlier_files_back(self):
        auto_install.enable(self._paths, str(self._remote))
        service = self._paths.systemd / "ai-config-auto-install.service"
        before = service.read_text(encoding="utf-8")
        self._failing.add("ai-config-auto-install.timer")

        with (
            mock.patch.object(auto_install.shutil, "which", lambda command, path=None: f"/another/{command}"),
            self.assertRaises(auto_install.JobError),
        ):
            auto_install.enable(self._paths, str(self._remote))
        self.assertEqual(service.read_text(encoding="utf-8"), before)

    @unittest.skipUnless(sys.platform == "darwin" or Path("/proc/self/environ").exists(), "reads /proc or ps -E")
    def test_enable_waits_for_writers_an_earlier_run_left(self):
        """On this system's own platform, since the writers are found by ps -E on macOS and /proc elsewhere. Only this
        test's writer counts: another test run, or the job itself, may carry the mark on the same computer at the same
        time (two full runs at once, 2026-12-06), and a hidden process never does, since the stand-in /proc tests judge
        those and other sessions start them at any time (review of the code, 2026-12-07)."""
        platform = mock.patch.object(sys, "platform", SYSTEM_PLATFORM)
        find_job_processes = auto_install.find_job_processes

        def find_this_writer(place: auto_install.RunPlace) -> list[int] | None:
            found = find_job_processes(place)

            return None if found is None else [pid for pid in found if pid == writer.pid]

        only_this_writer = mock.patch.object(auto_install, "find_job_processes", find_this_writer)
        no_hidden_run_process = mock.patch.object(auto_install, "could_be_run_process", lambda entry, place: False)

        for patch in (platform, only_this_writer, no_hidden_run_process):
            patch.start()
            self.addCleanup(patch.stop)
        self._write_state(mode="stopped", writers_unknown=True, writers_run={"at": auto_install.now_text()})
        writer = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            env={**os.environ, "AI_CONFIG_AUTO_INSTALL_RUN": "left-behind"},
        )
        self.addCleanup(writer.wait)
        self.addCleanup(writer.kill)

        with self.assertRaisesRegex(auto_install.JobError, str(writer.pid)):
            auto_install.enable(self._paths, str(self._remote))
        writer.kill()
        writer.wait()
        auto_install.enable(self._paths, str(self._remote))
        self.assertFalse(json.loads(self._paths.state.read_text(encoding="utf-8"))["writers_unknown"])

    def test_enable_checks_for_writers_when_only_the_running_mark_is_left(self):
        """A job that ended abruptly leaves only its running mark (review of the code, 2026-12-06)."""
        group = "/user.slice/ai-config-auto-install.service"
        mark = {
            "run_id": "x",
            "at": auto_install.now_text(),
            "boot": "boot-a",
            "start_ticks": 1234,
            "control_group": group,
        }
        calls: list[auto_install.RunPlace] = []

        self._write_state(mode="on", running=mark)
        with (
            mock.patch.object(auto_install, "find_job_processes", lambda place: calls.append(place) or [4242]),
            self.assertRaisesRegex(auto_install.JobError, "4242"),
        ):
            auto_install.enable(self._paths, str(self._remote))
        self.assertEqual(calls, [auto_install.RunPlace("boot-a", 1234, group, None)])
        self.assertEqual(json.loads(self._paths.state.read_text(encoding="utf-8"))["running"]["run_id"], "x")

    def test_a_failed_first_enable_leaves_no_schedule_behind(self):
        self._failing.add("daemon-reload")
        with self.assertRaisesRegex(auto_install.JobError, "failed"):
            auto_install.enable(self._paths, str(self._remote))

        self.assertFalse((self._paths.systemd / "ai-config-auto-install.timer").exists())
        self.assertFalse((self._paths.systemd / "ai-config-auto-install.service").exists())
        self.assertEqual(
            self._commands[-1], ["systemctl", "--user", "disable", "--now", "ai-config-auto-install.timer"]
        )

    def test_a_failed_re_enable_puts_back_the_earlier_files_and_registration(self):
        auto_install.enable(self._paths, str(self._remote))
        timer = self._paths.systemd / "ai-config-auto-install.timer"
        earlier = timer.read_bytes()

        timer.write_bytes(earlier + b"# earlier\n")
        self._commands.clear()
        with (
            mock.patch.object(auto_install, "run_schedule_command", self._fail_first_reload()),
            self.assertRaisesRegex(auto_install.JobError, "reload failed"),
        ):
            auto_install.enable(self._paths, str(self._remote))
        self.assertEqual(timer.read_bytes(), earlier + b"# earlier\n")
        self.assertEqual(self._commands[-2], ["systemctl", "--user", "enable", "--now", "ai-config-auto-install.timer"])
        self.assertEqual(json.loads(self._paths.state.read_text(encoding="utf-8"))["mode"], "on")

    def test_a_failed_put_back_is_said(self):
        auto_install.enable(self._paths, str(self._remote))
        self._failing.add("daemon-reload")

        with self.assertRaisesRegex(auto_install.JobError, "putting the earlier schedule back failed too"):
            auto_install.enable(self._paths, str(self._remote))
        state = json.loads(self._paths.state.read_text(encoding="utf-8"))

        self.assertEqual(state["mode"], "stopped")
        self.assertTrue(state["stop_reason"].startswith("예약 되살리기 실패"))
        self.assertEqual([notice["kind"] for notice in state["pending_notices"]], ["stop"])

    def _fail_first_reload(self):
        failures = iter([True])

        def run(arguments, allow_failure=False):
            self._commands.append(list(arguments))
            if arguments[-1] == "daemon-reload" and next(failures, False):
                raise auto_install.JobError("reload failed")

        return run

    def test_enable_records_the_shell_and_config_folder_the_installer_reads(self):
        """The shell is the account's, whatever SHELL the line that ran enable set (review of the code r3,
        2026-12-07)."""
        with (
            mock.patch.dict(os.environ, {"SHELL": "/tmp/elsewhere/sh", "XDG_CONFIG_HOME": "/home/someone/.config"}),
            mock.patch.object(auto_install, "read_account", lambda: make_account(self._home, "/bin/zsh")),
        ):
            auto_install.enable(self._paths, str(self._remote))
        environment = json.loads(self._paths.state.read_text(encoding="utf-8"))["environment"]
        variables = auto_install.make_environment(environment, self._home, "run")

        self.assertEqual((variables["SHELL"], variables["XDG_CONFIG_HOME"]), ("/bin/zsh", "/home/someone/.config"))

    def test_enable_refuses_without_a_python_only_the_administrator_can_change(self):
        choice = launch_agents.PythonChoice(None, ("/home/someone/.local/bin/python3: this account can change it",))

        with (
            mock.patch.object(auto_install, "find_held_python", lambda path: choice),
            mock.patch("sys.stderr", new_callable=io.StringIO) as errors,
            self.assertRaisesRegex(auto_install.JobError, "only the administrator can change"),
        ):
            auto_install.enable(self._paths, str(self._remote))
        self.assertIn("Left out /home/someone/.local/bin/python3", errors.getvalue())
        self.assertFalse(self._paths.state.exists())

    def test_enable_refuses_a_home_other_than_the_accounts(self):
        """HOME set on the line that runs enable would put the job and its schedule in another folder (review of the
        code r3, 2026-12-07)."""
        with (
            mock.patch.object(auto_install, "read_account", lambda: make_account(self._home / "other", "/bin/sh")),
            self.assertRaisesRegex(auto_install.JobError, "this account's home"),
        ):
            auto_install.enable(self._paths, str(self._remote))
        self.assertFalse(self._paths.state.exists())

    def test_a_lock_file_a_stopped_git_left_in_the_clone_is_removed(self):
        """A run ended by its time limit or a shutdown mid-command leaves Git's lock files, which would fail every later
        run (review of the code r3, 2026-12-07)."""
        auto_install.enable(self._paths, str(self._remote))
        environment = json.loads(self._paths.state.read_text(encoding="utf-8"))["environment"]
        lock = self._paths.clone / ".git" / "index.lock"

        lock.write_text("", encoding="utf-8")
        self.assertIsNone(auto_install.update_clone(self._paths, environment))
        self.assertFalse(lock.exists())

    def test_enable_makes_a_broken_clone_again(self):
        """enable is how a person repairs the job; the broken clone is kept aside (review of the code r3,
        2026-12-07)."""
        auto_install.enable(self._paths, str(self._remote))
        (self._paths.clone / ".git" / "HEAD").write_text("broken\n", encoding="utf-8")
        auto_install.enable(self._paths, str(self._remote))

        self.assertRegex((self._paths.clone / ".git" / "HEAD").read_text(encoding="utf-8"), r"^[0-9a-f]{40}\n$")
        self.assertEqual((self._paths.job / "repo.broken" / ".git" / "HEAD").read_text(encoding="utf-8"), "broken\n")

    def test_only_a_runs_own_steps_carry_its_mark_and_none_detaches_git_upkeep(self):
        auto_install.enable(self._paths, str(self._remote))
        environment = json.loads(self._paths.state.read_text(encoding="utf-8"))["environment"]
        outside = auto_install.make_environment(environment, self._home, None)
        inside = auto_install.make_environment(environment, self._home, "run-id")
        settings = {
            (inside[f"GIT_CONFIG_KEY_{index}"], inside[f"GIT_CONFIG_VALUE_{index}"])
            for index in range(int(inside["GIT_CONFIG_COUNT"]))
        }

        self.assertNotIn(auto_install.RUN_VARIABLE, outside)
        self.assertEqual(inside[auto_install.RUN_VARIABLE], "run-id")
        self.assertEqual(settings, {("gc.autoDetach", "false"), ("maintenance.autoDetach", "false")})

    def test_disable_keeps_the_state_and_turns_the_timer_off(self):
        auto_install.enable(self._paths, str(self._remote))
        auto_install.disable(self._paths)

        self.assertEqual(json.loads(self._paths.state.read_text(encoding="utf-8"))["mode"], "off")
        self.assertIn(["systemctl", "--user", "disable", "--now", "ai-config-auto-install.timer"], self._commands)
        self.assertTrue(self._paths.clone.exists())


class LoginPathTest(unittest.TestCase):
    """enable reads the PATH of a fresh login of this account, so variables set on its line cannot choose the Python
    every later run keeps running (review of the code r3, 2026-12-07)."""

    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self._home = Path(self._directory.name)

    @unittest.skipUnless(Path("/bin/sh").exists(), "starts /bin/sh as the login shell")
    def test_a_shell_named_on_the_enable_line_is_not_started(self):
        stand_in = self._home / "bin"
        shell = self._home / "shell"

        stand_in.mkdir()
        shell.write_text(f'#!/bin/sh\nprintf %s "{stand_in}:$PATH"\n', encoding="utf-8")
        shell.chmod(0o755)
        with mock.patch.dict(os.environ, {"SHELL": str(shell), "BASH_ENV": str(shell), "ENV": str(shell)}):
            search_path = auto_install.read_login_path(make_account(self._home, "/bin/sh"))
        self.assertNotIn(str(stand_in), search_path.split(os.pathsep))

    def test_the_login_shell_starts_with_a_clean_environment(self):
        seen = {}

        def run(arguments, **options):
            seen.update(arguments=arguments, environment=options["env"])
            return subprocess.CompletedProcess(arguments, 0, f"\n{auto_install.LOGIN_PATH_MARKER}/usr/bin:/bin\n", "")

        with (
            mock.patch.dict(os.environ, {"ZDOTDIR": "/tmp/elsewhere"}),
            mock.patch.object(auto_install.subprocess, "run", run),
        ):
            auto_install.read_login_path(make_account(self._home, "/bin/zsh"))
        self.assertEqual(seen["arguments"][0], "/bin/zsh")
        self.assertEqual(set(seen["environment"]), {"HOME", "SHELL", "USER", "LOGNAME", "PATH"})
        self.assertEqual(seen["environment"]["HOME"], str(self._home))

    @unittest.skipUnless(Path("/bin/sh").exists(), "runs the login command in /bin/sh")
    def test_text_the_login_files_print_around_the_path_is_left_out(self):
        shell = self._home / "shell"

        shell.write_text('#!/bin/sh\nprintf "Welcome"\n/bin/sh -c "$3"\necho "logged out"\n', encoding="utf-8")
        shell.chmod(0o755)
        search_path = auto_install.read_login_path(make_account(self._home, str(shell)))

        self.assertEqual(search_path, auto_install.LOGIN_START_PATH)

    @unittest.skipUnless(Path("/bin/sh").exists(), "starts /bin/sh as the login shell")
    def test_a_login_shell_that_prints_no_marked_path_fails(self):
        shell = self._home / "shell"

        shell.write_text('#!/bin/sh\necho "/usr/bin:/bin"\n', encoding="utf-8")
        shell.chmod(0o755)
        with self.assertRaises(auto_install.JobError):
            auto_install.read_login_path(make_account(self._home, str(shell)))


class HiddenProcessTest(unittest.TestCase):
    """On Linux a process of this user that hides its environment counts as unknown only when it could be a run's: in
    the run's boot, started no earlier than its job process, and in its control group or one below (review of the
    code, 2026-12-07), read from a stand-in /proc."""

    BOOT = "boot-now"
    NAMESPACE = "pid:[4026531836]"
    RUN_TICKS = 50_000
    MANAGER_GROUP = "/user.slice/user-1000.slice/user@1000.service/init.scope"
    AGENT_GROUP = "/user.slice/user-1000.slice/user@1000.service/app.slice/gpg-agent.service"
    RUN_GROUP = "/user.slice/user-1000.slice/user@1000.service/app.slice/ai-config-auto-install.service"

    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self._proc = Path(self._directory.name)
        self._uid = os.getuid()
        self._place = auto_install.RunPlace(self.BOOT, self.RUN_TICKS, self.RUN_GROUP, self.NAMESPACE)
        self._boot_file = self._proc / auto_install.BOOT_ID_FILE
        self._boot_file.parent.mkdir(parents=True)
        self._boot_file.write_text(f"{self.BOOT}\n", encoding="utf-8")
        (self._proc / auto_install.PID_NAMESPACE_LINK).parent.mkdir(parents=True)
        (self._proc / auto_install.PID_NAMESPACE_LINK).symlink_to(self.NAMESPACE)
        self._add(300, ticks=10, group=self.MANAGER_GROUP, environment=None)
        self._add(400, ticks=20, group=self.MANAGER_GROUP, environment="HOME=/home/someone")

    def test_a_marked_process_is_found(self):
        self._add(500, ticks=self.RUN_TICKS + 5, group=self.RUN_GROUP, environment="AI_CONFIG_AUTO_INSTALL_RUN=x")

        self.assertEqual(self._find(), [500])

    def test_the_user_manager_and_newer_processes_of_other_groups_are_left_out(self):
        """The user manager hides its environment and stays for the whole login, so the old rule refused enable after
        every restart; key agents and other terminals start later but in groups of their own (review of the code,
        2026-12-07)."""
        self._add(500, ticks=self.RUN_TICKS + 5, group=self.AGENT_GROUP, environment=None)
        self._add(501, ticks=self.RUN_TICKS + 6, group=f"{self.RUN_GROUP}-other", environment=None)

        self.assertEqual(self._find(), [])

    def test_a_hidden_process_older_than_the_run_is_left_out(self):
        self._add(500, ticks=self.RUN_TICKS - 1, group=self.RUN_GROUP, environment=None)

        self.assertEqual(self._find(), [])

    def test_a_hidden_process_in_the_run_group_or_below_is_unknown(self):
        for pid, group in ((500, self.RUN_GROUP), (501, f"{self.RUN_GROUP}/sandbox")):
            with self.subTest(group=group):
                self._add(pid, ticks=self.RUN_TICKS, group=group, environment=None)
                self.assertIsNone(self._find())
                shutil.rmtree(self._proc / str(pid))

    def test_a_hidden_process_whose_group_cannot_be_read_is_unknown(self):
        self._add(500, ticks=self.RUN_TICKS + 5, group=None, environment=None)

        self.assertIsNone(self._find())

    def test_without_a_recorded_place_every_hidden_process_is_unknown(self):
        """An older mark, or the mark of a damaged state, keeps none of the place, so nothing is cleared by it."""
        self.assertIsNone(
            auto_install.find_marked_processes_in_proc(self._proc, auto_install.RunPlace(None, None, None, None))
        )

    def test_a_proc_of_another_pid_namespace_clears_nothing(self):
        """Inside a sandbox with its own process ids, /proc may not list the run's processes (review of the code r3,
        2026-12-07)."""
        elsewhere = auto_install.RunPlace(self.BOOT, self.RUN_TICKS, self.RUN_GROUP, "pid:[4026532000]")

        self.assertEqual(auto_install.find_settled_marked_processes(self._proc, self._place), [])
        self.assertIsNone(auto_install.find_settled_marked_processes(self._proc, elsewhere))

    def test_a_stat_or_status_that_is_there_but_cannot_be_read_is_unknown(self):
        """Only a process that has ended is left out; another failure to read clears nothing (review of the code r3,
        2026-12-07)."""
        for pid, name in ((500, "stat"), (501, "status")):
            with self.subTest(file=name):
                self._add(pid, ticks=self.RUN_TICKS + 5, group=self.RUN_GROUP, environment=None)
                (self._proc / str(pid) / name).unlink()
                (self._proc / str(pid) / name).mkdir()
                self.assertIsNone(self._find())
                shutil.rmtree(self._proc / str(pid))

    def test_a_run_of_another_boot_left_nothing(self):
        self._add(500, ticks=self.RUN_TICKS + 5, group=self.RUN_GROUP, environment="AI_CONFIG_AUTO_INSTALL_RUN=x")
        earlier = auto_install.RunPlace("boot-before", self.RUN_TICKS, self.RUN_GROUP, self.NAMESPACE)

        self.assertEqual(auto_install.find_settled_marked_processes(self._proc, earlier), [])

    def test_a_boot_that_cannot_be_read_is_not_taken_for_another(self):
        self._add(500, ticks=self.RUN_TICKS + 5, group=self.RUN_GROUP, environment=None)
        self._boot_file.unlink()
        earlier = auto_install.RunPlace("boot-before", self.RUN_TICKS, self.RUN_GROUP, self.NAMESPACE)

        with mock.patch.object(auto_install.time, "sleep"):
            self.assertIsNone(auto_install.find_settled_marked_processes(self._proc, earlier))

    def test_another_users_process_is_never_read(self):
        marked = "AI_CONFIG_AUTO_INSTALL_RUN=x"

        self._add(600, ticks=self.RUN_TICKS + 5, group=self.RUN_GROUP, environment=marked, uid=self._uid + 1)
        self._add(601, ticks=self.RUN_TICKS + 5, group=self.RUN_GROUP, environment=None, uid=self._uid + 1)
        self.assertEqual(self._find(), [])

    def test_a_hidden_process_that_has_ended_is_left_out(self):
        self._add(800, ticks=self.RUN_TICKS + 5, group=self.RUN_GROUP, environment=None, state="Z")
        self._add(801, ticks=self.RUN_TICKS + 5, group=self.RUN_GROUP, environment=None)
        (self._proc / "801" / "stat").unlink()

        self.assertEqual(self._find(), [])

    def test_a_process_that_ended_while_the_list_was_read_is_left_out(self):
        self._add(700, ticks=self.RUN_TICKS + 5, group=self.RUN_GROUP, environment="")
        (self._proc / "700" / "environ").unlink()

        self.assertEqual(self._find(), [])

    def test_an_unreadable_list_is_unknown(self):
        self.assertIsNone(auto_install.find_marked_processes_in_proc(self._proc / "missing", self._place))

    def test_a_hidden_process_that_ends_is_not_unknown_on_the_next_look(self):
        self._add(500, ticks=self.RUN_TICKS + 5, group=self.RUN_GROUP, environment=None)

        with mock.patch.object(auto_install.time, "sleep", lambda seconds: shutil.rmtree(self._proc / "500")):
            self.assertEqual(auto_install.find_settled_marked_processes(self._proc, self._place), [])

    def test_a_mark_with_missing_or_wrong_fields_reads_as_unknown(self):
        unknown = auto_install.RunPlace(None, None, None, None)
        marks = (
            None,
            {},
            {"boot": 3, "start_ticks": "5", "control_group": None, "pid_namespace": 7},
            {"start_ticks": True},
        )

        for mark in marks:
            with self.subTest(mark=mark):
                self.assertEqual(auto_install.read_run_place(mark), unknown)

    @unittest.skipUnless(Path("/proc/self/stat").exists(), "reads this system's /proc")
    def test_this_process_place_is_read_from_the_real_proc(self):
        place = auto_install.read_run_place(auto_install.describe_run_place(auto_install.PROC))
        boot = (auto_install.PROC / auto_install.BOOT_ID_FILE).read_text(encoding="utf-8").strip()

        self.assertEqual(place.boot, boot)
        self.assertGreater(place.start_ticks, 0)
        self.assertEqual(place.pid_namespace, os.readlink("/proc/self/ns/pid"))

    def _add(self, pid, ticks, group, environment, uid=None, state="S"):
        """A stand-in process; environment None makes its environment unreadable, as a hidden one's is, and group None
        leaves out its control group file."""
        folder = self._proc / str(pid)
        fields = [state, "1", *["0"] * 17, str(ticks)]

        folder.mkdir()
        (folder / "status").write_text(f"Name:\tx\nUid:\t{uid or self._uid}\t0\t0\t0\n", encoding="utf-8")
        (folder / "stat").write_text(f"{pid} (a (b) c) {' '.join(fields)}\n", encoding="utf-8")
        if group is not None:
            (folder / "cgroup").write_text(f"0::{group}\n", encoding="utf-8")
        if environment is None:
            (folder / "environ").mkdir()
        else:
            (folder / "environ").write_bytes(environment.encode() + b"\0")

    def _find(self):
        return auto_install.find_marked_processes_in_proc(self._proc, self._place)


@unittest.skipUnless(sys.platform == "darwin" or Path("/proc/self/environ").exists(), "reads /proc or ps -E")
class MarkedProcessTest(unittest.TestCase):
    """A process that carries a run's mark is found on this system by the mark alone (ps -xE -ww on macOS, which the
    pull-request check runs on a Mac, and /proc elsewhere)."""

    def test_a_marked_process_is_found_and_an_unmarked_one_is_not(self):
        marked = self._start({auto_install.RUN_VARIABLE: "marked-run"})
        unmarked = self._start({})

        with mock.patch.object(auto_install, "could_be_run_process", lambda entry, place: False):
            found = auto_install.find_job_processes(auto_install.RunPlace(None, None, None, None))
        self.assertIsNotNone(found)
        self.assertIn(marked.pid, found)
        self.assertNotIn(unmarked.pid, found)

    def _start(self, extra: dict[str, str]) -> subprocess.Popen[bytes]:
        environment = {key: value for key, value in os.environ.items() if key != auto_install.RUN_VARIABLE}
        process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            env={**environment, **extra},
            start_new_session=True,
        )

        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process


class StatusCommandTest(unittest.TestCase):
    def test_the_notice_names_the_script_the_job_runs_from(self):
        """A computer whose Claude folder is not ~/.claude runs the job from there (review of the code, 2026-12-06)."""
        script = Path(auto_install.__file__).absolute()
        home = script.parents[1]

        with mock.patch.object(auto_install.Path, "home", lambda: home):
            self.assertEqual(
                auto_install.describe_status_command(), f"자세히: python3 ~/{script.relative_to(home)} status"
            )
        with mock.patch.object(auto_install.Path, "home", lambda: Path("/elsewhere")):
            self.assertEqual(auto_install.describe_status_command(), f"자세히: python3 {script} status")


class ApproveTest(unittest.TestCase):
    """approve is how a session records the person's acceptance of a line only this computer has, since the list lies
    in the folder tools may not write (review of the code, 2026-12-07)."""

    @classmethod
    def setUpClass(cls):
        cls._install = load_script("install_approve_side", INSTALL_SCRIPT)

    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self._paths = auto_install.Paths(Path(self._directory.name))
        output = mock.patch("sys.stdout")

        output.start()
        self.addCleanup(output.stop)

    def test_new_parts_are_added_after_the_lines_already_there(self):
        self._paths.approved.parent.mkdir(parents=True)
        self._paths.approved.write_text("# kept\nhooks.SessionStart", encoding="utf-8")
        auto_install.approve(self._paths, ["mcpServers.local", " hooks.SessionStart ", "mcpServers.local"])

        self.assertEqual(
            self._paths.approved.read_text(encoding="utf-8"), "# kept\nhooks.SessionStart\nmcpServers.local\n"
        )

    def test_the_install_reads_what_approve_wrote(self):
        auto_install.approve(self._paths, ["mcpServers.local"])

        self.assertEqual(self._install.read_approved_local_only(self._paths.home), ["mcpServers.local"])
        self.assertEqual(self._install.find_approved_local_only(self._paths.home), self._paths.approved)

    def test_a_part_that_is_no_single_line_of_visible_text_is_refused(self):
        """str.splitlines, which the install reads the list with, splits at more than the newline, and a part that
        does not print would match other than the question showed it (review of the code r3, 2026-12-07)."""
        parts = ("", "  ", "a\nb", "# comment", "a\u2028e", "a\u2029e", "x\x85y", "p\x0bq", "p\x0cq", "p\x1cq", "a\tb")

        for part in (*parts, "zero\u200bwidth"):
            with self.subTest(part=part), self.assertRaises(auto_install.JobError):
                auto_install.approve(self._paths, [part])
        self.assertFalse(self._paths.approved.exists())

    def test_each_approved_part_reads_back_as_the_one_line_it_was(self):
        """The install owns how the list is read; this keeps the job's check in step with it."""
        parts = ["mcpServers.local", "  hooks.Stop  ", "로컬 전용 줄", "a # b"]

        for part in parts:
            with self.subTest(part=part):
                self._paths.approved.unlink(missing_ok=True)
                auto_install.approve(self._paths, [part])
                self.assertEqual(self._install.read_approved_local_only(self._paths.home), [part.strip()])

    def test_a_comment_line_written_by_hand_with_spaces_before_it_stays_a_comment(self):
        self._paths.approved.parent.mkdir(parents=True)
        self._paths.approved.write_text("  # kept by hand\nhooks.Stop\n", encoding="utf-8")

        self.assertEqual(self._install.read_approved_local_only(self._paths.home), ["hooks.Stop"])

    def test_the_command_takes_parts_only_with_approve(self):
        for arguments in (["approve"], ["status", "x"], ["enable", "x"]):
            with (
                self.subTest(arguments=arguments),
                mock.patch.object(sys, "argv", ["auto-install.py", *arguments]),
                mock.patch("sys.stderr"),
                self.assertRaises(SystemExit),
            ):
                auto_install.main()


def make_account(home: Path, shell: str) -> pwd.struct_passwd:
    return pwd.struct_passwd(("someone", "x", os.getuid(), os.getgid(), "", str(home), shell))


class DamagedStateTest(unittest.TestCase):
    """A state file that cannot be read, or has another format (review of the code, 2026-12-07)."""

    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self._paths = auto_install.Paths(Path(self._directory.name))
        self._paths.state.parent.mkdir(parents=True)
        self._paths.state.write_text("{not json", encoding="utf-8")

    def test_it_is_kept_aside_and_replaced_by_a_stopped_job_whose_writer_is_unknown(self):
        """So a damaged file cannot turn the job back on by itself, and a restart clears the writer it leaves
        unknown."""
        state = auto_install.read_state(self._paths.state)
        saved = json.loads(self._paths.state.read_text(encoding="utf-8"))
        kept = list(self._paths.state.parent.glob(f"{self._paths.state.name}.unreadable-*"))

        self.assertEqual(saved, state)
        self.assertEqual(saved["mode"], "stopped")
        self.assertTrue(saved["writers_unknown"])
        self.assertIn("boot", saved["writers_run"])
        self.assertEqual([notice["kind"] for notice in saved["pending_notices"]], ["stop"])
        self.assertEqual([path.read_text(encoding="utf-8") for path in kept], ["{not json"])

    @unittest.skipIf(sys.platform == "darwin", "macOS finds a run's processes by its mark")
    def test_in_the_same_boot_enable_is_told_to_wait_for_a_restart(self):
        """Without where the run lived, the user manager, which always hides its environment, counts, so only a
        restart clears it; the notice and the refusal say so (review of the code r3, 2026-12-07)."""
        state = auto_install.read_state(self._paths.state)
        place = auto_install.read_run_place(state["writers_run"])

        self.assertIn("컴퓨터를 다시 켠 뒤", state["pending_notices"][0]["text"])
        self.assertIn("after restarting", auto_install.describe_unknown_writers(place))

    def test_status_shows_it_stopped_without_writing(self):
        output = io.StringIO()

        with redirect_stdout(output), mock.patch.object(auto_install, "describe_schedule", return_value="registered"):
            auto_install.print_status(self._paths)
        self.assertIn("Mode: stopped", output.getvalue())
        self.assertEqual(self._paths.state.read_text(encoding="utf-8"), "{not json")
        self.assertEqual(sorted(path.name for path in self._paths.state.parent.iterdir()), [self._paths.state.name])


class ScheduleFilesTest(unittest.TestCase):
    def test_the_agent_runs_every_fifteen_minutes_and_at_login(self):
        paths = auto_install.Paths(Path("/Users/someone"))
        agent = auto_install.plistlib.loads(
            auto_install.make_agent(paths, ["/usr/bin/python3", "-E", "-s", "/x/job.py", "run"])
        )

        self.assertEqual(agent["StartInterval"], 900)
        self.assertTrue(agent["RunAtLoad"])
        self.assertEqual(agent["ProgramArguments"][-1], "run")
        self.assertEqual(agent["StandardOutPath"], "/Users/someone/Library/Logs/ai-config/auto-install.log")
        self.assertEqual(agent["Label"], "local.ai-config.auto-install")

    def test_both_schedules_start_the_recorded_python_isolated(self):
        paths = auto_install.Paths(Path("/home/someone"))
        environment = {"python": "/usr/bin/python3", "job": "/x/job.py"}

        with mock.patch.object(auto_install.sys, "platform", "linux"):
            service = auto_install.make_schedule_files(paths, environment)[paths.systemd / auto_install.SERVICE_FILE]
        with mock.patch.object(auto_install.sys, "platform", "darwin"):
            agent = auto_install.plistlib.loads(auto_install.make_schedule_files(paths, environment)[paths.agent])
        self.assertIn(b'ExecStart="/usr/bin/python3" "-E" "-s" "/x/job.py" "run"\n', service)
        unset = next(line for line in service.decode().splitlines() if line.startswith("UnsetEnvironment="))

        self.assertLessEqual(
            {"LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "OPENSSL_CONF", "OPENSSL_MODULES"},
            set(unset.split("=", 1)[1].split()),
        )
        self.assertEqual(agent["ProgramArguments"], ["/usr/bin/python3", "-E", "-s", "/x/job.py", "run"])

    def test_the_process_listing_finds_marked_processes_by_their_mark_alone(self):
        listing = "  101 /usr/bin/python3 x.py AI_CONFIG_AUTO_INSTALL_RUN=ab12 PATH=/bin\n  102 /bin/zsh PATH=/bin\n"

        self.assertEqual(auto_install.read_marked_pids(listing), [101])


class MacScheduleTest(unittest.TestCase):
    """On macOS the run launchd starts as it loads the agent is the first run, so it must find the job on and its lock
    free, and launchd needs the log's folder to start it (review of the code, 2026-12-17)."""

    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self._paths = auto_install.Paths(Path(self._directory.name))
        self._commands: list[list[str]] = []

    def _record(self, arguments, allow_failure=False):
        self._commands.append(list(arguments))

    def test_the_first_run_on_macos_is_the_one_launchd_starts(self):
        with (
            mock.patch.object(auto_install.sys, "platform", "darwin"),
            mock.patch.object(auto_install, "run_schedule_command", self._record),
        ):
            auto_install.start_first_run()
        self.assertEqual(self._commands, [])

    def test_loading_makes_the_log_folder_and_tries_the_bootstrap_once_more(self):
        failures = iter([True])

        def run(arguments, allow_failure=False):
            self._commands.append(list(arguments))
            if arguments[1] == "bootstrap" and next(failures, False):
                raise auto_install.JobError("bootstrap refused")

        with (
            mock.patch.object(auto_install.sys, "platform", "darwin"),
            mock.patch.object(auto_install, "run_schedule_command", run),
            mock.patch.object(auto_install.time, "sleep", lambda seconds: None),
        ):
            auto_install.load_schedule(self._paths)
        self.assertTrue(self._paths.agent_log.parent.is_dir())
        self.assertEqual([command[1] for command in self._commands], ["bootout", "bootstrap", "bootstrap", "print"])
        self.assertTrue(all(command[0] == auto_install.LAUNCHCTL_COMMAND for command in self._commands))


class JobPathTest(unittest.TestCase):
    """The schedule's PATH puts the administrator's system folders first and ~/.local/bin right after them, where the
    official claude and codex installers put those commands, before folders no guard watches, such as Homebrew's
    (master's requirement, 2026-12-17; review of the code, 2026-12-17)."""

    def test_system_folders_come_first_and_the_local_bin_is_added_once(self):
        home = Path("/Users/someone")
        fixed = "/usr/bin:/bin:/usr/sbin:/sbin:/Users/someone/.local/bin"

        self.assertEqual(
            auto_install.make_job_path("/Users/someone/.local/bin:/opt/homebrew/bin:/usr/bin:/bin", home),
            f"{fixed}:/opt/homebrew/bin",
        )
        self.assertEqual(
            auto_install.make_job_path("/opt/homebrew/bin:/usr/bin/:/opt/homebrew/bin/", home),
            f"{fixed}:/opt/homebrew/bin",
        )
        self.assertEqual(auto_install.make_job_path("", home), fixed)


class ProcessGroupTest(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "process groups")
    def test_a_grandchild_that_ignores_the_stop_request_is_ended(self):
        script = (
            "import os, signal, subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', "
            "'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True); time.sleep(60)'])\n"
            "time.sleep(60)\n"
        )
        process = subprocess.Popen(
            [sys.executable, "-c", script],
            start_new_session=True,
            stdout=subprocess.PIPE,
            text=True,
        )

        self.assertEqual(process.stdout.readline().strip(), "1")
        self.assertTrue(auto_install.end_process_group(process, 0.5))
        process.stdout.close()
        with self.assertRaises(ProcessLookupError):
            os.killpg(process.pid, 0)


def list_repository_files() -> list[str]:
    """The files Git would commit here; the commit check runs the tests on a copy of what is being committed, which is
    no repository, so there every file of that copy counts (seen 2026-12-17)."""
    if (REPOSITORY_ROOT / ".git").exists():
        listing = subprocess.run(
            ["git", "-C", str(REPOSITORY_ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout

        return list(filter(None, listing.split("\0")))
    else:
        files = (path for path in REPOSITORY_ROOT.rglob("*") if path.is_file() and "__pycache__" not in path.parts)

        return [path.relative_to(REPOSITORY_ROOT).as_posix() for path in files]


class UnattendedRunTest(unittest.TestCase):
    """This repository's real install.py, committed to a temporary remote, installs into a temporary home with
    stand-ins for the commands the setup calls, while the recorded original checkout cannot be read."""

    @classmethod
    def setUpClass(cls):
        cls._snapshot = tempfile.TemporaryDirectory()
        cls._files = Path(cls._snapshot.name)
        for name in list_repository_files():
            if (REPOSITORY_ROOT / name).is_file():
                (cls._files / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(REPOSITORY_ROOT / name, cls._files / name)

    @classmethod
    def tearDownClass(cls):
        cls._snapshot.cleanup()

    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self._root = Path(self._directory.name)
        self._home = self._root / "home"
        self._remote = self._root / "remote.git"
        self._source = self._root / "source"
        self._clone = self._root / "clone"
        self._locked = self._root / "locked"
        tools = self._root / "bin"
        self._environment = {
            "HOME": str(self._home),
            "PATH": f"{tools}{os.pathsep}/usr/bin{os.pathsep}/bin",
            "LANG": "C.UTF-8",
            **make_git_environment(self._root),
        }

        for folder in (self._home / ".claude" / ".ai-config-install", tools, self._locked):
            folder.mkdir(parents=True)
        for command in STAND_IN_COMMANDS:
            (tools / command).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (tools / command).chmod(0o755)
        for command in ("git", "python3"):
            (tools / command).symlink_to(shutil.which(command))
        shutil.copytree(self._files, self._source)
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self._remote)], check=True)
        self._git(self._source, "init", "-q", "-b", "main")
        self._commit("the installed commit")
        self._git(self._root, "clone", "-q", str(self._remote), str(self._clone))
        (self._home / ".claude" / ".ai-config-install" / "checkout").write_text(f"{self._locked}\n", encoding="utf-8")
        self._locked.chmod(0)

    def tearDown(self):
        self._locked.chmod(0o755)
        self._directory.cleanup()

    def test_installs_the_tip_and_then_finds_nothing_to_do(self):
        installed = self._install_by_hand()
        unchanged = self._run_unattended()
        tip = self._commit("a newer commit", self._add_rule_line("newer"))
        result = self._run_unattended()

        self.assertEqual(unchanged["outcome"], "unchanged")
        self.assertEqual(unchanged["installed"], installed)
        self.assertEqual(result["outcome"], "installed")
        self.assertEqual(result["check"]["verdict"], "passed")
        self.assertEqual(self._read_record(), tip)
        self.assertIn("newer", (self._home / INSTALLED_RULE).read_text(encoding="utf-8"))

    def test_a_failed_install_puts_the_installed_commit_back(self):
        installed = self._install_by_hand()
        self._commit("a commit whose install fails", self._make_failing())
        result = self._run_unattended(exit_code=4)

        self.assertEqual(result["outcome"], "rolled-back")
        self.assertEqual(result["notice"], "stop")
        self.assertEqual(self._read_record(), installed)
        self.assertNotIn("failing", (self._home / INSTALLED_RULE).read_text(encoding="utf-8"))

    def test_files_a_failed_commit_added_make_the_rollback_incomplete(self):
        self._install_by_hand()
        self._commit("a commit that adds a skill and fails", self._make_failing(add_skill=True))
        result = self._run_unattended(exit_code=4)

        self.assertEqual(result["outcome"], "rollback-incomplete")
        self.assertIn("added-by-a-failed-commit", result["text"])

    def test_a_changed_setup_is_said_once_and_never_installed_over(self):
        self._install_by_hand()
        rule = self._home / INSTALLED_RULE
        rule.write_text(rule.read_text(encoding="utf-8") + "\nedited here\n", encoding="utf-8")
        drift = self._run_unattended()
        self._commit("a newer commit", self._add_rule_line("newer"))
        result = self._run_unattended(exit_code=4)

        self.assertEqual(drift["outcome"], "drift")
        self.assertEqual(drift["notice"], "once")
        self.assertEqual(result["outcome"], "needs-person")
        self.assertIn("edited here", rule.read_text(encoding="utf-8"))
        self.assertNotIn("newer", rule.read_text(encoding="utf-8"))

    def test_a_hand_install_leaves_files_only_on_disk_out(self) -> None:
        """A file Git ignores and an edit hidden from Git passed the clean check and were installed (review,
        2026-12-17); a hand install now installs the commit from a clone."""
        ignored = self._clone / "skills" / "code-style" / "cache" / "unreviewed.md"
        hidden = self._clone / RULE_FILE
        record = self._home / ".claude" / ".ai-config-install" / "checkout"
        tip = self._git(self._clone, "rev-parse", "HEAD")

        ignored.parent.mkdir(parents=True)
        ignored.write_text("unreviewed\n", encoding="utf-8")
        self._git(self._clone, "update-index", "--skip-worktree", RULE_FILE.as_posix())
        hidden.write_text(hidden.read_text(encoding="utf-8") + "\nhidden edit\n", encoding="utf-8")
        record.write_text(f"{self._clone}\n", encoding="utf-8")
        result = self._run_installer("--apply")

        self.assertEqual(result.returncode, 0, result.stdout[-3000:])
        self.assertFalse((self._home / ".claude" / "skills" / "code-style" / "cache").exists())
        self.assertNotIn("hidden edit", (self._home / INSTALLED_RULE).read_text(encoding="utf-8"))
        self.assertEqual(self._read_record(), tip)
        self.assertEqual(Path(record.read_text(encoding="utf-8").strip()).resolve(), self._clone.resolve())

    def test_the_check_reads_the_commit_not_files_only_on_disk(self) -> None:
        """The check compared the checkout's own files after a hand install began putting the commit from a clone, so a
        file Git ignores and an edit hidden from Git showed as not installed, and an ignored folder among the scripts
        stopped the check (follow-up, 2026-12-17)."""
        record = self._home / ".claude" / ".ai-config-install" / "checkout"

        record.write_text(f"{self._clone}\n", encoding="utf-8")
        installed = self._run_installer("--apply")
        before = self._run_installer("--check=json")

        self.assertEqual(installed.returncode, 0, installed.stdout[-3000:])
        for case, add in self._list_disk_only_files():
            with self.subTest(case=case):
                add()
                after = self._run_installer("--check=json")

                self.assertEqual((after.returncode, after.stdout), (before.returncode, before.stdout), after.stderr)

    def test_the_check_lists_uncommitted_work_from_the_checkout_and_compares_the_commit(self) -> None:
        record = self._home / ".claude" / ".ai-config-install" / "checkout"
        rule = self._clone / RULE_FILE

        record.write_text(f"{self._clone}\n", encoding="utf-8")
        installed = self._run_installer("--apply")
        rule.write_text(rule.read_text(encoding="utf-8") + "\nnot committed\n", encoding="utf-8")
        result = self._run_installer("--check=json")
        entries = json.loads(result.stdout.rstrip("\n").split("\n")[-1])["differences"]

        self.assertEqual(installed.returncode, 0, installed.stdout[-3000:])
        self.assertIn({"kind": "uncommitted", "text": f"{self._clone.resolve()} has uncommitted changes"}, entries)
        self.assertFalse([entry for entry in entries if entry["kind"] in {"not-installed", "no-upstream"}], entries)

    def _list_disk_only_files(self) -> list[tuple[str, Callable[[], None]]]:
        """Each case is added on top of the ones before, the ignored folder among the scripts last, since the check
        before this fix stopped there before comparing anything (plan review, 2026-12-27)."""
        return [
            ("ignored in a skill", lambda: self._add_ignored_file(self._clone / "skills" / "code-style" / "cache")),
            ("hidden from Git", self._hide_rule_edit),
            ("ignored among the scripts", lambda: self._add_ignored_file(self._clone / "scripts" / "cache")),
        ]

    def _add_ignored_file(self, folder: Path) -> None:
        folder.mkdir(parents=True)
        (folder / "unreviewed.md").write_text("unreviewed\n", encoding="utf-8")

    def _hide_rule_edit(self) -> None:
        hidden = self._clone / RULE_FILE

        self._git(self._clone, "update-index", "--skip-worktree", RULE_FILE.as_posix())
        hidden.write_text(hidden.read_text(encoding="utf-8") + "\nhidden edit\n", encoding="utf-8")

    def test_without_a_record_nothing_is_installed(self):
        result = self._run_unattended(exit_code=4)

        self.assertEqual(result["outcome"], "needs-person")
        self.assertFalse((self._home / INSTALLED_RULE).exists())

    def test_a_record_for_another_codex_folder_installs_nothing(self):
        self._install_by_hand()
        record_path = self._home / ".ai-config-install" / "installed.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record_path.write_text(json.dumps({**record, "codex_home": str(self._root / "other")}), encoding="utf-8")
        result = self._run_unattended(exit_code=4)

        self.assertEqual(result["outcome"], "needs-person")
        self.assertIn("Codex folder", result["text"])

    def test_the_check_after_a_catch_up_runs_the_moved_commits_code(self):
        """After the session-start check moves the checkout, the check is the moved commit's own code, not the code
        this process already loaded; the moved commit here answers differently (review of the code, 2026-12-06)."""
        moved = self._commit("an installer that answers differently", self._make_answering_installer).strip()
        record = {
            "format": 1,
            "commit": moved,
            "installed_at": "2026-12-06T10:00:00+09:00",
            "claude_home": str(self._home / ".claude"),
            "codex_home": str(self._home / ".codex"),
        }

        (self._home / ".ai-config-install").mkdir()
        (self._home / ".ai-config-install" / "installed.json").write_text(json.dumps(record), encoding="utf-8")
        result = self._run_installer("--check", "--catch-up-checkout")
        head = self._git(self._clone, "rev-parse", "HEAD")

        self.assertEqual(result.returncode, 0, result.stdout[-3000:])
        self.assertIn("Checkout catch-up (caught-up)", result.stdout)
        self.assertIn("checked by the moved code ['--check']", result.stdout)
        self.assertEqual(head.strip(), moved)

    def _make_answering_installer(self, source: Path) -> None:
        script = "import sys\nprint('checked by the moved code', sys.argv[1:])\n"

        (source / "scripts" / "install.py").write_text(script, encoding="utf-8")

    def test_the_audit_sees_a_refused_read_of_the_checkout(self):
        """The detector itself: a script that tries the checkout and ignores the refusal is still caught."""
        script = self._root / "tries-the-checkout.py"
        wrapper = self._root / "audited-run.py"
        attempts = self._root / "checkout-attempts.log"

        script.write_text(
            f"import os\ntry:\n    os.listdir({str(self._locked)!r})\nexcept OSError:\n    pass\n", encoding="utf-8"
        )
        wrapper.write_text(AUDIT_WRAPPER, encoding="utf-8")
        subprocess.run([sys.executable, "-I", str(wrapper), str(self._locked), str(attempts), str(script)], check=True)
        self.assertIn("os.listdir", attempts.read_text(encoding="utf-8"))

    def _install_by_hand(self) -> str:
        result = self._run_installer("--from-upstream", "--apply", "--leave-checkout")

        self.assertEqual(result.returncode, 0, result.stdout[-2000:])
        return self._read_record()

    def _run_unattended(self, exit_code: int = 0) -> dict[str, Any]:
        self._git(self._clone, "fetch", "-q", "origin")
        self._git(self._clone, "checkout", "-q", "--detach", "origin/main")
        result = self._run_installer("--from-upstream", "--unattended", "--apply", audited=True)
        attempts = self._root / "checkout-attempts.log"

        self.assertEqual(result.returncode, exit_code, result.stdout[-3000:])
        self.assertNotIn(str(self._locked), result.stdout)
        self.assertFalse(attempts.exists(), attempts.read_text(encoding="utf-8") if attempts.exists() else "")
        return json.loads(result.stdout.strip().splitlines()[-1])

    def _run_installer(self, *options: str, audited: bool = False) -> subprocess.CompletedProcess[str]:
        script = self._clone / "scripts" / "install.py"
        wrapper = self._root / "audited-run.py"
        start = [str(wrapper), str(self._locked), str(self._root / "checkout-attempts.log")] if audited else []

        wrapper.write_text(AUDIT_WRAPPER, encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-I", *start, str(script), *options],
            capture_output=True,
            text=True,
            env=self._environment,
            cwd=self._root,
            stdin=subprocess.DEVNULL,
            check=False,
        )

    def _read_record(self) -> str:
        return json.loads((self._home / ".ai-config-install" / "installed.json").read_text(encoding="utf-8"))["commit"]

    def _commit(self, message: str, change=None) -> str:
        if change is not None:
            change(self._source)
        self._git(self._source, "add", "-A")
        self._git(self._source, "commit", "-q", "-m", message)
        self._git(self._source, "push", "-q", str(self._remote), "HEAD:main")
        return self._git(self._source, "rev-parse", "HEAD")

    def _add_rule_line(self, text: str):
        def change(folder: Path) -> None:
            rule = folder / RULE_FILE
            rule.write_text(rule.read_text(encoding="utf-8") + f"\n<!-- {text} -->\n", encoding="utf-8")

        return change

    def _make_failing(self, add_skill: bool = False):
        def change(folder: Path) -> None:
            script = folder / "scripts" / "install.py"
            script.write_text(script.read_text(encoding="utf-8").replace(ORIGINAL_MAIN, FAILING_MAIN), encoding="utf-8")
            self._add_rule_line("failing")(folder)
            if add_skill:
                (folder / ADDED_SKILL).parent.mkdir(parents=True)
                (folder / ADDED_SKILL).write_text("---\nname: added-by-a-failed-commit\ndescription: x\n---\n")

        return change

    def _git(self, folder: Path, *arguments: str) -> str:
        return run_git(folder, *arguments, environment=self._environment)


INSTALL_SCRIPT = REPOSITORY_ROOT / "scripts" / "install.py"
HOOK_SCRIPT = REPOSITORY_ROOT / "scripts" / "config-sync-hook.py"
# Runs install.py with an audit hook that writes down every attempt to open, list, enter, or run something in the
# recorded original checkout, and every install.py it starts without --leave-checkout, whether the attempt succeeds or
# not (review of the code, 2026-12-06: a refused read that the code ignores left no trace before).
AUDIT_WRAPPER = """import os, runpy, sys
LOCKED, LOG, SCRIPT = sys.argv[1:4]
EVENTS = {"open", "os.listdir", "os.scandir", "os.chdir", "os.rename", "os.remove", "os.mkdir", "subprocess.Popen", "os.posix_spawn", "os.exec"}
def mentions(value):
    if isinstance(value, (str, bytes, os.PathLike)):
        text = os.fsdecode(value)
        return text == LOCKED or text.startswith(LOCKED + os.sep)
    elif isinstance(value, (list, tuple)):
        return any(mentions(item) for item in value)
    else:
        return False
def is_install_without_leave(event, arguments):
    words = [os.fsdecode(word) for word in arguments[1] or ()] if event == "subprocess.Popen" else []
    return any(word.endswith("install.py") for word in words) and "--leave-checkout" not in words
def audit(event, arguments):
    if event in EVENTS and (mentions(arguments) or is_install_without_leave(event, arguments)):
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(event + " " + repr(arguments) + "\\n")
sys.addaudithook(audit)
sys.argv = [SCRIPT, *sys.argv[4:]]
runpy.run_path(SCRIPT, run_name="__main__")
"""
CONTRACT_FILE = REPOSITORY_ROOT / "tests" / "fixtures" / "install-contract-v1.json"
CONTRACT_V1_SHA256 = "7380f37a1bd64ef739ea574e639866e14c0163fd36ef3f8ba47835740d1c3d65"


def load_script(name: str, path: Path) -> Any:
    specification = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(specification)

    if str(path.parent) not in sys.path:
        sys.path.insert(0, str(path.parent))
    sys.modules[name] = module
    specification.loader.exec_module(module)
    return module


class ContractTest(unittest.TestCase):
    """The promises between the job, the session-start check, and an install.py of another commit stay as written."""

    @classmethod
    def setUpClass(cls):
        cls._contract = json.loads(CONTRACT_FILE.read_text(encoding="utf-8"))
        cls._install = load_script("install_contract_side", INSTALL_SCRIPT)
        cls._hook = load_script("config_sync_hook_contract_side", HOOK_SCRIPT)

    def test_the_contract_file_is_never_edited(self):
        self.assertEqual(hashlib.sha256(CONTRACT_FILE.read_bytes()).hexdigest(), CONTRACT_V1_SHA256)

    def test_the_base_branch_holds_the_same_contract(self):
        """Skipped only when the base is there and has no contract yet, or when a copy without history runs outside
        the pull-request check; the check itself fails when it cannot read the base (review of the code, 2026-12-06)."""
        base = os.environ.get("PULL_REQUEST_BASE") or f"origin/{os.environ.get('GITHUB_BASE_REF') or 'main'}"
        path = f"{base}:tests/fixtures/install-contract-v1.json"
        has_base = self._git("cat-file", "-e", f"{base}^{{commit}}").returncode == 0
        has_contract = self._git("cat-file", "-e", path).returncode == 0
        contract = self._git("show", path)

        if not has_base and os.environ.get("GITHUB_ACTIONS"):
            self.fail(f"the pull-request check could not read its base {base}")
        elif not has_base:
            self.skipTest(f"{base} is not in this copy")
        elif not has_contract:
            self.skipTest(f"{base} has no contract file yet")
        else:
            self.assertEqual(contract.returncode, 0, contract.stderr)
            self.assertEqual(contract.stdout, CONTRACT_FILE.read_bytes())

    def test_the_job_reads_the_first_versions_result_line(self):
        result = auto_install.read_run_result(f"installing\n{self._contract['samples']['result_line']}")

        self.assertIsNotNone(result)
        self.assertEqual((result.outcome, result.notice), ("installed", auto_install.Notice.NONE))
        self.assertEqual(result.check["commit"], "1" * 40)

    def test_install_py_reads_the_first_versions_record(self):
        record = self._install.make_installed_record(self._contract["samples"]["installed_record"])

        self.assertIsInstance(record, self._install.InstalledRecord)
        self.assertEqual(record.commit, "1" * 40)

    def test_the_hook_reads_the_first_versions_outputs(self):
        samples = self._contract["samples"]
        first_line = samples["session_start_output"].splitlines()[0]
        claude_home = Path(samples["installed_record"]["claude_home"])

        with tempfile.TemporaryDirectory() as directory, mock.patch("pathlib.Path.home", return_value=Path(directory)):
            (Path(directory) / ".ai-config-install" / "auto-install").mkdir(parents=True)
            (Path(directory) / ".ai-config-install" / "installed.json").write_text(
                json.dumps(samples["installed_record"]), encoding="utf-8"
            )
            (Path(directory) / ".ai-config-install" / "auto-install" / "state.json").write_text(
                json.dumps(samples["job_state"]), encoding="utf-8"
            )
            summary, stamp = self._hook._describe_installed_check(claude_home)
        self.assertIn(self._hook._CATCH_UP_LINE.match(first_line).group(1), self._hook._KNOWN_STATES)
        self.assertIn("passed", summary)
        self.assertIn("stopped for a test", summary)
        self.assertIn("2026-12-06T10:00:00+09:00", stamp)

    def test_install_py_takes_every_option_set(self):
        for name, options in self._contract["options"].items():
            with self.subTest(name=name):
                self._install.parse_options(options)

    def test_install_py_keeps_the_codes_names_and_fields(self):
        install = self._install
        resources = self._contract["resources"]
        result_line = self._contract["result_line"]
        check_json = self._contract["check_json"]
        document = install.make_result_document(install.RunResult(install.Outcome.INSTALLED, "x"))

        self.assertEqual(install.EXIT_DIFFERENCES_FOUND, self._contract["exit_codes"]["check"]["differences"])
        self.assertEqual(install.EXIT_INSTALL_LOCKED, self._contract["exit_codes"]["check"]["install_running"])
        self.assertEqual(
            {notice.value: code for notice, code in install.EXIT_BY_NOTICE.items()},
            self._contract["exit_codes"]["scheduled_run"],
        )
        self.assertEqual(install.RESULT_FORMAT, result_line["format"])
        self.assertLessEqual(set(result_line["fields"]), set(document))
        self.assertEqual({notice.value for notice in install.Notice}, set(result_line["notices"]))
        self.assertEqual(install.FAILING_KINDS, frozenset(check_json["failing_kinds"]))
        self.assertLessEqual(set(check_json["passing_kinds"] + check_json["checkout_kinds"]), install.KNOWN_KINDS)
        self.assertLessEqual(
            set(self._contract["catch_up_line"]["states"]),
            {state.value for state in install.CheckoutState},
        )
        self.assertEqual(install.INSTALL_LOCK_VARIABLE, resources["install_lock_variable"])
        self.assertEqual(install.AUTO_INSTALL_RUN_VARIABLE, resources["run_variable"])
        self.assertEqual(
            f"~/{install.STATE_DIRECTORY}/{install.INSTALL_LOCK_FILE}",
            resources["install_lock"],
        )
        self.assertEqual(
            f"~/{install.STATE_DIRECTORY}/{install.INSTALLED_RECORD_FILE}",
            resources["installed_record"],
        )
        self.assertEqual(install.INSTALLED_RECORD_FORMAT, resources["installed_record_fields"]["format"])
        self.assertEqual(install.INTEGRATION_LOCK_FILE, resources["merge_lock"])

    def test_the_catch_up_line_matches_its_pattern(self):
        output = io.StringIO()

        with redirect_stdout(output):
            self._install.print_checkout_move(
                self._install.CheckoutMove(self._install.CheckoutState.APART, "Left it."),
            )
        self.assertRegex(output.getvalue(), self._contract["catch_up_line"]["pattern"])

    def test_the_catch_up_line_comes_first_in_either_check(self):
        """The session-start hook reads the checkout's state from the check's first line only (review of the code,
        2026-12-07)."""
        install = self._install
        options = install.parse_options(["--check", "--catch-up-checkout"])
        moved = install.CheckoutMove(install.CheckoutState.CAUGHT_UP, "Moved it.")
        left = install.CheckoutMove(install.CheckoutState.APART, "Left it.")
        step = install.StepResult(7, False, "Differences:\n  - x\n")
        installer = mock.MagicMock()
        moved_output = io.StringIO()
        copy_output = io.StringIO()
        here_output = io.StringIO()

        installer.return_value.check.return_value = {heading: ["x"] for heading in install.KIND_HEADINGS.values()}
        with redirect_stdout(moved_output), mock.patch.object(install, "run_step", return_value=step):
            install.run_child_check(COPY_FOLDER, STUB_COMMIT, options, 1.0, moved, None)
        with redirect_stdout(copy_output), mock.patch.object(install, "run_step", return_value=step):
            install.run_child_check(COPY_FOLDER, STUB_COMMIT, options, 1.0, left, None)
        with redirect_stdout(here_output), mock.patch.object(install, "Installer", installer):
            install.check_here(mock.sentinel.platform, options, left, [])
        for output in (moved_output, copy_output, here_output):
            with self.subTest(first=output.getvalue().splitlines()[0]):
                self.assertRegex(output.getvalue().splitlines()[0], self._contract["catch_up_line"]["pattern"])

    def test_another_checks_json_gets_the_catch_up_and_keeps_its_channels(self) -> None:
        install = self._install
        options = install.parse_options(["--check=json", "--catch-up-checkout"])
        left = install.CheckoutMove(install.CheckoutState.APART, "Left it.")
        answer_line = json.dumps({"differences": [{"kind": "local-only", "text": SEPARATED_TEXT}]}, ensure_ascii=False)
        step = install.StepResult(7, False, f"a line\n{answer_line}\n", errors="a warning")
        output = io.StringIO()
        errors = io.StringIO()
        answer = mock.patch.object(install, "run_step", return_value=step)

        with redirect_stdout(output), redirect_stderr(errors), answer:
            code = install.run_child_check(COPY_FOLDER, STUB_COMMIT, options, 1.0, left, None)
        lines = output.getvalue().split("\n")
        document = json.loads(lines[1])

        self.assertEqual(code, 7)
        self.assertEqual(lines[0], "a line")
        self.assertEqual(document["checkout"], {"state": "apart", "text": "Left it."})
        self.assertEqual(document["differences"][0]["text"], SEPARATED_TEXT)
        self.assertEqual(errors.getvalue(), "a warning\n")

    def _git(self, *arguments: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(["git", "-C", str(REPOSITORY_ROOT), *arguments], capture_output=True, check=False)

    def test_the_job_keeps_its_side(self):
        resources = self._contract["resources"]
        paths = auto_install.Paths(Path("/home/someone"))
        arguments = auto_install.make_installer_arguments(paths)

        self.assertEqual(arguments[4:], self._contract["options"]["scheduled_run"])
        self.assertEqual(
            {notice.value for notice in auto_install.Notice}, set(self._contract["result_line"]["notices"])
        )
        self.assertEqual(auto_install.RUN_VARIABLE, resources["run_variable"])
        self.assertEqual(f"~/{paths.state.relative_to(paths.home)}", resources["job_state"])
        self.assertEqual(f"~/{paths.installed_record.relative_to(paths.home)}", resources["installed_record"])

    def test_the_session_start_check_keeps_its_side(self):
        hook = self._hook

        self.assertEqual([hook._CHECK_FLAG, hook._CATCH_UP_FLAG], self._contract["options"]["session_start"])
        self.assertEqual(hook._EXIT_INSTALL_LOCKED, self._contract["exit_codes"]["check"]["install_running"])
        self.assertEqual(hook._EXIT_USAGE, self._contract["exit_codes"]["unknown_option"])
        self.assertEqual(hook._CATCH_UP_LINE.pattern, self._contract["catch_up_line"]["pattern"])
        self.assertEqual(f"~/{hook._JOB_STATE.as_posix()}", self._contract["resources"]["job_state"])


if __name__ == "__main__":
    unittest.main()
