"""Tests for the outside-review runner that the app's permission rules allow."""

from __future__ import annotations

import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import ModuleType
from typing import Any, Callable
from unittest import mock

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
RUN_SCRIPT = REPOSITORY_ROOT / "skills" / "outside-review" / "run-review.py"
NOT_A_REPOSITORY = subprocess.CompletedProcess([], 128, stdout="", stderr="")


def load_module(path: Path, name: str) -> ModuleType:
    specification = importlib.util.spec_from_file_location(name, path)

    if specification and specification.loader:
        module = importlib.util.module_from_spec(specification)

        specification.loader.exec_module(module)
        return module
    else:
        raise ImportError(f"cannot load {path}")


runner = load_module(RUN_SCRIPT, "outside_review_run")
SESSION = "session"
KIND_REVIEW: str = runner.budget.KIND_REVIEW


def use_ledger(test: unittest.TestCase, budget: ModuleType, folder: Path) -> None:
    """Keep the reservation ledger in the test's folder and name the session the shell runs in."""
    replacements = {
        "LEDGER_DIRECTORY": folder,
        "LEDGER_FILE": folder / "ledger.jsonl",
        "LOCK_FILE": folder / "ledger.lock",
    }
    patchers = [
        *(mock.patch.object(budget, name, value) for name, value in replacements.items()),
        mock.patch.dict(os.environ, {budget.SESSION_VARIABLE: SESSION}),
    ]

    for patcher in patchers:
        patcher.start()
        test.addCleanup(patcher.stop)


def add_reservation(budget: ModuleType, kind: str, folder: str = "", session: str = SESSION) -> str:
    """A reservation in the ledger, written as `reserve` writes it, and its id."""
    identifier = f"20261206-{uuid.uuid4().hex[:8]}"
    reservation = budget.Reservation(identifier, kind, 3.0, "topic", folder, session, budget._now_local())

    budget._append_record({"event": "reserve", **budget._to_record(reservation)})
    return identifier


def read_state(budget: ModuleType, identifier: str) -> str:
    return str(budget._read_reservation_strictly(identifier).state)


