#!/usr/bin/env python3
"""Tests that the Git guards and the commit wrapper refuse what they cannot finish judging.

A guard that could not read what it needs, or failed while judging, must not read that as safe (user decision,
2026-11-24): the folder guard and the shell guard refuse the call, and the commit wrapper commits nothing.
"""

from __future__ import annotations

import functools
import importlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

from owner_world import CALL_RAN, HOOK_REFUSAL, USER_REFUSAL, write_result_line
from workflow_world import BASE, SCRIPTS_DIRECTORY, WorkflowWorld, load_script

workflow_policy = load_script("workflow_policy")
folder_owner = load_script("folder_owner")
shell_guard = load_script("shell-guard-hook")
claude_commit = load_script("claude-commit")
pr_merge = load_script("pr-merge")
local_integrate = load_script("local-integrate")
path_listing = importlib.import_module("path_listing")
session_writes = importlib.import_module("session_writes")
own_lines = importlib.import_module("own_lines")
session_lineage = importlib.import_module("session_lineage")

WORKTREE_GUARD = SCRIPTS_DIRECTORY / "worktree-guard-hook.py"
SHELL_GUARD = SCRIPTS_DIRECTORY / "shell-guard-hook.py"
POLICY = {"mode": "pull-request", "base": BASE, "requiredChecks": ["checks"]}
SESSION_ID = "guard-failure-test"
DENY = "deny"
ASK = "ask"
PASS = "pass"
FAILED = "the hook failed"
ENCODING = "utf-8"
NOTES = "notes.md"
GONE = "gone-from-the-working-tree.md"
HEAD_OBJECT = "0" * 40
SUBMODULE_COMMIT = "1" * 40
REGULAR_FILE_MODE = "100644"
STARTED_SECONDS = 100.0
BROKEN_POLICIES = ["{", '{"mode": "pull-requests", "base": "main", "requiredChecks": ["checks"]}']
FOLDER_GUARD_REFUSAL = "The folder guard could not finish judging this call"
READ_ONLY_REFUSAL = "so it stays read-only"
INCLUDE_COMMAND = "python3 ~/.claude/scripts/claude-commit.py --include-unrecorded README.md 'Fix: x' README.md"
GIT_SETTINGS = ("-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "protocol.file.allow=always")
GIT_FAILURE = subprocess.CompletedProcess([], 128, stdout="", stderr="fatal")
BLOB_FAILURE = subprocess.CompletedProcess([], 128, stdout=b"", stderr=b"fatal")
RESTORE_FROM_HEAD = ("--source=HEAD", "--staged", "--worktree")
OFFER_CALL = session_lineage.CallReference("toolu_offer", "offer-transcript.jsonl")
APPROVAL_EXPIRED_SECONDS = 31 * 60


def has_object(repository: Path, name: str | None) -> bool:
    result = subprocess.run(
        ["git", "-C", str(repository), "cat-file", "-e", str(name)], capture_output=True, check=False
    )

    return result.returncode == 0


def decide_with_environment(variables: dict[str, str], command: str, folder: Path) -> dict[str, Any] | None:
    """The shell guard's decision on a line, run with these variables set."""
    with mock.patch.dict(os.environ, variables):
        return shell_guard.decide(command, str(folder), None)


def run_git(folder: Path, *arguments: str) -> None:
    """Git with the test's own identity and none of this computer's settings."""
    inherited = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    environment = {**inherited, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    command = ["git", *GIT_SETTINGS, "-C", str(folder), *arguments]

    subprocess.run(command, env=environment, capture_output=True, check=True)


class GuardRun:
    """One guard run: its decision, reason, and error output."""

    def __init__(self, result: subprocess.CompletedProcess[str]) -> None:
        output = json.loads(result.stdout)["hookSpecificOutput"] if result.stdout.strip() else {}

        self.returncode = result.returncode
        self.decision = output.get("permissionDecision", PASS) if result.returncode == 0 else FAILED
        self.reason = output.get("permissionDecisionReason", "")
        self.stderr = result.stderr


class GuardWorld:
    def __init__(self) -> None:
        self.world = WorkflowWorld(POLICY)
        self.worktree = self.world.add_worktree("task-a")
        self.config_directory = self.world.root / "claude"
        self.config_directory.mkdir()

    def close(self) -> None:
        self.world.close()

    def run(self, script: Path, payload: dict[str, Any], environment: dict[str, str] | None = None) -> GuardRun:
        base = {**self.world.environment, "CLAUDE_CONFIG_DIR": str(self.config_directory)}
        result = subprocess.run(
            [sys.executable, str(script)],
            input=json.dumps(payload),
            env={**base, **(environment or {})},
            capture_output=True,
            text=True,
            check=False,
        )

        return GuardRun(result)

    def make_payload(self, tool_name: str, tool_input: dict[str, str], cwd: Path) -> dict[str, Any]:
        return {
            "hook_event_name": "PreToolUse",
            "session_id": SESSION_ID,
            "tool_use_id": "call-1",
            "tool_name": tool_name,
            "tool_input": tool_input,
            "cwd": str(cwd),
        }


class WorktreeGuardFailureTest(unittest.TestCase):
    def setUp(self) -> None:
        self.guard = GuardWorld()
        self.addCleanup(self.guard.close)
        self.original = self.guard.world.original
        self.policy = self.original / workflow_policy.POLICY_FILE

    def edit(self, path: Path, environment: dict[str, str] | None = None) -> GuardRun:
        payload = self.guard.make_payload("Edit", {"file_path": str(path)}, self.original)

        return self.guard.run(WORKTREE_GUARD, payload, environment)

    def test_a_broken_workflow_file_refuses_writes_in_the_original_checkout(self) -> None:
        for text in BROKEN_POLICIES:
            with self.subTest(text=text):
                self.policy.write_text(text, encoding=ENCODING)
                run = self.edit(self.original / "README.md")

                self.assertEqual(run.decision, DENY)
                self.assertIn("PolicyError", run.reason)

    def test_a_workflow_path_that_is_a_folder_refuses_writes_in_the_original_checkout(self) -> None:
        self.policy.unlink()
        self.policy.mkdir()
        run = self.edit(self.original / "README.md")

        self.assertEqual(run.decision, DENY)
        self.assertIn("is not a file", run.reason)

    def test_a_broken_workflow_file_restored_from_a_terminal_brings_the_protection_back(self) -> None:
        """The repair runs outside the hooks, so it does not depend on the guard it repairs, and it takes the file from
        the last commit, so a staged break is undone too."""
        restore = ["git", "-C", str(self.original), "restore", *RESTORE_FROM_HEAD, self.policy.name]
        restore_call = self.guard.make_payload("Bash", {"command": shlex.join(restore)}, self.original)
        readme = self.original / "README.md"

        self.policy.write_text("{", encoding=ENCODING)
        self.guard.world.git(self.original, "add", self.policy.name)
        broken = self.edit(readme)
        restore_through_the_guard = self.guard.run(WORKTREE_GUARD, restore_call)

        subprocess.run(restore, env=self.guard.world.environment, capture_output=True, check=True)
        restored = self.edit(readme)
        reading = self.guard.run(
            WORKTREE_GUARD, self.guard.make_payload("Bash", {"command": "cat README.md"}, self.original)
        )

        self.assertEqual((broken.decision, restore_through_the_guard.decision), (DENY, DENY))
        self.assertIn("PolicyError", broken.reason)
        self.assertEqual(restored.decision, DENY)
        self.assertIn(READ_ONLY_REFUSAL, restored.reason)
        self.assertEqual(reading.decision, PASS)
        self.assertEqual(self.guard.world.git(self.original, "status", "--porcelain"), "")

    def test_a_broken_workflow_file_in_the_last_commit_is_restored_from_an_earlier_one(self) -> None:
        """When a broken file was committed, the last commit is no good source; the one before it is."""
        self.policy.write_text("{", encoding=ENCODING)
        self.guard.world.git(self.original, "commit", "-q", "-am", "Chore: break the workflow file")
        broken = self.edit(self.original / "README.md")
        restore = ["git", "-C", str(self.original), "restore", "--source=HEAD~1", "--staged", "--worktree", "--"]

        subprocess.run([*restore, self.policy.name], env=self.guard.world.environment, capture_output=True, check=True)
        restored = self.edit(self.original / "README.md")
        staged = self.guard.world.git(
            self.original, "diff", "--cached", "--name-only", "HEAD~1", "--", self.policy.name
        )

        self.assertIn("PolicyError", broken.reason)
        self.assertEqual(restored.decision, DENY)
        self.assertIn(READ_ONLY_REFUSAL, restored.reason)
        self.assertEqual(staged, "")

    def test_a_staged_copy_unlike_the_file_is_kept_aside_before_the_restore(self) -> None:
        """The two documented looks before a restore show and keep both copies, which the restore then drops."""
        staged_text = '{"mode": "staged only"}'
        working_text = '{"mode": "working only"}'

        self.policy.write_text(staged_text, encoding=ENCODING)
        self.guard.world.git(self.original, "add", self.policy.name)
        self.policy.write_text(working_text, encoding=ENCODING)
        kept_staged = self.guard.world.git(self.original, "show", f":{self.policy.name}")
        kept_working = self.policy.read_text(encoding=ENCODING)
        restore = ["git", "-C", str(self.original), "restore", *RESTORE_FROM_HEAD, self.policy.name]

        subprocess.run(restore, env=self.guard.world.environment, capture_output=True, check=True)
        self.assertEqual((kept_staged, kept_working), (staged_text, working_text))
        self.assertEqual(self.guard.world.git(self.original, "status", "--porcelain"), "")

    def test_a_git_entry_that_cannot_be_read_refuses_writes_there(self) -> None:
        folder = self.guard.world.root / "looping"

        folder.mkdir()
        (folder / ".git").symlink_to(folder / ".git")
        run = self.guard.run(
            WORKTREE_GUARD, self.guard.make_payload("Edit", {"file_path": str(folder / "x.md")}, folder)
        )

        self.assertEqual(run.decision, DENY)
        self.assertIn(FOLDER_GUARD_REFUSAL, run.reason)

    def test_a_gap_record_that_cannot_be_read_refuses_accepting_its_gaps(self) -> None:
        worktree = folder_owner.find_linked_worktree(self.guard.worktree)
        command = f"python3 ~/.claude/scripts/claude-commit.py --accept-gaps 'Fix: x' {NOTES}"

        self.assertIsNotNone(worktree)
        worktree.gaps_file.write_text("{}\n", encoding=ENCODING)
        worktree.gaps_file.chmod(0o000)
        self.addCleanup(worktree.gaps_file.chmod, 0o644)
        run = self.guard.run(WORKTREE_GUARD, self.guard.make_payload("Bash", {"command": command}, self.guard.worktree))

        self.assertEqual(run.decision, DENY)
        self.assertIn("OwnerFileError", run.reason)

    def test_worktree_records_that_cannot_be_listed_refuse_removing_a_folder_that_may_hold_one(self) -> None:
        records = self.original / ".git" / "worktrees"
        command = {"command": f"rm -rf {self.original / '.claude'}"}

        records.chmod(0o000)
        self.addCleanup(records.chmod, 0o755)
        run = self.guard.run(WORKTREE_GUARD, self.guard.make_payload("Bash", command, self.guard.world.root))

        self.assertEqual(run.decision, DENY)
        self.assertIn("PermissionError", run.reason)

    def test_a_call_from_an_unknown_session_is_refused_only_where_a_worktree_is_touched(self) -> None:
        inside_file = {"file_path": str(self.guard.worktree / "README.md")}
        outside_file = {"file_path": str(self.guard.world.root / "notes.txt")}
        inside = self.guard.make_payload("Edit", inside_file, self.original)
        outside = self.guard.make_payload("Edit", outside_file, self.original)

        for payload in (inside, outside):
            payload.pop("session_id")
        self.assertEqual(self.guard.run(WORKTREE_GUARD, inside).decision, DENY)
        self.assertEqual(self.guard.run(WORKTREE_GUARD, outside).decision, PASS)

    def test_git_that_cannot_run_refuses_a_write_it_must_check(self) -> None:
        empty_path = self.guard.world.root / "no-programs"

        empty_path.mkdir()
        run = self.edit(self.original / "claude-plans" / "plan-x.md", {"PATH": str(empty_path)})

        self.assertEqual(run.decision, DENY)
        self.assertIn("FileNotFoundError", run.reason)

    def test_a_garbled_worktree_link_refuses_writes_there(self) -> None:
        (self.guard.worktree / ".git").write_text("nonsense\n", encoding=ENCODING)
        run = self.edit(self.guard.worktree / "README.md")

        self.assertEqual(run.decision, DENY)
        self.assertIn("names no Git folder", run.reason)

    def test_a_new_worktree_whose_note_cannot_be_kept_is_refused(self) -> None:
        notes = self.guard.config_directory / "folder-owner"
        command = {"command": f"git worktree add -q -b task-b {self.original / '.claude' / 'worktrees' / 'task-b'}"}
        payload = self.guard.make_payload("Bash", command, self.original)

        notes.write_text("", encoding=ENCODING)
        refused = self.guard.run(WORKTREE_GUARD, payload)
        notes.unlink()
        kept = self.guard.run(WORKTREE_GUARD, payload)

        self.assertEqual(refused.decision, DENY)
        self.assertIn(FOLDER_GUARD_REFUSAL, refused.reason)
        self.assertEqual(kept.decision, PASS)

    def test_a_new_worktree_note_that_cannot_be_read_after_the_call_shows_a_hook_error(self) -> None:
        note = self.guard.config_directory / "folder-owner" / "pending-adds" / "call-1.json"
        command = {"command": f"git worktree add -q -b task-b {self.original / '.claude' / 'worktrees' / 'task-b'}"}
        payload = {
            **self.guard.make_payload("Bash", command, self.original),
            "hook_event_name": "PostToolUse",
            "tool_response": {},
        }

        note.parent.mkdir(parents=True)
        note.write_text("{", encoding=ENCODING)
        run = self.guard.run(WORKTREE_GUARD, payload)

        self.assertEqual(run.returncode, 1)
        self.assertIn("worktree-guard-hook", run.stderr)


class ShellGuardFailureTest(unittest.TestCase):
    def setUp(self) -> None:
        self.guard = GuardWorld()
        self.addCleanup(self.guard.close)
        self.original = self.guard.world.original

    def bash(self, command: str, cwd: Path) -> GuardRun:
        return self.guard.run(SHELL_GUARD, self.guard.make_payload("Bash", {"command": command}, cwd))

    def decide_with(self, failing: str, command: str) -> dict[str, str]:
        """The shell guard's decision, judged here, while one of its checks fails."""
        environment = {"CLAUDE_CONFIG_DIR": str(self.guard.config_directory)}

        with (
            mock.patch.dict(os.environ, environment),
            mock.patch.object(shell_guard, failing, side_effect=RuntimeError("boom")),
        ):
            output = shell_guard.decide(command, str(self.original), SESSION_ID)
        self.assertIsNotNone(output)
        return output["hookSpecificOutput"]

    def test_input_that_is_not_json_exits_one_for_the_settings_entry_to_block(self) -> None:
        result = subprocess.run(
            [sys.executable, str(SHELL_GUARD)],
            input="not json",
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual((result.returncode, result.stdout), (1, ""))

    def test_a_failing_check_keeps_the_refusal_another_check_found(self) -> None:
        output = self.decide_with("find_production_reasons", "git commit -m x")

        self.assertEqual(output["permissionDecision"], DENY)
        self.assertIn(shell_guard.COMMIT_REASON, output["permissionDecisionReason"])

    def test_a_failing_check_that_asks_says_the_guard_could_not_judge(self) -> None:
        """Each asking check that fails asks with the unjudged test as its first line (decision 2026-12-20)."""
        cases = {
            "find_production_reasons": "운영 모드 검사",
            "find_session_start_reasons": "세션 시작 검사",
            "find_reopen_option_reasons": "다시 열기 옵션 검사",
            "find_surface_reasons": "탭 종류 검사",
        }

        for failing, check in cases.items():
            with self.subTest(failing=failing):
                output = self.decide_with(failing, "ls")
                reason = output["permissionDecisionReason"]

                self.assertEqual(output["permissionDecision"], ASK)
                self.assertTrue(reason.startswith("여쭙는 까닭: 감시가 판단하지 못한 일.\n"), reason)
                self.assertIn(check, reason)

    def test_a_failing_git_check_refuses_even_where_it_would_ask(self) -> None:
        output = self.decide_with("find_push_reasons", "git push")

        self.assertEqual(output["permissionDecision"], DENY)
        self.assertIn("push check", output["permissionDecisionReason"])

    def test_a_repository_whose_config_git_cannot_read_refuses_pushes_and_staging(self) -> None:
        with (self.guard.worktree / ".git").open(encoding=ENCODING) as git_file:
            git_directory = Path(git_file.read().split(":", 1)[1].strip())
        config = git_directory.parent.parent / "config"

        with config.open("a", encoding=ENCODING) as config_file:
            config_file.write("[broken\n")
        for command in ("git push", "git add -A"):
            with self.subTest(command=command):
                run = self.bash(command, self.guard.worktree)

                self.assertEqual(run.decision, DENY)
                self.assertIn("GitReadError", run.reason)

    def test_staging_a_file_whose_content_cannot_be_read_is_refused(self) -> None:
        key = self.guard.worktree / "server.pem"

        key.write_text("not a key\n", encoding=ENCODING)
        key.chmod(0o000)
        self.addCleanup(key.chmod, 0o644)
        run = self.bash("git add server.pem", self.guard.worktree)

        self.assertEqual(run.decision, DENY)
        self.assertIn("credential check", run.reason)

    def test_a_git_location_from_the_environment_or_an_option_keeps_the_credential_check(self) -> None:
        """A folder outside any repository skips the staging check only when nothing else names a repository."""
        elsewhere = self.guard.world.root / "elsewhere"
        location = {"GIT_DIR": str(self.original / ".git"), "GIT_WORK_TREE": str(self.original)}
        payload = self.guard.make_payload("Bash", {"command": "git add -A"}, elsewhere)
        option_command = f"git --git-dir={self.original / '.git'} --work-tree={self.original} add -A"

        elsewhere.mkdir()
        (self.original / ".env").write_text("TOKEN=fake\n", encoding=ENCODING)
        from_environment = self.guard.run(SHELL_GUARD, payload, location)
        from_option = self.bash(option_command, elsewhere)
        outside_any_repository = self.guard.run(SHELL_GUARD, payload)

        self.assertEqual((from_environment.decision, from_option.decision), (DENY, DENY))
        self.assertIn(".env", from_environment.reason)
        self.assertIn(".env", from_option.reason)
        self.assertEqual(outside_any_repository.decision, PASS)

    def test_unrecorded_lines_whose_dialog_cannot_be_listed_are_refused(self) -> None:
        output = self.decide_with("name_include_contents", INCLUDE_COMMAND)

        self.assertEqual(output["permissionDecision"], DENY)
        self.assertIn("unrecorded lines check", output["permissionDecisionReason"])

    def test_judging_an_include_writes_no_dialog_record_until_the_hook_keeps_it(self) -> None:
        """A test or a replay judges a call without leaving a dialog the commit wrapper would accept; the hook keeps
        it once the answer is to ask (decision 2026-12-01)."""
        environment = {"CLAUDE_CONFIG_DIR": str(self.guard.config_directory)}

        with mock.patch.dict(os.environ, environment):
            offers = session_writes.get_record_directory() / SESSION_ID / "offered-includes.jsonl"
            judgment = shell_guard.judge(INCLUDE_COMMAND, str(self.original), SESSION_ID)
            was_written = offers.exists()
            output = shell_guard.store_offers(judgment, SESSION_ID, lambda: True, lambda: OFFER_CALL)

            self.assertTrue(offers.exists())
        self.assertFalse(was_written)
        self.assertTrue(judgment.offers)
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], ASK)

    def test_an_include_dialog_nobody_sees_writes_no_dialog_record(self) -> None:
        """An ask nobody would see is turned down (`dialog_relay.relay_unseen_ask`), so the commit wrapper must not
        later take its lines as shown (review of the plan, 2026-12-08)."""
        environment = {"CLAUDE_CONFIG_DIR": str(self.guard.config_directory)}

        with mock.patch.dict(os.environ, environment):
            offers = session_writes.get_record_directory() / SESSION_ID / "offered-includes.jsonl"
            judgment = shell_guard.judge(INCLUDE_COMMAND, str(self.original), SESSION_ID)
            output = shell_guard.store_offers(judgment, SESSION_ID, lambda: False, lambda: OFFER_CALL)

            self.assertFalse(offers.exists())
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], ASK)

    def test_judging_an_include_stores_no_object_until_the_hook_keeps_it(self) -> None:
        """Judging names the contents without storing them, so a refused call or a replay leaves the repository's
        objects as they were, and the hook stores the very contents it judged once it asks (review of the plan,
        2026-12-01)."""
        environment = {"CLAUDE_CONFIG_DIR": str(self.guard.config_directory)}

        (self.original / "README.md").write_text("a line no record shows\n", encoding="utf-8")
        with mock.patch.dict(os.environ, environment):
            judgment = shell_guard.judge(INCLUDE_COMMAND, str(self.original), SESSION_ID)
            blob = judgment.offers[0].blobs["README.md"]
            was_stored = has_object(self.original, blob)

            (self.original / "README.md").write_text("a later change\n", encoding="utf-8")
            shell_guard.store_offers(judgment, SESSION_ID, lambda: True, lambda: OFFER_CALL)
        self.assertFalse(was_stored)
        self.assertTrue(has_object(self.original, blob))

    def test_an_include_of_a_file_a_filter_program_reads_is_refused(self) -> None:
        """A filter program, such as Git LFS's, may write while the guard only judges, so the guard does not run it
        to show the contents and refuses the call (review of the plan, 2026-12-01), whatever the filter is named:
        `git check-attr` shows a filter named `set`, `unset`, or `unspecified` as it shows no filter (review of the
        code, 2026-12-02)."""
        (self.original / "README.md").write_text("a line no record shows\n", encoding="utf-8")
        for name in ["probe", "set", "unset", "unspecified"]:
            with self.subTest(filter=name):
                marker = self.original.parent / f"filter-{name}-ran"
                configure = ["git", "-C", str(self.original), "config", f"filter.{name}.clean", f"touch {marker}; cat"]

                (self.original / ".gitattributes").write_text(f"README.md filter={name}\n", encoding="utf-8")
                subprocess.run(configure, check=True)
                with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.guard.config_directory)}):
                    output = shell_guard.decide(INCLUDE_COMMAND, str(self.original), SESSION_ID)
                self.assertIsNotNone(output)
                self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], DENY)
                self.assertFalse(marker.exists())

    def test_an_include_git_would_store_otherwise_than_judged_is_refused(self) -> None:
        """Git converts the contents again as it stores them, so attributes changed between judging and asking would
        keep other contents than the dialog shows (review of the code, 2026-12-02)."""
        environment = {"CLAUDE_CONFIG_DIR": str(self.guard.config_directory)}

        (self.original / ".gitattributes").write_text("README.md -text\n", encoding="utf-8")
        (self.original / "README.md").write_bytes(b"a line no record shows\r\n")
        with mock.patch.dict(os.environ, environment):
            judgment = shell_guard.judge(INCLUDE_COMMAND, str(self.original), SESSION_ID)
            (self.original / ".gitattributes").write_text("README.md text\n", encoding="utf-8")
            output = shell_guard.store_offers(judgment, SESSION_ID, lambda: True, lambda: OFFER_CALL)
        self.assertEqual(judgment.output["hookSpecificOutput"]["permissionDecision"], ASK)
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], DENY)
        self.assertIn("than the guard judged", output["hookSpecificOutput"]["permissionDecisionReason"])

    def test_an_include_dialog_that_cannot_be_kept_with_its_call_is_refused(self) -> None:
        """The wrapper counts a dialog only by its call's transcript, so a dialog kept without it would be refused
        after the user approved it; the guard refuses at once instead."""
        environment = {"CLAUDE_CONFIG_DIR": str(self.guard.config_directory)}

        with mock.patch.dict(os.environ, environment):
            offers = session_writes.get_record_directory() / SESSION_ID / "offered-includes.jsonl"
            judgment = shell_guard.judge(INCLUDE_COMMAND, str(self.original), SESSION_ID)
            output = shell_guard.store_offers(judgment, SESSION_ID, lambda: True, lambda: None)

            self.assertFalse(offers.exists())
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], DENY)
        self.assertIn("no call id", output["hookSpecificOutput"]["permissionDecisionReason"])

    def test_a_dialog_record_that_cannot_be_written_refuses_the_call(self) -> None:
        environment = {"CLAUDE_CONFIG_DIR": str(self.guard.config_directory)}
        failure = session_writes.SessionWritesError("the record folder is full")

        with (
            mock.patch.dict(os.environ, environment),
            mock.patch.object(shell_guard, "add_include_offer", side_effect=failure),
        ):
            judgment = shell_guard.judge(INCLUDE_COMMAND, str(self.original), SESSION_ID)
            output = shell_guard.store_offers(judgment, SESSION_ID, lambda: True, lambda: OFFER_CALL)
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], DENY)
        self.assertIn("the record folder is full", output["hookSpecificOutput"]["permissionDecisionReason"])

    def test_unrecorded_lines_of_a_call_from_an_unknown_session_are_refused(self) -> None:
        payload = self.guard.make_payload("Bash", {"command": INCLUDE_COMMAND}, self.original)

        payload.pop("session_id")
        run = self.guard.run(SHELL_GUARD, payload)

        self.assertEqual(run.decision, DENY)
        self.assertIn("README.md", run.reason)

    def test_a_worktree_link_that_cannot_be_read_stops_only_the_calls_that_need_it(self) -> None:
        adopt = "python3 ~/.claude/scripts/session_writes.py adopt --from other-session README.md"

        (self.guard.worktree / ".git").write_text("nonsense\n", encoding=ENCODING)
        listing = self.bash("ls", self.guard.worktree)
        adopting = self.bash(adopt, self.guard.worktree)

        self.assertEqual(listing.decision, PASS)
        self.assertEqual(adopting.decision, DENY)
        self.assertIn("names no Git folder", adopting.reason)

    def test_a_repository_git_cannot_read_refuses_a_pull_request_merge(self) -> None:
        folder = self.guard.world.root / "not-really-a-repository"

        (folder / ".git").mkdir(parents=True)
        run = self.bash("gh pr merge 1 --squash", folder)

        self.assertEqual(run.decision, DENY)
        self.assertIn("merge check", run.reason)


