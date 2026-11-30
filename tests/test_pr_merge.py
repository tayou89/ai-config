#!/usr/bin/env python3
"""Tests for scripts/pr-merge.py against a local remote and the gh stand-in in github_double.py."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import BASE, PASSED_CHECK, RECORDS_FOLDER, REPOSITORY_ROOT, WorkflowWorld, load_script

pr_merge = load_script("pr-merge")
integration_lock = load_script("integration_lock")

POLICY = {"mode": "pull-request", "base": BASE, "requiredChecks": ["checks"]}
EXIT_MERGED = 0
EXIT_NOT_READY = 2
EXIT_NO_POLICY = 3
EXIT_COMMAND_FAILED = 4
RUNNING_CHECK = {**PASSED_CHECK, "status": "IN_PROGRESS", "conclusion": None}
PENDING_STATUS = {"__typename": "StatusContext", "context": "checks", "state": "PENDING"}
FAST_WAIT = ["--wait", "--poll-seconds", "0.05"]
SHORT_WAIT = ["--wait-minutes", "0.05"]
MERGEABLE = "MERGEABLE"
CONFLICTING = "CONFLICTING"
UNKNOWN = "UNKNOWN"
MAX_CONFLICT_VIEWS = 4
UPDATE_BRANCH_CALL = ["api", "repos/{owner}/{repo}/pulls/1/update-branch", "--method", "PUT"]
UPDATE_BRANCH_SUFFIX = "/update-branch"
CHECKS_WORKFLOW = ".github/workflows/checks.yml"
REAL_WORKFLOW = (REPOSITORY_ROOT / CHECKS_WORKFLOW).read_text(encoding="utf-8")
RUN_ID = 46450132062
JOB_ID = 141958063627
NEW_JOB_ID = 141958999999
RERUN_CALL_PATH = f"repos/{{owner}}/{{repo}}/actions/jobs/{JOB_ID}/rerun"
UNACQUIRED_ANNOTATION = {
    "annotation_level": "failure",
    "message": "The job was not acquired by Runner of type hosted even after multiple attempts",
}
UNACQUIRED_JOB = {
    "id": JOB_ID,
    "run_id": RUN_ID,
    "run_attempt": 1,
    "runner_id": 0,
    "steps": [],
    "check_run_url": f"https://api.github.com/repos/owner/repo/check-runs/{JOB_ID}",
}
CANCELLED_CHECK_RUN = {
    "id": JOB_ID,
    "name": "checks",
    "status": "completed",
    "conclusion": "cancelled",
    "app": {"slug": "github-actions"},
}


def job_url(run: int, job: int) -> str:
    return f"https://github.com/owner/repo/actions/runs/{run}/job/{job}"


def make_check(**values: Any) -> dict[str, Any]:
    return {**PASSED_CHECK, **values}


CANCELLED_CHECK = make_check(conclusion="CANCELLED", detailsUrl=job_url(RUN_ID, JOB_ID))
RERUN_RUNNING = make_check(status="IN_PROGRESS", conclusion=None, detailsUrl=job_url(RUN_ID, NEW_JOB_ID))
RERUN_PASSED = make_check(detailsUrl=job_url(RUN_ID, NEW_JOB_ID))


def make_pull_request(checks: list[dict[str, Any]], state: str, mergeable: str = MERGEABLE) -> Any:
    """A pr-merge.PullRequest; the script is loaded at run time, so its type is not known statically."""
    return pr_merge.PullRequest(1, "url", state, False, mergeable, BASE, "task-a", "head", tuple(checks), None)


def open_task(world: WorkflowWorld, number: int, branch: str, name: str) -> tuple[Path, str]:
    worktree = world.add_worktree(branch)
    head = world.commit_file(worktree, name, f"{name}\n", f"Feat: add {name}")

    world.open_pull_request(number, branch, worktree)
    return worktree, head


class CheckEvaluationTest(unittest.TestCase):
    def test_passing_check_has_no_problem(self) -> None:
        self.assertEqual(pr_merge.list_check_problems([PASSED_CHECK], ["checks"]), [])

    def test_check_that_never_ran_is_not_a_pass(self) -> None:
        problems = pr_merge.list_check_problems([], ["checks"])

        self.assertEqual(len(problems), 1)
        self.assertIn("has not run", problems[0])

    def test_cancelled_skipped_neutral_failed_and_pending_checks_are_not_passes(self) -> None:
        cases = {
            "cancelled": make_check(conclusion="CANCELLED"),
            "skipped": make_check(conclusion="SKIPPED"),
            "neutral": make_check(conclusion="NEUTRAL"),
            "failure": make_check(conclusion="FAILURE"),
            "in_progress": make_check(status="IN_PROGRESS", conclusion=None),
        }

        for word, entry in cases.items():
            with self.subTest(word):
                problems = pr_merge.list_check_problems([entry], ["checks"])

                self.assertEqual(len(problems), 1)
                self.assertIn(word, problems[0])

    def test_status_context_counts_by_state(self) -> None:
        passed = {"__typename": "StatusContext", "context": "checks", "state": "SUCCESS"}
        pending = {"__typename": "StatusContext", "context": "checks", "state": "PENDING"}

        self.assertEqual(pr_merge.list_check_problems([passed], ["checks"]), [])
        self.assertIn("pending", pr_merge.list_check_problems([pending], ["checks"])[0])

    def test_other_checks_do_not_stand_in_for_a_required_one(self) -> None:
        other = make_check(name="lint")

        self.assertIn("has not run", pr_merge.list_check_problems([other], ["checks"])[0])

    def test_waits_only_while_a_required_check_has_not_started_or_finished(self) -> None:
        cases: dict[str, tuple[list[dict[str, Any]], str, str, bool]] = {
            "not started": ([], "OPEN", MERGEABLE, True),
            "running": ([RUNNING_CHECK], "OPEN", MERGEABLE, True),
            "status pending": ([PENDING_STATUS], "OPEN", MERGEABLE, True),
            "passed": ([PASSED_CHECK], "OPEN", MERGEABLE, False),
            "failed": ([make_check(conclusion="FAILURE")], "OPEN", MERGEABLE, False),
            "only another check": ([make_check(name="lint")], "OPEN", MERGEABLE, True),
            "merged": ([RUNNING_CHECK], "MERGED", MERGEABLE, False),
            "not started, conflict check unfinished": ([], "OPEN", UNKNOWN, True),
            "not started, conflicting": ([], "OPEN", CONFLICTING, False),
            "running, conflicting": ([RUNNING_CHECK], "OPEN", CONFLICTING, False),
        }

        for word, (checks, state, mergeable, waits) in cases.items():
            with self.subTest(word):
                pull_request = make_pull_request(checks, state, mergeable)

                self.assertEqual(pr_merge.is_waiting_for_checks(pull_request, ["checks"]), waits)


class MergeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = WorkflowWorld(POLICY)
        self.addCleanup(self.world.close)

    def make_task(self, number: int, branch: str, name: str) -> tuple[Path, str]:
        return open_task(self.world, number, branch, name)

    def merge(self, worktree: Any, *arguments: str) -> Any:
        return self.world.run_script("pr-merge", list(arguments), worktree)

    def test_merges_a_ready_pull_request_with_its_exact_head_and_updates_the_original(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        result = self.merge(worktree)
        merge_calls = [call for call in self.world.list_gh_calls() if call[:2] == ["pr", "merge"]]

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertEqual(merge_calls, [["pr", "merge", "1", "--squash", "--match-head-commit", head]])
        self.assertEqual(self.world.git(self.world.original, "rev-parse", "HEAD"), self.world.remote_tip())
        self.assertTrue((self.world.original / "a.txt").exists())

    def test_refuses_a_head_behind_the_moved_base(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        self.world.push_base_commit("other.txt", "other\n")
        tip = self.world.remote_tip()
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("lacks 1 commits", result.stderr)
        self.assertEqual(self.world.remote_tip(), tip)

    def test_refuses_when_the_required_check_is_missing(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.set_checks(head, [])
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("has not run", result.stderr)

    def test_refuses_when_the_required_check_was_skipped(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.set_checks(head, [make_check(conclusion="SKIPPED")])
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("skipped", result.stderr)

    def test_refuses_a_draft_and_a_conflicting_pull_request(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")

        for field, value, words in (("isDraft", True, "draft"), ("mergeable", CONFLICTING, "conflicts")):
            with self.subTest(field):
                state = self.world.load_state()
                state["pulls"]["1"] = {**state["pulls"]["1"], "isDraft": False, "mergeable": MERGEABLE, field: value}
                self.world.save_state(state)
                result = self.merge(worktree)

                self.assertEqual(result.returncode, EXIT_NOT_READY)
                self.assertIn(words, result.stderr)

    def test_refuses_without_a_recorded_workflow_on_the_base_branch(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        self.world.git(worktree, "rm", "-q", ".agent-workflow.json")
        self.world.git(worktree, "commit", "-q", "-m", "Chore: drop the workflow on the task branch")
        self.world.git(self.world.original, "rm", "-q", ".agent-workflow.json")
        self.world.git(self.world.original, "commit", "-q", "-m", "Chore: drop the workflow")
        self.world.git(self.world.original, "push", "-q", "origin", BASE)
        result = self.merge(worktree, "1")

        self.assertEqual(result.returncode, EXIT_NO_POLICY)
        self.assertIn("records no guarded pull-request workflow", result.stderr)

    def test_a_task_branch_cannot_loosen_its_own_gate(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        loose = '{"mode": "pull-request", "base": "main", "requiredChecks": ["anything"]}'
        head = self.world.commit_file(worktree, ".agent-workflow.json", loose, "Chore: loosen the gate")
        self.world.git(worktree, "push", "-q", "origin", "task-a")
        self.world.set_checks(head, [make_check(name="anything")])
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("'checks' has not run", result.stderr)

    def test_policy_without_required_checks_is_refused(self) -> None:
        self.world.git(self.world.original, "rm", "-q", ".agent-workflow.json")
        self.world.write(self.world.original, ".agent-workflow.json", '{"mode": "pull-request", "base": "main"}')
        self.world.git(self.world.original, "add", ".agent-workflow.json")
        self.world.git(self.world.original, "commit", "-q", "-m", "Chore: forget the checks")
        self.world.git(self.world.original, "push", "-q", "origin", BASE)
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_NO_POLICY)
        self.assertIn("lists no 'requiredChecks'", result.stderr)

    def test_concurrent_merges_land_one_and_refuse_the_other_on_the_moved_base(self) -> None:
        first, _ = self.make_task(1, "task-a", "a.txt")
        second, _ = self.make_task(2, "task-b", "b.txt")
        self.world.update_state(mergeDelaySeconds=1.5)
        processes = [self.world.start_script("pr-merge", [], worktree) for worktree in (first, second)]
        outcomes = [(process.wait(timeout=120), *process.communicate()) for process in processes]
        codes = sorted(code for code, _, _ in outcomes)
        refused = next(stderr for code, _, stderr in outcomes if code == EXIT_NOT_READY)

        self.assertEqual(codes, [EXIT_MERGED, EXIT_NOT_READY])
        self.assertIn("lacks 1 commits", refused)
        self.assertEqual(self.world.git(self.world.original, "rev-parse", "HEAD"), self.world.remote_tip())

    def test_second_run_after_an_interrupted_merge_finishes_without_merging_again(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        interrupted = subprocess.run(
            ["gh", "pr", "merge", "1", "--squash", "--match-head-commit", head],
            cwd=worktree,
            env=self.world.environment,
            capture_output=True,
            check=False,
        )
        calls_before = len(self.world.list_gh_calls())

        self.assertEqual(interrupted.returncode, 0)
        result = self.merge(worktree, "1")
        merge_calls = [call for call in self.world.list_gh_calls()[calls_before:] if call[:2] == ["pr", "merge"]]

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertIn("already merged", result.stdout)
        self.assertEqual(merge_calls, [])
        self.assertEqual(self.world.git(self.world.original, "rev-parse", "HEAD"), self.world.remote_tip())

    def test_leaves_a_dirty_original_checkout_alone(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        self.world.write(self.world.original, "README.md", "someone's edit\n")
        before = self.world.git(self.world.original, "rev-parse", "HEAD")
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertIn("Left", result.stdout)
        self.assertEqual(self.world.git(self.world.original, "rev-parse", "HEAD"), before)

    def test_refuses_while_github_has_not_checked_for_conflicts(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        state = self.world.load_state()
        state["pulls"]["1"]["mergeable"] = UNKNOWN
        self.world.save_state(state)
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("has not finished checking", result.stderr)

    def test_refuses_a_pull_request_into_another_branch_than_the_recorded_base(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        self.world.git(self.world.original, "push", "-q", "origin", f"{BASE}:release")
        state = self.world.load_state()
        state["pulls"]["1"]["base"] = "release"
        self.world.save_state(state)
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_NO_POLICY)
        self.assertIn("merges into main", result.stderr)

    def test_a_failing_gh_is_a_command_failure_not_a_crash(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        (self.world.root / "bin" / "gh").write_text("#!/bin/sh\necho 'not json'\n", encoding="utf-8")
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_COMMAND_FAILED)
        self.assertIn("did not answer JSON", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_reports_that_github_keeps_merged_branches_while_its_automatic_deletion_is_off(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertIn("GitHub keeps task-a: its automatic deletion of merged branches is off.", result.stdout)

    def test_a_failed_branch_sweep_leaves_the_merge_done(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        records = self.world.home / RECORDS_FOLDER
        records.mkdir(parents=True)
        (records / "local_broken.json").write_text("{", encoding="utf-8")
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertIn("Branch sweep stopped", result.stdout)
        self.assertEqual(self.world.git(self.world.original, "rev-parse", "HEAD"), self.world.remote_tip())

    def test_warns_when_a_merge_from_outside_lands_between_the_check_and_the_merge(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        self.world.update_state(mergeDelaySeconds=2)
        process = self.world.start_script("pr-merge", [], worktree)
        self.wait_for_gh_call(["pr", "merge"])
        self.world.push_base_commit("outside.txt", "outside\n")
        stdout, stderr = process.communicate(timeout=120)

        self.assertEqual(process.returncode, EXIT_MERGED, stderr)
        self.assertIn("not on the checked base", stdout)

    def test_warns_when_the_pull_request_changes_its_own_checks(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        self.world.commit_file(worktree, ".github/workflows/checks.yml", "name: checks\n", "Chore: change the checks")
        self.world.git(worktree, "push", "-q", "origin", "task-a")
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertIn("changes what its own checks run (.github/workflows/checks.yml)", result.stdout)

    def wait_for_gh_call(self, prefix: list[str]) -> None:
        deadline = time.monotonic() + 60

        while not any(call[: len(prefix)] == prefix for call in self.world.list_gh_calls()):
            self.assertLess(time.monotonic(), deadline, "the gh call never came")
            time.sleep(0.1)


class WaitTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = WorkflowWorld(POLICY)
        self.addCleanup(self.world.close)

    def make_task(self, number: int, branch: str, name: str) -> tuple[Path, str]:
        return open_task(self.world, number, branch, name)

    def set_check_sequence(self, head: str, sequence: list[list[dict[str, Any]]]) -> None:
        state = self.world.load_state()

        state.setdefault("checkSequences", {})[head] = sequence
        self.world.save_state(state)

    def wait_and_merge(self, worktree: Path, *arguments: str) -> Any:
        return self.world.run_script("pr-merge", [*FAST_WAIT, *arguments], worktree)

    def list_calls(self, prefix: list[str]) -> list[list[str]]:
        return [call for call in self.world.list_gh_calls() if call[: len(prefix)] == prefix]

    def mark_conflicting(self) -> None:
        state = self.world.load_state()

        state["pulls"]["1"]["mergeable"] = CONFLICTING
        self.world.save_state(state)

    def assert_left_to_the_session(self, result: Any) -> None:
        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("conflicts", result.stderr)
        self.assertEqual(self.list_calls(UPDATE_BRANCH_CALL), [])
        self.assertEqual(self.list_calls(["pr", "merge"]), [])

    def test_waits_for_running_checks_and_then_merges(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.set_check_sequence(head, [[], [RUNNING_CHECK], [RUNNING_CHECK], [PASSED_CHECK]])
        result = self.wait_and_merge(worktree)

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertEqual(len(self.list_calls(["pr", "merge"])), 1)
        self.assertTrue((self.world.original / "a.txt").exists())

    def test_stops_waiting_on_a_failed_check_without_merging(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.set_check_sequence(head, [*[[RUNNING_CHECK]] * 4, [make_check(conclusion="FAILURE")]])
        result = self.wait_and_merge(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("failure", result.stderr)
        self.assertEqual(self.list_calls(["pr", "merge"]), [])

    def test_leaves_a_moved_base_out_of_a_head_whose_checks_failed(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.set_checks(head, [make_check(conclusion="FAILURE")])
        self.world.push_base_commit("other.txt", "other\n")
        result = self.wait_and_merge(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("failure", result.stderr)
        self.assertEqual(self.list_calls(UPDATE_BRANCH_CALL), [])

    def test_gives_up_at_the_end_of_the_wait(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.set_checks(head, [RUNNING_CHECK])
        result = self.wait_and_merge(worktree, "--wait-minutes", "0.005")

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("in_progress", result.stderr)
        self.assertEqual(self.list_calls(["pr", "merge"]), [])

    def test_brings_in_a_moved_base_on_github_then_merges_and_cleanup_finds_it(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.push_base_commit("other.txt", "other\n")
        self.world.update_state(afterUpdateChecks=[*[[RUNNING_CHECK]] * 3, [PASSED_CHECK]])
        result = self.wait_and_merge(worktree)
        updates = self.list_calls(UPDATE_BRANCH_CALL)
        merged_head = self.world.load_state()["pulls"]["1"]["mergedHead"]
        merges = self.list_calls(["pr", "merge"])
        cleanup = self.world.run_script("worktree-cleanup", [str(worktree)], self.world.root)

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertNotIn("could not list", result.stdout)
        self.assertEqual(updates, [[*UPDATE_BRANCH_CALL, "-f", f"expected_head_sha={head}"]])
        self.assertNotEqual(merged_head, head)
        self.assertEqual(merges, [["pr", "merge", "1", "--squash", "--match-head-commit", merged_head]])
        self.assertTrue((self.world.original / "a.txt").exists())
        self.assertTrue((self.world.original / "other.txt").exists())
        self.assertEqual(cleanup.returncode, EXIT_MERGED, cleanup.stderr)
        self.assertFalse(worktree.exists())

    def test_automatic_deletion_leaves_the_task_branch_at_the_merged_head_and_older_branches_swept(self) -> None:
        old_worktree, old_head = open_task(self.world, 2, "task-old", "old.txt")
        old_merge = ["gh", "pr", "merge", "2", "--squash", "--match-head-commit", old_head]
        merged_old = subprocess.run(old_merge, cwd=old_worktree, env=self.world.environment, check=False)
        self.world.git(self.world.original, "worktree", "remove", str(old_worktree))
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.push_base_commit("other.txt", "other\n")
        self.world.update_state(afterUpdateChecks=[[PASSED_CHECK]], deleteBranchOnMerge=True)
        result = self.wait_and_merge(worktree)
        merged_head = self.world.load_state()["pulls"]["1"]["mergedHead"]

        self.assertEqual(merged_old.returncode, 0)
        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertNotEqual(merged_head, head)
        self.assertEqual(self.world.git(worktree, "rev-parse", "HEAD"), merged_head)
        self.assertEqual(self.world.git(self.world.remote, "branch", "--list", "task-a"), "")
        self.assertIn("GitHub deleted task-a after the merge.", result.stdout)
        self.assertIn("Deleted task-old (merged)", result.stdout)
        self.assertEqual(self.world.git(self.world.original, "branch", "--list", "task-old"), "")

    def test_leaves_a_conflicting_moved_base_to_the_session(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        self.world.push_base_commit("a.txt", "the base's own a\n")
        self.mark_conflicting()
        result = self.wait_and_merge(worktree)

        self.assert_left_to_the_session(result)

    def test_stops_at_once_on_a_conflict_whose_checks_never_start(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.set_checks(head, [])
        self.mark_conflicting()
        result = self.wait_and_merge(worktree, *SHORT_WAIT)

        self.assert_left_to_the_session(result)
        self.assertLessEqual(len(self.list_calls(["pr", "view"])), MAX_CONFLICT_VIEWS)

    def test_stops_at_once_on_a_conflict_that_appears_while_checks_run(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.set_checks(head, [RUNNING_CHECK])
        self.mark_conflicting()
        result = self.wait_and_merge(worktree, *SHORT_WAIT)

        self.assert_left_to_the_session(result)
        self.assertLessEqual(len(self.list_calls(["pr", "view"])), MAX_CONFLICT_VIEWS)

    def test_waits_for_checks_while_github_checks_for_conflicts(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.set_check_sequence(head, [*[[]] * 3, [PASSED_CHECK]])
        self.world.update_state(mergeableSequences={"1": [*[UNKNOWN] * 3, MERGEABLE]})
        result = self.wait_and_merge(worktree)

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertEqual(len(self.list_calls(["pr", "merge"])), 1)

    def test_waits_for_github_to_check_for_conflicts(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        self.world.update_state(mergeableSequences={"1": [*[UNKNOWN] * 5, MERGEABLE]})
        result = self.wait_and_merge(worktree)

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)

    def test_a_merged_pull_request_is_finished_without_waiting_on_its_conflict_check(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        self.assertEqual(self.world.run_script("pr-merge", [], worktree).returncode, EXIT_MERGED)
        self.world.update_state(mergeableSequences={"1": [UNKNOWN]})
        started = time.monotonic()
        result = self.wait_and_merge(worktree, "--wait-minutes", "1")

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertIn("already merged", result.stdout)
        self.assertLess(time.monotonic() - started, 30)

    def test_refuses_a_poll_time_that_is_not_positive(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")

        for value in ("0", "-1", "soon"):
            with self.subTest(value):
                result = self.world.run_script("pr-merge", ["--wait", "--poll-seconds", value], worktree)

                self.assertNotEqual(result.returncode, EXIT_MERGED)
                self.assertIn("--poll-seconds", result.stderr)
        self.assertEqual(self.list_calls(["pr", "merge"]), [])

    def test_two_waiting_merges_land_both_and_bring_in_the_base_once(self) -> None:
        first, _ = self.make_task(1, "task-a", "a.txt")
        second, _ = self.make_task(2, "task-b", "b.txt")
        self.world.update_state(mergeDelaySeconds=1.0)
        processes = [self.world.start_script("pr-merge", FAST_WAIT, worktree) for worktree in (first, second)]
        outcomes = [(process.wait(timeout=120), *process.communicate()) for process in processes]
        updates = [call for call in self.list_calls(["api"]) if call[1].endswith(UPDATE_BRANCH_SUFFIX)]

        self.assertEqual([code for code, _, _ in outcomes], [EXIT_MERGED, EXIT_MERGED], outcomes)
        self.assertEqual(len(updates), 1)
        self.assertTrue((self.world.original / "a.txt").exists())
        self.assertTrue((self.world.original / "b.txt").exists())


class LockTest(unittest.TestCase):
    def test_a_held_lock_times_out_with_one_announcement(self) -> None:
        announcements: list[str] = []

        with tempfile.TemporaryDirectory() as folder:
            with integration_lock.hold_integration_lock(Path(folder), 1, lambda: announcements.append("first")):
                with self.assertRaises(integration_lock.LockTimeoutError):
                    with integration_lock.hold_integration_lock(Path(folder), 1.5, lambda: announcements.append("x")):
                        self.fail("the second holder got the lock")
        self.assertEqual(announcements, ["x"])

    def test_the_sweep_after_a_merge_gives_up_on_a_held_lock(self) -> None:
        world = WorkflowWorld(POLICY)
        output = io.StringIO()

        self.addCleanup(world.close)
        with integration_lock.hold_integration_lock(world.original / ".git", 1, lambda: None):
            with mock.patch.object(pr_merge, "SWEEP_LOCK_WAIT_SECONDS", 0.2), contextlib.redirect_stdout(output):
                pr_merge.run_branch_sweep(world.original)
        self.assertIn("Branch sweep stopped (exit 5)", output.getvalue())


class RerunTest(unittest.TestCase):
    """A required check GitHub cancelled because no hosted runner took it is re-run once (user decision, 2026-12-01)."""

    def setUp(self) -> None:
        self.world = WorkflowWorld(POLICY)
        self.addCleanup(self.world.close)
        self.push_workflow()
        self.worktree, self.head = open_task(self.world, 1, "task-a", "a.txt")
        self.record_cancelled_run(self.head)

    def push_workflow(self) -> None:
        path = self.world.original / CHECKS_WORKFLOW

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(REAL_WORKFLOW, encoding="utf-8")
        self.world.git(self.world.original, "add", "-A")
        self.world.git(self.world.original, "commit", "-q", "-m", "Chore: add the check workflow")
        self.world.git(self.world.original, "push", "-q", "origin", BASE)

    def record_cancelled_run(self, head: str, **job: Any) -> None:
        """GitHub's records of a check cancelled before any runner took it, as on 2026-12-01 (job 141958063627)."""
        self.world.set_checks(head, [CANCELLED_CHECK])
        self.world.update_state(
            checkRuns={head: [{**CANCELLED_CHECK_RUN}]},
            jobs={str(JOB_ID): {**UNACQUIRED_JOB, **job}},
            annotations={str(JOB_ID): [UNACQUIRED_ANNOTATION]},
            runs={str(RUN_ID): {"id": RUN_ID, "run_attempt": 1, "head_sha": head, "path": CHECKS_WORKFLOW, "event": "pull_request"}},
            afterRerun={"jobId": NEW_JOB_ID, "rollup": [[RERUN_RUNNING], [RERUN_RUNNING], [RERUN_PASSED]]},
        )

    def wait_and_merge(self, *arguments: str) -> Any:
        return self.world.run_script("pr-merge", [*FAST_WAIT, *arguments], self.worktree)

    def list_reruns(self) -> list[list[str]]:
        return [call for call in self.world.list_gh_calls() if call[:2] == ["api", RERUN_CALL_PATH]]

    def assert_not_rerun(self, result: Any, reason: str) -> None:
        self.assertEqual(result.returncode, EXIT_NOT_READY, result.stderr)
        self.assertIn("cancelled", result.stderr)
        self.assertIn(reason, result.stdout + result.stderr)
        self.assertEqual(self.list_reruns(), [])

    def test_reruns_once_and_merges_when_the_new_attempt_passes(self) -> None:
        result = self.wait_and_merge()

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertEqual(self.list_reruns(), [["api", RERUN_CALL_PATH, "--method", "POST"]])
        self.assertIn("no hosted runner took it", result.stdout)
        self.assertTrue((self.world.original / "a.txt").exists())

    def test_a_check_cancelled_again_is_not_rerun_twice(self) -> None:
        self.world.update_state(afterRerun={"jobId": NEW_JOB_ID, "rollup": [[RERUN_RUNNING], [{**RERUN_PASSED, "conclusion": "CANCELLED"}]]})
        result = self.wait_and_merge()

        self.assertEqual(result.returncode, EXIT_NOT_READY, result.stderr)
        self.assertEqual(len(self.list_reruns()), 1)
        self.assertIn("is cancelled", result.stderr)

    def test_a_cancel_without_the_runner_annotation_is_left_to_the_session(self) -> None:
        self.world.update_state(annotations={str(JOB_ID): []})
        self.assert_not_rerun(self.wait_and_merge(), "did not note")

    def test_a_job_that_ran_steps_or_got_a_runner_is_left_to_the_session(self) -> None:
        for job in ({"steps": [{"name": "Set up job"}]}, {"runner_id": 7}):
            with self.subTest(job):
                self.record_cancelled_run(self.head, **job)
                self.assert_not_rerun(self.wait_and_merge(), "a runner took it")

    def test_a_job_record_github_cannot_give_is_left_to_the_session(self) -> None:
        self.world.update_state(jobs={})
        self.assert_not_rerun(self.wait_and_merge(), "could not read")

    def test_a_workflow_the_judgment_refuses_is_left_to_the_session(self) -> None:
        state = self.world.load_state()

        state["runs"][str(RUN_ID)]["path"] = ".github/workflows/deploy.yml"
        self.world.save_state(state)
        self.assert_not_rerun(self.wait_and_merge(), "deploy.yml")

    def test_a_run_past_its_first_attempt_is_not_rerun(self) -> None:
        state = self.world.load_state()

        state["runs"][str(RUN_ID)]["run_attempt"] = 2
        self.world.save_state(state)
        self.assert_not_rerun(self.wait_and_merge(), "attempt 2")

    def test_nothing_is_rerun_without_wait_or_after_the_wait(self) -> None:
        without_wait = self.world.run_script("pr-merge", [], self.worktree)
        after_wait = self.wait_and_merge("--wait-minutes", "0.001")

        self.assertEqual(without_wait.returncode, EXIT_NOT_READY, without_wait.stderr)
        self.assertEqual(after_wait.returncode, EXIT_NOT_READY, after_wait.stderr)
        self.assertIn("the wait is over", after_wait.stdout + after_wait.stderr)
        self.assertEqual(self.list_reruns(), [])

    def test_a_lost_answer_is_not_asked_again_on_the_next_run(self) -> None:
        self.world.update_state(rerunAnswer="lost")
        first = self.wait_and_merge()
        self.world.set_checks(self.head, [CANCELLED_CHECK])
        self.world.update_state(checkSequences={})
        second = self.wait_and_merge()

        self.assertEqual(first.returncode, EXIT_NOT_READY, first.stderr)
        self.assertIn("may or may not have started", first.stdout)
        self.assertEqual(second.returncode, EXIT_NOT_READY, second.stderr)
        self.assertEqual(len(self.list_reruns()), 1)

    def test_a_lost_answer_github_does_not_show_yet_is_not_asked_again(self) -> None:
        """The clone's record holds the request back when GitHub's records still show the first attempt alone."""
        self.world.update_state(rerunAnswer="lost-unseen")
        first = self.wait_and_merge()
        second = self.wait_and_merge()
        record = json.loads((self.world.original / ".git" / "pr-merge-reruns.json").read_text(encoding="utf-8"))

        self.assertEqual(first.returncode, EXIT_NOT_READY, first.stderr)
        self.assertIn("may or may not have started", first.stdout)
        self.assertIn("already asked GitHub", second.stdout + second.stderr)
        self.assertEqual(len(self.list_reruns()), 1)
        self.assertEqual(record, [f"{self.head} checks"])

    def test_a_repository_with_runners_of_its_own_or_an_organization_owner_is_left_to_the_session(self) -> None:
        cases = {"runners of its own": {"selfHostedRunners": 1}, "organization": {"ownerType": "Organization"}}

        for reason, state in cases.items():
            with self.subTest(reason):
                self.world.update_state(**{"selfHostedRunners": 0, "ownerType": "User", **state})
                self.assert_not_rerun(self.wait_and_merge(), reason)

    def test_a_check_cancelled_on_the_head_a_base_update_made_is_rerun_once(self) -> None:
        self.world.set_checks(self.head, [PASSED_CHECK])
        self.world.push_base_commit("other.txt", "other\n")
        self.world.update_state(
            afterUpdateChecks=[[make_check(conclusion="CANCELLED", detailsUrl=job_url(RUN_ID + 1, JOB_ID + 1))]],
            afterUpdateCancel={"runId": RUN_ID + 1, "jobId": JOB_ID + 1},
            afterRerun={
                "jobId": NEW_JOB_ID,
                "rollup": [[make_check(detailsUrl=job_url(RUN_ID + 1, NEW_JOB_ID))]],
            },
        )
        result = self.wait_and_merge()
        reruns = [call for call in self.world.list_gh_calls() if call[:1] == ["api"] and call[1].endswith("/rerun")]

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertEqual(reruns, [["api", f"repos/{{owner}}/{{repo}}/actions/jobs/{JOB_ID + 1}/rerun", "--method", "POST"]])

    def test_a_refused_request_leaves_the_check_to_the_session(self) -> None:
        self.world.update_state(rerunAnswer="refused")
        result = self.wait_and_merge()

        self.assertEqual(result.returncode, EXIT_NOT_READY, result.stderr)
        self.assertEqual(len(self.list_reruns()), 1)

    def test_a_new_attempt_that_never_shows_ends_with_the_wait(self) -> None:
        self.world.update_state(afterRerun={"jobId": NEW_JOB_ID, "rollup": [[CANCELLED_CHECK]]})
        result = self.wait_and_merge("--wait-minutes", "0.1")

        self.assertEqual(result.returncode, EXIT_NOT_READY, result.stderr)
        self.assertEqual(len(self.list_reruns()), 1)
        self.assertIn("not confirmed", result.stdout)

    def test_two_same_name_runs_on_the_head_are_not_rerun(self) -> None:
        state = self.world.load_state()

        state["checkRuns"][self.head].append({**CANCELLED_CHECK_RUN, "id": JOB_ID + 5})
        self.world.save_state(state)
        self.assert_not_rerun(self.wait_and_merge(), "2 runs on this commit")

    def test_a_partial_or_odd_check_run_list_is_not_trusted(self) -> None:
        answers = [
            {"total_count": 2, "check_runs": [CANCELLED_CHECK_RUN]},
            {"total_count": 2, "check_runs": [CANCELLED_CHECK_RUN, None]},
            {"total_count": 1, "check_runs": None},
        ]

        for answer in answers:
            with self.subTest(answer), mock.patch.object(pr_merge, "read_json", return_value=answer):
                with self.assertRaises(pr_merge.CommandError):
                    pr_merge.read_check_runs(self.head, "checks")

    def test_odd_annotations_are_not_trusted(self) -> None:
        with mock.patch.object(pr_merge, "read_json", return_value={"message": UNACQUIRED_ANNOTATION["message"]}):
            with self.assertRaises(pr_merge.CommandError):
                pr_merge.list_annotation_problems(JOB_ID)

    def test_nothing_is_sent_once_the_wait_ends_during_the_checks(self) -> None:
        check = pr_merge.CancelledCheck(name="checks", job_id=JOB_ID, run_id=RUN_ID)
        ended = pr_merge.WaitLimit(deadline=time.monotonic() - 1, poll_seconds=0.05)

        with mock.patch.object(pr_merge, "run_required") as run, contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(pr_merge.send_rerun(self.worktree, self.head, check, ended))
        run.assert_not_called()

    def test_passed_checks_read_nothing_more(self) -> None:
        self.world.set_checks(self.head, [PASSED_CHECK])
        result = self.wait_and_merge()
        actions_calls = [call for call in self.world.list_gh_calls() if call[0] == "api" and "/actions/" in call[1]]
        check_run_calls = [call for call in self.world.list_gh_calls() if call[0] == "api" and "check-runs" in call[1]]

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertEqual(actions_calls + check_run_calls, [])

    def test_two_waiting_merges_of_one_pull_request_ask_once(self) -> None:
        processes = [self.world.start_script("pr-merge", FAST_WAIT, self.worktree) for _ in range(2)]
        outcomes = [(process.wait(timeout=120), *process.communicate()) for process in processes]

        self.assertIn(EXIT_MERGED, [code for code, _, _ in outcomes], outcomes)
        self.assertEqual(len(self.list_reruns()), 1)

    def test_the_held_lock_of_a_base_update_does_not_block_the_rerun(self) -> None:
        """bring_in_base waits again inside the lock, so its re-run takes no second lock and still asks once."""
        limit = pr_merge.WaitLimit(deadline=time.monotonic() + 30, poll_seconds=0.05)

        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.worktree)
        with mock.patch.dict(os.environ, self.world.environment), contextlib.redirect_stdout(io.StringIO()):
            with integration_lock.hold_integration_lock(self.world.original / ".git", 1, lambda: None):
                finished = pr_merge.wait_for_checks_in_lock(self.worktree, 1, limit)
        self.assertEqual(len(self.list_reruns()), 1)
        self.assertEqual(finished.checks[0]["conclusion"], "SUCCESS")