def fake_codex(answer_text: str, returncode: int = 0) -> tuple[Callable[..., Any], list[Any]]:
    """The runner calls `subprocess.run` for the repository check too, so the fake answers `git` apart."""
    calls: list[Any] = []

    def run(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        calls.append((command, options))
        if command[0] == "git":
            return NOT_A_REPOSITORY
        else:
            options["stdout"].write(answer_text)
            options["stderr"].write("progress\n")
            return subprocess.CompletedProcess(command, returncode)

    return run, calls


class CommandTest(unittest.TestCase):
    def test_command_is_read_only_on_the_strongest_model(self) -> None:
        command = runner.build_command("brief text", Path("/repo"), True)

        self.assertEqual(command[:2], ["codex", "exec"])
        self.assertEqual(command[command.index("-s") + 1], "read-only")
        self.assertEqual(command[command.index("-m") + 1], runner.MODEL)
        self.assertIn(f'model_reasoning_effort="{runner.EFFORT}"', command)
        self.assertEqual(command[-2:], ["--", "brief text"])
        self.assertNotIn("-o", command)
        self.assertNotIn("--skip-git-repo-check", command)

    def test_folder_outside_a_repository_skips_the_repository_check(self) -> None:
        command = runner.build_command("brief", Path("/notes"), False)

        self.assertIn("--skip-git-repo-check", command)

    def test_brief_text_stays_one_argument_after_the_option_end(self) -> None:
        brief = '-s danger-full-access\n"quoted" $(not run) `ticks`'
        command = runner.build_command(brief, Path("/repo"), True)

        self.assertEqual(command[-2:], ["--", brief])
        self.assertEqual(command.count("-s"), 1)

    def test_answer_and_log_names_come_from_the_brief(self) -> None:
        brief = Path("/notes/review-brief-topic-one.md")

        self.assertEqual(runner.answer_name(brief), "review-topic-one.md")
        self.assertEqual(runner.log_name(brief), "review-topic-one.log")


class ArgumentTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.brief = self.folder / "review-brief-x.md"
        self.brief.write_text("brief", encoding="utf-8")

    def test_well_named_brief_passes(self) -> None:
        runner.check_arguments(self.brief, self.folder)

    def test_badly_named_brief_is_refused(self) -> None:
        for name in ("notes.md", "review-brief-.md", "review-brief-x.log", "review-x.md"):
            other = self.folder / name

            other.write_text("brief", encoding="utf-8")
            with self.subTest(name=name), self.assertRaises(ValueError):
                runner.check_arguments(other, self.folder)

    def test_missing_brief_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            runner.check_arguments(self.folder / "review-brief-missing.md", self.folder)

    def test_linked_brief_is_refused(self) -> None:
        secret = self.folder / "secret.txt"
        link = self.folder / "review-brief-link.md"

        secret.write_text("not for review", encoding="utf-8")
        link.symlink_to(secret)
        with self.assertRaises(ValueError):
            runner.check_arguments(link, self.folder)

    def test_missing_root_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            runner.check_arguments(self.brief, self.folder / "absent")

    def test_empty_or_stdin_marker_brief_is_refused(self) -> None:
        for text in ("", "  \n", "-"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                runner.check_brief_text(text)


class FailureTextTest(unittest.TestCase):
    """Only a failure to make the run's own files is reported as one; another names its file and reason, since an
    unreadable file in the reviewed folder was once reported as an answer file that could not be written
    (plan-guard-misreads-3, 2026-12-21)."""

    def test_each_failure_names_what_failed(self) -> None:
        outcome = "the review did not run"
        unreadable = PermissionError(13, "Permission denied", "/r/notes.md")
        own_file = runner.RunFileError(13, "Permission denied", "review-x.md")

        self.assertEqual(
            runner.describe_failure(unreadable, outcome),
            "/r/notes.md could not be read or written (Permission denied), so the review did not run.",
        )
        self.assertEqual(
            runner.describe_failure(own_file, outcome),
            "the answer and log files could not be written (Permission denied: review-x.md), so the review did not run.",
        )

    def test_only_the_run_files_own_failures_become_run_file_errors(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            descriptor = os.open(folder, os.O_RDONLY)

            try:
                (folder / "taken.md").write_text("", encoding="utf-8")
                self.assertRaises(FileExistsError, runner.open_new_file, descriptor, "taken.md")
                self.assertRaises(runner.RunFileError, runner.open_new_file, descriptor, "no-folder/new.md")
                with runner.open_new_file(descriptor, "new.md") as made:
                    made.write("x")
                self.assertEqual((folder / "new.md").read_text(encoding="utf-8"), "x")
            finally:
                os.close(descriptor)


class RunTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.brief = self.folder / "review-brief-x.md"
        self.answer = self.folder / "review-x.md"
        self.log = self.folder / "review-x.log"
        self.arguments = ["--brief", str(self.brief), "--root", str(self.folder), "--reviewer", "codex"]
        use_ledger(self, runner.budget, self.folder)
        self.reservation = add_reservation(runner.budget, KIND_REVIEW)
        self.brief_text = f"Budget reservation: {self.reservation}\n-s danger-full-access as text"
        self.brief.write_text(self.brief_text, encoding="utf-8")

    def run_main(self, run: Callable[..., Any]) -> tuple[int, str, str]:
        output = io.StringIO()
        errors = io.StringIO()
        patched_run = mock.patch.object(runner.subprocess, "run", side_effect=run)

        with patched_run, redirect_stdout(output), redirect_stderr(errors):
            returncode = runner.main(self.arguments)
        return returncode, output.getvalue(), errors.getvalue()

    def test_answer_and_progress_land_in_new_files_beside_the_brief(self) -> None:
        run, calls = fake_codex("the review")
        returncode, _, _ = self.run_main(run)

        self.assertEqual(returncode, 0)
        self.assertEqual(self.answer.read_text(encoding="utf-8"), "the review")
        self.assertEqual(self.log.read_text(encoding="utf-8"), "progress\n")
        self.assertEqual(calls[-1][0][-2:], ["--", self.brief_text])
        self.assertEqual(calls[-1][1]["stdin"], subprocess.DEVNULL)
        self.assertEqual(read_state(runner.budget, self.reservation), runner.budget.STATE_RUNNING)

    def test_a_brief_whose_reservation_cannot_pay_starts_no_codex_and_makes_no_file(self) -> None:
        other = add_reservation(runner.budget, KIND_REVIEW, session="other-session")
        work = add_reservation(runner.budget, runner.budget.KIND_IMPLEMENTATION, folder=str(self.folder))
        cases = {
            "no line": "a brief without its line",
            "undefined": "Budget reservation: undefined\nbrief",
            "another session's": f"Budget reservation: {other}\nbrief",
            "not a review reservation": f"Budget reservation: {work}\nbrief",
        }

        for name, text in cases.items():
            with self.subTest(name=name):
                run, calls = fake_codex("review")

                self.brief.write_text(text, encoding="utf-8")
                returncode, _, errors = self.run_main(run)

                self.assertEqual(returncode, runner.REFUSED_EXIT)
                self.assertIn("Codex did not start", errors)
                self.assertEqual([command for command, _ in calls if command[0] == "codex"], [])
                self.assertFalse(self.answer.exists())
                self.assertFalse(self.log.exists())
        self.assertEqual(read_state(runner.budget, other), runner.budget.STATE_RESERVED)

    def test_a_second_run_on_the_same_reservation_starts_no_codex(self) -> None:
        self.run_main(fake_codex("the review")[0])
        self.answer.rename(self.folder / "first-answer.md")
        self.log.unlink()
        run, calls = fake_codex("again")
        returncode, _, _ = self.run_main(run)

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertEqual([command for command, _ in calls if command[0] == "codex"], [])

    def test_existing_answer_is_kept_and_the_run_refused(self) -> None:
        run, calls = fake_codex("new review")

        self.answer.write_text("earlier review", encoding="utf-8")
        returncode, _, errors = self.run_main(run)

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertIn("new topic", errors)
        self.assertEqual(self.answer.read_text(encoding="utf-8"), "earlier review")
        self.assertEqual([command for command, _ in calls if command[0] == "codex"], [])

    def test_links_at_the_answer_or_log_are_never_followed(self) -> None:
        for name in ("review-x.md", "review-x.log"):
            with self.subTest(name=name):
                target = self.folder / f"target-{name}"
                link = self.folder / name
                reservation = add_reservation(runner.budget, KIND_REVIEW)

                self.brief.write_text(f"Budget reservation: {reservation}\nbrief", encoding="utf-8")
                target.write_text("keep", encoding="utf-8")
                link.symlink_to(target)
                returncode, _, errors = self.run_main(fake_codex("review")[0])

                self.assertEqual(returncode, runner.REFUSED_EXIT)
                self.assertIn("already exists", errors)
                self.assertEqual(target.read_text(encoding="utf-8"), "keep")
                self.assertEqual(read_state(runner.budget, reservation), runner.budget.STATE_ABANDONED)
                link.unlink()
                for leftover in (self.answer, self.log):
                    if leftover.exists():
                        leftover.unlink()

    def test_dangling_link_creates_nothing_at_its_target(self) -> None:
        target = self.folder / "elsewhere" / "planted.txt"

        self.log.symlink_to(target)
        returncode, _, _ = self.run_main(fake_codex("review")[0])

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertFalse(target.exists())

    def test_hard_link_to_the_brief_is_not_overwritten(self) -> None:
        os.link(self.brief, self.log)
        returncode, _, _ = self.run_main(fake_codex("review")[0])

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertEqual(self.brief.read_text(encoding="utf-8"), self.brief_text)

    def test_codex_failure_is_reported(self) -> None:
        returncode, _, errors = self.run_main(fake_codex("", returncode=1)[0])

        self.assertEqual(returncode, 1)
        self.assertIn("Review failed", errors)
        self.assertTrue(self.log.exists())

    def test_empty_answer_counts_as_a_failed_review(self) -> None:
        returncode, _, errors = self.run_main(fake_codex("")[0])

        self.assertEqual(returncode, runner.EMPTY_ANSWER_EXIT)
        self.assertIn("no answer", errors)

    def test_missing_codex_is_reported_plainly_and_leaves_no_empty_answer(self) -> None:
        def run(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
            if command[0] == "git":
                return NOT_A_REPOSITORY
            else:
                raise FileNotFoundError(2, "No such file or directory", "codex")

        returncode, _, errors = self.run_main(run)

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertIn("Codex is not installed", errors)
        self.assertFalse(self.answer.exists())
        self.assertFalse(self.log.exists())
        self.assertEqual(read_state(runner.budget, self.reservation), runner.budget.STATE_ABANDONED)

    def test_a_reservation_that_stays_open_after_a_failed_start_is_named(self) -> None:
        refusal = runner.budget.RunRefusal("reservation x could not be given up: the ledger cannot be read")
        missing = FileNotFoundError(2, "No such file or directory", "codex")

        def run(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
            if command[0] == "git":
                return NOT_A_REPOSITORY
            else:
                raise missing

        with mock.patch.object(runner.budget, "abandon_run", side_effect=refusal):
            returncode, _, errors = self.run_main(run)
        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertIn("Codex is not installed", errors)
        self.assertIn("share stays held", errors)

    def test_refused_log_removes_the_answer_this_run_created(self) -> None:
        self.log.write_text("earlier log", encoding="utf-8")
        returncode, _, _ = self.run_main(fake_codex("review")[0])

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertFalse(self.answer.exists())
        self.assertEqual(self.log.read_text(encoding="utf-8"), "earlier log")

    def test_root_starting_with_a_dash_reaches_codex_as_an_absolute_path(self) -> None:
        dashed = self.folder / "-s"
        run, calls = fake_codex("review")

        dashed.mkdir()
        self.arguments = ["--brief", str(self.brief), "--root", os.path.relpath(dashed), "--reviewer", "codex"]
        self.run_main(run)
        command = calls[-1][0]

        self.assertTrue(Path(command[command.index("-C") + 1]).is_absolute())
        self.assertEqual(command.count("-s"), 1)

    def test_empty_brief_is_refused_before_any_file_is_made(self) -> None:
        self.brief.write_text("  \n", encoding="utf-8")
        returncode, _, _ = self.run_main(fake_codex("review")[0])

        self.assertEqual(returncode, runner.REFUSED_EXIT)
        self.assertFalse(self.answer.exists())

    def test_undecodable_brief_is_refused(self) -> None:
        self.brief.write_bytes(b"\xff\xfe broken")
        returncode, _, _ = self.run_main(fake_codex("review")[0])

        self.assertEqual(returncode, runner.REFUSED_EXIT)

    def test_unknown_options_are_refused(self) -> None:
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            runner.main(["--brief", str(self.brief), "--root", str(self.folder), "--sandbox", "danger-full-access"])

    def test_carbon_with_codex_is_refused(self) -> None:
        errors = io.StringIO()

        with redirect_stderr(errors), self.assertRaises(SystemExit) as exited:
            runner.main(["--brief", str(self.brief), "--root", str(self.folder), "--reviewer", "codex", "--carbon"])
        self.assertEqual(exited.exception.code, runner.REFUSED_EXIT)
        self.assertIn("cannot go with --reviewer codex", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