class CommitWrapperFailureTest(unittest.TestCase):
    def run_failing(self, action: Callable[[], object]) -> tuple[int, str]:
        errors = io.StringIO()

        with redirect_stderr(errors), self.assertRaises(SystemExit) as raised:
            action()
        return int(raised.exception.code), errors.getvalue()

    def test_an_approval_that_cannot_be_kept_commits_nothing(self) -> None:
        with mock.patch.object(claude_commit, "approve_include", side_effect=OSError("disk full")):
            code, errors = self.run_failing(
                lambda: claude_commit.approve_dialog_contents("session", "/tmp", ["a.txt"], from_index=False),
            )
        self.assertEqual(code, claude_commit.EXIT_FOREIGN_LINES)
        self.assertIn("could not be kept", errors)

    def test_an_approval_no_dialog_showed_commits_nothing(self) -> None:
        unshown = claude_commit.IncludeUnshownError(NOTES)

        with mock.patch.object(claude_commit, "approve_include", side_effect=unshown):
            code, errors = self.run_failing(
                lambda: claude_commit.approve_dialog_contents("session", "/tmp", [NOTES], from_index=False),
            )
        self.assertEqual(code, claude_commit.EXIT_FOREIGN_LINES)
        self.assertIn(f"no dialog of the shell guard showed the lines of {NOTES}", errors)

    def test_the_include_dialogs_set_one_time_limit_for_all_their_calls(self) -> None:
        """Each file's judgment takes its own limit inside the guard's one limit for every commit call of a command,
        so several slow files or chained calls together still list within the hook's 30 seconds (reviews of the plan,
        2026-12-30)."""
        deadlines: list[float | None] = []

        def find_reasons(call: object, arguments: object, session_id: str, offers: object) -> list[str]:
            deadlines.append(own_lines._DEADLINE.get())
            return []

        arguments = mock.Mock(included_paths=(NOTES,))

        with (
            mock.patch.object(shell_guard, "read_commit_wrapper_arguments", return_value=arguments),
            mock.patch.object(shell_guard, "is_task_worktree_call", return_value=False),
            mock.patch.object(shell_guard, "find_include_reasons", side_effect=find_reasons),
            mock.patch.object(own_lines.time, "monotonic", return_value=STARTED_SECONDS),
        ):
            shell_guard.find_unrecorded_include_reasons([mock.Mock(), mock.Mock()], SESSION_ID, [])

        self.assertEqual(deadlines, [STARTED_SECONDS + shell_guard.INCLUDE_JUDGMENT_SECONDS] * 2)
        self.assertIsNone(own_lines._DEADLINE.get())

    def test_lines_that_take_too_long_to_tell_apart_are_asked_about(self) -> None:
        """Past its time limit the judgment knows none of the lines as the session's, so both kinds of commit stop
        at the question, and the shell guard's dialog lists every change, also when the limit is the one the guard
        sets for all files of a dialog (follow-up of 2026-12-23)."""
        too_long = own_lines.OwnLinesCostError("telling the lines apart took over 10 seconds")
        history = own_lines.FileHistory("", (own_lines.RecordedWrite("", "mine\n", False),), "mine\ntheirs\n")

        with (
            mock.patch.object(claude_commit, "read_base_text", return_value=""),
            mock.patch.object(claude_commit, "read_own_content", side_effect=too_long),
            mock.patch.object(claude_commit, "read_staged_content", return_value=b"mine\n"),
            mock.patch.object(claude_commit, "is_line_tracked", return_value=True),
        ):
            reading = claude_commit.read_own_lines(SESSION_ID, "/tmp", NOTES, None)
            staged = claude_commit.describe_staged_problem(SESSION_ID, "/tmp", NOTES, None)
        with (
            mock.patch.object(session_writes, "_read_committed_blob", return_value=None),
            mock.patch.object(session_writes, "load_file_history", return_value=history),
            own_lines.limit_judgment_time(-1.0),
        ):
            listed = session_writes.list_unproven_lines(SESSION_ID, "/tmp", NOTES, history.working_tree)

        self.assertIsNone(reading.content)
        self.assertIn("took over 10 seconds", reading.problem or "")
        self.assertIn("took over 10 seconds", staged or "")
        self.assertEqual(listed, ["+ mine", "+ theirs"])

    def test_staged_content_that_cannot_be_read_stops_the_credential_check(self) -> None:
        listing = subprocess.CompletedProcess([], 0, stdout="server.pem\0", stderr="")

        with (
            mock.patch.object(claude_commit, "run_git", return_value=listing),
            mock.patch.object(claude_commit, "read_staged_mode", return_value=REGULAR_FILE_MODE),
            mock.patch.object(claude_commit.subprocess, "run", return_value=BLOB_FAILURE),
        ):
            code, errors = self.run_failing(claude_commit.check_credential_files)
        self.assertEqual(code, claude_commit.EXIT_GIT_ERROR)
        self.assertIn("could not read the staged content of server.pem", errors)

    def test_staged_content_of_a_plain_file_that_cannot_be_read_stops_the_line_check(self) -> None:
        """The check never falls back to the working file, which may differ from what is staged."""
        whole_file_check = mock.Mock(return_value=True)

        with (
            mock.patch.object(claude_commit, "read_staged_mode", return_value=REGULAR_FILE_MODE),
            mock.patch.object(claude_commit.subprocess, "run", return_value=BLOB_FAILURE),
            mock.patch.object(claude_commit, "is_whole_file_own", whole_file_check),
        ):
            code, errors = self.run_failing(
                lambda: claude_commit.describe_foreign_lines(SESSION_ID, "/tmp", NOTES, None)
            )
        self.assertEqual(code, claude_commit.EXIT_GIT_ERROR)
        self.assertIn(f"could not read the staged content of {NOTES}", errors)
        whole_file_check.assert_not_called()

    def test_staged_content_is_read_by_its_repository_path_from_a_subfolder(self) -> None:
        """The index is asked by the path from the repository's top, so running in a subfolder never makes a staged
        file read as removed and checked as the working file instead."""
        directory = tempfile.TemporaryDirectory()
        repository = Path(os.path.realpath(directory.name))
        notes = repository / "docs" / NOTES

        self.addCleanup(directory.cleanup)
        run_git(repository, "init", "-q")
        notes.parent.mkdir()
        notes.write_text("staged\n", encoding=ENCODING)
        run_git(repository, "add", f"docs/{NOTES}")
        notes.write_text("working\n", encoding=ENCODING)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(notes.parent)
        self.assertEqual(claude_commit.read_staged_content(f"docs/{NOTES}"), b"staged\n")

    def test_a_staged_submodule_and_a_folder_in_the_base_hold_no_file_to_read(self) -> None:
        """A submodule's entry names a commit of another repository and a folder has no content, so both read as no
        file rather than as content Git could not show, which would stop every such commit."""
        directory = tempfile.TemporaryDirectory()
        repository = Path(os.path.realpath(directory.name))
        notes = repository / "docs" / NOTES

        self.addCleanup(directory.cleanup)
        run_git(repository, "init", "-q")
        notes.parent.mkdir()
        notes.write_text("base\n", encoding=ENCODING)
        run_git(repository, "add", f"docs/{NOTES}")
        run_git(repository, "update-index", "--add", "--cacheinfo", f"160000,{SUBMODULE_COMMIT},part")
        run_git(repository, "update-index", "--add", "--cacheinfo", f"160000,{SUBMODULE_COMMIT},keys.json")
        run_git(repository, "commit", "-q", "-m", "base")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(notes.parent)
        base = claude_commit.read_revision("HEAD")
        self.assertIsNone(claude_commit.read_staged_content("part"))
        self.assertEqual(claude_commit.read_base_text(base, "docs"), "")
        self.assertEqual(claude_commit.read_base_text(base, "part"), "")
        self.assertEqual(claude_commit.read_base_text(base, f"docs/{NOTES}"), "base\n")
        self.assertIsNone(claude_commit.read_staged_content("docs"))
        read_keys = functools.partial(claude_commit.read_staged_content, "keys.json")

        self.assertIsNone(claude_commit.get_credential_reason("keys.json", read_keys))

    def test_the_base_of_a_submodule_is_the_commit_the_write_record_starts_from(self) -> None:
        """The record names a submodule's base by its old commit, so the wrapper passes the same object, and a change
        the session recorded is not refused as unproven."""
        directory = tempfile.TemporaryDirectory()
        repository = Path(os.path.realpath(directory.name))

        self.addCleanup(directory.cleanup)
        run_git(repository, "init", "-q")
        run_git(repository, "update-index", "--add", "--cacheinfo", f"160000,{SUBMODULE_COMMIT},part")
        run_git(repository, "commit", "-q", "-m", "base")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(repository)
        base = claude_commit.read_revision("HEAD")
        recorded = session_writes._read_committed_blob(str(repository), base, "part")
        self.assertEqual(claude_commit.read_base_blob(base, "part"), recorded)
        self.assertEqual(recorded, SUBMODULE_COMMIT)

    def test_an_approval_covers_the_repository_paths_it_was_given_for(self) -> None:
        """A file named from a subfolder is approved and left out of the line check by its path from the top, so a
        same-named file at the top is still checked."""
        arguments = claude_commit.parse_commit_arguments(["--include-unrecorded", NOTES, "Fix: x", NOTES])
        scope = ("/repository", [f"docs/{NOTES}"])

        with (
            mock.patch.object(claude_commit, "read_session_id", return_value=SESSION_ID),
            mock.patch.object(claude_commit, "find_repository_paths", return_value=scope),
            mock.patch.object(claude_commit, "approve_dialog_contents", return_value={f"docs/{NOTES}": "0123abc"}),
            mock.patch.object(claude_commit, "is_content_stageable", return_value=True),
        ):
            approval = claude_commit.approve_included_files(arguments)
        self.assertEqual(approval.paths, (f"docs/{NOTES}",))
        self.assertEqual(list(approval.contents), [NOTES])

    def test_an_index_git_cannot_list_stops_the_commit_rather_than_read_a_removal(self) -> None:
        """HEAD holds the file and the working tree no longer does, so an index Git cannot list would read as a
        removal already staged and leave the file out of the commit unseen."""
        unmatched = subprocess.CompletedProcess([], 1, stdout="", stderr="")
        answers = {
            "ls-files": GIT_FAILURE,
            "rev-parse": subprocess.CompletedProcess([], 0, stdout=f"{HEAD_OBJECT}\n", stderr=""),
            "ls-tree": subprocess.CompletedProcess([], 0, stdout=f"100644 blob {HEAD_OBJECT}\t{GONE}\n", stderr=""),
        }

        with mock.patch.object(claude_commit, "run_git", return_value=unmatched):
            absent = claude_commit.is_in_index(NOTES)
        with mock.patch.object(claude_commit, "run_git", side_effect=lambda arguments, **_: answers[arguments[0]]):
            code, errors = self.run_failing(lambda: claude_commit.stage_file(GONE))
        self.assertFalse(absent)
        self.assertEqual(code, claude_commit.EXIT_GIT_ERROR)
        self.assertNotIn("removal already staged", errors)

    def test_a_head_tree_git_cannot_read_stops_the_commit_but_an_unborn_head_holds_nothing(self) -> None:
        with mock.patch.object(claude_commit, "read_revision", return_value=None):
            unborn = claude_commit.is_in_head(NOTES)
        with (
            mock.patch.object(claude_commit, "read_revision", return_value="0123abc"),
            mock.patch.object(claude_commit, "run_git", return_value=GIT_FAILURE),
        ):
            code, _ = self.run_failing(lambda: claude_commit.is_in_head(NOTES))
        self.assertFalse(unborn)
        self.assertEqual(code, claude_commit.EXIT_GIT_ERROR)

    def test_a_branch_git_cannot_read_stops_the_commit_but_a_detached_head_is_on_none(self) -> None:
        detached = subprocess.CompletedProcess([], 1, stdout="", stderr="")

        with mock.patch.object(claude_commit, "run_git", return_value=detached):
            branch = claude_commit.read_head_branch()
        with mock.patch.object(claude_commit, "run_git", return_value=GIT_FAILURE):
            code, _ = self.run_failing(claude_commit.read_head_branch)
        self.assertIsNone(branch)
        self.assertEqual(code, claude_commit.EXIT_GIT_ERROR)

    def test_a_merge_git_cannot_redo_needs_a_reviewed_commit(self) -> None:
        output = io.StringIO()

        with mock.patch.object(claude_commit, "run_git", return_value=GIT_FAILURE):
            code, errors = self.run_failing(lambda: claude_commit.read_automatic_merge("0123abc", reviewed=False))
            with redirect_stdout(output):
                reviewed_base = claude_commit.read_automatic_merge("0123abc", reviewed=True)
            state_code, _ = self.run_failing(claude_commit.read_merge_heads)
        self.assertEqual(code, claude_commit.EXIT_REVIEW_MISSING)
        self.assertIn("--reviewed", errors)
        self.assertEqual(reviewed_base, [])
        self.assertEqual(state_code, claude_commit.EXIT_GIT_ERROR)

    def test_included_files_git_cannot_place_in_a_repository_commit_nothing(self) -> None:
        arguments = claude_commit.parse_commit_arguments(["--include-unrecorded", NOTES, "Fix: x", NOTES])

        with (
            mock.patch.object(claude_commit, "read_session_id", return_value=SESSION_ID),
            mock.patch.object(claude_commit, "find_repository_paths", return_value=None),
        ):
            code, errors = self.run_failing(lambda: claude_commit.approve_included_files(arguments))
        self.assertEqual(code, claude_commit.EXIT_FOREIGN_LINES)
        self.assertIn(NOTES, errors)

    def test_the_line_check_leaves_out_only_the_files_an_approval_covers(self) -> None:
        listing = subprocess.CompletedProcess([], 0, stdout=f"{NOTES}\0", stderr="")
        problem = f"FAIL: {NOTES} has lines this session did not write"

        with (
            mock.patch.object(claude_commit, "read_repository_root", return_value="/tmp"),
            mock.patch.object(claude_commit, "run_git", return_value=listing),
            mock.patch.object(claude_commit, "describe_staged_problem", return_value=problem),
        ):
            claude_commit.check_staged_lines((NOTES,), None)
            code, errors = self.run_failing(lambda: claude_commit.check_staged_lines((), None))
        self.assertEqual(code, claude_commit.EXIT_FOREIGN_LINES)
        self.assertIn(problem, errors)

    def test_a_dialog_record_that_cannot_be_read_commits_nothing(self) -> None:
        damaged = claude_commit.IncludeRecordError("offered-includes.jsonl holds a line that cannot be read")

        with mock.patch.object(claude_commit, "approve_include", side_effect=damaged):
            code, errors = self.run_failing(
                lambda: claude_commit.approve_dialog_contents(SESSION_ID, "/tmp", [NOTES], from_index=False),
            )
        self.assertEqual(code, claude_commit.EXIT_FOREIGN_LINES)
        self.assertIn("dialog record cannot be read", errors)

    def test_a_staged_list_git_cannot_give_stops_the_line_check(self) -> None:
        with (
            mock.patch.object(claude_commit, "read_repository_root", return_value="/tmp"),
            mock.patch.object(claude_commit, "run_git", return_value=GIT_FAILURE),
        ):
            code, _ = self.run_failing(lambda: claude_commit.check_staged_lines([], None))
        self.assertEqual(code, claude_commit.EXIT_GIT_ERROR)

    def test_a_revision_git_cannot_read_stops_the_commit_but_an_unknown_name_does_not(self) -> None:
        unknown = subprocess.CompletedProcess([], 1, stdout="", stderr="")

        with mock.patch.object(claude_commit, "run_git", return_value=unknown):
            missing = claude_commit.read_revision("HEAD")
        with mock.patch.object(claude_commit, "run_git", return_value=GIT_FAILURE):
            code, errors = self.run_failing(lambda: claude_commit.read_revision("HEAD"))
        self.assertIsNone(missing)
        self.assertEqual(code, claude_commit.EXIT_GIT_ERROR)
        self.assertIn("could not read HEAD", errors)

    def test_a_base_git_cannot_read_stops_the_commit(self) -> None:
        with (
            mock.patch.object(claude_commit, "read_tree_file_blob", return_value="0123abc"),
            mock.patch.object(claude_commit.subprocess, "run", return_value=BLOB_FAILURE),
        ):
            code, errors = self.run_failing(lambda: claude_commit.read_base_text("0123abc", NOTES))
        with mock.patch.object(claude_commit, "run_git", return_value=GIT_FAILURE):
            listed_code, listed_errors = self.run_failing(lambda: claude_commit.read_base_text("0123abc", NOTES))
        self.assertEqual((code, listed_code), (claude_commit.EXIT_GIT_ERROR, claude_commit.EXIT_GIT_ERROR))
        self.assertIn(f"could not read {NOTES} as it is in", errors)
        self.assertIn(f"could not read {NOTES} as it is in", listed_errors)

    def test_an_index_git_cannot_read_or_change_stops_the_commit(self) -> None:
        actions = {
            "mode": lambda: claude_commit.read_index_mode("/tmp", NOTES),
            "removal": lambda: claude_commit.remove_index_entry("/tmp", NOTES, "deleted"),
        }

        for name, action in actions.items():
            with self.subTest(name=name), mock.patch.object(claude_commit, "run_git", return_value=GIT_FAILURE):
                code, errors = self.run_failing(action)

                self.assertEqual(code, claude_commit.EXIT_GIT_ERROR)
                self.assertIn(NOTES, errors)

    def test_a_git_read_error_that_reaches_the_top_stops_the_commit(self) -> None:
        with mock.patch.object(claude_commit, "run_commit", side_effect=claude_commit.GitReadError("a .git file")):
            code, errors = self.run_failing(lambda: claude_commit.main([]))
        self.assertEqual(code, claude_commit.EXIT_GIT_ERROR)
        self.assertIn("a .git file", errors)

    def test_a_write_record_error_that_reaches_the_top_stops_the_commit(self) -> None:
        unreadable = claude_commit.SessionWritesError("the session transcripts cannot be listed")

        with mock.patch.object(claude_commit, "run_commit", side_effect=unreadable):
            code, errors = self.run_failing(lambda: claude_commit.main([]))
        self.assertEqual(code, claude_commit.EXIT_FOREIGN_LINES)
        self.assertIn("transcripts cannot be listed", errors)