class AttemptStateTest(unittest.TestCase):
    """How the wait after a re-run reads the summary GitHub shows the merge step."""

    def setUp(self) -> None:
        self.check = pr_merge.CancelledCheck(name="checks", job_id=JOB_ID, run_id=RUN_ID)
        self.waiting = make_pull_request([CANCELLED_CHECK], "OPEN")

    def read_state(self, current: Any) -> Any:
        with mock.patch.object(pr_merge, "view_pull_request", return_value=current):
            return pr_merge.read_attempt_state(self.waiting, [self.check])[1]

    def test_outcomes(self) -> None:
        moved = pr_merge.PullRequest(1, "url", "OPEN", False, MERGEABLE, BASE, "task-a", "other", (RERUN_RUNNING,), None)
        cases = {
            "new attempt": (make_pull_request([RERUN_RUNNING], "OPEN"), pr_merge.AttemptWait.NEW_ATTEMPT),
            "same job": (make_pull_request([CANCELLED_CHECK], "OPEN"), None),
            "empty summary": (make_pull_request([], "OPEN"), None),
            "two entries": (make_pull_request([RERUN_RUNNING, CANCELLED_CHECK], "OPEN"), None),
            "another run": (make_pull_request([make_check(detailsUrl=job_url(RUN_ID + 1, NEW_JOB_ID))], "OPEN"), None),
            "closed": (make_pull_request([RERUN_RUNNING], "CLOSED"), pr_merge.AttemptWait.CLOSED),
            "head moved": (moved, pr_merge.AttemptWait.HEAD_MOVED),
        }

        for name, (current, outcome) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.read_state(current), outcome)

    def test_every_rerun_check_must_show_its_new_attempt(self) -> None:
        other = pr_merge.CancelledCheck(name="lint", job_id=JOB_ID + 2, run_id=RUN_ID)
        lint_old = make_check(name="lint", conclusion="CANCELLED", detailsUrl=job_url(RUN_ID, JOB_ID + 2))
        current = make_pull_request([RERUN_RUNNING, lint_old], "OPEN")

        with mock.patch.object(pr_merge, "view_pull_request", return_value=current):
            self.assertIsNone(pr_merge.read_attempt_state(self.waiting, [self.check, other])[1])

    def test_a_failed_read_ends_the_wait(self) -> None:
        with mock.patch.object(pr_merge, "view_pull_request", side_effect=pr_merge.CommandError("down")):
            self.assertEqual(pr_merge.read_attempt_state(self.waiting, [self.check])[1], pr_merge.AttemptWait.READ_FAILED)


if __name__ == "__main__":
    unittest.main()
