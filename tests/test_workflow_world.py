#!/usr/bin/env python3
"""Tests for WorkflowWorld.answer_gh_in_process in workflow_world.py: which gh calls it answers in this process, that
those answers match the shim's, and that a crash of the double fails the test."""

from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest import mock

import github_double
from workflow_world import (
    BASE,
    BIN_FOLDER,
    ENCODING,
    EXECUTABLE_MODE,
    GH_PROGRAM,
    PATH_VARIABLE,
    WorkflowWorld,
    add_scripts_path,
)

add_scripts_path()
command_deadline = importlib.import_module("command_deadline")
POLICY = {"mode": "pull-request", "base": BASE, "requiredChecks": ["checks"]}
VIEW_CALL = [GH_PROGRAM, "pr", "view", "1", "--json", "number,state,headRefName"]
REF_CALL = [GH_PROGRAM, "api", "repos/{owner}/{repo}/git/ref/heads/main", "--jq", ".object.sha"]
MISSING_CALL = [GH_PROGRAM, "api", "repos/{owner}/{repo}/no-such-path"]
CAPTURED: dict[str, Any] = {"capture_output": True}
TEXT: dict[str, Any] = {**CAPTURED, "text": True, "encoding": ENCODING}
OTHER_GH = "#!/bin/sh\necho other\n"
TIMEOUT_SECONDS = 120


class AnswerGhInProcessTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = WorkflowWorld(POLICY)
        self.addCleanup(self.world.close)
        self.worktree = self.world.add_worktree("task-a")
        self.world.commit_file(self.worktree, "a.txt", "a\n", "Feat: add a.txt")
        self.world.open_pull_request(1, "task-a", self.worktree)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.worktree)

    @contextmanager
    def in_world(self) -> Iterator[mock.MagicMock]:
        """The world's environment and in-process answers, with the double's main watched to tell where a call ran."""
        with (
            mock.patch.dict(os.environ, self.world.environment, clear=True),
            mock.patch.object(github_double, "main", wraps=github_double.main) as main,
            self.world.answer_gh_in_process(),
        ):
            yield main

    def run_in_world(self, arguments: Sequence[Any], check: bool = False, **options: Any) -> tuple[Any, bool]:
        with self.in_world() as main:
            result = subprocess.run(arguments, check=check, **options)
        return result, main.called

    def run_shim(self, arguments: list[str], **options: Any) -> subprocess.CompletedProcess[Any]:
        return subprocess.run(arguments, env=self.world.environment, check=False, **options)

    def read_last_call_folder(self) -> str:
        calls = (self.world.state_folder / "calls.jsonl").read_text(encoding=ENCODING).splitlines()

        return str(json.loads(calls[-1])["cwd"])

    def test_answers_text_and_bytes_as_the_shim_does(self) -> None:
        for arguments in (VIEW_CALL, REF_CALL):
            with self.subTest(arguments=arguments):
                text, answered_here = self.run_in_world(arguments, **TEXT)
                raw, _ = self.run_in_world(arguments, **CAPTURED)
                shim = self.run_shim(arguments, **TEXT)

                self.assertTrue(answered_here)
                self.assertEqual(text.returncode, shim.returncode)
                self.assertEqual((text.stdout, text.stderr), (shim.stdout, shim.stderr))
                self.assertEqual(raw.stdout, shim.stdout.encode(ENCODING))

    def test_answers_a_call_through_the_sleep_counting_runner(self) -> None:
        """The tools run gh through command_deadline.run_within, which subprocess.run never sees (review,
        2027-01-01)."""
        with self.in_world() as main:
            answer = command_deadline.run_within(VIEW_CALL, TIMEOUT_SECONDS, text=True, encoding=ENCODING)
        shim = self.run_shim(VIEW_CALL, **TEXT)

        self.assertTrue(main.called)
        self.assertEqual((answer.returncode, answer.stdout, answer.stderr), (shim.returncode, shim.stdout, shim.stderr))

    def test_a_group_run_or_a_run_with_its_own_options_still_runs_the_shim(self) -> None:
        own_options: dict[str, dict[str, Any]] = {
            "environment": {"env": self.world.environment},
            "errors": {"errors": "strict"},
        }

        with self.in_world() as main:
            answer = command_deadline.run_group_within(VIEW_CALL, TIMEOUT_SECONDS)
        self.assertFalse(main.called)
        self.assertEqual(answer.returncode, 0)
        for name, options in own_options.items():
            with self.subTest(name), self.in_world() as main:
                answer = command_deadline.run_within(VIEW_CALL, TIMEOUT_SECONDS, text=True, **options)
                self.assertFalse(main.called)
                self.assertEqual(answer.returncode, 0)

    def test_a_failing_answer_keeps_its_exit_code_and_message(self) -> None:
        answer, answered_here = self.run_in_world(MISSING_CALL, **TEXT)
        shim = self.run_shim(MISSING_CALL, **TEXT)

        self.assertTrue(answered_here)
        self.assertEqual((answer.returncode, answer.stderr), (shim.returncode, shim.stderr))
        self.assertNotEqual(answer.returncode, 0)

    def test_answers_in_the_folder_given_and_returns_to_the_current_one(self) -> None:
        before = os.getcwd()
        _, answered_here = self.run_in_world(VIEW_CALL, cwd=self.world.original, **TEXT)

        self.assertTrue(answered_here)
        self.assertEqual(os.getcwd(), before)
        self.assertEqual(self.read_last_call_folder(), str(self.world.original))

    def test_a_missing_folder_fails_as_subprocess_run_does(self) -> None:
        for folder in ("", str(self.world.root / "missing")):
            with self.subTest(folder=folder), self.assertRaises(FileNotFoundError):
                self.run_in_world(VIEW_CALL, cwd=folder, **TEXT)
            self.assertEqual(os.getcwd(), str(self.worktree))

    def test_answers_every_supported_form_of_a_call(self) -> None:
        cases = {
            "argument tuple": (tuple(VIEW_CALL), TEXT),
            "no input": (VIEW_CALL, {**TEXT, "stdin": subprocess.DEVNULL}),
            "encoding alone": (VIEW_CALL, {**CAPTURED, "encoding": ENCODING}),
            "positive timeout": (VIEW_CALL, {**TEXT, "timeout": 30}),
        }

        for name, (arguments, options) in cases.items():
            with self.subTest(name):
                result, answered_here = self.run_in_world(arguments, **options)

                self.assertTrue(answered_here)
                self.assertEqual(result.returncode, 0)
                self.assertIsInstance(result.stdout, str)

    def test_calls_it_cannot_answer_as_the_shim_run_as_a_process(self) -> None:
        cases = {
            "own environment": {**TEXT, "env": self.world.environment},
            "check": {**TEXT, "check": True},
            "input pipe": {**TEXT, "stdin": subprocess.PIPE},
            "option outside the list": {**TEXT, "errors": "strict"},
            "other encoding": {**CAPTURED, "encoding": "latin-1"},
            "no capture": {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE},
        }

        for name, options in cases.items():
            with self.subTest(name):
                result, answered_here = self.run_in_world(VIEW_CALL, **options)

                self.assertFalse(answered_here)
                self.assertEqual(result.returncode, 0)

    def test_a_non_positive_timeout_runs_as_a_process(self) -> None:
        with self.assertRaises(subprocess.TimeoutExpired):
            self.run_in_world(VIEW_CALL, timeout=0, **TEXT)

    def test_a_non_text_argument_fails_as_subprocess_run_does(self) -> None:
        with self.assertRaises(TypeError):
            self.run_in_world([GH_PROGRAM, "pr", "view", 1], **TEXT)

    def test_a_null_character_in_an_argument_fails_as_subprocess_run_does(self) -> None:
        with self.assertRaises(ValueError):
            self.run_in_world([GH_PROGRAM, "pr", "view", "1\x00"], **TEXT)

    def test_a_changed_shim_or_another_gh_first_on_path_runs_as_a_process(self) -> None:
        other_folder = Path(tempfile.mkdtemp())
        other_gh = other_folder / GH_PROGRAM

        self.addCleanup(shutil.rmtree, other_folder)
        other_gh.write_text(OTHER_GH, encoding=ENCODING)
        other_gh.chmod(EXECUTABLE_MODE)
        shadowing_path = f"{other_folder}{os.pathsep}{self.world.environment[PATH_VARIABLE]}"

        with mock.patch.dict(self.world.environment, {PATH_VARIABLE: shadowing_path}):
            shadowed, shadowed_here = self.run_in_world(VIEW_CALL, **TEXT)
        shutil.copy(other_gh, self.world.root / BIN_FOLDER / GH_PROGRAM)
        changed, changed_here = self.run_in_world(VIEW_CALL, **TEXT)

        self.assertEqual((shadowed.stdout, shadowed_here), ("other\n", False))
        self.assertEqual((changed.stdout, changed_here), ("other\n", False))

    def test_an_answer_delay_or_another_state_folder_runs_as_a_process(self) -> None:
        other_state = self.world.root / "other-github"

        shutil.copytree(self.world.state_folder, other_state)
        with mock.patch.dict(self.world.environment, {github_double.STATE_VARIABLE: str(other_state)}):
            _, other_here = self.run_in_world(VIEW_CALL, **TEXT)

        self.assertFalse(other_here)
        for key in github_double.DELAY_KEYS:
            with self.subTest(key):
                state = self.world.load_state()

                self.world.update_state(**{key: 0.01})
                _, delayed_here = self.run_in_world(REF_CALL, **TEXT)
                self.world.save_state(state)

                self.assertFalse(delayed_here)

    def test_an_unreadable_state_runs_as_a_process(self) -> None:
        state_file = self.world.state_folder / github_double.STATE_FILE

        state_file.write_text("{", encoding=ENCODING)
        result, answered_here = self.run_in_world(VIEW_CALL, **TEXT)

        self.assertFalse(answered_here)
        self.assertNotEqual(result.returncode, 0)

    def test_a_crash_of_the_double_fails_even_when_the_caller_catches_it(self) -> None:
        caught = []

        with (
            self.assertRaisesRegex(AssertionError, "github_double crashed"),
            mock.patch.dict(os.environ, self.world.environment, clear=True),
            mock.patch.object(github_double, "dispatch", side_effect=KeyError("broken double")),
            self.world.answer_gh_in_process(),
        ):
            try:
                subprocess.run(VIEW_CALL, check=False, **TEXT)
            except KeyError as error:
                caught.append(error)
        self.assertEqual(len(caught), 1)
        self.assertEqual(os.getcwd(), str(self.worktree))


if __name__ == "__main__":
    unittest.main()
