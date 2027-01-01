#!/usr/bin/env python3
"""Tests for scripts/worktree-cleanup.py: it removes a task's worktree only once its work is preserved."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import unittest
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

from github_double import COMMITS_FIELD, LISTED_COMMIT_LIMIT
from test_pr_merge import SleepClock, merge_on_test_time
from workflow_world import BASE, ENCODING, WorkflowWorld, load_script

PULL_REQUEST_POLICY = {
    "mode": "pull-request",
    "base": BASE,
    "requiredChecks": ["checks"],
    "cleanupIgnored": ["node_modules"],
}
LOCAL_POLICY = {"mode": "local-integration", "base": BASE, "checkCommands": [[sys.executable, "-c", "pass"]]}
DIRECT_POLICY = {"mode": "direct", "base": BASE}
UNPUSHED_BASE_NOTE = f"origin's {BASE} does not hold"
EXIT_DONE = 0
EXIT_NOT_READY = 2
EXIT_NO_POLICY = 3
CACHE_FOLDER = ".tool_cache"
CACHE_TAG = f"{CACHE_FOLDER}/CACHEDIR.TAG"
CACHE_FOLDER_ENTRY = f"{CACHE_FOLDER}/"
CACHE_TAG_SIGNATURE = "Signature: 8a477f597d28d172789f06886806bc55"
DEFAULT_EXCLUDES = f"node_modules/\nsecret.local\n{CACHE_FOLDER}/\n"
MATCHING_PATTERNS = (
    "build",
    "**/node_modules",
    "app/dist/",
    "**/.DS_Store",
    "/cache/",
    "app/*.timestamp-*",
    "link",
    "\\#hash/",
)
MATCHING_POLICY = {**PULL_REQUEST_POLICY, "cleanupIgnored": MATCHING_PATTERNS}
MATCHING_EXCLUDES = "build\nBuild\nnode_modules\ndist\n.DS_Store\ncache\n*.timestamp-*\n*.local\nlink\n\\#hash\n"
REGENERABLE_FILES = (
    "build/out.txt",
    "node_modules/package/index.txt",
    "app/node_modules/package/index.txt",
    "app/dist/bundle.txt",
    ".DS_Store",
    "app/.DS_Store",
    "cache/data.txt",
    "app/vite.config.ts.timestamp-1.txt",
    "#hash/notes.txt",
)
KEPT_FILES = (
    "app/src/build/notes.local",
    "Build/out.txt",
    "dist/bundle.txt",
    "app/dist",
    "app/sub/vite.config.ts.timestamp-1.txt",
)
OUTSIDE_FILE = "outside/keep.txt"
LINKED_NAMES = ("link", "node_modules/outside", "tools/node_modules")
LINE_BREAK_NAMES = ("\n", "\r\n")
INNER_REPOSITORIES = ("build/dependency", "build/backup.git", "lib", "vendor/linked", "vendor/symlinked")
REFUSED_PATTERNS = ("!x", "#x", "x ", "x\t", "x\\\\ ", "x\\", "x\0", "**", "/", "*/**", "[a-z]*/**", "**/[!a]*")
ACCEPTED_PATTERNS = ("\\#x", "\\!x", "x\\ ", "x\\\\", "\\*", "app/build/", "app/[a-z]*", "**/node_modules")
EXIT_COMMAND_FAILED = 4
WORKTREE_INCLUDE = ".worktreeinclude"
INCLUDED_FILE = ".claude/settings.local.json"
LINKED_FOLDER = "shared"
NESTED_NAME = "data.json"
INCLUDED_EXCLUDES = f"{DEFAULT_EXCLUDES}{INCLUDED_FILE}\n{LINKED_FOLDER}/\n{NESTED_NAME}\n"
SETTINGS = '{"permissions": {"allow": []}}\n'
CHECK_OPTION = "--check"
ABANDONED_OPTION = "--abandoned"
UNOWNED_QUIET_SECONDS = 3600
LOG_FILE_MODE = 0o644
SLEEP_COMMAND = ["sleep", "30"]
NO_HEAD_LOG_WORDS = "no record of the commits its HEAD held"
OWNER_WORDS = "owns it and may still work there"
HEAD_LOG_PATH = Path("logs") / "HEAD"
WORKTREES_PATH = Path(".claude") / "worktrees"
MERGE_WAIT = ["--wait", "--poll-seconds", "0.05"]
BASE_READ = ("git", "ls-remote")
PULL_REQUEST_LIST = ("gh", "list")
TASK_BRANCH_READ = ("git", "refs/heads/task-a")
NO_STUCK_COMMAND = ("git", "no-such-word")
RESTORE_LIST_LINE = "Restore list: "
CHECK_ORDER = ("list_process_problems", "list_orca_problems", "read_integration", "list_file_problems", "remove")
LS_FILES = "ls-files"
MATCHED_LISTING = "--ignored=matching"
EVIDENCE_FILES = ("dist/run-1/a.png", "dist/run-2/b.png", "dist/failure.log")
FAILED_GIT = 128
GENERATED_FILE = "app/.env"
GENERATED_EXCLUDES = f"{DEFAULT_EXCLUDES}.env\ndraft.txt.link\n"
GENERATED_RECORD = "disposable-files.sha256"
GENERATED_TEXT = "DATABASE_PORT=5433\nPROVIDER_KEY=\n"
LINKED_GENERATED_FILE = "draft.txt.link"
PLANS_FOLDER = "claude-plans"
PLAN_FILE = f"{PLANS_FOLDER}/plan-task.md"
NESTED_PLAN_FILE = f"{PLANS_FOLDER}/topic/plan-step.md"
PLAN_TEXT = "# Plan\n\nv1\n"
PLAN_TIME = 1_700_000_000
PLAN_FILE_MODE = 0o644
PLAN_FOLDER_MODE = 0o755
PLAN_EXCLUDES = f"{DEFAULT_EXCLUDES}{PLANS_FOLDER}/\n"
PLAN_CONFLICT_WORDS = "plan files the original checkout cannot keep"
KEPT_WORDS = "ignored files that nothing shows"
REMOTE_DELETION_WORDS = "is asked about first; to delete it, run: "
DETACHED_RESTORE_WORDS = "To bring the folder back, run: "
DETACHED_OUTSIDE_WORDS = f"are not in origin/{BASE}"
_FAST_IMPORT_COMMIT = "commit refs/heads/{branch}\ncommitter Test <test@example.com> now\ndata <<END\nFeat: add step {step}\nEND\n"


def _run_offered_deletion(result: subprocess.CompletedProcess[str], environment: dict[str, str]) -> str:
    """The remote deletion the tool leaves to the session, run as the session would once the user agrees."""
    command = result.stdout.split(REMOTE_DELETION_WORDS, 1)[1].splitlines()[0]

    subprocess.run(shlex.split(command), env=environment, check=True, capture_output=True)
    return command


def _read_restore_list(result: subprocess.CompletedProcess[str]) -> Path:
    return Path(result.stdout.split(RESTORE_LIST_LINE, 1)[1].splitlines()[0])


class _UnreadableEntry:
    """A folder entry whose kind the file system cannot report, as a failing disk would."""

    name = b"build"
    path = b"build"

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        raise OSError(errno.EIO, "input/output error")


class _UnreadableKindScan:
    """Stands in for the iterator os.scandir returns, listing one entry whose kind cannot be read."""

    def __init__(self, folder: bytes):
        self._entries = iter([_UnreadableEntry()])

    def __enter__(self) -> _UnreadableKindScan:
        return self

    def __exit__(self, *details: object) -> None:
        self.close()

    def __iter__(self) -> Iterator[_UnreadableEntry]:
        return self

    def __next__(self) -> _UnreadableEntry:
        return next(self._entries)

    def close(self) -> None:
        self._entries = iter([])


def _scan_unopenable(folder: bytes) -> _UnreadableKindScan:
    raise PermissionError(errno.EACCES, "permission denied", folder)


class CleanupWorld:
    def __init__(self, policy: dict[str, Any], excludes: str = DEFAULT_EXCLUDES):
        self.world = WorkflowWorld(policy)
        exclude = self.world.original / ".git" / "info" / "exclude"

        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text(excludes, encoding="utf-8")

    def make_task(self, number: int, branch: str) -> tuple[Path, str]:
        worktree = self.world.add_worktree(branch)
        tip = self.world.commit_file(worktree, f"{branch}.txt", "work\n", f"Feat: add {branch}")

        if number:
            self.world.open_pull_request(number, branch, worktree)
        return worktree, tip

    def cleanup(self, worktree: Path, *arguments: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return self.world.run_script("worktree-cleanup", [str(worktree), *arguments], cwd or self.world.root)

    def has_branch(self, branch: str) -> bool:
        return bool(self.world.git(self.world.original, "branch", "--list", branch))

    def has_remote_branch(self, branch: str) -> bool:
        return bool(self.world.git(self.world.remote, "branch", "--list", branch))


class PullRequestCleanupTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cleanup_world = CleanupWorld(PULL_REQUEST_POLICY)
        self.world = self.cleanup_world.world
        self.addCleanup(self.world.close)

    def merge(self, worktree: Path, *arguments: str) -> None:
        """pr-merge runs in this process with its gh calls answered here too, as the merge tool's own tests run it,
        which halves a merge's time; the folder it changes to is left again at once, so this process never works in a
        worktree the cleanup judges."""
        folder = os.getcwd()

        try:
            result = merge_on_test_time(self, self.world, worktree, SleepClock(), *arguments)
        finally:
            os.chdir(folder)
        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)

    def test_squash_merged_branch_is_removed_on_the_pull_request_record_not_on_ancestry(self) -> None:
        worktree, tip = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        is_ancestor = subprocess.run(
            ["git", "-C", str(self.world.original), "merge-base", "--is-ancestor", tip, BASE],
            env=self.world.environment,
            check=False,
        )
        result = self.cleanup_world.cleanup(worktree)

        self.assertNotEqual(is_ancestor.returncode, 0)
        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(worktree.exists())
        self.assertFalse(self.cleanup_world.has_branch("task-a"))
        self.assertTrue(self.cleanup_world.has_remote_branch("task-a"))
        self.assertIn(REMOTE_DELETION_WORDS, result.stdout)

    def test_remote_branch_that_moved_after_the_merge_is_kept(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        helper = self.world.root / "mover"
        self.world.git(self.world.root, "clone", "-q", "--branch", "task-a", str(self.world.remote), str(helper))
        moved = self.world.commit_file(helper, "later.txt", "later\n", "Feat: add work after the merge")
        self.world.git(helper, "push", "-q", "origin", "task-a")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertIn("Kept task-a on origin", result.stdout)
        self.assertEqual(self.world.git(self.world.remote, "rev-parse", "refs/heads/task-a"), moved)

    def test_a_branch_whose_name_ends_like_another_keeps_the_other(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        self.world.git(self.world.original, "push", "-q", "origin", f"{BASE}:refs/heads/team/task-a")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertTrue(self.cleanup_world.has_remote_branch("team/task-a"))

    def test_commit_after_the_merged_head_keeps_the_worktree(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        self.world.commit_file(worktree, "later.txt", "later\n", "Feat: add a later change")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("no merged pull request", result.stderr)
        self.assertTrue(worktree.exists())
        self.assertTrue(self.cleanup_world.has_branch("task-a"))

    def test_a_squash_merged_commit_keeps_a_folder_without_a_branch(self) -> None:
        """Without a branch no pull request is looked up, so only ancestry counts (master's decision, 2026-12-27)."""
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        self.world.git(worktree, "checkout", "-q", "--detach")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(DETACHED_OUTSIDE_WORDS, result.stderr)
        self.assertTrue(worktree.exists())

    def test_open_pull_request_keeps_the_worktree(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertTrue(worktree.exists())

    def test_untracked_and_unlisted_ignored_files_keep_the_worktree(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)

        for name, words in (("draft.txt", "untracked"), ("secret.local", "cleanupIgnored")):
            with self.subTest(name):
                self.world.write(worktree, name, "keep me\n")
                result = self.cleanup_world.cleanup(worktree)
                (worktree / name).unlink()

                self.assertEqual(result.returncode, EXIT_NOT_READY)
                self.assertIn(words, result.stderr)
                self.assertTrue(worktree.exists())

    def test_regenerable_ignored_files_do_not_block(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        self.world.write(worktree, "node_modules/package/index.js", "module.exports = 1\n")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(worktree.exists())

    def test_a_tagged_cache_folder_does_not_block(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        self.world.write(worktree, CACHE_TAG, f"{CACHE_TAG_SIGNATURE}\n# written by a tool\n")
        self.world.write(worktree, f"{CACHE_FOLDER}/3.9/data.json", "{}\n")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(worktree.exists())

    def test_a_cache_tag_without_its_exact_signature_keeps_the_worktree(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        self.world.write(worktree, CACHE_TAG, f"{CACHE_TAG_SIGNATURE.lower()}\n")
        self.world.write(worktree, f"{CACHE_FOLDER}/data.json", "{}\n")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(f"{CACHE_FOLDER_ENTRY!r} (2 files)", result.stderr)
        self.assertTrue(worktree.exists())

    def test_a_linked_cache_tag_keeps_the_worktree(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        self.world.write(self.world.root, "real.tag", f"{CACHE_TAG_SIGNATURE}\n")
        self.world.write(worktree, f"{CACHE_FOLDER}/data.json", "{}\n")
        (worktree / CACHE_TAG).symlink_to(self.world.root / "real.tag")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(f"{CACHE_FOLDER_ENTRY!r} (2 files)", result.stderr)
        self.assertTrue(worktree.exists())

    def test_an_orca_terminal_leaves_its_own_folder_to_the_session_that_started_it(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        self.world.environment["ORCA_WORKTREE_ID"] = f"terminal::{worktree}"
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("this Orca terminal works in it", result.stdout + result.stderr)
        self.assertTrue(worktree.exists())

    def test_an_orca_terminal_in_another_folder_removes_this_one(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        self.world.environment["ORCA_WORKTREE_ID"] = f"terminal::{self.world.original}"
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(worktree.exists())

    def test_a_process_working_in_the_worktree_keeps_it(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        sleeper = subprocess.Popen(SLEEP_COMMAND, cwd=worktree)
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(str(sleeper.pid), result.stderr)
        self.assertTrue(worktree.exists())

    def test_the_calling_session_inside_the_worktree_does_not_block_itself(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        result = self.cleanup_world.cleanup(worktree, cwd=worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)

    def test_abandoned_task_removes_the_worktree_and_keeps_its_branches(self) -> None:
        worktree, tip = self.cleanup_world.make_task(1, "task-a")
        result = self.cleanup_world.cleanup(worktree, ABANDONED_OPTION)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(worktree.exists())
        self.assertEqual(self.world.git(self.world.original, "rev-parse", "task-a"), tip)
        self.assertTrue(self.cleanup_world.has_remote_branch("task-a"))

    def test_abandoned_task_with_uncommitted_work_is_kept(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self.world.write(worktree, "task-a.txt", "changed but not committed\n")
        result = self.cleanup_world.cleanup(worktree, ABANDONED_OPTION)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertTrue(worktree.exists())

    def test_the_original_checkout_is_never_removed(self) -> None:
        result = self.cleanup_world.cleanup(self.world.original, ABANDONED_OPTION)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("original checkout", result.stderr)
        self.assertTrue(self.world.original.exists())

    def test_a_branch_without_commits_of_its_own_is_removed_without_a_pull_request(self) -> None:
        worktree = self.world.add_worktree("task-e")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(worktree.exists())
        self.assertFalse(self.cleanup_world.has_branch("task-e"))

    def test_a_pull_request_merged_into_another_base_does_not_count(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        state = self.world.load_state()
        state["pulls"]["1"]["base"] = "release"
        self.world.save_state(state)
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(f"no merged pull request into {BASE}", result.stderr)
        self.assertTrue(worktree.exists())

    def test_check_reports_without_changing_anything(self) -> None:
        waiting, _ = self.cleanup_world.make_task(1, "task-a")
        empty = self.world.add_worktree("task-e")
        refused = self.cleanup_world.cleanup(waiting, CHECK_OPTION)
        ready = self.cleanup_world.cleanup(empty, CHECK_OPTION)

        self.assertEqual(refused.returncode, EXIT_NOT_READY)
        self.assertEqual(ready.returncode, EXIT_DONE, ready.stderr)
        self.assertIn("Ready to remove", ready.stdout)
        self.assertTrue(waiting.exists())
        self.assertTrue(empty.exists())
        self.assertTrue(self.cleanup_world.has_branch("task-e"))

    def test_removal_writes_the_restore_list_before_deleting(self) -> None:
        worktree, tip = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        result = self.cleanup_world.cleanup(worktree)
        restore = _read_restore_list(result)
        lines = restore.read_text(encoding="utf-8")

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertLess(result.stdout.index(RESTORE_LIST_LINE), result.stdout.index("Removed the worktree"))
        self.assertIn(f"local task-a {tip} worktree #1: ", lines)
        self.assertIn("worktree add", lines)
        self.assertIn(f"remote task-a {tip} worktree #1: ", lines)

    def test_the_restore_list_brings_back_a_squash_merged_branch_after_git_prunes_it(self) -> None:
        worktree, tip = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        result = self.cleanup_world.cleanup(worktree)
        _run_offered_deletion(result, self.world.environment)
        kept, restored = self._prune_and_restore(result, tip)

        self.assertFalse(kept)
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual(self.world.git(worktree, "rev-parse", "HEAD"), tip)

    def test_no_remote_line_for_a_remote_branch_the_removal_leaves(self) -> None:
        worktree, tip = self.cleanup_world.make_task(1, "task-a")
        self.merge(worktree)
        self.world.git(self.world.remote, "branch", "-D", "task-a")
        result = self.cleanup_world.cleanup(worktree)
        restore = _read_restore_list(result)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertNotIn("remote task-a", restore.read_text(encoding="utf-8"))

    def test_a_tracking_ref_that_differs_from_origin_keeps_the_worktree(self) -> None:
        worktree = self.world.add_worktree("task-e")
        other = self.world.commit_file(self.world.add_worktree("task-f"), "f.txt", "f\n", "Feat: add f")
        self.world.git(self.world.original, "update-ref", f"refs/remotes/origin/{BASE}", other)
        result = self.cleanup_world.cleanup(worktree, CHECK_OPTION)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(f"git fetch origin {BASE}", result.stderr)
        self.assertTrue(worktree.exists())

    def test_check_leaves_the_index_and_filters_alone(self) -> None:
        worktree = self.world.add_worktree("task-e")
        marker = self.world.root / "filter-ran"
        tracked = next(path for path in worktree.iterdir() if path.is_file())
        index = Path(self.world.git(worktree, "rev-parse", "--git-path", "index"))
        index = index if index.is_absolute() else worktree / index
        self.world.git(worktree, "config", "filter.probe.clean", f"touch {marker}; cat")
        info = Path(self.world.git(worktree, "rev-parse", "--git-common-dir")) / "info"
        info.mkdir(exist_ok=True)
        (info / "attributes").write_text(f"{tracked.name} filter=probe\n", encoding="utf-8")
        os.utime(tracked, (1, 1))
        before = index.read_bytes()
        result = self.cleanup_world.cleanup(worktree, CHECK_OPTION)

        self.assertIn(result.returncode, (EXIT_DONE, EXIT_NOT_READY), result.stderr)
        self.assertEqual(index.read_bytes(), before)
        self.assertFalse(marker.exists())

    def test_a_branch_merged_past_on_another_computer_is_removed(self) -> None:
        worktree, tip = self.cleanup_world.make_task(1, "task-a")
        merged_head = self._merge_from_another_computer()
        check = self.cleanup_world.cleanup(worktree, CHECK_OPTION)
        result = self.cleanup_world.cleanup(worktree)
        restore = _read_restore_list(result)

        self.assertNotEqual(merged_head, tip)
        self.assertFalse(self._has_commit(merged_head))
        self.assertEqual(check.returncode, EXIT_DONE, check.stderr)
        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(worktree.exists())
        self.assertFalse(self.cleanup_world.has_branch("task-a"))
        self.assertIn(f"local task-a {tip} worktree #1: ", restore.read_text(encoding="utf-8"))

    def test_a_commit_the_merge_did_not_take_keeps_a_branch_merged_past(self) -> None:
        worktree, _ = self.cleanup_world.make_task(1, "task-a")
        self._merge_from_another_computer()
        self.world.commit_file(worktree, "later.txt", "later\n", "Feat: add a later change")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(f"no merged pull request into {BASE} holds task-a's last commit", result.stderr)
        self.assertTrue(worktree.exists())
        self.assertTrue(self.cleanup_world.has_branch("task-a"))

    def test_the_restore_list_brings_back_a_branch_merged_past_after_git_prunes_it(self) -> None:
        self.world.update_state(deleteBranchOnMerge=True)
        worktree, tip = self.cleanup_world.make_task(1, "task-a")
        self._merge_from_another_computer()
        result = self.cleanup_world.cleanup(worktree)
        self.world.git(self.world.original, "update-ref", "-d", "refs/remotes/origin/task-a")
        kept, restored = self._prune_and_restore(result, tip)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(kept)
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual(self.world.git(worktree, "rev-parse", "HEAD"), tip)

    def test_a_head_past_the_listed_commits_still_proves_the_merge(self) -> None:
        worktree, tip = self._make_long_task()
        self.merge(worktree)
        listed = self._list_merged_commits()
        result = self.cleanup_world.cleanup(worktree)

        self.assertNotIn(tip, listed)
        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(worktree.exists())

    def test_a_last_commit_past_the_listed_commits_keeps_a_branch_merged_past(self) -> None:
        worktree, tip = self._make_long_task()
        self._merge_from_another_computer()
        listed = self._list_merged_commits()
        result = self.cleanup_world.cleanup(worktree)

        self.assertNotIn(tip, listed)
        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("no merged pull request", result.stderr)
        self.assertTrue(worktree.exists())
        self.assertTrue(self.cleanup_world.has_branch("task-a"))

    def test_a_listing_in_another_shape_is_a_failed_lookup(self) -> None:
        worktree, tip = self.cleanup_world.make_task(1, "task-a")
        cleanup = load_script("worktree-cleanup")
        record = {"number": 1, "headRefOid": tip}
        answers: dict[str, Any] = {
            "gh failing": cleanup.CommandError("gh failed"),
            "not a list": {"message": "Not Found"},
            "no head": [{"number": 1, "commits": []}],
            "no commits": [record],
            "flag number": [{**record, "number": True, "commits": []}],
            "bare commit": [{**record, "commits": [tip]}],
        }

        for name, answer in answers.items():
            with (
                self.subTest(name),
                mock.patch.dict(os.environ, self.world.environment, clear=True),
                mock.patch.object(cleanup, "read_json", side_effect=[answer]),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                exit_code = cleanup.main([str(worktree)])

                self.assertEqual(exit_code, EXIT_COMMAND_FAILED)
                self.assertTrue(worktree.exists())
                self.assertTrue(self.cleanup_world.has_branch("task-a"))

    def _merge_from_another_computer(self) -> str:
        """A merge run from another computer moves nothing here: GitHub's update-branch puts a merge commit on the head,
        and only the fetched base shows the merge."""
        other_computer = self.world.root / "other-computer"

        self.world.push_base_commit("other.txt", "other\n")
        self.world.git(self.world.root, "clone", "-q", str(self.world.remote), str(other_computer))
        self.merge(other_computer, "1", *MERGE_WAIT)
        self.world.git(self.world.original, "fetch", "-q", "origin", BASE)
        return str(self.world.load_state()["pulls"]["1"]["mergedHead"])

    def _make_long_task(self) -> tuple[Path, str]:
        worktree = self.world.add_worktree("task-a")

        self._add_empty_commits(worktree, "task-a", LISTED_COMMIT_LIMIT)
        tip = self.world.commit_file(worktree, "task-a.txt", "work\n", "Feat: add task-a")

        self.world.open_pull_request(1, "task-a", worktree)
        return worktree, tip

    def _add_empty_commits(self, worktree: Path, branch: str, count: int) -> None:
        """One git fast-import run instead of a commit process each: the first names the branch's tip as its parent,
        and every later one follows the commit before it, keeping the tree, so the worktree's files stay as they are."""
        parent = self.world.git(worktree, "rev-parse", "HEAD")
        commits = [_FAST_IMPORT_COMMIT.format(branch=branch, step=step) for step in range(count)]
        stream = commits[0] + f"from {parent}\n" + "".join(commits[1:])
        result = subprocess.run(
            ["git", "-C", str(worktree), "fast-import", "--quiet", "--date-format=now"],
            input=stream,
            env=self.world.environment,
            capture_output=True,
            text=True,
            encoding=ENCODING,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.world.git(worktree, "status", "--porcelain"), "")

    def _list_merged_commits(self) -> list[str]:
        listing = subprocess.run(
            ["gh", "pr", "list", "--head", "task-a", "--base", BASE, "--state", "merged", "--json", COMMITS_FIELD],
            cwd=self.world.original,
            env=self.world.environment,
            capture_output=True,
            text=True,
            check=True,
        )

        return [item["oid"] for entry in json.loads(listing.stdout) for item in entry[COMMITS_FIELD]]

    def _prune_and_restore(
        self, result: subprocess.CompletedProcess[str], tip: str
    ) -> tuple[bool, subprocess.CompletedProcess[str]]:
        restore = _read_restore_list(result)
        local = next(line for line in restore.read_text(encoding="utf-8").splitlines() if line.startswith("local "))

        self.world.git(self.world.original, "reflog", "expire", "--expire=now", "--all")
        self.world.git(self.world.original, "gc", "-q", "--prune=now")
        return self._has_commit(tip), self._run_restore_line(local)

    def _run_restore_line(self, line: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            line.split(": ", 1)[1],
            shell=True,
            env=self.world.environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def _has_commit(self, commit: str) -> bool:
        found = subprocess.run(
            ["git", "-C", str(self.world.original), "cat-file", "-e", commit],
            env=self.world.environment,
            check=False,
        )

        return found.returncode == 0


class LocalIntegrationCleanupTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cleanup_world = CleanupWorld(LOCAL_POLICY)
        self.world = self.cleanup_world.world
        self.addCleanup(self.world.close)

    def test_a_worktree_on_the_base_branch_is_never_removed(self) -> None:
        worktree = self.world.original / ".claude" / "worktrees" / "on-base"
        self.world.git(self.world.original, "switch", "-q", "-c", "elsewhere")
        self.world.git(self.world.original, "worktree", "add", "-q", str(worktree), BASE)
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("base branch", result.stderr)
        self.assertTrue(worktree.exists())
        self.assertTrue(self.cleanup_world.has_branch(BASE))

    def test_a_failed_ancestry_lookup_is_a_failure_not_a_no(self) -> None:
        commands = load_script("integration_commands")

        with self.assertRaises(commands.CommandError):
            commands.is_ancestor_checked(self.world.original, "HEAD", "refs/heads/no-such-branch")

    def test_integrated_branch_is_removed_on_ancestry(self) -> None:
        worktree, _ = self.cleanup_world.make_task(0, "task-a")
        integrated = self.world.run_script("local-integrate", [], worktree)
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(integrated.returncode, EXIT_DONE, integrated.stderr)
        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(worktree.exists())
        self.assertFalse(self.cleanup_world.has_branch("task-a"))

    def test_branch_not_yet_integrated_is_kept(self) -> None:
        worktree, _ = self.cleanup_world.make_task(0, "task-a")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("is not in main", result.stderr)
        self.assertTrue(worktree.exists())

    def test_a_pushed_branch_stays_on_origin_until_the_base_is_pushed(self) -> None:
        worktree, tip = self.cleanup_world.make_task(0, "task-a")
        self.world.git(worktree, "push", "-q", "origin", "task-a")
        integrated = self.world.run_script("local-integrate", [], worktree)
        result = self.cleanup_world.cleanup(worktree)
        restore = _read_restore_list(result).read_text(encoding="utf-8")

        self.assertEqual(integrated.returncode, EXIT_DONE, integrated.stderr)
        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(worktree.exists())
        self.assertIn(UNPUSHED_BASE_NOTE, result.stdout)
        self.assertEqual(self.world.git(self.world.remote, "rev-parse", "refs/heads/task-a"), tip)
        self.assertNotIn("remote task-a", restore)
        self.assertIn(f"# Kept task-a on origin: {UNPUSHED_BASE_NOTE}", restore)


class DirectCleanupTest(unittest.TestCase):
    """A repository that commits straight to the base in its original checkout, where a tool such as the weekly vault
    runner makes a worktree of its own and brings its commits in."""

    def setUp(self) -> None:
        self.cleanup_world = CleanupWorld(DIRECT_POLICY)
        self.world = self.cleanup_world.world
        self.addCleanup(self.world.close)

    def test_a_branch_in_the_original_checkouts_base_is_removed(self) -> None:
        worktree, _ = self.cleanup_world.make_task(0, "task-a")
        self._bring_in("task-a")
        check = self.cleanup_world.cleanup(worktree, CHECK_OPTION)
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(check.returncode, EXIT_DONE, check.stderr)
        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(worktree.exists())
        self.assertFalse(self.cleanup_world.has_branch("task-a"))
        self.assertIn("task-a is not on origin.", result.stdout)

    def test_a_branch_not_in_the_base_is_kept(self) -> None:
        worktree, _ = self.cleanup_world.make_task(0, "task-a")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(f"is not in {BASE}", result.stderr)
        self.assertTrue(worktree.exists())
        self.assertTrue(self.cleanup_world.has_branch("task-a"))

    def test_a_commit_after_bringing_in_keeps_the_worktree(self) -> None:
        worktree, _ = self.cleanup_world.make_task(0, "task-a")
        self._bring_in("task-a")
        self.world.commit_file(worktree, "later.txt", "later\n", "Feat: add a later change")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertTrue(worktree.exists())

    def test_unsaved_and_unlisted_ignored_files_keep_the_worktree(self) -> None:
        worktree, _ = self.cleanup_world.make_task(0, "task-a")
        self._bring_in("task-a")

        for name, words in (("draft.txt", "untracked"), ("secret.local", "cleanupIgnored")):
            with self.subTest(name):
                self.world.write(worktree, name, "keep me\n")
                result = self.cleanup_world.cleanup(worktree)
                (worktree / name).unlink()

                self.assertEqual(result.returncode, EXIT_NOT_READY)
                self.assertIn(words, result.stderr)
                self.assertTrue(worktree.exists())

    def test_a_pushed_branch_stays_on_origin_until_the_base_is_pushed(self) -> None:
        worktree, tip = self.cleanup_world.make_task(0, "task-a")
        self.world.git(worktree, "push", "-q", "origin", "task-a")
        self._bring_in("task-a")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertIn(UNPUSHED_BASE_NOTE, result.stdout)
        self.assertEqual(self.world.git(self.world.remote, "rev-parse", "refs/heads/task-a"), tip)

    def test_a_pushed_branch_goes_once_origins_base_holds_it(self) -> None:
        worktree, tip = self.cleanup_world.make_task(0, "task-a")
        self.world.git(worktree, "push", "-q", "origin", "task-a")
        self._bring_in("task-a")
        self.world.git(self.world.original, "push", "-q", "origin", BASE)
        result = self.cleanup_world.cleanup(worktree)
        restore = _read_restore_list(result).read_text(encoding="utf-8")
        kept = self.cleanup_world.has_remote_branch("task-a")
        command = _run_offered_deletion(result, self.world.environment)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertTrue(kept)
        self.assertIn(f"remote task-a {tip} worktree", restore)
        self.assertIn(command, restore)
        self.assertFalse(self.cleanup_world.has_remote_branch("task-a"))

    def test_a_base_origin_moved_past_this_computer_keeps_the_remote_branch(self) -> None:
        """Origin's base holds the tip, but this computer has not fetched it, so nothing here can show that."""
        worktree, tip = self.cleanup_world.make_task(0, "task-a")
        self.world.git(worktree, "push", "-q", "origin", "task-a")
        self._bring_in("task-a")
        self.world.git(self.world.original, "push", "-q", "origin", BASE)
        self.world.push_base_commit("other.txt", "other\n")
        self.world.git(self.world.original, "update-ref", "-d", f"refs/remotes/origin/{BASE}")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertIn(UNPUSHED_BASE_NOTE, result.stdout)
        self.assertEqual(self.world.git(self.world.remote, "rev-parse", "refs/heads/task-a"), tip)

    def test_a_branch_checked_out_with_a_wider_list_stops_the_cleanup(self) -> None:
        """The original checkout is writable here, so a branch there that lets more files go must not decide."""
        worktree, _ = self.cleanup_world.make_task(0, "task-a")
        self._bring_in("task-a")
        self.world.git(self.world.original, "switch", "-q", "-c", "wider")
        wider = {**DIRECT_POLICY, "cleanupIgnored": ["draft.txt"]}
        self.world.commit_file(self.world.original, ".agent-workflow.json", json.dumps(wider), "Chore: let drafts go")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NO_POLICY, result.stderr)
        self.assertIn("is not the one its base branch", result.stderr)
        self.assertTrue(worktree.exists())

    def _bring_in(self, branch: str) -> None:
        self.world.git(self.world.original, "merge", "-q", "--ff-only", branch)


class NotesLinkCleanupTest(unittest.TestCase):
    """Once the work is integrated, links in notes into the worktree are pointed at the original checkout right before
    the removal, and review records keep what they recorded, a stand-in reviewer's answer with no brief beside it
    included (2026-12-30)."""

    def setUp(self) -> None:
        self.cleanup_world = CleanupWorld(DIRECT_POLICY)
        self.world = self.cleanup_world.world
        self.addCleanup(self.world.close)
        self.worktree, _ = self.cleanup_world.make_task(0, "task-a")
        self.notes = self.world.home / "Documents" / "session-notes" / "project"
        self.old = f"file://{self.worktree.resolve()}/task-a.txt"
        self.new = f"file://{self.world.original.resolve()}/task-a.txt"
        self.text = f"See [the change]({self.old}) line 1.\n"
        self.report = self._write_note("report.md")
        self.answer = self._write_note("reviews/review-topic-answer.md")

    def test_integrated_work_points_notes_links_at_the_original_and_leaves_review_records(self) -> None:
        self.world.git(self.world.original, "merge", "-q", "--ff-only", "task-a")
        result = self.cleanup_world.cleanup(self.worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(self.worktree.exists())
        self.assertEqual(self.report.read_text(encoding=ENCODING), self.text.replace(self.old, self.new))
        self.assertEqual(self.answer.read_text(encoding=ENCODING), self.text)
        self.assertIn("Pointed 1 notes link(s) in 1 file(s)", result.stdout)

    def test_a_file_the_base_holds_counts_even_when_the_checkout_lacks_it_on_disk(self) -> None:
        self.world.git(self.world.original, "merge", "-q", "--ff-only", "task-a")
        (self.world.original / "task-a.txt").unlink()
        self.world.git(self.world.original, "update-index", "--assume-unchanged", "task-a.txt")
        result = self.cleanup_world.cleanup(self.worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertEqual(self.report.read_text(encoding=ENCODING), self.text.replace(self.old, self.new))

    def test_a_link_to_a_file_the_base_lacks_is_left_and_listed(self) -> None:
        missing = self._write_note("missing.md", f"[gone](file://{self.worktree.resolve()}/never-committed.txt)\n")
        before = missing.read_text(encoding=ENCODING)
        self.world.git(self.world.original, "merge", "-q", "--ff-only", "task-a")
        result = self.cleanup_world.cleanup(self.worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertEqual(missing.read_text(encoding=ENCODING), before)
        self.assertIn(
            "Left 1 link(s) that name the worktree folder itself or a file the original checkout lacks", result.stdout
        )

    def test_the_check_says_what_it_would_point_and_changes_nothing(self) -> None:
        self.world.git(self.world.original, "merge", "-q", "--ff-only", "task-a")
        result = self.cleanup_world.cleanup(self.worktree, CHECK_OPTION)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertTrue(self.worktree.exists())
        self.assertEqual(self.report.read_text(encoding=ENCODING), self.text)
        self.assertIn("Would point 1 notes link(s)", result.stdout)

    def test_a_file_on_disk_that_leads_back_into_the_worktree_is_not_held(self) -> None:
        self.world.git(self.world.original, "merge", "-q", "--ff-only", "task-a")
        exclude = self.world.original / ".git" / "info" / "exclude"

        with exclude.open("a", encoding=ENCODING) as opened:
            opened.write("linked\n")
        (self.world.original / "linked").symlink_to(self.worktree)
        text = f"[scratch](file://{self.worktree.resolve()}/linked/.git)\n"
        note = self._write_note("scratch-link.md", text)
        result = self.cleanup_world.cleanup(self.worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertEqual(note.read_text(encoding=ENCODING), text)

    def test_the_check_counts_a_plan_it_is_about_to_copy_as_held(self) -> None:
        self.world.git(self.world.original, "merge", "-q", "--ff-only", "task-a")
        exclude = self.world.original / ".git" / "info" / "exclude"
        plan = "claude-plans/plan-task.md"

        with exclude.open("a", encoding=ENCODING) as opened:
            opened.write("claude-plans/\n")
        self.world.write(self.worktree, plan, "# Plan\n")
        note = self._write_note("plan-link.md", f"[plan](file://{self.worktree.resolve()}/{plan})\n")
        check = self.cleanup_world.cleanup(self.worktree, CHECK_OPTION)
        result = self.cleanup_world.cleanup(self.worktree)

        self.assertEqual(check.returncode, EXIT_DONE, check.stderr)
        self.assertIn("Would point 2 notes link(s)", check.stdout)
        self.assertNotIn("Left", check.stdout)
        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertEqual(note.read_text(encoding=ENCODING), f"[plan](file://{self.world.original.resolve()}/{plan})\n")

    def test_an_abandoned_task_leaves_the_links_and_counts_them(self) -> None:
        result = self.cleanup_world.cleanup(self.worktree, ABANDONED_OPTION)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertEqual(self.report.read_text(encoding=ENCODING), self.text)
        self.assertIn("1 notes link(s) into this abandoned worktree open nothing once it goes", result.stdout)
        self.assertNotIn("worktree_links.py", result.stdout)

    def test_a_failed_notes_change_only_warns_and_the_worktree_still_goes(self) -> None:
        self.world.git(self.world.original, "merge", "-q", "--ff-only", "task-a")
        self.report.parent.chmod(0o500)
        self.addCleanup(self.report.parent.chmod, 0o755)
        result = self.cleanup_world.cleanup(self.worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(self.worktree.exists())
        self.assertEqual(self.report.read_text(encoding=ENCODING), self.text)
        self.assertIn("Could not read or change", result.stdout)

    def _write_note(self, name: str, text: str | None = None) -> Path:
        path = self.notes / name

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.text if text is None else text, encoding=ENCODING)
        return path


class DetachedCleanupTest(unittest.TestCase):
    """A worktree with no branch checked out goes only when every commit it holds or held is already in the base, Git
    runs no operation there, and no session that may still run owns it (master's decision, 2026-12-27)."""

    def setUp(self) -> None:
        self.cleanup_world = CleanupWorld(PULL_REQUEST_POLICY)
        self.world = self.cleanup_world.world
        self.addCleanup(self.world.close)

    def test_a_folder_on_the_base_is_removed_and_its_restore_line_makes_it_again(self) -> None:
        worktree = self._add_detached_worktree("on-base")
        tip = self.world.git(worktree, "rev-parse", "HEAD")
        check = self.cleanup_world.cleanup(worktree, CHECK_OPTION)
        is_kept_after_check = worktree.exists() and not self._has_restore_lists()
        result = self.cleanup_world.cleanup(worktree)
        restore = _read_restore_list(result).read_text(encoding=ENCODING)
        command = restore.split(DETACHED_RESTORE_WORDS, 1)[1].splitlines()[0]

        self.assertEqual(check.returncode, EXIT_DONE, check.stderr)
        self.assertTrue(is_kept_after_check)
        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(worktree.exists())
        self.assertIn("Deleted no branch", result.stdout)
        subprocess.run(shlex.split(command), env=self.world.environment, check=True, capture_output=True)
        self.assertEqual(self.world.git(worktree, "rev-parse", "HEAD"), tip)

    def test_a_plan_in_the_folder_is_copied_before_it_goes(self) -> None:
        excludes = self.world.original / ".git" / "info" / "exclude"
        excludes.write_text(PLAN_EXCLUDES, encoding=ENCODING)
        worktree = self._add_detached_worktree("with-plan")
        self.world.write(worktree, PLAN_FILE, PLAN_TEXT)
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertEqual((self.world.original / PLAN_FILE).read_text(encoding=ENCODING), PLAN_TEXT)

    def test_notes_links_into_the_folder_point_at_the_original_before_it_goes(self) -> None:
        worktree = self._add_detached_worktree("with-links")
        tracked = self.world.git(worktree, "ls-files").splitlines()[0]
        notes = self.world.home / "Documents" / "session-notes" / "project"
        report = notes / "report.md"

        notes.mkdir(parents=True)
        report.write_text(f"[file](file://{worktree.resolve()}/{tracked})\n", encoding=ENCODING)
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertEqual(
            report.read_text(encoding=ENCODING), f"[file](file://{self.world.original.resolve()}/{tracked})\n"
        )

    def test_a_commit_of_its_own_keeps_the_folder(self) -> None:
        worktree = self._add_detached_worktree("own-commit")
        self._commit_work(worktree)
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(DETACHED_OUTSIDE_WORDS, result.stderr)
        self.assertTrue(worktree.exists())

    def test_a_commit_the_head_moved_away_from_keeps_the_folder(self) -> None:
        worktree = self._add_detached_worktree("moved-away")
        self._commit_work(worktree)
        self.world.git(worktree, "checkout", "-q", "--detach", f"origin/{BASE}")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(DETACHED_OUTSIDE_WORDS, result.stderr)
        self.assertTrue(worktree.exists())

    def test_a_commit_only_the_first_logged_move_came_from_keeps_the_folder(self) -> None:
        """After the log expired, its oldest line still names the commit HEAD moved from, which %H leaves out."""
        worktree = self._add_detached_worktree("expired-log")
        loose = self._make_loose_commit(worktree)
        log = self._read_linked(worktree).git_directory / HEAD_LOG_PATH
        line = log.read_bytes().splitlines()[0]
        log.write_bytes(loose.encode(ENCODING) + line[len(loose) :] + b"\n")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(loose[:12], result.stderr)
        self.assertTrue(worktree.exists())

    def test_a_commit_only_a_ref_of_the_folder_names_keeps_it(self) -> None:
        for ref in ("refs/worktree/aside", "refs/bisect/bad", "ORIG_HEAD"):
            with self.subTest(ref):
                worktree = self._add_detached_worktree(ref.replace("/", "-"))
                loose = self._make_loose_commit(worktree)
                self.world.git(worktree, "update-ref", ref, loose)
                result = self.cleanup_world.cleanup(worktree)

                self.assertEqual(result.returncode, EXIT_NOT_READY)
                self.assertIn(loose[:12], result.stderr)
                self.assertTrue(worktree.exists())

    def test_a_missing_head_log_keeps_the_folder(self) -> None:
        worktree = self._add_detached_worktree("no-log")
        (self._read_linked(worktree).git_directory / HEAD_LOG_PATH).unlink()
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(NO_HEAD_LOG_WORDS, result.stderr)
        self.assertTrue(worktree.exists())

    def test_an_unreadable_or_damaged_head_log_stops_the_cleanup(self) -> None:
        damages = (
            ("unreadable", self._make_unreadable),
            ("damaged", self._damage_line),
            ("blank-line", self._add_blank_line),
        )

        for name, damage in damages:
            with self.subTest(name):
                worktree = self._add_detached_worktree(name)
                damage(self._read_linked(worktree).git_directory / HEAD_LOG_PATH)
                result = self.cleanup_world.cleanup(worktree)

                self.assertEqual(result.returncode, EXIT_COMMAND_FAILED, result.stderr)
                self.assertIn("HEAD log", result.stderr)
                self.assertTrue(worktree.exists())

    def test_a_head_log_naming_no_commit_keeps_the_folder(self) -> None:
        worktree = self._add_detached_worktree("zero-log")
        log = self._read_linked(worktree).git_directory / HEAD_LOG_PATH
        line = log.read_bytes().splitlines()[0]
        zero = b"0" * len(line.split(b" ")[0])
        log.write_bytes(zero + b" " + zero + line[2 * len(zero) + 1 :] + b"\n")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(NO_HEAD_LOG_WORDS, result.stderr)
        self.assertTrue(worktree.exists())

    def test_abandoning_a_folder_without_a_branch_keeps_it(self) -> None:
        worktree = self._add_detached_worktree("abandoned")
        result = self.cleanup_world.cleanup(worktree, ABANDONED_OPTION)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(ABANDONED_OPTION, result.stderr)
        self.assertTrue(worktree.exists())

    def test_uncommitted_work_keeps_the_folder(self) -> None:
        worktree = self._add_detached_worktree("unsaved")
        self.world.write(worktree, "README.md", "changed\n")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("uncommitted or untracked files", result.stderr)
        self.assertTrue(worktree.exists())

    def test_a_bisect_in_progress_keeps_the_folder(self) -> None:
        worktree = self._add_detached_worktree("bisecting")
        self.world.git(worktree, "bisect", "start")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("BISECT_START", result.stderr)
        self.assertTrue(worktree.exists())

    def test_a_locked_folder_is_kept_before_anything_changes(self) -> None:
        worktree = self._add_detached_worktree("locked")
        self.world.git(self.world.original, "worktree", "lock", str(worktree))
        check = self.cleanup_world.cleanup(worktree, CHECK_OPTION)
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(check.returncode, EXIT_NOT_READY)
        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("locked", result.stderr)
        self.assertFalse(self._has_restore_lists())
        self.assertTrue(worktree.exists())

    def test_a_base_origin_moved_past_the_last_fetch_keeps_the_folder(self) -> None:
        worktree = self._add_detached_worktree("stale")
        self.world.push_base_commit("later.txt", "later\n")
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(f"git fetch origin {BASE}", result.stderr)
        self.assertTrue(worktree.exists())

    def test_an_unclaimed_folder_whose_head_moved_within_the_hour_is_kept(self) -> None:
        worktree = self._add_detached_worktree("fresh", moved_ago_seconds=0)
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("less than an hour ago", result.stderr)
        self.assertTrue(worktree.exists())

    def test_an_owner_still_running_keeps_the_folder_and_one_that_left_does_not(self) -> None:
        worktree = self._add_detached_worktree("owned", moved_ago_seconds=0)
        sleeper = self._start_sleeper()
        self._claim(worktree, "other-session", sleeper.pid)
        kept = self.cleanup_world.cleanup(worktree)
        sleeper.kill()
        sleeper.wait()
        removed = self.cleanup_world.cleanup(worktree)

        self.assertEqual(kept.returncode, EXIT_NOT_READY)
        self.assertIn(OWNER_WORDS, kept.stderr)
        self.assertEqual(removed.returncode, EXIT_DONE, removed.stderr)
        self.assertFalse(worktree.exists())

    def test_the_owner_itself_removes_its_folder(self) -> None:
        worktree = self._add_detached_worktree("own-folder", moved_ago_seconds=0)
        sleeper = self._start_sleeper()
        self._claim(worktree, "caller-session", sleeper.pid)
        session_variable = load_script("session_lineage").CLI_SESSION_VARIABLE
        environment = {**self.world.environment, session_variable: "caller-session"}
        result = self.world.run_script("worktree-cleanup", [str(worktree)], self.world.root, environment)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(worktree.exists())

    def test_an_owner_that_cannot_be_told_running_keeps_the_folder(self) -> None:
        worktree = self._add_detached_worktree("unknown-owner")
        self._claim(worktree, "unknown-session", None)
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(OWNER_WORDS, result.stderr)
        self.assertTrue(worktree.exists())

    def test_an_owner_record_that_cannot_be_read_stops_the_cleanup(self) -> None:
        worktree = self._add_detached_worktree("broken-owner")
        (self._read_linked(worktree).git_directory / "claude-owner.json").write_text("{", encoding=ENCODING)
        result = self.cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_COMMAND_FAILED, result.stderr)
        self.assertIn("could not read who owns", result.stderr)
        self.assertTrue(worktree.exists())

    def test_a_folder_on_the_local_base_is_removed_in_a_local_integration_repository(self) -> None:
        """The local base holds a commit origin lacks, so only the local base proves the folder's commit."""
        cleanup_world = CleanupWorld(LOCAL_POLICY)
        world = cleanup_world.world
        self.addCleanup(world.close)
        world.commit_file(world.original, "local.txt", "local\n", "Feat: add a local change")
        worktree = world.original / WORKTREES_PATH / "local"
        self._git_moved_ago(world, world.original, "worktree", "add", "-q", "--detach", str(worktree), BASE)
        result = cleanup_world.cleanup(worktree)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertIn(f"every commit it held is in {BASE}.", result.stdout)
        self.assertFalse(worktree.exists())

    def _start_sleeper(self) -> subprocess.Popen[bytes]:
        sleeper = subprocess.Popen(SLEEP_COMMAND)

        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        return sleeper

    def _add_detached_worktree(self, name: str, moved_ago_seconds: int = UNOWNED_QUIET_SECONDS * 2) -> Path:
        """Made with its HEAD log dated `moved_ago_seconds` back, since an unclaimed folder waits an hour."""
        worktree = self.world.original / WORKTREES_PATH / name
        arguments = ("worktree", "add", "-q", "--detach", str(worktree), f"origin/{BASE}")

        self._git_moved_ago(self.world, self.world.original, *arguments, seconds=moved_ago_seconds)
        return worktree

    def _add_blank_line(self, path: Path) -> None:
        path.write_bytes(path.read_bytes() + b"\n" + path.read_bytes())

    def _commit_work(self, worktree: Path) -> str:
        return self.world.commit_file(worktree, "work.txt", "work\n", "Feat: add work")

    def _make_loose_commit(self, worktree: Path) -> str:
        """A commit no branch, log, or ref of the folder holds yet, made without moving HEAD."""
        tree = self.world.git(worktree, "rev-parse", "HEAD^{tree}")

        return self.world.git(worktree, "commit-tree", tree, "-p", "HEAD", "-m", "Feat: keep aside")

    def _make_unreadable(self, path: Path) -> None:
        path.chmod(0)
        self.addCleanup(path.chmod, LOG_FILE_MODE)

    def _claim(self, worktree: Path, session: str, pid: int | None) -> None:
        """Records as the owner the Claude Code session `session`, whose process is `pid` (None: not known)."""
        owners = load_script("folder_owner")
        mark = owners.read_process_mark(pid) if pid is not None else None
        identity = owners.SessionIdentity(None, session, mark)

        owners.claim_folder(self._read_linked(worktree), identity, "other task", owners.ClaimMethod.CREATED)

    def _damage_line(self, path: Path) -> None:
        path.write_bytes(b"not a log line\n")

    def _git_moved_ago(
        self,
        world: WorkflowWorld,
        folder: Path,
        *arguments: str,
        seconds: int = UNOWNED_QUIET_SECONDS * 2,
    ) -> None:
        dated = f"@{int(time.time()) - seconds} +0000"
        environment = {**world.environment, "GIT_COMMITTER_DATE": dated}

        subprocess.run(["git", "-C", str(folder), *arguments], env=environment, check=True, capture_output=True)

    def _read_linked(self, worktree: Path) -> Any:
        return load_script("folder_owner").find_linked_worktree(worktree)

    def _has_restore_lists(self) -> bool:
        return (self.world.original / ".git" / "branch-sweep").exists()


class RegenerableMatchingTest(unittest.TestCase):
    """cleanupIgnored holds Git path patterns read from the repository root, matched by Git with letter case kept."""

    def setUp(self) -> None:
        self.cleanup_world = CleanupWorld(MATCHING_POLICY, MATCHING_EXCLUDES)
        self.world = self.cleanup_world.world
        self.addCleanup(self.world.close)
        self.world.git(self.world.original, "config", "core.ignorecase", "true")
        self.worktree, _ = self.cleanup_world.make_task(0, "task-a")
        self.cleanup = load_script("worktree-cleanup")
        self._run_binary_command = self.cleanup.run_binary_command
        self.outside = self.world.root / OUTSIDE_FILE
        self.world.write(self.world.root, OUTSIDE_FILE, "keep me\n")

    def test_every_listed_form_is_removed_and_links_keep_their_targets(self) -> None:
        for name in REGENERABLE_FILES:
            self.world.write(self.worktree, name, "rebuilt\n")
        for name in LINKED_NAMES:
            (self.worktree / name).parent.mkdir(parents=True, exist_ok=True)
            (self.worktree / name).symlink_to(self.outside.parent, target_is_directory=True)
        (self.worktree / "node_modules" / "broken").symlink_to(self.world.root / "missing")
        result = self.cleanup_world.cleanup(self.worktree, ABANDONED_OPTION)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(self.worktree.exists())
        self.assertTrue(self.outside.exists())

    def test_ignored_files_outside_the_listed_paths_keep_the_worktree(self) -> None:
        for name in KEPT_FILES:
            with self.subTest(name):
                self.world.write(self.worktree, name, "keep me\n")
                kept = self._find_problem(self.cleanup.KEPT_PROBLEM)
                self._remove_top_folder(name)

                self.assertIn(name, kept)

    def test_the_refusal_says_who_decides_and_how_patterns_are_read(self) -> None:
        self.world.write(self.worktree, "dist/bundle.txt", "keep me\n")
        kept = self._find_problem(self.cleanup.KEPT_PROBLEM)

        self.assertIn("the project's call", kept)
        self.assertIn("move what is worth keeping out of the worktree", kept)
        self.assertIn("read from the repository root", kept)

    def test_a_folder_of_kept_files_shows_once_with_their_count(self) -> None:
        for name in EVIDENCE_FILES:
            self.world.write(self.worktree, name, "evidence\n")
        kept = self._find_problem(self.cleanup.KEPT_PROBLEM)

        self.assertIn(f"{'dist/'!r} ({len(EVIDENCE_FILES)} files)", kept)
        self.assertNotIn("a.png", kept)

    def test_a_folder_counts_only_the_files_that_keep_the_worktree(self) -> None:
        (self.worktree / "cache").mkdir()
        for name in ("a", "bb", "cc"):
            (self.worktree / "cache" / name).write_text("rebuilt\n", encoding="utf-8")
        kept = self._find_problem(self.cleanup.KEPT_PROBLEM, ("cache/?",))

        self.assertIn(f"{'cache/'!r} (2 files)", kept)

    def test_a_failing_grouped_listing_still_names_every_kept_file(self) -> None:
        self.world.write(self.worktree, "dist/bundle.txt", "keep me\n")
        with mock.patch.object(self.cleanup, "run_binary_command", self._fail_matched_listing):
            kept = self._find_problem(self.cleanup.KEPT_PROBLEM)

        self.assertIn(repr("dist/bundle.txt"), kept)

    def test_a_link_is_not_a_folder_for_a_folder_pattern(self) -> None:
        (self.worktree / "app").mkdir()
        (self.worktree / "app" / "dist").symlink_to(self.outside.parent, target_is_directory=True)
        kept = self._find_problem(self.cleanup.KEPT_PROBLEM)

        self.assertIn("app/dist", kept)

    def test_names_differing_only_in_line_breaks_stay_apart(self) -> None:
        (self.worktree / "cache").mkdir()
        for name in LINE_BREAK_NAMES:
            (self.worktree / "cache" / name).write_text("rebuilt\n", encoding="utf-8")
        kept = self._find_problem(self.cleanup.KEPT_PROBLEM, ("cache/?",))

        self.assertIn(repr("cache/\r\n"), kept)
        self.assertNotIn(repr("cache/\n"), kept)

    def test_shown_names_keep_backslashes_line_breaks_and_unreadable_bytes_apart(self) -> None:
        shown = self.cleanup.show_paths([b"cache/\xff", b"cache/\\xff", b"cache/a\nb"])

        self.assertEqual(shown, ", ".join(repr(name) for name in ("cache/\udcff", "cache/\\xff", "cache/a\nb")))

    def test_every_kind_of_inner_repository_keeps_the_worktree(self) -> None:
        self.world.commit_file(self.worktree, "lib/tracked.txt", "tracked\n", "Feat: add a tracked folder")
        self.world.git(self.worktree, "init", "-q", "build/dependency")
        self.world.git(self.worktree, "init", "-q", "--bare", "build/backup.git")
        self.world.git(self.worktree, "init", "-q", "lib")
        self.world.write(self.worktree, "vendor/linked/.git", "gitdir: /nowhere\n")
        (self.worktree / "vendor" / "symlinked").mkdir()
        (self.worktree / "vendor" / "symlinked" / ".git").symlink_to(self.outside.parent, target_is_directory=True)
        repositories = self._find_problem(self.cleanup.REPOSITORY_PROBLEM)

        for folder in INNER_REPOSITORIES:
            with self.subTest(folder):
                self.assertIn(folder, repositories)

    def test_the_cleanup_command_keeps_inner_repositories_and_their_commits(self) -> None:
        self.world.git(self.worktree, "init", "-q", "--bare", "build/backup.git")
        self.world.git(self.worktree, "init", "-q", "build/dependency")
        dependency = self.worktree / "build" / "dependency"
        commit = self.world.commit_file(dependency, "work.txt", "not pushed anywhere\n", "Feat: add unpushed work")
        result = self.cleanup_world.cleanup(self.worktree, ABANDONED_OPTION)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(self.cleanup.REPOSITORY_PROBLEM, result.stderr)
        self.assertTrue((self.worktree / "build" / "backup.git" / "HEAD").exists())
        self.assertEqual(self.world.git(dependency, "rev-parse", "HEAD"), commit)

    def test_without_a_list_every_ignored_file_keeps_the_worktree(self) -> None:
        self.world.write(self.worktree, "cache/data.txt", "rebuilt\n")
        kept = self._find_problem(self.cleanup.KEPT_PROBLEM, ())

        self.assertIn("cache/data.txt", kept)

    def test_a_search_or_git_failure_stops_the_cleanup_before_anything_is_removed(self) -> None:
        failures = {
            "a folder that cannot be opened": mock.patch("os.scandir", _scan_unopenable),
            "an entry whose kind cannot be read": mock.patch("os.scandir", _UnreadableKindScan),
            "git ls-files failing": mock.patch.object(self.cleanup, "run_binary_command", self._fail_ls_files),
        }

        self.world.write(self.worktree, "build/out.txt", "rebuilt\n")
        with contextlib.redirect_stderr(io.StringIO()):
            for name, failure in failures.items():
                with self.subTest(name), failure, mock.patch.object(self.cleanup, "remove") as remove:
                    exit_code = self.cleanup.main([str(self.worktree), ABANDONED_OPTION])

                    self.assertEqual(exit_code, EXIT_COMMAND_FAILED)
                    remove.assert_not_called()

    def _fail_ls_files(self, arguments: Sequence[str], cwd: Path | None = None) -> subprocess.CompletedProcess[bytes]:
        if LS_FILES in arguments:
            return subprocess.CompletedProcess(list(arguments), FAILED_GIT, b"", b"fatal: test failure")
        else:
            return self._run_binary_command(arguments, cwd)

    def _fail_matched_listing(
        self,
        arguments: Sequence[str],
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        if MATCHED_LISTING in arguments:
            return subprocess.CompletedProcess(list(arguments), FAILED_GIT, b"", b"fatal: test failure")
        else:
            return self._run_binary_command(arguments, cwd)

    def _find_problem(self, words: str, patterns: Sequence[str] = MATCHING_PATTERNS) -> str:
        problems = self.cleanup.list_file_problems(self.worktree, self.world.original, patterns)

        return next((problem for problem in problems if problem.startswith(words)), "")

    def _remove_top_folder(self, name: str) -> None:
        top = self.worktree / Path(name).parts[0]

        if top.is_dir():
            shutil.rmtree(top)
        else:
            top.unlink()


class _KeptFileTest(unittest.TestCase):
    """A task worktree whose ignored files the tests vouch for or leave unproven."""

    EXCLUDES = DEFAULT_EXCLUDES

    def setUp(self) -> None:
        self.cleanup_world = CleanupWorld(PULL_REQUEST_POLICY, self.EXCLUDES)
        self.world = self.cleanup_world.world
        self.addCleanup(self.world.close)
        self.worktree, _ = self.cleanup_world.make_task(0, "task-a")

    def _assert_kept(self, words: str) -> None:
        result = self.cleanup_world.cleanup(self.worktree, ABANDONED_OPTION)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn(words, result.stderr)
        self.assertTrue(self.worktree.exists())


class IncludedCopyTest(_KeptFileTest):
    """Claude Code and Orca copy the ignored files .worktreeinclude names from the original checkout into each worktree."""

    EXCLUDES = INCLUDED_EXCLUDES

    def setUp(self) -> None:
        super().setUp()
        self.world.write(self.world.original, WORKTREE_INCLUDE, f"{INCLUDED_FILE}\n")

    def test_a_copy_equal_to_the_original_file_does_not_block(self) -> None:
        self.world.write(self.world.original, INCLUDED_FILE, SETTINGS)
        self.world.write(self.worktree, INCLUDED_FILE, SETTINGS)
        result = self.cleanup_world.cleanup(self.worktree, ABANDONED_OPTION)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(self.worktree.exists())
        self.assertEqual((self.world.original / INCLUDED_FILE).read_text(encoding="utf-8"), SETTINGS)

    def test_a_copy_changed_in_the_worktree_keeps_it(self) -> None:
        self.world.write(self.world.original, INCLUDED_FILE, SETTINGS)
        self.world.write(self.worktree, INCLUDED_FILE, SETTINGS.replace("[]", '["Bash(ls)"]'))
        self._assert_kept(INCLUDED_FILE)

    def test_an_included_file_the_original_lacks_keeps_the_worktree(self) -> None:
        self.world.write(self.worktree, INCLUDED_FILE, SETTINGS)
        self._assert_kept(INCLUDED_FILE)

    def test_an_equal_file_the_include_list_does_not_name_keeps_the_worktree(self) -> None:
        self.world.write(self.world.original, WORKTREE_INCLUDE, "other.json\n")
        self.world.write(self.world.original, INCLUDED_FILE, SETTINGS)
        self.world.write(self.worktree, INCLUDED_FILE, SETTINGS)
        self._assert_kept(INCLUDED_FILE)

    def test_an_included_file_git_does_not_ignore_keeps_the_worktree(self) -> None:
        self.world.write(self.world.original, WORKTREE_INCLUDE, "draft.txt\n")
        self.world.write(self.world.original, "draft.txt", SETTINGS)
        self.world.write(self.worktree, "draft.txt", SETTINGS)
        self._assert_kept("untracked")

    def test_an_original_reached_through_a_link_into_the_worktree_keeps_it(self) -> None:
        name = f"{LINKED_FOLDER}/settings.json"

        self.world.write(self.world.original, WORKTREE_INCLUDE, f"{name}\n")
        self.world.write(self.worktree, name, SETTINGS)
        (self.world.original / LINKED_FOLDER).symlink_to(self.worktree / LINKED_FOLDER, target_is_directory=True)
        self._assert_kept(name)

    def test_an_original_inside_the_worktree_vouches_for_nothing(self) -> None:
        nested = self.worktree.relative_to(self.world.original)

        self.assertIn(str(nested / NESTED_NAME), self._find_kept_copy(nested))

    def test_an_original_inside_the_worktree_in_other_letter_case_vouches_for_nothing(self) -> None:
        nested = Path(str(self.worktree.relative_to(self.world.original)).upper())

        if (self.world.original / nested).is_dir():
            self.assertIn(str(nested / NESTED_NAME), self._find_kept_copy(nested))
        else:
            self.skipTest("this file system tells letter case apart")

    def test_files_are_compared_after_the_slower_checks_just_before_the_removal(self) -> None:
        cleanup = load_script("worktree-cleanup")
        calls = mock.Mock()

        with contextlib.ExitStack() as stack:
            for name in CHECK_ORDER:
                getattr(calls, name).return_value = cleanup.NO_INTEGRATION if name == "read_integration" else []
                stack.enter_context(mock.patch.object(cleanup, name, getattr(calls, name)))
            exit_code = cleanup.main([str(self.worktree)])
        self.assertEqual(exit_code, EXIT_DONE)
        self.assertEqual([call[0] for call in calls.mock_calls], list(CHECK_ORDER))

    def _find_kept_copy(self, nested: Path) -> str:
        cleanup = load_script("worktree-cleanup")

        self.world.write(self.world.original, WORKTREE_INCLUDE, f"{NESTED_NAME}\n")
        self.world.write(self.worktree, NESTED_NAME, SETTINGS)
        self.world.write(self.worktree, str(nested / NESTED_NAME), SETTINGS)
        problems = cleanup.list_file_problems(self.worktree, self.world.original, ())

        return next((problem for problem in problems if problem.startswith(cleanup.KEPT_PROBLEM)), "")


class GeneratedFileTest(_KeptFileTest):
    """A program that makes a file it cannot make again byte for byte, such as an app's .env with fresh passwords,
    lists its hash as disposable in the worktree's Git folder."""

    EXCLUDES = GENERATED_EXCLUDES

    def test_a_recorded_file_still_unchanged_does_not_block(self) -> None:
        self._make_recorded(GENERATED_FILE, GENERATED_TEXT)
        result = self.cleanup_world.cleanup(self.worktree, ABANDONED_OPTION)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(self.worktree.exists())

    def test_a_file_made_again_matches_any_hash_recorded_for_its_path(self) -> None:
        self._record(GENERATED_FILE, "DATABASE_PORT=5434\n")
        self._make_recorded(GENERATED_FILE, GENERATED_TEXT)
        self._record(GENERATED_FILE, "DATABASE_PORT=5435\n")
        result = self.cleanup_world.cleanup(self.worktree, ABANDONED_OPTION)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)

    def test_a_recorded_file_edited_since_keeps_the_worktree(self) -> None:
        self._make_recorded(GENERATED_FILE, GENERATED_TEXT)
        self.world.write(self.worktree, GENERATED_FILE, GENERATED_TEXT.replace("KEY=", "KEY=pasted"))
        self._assert_kept(GENERATED_FILE)

    def test_an_unrecorded_file_keeps_the_worktree(self) -> None:
        self.world.write(self.worktree, GENERATED_FILE, GENERATED_TEXT)
        self._assert_kept(GENERATED_FILE)

    def test_a_record_for_another_path_keeps_the_worktree(self) -> None:
        self.world.write(self.worktree, GENERATED_FILE, GENERATED_TEXT)
        self._record("other/.env", GENERATED_TEXT)
        self._assert_kept(GENERATED_FILE)

    def test_a_record_in_the_original_checkouts_git_folder_vouches_for_nothing(self) -> None:
        self.world.write(self.worktree, GENERATED_FILE, GENERATED_TEXT)
        _append_record_line(self.world.original / ".git" / GENERATED_RECORD, GENERATED_FILE, GENERATED_TEXT)
        self._assert_kept(GENERATED_FILE)

    def test_a_recorded_file_reached_through_a_link_keeps_the_worktree(self) -> None:
        target = self.world.root / "outside.env"

        self.world.write(self.world.root, target.name, GENERATED_TEXT)
        (self.worktree / LINKED_GENERATED_FILE).symlink_to(target)
        self._record(LINKED_GENERATED_FILE, GENERATED_TEXT)
        self._assert_kept(LINKED_GENERATED_FILE)

    def test_a_recorded_file_that_cannot_be_read_keeps_the_worktree(self) -> None:
        self._make_recorded(GENERATED_FILE, GENERATED_TEXT)
        (self.worktree / GENERATED_FILE).chmod(0)
        self.addCleanup((self.worktree / GENERATED_FILE).chmod, 0o600)
        self._assert_kept(GENERATED_FILE)

    def test_a_recorded_file_git_does_not_ignore_keeps_the_worktree(self) -> None:
        self._make_recorded("draft.txt", GENERATED_TEXT)
        self._assert_kept("untracked")

    def test_record_lines_in_another_shape_vouch_for_nothing(self) -> None:
        cleanup = load_script("worktree-cleanup")
        digest = _hash_text(GENERATED_TEXT)
        lines = (
            f"{digest}  {GENERATED_FILE}\r",
            f"{digest.upper()}  {GENERATED_FILE}",
            f"{digest} {GENERATED_FILE}",
            f"\\{digest}  {GENERATED_FILE}",
        )

        self.world.write(self.worktree, GENERATED_FILE, GENERATED_TEXT)
        for line in lines:
            with self.subTest(line):
                self._record_path().write_text(f"{line}\n", encoding="utf-8")
                problems = cleanup.list_file_problems(self.worktree, self.world.original, ())

                self.assertTrue(any(GENERATED_FILE in problem for problem in problems))

    def test_a_record_that_is_not_an_ordinary_file_with_one_name_stops_the_cleanup(self) -> None:
        shared = self.world.original / ".git" / GENERATED_RECORD
        records = {
            "a folder": Path.mkdir,
            "a pipe": os.mkfifo,
            "a link to another record": lambda path: path.symlink_to(shared),
            "a second name of another record": lambda path: os.link(shared, path),
        }

        self._make_recorded(GENERATED_FILE, GENERATED_TEXT)
        _append_record_line(shared, GENERATED_FILE, GENERATED_TEXT)
        for name, make in records.items():
            with self.subTest(name):
                self._remove_record()
                make(self._record_path())
                result = self.cleanup_world.cleanup(self.worktree, ABANDONED_OPTION)

                self.assertEqual(result.returncode, EXIT_COMMAND_FAILED, result.stderr)
                self.assertTrue(self.worktree.exists())

    def test_git_location_variables_stop_the_cleanup_before_any_judgement(self) -> None:
        cleanup = load_script("worktree-cleanup")

        self._make_recorded(GENERATED_FILE, GENERATED_TEXT)
        for name in cleanup.REPOSITORY_VARIABLES:
            variables = {name: str(self.world.original / ".git")}

            with self.subTest(name), mock.patch.dict(os.environ, variables), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cleanup.main([str(self.worktree), ABANDONED_OPTION]), EXIT_NOT_READY)
                self.assertTrue(self.worktree.exists())

    def _remove_record(self) -> None:
        record = self._record_path()

        if record.is_dir() and not record.is_symlink():
            record.rmdir()
        elif record.exists() or record.is_symlink():
            record.unlink()

    def _make_recorded(self, name: str, text: str) -> None:
        self.world.write(self.worktree, name, text)
        self._record(name, text)

    def _record(self, name: str, text: str) -> None:
        _append_record_line(self._record_path(), name, text)

    def _record_path(self) -> Path:
        return Path(self.world.git(self.worktree, "rev-parse", "--absolute-git-dir")) / GENERATED_RECORD


def _append_record_line(record: Path, name: str, text: str) -> None:
    with record.open("a", encoding="utf-8") as opened:
        opened.write(f"{_hash_text(text)}  {name}\n")


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class PlanCopyTest(_KeptFileTest):
    """A session working in a worktree may write its plan to the worktree's claude-plans folder, which Git ignores; the
    removal copies it to the same place in the original checkout first, so the plan outlives the worktree."""

    EXCLUDES = PLAN_EXCLUDES

    def test_a_plan_the_original_lacks_is_copied_there_before_the_removal(self) -> None:
        self.world.write(self.worktree, PLAN_FILE, PLAN_TEXT)
        os.utime(self.worktree / PLAN_FILE, (PLAN_TIME, PLAN_TIME))
        result = self.cleanup_world.cleanup(self.worktree, ABANDONED_OPTION)
        copy = self.world.original / PLAN_FILE

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(self.worktree.exists())
        self.assertEqual(copy.read_text(encoding="utf-8"), PLAN_TEXT)
        self.assertEqual(copy.stat().st_mtime, PLAN_TIME)
        self.assertIn(PLAN_FILE, result.stdout)

    def test_a_plan_in_a_new_subfolder_is_copied_with_its_folders(self) -> None:
        self.world.write(self.worktree, NESTED_PLAN_FILE, PLAN_TEXT)
        result = self.cleanup_world.cleanup(self.worktree, ABANDONED_OPTION)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertEqual((self.world.original / NESTED_PLAN_FILE).read_text(encoding="utf-8"), PLAN_TEXT)

    def test_the_check_names_the_plans_it_would_copy_and_changes_nothing(self) -> None:
        unchanged = self.world.add_worktree("task-b")

        self.world.write(unchanged, PLAN_FILE, PLAN_TEXT)
        result = self.cleanup_world.cleanup(unchanged, CHECK_OPTION)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertIn(PLAN_FILE, result.stdout)
        self.assertTrue(unchanged.exists())
        self.assertFalse((self.world.original / PLAN_FILE).exists())

    def test_a_plan_the_original_holds_equal_is_a_copy(self) -> None:
        self.world.write(self.world.original, PLAN_FILE, PLAN_TEXT)
        self.world.write(self.worktree, PLAN_FILE, PLAN_TEXT)
        result = self.cleanup_world.cleanup(self.worktree, ABANDONED_OPTION)

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(self.worktree.exists())
        self.assertNotIn(PLAN_FILE, result.stdout)

    def test_a_plan_the_original_holds_in_another_version_keeps_the_worktree(self) -> None:
        self.world.write(self.world.original, PLAN_FILE, PLAN_TEXT)
        self.world.write(self.worktree, PLAN_FILE, PLAN_TEXT + "v2\n")
        self._assert_kept(PLAN_CONFLICT_WORDS)
        self.assertEqual((self.world.original / PLAN_FILE).read_text(encoding="utf-8"), PLAN_TEXT)

    def test_a_place_the_original_does_not_ignore_keeps_the_worktree(self) -> None:
        self.world.write(self.world.original, ".gitignore", f"!{PLANS_FOLDER}/\n")
        self.world.write(self.worktree, PLAN_FILE, PLAN_TEXT)
        self._assert_kept(PLAN_CONFLICT_WORDS)
        self.assertFalse((self.world.original / PLAN_FILE).exists())

    def test_a_link_on_the_way_in_the_original_keeps_the_worktree(self) -> None:
        elsewhere = self.world.root / "elsewhere"

        elsewhere.mkdir()
        (self.world.original / PLANS_FOLDER).symlink_to(elsewhere, target_is_directory=True)
        self.world.write(self.worktree, PLAN_FILE, PLAN_TEXT)
        self._assert_kept(PLAN_CONFLICT_WORDS)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_a_plan_that_is_a_link_keeps_the_worktree(self) -> None:
        self.world.write(self.worktree, "outside.md", PLAN_TEXT)
        (self.worktree / PLANS_FOLDER).mkdir()
        (self.worktree / PLAN_FILE).symlink_to(self.worktree / "outside.md")
        self._assert_kept(PLAN_CONFLICT_WORDS)
        self.assertFalse((self.world.original / PLAN_FILE).exists())

    def test_a_plans_folder_below_the_top_is_no_plan_folder(self) -> None:
        self.world.write(self.worktree, f"app/{PLAN_FILE}", PLAN_TEXT)
        self._assert_kept(KEPT_WORDS)
        self.assertFalse((self.world.original / "app").exists())

    def test_a_place_filled_after_the_check_stops_the_copy_unless_equal(self) -> None:
        cleanup = load_script("worktree-cleanup")
        path = os.fsencode(PLAN_FILE)

        self.world.write(self.worktree, PLAN_FILE, PLAN_TEXT)
        self.world.write(self.world.original, PLAN_FILE, PLAN_TEXT)
        self.assertFalse(cleanup._copy_plan(self.worktree, self.world.original, path))
        self.world.write(self.world.original, PLAN_FILE, PLAN_TEXT + "other\n")
        with self.assertRaises(cleanup.NotReadyError):
            cleanup._copy_plan(self.worktree, self.world.original, path)
        self.assertEqual((self.world.original / PLAN_FILE).read_text(encoding="utf-8"), PLAN_TEXT + "other\n")

    def test_a_link_put_on_the_way_after_the_check_stops_the_copy(self) -> None:
        cleanup = load_script("worktree-cleanup")
        elsewhere = self.world.root / "elsewhere"

        elsewhere.mkdir()
        self.world.write(self.worktree, NESTED_PLAN_FILE, PLAN_TEXT)
        (self.world.original / PLANS_FOLDER).symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaises(cleanup.NotReadyError):
            cleanup._copy_plan(self.worktree, self.world.original, os.fsencode(NESTED_PLAN_FILE))
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_an_interrupted_copy_leaves_no_partial_file(self) -> None:
        cleanup = load_script("worktree-cleanup")
        interrupt = mock.patch.object(cleanup.shutil, "copyfileobj", side_effect=KeyboardInterrupt)

        self.world.write(self.worktree, PLAN_FILE, PLAN_TEXT)
        (self.world.original / PLANS_FOLDER).mkdir()
        with interrupt, self.assertRaises(KeyboardInterrupt):
            cleanup._copy_plan(self.worktree, self.world.original, os.fsencode(PLAN_FILE))
        self.assertFalse((self.world.original / PLAN_FILE).exists())

    def test_an_unreadable_plan_keeps_the_worktree(self) -> None:
        self.world.write(self.worktree, PLAN_FILE, PLAN_TEXT)
        (self.worktree / PLAN_FILE).chmod(0)
        self.addCleanup((self.worktree / PLAN_FILE).chmod, PLAN_FILE_MODE)
        self._assert_kept(PLAN_CONFLICT_WORDS)

    def test_an_original_plans_folder_that_cannot_be_searched_keeps_the_worktree(self) -> None:
        folder = self.world.original / PLANS_FOLDER

        self.world.write(self.world.original, PLAN_FILE, PLAN_TEXT + "other\n")
        self.world.write(self.worktree, PLAN_FILE, PLAN_TEXT)
        folder.chmod(0)
        self.addCleanup(folder.chmod, PLAN_FOLDER_MODE)
        self._assert_kept(PLAN_CONFLICT_WORDS)

    def test_a_plan_the_original_tracks_keeps_the_worktree(self) -> None:
        self.world.write(self.world.original, PLAN_FILE, PLAN_TEXT)
        self.world.git(self.world.original, "add", "--force", PLAN_FILE)
        (self.world.original / PLAN_FILE).unlink()
        self.world.write(self.worktree, PLAN_FILE, PLAN_TEXT)
        self._assert_kept(PLAN_CONFLICT_WORDS)


class CleanupPatternTest(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = load_script("workflow_policy")

    def test_patterns_the_gitignore_grammar_reads_otherwise_are_refused(self) -> None:
        for pattern in REFUSED_PATTERNS:
            with self.subTest(pattern), self.assertRaises(self.policy.PolicyError):
                self.policy.check_cleanup_patterns([pattern], "the test policy")

    def test_escaped_and_located_patterns_are_accepted(self) -> None:
        self.policy.check_cleanup_patterns(ACCEPTED_PATTERNS, "the test policy")

    def test_other_tools_still_read_a_policy_with_a_refused_pattern(self) -> None:
        text = json.dumps({**PULL_REQUEST_POLICY, "cleanupIgnored": ["!app/build/keep/"]})
        parsed = self.policy.parse_policy(text, "the test policy")

        self.assertEqual(parsed.cleanup_ignored, ("!app/build/keep/",))

    def test_a_rename_in_either_column_is_one_entry(self) -> None:
        cleanup = load_script("worktree-cleanup")
        entries = cleanup.parse_status_entries(b" R new\0old\0R  moved\0source\0C  copy\0origin\nal\0?? other\0")

        self.assertEqual(entries, [(b" R", b"new"), (b"R ", b"moved"), (b"C ", b"copy"), (b"??", b"other")])


class CleanupUnknownAnswerTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = os.getcwd()
        self.cleanup_world = CleanupWorld(PULL_REQUEST_POLICY)
        self.world = self.cleanup_world.world

        self.addCleanup(self.world.close)
        self.worktree, _ = self.cleanup_world.make_task(1, "task-a")
        try:
            merged = merge_on_test_time(self, self.world, self.worktree, SleepClock())
        finally:
            os.chdir(folder)
        self.assertEqual(merged.returncode, 0, merged.stderr)

    def test_a_query_without_answer_before_removal_removes_nothing(self) -> None:
        for stuck in (BASE_READ, PULL_REQUEST_LIST):
            with self.subTest(stuck=stuck):
                returncode, output = self._run_cleanup_with_stuck(stuck)

                self.assertEqual(returncode, EXIT_COMMAND_FAILED, output)
                self.assertIn("got no answer within", output)
                self.assertTrue(self.worktree.exists())
                self.assertTrue(self.cleanup_world.has_branch("task-a"))

    def test_a_branch_check_without_answer_after_removal_keeps_the_github_branch(self) -> None:
        returncode, output = self._run_cleanup_with_stuck(TASK_BRANCH_READ)

        self.assertEqual(returncode, 0, output)
        self.assertFalse(self.worktree.exists())
        self.assertTrue(self.cleanup_world.has_remote_branch("task-a"))
        self.assertIn("could not be checked", output)
        self.assertNotIn("--force-with-lease", output)

    def test_the_same_cleanup_without_a_stuck_query_removes_the_worktree(self) -> None:
        returncode, output = self._run_cleanup_with_stuck(NO_STUCK_COMMAND)

        self.assertEqual(returncode, 0, output)
        self.assertFalse(self.worktree.exists())
        self.assertIn("--force-with-lease", output)

    def _run_cleanup_with_stuck(self, stuck: tuple[str, str]) -> tuple[int, str]:
        program, word = stuck
        cleanup = load_script("worktree-cleanup")
        commands = sys.modules[cleanup.run_command.__module__]
        real = commands.run_within
        stdout = io.StringIO()
        stderr = io.StringIO()

        def run_or_stop(arguments: Sequence[str], seconds: float | None, **options: Any) -> Any:
            if arguments[0] == program and any(argument.endswith(word) for argument in arguments):
                raise subprocess.TimeoutExpired(list(arguments), seconds or 0)
            else:
                return real(arguments, seconds, **options)

        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.world.root)
        with (
            mock.patch.dict(os.environ, self.world.environment, clear=True),
            mock.patch.object(commands, "run_within", run_or_stop),
            self.world.answer_gh_in_process(),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            returncode = cleanup.main([str(self.worktree)])
        return returncode, stdout.getvalue() + stderr.getvalue()


if __name__ == "__main__":
    unittest.main()
