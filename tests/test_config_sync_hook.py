#!/usr/bin/env python3
"""Tests for scripts/config-sync-hook.py.

Each test runs the hook as Claude Code would, against a temporary Claude
folder and a stand-in checkout whose install.py prints a fixed report and
exits with a fixed code, so nothing on this computer is read or changed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import load_script

config_sync_hook = load_script("config-sync-hook")
REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = REPOSITORY_ROOT / "scripts" / "config-sync-hook.py"
REPORT = "Only on this computer:\n  - settings.json: extraKnownMarketplaces.added-here"
DIFFERENCES_FOUND = 7
DAY_SECONDS = 24 * 60 * 60
CHECK_SECONDS_LEFT = 25
SESSION_START = {"hook_event_name": "SessionStart", "source": "startup"}
NOTICE_TAG = "[CONFIG SYNC]"
STAND_IN_SCRIPT = """import sys
print({report!r})
sys.exit({code})
"""
# An install.py from before --catch-up-checkout, which argparse refuses, so the hook checks again without it.
OLD_STAND_IN_SCRIPT = """import sys
if "--catch-up-checkout" in sys.argv:
    print("install.py: error: unrecognized arguments: --catch-up-checkout", file=sys.stderr)
    sys.exit(2)
print({report!r})
sys.exit(7)
"""
LEFT_LINE = "Checkout catch-up (left): Left /checkout at abc1234: it has uncommitted changes."
CAUGHT_UP_LINE = "Checkout catch-up (caught-up): fast-forward /checkout to abc1234, the commit installed"
INSTALL_LOCKED = 8
JOB_CHECK = {"commit": "a" * 40, "at": "2026-12-06T10:00:00+09:00", "verdict": "passed", "lines": []}


class ConfigSyncHookTest(unittest.TestCase):
    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        root = Path(self._directory.name)
        self._claude_home = root / "claude"
        self._checkout = root / "checkout"

        self._home = root / "home"
        (self._checkout / "scripts").mkdir(parents=True)
        (self._home / ".ai-config-install" / "auto-install").mkdir(parents=True)
        (self._claude_home / ".ai-config-install").mkdir(parents=True)
        (self._claude_home / ".ai-config-install" / "checkout").write_text(f"{self._checkout}\n", encoding="utf-8")

    def tearDown(self):
        self._directory.cleanup()

    def test_differences_become_session_context(self):
        self._write_stand_in(DIFFERENCES_FOUND)
        output = json.loads(self._run_hook())

        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("[CONFIG SYNC]", output["hookSpecificOutput"]["additionalContext"])
        self.assertIn("added-here", output["hookSpecificOutput"]["additionalContext"])

    def test_same_report_is_not_repeated_within_a_day(self):
        self._write_stand_in(DIFFERENCES_FOUND)

        self.assertTrue(self._run_hook())
        self.assertEqual(self._run_hook(), "")

    def test_changed_report_is_shown_again(self):
        self._write_stand_in(DIFFERENCES_FOUND)
        self._run_hook()
        self._write_stand_in(DIFFERENCES_FOUND, REPORT + " and more")

        self.assertTrue(self._run_hook())

    def test_same_report_repeats_after_a_day(self):
        self._write_stand_in(DIFFERENCES_FOUND)
        self._run_hook()
        self._shift_last_notice(-DAY_SECONDS - 1)

        self.assertTrue(self._run_hook())

    def test_same_report_repeats_when_shown_a_day_ahead_of_the_clock(self) -> None:
        """A notice shown over a day ahead of the clock repeats instead of staying muted."""
        self._write_stand_in(DIFFERENCES_FOUND)
        self._run_hook()
        self._shift_last_notice(DAY_SECONDS + 60)

        self.assertTrue(self._run_hook())

    def test_same_report_stays_muted_when_shown_a_little_ahead_of_the_clock(self) -> None:
        """A notice stamped minutes ahead, as before a small step back, still counts as shown within the day."""
        self._write_stand_in(DIFFERENCES_FOUND)
        self._run_hook()
        self._shift_last_notice(600)

        self.assertEqual(self._run_hook(), "")

    def test_unreadable_record_does_not_silence_the_notice(self):
        self._write_stand_in(DIFFERENCES_FOUND)
        (self._claude_home / ".ai-config-install" / "last-notice.json").write_text("{half", encoding="utf-8")

        self.assertTrue(self._run_hook())

    def test_matching_computer_adds_nothing(self):
        self._write_stand_in(0)

        self.assertEqual(self._run_hook(), "")

    def test_failed_check_is_reported(self):
        self._write_stand_in(3)
        context = json.loads(self._run_hook())["hookSpecificOutput"]["additionalContext"]

        self.assertIn("could not run", context)
        self.assertIn("exit code 3", context)

    def test_recorded_checkout_without_install_script_is_reported(self):
        context = json.loads(self._run_hook())["hookSpecificOutput"]["additionalContext"]

        self.assertIn("could not run", context)
        self.assertIn("has no scripts/install.py", context)

    def test_unknown_checkout_adds_nothing(self):
        (self._claude_home / ".ai-config-install" / "checkout").unlink()

        self.assertEqual(self._run_hook(), "")

    def test_any_hook_input_gets_the_same_notice(self) -> None:
        """The check reads no hook input, so a start that sends none, or input it could not read, still gets it."""
        record = self._claude_home / ".ai-config-install" / "last-notice.json"

        self._write_stand_in(DIFFERENCES_FOUND)
        for stdin in ("", "not json", "[]", json.dumps(SESSION_START)):
            with self.subTest(stdin=stdin):
                record.unlink(missing_ok=True)
                result = self._run(stdin)

                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertIn(NOTICE_TAG, json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"])

    def test_a_notice_whose_record_cannot_be_written_is_still_shown(self) -> None:
        """The notice is printed before it is recorded, so a record that fails cannot mark an unshown notice shown."""
        (self._claude_home / ".ai-config-install" / "last-notice.json").mkdir()
        self._write_stand_in(DIFFERENCES_FOUND)
        result = self._run(json.dumps(SESSION_START))

        self.assertEqual(result.returncode, 0)
        self.assertIn(NOTICE_TAG, json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"])
        self.assertIn("config-sync-hook: ", result.stderr)

    def test_a_checkout_left_behind_shows_the_scheduled_check(self):
        self._write_job_state("on", JOB_CHECK)
        self._write_stand_in(DIFFERENCES_FOUND, f"{LEFT_LINE}\n{REPORT}")
        context = json.loads(self._run_hook())["hookSpecificOutput"]["additionalContext"]

        self.assertIn("uncommitted changes", context)
        self.assertIn("scheduled install's last check of the installed commit aaaaaaaaaaaa: passed", context)
        self.assertIn("2026-12-06T10:00:00+09:00", context)

    def test_a_later_check_time_alone_is_not_a_new_notice(self):
        self._write_job_state("on", JOB_CHECK)
        self._write_stand_in(DIFFERENCES_FOUND, f"{LEFT_LINE}\n{REPORT}")
        self.assertTrue(self._run_hook())
        self._write_job_state("on", {**JOB_CHECK, "at": "2026-12-06T10:15:00+09:00"})

        self.assertEqual(self._run_hook(), "")

    def test_a_checkout_left_behind_is_said_even_when_the_check_found_nothing(self):
        self._write_stand_in(0, LEFT_LINE)
        context = json.loads(self._run_hook())["hookSpecificOutput"]["additionalContext"]

        self.assertIn("not at the commit installed", context)
        self.assertIn("No scheduled install has checked the installed commit", context)

    def test_a_checkout_brought_up_with_nothing_found_adds_nothing(self):
        self._write_stand_in(0, CAUGHT_UP_LINE)

        self.assertEqual(self._run_hook(), "")

    def test_a_check_skipped_for_a_running_install_says_so(self):
        self._write_stand_in(INSTALL_LOCKED, "An install is running.")
        context = json.loads(self._run_hook())["hookSpecificOutput"]["additionalContext"]

        self.assertIn("An install was running", context)

    def test_an_older_installer_is_checked_without_the_catch_up(self):
        script = OLD_STAND_IN_SCRIPT.format(report=REPORT)

        (self._checkout / "scripts" / "install.py").write_text(script, encoding="utf-8")
        context = json.loads(self._run_hook())["hookSpecificOutput"]["additionalContext"]

        self.assertIn("added-here", context)
        self.assertIn("does not know --catch-up-checkout", context)

    def test_a_stopped_job_shows_its_check_and_why_it_stopped(self):
        self._write_job_state("stopped", JOB_CHECK, stop_reason="설치 도구의 결과를 믿을 수 없어")
        self._write_stand_in(0, LEFT_LINE)
        context = json.loads(self._run_hook())["hookSpecificOutput"]["additionalContext"]

        self.assertIn("last check of the installed commit aaaaaaaaaaaa: passed", context)
        self.assertIn("The scheduled install is stopped: 설치 도구의 결과를 믿을 수 없어", context)

    def test_a_check_of_an_earlier_install_is_not_shown_as_the_current_one(self):
        """After an install by hand, the job's last check is of the commit before it (review of the code,
        2026-12-06)."""
        self._write_job_state("on", JOB_CHECK)
        self._write_installed_record("b" * 40)
        self._write_stand_in(0, LEFT_LINE)
        context = json.loads(self._run_hook())["hookSpecificOutput"]["additionalContext"]

        self.assertIn("last checked aaaaaaaaaaaa, not the commit installed now (bbbbbbbbbbbb)", context)
        self.assertNotIn(": passed", context)

    def test_a_job_for_another_claude_folder_is_not_used(self):
        self._write_job_state("on", JOB_CHECK)
        self._write_installed_record("a" * 40, self._home / "other-claude")
        state_path = self._home / ".ai-config-install" / "auto-install" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))

        state["environment"]["claude_home"] = str(self._home / "other-claude")
        state_path.write_text(json.dumps(state), encoding="utf-8")
        self._write_stand_in(0, LEFT_LINE)
        context = json.loads(self._run_hook())["hookSpecificOutput"]["additionalContext"]

        self.assertIn("No scheduled install has checked the installed commit", context)

    def test_differences_against_a_checkout_left_behind_come_after_the_installed_check(self):
        """A long comparison with the checkout's older files is cut at the end, so the installed check comes first
        and is never cut (review of the code, 2026-12-06)."""
        long_report = "\n".join(f"  - file-{index}.md: differs" for index in range(400))

        self._write_job_state("on", JOB_CHECK)
        self._write_stand_in(DIFFERENCES_FOUND, f"{LEFT_LINE}\n{long_report}")
        context = json.loads(self._run_hook())["hookSpecificOutput"]["additionalContext"]

        self.assertIn("not at the commit installed", context)
        self.assertLess(context.index("last check of the installed commit"), context.index("file-0.md"))
        self.assertIn("need not mean the installed setup is wrong", context)

    def test_an_unknown_catch_up_state_is_read_as_not_at_the_installed_commit(self):
        self._write_stand_in(0, "Checkout catch-up (moved-elsewhere): Something new.")
        context = json.loads(self._run_hook())["hookSpecificOutput"]["additionalContext"]

        self.assertIn("not at the commit installed", context)
        self.assertIn("Something new.", context)

    def test_a_checkout_ahead_shows_differences_with_the_installed_check(self):
        self._write_job_state("on", JOB_CHECK)
        self._write_stand_in(DIFFERENCES_FOUND, f"Checkout catch-up (ahead): Left it ahead.\n{REPORT}")
        context = json.loads(self._run_hook())["hookSpecificOutput"]["additionalContext"]

        self.assertIn("Left it ahead.", context)
        self.assertIn("last check of the installed commit aaaaaaaaaaaa", context)
        self.assertIn("added-here", context)

    def test_an_older_installer_that_found_nothing_still_says_the_checkout_was_not_brought_up(self):
        script = OLD_STAND_IN_SCRIPT.format(report="").replace("sys.exit(7)", "sys.exit(0)")

        (self._checkout / "scripts" / "install.py").write_text(script, encoding="utf-8")
        context = json.loads(self._run_hook())["hookSpecificOutput"]["additionalContext"]

        self.assertIn("does not know --catch-up-checkout", context)

    def _write_job_state(self, mode: str, check: dict, **fields: Any) -> None:
        """The job's state for this Claude folder, with the installed record naming the commit it checked."""
        environment = {"claude_home": str(self._claude_home)}
        state = {"format": 1, "mode": mode, "check": check, "environment": environment, **fields}
        path = self._home / ".ai-config-install" / "auto-install" / "state.json"

        path.write_text(json.dumps(state), encoding="utf-8")
        self._write_installed_record(check["commit"])

    def _write_installed_record(self, commit: str, claude_home: Path | None = None) -> None:
        record = {"format": 1, "commit": commit, "claude_home": str(claude_home or self._claude_home)}

        (self._home / ".ai-config-install" / "installed.json").write_text(json.dumps(record), encoding="utf-8")

    def _shift_last_notice(self, seconds: float) -> None:
        """Move the time the last notice was shown by `seconds`, as a clock that ran on or stepped back would."""
        record = self._claude_home / ".ai-config-install" / "last-notice.json"
        previous = json.loads(record.read_text(encoding="utf-8"))

        record.write_text(json.dumps({**previous, "shown_at": previous["shown_at"] + seconds}), encoding="utf-8")

    def _write_stand_in(self, code: int, report: str = REPORT) -> None:
        script = STAND_IN_SCRIPT.format(report=report, code=code)

        (self._checkout / "scripts" / "install.py").write_text(script, encoding="utf-8")

    def _run_hook(self) -> str:
        result = self._run(None)

        result.check_returncode()
        return result.stdout.strip()

    def _run(self, stdin: str | None) -> subprocess.CompletedProcess[str]:
        """Run the hook with `stdin` as its input, or with the test's own input for None."""
        environment = {**os.environ, "CLAUDE_CONFIG_DIR": str(self._claude_home), "HOME": str(self._home)}

        return subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=environment,
            check=False,
        )


class InstallCheckRunnerTest(unittest.TestCase):
    """The hook ends the install check's whole group, so no command the check started outlives it."""

    def test_the_install_check_runs_as_a_script_whose_group_is_ended_whole(self) -> None:
        finished = subprocess.CompletedProcess(["install.py"], 0, "", "")

        with mock.patch.object(config_sync_hook, "run_group_within", return_value=finished) as run_group_within:
            config_sync_hook._run_install_check(Path("/nowhere"), ["--check"], time.monotonic() + CHECK_SECONDS_LEFT)
        run_group_within.assert_called_once()


if __name__ == "__main__":
    unittest.main()
