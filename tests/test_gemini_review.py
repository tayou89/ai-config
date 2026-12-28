"""Tests for the Gemini reviewer: limits, the reviewer agent, the deny list, the command, reading the answer, and the
runner's Gemini path end to end with `agy` and Git answered by a stand-in."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "skills" / "outside-review"))

import gemini_review as gemini
from secret_fakes import CAPTURE_ADDRESS, CAPTURE_ID, FAKE, STORE_PHONE, make_phone
from test_outside_review_run import open_on_full_disk, runner

AGENT_SOURCE = ROOT / "gemini" / "config" / "agents" / f"{gemini.AGENT}.md"
USAGE = (
    "Gemini Models\tWeekly Limit Remaining\t98%\t2026-12-14T09:41:50Z\n"
    "Gemini Models\tFive Hour Limit Remaining\t92%\t2026-12-07T14:41:50Z\n"
    "Claude and GPT models\tWeekly Limit Remaining\t100%\t1970-01-01T00:00:00Z\n"
)
SECRET_LINE = "API_KEY=FAKEKEY0123456789ABCDEF0123456789\n"
ENV_NAME = "." + "env"
FAKE_PID = 4242
MISSING_FOLDER = "/nonexistent-outside-review-test-folder"
INSTALL_SCRIPT = ROOT / "scripts" / "install.py"
INSTALL_MODULE = "install_for_review_test"
SHARED_DROP_FOLDER = "/tmp"


def result_line(status: object, response: object, denied: list[object] | None = None) -> str:
    result: dict[str, object] = {"status": status, "response": response}

    if denied is not None:
        result["denied_actions"] = denied
    return json.dumps({"event": "result", "result": result})


def refused_read_line(path: str) -> str:
    step = {"state": "ERROR", "tool_name": "read_file", "tool_info": {"parameters": {"Path": path}}}

    return json.dumps({"event": "step_update", "step_update": step})


def make_repository(folder: Path) -> None:
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    (folder / "app.py").write_text("print(1)\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(folder), "add", "app.py"], check=True)
    subprocess.run(
        ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"],
        check=True,
    )


def load_install() -> Any:
    """Registered before it runs, since its data classes look their module up while they are made."""
    specification = importlib.util.spec_from_file_location(INSTALL_MODULE, INSTALL_SCRIPT)

    if specification and specification.loader:
        module = importlib.util.module_from_spec(specification)

        sys.modules[INSTALL_MODULE] = module
        specification.loader.exec_module(module)
        return module
    else:
        raise ImportError(f"cannot load {INSTALL_SCRIPT}")


def deny_without_stores(folders: list[Path], used: list[str] | None = None) -> list[str]:
    with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.multiple(
        gemini, EXTRA_DENIED=(), PERSONAL_FOLDERS=(), CLAUDE_HOME=MISSING_FOLDER
    ):
        return gemini.list_denied_paths(folders, used)


def held_scan(release: threading.Event) -> Callable[[list[Path], list[str] | None, Any], list[str]]:
    """A scan that names its first folder and then waits, as one held by a file that never answers."""

    def hold(folders: list[Path], used: list[str] | None, progress: Any) -> list[str]:
        progress.folder = str(folders[0])
        release.wait(30)
        return []

    return hold


def commit_all(folder: Path) -> None:
    subprocess.run(["git", "-C", str(folder), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "y"],
        check=True,
    )


def deny_beside_store(store: Path, folders: list[Path], used: list[str] | None = None) -> list[str]:
    """The refusals with one folder refused whole, as the conversation records are, and no other store."""
    with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.multiple(
        gemini, EXTRA_DENIED=(str(store),), PERSONAL_FOLDERS=(), CLAUDE_HOME=MISSING_FOLDER
    ):
        return gemini.list_denied_paths(folders, used)


class LimitsTest(unittest.TestCase):
    def test_usage_rows_become_limits(self) -> None:
        limits = gemini.parse_limits(USAGE)

        self.assertEqual(limits, gemini.Limits(92, "2026-12-07T14:41:50Z", 98, "2026-12-14T09:41:50Z"))

    def test_missing_gemini_rows_or_odd_digits_read_as_unknown(self) -> None:
        self.assertIsNone(gemini.parse_limits("Claude and GPT models\tWeekly Limit Remaining\t100%\tx\n"))
        self.assertIsNone(gemini.parse_limits(USAGE.replace("92%", "\u00b2%")))

    def test_low_five_hour_share_refuses_with_its_reset(self) -> None:
        expected = "at 9% until 2026-12-07T14:41:50Z, under the 10% a start needs (reviews already running here: 0); "

        with self.assertRaisesRegex(gemini.GeminiRefusal, re.escape(expected + gemini.FALLBACK_STEP)):
            gemini.check_limits(gemini.Limits(9, "2026-12-07T14:41:50Z", 50, "w"))

    def test_used_up_week_refuses(self) -> None:
        expected = "weekly share is at 0% until w, under the 1% a start needs (reviews already running here: 0); "

        with self.assertRaisesRegex(gemini.GeminiRefusal, re.escape(expected + gemini.FALLBACK_STEP)):
            gemini.check_limits(gemini.Limits(80, "f", 0, "w"))

    def test_floors_rise_with_each_review_already_running(self) -> None:
        gemini.check_limits(gemini.Limits(20, "f", 4, "w"), running=1)
        with self.assertRaisesRegex(
            gemini.GeminiRefusal,
            re.escape("under the 20% a start needs (reviews already running here: 1)"),
        ):
            gemini.check_limits(gemini.Limits(19, "f", 50, "w"), running=1)
        with self.assertRaisesRegex(
            gemini.GeminiRefusal,
            re.escape("under the 4% a start needs (reviews already running here: 1)"),
        ):
            gemini.check_limits(gemini.Limits(80, "f", 3, "w"), running=1)

    def test_unreadable_limits_refuse(self) -> None:
        with self.assertRaisesRegex(
            gemini.GeminiRefusal,
            re.escape("could not be read (not signed in, or agy is missing); " + gemini.FALLBACK_STEP),
        ):
            gemini.check_limits(None)

    def test_enough_share_passes(self) -> None:
        gemini.check_limits(gemini.Limits(10, "f", 1, "w"))

    def test_missing_program_reads_as_unknown(self) -> None:
        with mock.patch.object(subprocess, "run", side_effect=FileNotFoundError("agy")):
            self.assertIsNone(gemini.read_limits())


class PaceTest(unittest.TestCase):
    now = datetime(2026, 12, 22, 9, 41, 50, tzinfo=timezone.utc)

    def test_the_pace_compares_the_share_used_with_the_week_gone(self) -> None:
        pace = gemini.find_pace(gemini.Limits(50, "f", 70, "2026-12-28T09:41:50Z"), self.now)

        self.assertEqual(pace, gemini.Pace(30, 14, "2026-12-28T09:41:50Z"))
        self.assertTrue(pace is not None and pace.is_ahead())

    def test_ten_points_ahead_is_still_on_pace(self) -> None:
        on_pace = gemini.find_pace(gemini.Limits(50, "f", 76, "2026-12-28T09:41:50Z"), self.now)

        self.assertFalse(on_pace is None or on_pace.is_ahead())

    def test_an_unknown_share_or_reset_time_gives_no_pace(self) -> None:
        self.assertIsNone(gemini.find_pace(None, self.now))
        self.assertIsNone(gemini.find_pace(gemini.Limits(50, "f", 70, "w"), self.now))
        self.assertIsNone(gemini.find_pace(gemini.Limits(50, "f", 70, "2026-12-28T09:41:50"), self.now))

    def test_a_reset_already_past_counts_the_week_as_gone(self) -> None:
        pace = gemini.find_pace(gemini.Limits(50, "f", 2, "2026-12-14T09:41:50Z"), self.now)

        self.assertEqual(pace, gemini.Pace(98, 100, "2026-12-14T09:41:50Z"))

    def test_carbon_ahead_of_pace_refuses_with_the_reset_and_the_fallback(self) -> None:
        pace = gemini.Pace(30, 14, "2026-12-28T09:41:50Z")

        with self.assertRaisesRegex(
            gemini.GeminiRefusal, "30% used with 14% of the week gone.*2026-12-28T09:41:50Z.*same-family"
        ):
            gemini.check_carbon_pace(pace, gemini.CARBON_MODEL, "Review /a/x.py")
        for placeholder in ("<reason>", "`<the user's words>`", "the user said <their words>"):
            with self.assertRaises(gemini.PaceRefusal):
                gemini.check_carbon_pace(pace, gemini.CARBON_MODEL, f"Carbon past pace: {placeholder}\nReview /a/x.py")
        gemini.check_carbon_pace(pace, gemini.CARBON_MODEL, "Carbon past pace: the user asked at 10:02\nReview /a/x.py")
        gemini.check_carbon_pace(pace, gemini.MODEL, "Review /a/x.py")
        gemini.check_carbon_pace(gemini.Pace(20, 14, "r"), gemini.CARBON_MODEL, "Review /a/x.py")
        gemini.check_carbon_pace(None, gemini.CARBON_MODEL, "Review /a/x.py")

    def test_neon_ahead_of_pace_starts_with_a_warning_that_names_what_to_do(self) -> None:
        pace = gemini.find_pace(gemini.Limits(50, "f", 70, "2026-12-28T09:41:50Z"), self.now)

        with redirect_stderr(io.StringIO()) as errors:
            gemini.warn_pace(pace, gemini.MODEL)
        self.assertIn("Warning: Gemini's weekly share is 30% used with 14% of the week gone", errors.getvalue())
        self.assertIn("the week resets at 2026-12-28T09:41:50Z", errors.getvalue())
        self.assertIn("tell your project's master", errors.getvalue())
        with redirect_stderr(io.StringIO()) as errors:
            gemini.warn_pace(pace, gemini.CARBON_MODEL)
            gemini.warn_pace(gemini.Pace(20, 14, "r"), gemini.MODEL)
        self.assertEqual(errors.getvalue(), "")

    def test_an_unknown_pace_is_said_and_never_refuses(self) -> None:
        with redirect_stderr(io.StringIO()) as errors:
            gemini.check_carbon_pace(None, gemini.CARBON_MODEL, "Review /a/x.py")
            gemini.warn_pace(None, gemini.CARBON_MODEL)
        self.assertIn("the week's pace could not be judged", errors.getvalue())

    def test_the_stream_gives_each_finished_step_s_tokens_and_reads(self) -> None:
        steps = [
            {"state": "DONE", "step_type": "agent_response", "usage": {"input_tokens": 100, "output_tokens": 7}},
            {"state": "DONE", "tool_name": "read_file", "usage": {"input_tokens": 5, "cache_read_tokens": 40}},
            {"state": "ACTIVE", "tool_name": "read_file", "usage": {"input_tokens": 1000}},
            {"state": "DONE", "usage": {"thinking_tokens": 3, "output_tokens": True, "input_tokens": "9"}},
        ]
        stream = [json.dumps({"event": "step_update", "step_update": step}) for step in steps]
        outcome = gemini.read_outcome([*stream, result_line("SUCCESS", "ok")], 0)

        self.assertEqual(outcome.usage, gemini.TokenUsage(105, 40, 7, 3, 1))

    def test_the_result_event_s_totals_win_over_the_steps(self) -> None:
        step = {"state": "DONE", "tool_name": "read_file", "usage": {"input_tokens": 5}}
        totals = {"input_tokens": 50, "cache_read_tokens": 8, "output_tokens": 9, "thinking_tokens": 2}
        result = json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok", "usage": totals}})
        outcome = gemini.read_outcome([json.dumps({"event": "step_update", "step_update": step}), result], 0)

        self.assertEqual(outcome.usage, gemini.TokenUsage(50, 8, 9, 2, 1))

    def test_a_ledger_write_that_fails_warns_and_goes_on(self) -> None:
        result = gemini.LedgerResult.ANSWERED
        entry = gemini.LedgerEntry("x", gemini.MODEL, "s", "e", 0, result, None, None, gemini.TokenUsage())

        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / gemini.LEDGER_FILE).mkdir(parents=True)
            with redirect_stderr(io.StringIO()) as errors:
                gemini.record_review(Path(folder), entry)
        self.assertIn("the review ledger could not be written", errors.getvalue())


class LimitsScriptTest(unittest.TestCase):
    script = ROOT / "skills" / "outside-review" / "gemini-limits.py"

    def test_unknown_share_prints_known_false_with_the_model_and_running_reviews(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            printed = self._run_script({"PATH": folder, "HOME": folder})

        self.assertEqual(
            json.loads(printed),
            {
                "known": False,
                "model": "gemini-4-neon",
                "effort": "xhigh",
                "running_reviews": 0,
                "running": [],
                "five_hour_floor": 10,
                "weekly_floor": 1,
            },
        )

    def test_running_only_counts_slots_without_asking_agy(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            slot = gemini.take_review_slot(Path(folder), "plan")
            printed = self._run_script({"PATH": folder, "HOME": folder}, "--running-only")
            slot.close()

        self.assertEqual(json.loads(printed)["running_reviews"], 1)
        self.assertTrue(json.loads(printed)["running"][0].startswith("plan since "))
        self.assertNotIn("known", json.loads(printed))

    def test_read_share_prints_its_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / gemini.PROGRAM
            usage = Path(folder) / "usage.txt"
            usage.write_text(USAGE, encoding="utf-8")
            program.write_text(f"#!/bin/sh\ncat '{usage}'\n", encoding="utf-8")
            program.chmod(0o755)
            printed = self._run_script({"PATH": f"{folder}:/usr/bin:/bin"})

        self.assertEqual(json.loads(printed)["five_hour_percent"], 92)
        self.assertTrue(json.loads(printed)["known"])

    def test_read_share_prints_the_pace(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / gemini.PROGRAM
            usage = Path(folder) / "usage.txt"
            usage.write_text(USAGE.replace("98%\t2026-12-14T09:41:50Z", "40%\t2099-12-14T09:41:50Z"), encoding="utf-8")
            program.write_text(f"#!/bin/sh\ncat '{usage}'\n", encoding="utf-8")
            program.chmod(0o755)
            printed = json.loads(self._run_script({"PATH": f"{folder}:/usr/bin:/bin"}))

        self.assertEqual((printed["weekly_used"], printed["week_gone"], printed["ahead_of_pace"]), (60, 0, True))

    def _run_script(self, environment: dict[str, str], *arguments: str) -> str:
        finished = subprocess.run(
            [sys.executable, str(self.script), *arguments],
            capture_output=True,
            text=True,
            env={**os.environ, **environment},
            check=True,
        )

        return finished.stdout


class AgentTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.agent = self.home / gemini.AGENT_FILE
        self.agent.parent.mkdir(parents=True)

    def test_the_repository_agent_has_only_the_read_tool_and_passes(self) -> None:
        shutil.copyfile(AGENT_SOURCE, self.agent)

        gemini.check_reviewer_agent(self.home)

    def test_a_missing_linked_or_widened_agent_refuses(self) -> None:
        text = AGENT_SOURCE.read_text(encoding="utf-8")
        cases = {
            "missing": None,
            "widened": text.replace("  - read_file\n", "  - read_file\n  - run_command\n"),
            "commands on": text.replace('commandExecutionPolicy: "off"', 'commandExecutionPolicy: "on"'),
        }

        for name, content in cases.items():
            with self.subTest(case=name):
                self.agent.unlink(missing_ok=True)
                if content is not None:
                    self.agent.write_text(content, encoding="utf-8")
                with self.assertRaisesRegex(
                    gemini.GeminiRefusal,
                    re.escape(f"run {gemini.INSTALL_STEP}, or else " + gemini.FALLBACK_STEP),
                ):
                    gemini.check_reviewer_agent(self.home)
        self.agent.unlink(missing_ok=True)
        self.agent.symlink_to(AGENT_SOURCE)
        with self.assertRaises(gemini.GeminiRefusal):
            gemini.check_reviewer_agent(self.home)


class OutcomeTest(unittest.TestCase):
    def test_final_response_is_the_answer(self) -> None:
        outcome = gemini.read_outcome(["not json", result_line("SUCCESS", "findings")], 0)

        self.assertTrue(outcome.is_success())
        self.assertEqual(outcome.answer, "findings")

    def test_empty_null_or_missing_answers_fail(self) -> None:
        cases = {"blank": [result_line("SUCCESS", "  ")], "null": [result_line("SUCCESS", None)], "none": []}

        for name, stream in cases.items():
            with self.subTest(case=name):
                outcome = gemini.read_outcome(stream, 0)

                self.assertFalse(outcome.is_success())
                self.assertEqual(outcome.answer.strip(), "")

    def test_failed_exit_or_refused_action_fails_with_its_reason(self) -> None:
        exited = gemini.read_outcome([result_line("SUCCESS", "x")], 3)
        refused = gemini.read_outcome([result_line("SUCCESS", "x", [{"action": "command"}])], 0)

        self.assertFalse(exited.is_success())
        self.assertIn("exit 3", exited.describe_failure())
        self.assertFalse(refused.is_success())
        self.assertEqual(refused.describe_failure(), "refused command")

    def test_refused_read_is_kept_but_does_not_fail(self) -> None:
        outcome = gemini.read_outcome([refused_read_line("/secret/a"), result_line("SUCCESS", "x")], 0)

        self.assertTrue(outcome.is_success())
        self.assertEqual(outcome.refused_reads, ("/secret/a",))


class CommandTest(unittest.TestCase):
    def test_brief_is_the_value_of_the_prompt_flag(self) -> None:
        command = gemini.build_command("--model evil", [Path("/a"), Path("/b")], "{}")

        self.assertEqual(command[-2:], ["--print", "--model evil"])
        self.assertEqual(command[command.index("--model") + 1], gemini.MODEL)
        self.assertEqual(command[command.index("--agent") + 1], gemini.AGENT)
        self.assertIn("--sandbox", command)
        self.assertEqual([command[i + 1] for i, part in enumerate(command) if part == "--add-dir"], ["/a", "/b"])

    def test_settings_refuse_writes_web_and_the_given_paths(self) -> None:
        settings = json.loads(gemini.build_settings(["/x/secret", "/x/secret", "/x/a)b/c"], [Path("/review")]))

        self.assertEqual(settings["agentMode"], "")
        self.assertEqual(
            settings["permissions"]["deny"],
            ["write_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)", "read_file(/x)", "read_file(/x/secret)"],
        )

    def test_paired_parentheses_are_refused_exactly(self) -> None:
        settings = json.loads(gemini.build_settings(["/desk/report (1).pdf", "/desk/(a) b/(c)"], [Path("/desk/proj")]))

        self.assertEqual(
            settings["permissions"]["deny"][len(gemini.ALWAYS_DENIED) :],
            ["read_file(/desk/(a) b/(c))", "read_file(/desk/report (1).pdf)"],
        )

    def test_an_unpaired_parenthesis_is_refused_through_the_nearest_folder_that_pairs(self) -> None:
        paired_across_folders = json.loads(gemini.build_settings(["/desk/old (a/b)c.txt"], [Path("/elsewhere")]))
        paired_folder = json.loads(gemini.build_settings(["/desk/old (a)/b)c.txt"], [Path("/desk/proj")]))
        unpaired = json.loads(gemini.build_settings(["/desk/old/b)c.txt"], [Path("/desk/proj")]))
        start = len(gemini.ALWAYS_DENIED)

        self.assertEqual(paired_across_folders["permissions"]["deny"][start:], ["read_file(/desk)"])
        self.assertEqual(paired_folder["permissions"]["deny"][start:], ["read_file(/desk/old (a))"])
        self.assertEqual(unpaired["permissions"]["deny"][start:], ["read_file(/desk/old)"])

    def test_an_unpaired_parenthesis_never_refuses_a_folder_holding_the_review(self) -> None:
        paths = ("/desk/a)b.pdf", "/desk/(draft", "/desk/proj/x)y/.env", "/desk/proj/src/x)y/.env", "/desk/old (a/b)c")

        for path in paths:
            with self.subTest(path=path), self.assertRaisesRegex(gemini.GeminiRefusal, "parenthesis without its pair"):
                gemini.build_settings([path], [Path("/desk/proj")])

    def test_a_rule_holding_the_review_stops_the_start_unless_the_folder_is_refused_by_design(self) -> None:
        with self.assertRaisesRegex(gemini.GeminiRefusal, "/desk would be refused"):
            gemini.build_settings(["/desk"], [Path("/desk/proj")])
        with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.object(
            gemini, "EXTRA_DENIED", ("/store",)
        ):
            settings = json.loads(gemini.build_settings(["/store"], [Path("/store/agents"), Path("/desk/proj")]))

        self.assertIn("read_file(/store)", settings["permissions"]["deny"])

    def test_reviewer_agent_has_only_the_read_tool(self) -> None:
        self.assertTrue(gemini._is_read_only_agent(AGENT_SOURCE.read_text(encoding="utf-8")))

    def test_large_argument_is_refused(self) -> None:
        with self.assertRaises(gemini.GeminiRefusal):
            gemini.check_argument_size("x" * (gemini.MAXIMUM_ARGUMENT_BYTES + 1), "brief")


class DeniedPathsTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()

    def test_wildcards_become_their_folder_or_the_paths_that_exist(self) -> None:
        (self.base / "c" / "Users" / "a" / ".ssh").mkdir(parents=True)
        stores = ("/h/u/.ssh/id_*", f"{self.base}/*/Users/*/.ssh/id_*", "/h/u/.g/**", "/h/p/**/x", f"{self.base}/*/no/x")

        with mock.patch.object(gemini, "list_credential_stores", return_value=stores), mock.patch.multiple(
            gemini, EXTRA_DENIED=(), PERSONAL_FOLDERS=(), CLAUDE_HOME=MISSING_FOLDER
        ):
            denied = gemini.list_denied_paths([])

        self.assertEqual(denied, sorted(["/h/u/.ssh", "/h/u/.g", "/h/p", f"{self.base}/c/Users/a/.ssh"]))

    def test_untracked_staged_and_git_folder_are_denied_and_clean_tracked_files_are_not(self) -> None:
        staged = self.base / "sub" / ENV_NAME

        make_repository(self.base)
        (self.base / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        staged.parent.mkdir()
        staged.write_text(SECRET_LINE, encoding="utf-8")
        subprocess.run(["git", "-C", str(self.base), "add", "-f", str(staged)], check=True)
        denied = deny_without_stores([self.base])

        self.assertIn(str(self.base / ENV_NAME), denied)
        self.assertIn(str(staged), denied)
        self.assertIn(str(self.base / ".git"), denied)
        self.assertNotIn(str(self.base / "app.py"), denied)

    def test_a_link_to_a_secret_and_a_linked_root_deny_both_forms(self) -> None:
        real = self.base / "real"
        outside = self.base / "outside"
        linked_root = self.base / "linked"

        real.mkdir()
        outside.mkdir()
        (outside / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        (real / "notes.txt").symlink_to(outside / ENV_NAME)
        (real / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        linked_root.symlink_to(real)
        denied = deny_without_stores([linked_root])

        self.assertIn(str(linked_root / ENV_NAME), denied)
        self.assertIn(str(real / ENV_NAME), denied)
        self.assertIn(str(linked_root / "notes.txt"), denied)
        self.assertIn(str(outside / ENV_NAME), denied)

    def test_a_nested_repository_is_walked(self) -> None:
        nested = self.base / "nested"

        make_repository(self.base)
        make_repository(nested)
        (nested / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")

        self.assertIn(str(nested / ENV_NAME), deny_without_stores([self.base]))

    def test_a_project_under_a_skipped_folder_name_is_still_scanned(self) -> None:
        project = self.base / ".venv" / "project"

        project.mkdir(parents=True)
        make_repository(project)
        (project / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")

        self.assertIn(str(project / ENV_NAME), deny_without_stores([project]))

    def test_personal_folders_are_denied_except_the_way_to_the_review(self) -> None:
        documents = self.base / "Documents"
        pictures = self.base / "Pictures"
        notes = documents / "notes"

        for folder in (notes, documents / "resumes", pictures):
            folder.mkdir(parents=True)
        (documents / "cv.pdf").write_text("x", encoding="utf-8")
        with mock.patch.object(gemini, "PERSONAL_FOLDERS", (str(documents), str(pictures))):
            denied = gemini._list_unused_personal_folders([str(notes)])

        self.assertEqual(sorted(denied), sorted([str(documents / "resumes"), str(documents / "cv.pdf"), str(pictures)]))

    def test_a_personal_entry_with_parentheses_is_refused_alone_and_the_review_stays_readable(self) -> None:
        desktop = self.base / "Desktop"
        project = desktop / "codes" / "project"
        document = desktop / "report (1).pdf"

        project.mkdir(parents=True)
        document.write_text("x", encoding="utf-8")
        with mock.patch.object(gemini, "PERSONAL_FOLDERS", (str(desktop),)):
            denied = gemini._list_unused_personal_folders([str(project)])
        deny = json.loads(gemini.build_settings(denied, [project]))["permissions"]["deny"]

        self.assertIn(f"read_file({document})", deny)
        self.assertNotIn(f"read_file({desktop})", deny)

    def test_the_claude_folder_keeps_its_configuration_and_the_way_to_the_review(self) -> None:
        claude = self.base / ".claude"
        transcripts = claude / "projects" / "this-project"

        for folder in (claude / "rules", claude / "skills" / "x", claude / "file-history" / "s", transcripts):
            folder.mkdir(parents=True)
        for name in ("CLAUDE.md", "history.jsonl"):
            (claude / name).write_text("x", encoding="utf-8")
        (claude / "projects" / "other-project").mkdir()
        (claude / "projects" / "loose.jsonl").write_text("x", encoding="utf-8")
        with mock.patch.object(gemini, "CLAUDE_HOME", str(claude)):
            denied = gemini._list_unused_claude_entries([str(claude), str(transcripts)])

        self.assertEqual(
            sorted(denied),
            sorted(
                [
                    str(claude / "file-history"),
                    str(claude / "history.jsonl"),
                    str(claude / "projects" / "other-project"),
                    str(claude / "projects" / "loose.jsonl"),
                ],
            ),
        )

    def test_a_brief_naming_the_claude_folder_scans_only_what_stays_readable(self) -> None:
        claude = self.base / ".claude"
        backups = claude / "file-history" / "session"
        skill = claude / "skills" / "x"
        patches = (
            mock.patch.object(gemini, "list_credential_stores", return_value=()),
            mock.patch.object(gemini, "EXTRA_DENIED", ()),
            mock.patch.object(gemini, "PERSONAL_FOLDERS", ()),
            mock.patch.object(gemini, "CLAUDE_HOME", str(claude)),
            mock.patch.object(gemini, "find_file_secret", wraps=gemini.find_file_secret),
        )

        for folder in (backups, skill):
            folder.mkdir(parents=True)
        (claude / "CLAUDE.md").write_text("x", encoding="utf-8")
        (backups / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        (skill / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        with patches[0], patches[1], patches[2], patches[3], patches[4] as check:
            denied = gemini.list_denied_paths([claude])
        checked = [call.args[0] for call in check.call_args_list]

        self.assertIn(str(claude / "file-history"), denied)
        self.assertIn(str(skill / ENV_NAME), denied)
        self.assertNotIn(str(backups / ENV_NAME), denied)
        self.assertFalse([path for path in checked if "file-history" in path])

    def test_a_link_out_of_a_folder_refused_whole_still_refuses_what_it_leads_to(self) -> None:
        claude = self.base / ".claude"
        plugin = claude / "plugins" / "foo"
        outside = self.base / "work" / ENV_NAME

        plugin.mkdir(parents=True)
        outside.parent.mkdir()
        outside.write_text(SECRET_LINE, encoding="utf-8")
        (plugin / "note.link").symlink_to(outside)
        with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.multiple(
            gemini, EXTRA_DENIED=(), PERSONAL_FOLDERS=(), CLAUDE_HOME=str(claude)
        ):
            denied = gemini.list_denied_paths([claude])

        self.assertIn(str(claude / "plugins"), denied)
        self.assertIn(str(outside), denied)

    def test_a_linked_claude_folder_refuses_both_forms_and_scans_neither(self) -> None:
        real = self.base / "dotfiles" / "claude"
        linked = self.base / ".claude"
        backups = real / "file-history" / "s"

        backups.mkdir(parents=True)
        (backups / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        (real / "CLAUDE.md").write_text("x", encoding="utf-8")
        linked.symlink_to(real)
        with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.multiple(
            gemini, EXTRA_DENIED=(), PERSONAL_FOLDERS=(), CLAUDE_HOME=str(linked)
        ), mock.patch.object(gemini, "find_file_secret", wraps=gemini.find_file_secret) as check:
            denied = gemini.list_denied_paths([linked])
        checked = [call.args[0] for call in check.call_args_list]

        self.assertIn(str(linked / "file-history"), denied)
        self.assertIn(str(real / "file-history"), denied)
        self.assertFalse([path for path in checked if "file-history" in path])

    def test_a_linked_folder_on_the_way_to_the_review_stays_open(self) -> None:
        desktop = self.base / "Desktop"
        other = desktop / "other"
        real_codes = self.base / "Volumes" / "codes"
        project = real_codes / "app"

        for folder in (project, other):
            folder.mkdir(parents=True)
        (desktop / "codes").symlink_to(real_codes)
        (desktop / "cv.pdf").write_text("x", encoding="utf-8")
        with mock.patch.object(gemini, "PERSONAL_FOLDERS", (str(desktop),)):
            via_link = gemini._list_unused_personal_folders([str(desktop / "codes" / "app")])
            via_resolved = gemini._list_unused_personal_folders([str(other), str(project)])

        self.assertEqual(via_link, [str(desktop / "cv.pdf"), str(other)])
        self.assertEqual(via_resolved, [str(desktop / "cv.pdf")])
        gemini.build_settings(via_link, [project, desktop / "codes" / "app"])
        gemini.build_settings({form for path in via_resolved for form in gemini._path_forms(path)}, [project, other])

    def test_a_link_back_above_a_personal_folder_opens_nothing(self) -> None:
        desktop = self.base / "Desktop"
        link = desktop / "up"

        desktop.mkdir()
        (desktop / "cv2.pdf").write_text("x", encoding="utf-8")
        link.symlink_to(self.base)
        with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.multiple(
            gemini, EXTRA_DENIED=(), PERSONAL_FOLDERS=(str(desktop),), CLAUDE_HOME=MISSING_FOLDER
        ):
            denied = gemini.list_denied_paths([], [str(link)])

        self.assertEqual(sorted(denied), sorted([str(desktop / "cv2.pdf"), str(link)]))
        with self.assertRaises(gemini.GeminiRefusal):
            gemini.build_settings(denied, [link])

    def test_a_linked_claude_entry_on_the_way_to_the_review_stays_open(self) -> None:
        claude = self.base / ".claude"
        real_projects = self.base / "Volumes" / "projects"
        transcripts = claude / "projects" / "slug"

        (real_projects / "slug").mkdir(parents=True)
        claude.mkdir()
        (claude / "projects").symlink_to(real_projects)
        (claude / "history.jsonl").write_text("x", encoding="utf-8")
        with mock.patch.object(gemini, "CLAUDE_HOME", str(claude)):
            denied = gemini._list_unused_claude_entries([str(transcripts)])

        self.assertEqual(denied, [str(claude / "history.jsonl")])
        gemini.build_settings(denied, [transcripts])

    def test_a_file_named_at_the_top_of_a_personal_folder_keeps_its_neighbours_refused(self) -> None:
        documents = self.base / "Documents"
        notes = documents / "my notes"
        text = f"Read {documents}/spec.md, then {notes}/a.md and <{notes}/b.md#L3>."

        notes.mkdir(parents=True)
        for path in (documents / "spec.md", documents / "cv.pdf", notes / "a.md", notes / "b.md"):
            path.write_text("x", encoding="utf-8")
        with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.multiple(
            gemini, EXTRA_DENIED=(), PERSONAL_FOLDERS=(str(documents),), CLAUDE_HOME=MISSING_FOLDER
        ):
            unwrapped = gemini.list_denied_paths([documents], [str(documents / "spec.md"), str(documents / "my")])
            wrapped = gemini.list_denied_paths(gemini.list_brief_folders(text), gemini.list_brief_paths(text))

        self.assertEqual(sorted(unwrapped), sorted([str(documents / "cv.pdf"), str(notes)]))
        self.assertEqual(wrapped, [str(documents / "cv.pdf")])

    def test_the_claude_configuration_is_scanned_and_its_settings_refused_unless_named(self) -> None:
        claude = self.base / ".claude"
        skill = claude / "skills" / "x"
        project = self.base / "project"

        skill.mkdir(parents=True)
        project.mkdir()
        (skill / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        (claude / "settings.json").write_text("{}", encoding="utf-8")
        with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.multiple(
            gemini, EXTRA_DENIED=(), PERSONAL_FOLDERS=(), CLAUDE_HOME=str(claude)
        ):
            unnamed = gemini.list_denied_paths([project])
            named = gemini.list_denied_paths([project, claude], [str(project), str(claude / "settings.json")])

        self.assertEqual(sorted(unnamed), sorted([str(skill / ENV_NAME), str(claude / "settings.json")]))
        self.assertEqual(named, [str(skill / ENV_NAME)])

    def test_named_paths_are_read_whole_and_never_again_in_pieces(self) -> None:
        parts = [
            "Open </a b/c.md#L3>",
            '"/q r/s"',
            "/w(2)/etc/app.py:12",
            "[n](file:///z/dir(1)/y.md#L5)",
            "/u/.claude/projects/<slug>/s.jsonl",
            "/desk/bad)dir/a.py",
            "${HOME}/x and https://x.org/p.",
        ]
        text = ", ".join(parts)
        named = [
            "/a b/c.md#L3",
            "/q r/s",
            "/w(2)/etc/app.py:12",
            "/z/dir(1)/y.md#L5",
            "/u/.claude/projects/",
            "/desk/bad",
        ]

        self.assertEqual(gemini.list_named_paths(text), named)

    def test_only_existing_whole_paths_open_and_cut_ones_are_scanned_alone(self) -> None:
        documents = self.base / "Documents"
        notes = documents / "my notes"
        work = self.base / "work"
        text = f"Read <{notes}/b.md#L3>, {work}/my app/x.py, {documents}/ and {self.base}/missing/y.md."

        for folder in (notes, documents / "my", work / "my app"):
            folder.mkdir(parents=True)
        (notes / "b.md").write_text("x", encoding="utf-8")
        with mock.patch.multiple(gemini, PERSONAL_FOLDERS=(str(documents),), CLAUDE_HOME=MISSING_FOLDER):
            paths = gemini.list_brief_paths(text)
            folders = gemini.list_brief_folders(text)
            cut = gemini.list_cut_path_folders(text)

        self.assertEqual(paths, [str(notes / "b.md")])
        self.assertEqual(folders, [notes])
        self.assertEqual(cut, [work])

    def test_a_brief_naming_a_personal_folder_in_passing_opens_none_of_it(self) -> None:
        desktop = self.base / "Desktop"
        project = self.base / "work" / "project"
        text = f"The copy sits outside {desktop}/ now."

        for folder in (desktop / "other", project):
            folder.mkdir(parents=True)
        with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.multiple(
            gemini, EXTRA_DENIED=(), PERSONAL_FOLDERS=(str(desktop),), CLAUDE_HOME=MISSING_FOLDER
        ):
            reviewed = [project, *gemini.list_brief_folders(text)]
            denied = gemini.list_denied_paths(reviewed, [str(project), *gemini.list_brief_paths(text)])
            gemini.build_settings(denied, reviewed)

        self.assertEqual(denied, [str(desktop)])

    def test_a_placeholder_in_a_claude_path_never_opens_every_project(self) -> None:
        claude = self.base / ".claude"
        chosen = claude / "projects" / "my slug"
        other = claude / "projects" / "other-slug"
        text = f"Read <{chosen}/s1.jsonl>; the skill names {claude}/projects/<working-directory-slug>/session.jsonl."

        for folder in (chosen, other):
            folder.mkdir(parents=True)
        (chosen / "s1.jsonl").write_text("x", encoding="utf-8")
        (other / "s2.jsonl").write_text("x", encoding="utf-8")
        with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.multiple(
            gemini, EXTRA_DENIED=(), PERSONAL_FOLDERS=(), CLAUDE_HOME=str(claude)
        ):
            reviewed = gemini.list_brief_folders(text)
            scanned = [*reviewed, *gemini.list_cut_path_folders(text)]
            denied = gemini.list_denied_paths(scanned, gemini.list_brief_paths(text))
            gemini.build_settings(denied, reviewed)

        self.assertEqual(reviewed, [chosen])
        self.assertIn(str(other), denied)
        self.assertNotIn(str(chosen), denied)

    def test_a_secret_file_named_at_the_top_of_a_personal_folder_is_checked_alone(self) -> None:
        documents = self.base / "Documents"
        secret = documents / ENV_NAME

        documents.mkdir()
        secret.write_text(SECRET_LINE, encoding="utf-8")
        (documents / "cv.pdf").write_text("x", encoding="utf-8")
        with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.multiple(
            gemini, EXTRA_DENIED=(), PERSONAL_FOLDERS=(str(documents),), CLAUDE_HOME=MISSING_FOLDER
        ):
            text = f"Read {secret}."
            denied = gemini.list_denied_paths(gemini.list_brief_folders(text), gemini.list_brief_paths(text))

        self.assertEqual(sorted(denied), sorted([str(secret), str(documents / "cv.pdf")]))

    def test_a_folder_refused_whole_is_looked_through_without_checking_its_files(self) -> None:
        claude = self.base / ".claude"
        backups = claude / "file-history" / "s"
        outside = self.base / "work" / ENV_NAME

        backups.mkdir(parents=True)
        outside.parent.mkdir()
        outside.write_text(SECRET_LINE, encoding="utf-8")
        for index in range(20):
            (backups / f"f{index}.txt").write_text("x", encoding="utf-8")
        (backups / "note.link").symlink_to(outside)
        with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.multiple(
            gemini, EXTRA_DENIED=(), PERSONAL_FOLDERS=(), CLAUDE_HOME=str(claude)
        ), mock.patch.object(gemini.os.path, "islink", wraps=os.path.islink) as islink:
            denied = gemini.list_denied_paths([])
        checked = [str(call.args[0]) for call in islink.call_args_list]

        self.assertIn(str(outside), denied)
        self.assertFalse([path for path in checked if path.endswith(".txt")])

    def test_an_unresolved_temporary_claude_folder_refuses_both_forms_and_scans_neither(self) -> None:
        with tempfile.TemporaryDirectory() as raw_folder:
            claude = Path(raw_folder) / ".claude"
            backups = claude / "file-history" / "s"

            backups.mkdir(parents=True)
            (backups / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
            (claude / "CLAUDE.md").write_text("x", encoding="utf-8")
            with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.multiple(
                gemini, EXTRA_DENIED=(), PERSONAL_FOLDERS=(), CLAUDE_HOME=str(claude)
            ), mock.patch.object(gemini, "find_file_secret", wraps=gemini.find_file_secret) as check:
                denied = gemini.list_denied_paths([])
            checked = [call.args[0] for call in check.call_args_list]

            self.assertIn(str(claude / "file-history"), denied)
            self.assertIn(str(claude.resolve() / "file-history"), denied)
            self.assertFalse([path for path in checked if "file-history" in path])

    def test_readable_claude_entries_are_what_the_install_puts_there(self) -> None:
        install = load_install()
        installed = {
            install.CLAUDE_INSTRUCTION_FILE,
            install.RULES_DIRECTORY,
            install.SETTINGS_FILE,
            install.STATUS_LINE_FILE,
            *install.CLAUDE_CONFIG_DIRECTORIES,
            *install.CLAUDE_CONFIG_FILES,
        }

        self.assertEqual(gemini.REVIEWABLE_CLAUDE_ENTRIES, installed - {install.SETTINGS_FILE})

    def test_folders_already_refused_whole_are_not_scanned(self) -> None:
        store = self.base / "store"
        patches = (
            mock.patch.object(gemini, "list_credential_stores", return_value=(str(store),)),
            mock.patch.object(gemini, "EXTRA_DENIED", ()),
            mock.patch.object(gemini, "PERSONAL_FOLDERS", ()),
            mock.patch.object(gemini, "CLAUDE_HOME", MISSING_FOLDER),
            mock.patch.object(gemini, "_find_secret_files", wraps=gemini._find_secret_files),
        )

        (store / "inner").mkdir(parents=True)
        (store / "inner" / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        make_repository(self.base / "project")
        with patches[0], patches[1], patches[2], patches[3], patches[4] as scan:
            denied = gemini.list_denied_paths([store / "inner", self.base / "project" / ".git"])

        self.assertIn(str(store), denied)
        scan.assert_not_called()

    def test_brief_folders_are_the_existing_folders_it_names(self) -> None:
        text = f"Read {self.base}/data/a.md, then {self.base}/missing/b.md and file:///etc and / and ~/x."

        (self.base / "data").mkdir()
        (self.base / "data" / "a.md").write_text("x", encoding="utf-8")
        folders = gemini.list_brief_folders(text)

        self.assertIn(self.base / "data", folders)
        self.assertNotIn(Path("/"), folders)
        self.assertFalse([folder for folder in folders if "missing" in str(folder)])


class UnreadableFileTest(unittest.TestCase):
    """A file the secret scan cannot read, or one that is no plain file, is refused to the reviewer instead of
    stopping the review or holding it (plan-guard-misreads-3, 2026-12-21)."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()

    def test_an_unreadable_settings_file_and_a_pipe_count_as_secrets_where_their_content_is_read(self) -> None:
        unreadable = self.base / "config.json"
        pipe = self.base / "config.yaml"
        named_pipe = self.base / "work.pipe"
        unreadable_notes = self.base / "notes.txt"
        plain = self.base / "app.json"

        unreadable.write_text("{}", encoding="utf-8")
        unreadable.chmod(0)
        self.addCleanup(unreadable.chmod, 0o600)
        os.mkfifo(pipe)
        os.mkfifo(named_pipe)
        unreadable_notes.write_text("notes", encoding="utf-8")
        unreadable_notes.chmod(0)
        self.addCleanup(unreadable_notes.chmod, 0o600)
        plain.write_text("{}", encoding="utf-8")
        (self.base / "module").mkdir()
        cases = [
            (unreadable, True, True),
            (pipe, True, True),
            (named_pipe, True, True),
            (unreadable_notes, True, True),
            (plain, False, False),
            (self.base / "module", False, False),
            (self.base / "gone.json", False, False),
        ]

        for path, is_secret, has_secret_name in cases:
            with self.subTest(path=path.name):
                self.assertEqual(gemini._is_secret_file(str(path)), is_secret)
                self.assertEqual(gemini._has_secret_name(str(path)), has_secret_name)

    def test_a_named_folder_holding_an_unreadable_program_is_refused_that_file_and_still_starts(self) -> None:
        """A brief naming `/usr/bin/python3` made the scan of /usr/bin stop at the unreadable `sudo` (master, 2026-12-22)."""
        program = self.base / "sudo"

        program.write_text("binary", encoding="utf-8")
        program.chmod(0o111)
        self.addCleanup(program.chmod, 0o600)
        (self.base / "python3").write_text("binary", encoding="utf-8")

        denied = gemini.list_denied_paths([self.base])

        self.assertIn(str(program), denied)
        self.assertNotIn(str(self.base / "python3"), denied)

    def test_settings_the_guard_cannot_read_still_stop_the_review(self) -> None:
        refusal = ValueError("settings of the wrong shape")

        reader = mock.Mock(side_effect=refusal)

        with mock.patch.dict(gemini.find_file_secret.__globals__, {"_read_settings_stores": reader}):
            self.assertRaises(ValueError, gemini._is_secret_file, str(self.base / "app.json"))