class IncludeRecordTest(unittest.TestCase):
    """What a dialog showed is what the commit wrapper may commit, in a session the record hook never saw too."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        root = Path(os.path.realpath(directory.name))
        configuration = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(root / "claude")})

        self.addCleanup(directory.cleanup)
        configuration.start()
        self.addCleanup(configuration.stop)
        self.repository = root / "repository"
        run_git(root, "init", "-q", str(self.repository))
        (self.repository / NOTES).write_text("typed by a person\n", encoding=ENCODING)
        self.transcript = root / "transcript.jsonl"
        self.transcript.touch()
        self.call = session_lineage.CallReference("toolu_running", str(self.transcript))

    def turn_down(self, call_id: str, decision: dict[str, str]) -> session_lineage.CallReference:
        """A call whose result line says its permission step turned it down before it ran."""
        write_result_line(self.transcript, call_id, decision)
        return session_lineage.CallReference(call_id, str(self.transcript))

    def test_a_dialog_whose_call_was_turned_down_counts_as_none(self) -> None:
        """Another hook's refusal kept the dialog from the user, and the user's no declined it, so neither lets the
        wrapper commit its lines when it runs where the guard did not see it (follow-up of 2026-12-11)."""
        for name, decision in {"another hook": HOOK_REFUSAL, "the user": USER_REFUSAL}.items():
            with self.subTest(refused_by=name):
                refused = self.turn_down(f"toolu_refused_by_{name.replace(' ', '_')}", decision)

                session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], refused)
                with self.assertRaises(session_writes.IncludeUnshownError):
                    session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])

    def test_a_declined_dialog_lets_no_older_dialog_stand_in(self) -> None:
        """A dialog whose call ended, as when its approval lapsed, does not stand in for a newer one the user declined
        (review, 2026-12-27)."""
        older = session_lineage.CallReference("toolu_older", str(self.transcript))
        declined = self.turn_down("toolu_no", USER_REFUSAL)

        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], older)
        write_result_line(self.transcript, older.call_id, CALL_RAN)
        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], declined)
        with self.assertRaises(session_writes.IncludeUnshownError):
            session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])

    def test_a_dialog_counts_once_and_a_retry_passes_on_its_approval_until_it_lapses(self) -> None:
        """The guard lets a retry of the same contents through for half an hour without a dialog, so the wrapper takes
        the approval it made from the dialog; once that lapses, the used dialog counts as none, even while its call
        has no result, as one moved to the background has none."""
        offered = session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], self.call)
        approved = session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])
        later = time.time() + APPROVAL_EXPIRED_SECONDS
        unshown = session_writes.IncludeUnshownError

        self.assertEqual(approved, offered)
        self.assertEqual(session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES]), approved)
        with mock.patch.object(session_writes.time, "time", return_value=later), self.assertRaises(unshown):
            session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])
        write_result_line(self.transcript, self.call.call_id, CALL_RAN)
        self.assertEqual(session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES]), approved)

    def test_a_retry_passes_on_a_recent_approval_after_a_newer_dialog_for_the_same_contents_was_declined(self) -> None:
        """The guard lets such a retry through without a dialog, on the approval the user gave for these contents, so
        the wrapper does too; once that approval lapses, the declined dialog counts as none."""
        later = time.time() + APPROVAL_EXPIRED_SECONDS
        approved = session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], self.call)
        declined = self.turn_down("toolu_no", USER_REFUSAL)

        session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])
        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], declined)
        self.assertEqual(session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES]), approved)
        with mock.patch.object(session_writes.time, "time", return_value=later):
            self.assertRaises(
                session_writes.IncludeUnshownError,
                session_writes.approve_include,
                SESSION_ID,
                str(self.repository),
                [NOTES],
            )

    def test_one_call_commits_each_set_of_files_its_dialogs_showed(self) -> None:
        """A command may run the wrapper once per set of files, each with a dialog of its own for the same call."""
        other = "other.txt"
        later = time.time() + APPROVAL_EXPIRED_SECONDS

        (self.repository / other).write_text("typed too\n", encoding=ENCODING)
        for paths in [[NOTES], [other]]:
            session_writes.add_include_offer(SESSION_ID, str(self.repository), paths, self.call)
        for paths in [[NOTES], [other]]:
            with self.subTest(paths=paths):
                self.assertTrue(session_writes.approve_include(SESSION_ID, str(self.repository), paths))
                with mock.patch.object(session_writes.time, "time", return_value=later):
                    self.assertRaises(
                        session_writes.IncludeUnshownError,
                        session_writes.approve_include,
                        SESSION_ID,
                        str(self.repository),
                        paths,
                    )

    def test_a_newer_dialog_whose_call_cannot_be_read_lets_no_older_one_stand_in(self) -> None:
        gone = session_lineage.CallReference("toolu_gone", str(self.transcript.parent / "gone.jsonl"))

        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], self.call)
        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], gone)
        with self.assertRaises(session_writes.IncludeUnshownError):
            session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])

    def test_contents_approved_before_a_newer_dialog_still_need_that_dialog(self) -> None:
        """As before dialogs kept their call, the newest dialog decides: contents an earlier dialog showed, put back
        after a newer dialog showed others, are refused as changed."""
        first = (self.repository / NOTES).read_text(encoding=ENCODING)
        newer = session_lineage.CallReference("toolu_newer", str(self.transcript))

        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], self.call)
        session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])
        (self.repository / NOTES).write_text(f"{first}and more\n", encoding=ENCODING)
        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], newer)
        (self.repository / NOTES).write_text(first, encoding=ENCODING)
        with self.assertRaises(session_writes.IncludeChangedError):
            session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])

    def test_an_approval_of_more_files_does_not_cover_fewer(self) -> None:
        other = "other.txt"

        (self.repository / other).write_text("typed too\n", encoding=ENCODING)
        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES, other], self.call)
        session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES, other])
        with self.assertRaises(session_writes.IncludeUnshownError):
            session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])

    def test_a_newest_dialog_naming_its_call_in_damaged_fields_does_not_fall_back(self) -> None:
        offers = session_writes.get_record_directory() / SESSION_ID / "offered-includes.jsonl"

        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], self.call)
        entry = json.loads(offers.read_text(encoding=ENCODING).splitlines()[-1])

        with offers.open("a", encoding=ENCODING) as file:
            file.write(json.dumps({**entry, "call": 1}) + "\n")
        with self.assertRaises(session_writes.IncludeRecordError):
            session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])

    def test_a_dialog_kept_without_its_call_or_with_an_unreadable_transcript_counts_as_none(self) -> None:
        """A dialog kept before dialogs kept their call, or one whose transcript is gone, may have been turned down."""
        offers = session_writes.get_record_directory() / SESSION_ID / "offered-includes.jsonl"
        gone = session_lineage.CallReference("toolu_gone", str(self.transcript.parent / "gone.jsonl"))

        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], gone)
        with self.assertRaises(session_writes.IncludeUnshownError):
            session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])
        entry = json.loads(offers.read_text(encoding=ENCODING).splitlines()[-1])

        with offers.open("a", encoding=ENCODING) as file:
            file.write(json.dumps({"root": entry["root"], "blobs": entry["blobs"], "time": entry["time"]}) + "\n")
        with self.assertRaises(session_writes.IncludeUnshownError):
            session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])

    def test_a_session_without_a_record_keeps_its_dialog_and_its_approval(self) -> None:
        offered = session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], self.call)
        approved = session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])

        self.assertEqual(approved, offered)
        self.assertTrue(session_writes.is_include_approved(SESSION_ID, str(self.repository), approved))

    def test_an_approval_no_dialog_showed_is_refused(self) -> None:
        with self.assertRaises(session_writes.IncludeUnshownError):
            session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])

    def test_a_file_changed_after_its_dialog_is_refused(self) -> None:
        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], self.call)
        (self.repository / NOTES).write_text("typed by a person\nand more\n", encoding=ENCODING)
        with self.assertRaises(session_writes.IncludeChangedError):
            session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])

    def test_a_newest_dialog_line_that_cannot_be_read_does_not_fall_back_to_an_older_dialog(self) -> None:
        offers = session_writes.get_record_directory() / SESSION_ID / "offered-includes.jsonl"

        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], self.call)
        with offers.open("a", encoding=ENCODING) as file:
            file.write("{broken\n")
        with self.assertRaises(session_writes.IncludeRecordError):
            session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES])
        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], self.call)
        self.assertTrue(session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES]))

    def test_a_newest_dialog_line_with_a_damaged_field_does_not_fall_back_to_an_older_dialog(self) -> None:
        """A root that is not text, or not a string, would read as another repository's dialog and let the older one
        stand in, so such a line counts as one that cannot be read."""
        offers = session_writes.get_record_directory() / SESSION_ID / "offered-includes.jsonl"
        root = str(self.repository)
        entry = json.dumps({"root": root, "blobs": {NOTES: None}, "time": 1.0}).encode(ENCODING)
        damaged = {
            "bytes that are not text": entry.replace(root.encode(ENCODING), root.encode(ENCODING) + b"\xff"),
            "a root that is not a string": entry.replace(json.dumps(root).encode(ENCODING), b"null"),
        }

        for name, line in damaged.items():
            with self.subTest(name=name):
                session_writes.add_include_offer(SESSION_ID, root, [NOTES], self.call)
                with offers.open("ab") as file:
                    file.write(line + b"\n")
                with self.assertRaises(session_writes.IncludeRecordError):
                    session_writes.approve_include(SESSION_ID, root, [NOTES])
                session_writes.add_include_offer(SESSION_ID, root, [NOTES], self.call)
                self.assertTrue(session_writes.approve_include(SESSION_ID, root, [NOTES]))

    def test_a_dialog_line_cut_off_before_its_end_lets_the_next_dialog_read(self) -> None:
        offers = session_writes.get_record_directory() / SESSION_ID / "offered-includes.jsonl"

        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], self.call)
        with offers.open("a", encoding=ENCODING) as file:
            file.write('{"root": "cut off')
        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], self.call)
        self.assertTrue(session_writes.approve_include(SESSION_ID, str(self.repository), [NOTES]))

    def test_a_record_whose_repositories_cannot_be_read_raises(self) -> None:
        record = session_writes.get_record_directory() / f"{SESSION_ID}.jsonl"

        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text("{}\n", encoding=ENCODING)
        record.chmod(0o000)
        self.addCleanup(record.chmod, 0o644)
        with self.assertRaises(session_writes.SessionWritesError):
            session_writes._read_recorded_roots(SESSION_ID)

    def test_transcripts_that_cannot_be_listed_raise_rather_than_make_a_late_record_complete(self) -> None:
        projects = session_writes._get_config_directory() / "projects"

        session_writes.add_include_offer(SESSION_ID, str(self.repository), [NOTES], self.call)
        projects.mkdir()
        projects.chmod(0o000)
        self.addCleanup(projects.chmod, 0o755)
        with self.assertRaises(session_writes.SessionWritesError):
            session_writes.is_record_complete(SESSION_ID)


class GitReadTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()

        self.addCleanup(directory.cleanup)
        self.root = Path(os.path.realpath(directory.name))

    def test_judging_a_git_add_runs_no_filter_program_or_file_monitor(self) -> None:
        """`git status` runs a filter on a file whose saved timestamps no longer match, and a file monitor the line
        names, so the guard turns both off, the line's own settings included, while it lists what the add stages
        (review of the code, 2026-12-02)."""
        repository = self.root / "repository"
        marker = self.root / "program-ran"
        program = shlex.quote(f"touch {marker}; cat")
        commands = [
            "git add README.md",
            f"git -c core.fsmonitor={program} add README.md",
            f"git -c filter.line.clean={program} add notes.txt",
        ]

        run_git(self.root, "init", "-q", str(repository))
        (repository / "README.md").write_text("seed\n", encoding=ENCODING)
        (repository / "notes.txt").write_text("seed\n", encoding=ENCODING)
        run_git(repository, "add", "README.md", "notes.txt")
        run_git(repository, "config", "filter.probe.clean", f"touch {marker}; cat")
        (repository / ".gitattributes").write_text("README.md filter=probe\nnotes.txt filter=line\n", encoding=ENCODING)
        for command in commands:
            with self.subTest(command=command):
                os.utime(repository / "README.md", (1, 1))
                os.utime(repository / "notes.txt", (1, 1))
                shell_guard.decide(command, str(repository), None)
                self.assertFalse(marker.exists())

    def test_judging_a_git_add_runs_no_filter_program_of_a_submodule(self) -> None:
        """`git status` looks into each checked-out submodule, nested ones too, and runs the filters their own settings
        name there; the guard's options reach that Git too (plan for the parser gaps, 2026-12-02), also when the
        caller's `GIT_INDEX_FILE` names an index of its own, which Git does not pass on to a submodule (review of the
        code, 2026-12-02). A plain status run first shows that the setup runs the filter at each depth, and the guard
        lets the add run in each case."""
        top = self.root / "top"
        own_index = self.root / "own-index"
        folders = [top / "sub", top / "sub" / "deep"]
        markers = [self.root / "upper-ran", self.root / "lower-ran"]
        runs = [
            functools.partial(run_git, top, "status", "--porcelain"),
            functools.partial(shell_guard.decide, "git add .", str(top), None),
            functools.partial(decide_with_environment, {"GIT_INDEX_FILE": str(own_index)}, "git add .", top),
        ]
        ran = []
        decisions = []

        run_git(self.root, "init", "-q", str(top))
        for parent, folder, name, marker in zip([top, *folders], folders, ["upper", "lower"], markers):
            run_git(self.root, "init", "-q", str(folder))
            (folder / "notes.txt").write_text("seed\n", encoding=ENCODING)
            (folder / ".gitattributes").write_text(f"notes.txt filter={name}\n", encoding=ENCODING)
            run_git(folder, "add", "notes.txt")
            run_git(folder, "config", f"filter.{name}.clean", f"touch {marker}; cat")
            run_git(parent, "update-index", "--add", "--cacheinfo", f"160000,{SUBMODULE_COMMIT},{folder.name}")
        shutil.copyfile(top / ".git" / "index", own_index)
        for seconds, run in enumerate(runs, start=1):
            for marker in markers:
                marker.unlink(missing_ok=True)
            for folder in folders:
                os.utime(folder / "notes.txt", (seconds, seconds))
            decisions.append(run())
            ran.append([marker.exists() for marker in markers])
        self.assertEqual(ran, [[True, True], [False, False], [False, False]])
        self.assertEqual(decisions[1:], [None, None])

    def test_git_that_cannot_find_the_repository_folder_raises_an_error_the_tools_stop_on(self) -> None:
        (self.root / ".git").mkdir()
        with self.assertRaises(workflow_policy.GitReadError) as raised:
            workflow_policy.read_common_git_directory(self.root)
        self.assertIsInstance(raised.exception, workflow_policy.CommandError)

    def test_a_workflow_path_that_is_a_folder_raises(self) -> None:
        (self.root / workflow_policy.POLICY_FILE).mkdir()
        with self.assertRaises(workflow_policy.PolicyError):
            workflow_policy.read_checkout_policy(self.root)

    def test_a_worktree_link_that_cannot_be_read_raises(self) -> None:
        git_file = self.root / ".git"
        links = [("nonsense\n", 0o644), ("gitdir: elsewhere\n", 0o000), (f"gitdir: {self.root / 'gone'}\n", 0o644)]

        for text, mode in links:
            with self.subTest(text=text, mode=mode):
                git_file.write_text(text, encoding=ENCODING)
                git_file.chmod(mode)
                with self.assertRaises(folder_owner.GitReadError):
                    folder_owner.find_linked_worktree(self.root)
                git_file.chmod(0o644)

    def test_a_link_to_a_folder_with_neither_a_worktree_record_nor_a_repository_raises(self) -> None:
        """An empty folder, or a worktree record that lost its link to the shared Git folder, is no submodule."""
        target = self.root / "modules" / "part"
        cases = {
            "empty": [],
            "a folder with only a HEAD file, such as a log folder": ["HEAD"],
            "worktree record without its shared folder": ["HEAD", "gitdir"],
        }

        target.mkdir(parents=True)
        (self.root / ".git").write_text(f"gitdir: {target}\n", encoding=ENCODING)
        for name, files in cases.items():
            with self.subTest(name=name):
                for file in files:
                    (target / file).write_text("", encoding=ENCODING)
                with self.assertRaises(folder_owner.GitReadError):
                    folder_owner.find_linked_worktree(self.root)

    def test_a_link_to_a_repository_of_its_own_is_no_worktree(self) -> None:
        """A checkout whose Git folder lies elsewhere (`git init --separate-git-dir`) is a repository Git confirms."""
        work = self.root / "work"

        run_git(self.root, "init", "-q", "--separate-git-dir", str(self.root / "elsewhere"), str(work))
        with mock.patch.dict(os.environ, {"GIT_DIR": str(self.root / "missing")}):
            self.assertIsNone(folder_owner.find_linked_worktree(work))

    def test_a_git_entry_that_loops_still_marks_a_repository_and_raises_on_reading(self) -> None:
        inside = self.root / "inside"

        inside.mkdir()
        (self.root / ".git").symlink_to(self.root / ".git")
        self.assertEqual(workflow_policy.find_repository_root(inside), self.root)
        with self.assertRaises(folder_owner.GitReadError):
            folder_owner.find_linked_worktree(inside)

    def test_a_repository_git_cannot_name_raises_but_a_plain_folder_is_outside_any(self) -> None:
        damaged = self.root / "damaged"
        plain = self.root / "plain"

        (damaged / ".git").mkdir(parents=True)
        plain.mkdir()
        with mock.patch.dict(os.environ, {}, clear=False):
            for name in workflow_policy.GIT_LOCATION_VARIABLES:
                os.environ.pop(name, None)
            self.assertIsNone(session_writes.find_repository_root(str(plain)))
            with self.assertRaises(session_writes.SessionWritesError):
                session_writes.find_repository_root(str(damaged))

    def test_a_folder_inside_a_git_folder_is_in_no_working_tree(self) -> None:
        """A write such as one to `.git/info/exclude` changes no working tree, so the record notes nothing there
        instead of showing a hook error for each such write."""
        run_git(self.root, "init", "-q")
        with mock.patch.dict(os.environ, {}, clear=False):
            for name in workflow_policy.GIT_LOCATION_VARIABLES:
                os.environ.pop(name, None)
            self.assertIsNone(session_writes.find_repository_root(str(self.root / ".git" / "info" / "exclude")))
            self.assertEqual(session_writes.find_repository_root(str(self.root / NOTES)), str(self.root))

    def test_a_gap_record_that_cannot_be_read_raises(self) -> None:
        worktree = folder_owner.LinkedWorktree(self.root, self.root)
        gaps = worktree.gaps_file

        gaps.write_text("{}\n", encoding=ENCODING)
        gaps.chmod(0o000)
        self.addCleanup(gaps.chmod, 0o644)
        with self.assertRaises(folder_owner.OwnerFileError):
            folder_owner.read_gaps(worktree)

    def test_a_real_submodule_is_no_worktree(self) -> None:
        part = self.root / "part"
        top = self.root / "top"

        run_git(self.root, "init", "-q", str(part))
        run_git(part, "commit", "-q", "--allow-empty", "-m", "Chore: seed")
        run_git(self.root, "init", "-q", str(top))
        run_git(top, "submodule", "add", "-q", str(part), "part")
        self.assertIsNone(folder_owner.find_linked_worktree(top / "part"))

    def test_a_head_git_cannot_read_raises_but_an_unborn_one_is_none(self) -> None:
        unborn = self.root / "unborn"
        plain = self.root / "plain"

        run_git(self.root, "init", "-q", str(unborn))
        plain.mkdir()
        self.assertIsNone(session_writes._read_head(str(unborn)))
        with self.assertRaises(session_writes.SessionWritesError):
            session_writes._read_head(str(plain))

    def test_changes_git_cannot_list_raise(self) -> None:
        worktree = folder_owner.LinkedWorktree(self.root, self.root / "gone")

        with self.assertRaises(folder_owner.GitReadError):
            folder_owner.has_uncommitted_changes(worktree)


class ListingTest(unittest.TestCase):
    """Records are listed level by level, so a folder that cannot be read raises instead of hiding what it holds."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()

        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_a_folder_that_is_missing_or_not_a_folder_matches_nothing(self) -> None:
        (self.root / "file").write_text("", encoding=ENCODING)
        for name in ("missing", "file"):
            with self.subTest(name=name):
                self.assertEqual(path_listing.list_matching_paths(self.root / name, "*/gitdir"), [])

    def test_matches_are_found_at_every_level(self) -> None:
        found = self.root / "worktrees" / "a" / "gitdir"

        found.parent.mkdir(parents=True)
        found.write_text("", encoding=ENCODING)
        (self.root / "worktrees" / "b").mkdir()
        self.assertEqual(path_listing.list_matching_paths(self.root, "worktrees/*/gitdir"), [found])

    def test_a_folder_that_cannot_be_read_raises(self) -> None:
        locked = self.root / "worktrees"

        locked.mkdir()
        locked.chmod(0o000)
        self.addCleanup(locked.chmod, 0o755)
        with self.assertRaises(PermissionError):
            path_listing.list_matching_paths(self.root, "worktrees/*/gitdir")


class IntegrationToolTest(unittest.TestCase):
    """After a merge or an integration is done, a Git step that fails only warns, and it does warn."""

    def test_an_original_checkout_git_cannot_find_after_the_merge_only_warns(self) -> None:
        output = io.StringIO()

        with tempfile.TemporaryDirectory() as folder, redirect_stdout(output):
            pr_merge.update_original_checkout(Path(folder), BASE, "0123abc")
        self.assertIn("the merge itself is done", output.getvalue())

    def test_a_temporary_worktree_git_cannot_remove_warns_and_its_folder_still_goes(self) -> None:
        """A leftover Git no longer lists as a worktree would otherwise stay for every later run."""
        output = io.StringIO()

        with tempfile.TemporaryDirectory() as folder, redirect_stdout(output):
            leftover = Path(folder) / "integration"

            leftover.mkdir()
            (leftover / NOTES).write_text("left\n", encoding=ENCODING)
            local_integrate.remove_worktree(Path(folder), leftover)
            is_left = leftover.exists()
        self.assertIn("could not remove the temporary worktree", output.getvalue())
        self.assertFalse(is_left)


if __name__ == "__main__":
    unittest.main()
