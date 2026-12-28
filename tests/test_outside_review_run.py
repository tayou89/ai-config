"""Tests for the outside-review runner that the app's permission rules allow."""

from __future__ import annotations

import errno
import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, BinaryIO, TextIO
from unittest import mock

import time_budget
from secret_fakes import CAPTURE_ADDRESS, CAPTURE_ID, FAKE, STORE_PHONE, make_phone

if TYPE_CHECKING:
    from typing import Self

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
RUN_SCRIPT = REPOSITORY_ROOT / "skills" / "outside-review" / "run-review.py"
NOT_A_REPOSITORY = subprocess.CompletedProcess([], 128, stdout="", stderr="")
LINE_COUNT = 1500
FINISH_SECONDS = 60
LINE_PIECE_SIZE = 16_384
LINE_PIECE_COUNT = 1024
LINE_PIECES_SECONDS = 2.0


def load_module(path: Path, name: str) -> ModuleType:
    specification = importlib.util.spec_from_file_location(name, path)

    if specification and specification.loader:
        module = importlib.util.module_from_spec(specification)

        specification.loader.exec_module(module)
        return module
    else:
        raise ImportError(f"cannot load {path}")


runner = load_module(RUN_SCRIPT, "outside_review_run")


class FullDisk(io.RawIOBase):
    """A file on a full disk: every write fails, so a buffered writer keeps its bytes until close fails too."""

    def writable(self) -> bool:
        return True

    def write(self, data: object) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")


def open_on_full_disk(descriptor: int) -> TextIO:
    os.close(descriptor)
    return io.TextIOWrapper(io.BufferedWriter(FullDisk()), encoding="utf-8")


# The masking module the runner imported from the shared scripts folder it put on the import path.
masking = sys.modules["secret_text"]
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


def join_line_pieces() -> str:
    """A 16 MB line read in pieces, as from a pipe, starting each run from an empty output."""
    target = io.StringIO()
    lines = runner.MaskedLines(target, frozenset())
    piece = b"x" * LINE_PIECE_SIZE

    for _ in range(LINE_PIECE_COUNT):
        lines.add(piece)
    lines.add(b"\nnext")
    lines.finish()
    return target.getvalue()


def make_filled_pipe(text: str) -> BinaryIO:
    """A real pipe already holding the text and closed for writing, as Codex's output is once it ends."""
    reader, writer = os.pipe()

    os.write(writer, text.encode("utf-8"))
    os.close(writer)
    return open(reader, "rb")


class FakeProcess:
    """Codex as `subprocess.Popen` starts it: its answer and progress come through the pipes the runner reads."""

    def __init__(self, answer_text: str, returncode: int = 0, progress_text: str = "progress\n") -> None:
        self.stdout = make_filled_pipe(answer_text)
        self.stderr = make_filled_pipe(progress_text)
        self.killed = False
        self._returncode = returncode

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *details: object) -> None:
        self.stdout.close()
        self.stderr.close()

    def poll(self) -> int:
        return self._returncode

    def wait(self) -> int:
        return self._returncode

    def kill(self) -> None:
        self.killed = True


def fake_codex(answer_text: str, returncode: int = 0) -> tuple[Callable[..., Any], list[Any]]:
    """The runner calls `subprocess.run` for the repository check and `subprocess.Popen` for Codex; the fake stands
    in for both and answers `git` apart."""
    calls: list[Any] = []

    def start(command: list[str], **options: Any) -> subprocess.CompletedProcess[str] | FakeProcess:
        calls.append((command, options))
        if command[0] == "git":
            return NOT_A_REPOSITORY
        else:
            return FakeProcess(answer_text, returncode)

    return start, calls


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
        patched_start = mock.patch.object(runner.subprocess, "Popen", side_effect=run)

        with patched_run, patched_start, redirect_stdout(output), redirect_stderr(errors):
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


class FailingFile(io.StringIO):
    def write(self, text: str) -> int:
        raise OSError(28, "No space left on device")


