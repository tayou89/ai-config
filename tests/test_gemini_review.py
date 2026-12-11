"""Tests for the Gemini reviewer: limits, the reviewer agent, the deny list, the command, reading the answer, and the
runner's Gemini path end to end with `agy` and Git answered by a stand-in."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "skills" / "outside-review"))

import gemini_review as gemini
from test_outside_review_run import runner

AGENT_SOURCE = ROOT / "gemini" / "config" / "agents" / f"{gemini.AGENT}.md"
USAGE = (
    "Gemini Models\tWeekly Limit Remaining\t98%\t2026-12-14T09:41:50Z\n"
    "Gemini Models\tFive Hour Limit Remaining\t92%\t2026-12-07T14:41:50Z\n"
    "Claude and GPT models\tWeekly Limit Remaining\t100%\t1970-01-01T00:00:00Z\n"
)
SECRET_LINE = "API_KEY=FAKEKEY0123456789ABCDEF0123456789\n"
ENV_NAME = "." + "env"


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


def deny_without_stores(folders: list[Path]) -> list[str]:
    with mock.patch.object(gemini, "list_credential_stores", return_value=()), mock.patch.object(
        gemini, "EXTRA_DENIED", ()
    ), mock.patch.object(gemini, "PERSONAL_FOLDERS", ()):
        return gemini.list_denied_paths(folders)


class LimitsTest(unittest.TestCase):
    def test_usage_rows_become_limits(self) -> None:
        limits = gemini.parse_limits(USAGE)

        self.assertEqual(limits, gemini.Limits(92, "2026-12-07T14:41:50Z", 98, "2026-12-14T09:41:50Z"))

    def test_missing_gemini_rows_or_odd_digits_read_as_unknown(self) -> None:
        self.assertIsNone(gemini.parse_limits("Claude and GPT models\tWeekly Limit Remaining\t100%\tx\n"))
        self.assertIsNone(gemini.parse_limits(USAGE.replace("92%", "\u00b2%")))

    def test_low_five_hour_share_refuses_with_its_reset(self) -> None:
        with self.assertRaisesRegex(gemini.GeminiRefusal, "until 2026-12-07T14:41:50Z; use Codex"):
            gemini.check_limits(gemini.Limits(9, "2026-12-07T14:41:50Z", 50, "w"))

    def test_used_up_week_refuses(self) -> None:
        with self.assertRaisesRegex(gemini.GeminiRefusal, "weekly share is used up"):
            gemini.check_limits(gemini.Limits(80, "f", 0, "w"))

    def test_unreadable_limits_refuse(self) -> None:
        with self.assertRaisesRegex(gemini.GeminiRefusal, "could not be read"):
            gemini.check_limits(None)

    def test_enough_share_passes(self) -> None:
        gemini.check_limits(gemini.Limits(10, "f", 1, "w"))

    def test_missing_program_reads_as_unknown(self) -> None:
        with mock.patch.object(subprocess, "run", side_effect=FileNotFoundError("agy")):
            self.assertIsNone(gemini.read_limits())


class LimitsScriptTest(unittest.TestCase):
    script = ROOT / "skills" / "outside-review" / "gemini-limits.py"

    def test_unknown_share_prints_known_false(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            printed = self._run_script({"PATH": folder})

        self.assertEqual(json.loads(printed), {"known": False})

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

    def _run_script(self, environment: dict[str, str]) -> str:
        finished = subprocess.run(
            [sys.executable, str(self.script)],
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
                with self.assertRaises(gemini.GeminiRefusal):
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
        settings = json.loads(gemini.build_settings(["/x/secret", "/x/secret", "/x/a)b/c"]))

        self.assertEqual(settings["agentMode"], "")
        self.assertEqual(
            settings["permissions"]["deny"],
            ["write_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)", "read_file(/x)", "read_file(/x/secret)"],
        )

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

        with mock.patch.object(gemini, "list_credential_stores", return_value=stores), mock.patch.object(
            gemini, "EXTRA_DENIED", ()
        ), mock.patch.object(gemini, "PERSONAL_FOLDERS", ()):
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
            denied = gemini._list_unused_personal_folders([notes])

        self.assertEqual(sorted(denied), sorted([str(documents / "resumes"), str(documents / "cv.pdf"), str(pictures)]))

    def test_folders_already_refused_whole_are_not_scanned(self) -> None:
        store = self.base / "store"
        patches = (
            mock.patch.object(gemini, "list_credential_stores", return_value=(str(store),)),
            mock.patch.object(gemini, "EXTRA_DENIED", ()),
            mock.patch.object(gemini, "PERSONAL_FOLDERS", ()),
            mock.patch.object(gemini, "_find_secret_files", wraps=gemini._find_secret_files),
        )

        (store / "inner").mkdir(parents=True)
        (store / "inner" / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        make_repository(self.base / "project")
        with patches[0], patches[1], patches[2], patches[3] as scan:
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

        self.addCleanup(folder.cleanup)
        for path in (self.home / gemini.AGENT_FILE.parent, self.root, self.notes):
            path.mkdir(parents=True)
        make_repository(self.root)
        (self.root / ENV_NAME).write_text(SECRET_LINE, encoding="utf-8")
        self._restore_start()
        for patcher in (
            mock.patch.object(Path, "home", return_value=self.home),
            mock.patch.object(gemini, "PERSONAL_FOLDERS", ()),
            mock.patch.object(gemini, "list_credential_stores", return_value=()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _restore_start(self) -> None:
        """Put back what each refusal case changes, so the cases do not depend on one another."""
        self.usage = USAGE
        shutil.copyfile(AGENT_SOURCE, self.home / gemini.AGENT_FILE)
        self.brief.write_text(f"Review {self.root}/app.py", encoding="utf-8")

    def run_main(self, *extra: str) -> tuple[int, str]:
        errors = io.StringIO()
        real_run = subprocess.run

        def run(command: list[str], **options: Any) -> Any:
            if command[0] != gemini.PROGRAM:
                return real_run(command, **options)
            self.calls.append((command, options))
            if self.agy_error is not None and command[1] != "usage":
                raise self.agy_error
            output = self.usage if command[1] == "usage" else "\n".join(self.stream)

            return subprocess.CompletedProcess(command, self.agy_exit if command[1] != "usage" else 0, output, "err\n")

        with mock.patch.object(subprocess, "run", side_effect=run), redirect_stdout(io.StringIO()), redirect_stderr(
            errors
        ):
            returncode = runner.main(["--brief", str(self.brief), "--root", str(self.root), *extra])
        return returncode, errors.getvalue()

    def test_a_good_run_writes_the_answer_the_log_and_the_file_list(self) -> None:
        returncode, _ = self.run_main()
        command, options = self.calls[-1]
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
