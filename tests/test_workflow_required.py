"""Tests for the commit wrapper's refusal without a recorded workflow, and for the direct and team modes."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import BASE, ENCODING, POLICY_FILE, SCRIPTS_DIRECTORY, WorkflowWorld, load_script

COMMIT_WRAPPER = SCRIPTS_DIRECTORY / "claude-commit.py"
GUARD_HOOK = SCRIPTS_DIRECTORY / "worktree-guard-hook.py"
EXIT_GIT_ERROR = 1
EXIT_USAGE = 4
EXIT_NO_WORKFLOW = 11
DIRECT_POLICY = {"mode": "direct", "base": BASE}
TEAM_POLICY = {"mode": "team", "base": "dev"}
PULL_REQUEST_POLICY = {"mode": "pull-request", "base": BASE, "requiredChecks": ["checks"]}
MESSAGE = "Fix: record a note for the workflow test\n\n- first reason\n- second reason\n- third reason"
SUBJECT = MESSAGE.splitlines()[0]
NOTE_FILE = "note.txt"
SESSION_VARIABLE = "CLAUDE_CODE_SESSION_ID"
CONFIG_DIRECTORY_VARIABLE = "CLAUDE_CONFIG_DIR"
EXCLUDE_FILE = Path(".git") / "info" / "exclude"
DENY = "deny"
PASS = "pass"


def _read_exit_code(check: Callable[[], None]) -> int | str | None:
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            check()
        return None
    except SystemExit as exited:
        return exited.code


class WorkflowRequiredTest(unittest.TestCase):
    def test_commits_nothing_without_a_workflow(self) -> None:
        world = self._make_world(None)
        head = world.git(world.original, "rev-parse", "HEAD")
        result = self._run_wrapper(world, world.original)

        self.assertEqual(result.returncode, EXIT_NO_WORKFLOW, result.stdout + result.stderr)
        self.assertIn("records no Git workflow", result.stdout + result.stderr)
        self.assertEqual(world.git(world.original, "rev-parse", "HEAD"), head)
        self.assertEqual(world.git(world.original, "diff", "--cached", "--name-only"), "")

    def test_commits_nothing_when_the_workflow_cannot_be_read(self) -> None:
        cases = [(b"{not json", "not valid JSON"), (b"\xff\xfe", "cannot be read")]

        for content, reason in cases:
            with self.subTest(reason=reason):
                world = self._make_world(None)

                (world.original / POLICY_FILE).write_bytes(content)
                result = self._run_wrapper(world, world.original)
                self.assertEqual(result.returncode, EXIT_NO_WORKFLOW, result.stdout + result.stderr)
                self.assertIn(reason, result.stdout + result.stderr)

    def test_direct_and_team_workflows_commit(self) -> None:
        worlds = {"direct": self._make_world(DIRECT_POLICY), "team": self._make_team_world()}

        for name, world in worlds.items():
            with self.subTest(workflow=name):
                result = self._run_wrapper(world, world.original)

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(world.git(world.original, "log", "-1", "--format=%s"), SUBJECT)

    def test_commits_nothing_while_the_environment_moves_the_commit_check(self) -> None:
        """The install's link runs .githooks/pre-commit of the working tree Git is pointed at, so another tree's script
        could stand in for the check, and a one-run core.hooksPath hides it (Carbon review of #227, 2026-12-27)."""
        world = self._make_world(DIRECT_POLICY)
        elsewhere = world.root / "elsewhere"
        settings = world.root / "swapped-settings"
        unreadable = world.root / "unreadable-settings"
        blank = world.root / "blank-settings"
        one_run_setting = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.hooksPath",
            "GIT_CONFIG_VALUE_0": str(elsewhere),
        }
        cases = {
            "GIT_WORK_TREE": ({"GIT_DIR": str(world.original / ".git"), "GIT_WORK_TREE": str(elsewhere)}, EXIT_USAGE),
            "GIT_DIR": ({"GIT_DIR": str(world.original / ".git")}, EXIT_USAGE),
            "GIT_COMMON_DIR": ({"GIT_COMMON_DIR": str(elsewhere)}, EXIT_USAGE),
            "GIT_CONFIG": ({"GIT_CONFIG": str(blank), **one_run_setting}, EXIT_USAGE),
            "command": (one_run_setting, EXIT_USAGE),
            "global": ({"GIT_CONFIG_GLOBAL": str(settings)}, EXIT_USAGE),
            "system": ({"GIT_CONFIG_NOSYSTEM": "0", "GIT_CONFIG_SYSTEM": str(settings)}, EXIT_USAGE),
            "could not read": ({"GIT_CONFIG_GLOBAL": str(unreadable)}, EXIT_GIT_ERROR),
        }
        head = world.git(world.original, "rev-parse", "HEAD")

        elsewhere.mkdir()
        settings.write_text(f"[core]\n\thooksPath = {elsewhere}\n", encoding=ENCODING)
        unreadable.write_text("[core\n", encoding=ENCODING)
        blank.write_text("", encoding=ENCODING)
        for name, (variables, exit_code) in cases.items():
            with self.subTest(name):
                result = self._run_wrapper(world, world.original, variables)

                self.assertEqual(result.returncode, exit_code, result.stdout + result.stderr)
                self.assertIn(name, result.stdout + result.stderr)
                self.assertEqual(world.git(world.original, "rev-parse", "HEAD"), head)

    def test_commits_while_the_repository_sets_its_own_hooks_folder_over_the_user_settings(self) -> None:
        """Git uses the last core.hooksPath it reads, so a repository's own one wins over the user's (Carbon review,
        2026-12-27)."""
        world = self._make_world(DIRECT_POLICY)
        settings = world.root / "user-settings"
        hooks = world.root / "repository-hooks"

        hooks.mkdir()
        settings.write_text(f"[core]\n\thooksPath = {world.root / 'elsewhere'}\n", encoding=ENCODING)
        world.git(world.original, "config", "core.hooksPath", str(hooks))
        result = self._run_wrapper(world, world.original, {"GIT_CONFIG_GLOBAL": str(settings)})

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_reads_only_whole_hooks_path_entries(self) -> None:
        wrapper = load_script("claude-commit")
        local = "local\0file:.git/config\0.githooks\0"
        user = "global\0file:user\0hooks\0"
        cases = {
            "unset": (1, "", None),
            "local": (0, local, None),
            "the user's under the repository's": (0, f"{user}{local}", None),
            "the user's": (0, f"{local}{user}", EXIT_USAGE),
            "a cut entry": (0, local[:-1], EXIT_GIT_ERROR),
            "a cut second entry": (0, f"{local}global", EXIT_GIT_ERROR),
            "a missing field": (0, "local\0.githooks\0", EXIT_GIT_ERROR),
            "an error": (3, "", EXIT_GIT_ERROR),
            "unset with output": (1, user, EXIT_GIT_ERROR),
        }

        for name, (exit_code, stdout, expected) in cases.items():
            answer = subprocess.CompletedProcess([], exit_code, stdout=stdout, stderr="")

            with self.subTest(name), mock.patch.object(wrapper, "run_git", return_value=answer):
                self.assertEqual(_read_exit_code(wrapper.check_hooks_path_scopes), expected)

    def test_worktree_of_a_team_repository_reads_the_original_checkout_copy(self) -> None:
        world = self._make_team_world()
        worktree = world.add_worktree("task-a")
        result = self._run_wrapper(world, worktree)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(world.git(worktree, "log", "-1", "--format=%s"), SUBJECT)

    def test_folder_outside_a_repository_is_reported_as_such(self) -> None:
        world = self._make_world(None)
        folder = world.root / "plain"

        folder.mkdir()
        result = self._run_wrapper(world, folder)
        self.assertEqual(result.returncode, EXIT_GIT_ERROR, result.stdout + result.stderr)
        self.assertIn("not inside a Git repository", result.stdout + result.stderr)

    def test_worktree_guard_leaves_checkouts_without_worktrees_writable(self) -> None:
        cases = [
            ("direct", self._make_world(DIRECT_POLICY), PASS),
            ("team", self._make_team_world(), PASS),
            ("pull-request", self._make_world(PULL_REQUEST_POLICY), DENY),
        ]

        for name, world, expected in cases:
            with self.subTest(workflow=name):
                self.assertEqual(self._run_guard_edit(world, world.original / "README.md"), expected)

    def test_cleanup_refuses_a_team_workflow(self) -> None:
        """Only a committed file reaches the mode check; a team's copy kept out of Git reads as no workflow."""
        world = self._make_world(TEAM_POLICY)
        cleanup = load_script("worktree-cleanup")

        with self.assertRaisesRegex(cleanup.PolicyError, "rules of its own"):
            cleanup.read_cleanup_policy(world.original)

    def test_cleanup_reads_a_direct_workflow_from_its_original_checkout(self) -> None:
        world = self._make_world(DIRECT_POLICY)
        cleanup = load_script("worktree-cleanup")

        self.assertEqual(cleanup.read_cleanup_policy(world.original).mode.value, "direct")

    def test_only_pull_request_and_local_integration_are_worktree_modes(self) -> None:
        policy = load_script("workflow_policy")
        expected = {"pull-request": True, "local-integration": True, "direct": False, "team": False}

        self.assertEqual({mode.value: mode.is_worktree_mode for mode in policy.WorkflowMode}, expected)

    def _make_world(self, policy: dict[str, Any] | None) -> WorkflowWorld:
        world = WorkflowWorld(policy)

        self.addCleanup(world.close)
        return world

    def _make_team_world(self) -> WorkflowWorld:
        """A team's repository keeps the file out of Git, so only this checkout sees it."""
        world = self._make_world(None)
        exclude = world.original / EXCLUDE_FILE

        world.write(world.original, POLICY_FILE, json.dumps(TEAM_POLICY))
        exclude.write_text(f"{exclude.read_text(encoding=ENCODING)}{POLICY_FILE}\n", encoding=ENCODING)
        return world

    def _make_environment(self, world: WorkflowWorld) -> dict[str, str]:
        config_directory = world.root / "claude"
        environment = {**world.environment, CONFIG_DIRECTORY_VARIABLE: str(config_directory)}

        config_directory.mkdir(exist_ok=True)
        environment.pop(SESSION_VARIABLE, None)
        return environment

    def _run_wrapper(
        self, world: WorkflowWorld, checkout: Path, variables: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        world.write(checkout, NOTE_FILE, "note\n")
        return subprocess.run(
            [sys.executable, str(COMMIT_WRAPPER), MESSAGE, NOTE_FILE],
            env={**self._make_environment(world), **(variables or {})},
            cwd=checkout,
            capture_output=True,
            text=True,
            check=False,
        )

    def _run_guard_edit(self, world: WorkflowWorld, path: Path) -> str:
        tool_input = {"file_path": str(path)}
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Edit",
            "tool_input": tool_input,
            "cwd": str(path.parent),
        }
        result = subprocess.run(
            [sys.executable, str(GUARD_HOOK)],
            input=json.dumps(payload),
            env=self._make_environment(world),
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.stderr, "")
        if result.stdout.strip():
            return str(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"])
        else:
            return PASS


if __name__ == "__main__":
    unittest.main()