@unittest.skipIf(sys.platform == "win32" or os.getuid() == 0, "needs system folders the user does not own")
class ScanScopeTest(unittest.TestCase):
    """A named file's folder is scanned only when it can hold the user's own files, and the scan has a time limit
    (2026-12-22: a brief naming the null device held a review slot for over an hour)."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()

    def test_a_named_device_is_refused_alone_and_its_system_folder_is_not_scanned(self) -> None:
        device = os.devnull
        text = f"Run it with its input from {device}."

        with mock.patch.object(gemini, "_find_secret_files", wraps=gemini._find_secret_files) as scan:
            folders = gemini.list_brief_folders(text)
            denied = deny_without_stores([self.base], [str(self.base), *gemini.list_brief_paths(text)])
        scanned = [call.args[0] for call in scan.call_args_list]

        self.assertEqual(folders, [])
        self.assertIn(device, denied)
        self.assertEqual(scanned, [self.base])

    def test_a_named_system_program_is_checked_alone_and_stays_readable(self) -> None:
        program = shutil.which("env") or ""
        text = f"It runs {program} first."

        with mock.patch.object(gemini, "_find_secret_files", wraps=gemini._find_secret_files) as scan:
            folders = gemini.list_brief_folders(text)
            denied = deny_without_stores([self.base], [str(self.base), program])
        scanned = [call.args[0] for call in scan.call_args_list]

        self.assertTrue(os.path.isabs(program))
        self.assertEqual(folders, [])
        self.assertNotIn(program, denied)
        self.assertEqual(scanned, [self.base])

    def test_a_named_file_in_the_users_folder_still_scans_the_files_beside_it(self) -> None:
        work = self.base / "work"
        read_only = self.base / "kept"

        for folder in (work, read_only):
            folder.mkdir()
            (folder / "notes.md").write_text("x", encoding="utf-8")
            (folder / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        read_only.chmod(0o555)
        self.addCleanup(read_only.chmod, 0o755)
        text = f"Read {work}/notes.md and {read_only}/notes.md."
        folders = gemini.list_brief_folders(text)
        denied = deny_without_stores(folders, gemini.list_brief_paths(text))

        self.assertEqual(folders, [work, read_only])
        self.assertIn(str(work / ENV_NAME), denied)
        self.assertIn(str(read_only / ENV_NAME), denied)

    def test_system_and_shared_folders_are_not_the_users_and_the_users_own_folders_are(self) -> None:
        shared = self.base / "shared"

        shared.mkdir()
        self.assertFalse(gemini._is_user_folder(os.path.dirname(os.devnull)))
        self.assertFalse(gemini._is_user_folder(SHARED_DROP_FOLDER))
        self.assertFalse(gemini._is_user_folder(str(self.base / "missing")))
        self.assertTrue(gemini._is_user_folder(str(self.base)))
        with mock.patch.object(os, "getuid", return_value=os.getuid() + 1):
            self.assertTrue(gemini._is_user_folder(str(shared)))
            shared.chmod(0o1777)
            self.assertFalse(gemini._is_user_folder(str(shared)))

    def test_a_system_folder_named_whole_or_cut_off_is_not_scanned(self) -> None:
        devices = os.path.dirname(os.devnull)

        self.assertEqual(gemini.list_brief_folders(f"The {devices} folder holds them."), [])
        self.assertEqual(gemini.list_cut_path_folders(f"Read {devices}/<device> first."), [])

    def test_a_named_file_the_folder_scans_miss_is_checked_alone(self) -> None:
        closed = self.base / "closed"
        tools = self.base / ".venv"

        for folder in (closed, tools):
            folder.mkdir()
            (folder / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        (closed / "open").mkdir()
        (closed / "open" / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        closed.chmod(0o311)
        self.addCleanup(closed.chmod, 0o755)
        named = [str(closed / ENV_NAME), str(tools / ENV_NAME), str(closed / "open" / ENV_NAME)]
        denied = deny_without_stores([closed, self.base], named)

        for path in named:
            with self.subTest(path=path):
                self.assertIn(path, denied)

    def test_a_scan_past_its_time_limit_stops_the_start_and_names_the_folder(self) -> None:
        release = threading.Event()
        hold = held_scan(release)

        self.addCleanup(release.set)
        with mock.patch.object(gemini, "SCAN_TIMEOUT_SECONDS", 0.2), mock.patch.object(
            gemini, "_list_denied_paths", side_effect=hold
        ), self.assertRaises(gemini.GeminiRefusal) as refusal:
            deny_without_stores([self.base], [str(self.base)])

        self.assertIn(f"checking {self.base} for secrets took longer than", str(refusal.exception))

    def test_a_scan_failure_reaches_the_caller_and_an_unexpected_one_refuses(self) -> None:
        cases: list[tuple[BaseException, type[BaseException]]] = [
            (PermissionError(13, "denied", str(self.base)), PermissionError),
            (TypeError("a bug"), gemini.GeminiRefusal),
        ]

        for error, expected in cases:
            with self.subTest(error=type(error).__name__), mock.patch.object(
                gemini, "_find_secret_files", side_effect=error
            ), mock.patch.object(threading, "excepthook"), self.assertRaises(expected):
                deny_without_stores([self.base], [str(self.base)])


class RefusedLinkTest(unittest.TestCase):
    """Antigravity refuses a read whose written or resolved path a rule matches, so a link into what is refused, to
    nothing yet, or to a folder no named path passes through is refused as written with what it leads to, and an open
    link's folder is scanned where it lies (review of #200's code and a run of Antigravity, 2026-12-23)."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.store = self.base / "records"
        self.review = self.base / "review"
        self.outside = self.base / "outside"
        (self.store / "sessions").mkdir(parents=True)
        (self.store / "sessions" / "a.jsonl").write_text("talk", encoding="utf-8")
        for folder_path in (self.review / "inner", self.outside):
            folder_path.mkdir(parents=True)
            (folder_path / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")

    def test_links_into_a_refused_folder_or_to_unnamed_folders_are_refused_as_written(self) -> None:
        links = {
            "to-records": self.store,
            "to-session": self.store / "sessions" / "a.jsonl",
            "to-outside": self.outside,
            "to-inner": self.review / "inner",
            "up": self.base,
        }

        for name, target in links.items():
            (self.review / name).symlink_to(target)
        denied = deny_beside_store(self.store, [self.review], [str(self.review)])

        for name in links:
            with self.subTest(link=name):
                self.assertIn(str(self.review / name), denied)
        self.assertIn(str(self.outside), denied)
        self.assertNotIn(str(self.review / "inner"), denied)
        self.assertNotIn(str(self.base), denied)
        gemini.build_settings(denied, [self.review])

    def test_the_folder_an_unnamed_link_leads_to_is_refused_whole_unless_the_review_reads_in_it(self) -> None:
        chained = self.base / "chained"

        chained.mkdir()
        (chained / "deeper").symlink_to(self.outside)
        (self.review / "chain").symlink_to(chained)
        (self.review / "up").symlink_to(self.base)
        (self.review / "near").symlink_to(self.review / "inner")
        denied = deny_beside_store(self.store, [self.review], [str(self.review)])

        self.assertIn(str(chained), denied)
        self.assertNotIn(str(self.base), denied)
        self.assertNotIn(str(self.review / "inner"), denied)
        for name in ("chain", "up", "near"):
            with self.subTest(link=name):
                self.assertIn(str(self.review / name), denied)

    def test_a_link_to_a_plain_file_elsewhere_is_judged_by_what_it_leads_to_and_a_dangling_one_is_refused(self) -> None:
        (self.outside / "notes.md").write_text("x", encoding="utf-8")
        (self.review / "notes.md").symlink_to(self.outside / "notes.md")
        (self.review / "settings").symlink_to(self.outside / ENV_NAME)
        (self.review / "gone").symlink_to(self.base / "later")
        denied = deny_beside_store(self.store, [self.review], [str(self.review)])

        self.assertNotIn(str(self.review / "notes.md"), denied)
        self.assertIn(str(self.review / "gone"), denied)
        self.assertIn(str(self.base / "later"), denied)
        self.assertIn(str(self.review / "settings"), denied)
        self.assertIn(str(self.outside / ENV_NAME), denied)

    def test_links_git_lists_tracked_or_not_are_refused_as_written(self) -> None:
        make_repository(self.review)
        (self.outside / "config.json").write_text(json.dumps({"api_key": FAKE}), encoding="utf-8")
        (self.review / "tracked").symlink_to(self.store / "sessions")
        (self.review / "notes.txt").symlink_to(self.outside / "config.json")
        subprocess.run(["git", "-C", str(self.review), "add", "tracked", "notes.txt"], check=True)
        commit_all(self.review)
        (self.review / "untracked").symlink_to(self.outside)
        (self.review / "deep").mkdir()
        (self.review / "deep" / "git-folder").symlink_to(self.review / ".git")
        denied = deny_beside_store(self.store, [self.review], [str(self.review)])

        for name in ("tracked", "untracked", "deep/git-folder", "notes.txt"):
            with self.subTest(link=name):
                self.assertIn(str(self.review / name), denied)

    def test_a_nested_repositorys_git_folder_is_refused_whole_inside_a_repository_or_not(self) -> None:
        plain = self.base / "plain"
        nested = [self.review / "vendor" / "lib", plain / "tool"]

        make_repository(self.review)
        for folder in nested:
            folder.mkdir(parents=True)
            make_repository(folder)
        denied = deny_beside_store(self.store, [self.review, plain], [str(self.review), str(plain)])

        for folder in nested:
            with self.subTest(folder=folder.name):
                self.assertIn(str(folder / ".git"), denied)

    def test_a_changed_file_in_a_named_subfolder_of_a_repository_is_read_for_secrets(self) -> None:
        settings = self.review / "sub" / "config.json"

        settings.parent.mkdir()
        settings.write_text("{}", encoding="utf-8")
        make_repository(self.review)
        commit_all(self.review)
        settings.write_text(json.dumps({"api_key": FAKE}), encoding="utf-8")
        denied = deny_beside_store(self.store, [settings.parent], [str(settings.parent)])

        self.assertIn(str(settings), denied)

    def test_a_folder_link_a_named_path_passes_through_stays_open_and_is_scanned_where_it_leads(self) -> None:
        (self.review / "inner" / "notes.md").write_text("x", encoding="utf-8")
        (self.review / "to-inner").symlink_to(self.review / "inner")
        named = str(self.review / "to-inner" / "notes.md")
        denied = deny_beside_store(self.store, [self.review], [str(self.review), named])

        self.assertNotIn(str(self.review / "to-inner"), denied)
        self.assertNotIn(named, denied)
        self.assertIn(str(self.review / "inner" / ENV_NAME), denied)

    def test_a_link_named_under_another_name_or_whole_stays_open_and_its_folder_is_scanned(self) -> None:
        alias = self.base / "alias"

        (self.outside / "notes.md").write_text("x", encoding="utf-8")
        (self.review / "to-outside").symlink_to(self.outside)
        alias.symlink_to(self.review)
        cases = {"another name": str(alias / "to-outside" / "notes.md"), "whole": str(self.review / "to-outside")}

        for case, named in cases.items():
            with self.subTest(case=case):
                denied = deny_beside_store(self.store, [self.review], [str(self.review), named])

                self.assertNotIn(str(self.review / "to-outside"), denied)
                self.assertIn(str(self.outside / ENV_NAME), denied)

    def test_a_link_inside_a_linked_root_is_refused_by_both_names(self) -> None:
        linked = self.base / "linked"

        linked.symlink_to(self.review)
        (self.review / "to-records").symlink_to(self.store)
        denied = deny_beside_store(self.store, [linked], [str(linked)])

        self.assertIn(str(linked / "to-records"), denied)
        self.assertIn(str(self.review / "to-records"), denied)

    def test_a_linked_folder_in_the_claude_configuration_is_refused_unless_named(self) -> None:
        claude = self.base / ".claude"
        skill = claude / "skills" / "browser"

        (claude / "skills").mkdir(parents=True)
        (self.outside / "notes.md").write_text("x", encoding="utf-8")
        skill.symlink_to(self.outside)
        with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.multiple(
            gemini, EXTRA_DENIED=(), PERSONAL_FOLDERS=(), CLAUDE_HOME=str(claude)
        ):
            unnamed = gemini.list_denied_paths([self.review], [str(self.review)])
            named = gemini.list_denied_paths([self.review], [str(self.review), str(skill / "notes.md")])

        self.assertIn(str(skill), unnamed)
        self.assertNotIn(str(skill), named)
        self.assertIn(str(self.outside / ENV_NAME), named)

    def test_a_linked_installed_entry_of_the_claude_folder_stays_open_and_is_scanned_where_it_leads(self) -> None:
        claude = self.base / ".claude"
        skills = claude / "skills"
        real = self.outside / "skills"

        claude.mkdir()
        real.mkdir()
        (real / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        skills.symlink_to(real)
        (self.review / "old").symlink_to(self.outside)
        with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.multiple(
            gemini, EXTRA_DENIED=(), PERSONAL_FOLDERS=(), CLAUDE_HOME=str(claude)
        ):
            denied = gemini.list_denied_paths([self.review], [str(self.review)])

        self.assertNotIn(str(skills), denied)
        self.assertNotIn(str(self.outside), denied)
        self.assertIn(str(self.review / "old"), denied)
        self.assertIn(str(real / ENV_NAME), denied)

    def test_a_linked_installed_file_keeps_where_it_leads_from_a_refusal_whole(self) -> None:
        claude = self.base / ".claude"
        dotfiles = self.base / "dotfiles"

        claude.mkdir()
        dotfiles.mkdir()
        (dotfiles / "CLAUDE.md").write_text("x", encoding="utf-8")
        (claude / "CLAUDE.md").symlink_to(dotfiles / "CLAUDE.md")
        (self.review / "old").symlink_to(dotfiles)
        with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.multiple(
            gemini, EXTRA_DENIED=(), PERSONAL_FOLDERS=(), CLAUDE_HOME=str(claude)
        ):
            denied = gemini.list_denied_paths([self.review], [str(self.review)])

        self.assertIn(str(self.review / "old"), denied)
        self.assertNotIn(str(dotfiles), denied)

    def test_a_named_path_behind_a_link_into_a_skipped_folder_is_scanned_where_it_lies(self) -> None:
        package = self.review / "node_modules" / "pkg"

        package.mkdir(parents=True)
        (package / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        (self.review / "to-package").symlink_to(package)
        named = str(self.review / "to-package" / ENV_NAME)
        denied = deny_beside_store(self.store, [self.review], [str(self.review), named])

        self.assertIn(str(package / ENV_NAME), denied)

    def test_a_link_to_nothing_yet_inside_an_open_links_folder_is_refused_where_it_leads(self) -> None:
        (self.outside / "notes.md").write_text("x", encoding="utf-8")
        (self.outside / "gone").symlink_to(self.outside / "not-yet")
        (self.review / "to-outside").symlink_to(self.outside)
        named = str(self.review / "to-outside" / "notes.md")
        denied = deny_beside_store(self.store, [self.review], [str(self.review), named])

        self.assertIn(str(self.outside / "not-yet"), denied)
        self.assertNotIn(str(self.outside), denied)

    def test_an_open_link_above_the_review_is_not_scanned_whole(self) -> None:
        real = self.base / "real"
        linked = self.base / "linked"
        project = real / "project"

        project.mkdir(parents=True)
        (real / "beside").mkdir()
        (real / "beside" / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        linked.symlink_to(real)
        (project / "volume").symlink_to(real)
        with mock.patch.object(gemini, "_scan_folder", wraps=gemini._scan_folder) as scan:
            deny_beside_store(self.store, [linked / "project"], [str(linked / "project")])

        self.assertNotIn(str(real), [str(call.args[0]) for call in scan.call_args_list])

    def test_a_folder_outside_git_asks_git_once(self) -> None:
        with mock.patch.object(gemini, "_read_git_names", return_value=None) as read:
            gemini._list_candidate_files(self.outside, [])

        self.assertEqual(read.call_count, 1)

    def test_an_unread_target_with_unpaired_parentheses_is_refused_through_a_paired_folder_or_left(self) -> None:
        draft = self.base / "draft)1" / "notes"

        draft.mkdir(parents=True)
        (self.review / "old").symlink_to(draft)
        denied = deny_beside_store(self.store, [self.review], [str(self.review)])

        self.assertIn(str(self.review / "old"), denied)
        self.assertFalse(any("draft)1" in path for path in denied if path != str(self.review / "old")))
        gemini.build_settings(denied, [self.review])

    def test_a_named_dangling_link_outside_the_scans_is_refused(self) -> None:
        later = self.base / "elsewhere" / "later.md"

        later.parent.mkdir()
        later.symlink_to(self.base / "not-yet")
        denied = deny_beside_store(self.store, [self.review], [str(self.review), str(later)])

        self.assertIn(str(later), denied)

    def test_a_committed_nested_repository_is_walked_and_its_git_folder_refused(self) -> None:
        library = self.review / "vendor" / "lib"

        make_repository(self.review)
        library.mkdir(parents=True)
        make_repository(library)
        (library / "README.md").write_text("x", encoding="utf-8")
        commit_all(library)
        commit_all(self.review)
        (library / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        denied = deny_beside_store(self.store, [self.review], [str(self.review)])

        self.assertIn(str(library / ".git"), denied)
        self.assertIn(str(library / ENV_NAME), denied)

    def test_a_git_list_that_fails_after_the_first_walks_the_folder(self) -> None:
        settings = self.review / "config.json"

        settings.write_text("{}", encoding="utf-8")
        make_repository(self.review)
        commit_all(self.review)
        settings.write_text(json.dumps({"api_key": FAKE}), encoding="utf-8")
        real_read = gemini._read_git_names

        def fail_diff(folder: Path, arguments: list[str]) -> list[str] | None:
            return None if arguments[0] == "diff" else real_read(folder, arguments)

        with mock.patch.object(gemini, "_read_git_names", side_effect=fail_diff):
            denied = deny_beside_store(self.store, [self.review], [str(self.review)])

        self.assertIn(str(settings), denied)


class SlotTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.home = Path(folder.name)
        self.addCleanup(folder.cleanup)

    def test_two_slots_then_a_refusal_naming_the_running_reviews(self) -> None:
        first = gemini.take_review_slot(self.home, "plan")
        second = gemini.take_review_slot(self.home, "code")

        self.addCleanup(second.close)
        self.assertEqual(len(second.others), 1)
        self.assertTrue(second.others[0].startswith("plan since "))
        with self.assertRaisesRegex(
            gemini.GeminiRefusal,
            "plan since .*code since .*instead of using another reviewer",
        ):
            gemini.take_review_slot(self.home, "third")
        first.close()
        third = gemini.take_review_slot(self.home, "third")

        self.addCleanup(third.close)
        self.assertEqual(len(third.others), 1)
        self.assertEqual(len(gemini.list_running_reviews(self.home)), 2)

    def test_closed_slots_count_as_free_and_forget_their_holder(self) -> None:
        slot = gemini.take_review_slot(self.home, "plan")
        path = self.home / gemini.SLOT_FOLDER / gemini.SLOT_NAME.format(index=0)

        self.assertTrue(path.read_text(encoding="utf-8").startswith("plan since "))
        slot.close()
        self.assertEqual(path.read_text(encoding="utf-8"), "")
        self.assertEqual(gemini.list_running_reviews(self.home), [])

    def test_a_look_at_the_slots_leaves_both_free_for_the_next_start(self) -> None:
        first = gemini.take_review_slot(self.home, "plan")

        self.addCleanup(first.close)
        self.assertEqual(len(gemini.list_running_reviews(self.home)), 1)
        second = gemini.take_review_slot(self.home, "code")

        self.addCleanup(second.close)
        self.assertEqual(len(second.others), 1)

    def test_a_failure_after_the_lock_frees_the_slot(self) -> None:
        with mock.patch.object(gemini, "_write_holder", side_effect=OSError("disk full")), self.assertRaises(OSError):
            gemini.take_review_slot(self.home, "plan")
        self.assertEqual(gemini.list_running_reviews(self.home), [])
        gemini.take_review_slot(self.home, "plan").close()


class ReadingListTest(unittest.TestCase):
    def test_paths_count_once_whatever_line_range_names_them(self) -> None:
        brief = (
            "## Read first\n- /a/x.py#L1-L9, /a/x.py:33, /a/x.py:33:5 and file:///a/x.py#L4\n- /a/y.md\n"
            "## Open when needed\n- /a/z.md\n"
        )

        self.assertEqual(runner.list_read_first_paths(brief), ({"/a/x.py", "/a/y.md"}, True))

    def test_a_brief_without_the_heading_counts_every_path(self) -> None:
        self.assertEqual(runner.list_read_first_paths("check /a/x.py and /b/y.py"), ({"/a/x.py", "/b/y.py"}, False))

    def test_the_korean_heading_starts_the_part_too(self) -> None:
        brief = "intro /c/w.md\n### 먼저 읽을 것\n- /a/x.py\n### 열어 볼 것\n- /a/z.md\n"

        self.assertEqual(runner.list_read_first_paths(brief), ({"/a/x.py"}, True))

    def test_only_a_heading_starts_the_part_and_its_subheadings_stay_inside(self) -> None:
        brief = (
            "- Read first only the diff, as decided\n**Read first**\n## Read first\n- /a/x.py\n### Changed files\n"
            "- /a/y.py\n### Open when needed\n- /a/z.py\n## Goal\n- /a/w.py\n"
        )

        self.assertEqual(runner.list_read_first_paths(brief), ({"/a/x.py", "/a/y.py"}, True))

    def test_a_comment_in_a_code_block_does_not_end_the_part(self) -> None:
        brief = "## Read first\n```sh\n# run this\ncat /a/x.py\n```\n- /a/y.py\n## Goal\n- /a/w.py\n"

        self.assertEqual(runner.list_read_first_paths(brief), ({"/a/x.py", "/a/y.py"}, True))

    def test_the_large_brief_placeholder_does_not_pass(self) -> None:
        paths = "\n".join(f"- /a/file{index}.py" for index in range(runner.MAXIMUM_READ_FIRST_PATHS + 1))

        with self.assertRaisesRegex(ValueError, "names 13 files"):
            runner.check_reading_list(f"Large brief: <reason>\n## Read first\n{paths}\n")

    def test_wrapped_and_parenthesized_paths_count_once_each(self) -> None:
        brief = "## Read first\n- </a/my notes/one.md#L1-L5> and </a/my notes/two.md>\n- /a/app(2)/src/main.py:10\n"
        expected = {"/a/my notes/one.md", "/a/my notes/two.md", "/a/app(2)/src/main.py"}

        self.assertEqual(runner.list_read_first_paths(brief), (expected, True))

    def test_web_addresses_and_slash_commands_are_not_files(self) -> None:
        brief = (
            "## Read first\n- https://www.figma.com/design/abc and http://localhost:3000/board\n"
            "- run `/outside-review`\n"
        )

        self.assertEqual(runner.list_read_first_paths(brief), (set(), True))

    def test_more_than_twelve_first_files_refuse_unless_the_brief_says_why(self) -> None:
        paths = "\n".join(f"- /a/file{index}.py" for index in range(runner.MAXIMUM_READ_FIRST_PATHS + 1))
        brief = f"## Read first\n{paths}\n"

        with self.assertRaisesRegex(ValueError, "'Read first' part names 13 files, more than 12"):
            runner.check_reading_list(brief)
        with self.assertRaisesRegex(ValueError, "no 'Read first' heading and names 13 files"):
            runner.check_reading_list(paths)
        with self.assertRaisesRegex(ValueError, "names 13 files"):
            runner.check_reading_list(f"Large brief:\n{brief}")
        runner.check_reading_list(f"Large brief: the rename touches every hook\n{brief}")
        runner.check_reading_list(brief.replace("/a/file12.py", "/a/file0.py#L3"))

    def test_a_file_over_100_kb_named_whole_first_refuses_unless_the_brief_says_why(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            large = Path(folder) / "large.py"
            small = Path(folder) / "small.py"
            diff = Path(folder) / "change.diff"

            for path in (large, diff):
                path.write_text("x" * (runner.LARGE_READ_FIRST_BYTES + 1), encoding="utf-8")
            small.write_text("x" * runner.LARGE_READ_FIRST_BYTES, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, f"'Read first' part names {large} whole, over 100,000 bytes"):
                runner.check_read_first_sizes(f"## Read first\n- {large}\n- {small}\n")
            with self.assertRaisesRegex(ValueError, "no 'Read first' heading and names"):
                runner.check_read_first_sizes(f"Review {large}")
            with self.assertRaisesRegex(ValueError, "over 100,000 bytes"):
                runner.check_read_first_sizes(f"Whole large file: <reason>\n## Read first\n- {large}\n")
            with self.assertRaisesRegex(ValueError, "over 100,000 bytes"):
                runner.check_read_first_sizes(f"Large brief: many files\n## Read first\n- {large}\n")
            runner.check_reading_list(f"## Read first\n- {large}\n")
            runner.check_read_first_sizes(f"## Read first\n- {large}:10-80\n- {large}#L90-L120\n- {small}\n")
            runner.check_read_first_sizes(f"## Read first\n- {diff}\n- {small}\n## Open when needed\n- {large}\n")
            needs_all = "Whole large file: the reviewer needs every hook"

            runner.check_read_first_sizes(f"{needs_all}\n## Read first\n- {large}\n")
            runner.check_read_first_sizes(f"## Read first\n- {folder}\n- {folder}/missing.py\n")
            with mock.patch.dict(os.environ, {"HOME": folder}), self.assertRaisesRegex(ValueError, "large.py whole"):
                runner.check_read_first_sizes("## Read first\n- ~/large.py\n")
            with mock.patch.dict(os.environ, {"HOME": folder}):
                runner.check_read_first_sizes("## Read first\n- ~/large.py:10-40\n- ~/small.py\n")

    def test_a_codex_brief_over_the_limit_refuses_before_its_reservation_starts(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            brief = Path(folder) / "review-brief-x.md"
            paths = "\n".join(f"- {folder}/file{index}.py" for index in range(runner.MAXIMUM_READ_FIRST_PATHS + 1))

            brief.write_text(f"Budget reservation: r1\n## Read first\n{paths}\n", encoding="utf-8")
            with mock.patch.object(runner.budget, "start_run") as start, redirect_stderr(io.StringIO()) as errors:
                returncode = runner.main(["--brief", str(brief), "--root", folder, "--reviewer", "codex"])

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertIn("names 13 files", errors.getvalue())
        start.assert_not_called()


class GeminiRunTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.base = Path(folder.name).resolve()
        self.home = self.base / "home"
        self.root = self.base / "project"
        self.notes = self.base / "notes"
        self.brief = self.notes / "review-brief-x.md"
        self.answer = self.notes / "review-x.md"
        self.log = self.notes / "review-x.log"
        self.file_list = self.notes / "review-x.files.txt"
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        self.stream = [result_line("SUCCESS", "the review")]
        self.agy_exit = 0
        self.agy_error: OSError | None = None
        self.agy_timed_out = False
        self.agy_interrupted = False
        self.agy_stuck = False
        self.agy_errors = "err\n"
        self.timeouts: list[float | None] = []

        self.addCleanup(folder.cleanup)
        for path in (self.home / gemini.AGENT_FILE.parent, self.root, self.notes):
            path.mkdir(parents=True)
        make_repository(self.root)
        (self.root / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        self._restore_start()
        for patcher in (
            mock.patch.object(Path, "home", return_value=self.home),
            mock.patch.object(gemini, "PERSONAL_FOLDERS", ()),
            mock.patch.object(gemini, "CLAUDE_HOME", str(self.home / ".claude")),
            mock.patch.object(gemini, "list_credential_stores", return_value=()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _restore_start(self) -> None:
        """Put back what each refusal case changes, so the cases do not depend on one another."""
        self.usage = USAGE
        shutil.copyfile(AGENT_SOURCE, self.home / gemini.AGENT_FILE)
        self.brief.write_text(f"Review {self.root}/app.py", encoding="utf-8")

    def review_call(self) -> tuple[list[str], dict[str, Any]]:
        """The review's own agy start, apart from the share reading before it."""
        return next(call for call in reversed(self.calls) if "--print" in call[0])

    def run_main(self, *extra: str) -> tuple[int, str]:
        errors = io.StringIO()
        real_run = subprocess.run
        real_popen = subprocess.Popen
        test = self

        def run(command: list[str], **options: Any) -> Any:
            if command[0] != gemini.PROGRAM:
                return real_run(command, **options)
            self.calls.append((command, options))
            return subprocess.CompletedProcess(command, 0, self.usage, "err\n")

        class Review(contextlib.AbstractContextManager["Review"]):
            """Stands in for the review's agy process, which the runner waits on with its outer time limit."""

            pid = FAKE_PID

            def __init__(self, command: list[str], **options: Any) -> None:
                test.calls.append((command, options))
                if test.agy_error is not None:
                    raise test.agy_error
                self.command = command
                self.returncode = test.agy_exit
                self.waits = 0

            def __exit__(self, *details: object) -> None:
                return None

            def communicate(self, timeout: float | None = None) -> tuple[str, str]:
                test.timeouts.append(timeout)
                self.waits += 1
                if test.agy_interrupted:
                    raise KeyboardInterrupt
                elif test.agy_stuck and self.waits == 2:
                    raise subprocess.TimeoutExpired(self.command, timeout or 0, b"partial stream", b"partial errors")
                elif (test.agy_timed_out or test.agy_stuck) and self.waits == 1:
                    raise subprocess.TimeoutExpired(self.command, timeout or 0)
                else:
                    return "\n".join(test.stream), test.agy_errors

        def popen(command: list[str], **options: Any) -> Any:
            if command[0] != gemini.PROGRAM:
                return real_popen(command, **options)
            return Review(command, **options)

        with mock.patch.object(subprocess, "run", side_effect=run), mock.patch.object(
            subprocess, "Popen", side_effect=popen
        ), redirect_stdout(io.StringIO()), redirect_stderr(errors):
            returncode = runner.main(["--brief", str(self.brief), "--root", str(self.root), *extra])
        return returncode, errors.getvalue()

    def test_a_good_run_writes_the_answer_the_log_and_the_file_list(self) -> None:
        returncode, _ = self.run_main()
        command, options = self.review_call()
        settings = json.loads(command[command.index("--settings") + 1])

        self.assertEqual(returncode, 0)
        self.assertEqual(self.answer.read_text(encoding="utf-8"), "the review")
        self.assertIn("err", self.log.read_text(encoding="utf-8"))
        self.assertEqual(self.file_list.read_text(encoding="utf-8").split(), [ENV_NAME, "app.py"])
        self.assertTrue(command[command.index("--print") + 1].startswith("Reading:"))
        self.assertTrue(command[command.index("--print") + 1].endswith(self.brief.read_text(encoding="utf-8")))
        self.assertIn(f"read_file({self.root / ENV_NAME})", settings["permissions"]["deny"])
        self.assertEqual(options["cwd"], self.root)
        self.assertEqual(options["stdin"], subprocess.DEVNULL)

    def test_the_answer_and_the_log_reach_the_notes_folder_masked(self) -> None:
        self.stream = [
            refused_read_line(f"read {CAPTURE_ADDRESS}"),
            result_line("SUCCESS", f"see {CAPTURE_ADDRESS} and {FAKE}"),
        ]
        self.agy_errors = f"warning {FAKE}\n"
        with mock.patch.object(runner, "list_known_values", return_value=frozenset({FAKE})):
            returncode, _ = self.run_main()
        written = self.answer.read_text(encoding="utf-8") + self.log.read_text(encoding="utf-8")

        self.assertEqual(returncode, 0)
        self.assertNotIn(CAPTURE_ID, written)
        self.assertNotIn(FAKE, written)
        self.assertTrue(self.answer.read_text(encoding="utf-8").startswith("see https://www."))

    def test_the_answer_and_the_log_reach_the_notes_folder_without_phone_numbers(self) -> None:
        representative = make_phone("1588", "1234", separator="")
        self.stream = [
            refused_read_line(f"read {STORE_PHONE}"),
            json.dumps({"event": "step_update", "step_update": {"state": "DONE", "tel": int(representative)}}),
            result_line("SUCCESS", f"the store's number is {STORE_PHONE}"),
        ]
        self.agy_errors = f"warning {STORE_PHONE}\n"
        returncode, _ = self.run_main()
        written = self.answer.read_text(encoding="utf-8") + self.log.read_text(encoding="utf-8")
        event = next(line for line in self.log.read_text(encoding="utf-8").split("\n") if '"tel"' in line)

        self.assertEqual(returncode, 0)
        self.assertNotIn(STORE_PHONE[3:], written)
        self.assertNotIn(representative, written)
        self.assertTrue(json.loads(event)["step_update"]["tel"].startswith("<masked"))
        self.assertTrue(self.answer.read_text(encoding="utf-8").startswith("the store's number is <masked"))

    def test_a_write_that_fails_after_gemini_ran_keeps_the_files_and_says_so(self) -> None:
        with mock.patch.object(runner, "write_masked", side_effect=OSError(28, "No space left on device")):
            returncode, errors = self.run_main()

        self.assertEqual(returncode, runner.OUTPUT_INCOMPLETE_EXIT)
        self.assertIn("Gemini ran", errors)
        self.assertTrue(self.answer.exists() and self.log.exists())

    def test_a_disk_that_fills_after_gemini_ran_keeps_the_files_and_says_so(self) -> None:
        """A buffered write fails again when its file is closed, outside the run itself (review of the code,
        2026-12-23)."""
        real_open = runner._open_text_file
        opened: list[int] = []

        def open_after_the_list(descriptor: int) -> TextIO:
            opened.append(descriptor)
            return real_open(descriptor) if len(opened) == 1 else open_on_full_disk(descriptor)

        with mock.patch.object(runner, "_open_text_file", side_effect=open_after_the_list):
            returncode, errors = self.run_main()

        self.assertEqual(returncode, runner.OUTPUT_INCOMPLETE_EXIT)
        self.assertIn("Gemini ran", errors)
        self.assertTrue(self.answer.exists() and self.log.exists() and self.file_list.exists())

    @unittest.skipUnless(hasattr(signal, "SIGHUP"), "only POSIX systems have SIGHUP")
    def test_a_hangup_stops_the_run_as_a_termination_does(self) -> None:
        self.assertIn(signal.SIGHUP, runner.STOP_SIGNALS)
        with mock.patch.object(signal, "signal") as registered:
            self.run_main()

        self.assertIn(mock.call(signal.SIGHUP, runner._stop_on_termination), registered.call_args_list)

    def test_a_brief_holding_a_capture_address_starts_nothing(self) -> None:
        self.brief.write_text(f"Review {self.root}/app.py and {CAPTURE_ADDRESS}", encoding="utf-8")
        returncode, errors = self.run_main()

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertIn("capture address", errors)
        self.assertEqual(self.calls, [])
        self.assertEqual(sorted(path.name for path in self.notes.iterdir()), [self.brief.name])

    def test_a_brief_holding_a_phone_number_starts_nothing(self) -> None:
        self.brief.write_text(f"Review {self.root}/app.py; the store's number is {STORE_PHONE}", encoding="utf-8")
        returncode, errors = self.run_main()

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertIn("phone number", errors)
        self.assertEqual(self.calls, [])
        self.assertEqual(sorted(path.name for path in self.notes.iterdir()), [self.brief.name])

    def test_a_conversation_record_stays_refused_even_when_the_brief_names_it(self) -> None:
        record = self.home / ".claude" / "projects" / "-x" / "abc.jsonl"
        record.parent.mkdir(parents=True)
        record.write_text("{}\n", encoding="utf-8")
        self.brief.write_text(f"Review {self.root}/app.py with {record}", encoding="utf-8")
        with mock.patch.object(gemini, "EXTRA_DENIED", (str(record.parent.parent),)):
            returncode, _ = self.run_main()
        command = self.review_call()[0]
        settings = json.loads(command[command.index("--settings") + 1])

        self.assertEqual(returncode, 0)
        self.assertIn(f"read_file({record.parent.parent})", settings["permissions"]["deny"])

    def test_conversation_records_are_refused_with_the_other_tool_stores(self) -> None:
        self.assertIn("~/.claude/projects", gemini.EXTRA_DENIED)

    def test_an_interrupted_run_stops_its_process_group_before_the_slot_frees(self) -> None:
        self.agy_interrupted = True
        with mock.patch.object(os, "killpg") as stop, self.assertRaises(KeyboardInterrupt):
            self.run_main()

        stop.assert_called_once_with(FAKE_PID, signal.SIGKILL)
        self.assertEqual(gemini.list_running_reviews(self.home), [])
        self.assertEqual(
            json.loads((self.home / gemini.LEDGER_FILE).read_text(encoding="utf-8"))["result"],
            gemini.LedgerResult.INTERRUPTED,
        )

    def test_a_run_that_holds_its_output_after_the_stop_keeps_what_it_printed(self) -> None:
        self.agy_stuck = True
        with mock.patch.object(os, "killpg"):
            returncode, _ = self.run_main()

        self.assertEqual(returncode, runner.FAILED_REVIEW_EXIT)
        self.assertIn("partial stream", self.log.read_text(encoding="utf-8"))
        self.assertIn("partial errors", self.log.read_text(encoding="utf-8"))

    def test_a_run_starts_neon_at_its_deepest_level_by_default(self) -> None:
        returncode, _ = self.run_main()
        command = self.review_call()[0]

        self.assertEqual(returncode, 0)
        self.assertEqual(command[command.index("--model") + 1], "gemini-4-neon-xhigh")

    def test_carbon_runs_only_when_asked(self) -> None:
        returncode, _ = self.run_main("--reviewer", "gemini", "--carbon")
        command = self.review_call()[0]

        self.assertEqual(returncode, 0)
        self.assertEqual(command[command.index("--model") + 1], "gemini-4-carbon-high")

    def test_carbon_ahead_of_pace_starts_nothing(self) -> None:
        self.usage = USAGE.replace("98%\t2026-12-14T09:41:50Z", "40%\t2099-12-14T09:41:50Z")
        returncode, errors = self.run_main("--carbon")
        entry = json.loads((self.home / gemini.LEDGER_FILE).read_text(encoding="utf-8"))

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertIn("2099-12-14T09:41:50Z", errors)
        self.assertIn("same-family", errors)
        self.assertFalse(any("--print" in command for command, _ in self.calls))
        self.assertEqual(sorted(path.name for path in self.notes.iterdir()), [self.brief.name])
        self.assertEqual((entry["result"], entry["pace"]["used_percent"]), (gemini.LedgerResult.REFUSED_BY_PACE, 60))

    def test_carbon_ahead_of_pace_starts_when_the_brief_carries_the_user_s_request(self) -> None:
        self.usage = USAGE.replace("98%\t2026-12-14T09:41:50Z", "40%\t2099-12-14T09:41:50Z")
        self.brief.write_text(
            "Carbon past pace: the user asked for Carbon at 10:02\n" + self.brief.read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        returncode, _ = self.run_main("--carbon")
        command = self.review_call()[0]

        self.assertEqual(returncode, 0)
        self.assertEqual(command[command.index("--model") + 1], "gemini-4-carbon-high")

    def test_a_share_under_its_floor_is_kept_in_the_ledger(self) -> None:
        self.usage = USAGE.replace("98%", "0%")
        returncode, _ = self.run_main()
        entry = json.loads((self.home / gemini.LEDGER_FILE).read_text(encoding="utf-8"))

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertEqual(
            (entry["result"], entry["before"]["weekly_percent"]), (gemini.LedgerResult.REFUSED_BY_SHARE, 0)
        )

    def test_output_that_could_not_be_written_whole_is_kept_as_failed(self) -> None:
        failure = runner.IncompleteOutputError()

        with mock.patch.object(runner, "_run_gemini_in_new_files", side_effect=failure):
            returncode, _ = self.run_main()
        entry = json.loads((self.home / gemini.LEDGER_FILE).read_text(encoding="utf-8"))

        self.assertEqual(returncode, runner.OUTPUT_INCOMPLETE_EXIT)
        self.assertEqual(entry["result"], gemini.LedgerResult.FAILED)

    def test_each_run_leaves_one_ledger_line_with_its_reading_and_tokens(self) -> None:
        step = {"state": "DONE", "tool_name": "read_file", "usage": {"input_tokens": 12, "output_tokens": 3}}
        self.stream = [json.dumps({"event": "step_update", "step_update": step}), result_line("SUCCESS", "ok")]
        returncode, _ = self.run_main()
        lines = (self.home / gemini.LEDGER_FILE).read_text(encoding="utf-8").splitlines()
        entry = json.loads(lines[0])

        self.assertEqual(returncode, 0)
        self.assertEqual(len(lines), 1)
        self.assertEqual(
            (entry["topic"], entry["model"], entry["result"]),
            ("x", gemini.MODEL, gemini.LedgerResult.ANSWERED),
        )
        self.assertEqual(entry["before"]["weekly_percent"], 98)
        self.assertNotIn("after", entry)
        self.assertEqual(
            entry["usage"],
            {"input_tokens": 12, "cache_read_tokens": 0, "output_tokens": 3, "thinking_tokens": 0, "reads": 1},
        )
        self.assertEqual(sum(1 for command, _ in self.calls if command[1:] == ["usage"]), 1)

    def test_a_failed_review_is_kept_in_the_ledger_too(self) -> None:
        self.agy_exit = 1
        returncode, _ = self.run_main()
        entry = json.loads((self.home / gemini.LEDGER_FILE).read_text(encoding="utf-8"))

        self.assertEqual(returncode, runner.FAILED_REVIEW_EXIT)
        self.assertEqual(entry["result"], gemini.LedgerResult.FAILED)

    def test_a_large_file_named_whole_first_refuses_before_a_slot_or_the_share_is_read(self) -> None:
        large = self.root / "large.py"

        large.write_text("x" * (runner.LARGE_READ_FIRST_BYTES + 1), encoding="utf-8")
        self.brief.write_text(f"## Read first\n- {large}\n", encoding="utf-8")
        returncode, errors = self.run_main()

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertIn("over 100,000 bytes", errors)
        self.assertEqual(self.calls, [])
        self.assertFalse((self.home / gemini.SLOT_FOLDER).exists() and any((self.home / gemini.SLOT_FOLDER).iterdir()))

    def test_an_interrupted_review_is_kept_without_reading_the_share_again(self) -> None:
        with mock.patch.object(runner, "_run_gemini_in_new_files", side_effect=KeyboardInterrupt), self.assertRaises(
            KeyboardInterrupt
        ):
            self.run_main()
        entry = json.loads((self.home / gemini.LEDGER_FILE).read_text(encoding="utf-8"))

        self.assertEqual((entry["result"], entry["usage"]["reads"]), (gemini.LedgerResult.INTERRUPTED, 0))
        self.assertEqual(sum(1 for command, _ in self.calls if command[1:] == ["usage"]), 1)

    def test_the_reading_note_keeps_large_files_to_line_ranges(self) -> None:
        self.run_main()
        command = self.review_call()[0]
        prompt = command[command.index("--print") + 1]

        self.assertIn("Of any other file over 100 KB read only the line ranges", prompt)
        self.assertNotIn("all parts of a larger file", prompt)

    def test_the_run_holds_the_slot_lock_too(self) -> None:
        self.run_main()

        self.assertEqual(len(self.review_call()[1]["pass_fds"]), 1)

    def test_a_run_past_the_outer_limit_stops_its_process_group_fails_and_frees_its_slot(self) -> None:
        self.agy_timed_out = True
        with mock.patch.object(os, "killpg") as stop:
            returncode, errors = self.run_main()

        self.assertEqual(returncode, runner.FAILED_REVIEW_EXIT)
        self.assertIn("run-review stopped agy after 62 minutes", errors)
        self.assertIn("stopped agy after 62 minutes", self.log.read_text(encoding="utf-8"))
        self.assertEqual(self.timeouts, [gemini.OUTER_TIMEOUT_SECONDS, runner.STOPPED_OUTPUT_WAIT_SECONDS])
        stop.assert_called_once_with(FAKE_PID, signal.SIGKILL)
        self.assertTrue(self.review_call()[1]["start_new_session"])
        self.assertEqual(gemini.list_running_reviews(self.home), [])

    def test_two_running_reviews_refuse_a_third_before_any_check(self) -> None:
        slots = [gemini.take_review_slot(self.home, topic) for topic in ("plan", "code")]
        returncode, errors = self.run_main()

        for slot in slots:
            slot.close()
        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertIn("wait until one finishes", errors)
        self.assertEqual([command[1] for command, _ in self.calls], [])
        self.assertEqual(sorted(path.name for path in self.notes.iterdir()), [self.brief.name])

    def test_failed_runs_exit_one_with_their_reason(self) -> None:
        cases = {
            "the answer is empty": ([result_line("SUCCESS", None)], 0),
            "exit 4": ([result_line("SUCCESS", "x")], 4),
            "no result": ([], 0),
        }

        for reason, (stream, exit_code) in cases.items():
            with self.subTest(reason=reason):
                for path in (self.answer, self.log, self.file_list):
                    path.unlink(missing_ok=True)
                self.stream, self.agy_exit = stream, exit_code
                returncode, errors = self.run_main()

                self.assertEqual(returncode, runner.FAILED_REVIEW_EXIT)
                self.assertIn(reason, errors)

    def test_refusals_before_the_start_write_no_file(self) -> None:
        cases: dict[str, Callable[[], object]] = {
            "low share": lambda: setattr(self, "usage", USAGE.replace("92%", "5%")),
            "no agent": lambda: (self.home / gemini.AGENT_FILE).unlink(),
            "large brief": lambda: self.brief.write_text("x" * (gemini.MAXIMUM_ARGUMENT_BYTES + 1), encoding="utf-8"),
        }

        for name, prepare in cases.items():
            with self.subTest(case=name):
                self._restore_start()
                prepare()
                returncode, errors = self.run_main()

                self.assertEqual(returncode, runner.REFUSED_EXIT)
                self.assertIn("Gemini did not start", errors)
                self.assertEqual(sorted(path.name for path in self.notes.iterdir()), [self.brief.name])

    def test_a_scan_past_its_time_limit_writes_nothing_and_frees_the_slot(self) -> None:
        release = threading.Event()

        self.addCleanup(release.set)
        with mock.patch.object(gemini, "SCAN_TIMEOUT_SECONDS", 0.2), mock.patch.object(
            gemini, "_list_denied_paths", side_effect=held_scan(release)
        ):
            returncode, errors = self.run_main()

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertIn("for secrets took longer than", errors)
        self.assertEqual(sorted(path.name for path in self.notes.iterdir()), [self.brief.name])
        self.assertEqual(gemini.list_running_reviews(self.home), [])

    def test_a_start_that_fails_removes_the_files_it_made_and_keeps_others(self) -> None:
        self.agy_error = FileNotFoundError(2, "No such file", gemini.PROGRAM)
        returncode, errors = self.run_main()

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertIn("agy) is not installed", errors)
        self.assertEqual(sorted(path.name for path in self.notes.iterdir()), [self.brief.name])
        self.agy_error = None
        self.log.write_text("earlier", encoding="utf-8")
        returncode, _ = self.run_main()

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertEqual(self.log.read_text(encoding="utf-8"), "earlier")
        self.assertFalse(self.answer.exists() or self.file_list.exists())


if __name__ == "__main__":
    unittest.main()