class MaskedOutputTest(unittest.TestCase):
    """A real process on real pipes: each stream holds far more than a pipe's buffer, so a runner that read one
    stream at a time would hang."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def make_program(self, returncode: int = 0) -> list[str]:
        program = (
            "import sys\n"
            f"for index in range({LINE_COUNT}):\n"
            f"    print('answer', index, {CAPTURE_ADDRESS!r})\n"
            f"    print('progress', index, {CAPTURE_ADDRESS!r}, file=sys.stderr)\n"
            f"sys.exit({returncode})\n"
        )

        return [sys.executable, "-c", program]

    def run_within_limit(self, command: list[str], answer: io.TextIOBase, log: io.TextIOBase) -> int:
        results: list[int] = []
        worker = threading.Thread(
            target=lambda: results.append(runner.run_codex(command, answer, log, runner.ReviewerStart())), daemon=True
        )

        worker.start()
        worker.join(FINISH_SECONDS)
        self.assertFalse(worker.is_alive(), "the runner hung on a full pipe")
        return results[0]

    def run_to_files(self, command: list[str]) -> tuple[int, str, str]:
        answer_path = self.folder / "answer.md"
        log_path = self.folder / "progress.log"

        with open(answer_path, "w", encoding="utf-8") as answer, open(log_path, "w", encoding="utf-8") as log:
            returncode = self.run_within_limit(command, answer, log)
        return returncode, answer_path.read_text(encoding="utf-8"), log_path.read_text(encoding="utf-8")

    def track_processes(self) -> list[subprocess.Popen[bytes]]:
        processes: list[subprocess.Popen[bytes]] = []
        real_start = subprocess.Popen

        def start(*arguments: Any, **options: Any) -> subprocess.Popen[bytes]:
            processes.append(real_start(*arguments, **options))
            return processes[-1]

        patcher = mock.patch.object(runner.subprocess, "Popen", side_effect=start)

        patcher.start()
        self.addCleanup(patcher.stop)
        return processes

    def test_capture_addresses_never_reach_the_answer_or_the_log(self) -> None:
        returncode, answer, log = self.run_to_files(self.make_program(3))

        self.assertEqual(returncode, 3)
        self.assertNotIn(CAPTURE_ID[:7], answer + log)
        self.assertEqual(answer.count("\n"), LINE_COUNT)
        self.assertEqual(log.count(masking.MASK_PREFIX), LINE_COUNT)

    def test_a_line_the_masking_cannot_judge_is_left_out(self) -> None:
        with mock.patch.object(runner, "mask_review_output_line", side_effect=ValueError):
            returncode, answer, log = self.run_to_files(self.make_program())

        self.assertEqual(returncode, 0)
        self.assertNotIn(CAPTURE_ID[:7], answer + log)
        self.assertEqual(answer.count("masking failed (ValueError)"), LINE_COUNT)

    def test_a_failed_write_still_lets_codex_finish_and_fails_the_run(self) -> None:
        errors = io.StringIO()

        with redirect_stderr(errors):
            returncode = self.run_within_limit(self.make_program(), FailingFile(), io.StringIO())
        self.assertEqual(returncode, runner.OUTPUT_INCOMPLETE_EXIT)
        self.assertIn("Codex exited 0, but its answer or log is incomplete", errors.getvalue())

    def test_a_program_holding_the_output_open_fails_the_run_after_the_wait(self) -> None:
        """Codex ends, but a program it started keeps the answer's pipe open; the runner waits DRAIN_SECONDS only."""
        program = (
            "import subprocess, sys\n"
            "held = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            "print(held.pid, file=sys.stderr)\n"
            "print('answer')\n"
        )
        errors = io.StringIO()
        started = time.monotonic()

        with mock.patch.object(runner, "DRAIN_SECONDS", 1), redirect_stderr(errors):
            returncode, answer, log = self.run_to_files([sys.executable, "-c", program])
        os.kill(int(log.split()[0]), signal.SIGKILL)
        self.assertLess(time.monotonic() - started, FINISH_SECONDS / 2)
        self.assertEqual(returncode, runner.OUTPUT_INCOMPLETE_EXIT)
        self.assertEqual(answer, "answer\n")
        self.assertIn("still held its output open", errors.getvalue())

    def test_a_read_error_stops_codex_and_fails_the_run_keeping_its_files(self) -> None:
        processes = self.track_processes()
        failing = mock.patch.object(runner, "read_once", side_effect=OSError(5, "Input/output error"))
        errors = io.StringIO()

        with failing, redirect_stderr(errors):
            returncode = runner.run_codex(self.make_program(), io.StringIO(), io.StringIO(), runner.ReviewerStart())
        self.assertEqual(returncode, runner.OUTPUT_INCOMPLETE_EXIT)
        self.assertIn("could not be read (OSError)", errors.getvalue())
        self.assertEqual(processes[0].wait(FINISH_SECONDS), -signal.SIGKILL)

    def test_a_stop_while_codex_runs_stops_codex(self) -> None:
        processes = self.track_processes()
        stopped = mock.patch.object(runner, "copy_outputs", side_effect=KeyboardInterrupt)

        with stopped, self.assertRaises(KeyboardInterrupt):
            runner.run_codex(
                [sys.executable, "-c", "import time\ntime.sleep(120)"],
                io.StringIO(),
                io.StringIO(),
                runner.ReviewerStart(),
            )
        self.assertEqual(processes[0].wait(FINISH_SECONDS), -signal.SIGKILL)

    def test_a_terminate_signal_during_the_run_stops_codex(self) -> None:
        """Codex itself sends the runner SIGTERM, so the signal arrives while the runner waits for output."""
        processes = self.track_processes()
        program = "import os, signal, time\nos.kill(os.getppid(), signal.SIGTERM)\ntime.sleep(120)"

        with self.assertRaises(KeyboardInterrupt):
            runner.run_codex([sys.executable, "-c", program], io.StringIO(), io.StringIO(), runner.ReviewerStart())
        self.assertEqual(processes[0].wait(FINISH_SECONDS), -signal.SIGKILL)

    def test_a_terminate_signal_stops_the_run_like_ctrl_c(self) -> None:
        handlers = {number: signal.getsignal(number) for number in runner.STOP_SIGNALS}

        with self.assertRaises(KeyboardInterrupt), runner.stop_on_signals():
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(FINISH_SECONDS)
        self.assertEqual({number: signal.getsignal(number) for number in runner.STOP_SIGNALS}, handlers)

    def test_a_brief_holding_a_capture_address_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            runner.check_brief_text(f"Budget reservation: x\nsee {CAPTURE_ADDRESS}")
        runner.check_brief_text("Budget reservation: x\nsee the saved capture file")

    def test_a_brief_holding_a_phone_number_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            runner.check_brief_text(f"Budget reservation: x\nthe store's number {STORE_PHONE}")
        runner.check_brief_text("Budget reservation: x\nnumbers shaped 02-XXX-XXXX, see PR #200 and 2026-12-28")

    def test_the_reviewer_s_lines_are_written_without_phone_numbers_when_they_arrive_in_pieces(self) -> None:
        target = io.StringIO()
        lines = runner.MaskedLines(target, frozenset())
        representative = make_phone("1588", "1234", separator="")
        event = json.dumps({"type": "item", "text": f"문의-{STORE_PHONE}", "result": {"tel": int(representative)}})
        data = f'read {{"TELNO":"{STORE_PHONE.replace("-", "")}"}} and {STORE_PHONE}\n{event}\n'.encode()

        for start in range(0, len(data), 5):
            lines.add(data[start : start + 5])
        lines.finish()
        first, second = target.getvalue().splitlines()

        self.assertNotIn(STORE_PHONE[3:], target.getvalue())
        self.assertNotIn(STORE_PHONE.replace("-", "")[3:], target.getvalue())
        self.assertNotIn(representative, target.getvalue())
        self.assertTrue(first.startswith('read {"TELNO":"'))
        self.assertEqual(json.loads(second)["type"], "item")

    def test_a_codex_brief_holding_a_phone_number_takes_no_reservation_and_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            brief = Path(folder) / "review-brief-x.md"
            brief.write_text(f"Budget reservation: x\nthe store's number {STORE_PHONE}", encoding="utf-8")
            with mock.patch.object(runner.budget, "start_run") as start, self.assertRaises(ValueError):
                runner.run_review(brief, Path(folder), runner.CODEX_REVIEWER)

            start.assert_not_called()
            self.assertEqual([path.name for path in Path(folder).iterdir()], [brief.name])

    def test_a_codex_brief_holding_a_capture_address_takes_no_reservation_and_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            brief = Path(folder) / "review-brief-x.md"
            brief.write_text(f"Budget reservation: x\nsee {CAPTURE_ADDRESS}", encoding="utf-8")
            with mock.patch.object(runner.budget, "start_run") as start, self.assertRaises(ValueError):
                runner.run_review(brief, Path(folder), runner.CODEX_REVIEWER)

            start.assert_not_called()
            self.assertEqual([path.name for path in Path(folder).iterdir()], [brief.name])

    def test_a_disk_that_fills_after_codex_started_keeps_the_files_and_the_reservation(self) -> None:
        """A buffered write fails again when its file is closed, outside run_codex (review of the code, 2026-12-23)."""
        with tempfile.TemporaryDirectory() as folder:
            files = runner.RunFiles(Path(folder), "review-x.md", "review-x.log", "review")
            program = [sys.executable, "-c", "print('the review')"]
            with (
                mock.patch.object(runner.budget, "start_run", return_value=mock.Mock(identifier="r1")),
                mock.patch.object(runner.budget, "abandon_run") as abandon,
                mock.patch.object(runner, "_open_text_file", side_effect=open_on_full_disk),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()) as errors,
            ):
                returncode = runner.run_on_reservation("brief", "review", files, lambda _: program)

            abandon.assert_not_called()
            self.assertEqual(returncode, runner.OUTPUT_INCOMPLETE_EXIT)
            self.assertIn("review-x.log", errors.getvalue())
            self.assertEqual(sorted(path.name for path in Path(folder).iterdir()), ["review-x.log", "review-x.md"])

    def test_a_long_line_arriving_in_pieces_is_kept_in_linear_time(self) -> None:
        """Joining the pending start again at every read took seconds for a 16 MB line (review of the plan,
        2026-12-23); the masking itself is timed in the shared masking's tests."""
        with mock.patch.object(runner, "mask_line", side_effect=lambda line, known: line):
            kept = time_budget.run_within_processor_budget(self, join_line_pieces, LINE_PIECES_SECONDS)

        self.assertEqual(kept, "x" * LINE_PIECE_SIZE * LINE_PIECE_COUNT + "\nnext")

    def test_an_address_split_across_reads_is_masked_whole(self) -> None:
        target = io.StringIO()
        lines = runner.MaskedLines(target, frozenset())
        data = f"see {CAPTURE_ADDRESS}\n".encode()

        for start in range(0, len(data), 7):
            lines.add(data[start : start + 7])
        lines.finish()

        self.assertNotIn(CAPTURE_ID, target.getvalue())
        self.assertTrue(target.getvalue().startswith("see "))

    def test_an_unexpected_error_after_codex_started_keeps_the_files_and_the_reservation(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            files = runner.RunFiles(Path(folder), "review-x.md", "review-x.log", "review")
            reservation = mock.Mock(identifier="r1")
            program = [sys.executable, "-c", f"print('key {FAKE}')"]
            with (
                mock.patch.object(runner.budget, "start_run", return_value=reservation),
                mock.patch.object(runner.budget, "abandon_run") as abandon,
                mock.patch.object(runner, "mask_review_output_line", side_effect=TypeError("unexpected")),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()) as errors,
            ):
                returncode = runner.run_on_reservation("brief", "review", files, lambda _: program)
            written = (Path(folder) / "review-x.md").read_text(encoding="utf-8")

            abandon.assert_not_called()
            self.assertEqual(returncode, runner.OUTPUT_INCOMPLETE_EXIT)
            self.assertIn("stopped after Codex started (TypeError)", errors.getvalue())
            self.assertNotIn(FAKE, written)
            self.assertTrue((Path(folder) / "review-x.log").exists())


if __name__ == "__main__":
    unittest.main()
