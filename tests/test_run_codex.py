"""Tests for the runner that starts an approved non-review Codex run on its reservation."""

from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

from test_outside_review_run import (
    NOT_A_REPOSITORY,
    FakeProcess,
    add_reservation,
    load_module,
    read_state,
    use_ledger,
)

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
RUN_SCRIPT = REPOSITORY_ROOT / "skills" / "agent-usage" / "run-codex.py"


runner = load_module(RUN_SCRIPT, "run_codex")
review = runner.review
IMPLEMENTATION: str = runner.IMPLEMENTATION_KIND
RESEARCH: str = runner.RESEARCH_KIND


class RunCodexTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.worktree = self.folder / "worktree"
        self.brief = self.folder / "codex-brief-x.md"
        self.result = self.folder / "codex-result-x.md"
        self.worktree.mkdir()
        use_ledger(self, review.budget, self.folder)

    def write_brief(self, kind: str) -> str:
        identifier = add_reservation(review.budget, kind, folder=str(self.worktree))

        self.brief.write_text(f"Budget reservation: {identifier}\n--sandbox danger-full-access", encoding="utf-8")
        return identifier

    def run_main(self, arguments: list[str]) -> tuple[int, list[list[str]], str]:
        calls: list[list[str]] = []

        def start(command: list[str], **options: Any) -> subprocess.CompletedProcess[str] | FakeProcess:
            if command[0] == "git":
                return NOT_A_REPOSITORY
            else:
                calls.append(command)
                return FakeProcess("done")

        errors = io.StringIO()
        patched_run = mock.patch.object(review.subprocess, "run", side_effect=start)
        patched_start = mock.patch.object(review.subprocess, "Popen", side_effect=start)

        with patched_run, patched_start, redirect_stdout(io.StringIO()), redirect_stderr(errors):
            returncode = runner.main(["--brief", str(self.brief), *arguments])
        return returncode, calls, errors.getvalue()

    def test_an_implementation_run_works_only_in_its_reserved_folder_on_fixed_settings(self) -> None:
        identifier = self.write_brief(IMPLEMENTATION)
        returncode, calls, _ = self.run_main(["--kind", IMPLEMENTATION, "--work", "raised"])
        command = calls[0]

        self.assertEqual(returncode, 0)
        self.assertEqual(command[:2], ["codex", "exec"])
        self.assertEqual(command[command.index("-C") + 1], str(self.worktree))
        self.assertEqual(command[command.index("-s") + 1], runner.WORKSPACE_WRITE)
        self.assertEqual(command[command.index("-m") + 1], review.MODEL)
        self.assertIn('model_reasoning_effort="xhigh"', command)
        self.assertEqual(command[-2:], ["--", self.brief.read_text(encoding="utf-8")])
        self.assertEqual(self.result.read_text(encoding="utf-8"), "done")
        self.assertEqual(read_state(review.budget, identifier), review.budget.STATE_RUNNING)

    def test_a_research_run_may_search_the_web_and_an_implementation_run_may_not(self) -> None:
        self.write_brief(RESEARCH)
        returncode, calls, _ = self.run_main(["--kind", RESEARCH, "--work", "standard", "--search"])

        self.assertEqual(returncode, 0)
        self.assertEqual(calls[0][:3], ["codex", "--search", "exec"])
        self.assertIn('model_reasoning_effort="high"', calls[0])
        self.result.unlink()
        self.write_brief(IMPLEMENTATION)
        returncode, calls, _ = self.run_main(["--kind", IMPLEMENTATION, "--work", "standard", "--search"])

        self.assertEqual(returncode, review.REFUSED_EXIT)
        self.assertEqual(calls, [])

    def test_a_reservation_of_another_kind_starts_no_codex(self) -> None:
        for reserved, asked in ((review.budget.KIND_REVIEW, IMPLEMENTATION), (IMPLEMENTATION, RESEARCH)):
            with self.subTest(reserved=reserved):
                identifier = self.write_brief(reserved)
                returncode, calls, errors = self.run_main(["--kind", asked, "--work", "standard"])

                self.assertEqual(returncode, review.REFUSED_EXIT)
                self.assertIn("Codex did not start", errors)
                self.assertEqual(calls, [])
                self.assertEqual(read_state(review.budget, identifier), review.budget.STATE_RESERVED)

    def test_codex_options_and_other_kinds_are_refused(self) -> None:
        self.write_brief(IMPLEMENTATION)
        refused = (
            ["--kind", "review", "--work", "standard"],
            ["--kind", IMPLEMENTATION, "--work", "standard", "--", "--yolo"],
            ["--kind", IMPLEMENTATION, "--work", "standard", "-C", "/"],
            ["--kind", IMPLEMENTATION, "--work", "deep"],
            ["--kind", IMPLEMENTATION],
        )

        for extra in refused:
            with self.subTest(extra=extra), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                runner.main(["--brief", str(self.brief), *extra])

    def test_an_existing_result_is_kept_and_the_reservation_given_up(self) -> None:
        identifier = self.write_brief(IMPLEMENTATION)

        self.result.write_text("earlier", encoding="utf-8")
        returncode, calls, _ = self.run_main(["--kind", IMPLEMENTATION, "--work", "exact"])

        self.assertEqual(returncode, review.REFUSED_EXIT)
        self.assertEqual(calls, [])
        self.assertEqual(self.result.read_text(encoding="utf-8"), "earlier")
        self.assertEqual(read_state(review.budget, identifier), review.budget.STATE_ABANDONED)

    def test_an_exact_edit_runs_on_the_smaller_model(self) -> None:
        self.write_brief(IMPLEMENTATION)
        _, calls, _ = self.run_main(["--kind", IMPLEMENTATION, "--work", "exact"])

        self.assertEqual(calls[0][calls[0].index("-m") + 1], runner.SMALLER_MODEL)
        self.assertIn('model_reasoning_effort="medium"', calls[0])

    def test_a_badly_named_brief_is_refused(self) -> None:
        self.brief = self.folder / "brief.md"
        self.brief.write_text("Budget reservation: 20261206-aaaaaaaa", encoding="utf-8")
        returncode, calls, _ = self.run_main(["--kind", IMPLEMENTATION, "--work", "exact"])

        self.assertEqual(returncode, review.REFUSED_EXIT)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
