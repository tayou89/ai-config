#!/usr/bin/env python3
"""Tests for scripts/branch_sweep.py against a local remote and the gh stand-in in github_double.py."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import BASE, RECORDS_FOLDER, WorkflowWorld, load_script

folder_owner = load_script("folder_owner")
integration_commands = load_script("integration_commands")
branch_sweep = load_script("branch_sweep")

POLICY = {"mode": "pull-request", "base": BASE, "requiredChecks": ["checks"]}
EXIT_DONE = 0
EXIT_USAGE = 2
EXIT_COMMAND_FAILED = 4
TWO_HOURS = 7200.0
RESTORE_FOLDER = Path(".git") / "branch-sweep"
SEEN_FILE = "seen.json"
SEARCH_LIMIT = 1000
EMPTY_COMMIT = "0" * 40
UPDATE_BRANCH_CALL = ["api", "repos/{owner}/{repo}/pulls/2/update-branch", "--method", "PUT"]
ENCODING = "utf-8"
MALFORMED_LISTINGS = (None, {}, [{}], {"message": "Not Found"}, [{"headRefName": 2, "baseRefName": BASE}])
MERGED_RECORD = {
    "number": 1,
    "state": "MERGED",
    "baseRefName": BASE,
    "headRefName": "task-a",
    "headRefOid": "a" * 40,
    "isCrossRepository": False,
}


def open_task(world: WorkflowWorld, number: int, branch: str, commits: int = 1) -> tuple[Path, str]:
    worktree = world.add_worktree(branch)
    names = [f"{branch}-{index}.txt" for index in range(commits)]
    heads = [world.commit_file(worktree, name, f"{name}\n", f"Feat: add {name}") for name in names]

    world.open_pull_request(number, branch, worktree)
    return worktree, heads[-1]


def merge_on_github(world: WorkflowWorld, number: int, head: str) -> None:
    run_gh(world, ["pr", "merge", str(number), "--squash", "--match-head-commit", head])


def make_merged_branch(world: WorkflowWorld, number: int, branch: str) -> str:
    """A branch merged through its pull request whose worktree is gone, as a finished task leaves it."""
    worktree, head = open_task(world, number, branch)

    merge_on_github(world, number, head)
    world.git(world.original, "worktree", "remove", str(worktree))
    return head


def make_branch_moved_ago(world: WorkflowWorld, name: str, seconds: float) -> None:
    """A branch with no commits of its own whose reflog says it last moved `seconds` ago."""
    moved = int(time.time() - seconds)
    environment = {**world.environment, "GIT_COMMITTER_DATE": f"{moved} +0000"}

    subprocess.run(
        ["git", "-C", str(world.original), "branch", name, f"origin/{BASE}"],
        env=environment,
        capture_output=True,
        check=True,
    )


def mark_seen_ago(world: WorkflowWorld, seconds: float, *names: str) -> None:
    """Record that an earlier sweep saw these branches at their tips `seconds` ago."""
    path = world.original / RESTORE_FOLDER / SEEN_FILE
    seen = time.time() - seconds
    rows = {name: [world.git(world.original, "rev-parse", name), seen] for name in names}

    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"format": 1, "branches": rows}), encoding=ENCODING)


def run_gh(world: WorkflowWorld, arguments: list[str]) -> str:
    result = subprocess.run(
        ["gh", *arguments],
        cwd=world.original,
        env=world.environment,
        capture_output=True,
        text=True,
        encoding=ENCODING,
        check=True,
    )

    return result.stdout.strip()


def make_remote_verdict(name: str, tip: str, number: int) -> Any:
    """The sweep's verdict to delete a merged branch on GitHub; the script is loaded at run time, so its type is not
    known statically."""
    return branch_sweep._BranchVerdict(
        side=branch_sweep.RestoreSide.REMOTE,
        name=name,
        tip=tip,
        kind=branch_sweep._BranchKind.MERGED,
        reason="merged",
        pull_number=number,
    )


def write_app_record(world: WorkflowWorld, session: str, **fields: Any) -> None:
    folder = world.home / RECORDS_FOLDER

    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{session}.json").write_text(json.dumps({"sessionId": session, **fields}), encoding=ENCODING)


class SweepTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = WorkflowWorld(POLICY)
        self.addCleanup(self.world.close)

    def sweep(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return self.world.run_script("branch_sweep", list(arguments), self.world.original)

    def sweep_and_apply(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        """A preview saved and then applied, as the sweep runs by hand."""
        preview_file = self.world.root / "preview.json"
        preview = self.sweep("--save-preview", str(preview_file), *arguments)
        applying = ["--apply", "--from-preview", str(preview_file), *arguments]

        return self.sweep(*applying) if preview.returncode == EXIT_DONE else preview

    def has_branch(self, name: str) -> bool:
        return bool(self.world.git(self.world.original, "branch", "--list", name))

    def has_remote_branch(self, name: str) -> bool:
        return bool(self.world.git(self.world.remote, "branch", "--list", name))

    def read_restore_list(self) -> str:
        paths = sorted((self.world.original / RESTORE_FOLDER).glob("*.txt"))

        return "".join(path.read_text(encoding=ENCODING) for path in paths)

    def find_line(self, output: str, name: str) -> str:
        return next(line for line in output.splitlines() if f" {name} " in line)

    def test_merged_and_updated_branches_are_deleted_and_listed_for_restoring(self) -> None:
        merged_head = make_merged_branch(self.world, 1, "task-a")
        worktree, head = open_task(self.world, 2, "task-b")
        self.world.push_base_commit("other.txt", "other\n")
        run_gh(self.world, [*UPDATE_BRANCH_CALL, "-f", f"expected_head_sha={head}"])
        merge_on_github(self.world, 2, self.world.git(self.world.remote, "rev-parse", "refs/heads/task-b"))
        self.world.git(self.world.original, "worktree", "remove", str(worktree))
        result = self.sweep_and_apply()
        restore = self.read_restore_list()

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(self.has_branch("task-a"))
        self.assertFalse(self.has_branch("task-b"))
        self.assertIn(f"local task-a {merged_head} merged #1: git fetch origin refs/pull/1/head", restore)
        self.assertIn(f"git branch task-b {head}", restore)
        self.assertTrue(self.has_remote_branch("task-a"))

    def test_empty_branches_go_after_an_hour_without_counting_as_merged(self) -> None:
        make_branch_moved_ago(self.world, "idle", TWO_HOURS)
        make_branch_moved_ago(self.world, "fresh", 0)
        self.world.git(self.world.original, "-c", "core.logAllRefUpdates=false", "branch", "unlogged", f"origin/{BASE}")
        loose = self.world.original / ".git" / "refs" / "heads" / "unlogged"
        os.utime(loose, (time.time() - TWO_HOURS, time.time() - TWO_HOURS))
        make_branch_moved_ago(self.world, "unseen", TWO_HOURS)
        mark_seen_ago(self.world, TWO_HOURS, "idle", "fresh", "unlogged")
        preview = self.sweep()
        result = self.sweep_and_apply()

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertIn("has sat at this tip for an hour", self.find_line(preview.stdout, "idle"))
        self.assertIn("keep", self.find_line(preview.stdout, "fresh"))
        self.assertIn("less than an hour", self.find_line(preview.stdout, "unseen"))
        self.assertTrue(self.has_branch("unseen"))
        self.assertFalse(self.has_branch("idle"))
        self.assertFalse(self.has_branch("unlogged"))
        self.assertTrue(self.has_branch("fresh"))
        self.assertIn(" empty -: git branch idle ", self.read_restore_list())

    def test_branches_a_session_may_use_are_kept(self) -> None:
        in_use, in_use_head = open_task(self.world, 1, "in-use")
        bisecting, bisecting_head = open_task(self.world, 2, "bisecting", commits=2)
        unmerged, _ = open_task(self.world, 4, "unmerged")
        state = self.world.load_state()
        state["pulls"]["4"]["state"] = "CLOSED"
        self.world.save_state(state)
        merge_on_github(self.world, 1, in_use_head)
        merge_on_github(self.world, 2, bisecting_head)
        self.world.git(bisecting, "bisect", "start", bisecting_head, f"origin/{BASE}")
        self.world.git(self.world.original, "worktree", "remove", str(unmerged))
        for name in ("waiting", "app-branch", "app-written", "app-archived"):
            make_branch_moved_ago(self.world, name, TWO_HOURS)
        self.world.open_pull_request(3, "waiting", self.world.original)
        write_app_record(self.world, "local_one", branch="app-branch", writtenBranches=[f"{in_use}\0app-written"])
        write_app_record(self.world, "local_two", branch="app-archived", isArchived=True)
        mark_seen_ago(self.world, TWO_HOURS, "app-archived")
        result = self.sweep_and_apply()

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        for name in ("in-use", "bisecting", "waiting", "app-branch", "app-written", "unmerged", BASE):
            with self.subTest(name):
                self.assertTrue(self.has_branch(name))
        self.assertIn("rebasing or bisecting", self.find_line(result.stdout, "bisecting"))
        self.assertIn("open pull request", self.find_line(result.stdout, "waiting"))
        self.assertIn("commits no merged pull request holds", self.find_line(result.stdout, "unmerged"))
        self.assertFalse(self.has_branch("app-archived"))
        self.assertIn(f"merged folder {in_use} (in-use)", result.stdout)

    def test_a_detached_folder_keeps_its_branch_while_its_owner_may_still_work(self) -> None:
        worktree, head = open_task(self.world, 1, "detached")
        merge_on_github(self.world, 1, head)
        self.world.git(worktree, "checkout", "--quiet", "--detach")
        linked = folder_owner.find_linked_worktree(worktree)
        identity = folder_owner.SessionIdentity("local_owner", None, None)
        folder_owner.claim_folder(linked, identity, "owner", folder_owner.ClaimMethod.FIRST_WRITE)
        write_app_record(self.world, "local_owner")
        kept = self.sweep_and_apply()
        write_app_record(self.world, "local_owner", isArchived=True)
        deleted = self.sweep_and_apply()

        self.assertEqual(kept.returncode, EXIT_DONE, kept.stderr)
        self.assertIn("owner may still work there", self.find_line(kept.stdout, "detached"))
        self.assertEqual(deleted.returncode, EXIT_DONE, deleted.stderr)
        self.assertFalse(self.has_branch("detached"))
        self.assertTrue(worktree.exists())

    def test_preview_deletes_nothing_and_a_saved_preview_limits_the_apply(self) -> None:
        head_a = make_merged_branch(self.world, 1, "task-a")
        make_merged_branch(self.world, 2, "task-b")
        preview_file = self.world.root / "preview.json"
        preview = self.sweep("--save-preview", str(preview_file))
        self.world.git(self.world.original, "branch", "--force", "task-b", head_a)
        make_merged_branch(self.world, 3, "task-c")
        result = self.sweep("--apply", "--from-preview", str(preview_file))

        self.assertEqual(preview.returncode, EXIT_DONE, preview.stderr)
        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(self.has_branch("task-a"))
        self.assertTrue(self.has_branch("task-b"))
        self.assertTrue(self.has_branch("task-c"))
        self.assertIn("not in the saved preview", self.find_line(result.stdout, "task-c"))

    def test_remote_sweep_deletes_only_merged_github_branches(self) -> None:
        make_merged_branch(self.world, 1, "task-a")
        make_branch_moved_ago(self.world, "idle", TWO_HOURS)
        self.world.git(self.world.original, "push", "-q", "origin", "idle")
        local_only = self.sweep_and_apply()
        result = self.sweep_and_apply("--remote")

        self.assertEqual(local_only.returncode, EXIT_DONE, local_only.stderr)
        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(self.has_remote_branch("task-a"))
        self.assertTrue(self.has_remote_branch("idle"))
        self.assertTrue(self.has_remote_branch(BASE))
        self.assertIn("Deleted 1 of 1 branches on origin.", result.stdout)

    def test_an_unreadable_app_record_stops_the_sweep_before_deleting(self) -> None:
        make_merged_branch(self.world, 1, "task-a")
        folder = self.world.home / RECORDS_FOLDER
        folder.mkdir(parents=True)
        (folder / "local_broken.json").write_text("{", encoding=ENCODING)
        result = self.sweep_and_apply()

        self.assertEqual(result.returncode, EXIT_COMMAND_FAILED)
        self.assertIn("could not read the app session record", result.stderr)
        self.assertTrue(self.has_branch("task-a"))

    def test_a_search_that_fills_githubs_limit_gives_way_to_a_full_listing(self) -> None:
        make_merged_branch(self.world, 1, "task-a")
        seed = self.world.remote_tip()
        merged = {"state": "MERGED", "base": BASE, "head": "old", "mergeCommit": seed, "mergedHead": seed}
        state = self.world.load_state()
        state["pulls"].update({str(number): merged for number in range(2, SEARCH_LIMIT + 2)})
        self.world.save_state(state)
        result = self.sweep_and_apply()

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertFalse(self.has_branch("task-a"))

    def test_a_branch_just_made_at_a_merged_head_waits_an_hour(self) -> None:
        make_merged_branch(self.world, 1, "task-a")
        self.world.git(self.world.original, "branch", "stack", "task-a")
        result = self.sweep_and_apply()

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertIn("under another branch's name", self.find_line(result.stdout, "stack"))
        self.assertTrue(self.has_branch("stack"))
        self.assertFalse(self.has_branch("task-a"))

    def test_apply_without_a_saved_preview_deletes_nothing(self) -> None:
        make_merged_branch(self.world, 1, "task-a")
        result = self.sweep("--apply")

        self.assertEqual(result.returncode, EXIT_USAGE)
        self.assertIn("--save-preview", result.stderr)
        self.assertTrue(self.has_branch("task-a"))

    def test_a_rebase_keeps_the_branch_it_returns_to_and_those_it_updates(self) -> None:
        make_merged_branch(self.world, 1, "task-r")
        make_merged_branch(self.world, 2, "task-s")
        rebase = self.world.original / ".git" / "rebase-merge"
        rebase.mkdir()
        (rebase / "head-name").write_text("refs/heads/task-r\n", encoding=ENCODING)
        (rebase / "update-refs").write_text(f"refs/heads/task-s\n{EMPTY_COMMIT}\n{EMPTY_COMMIT}\n", encoding=ENCODING)
        result = self.sweep_and_apply()

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertIn("is rebasing or bisecting it", self.find_line(result.stdout, "task-r"))
        self.assertIn("is rebasing or bisecting it", self.find_line(result.stdout, "task-s"))
        self.assertTrue(self.has_branch("task-r"))
        self.assertTrue(self.has_branch("task-s"))

    def test_a_branch_that_moves_while_it_is_deleted_is_put_back(self) -> None:
        head = make_merged_branch(self.world, 1, "task-a")

        with self.assertRaises(integration_commands.CommandError):
            integration_commands.delete_local_branch(self.world.original, "task-a", EMPTY_COMMIT)
        self.assertEqual(self.world.git(self.world.original, "rev-parse", "task-a"), head)

    def test_github_refusing_one_deletion_keeps_only_that_branch(self) -> None:
        make_merged_branch(self.world, 1, "task-a")
        make_merged_branch(self.world, 2, "task-b")
        hook = self.world.remote / "hooks" / "update"
        hook.write_text('#!/bin/sh\n[ "$1" != refs/heads/task-b ]\n', encoding=ENCODING)
        hook.chmod(0o755)
        result = self.sweep_and_apply("--remote")

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertIn("Kept on origin", result.stdout)
        self.assertFalse(self.has_remote_branch("task-a"))
        self.assertTrue(self.has_remote_branch("task-b"))

    def test_a_pull_request_merged_into_another_branch_does_not_count(self) -> None:
        worktree, head = open_task(self.world, 1, "side")
        state = self.world.load_state()
        state["pulls"]["1"].update({"state": "MERGED", "base": "other", "mergeCommit": head, "mergedHead": head})
        self.world.save_state(state)
        self.world.git(self.world.original, "worktree", "remove", str(worktree))
        result = self.sweep_and_apply()

        self.assertEqual(result.returncode, EXIT_DONE, result.stderr)
        self.assertTrue(self.has_branch("side"))

    def test_a_branch_pushed_after_the_sweep_read_it_stays_on_github(self) -> None:
        seen_tip = make_merged_branch(self.world, 1, "task-a")
        pushed_tip = self.world.remote_tip()
        output = io.StringIO()

        self.world.git(self.world.remote, "update-ref", "refs/heads/task-a", pushed_tip)
        with mock.patch.dict(os.environ, self.world.environment), contextlib.redirect_stdout(output):
            branch_sweep._delete_remote_branches(self.world.original, [make_remote_verdict("task-a", seen_tip, 1)])
        self.assertIn("Kept on origin: !", output.getvalue())
        self.assertIn("Deleted 0 of 1 branches on origin.", output.getvalue())
        self.assertEqual(self.world.git(self.world.remote, "rev-parse", "refs/heads/task-a"), pushed_tip)


class PullRecordTest(unittest.TestCase):
    """An odd answer from GitHub stops the sweep instead of reading as fewer pull requests, which would let it delete a
    branch an open pull request uses."""

    def test_refuses_pull_request_listings_of_any_other_shape(self) -> None:
        for answer in MALFORMED_LISTINGS:
            with self.subTest(answer=answer), mock.patch.object(branch_sweep, "read_json", return_value=answer):
                self.assertRaises(branch_sweep.CommandError, branch_sweep._list_open_pull_uses, Path.cwd())

    def test_reads_a_pull_request_merged_into_the_base(self) -> None:
        with mock.patch.object(branch_sweep, "read_json", return_value=MERGED_RECORD):
            self.assertEqual(branch_sweep._read_merged_pull(Path.cwd(), BASE, 1), MERGED_RECORD)

    def test_refuses_a_merged_pull_request_of_another_shape_state_or_base(self) -> None:
        answers = (
            None,
            {},
            {**MERGED_RECORD, "state": "OPEN"},
            {**MERGED_RECORD, "baseRefName": "other"},
            {**MERGED_RECORD, "isCrossRepository": None},
        )

        for answer in answers:
            with self.subTest(answer=answer), mock.patch.object(branch_sweep, "read_json", return_value=answer):
                self.assertRaises(branch_sweep.CommandError, branch_sweep._read_merged_pull, Path.cwd(), BASE, 1)


class MergedHeadTest(unittest.TestCase):
    """Edges of the step that deletes the merged head on GitHub that the stand-in GitHub cannot reach."""

    def test_the_merged_pull_request_comes_only_with_the_merge_tools_run(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            branch_sweep._parse_options(["--merged-pull", "1"])

    def test_an_unreadable_github_tip_deletes_nothing(self) -> None:
        stand_ins = {
            "_read_merged_pull": mock.Mock(return_value=MERGED_RECORD),
            "_is_guarded_base": mock.Mock(return_value=True),
            "_list_open_pull_uses": mock.Mock(return_value={}),
            "_read_github_tips": mock.Mock(side_effect=branch_sweep.CommandError("ls-remote failed")),
            "_delete_remote_branches": mock.Mock(),
        }

        with mock.patch.multiple(branch_sweep, **stand_ins):
            self.assertRaises(branch_sweep.CommandError, branch_sweep._delete_merged_head, Path.cwd(), BASE, 1)
        stand_ins["_delete_remote_branches"].assert_not_called()

    def test_a_failed_second_read_points_to_the_restore_list(self) -> None:
        output = io.StringIO()
        verdict = make_remote_verdict(MERGED_RECORD["headRefName"], MERGED_RECORD["headRefOid"], 1)
        failure = branch_sweep.CommandError("offline")

        with (
            mock.patch.object(branch_sweep, "_read_github_tips", side_effect=failure),
            contextlib.redirect_stdout(output),
        ):
            branch_sweep._report_remote_deletions(Path.cwd(), [verdict])
        self.assertIn("Could not read origin again", output.getvalue())
        self.assertIn("the restore list has them all", output.getvalue())


if __name__ == "__main__":
    unittest.main()
