#!/usr/bin/env python3
"""Tests for scripts/pr-merge.py against a local remote and the gh stand-in in github_double.py."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import BASE, PASSED_CHECK, RECORDS_FOLDER, REPOSITORY_ROOT, WorkflowWorld, load_script

pr_merge = load_script("pr-merge")
integration_lock = load_script("integration_lock")
workflow_rerun = sys.modules[pr_merge.judge_rerun.__module__]
integration_commands = sys.modules[pr_merge.run_required.__module__]

POLICY = {"mode": "pull-request", "base": BASE, "requiredChecks": ["checks"]}
EXIT_MERGED = 0
EXIT_NOT_READY = 2
EXIT_NO_POLICY = 3
EXIT_COMMAND_FAILED = 4
EARLIER_RERUN = "b" * 40 + " checks"
RUNNING_CHECK = {**PASSED_CHECK, "status": "in_progress", "conclusion": None}
FAST_WAIT = ["--wait", "--poll-seconds", "0.05"]
TASKS_FILE = "tasks.md"
OLD_TASKS = "# Tasks\n\n- I20 waits for the design\n- I21 open\n"
NEW_TASKS = "# Tasks\n\n- I20 done after the design review\n- I21 open\n"
NOTES_INDEX = (
    "# 목록\n\n## 후속 일\n\n"
    "| 날짜 | 할 일 | 요청한 문서 | 승인 근거 | 맡은 세션 | 상태 | 다음 확인일 |\n"
    "| --- | --- | --- | --- | --- | --- | --- |\n"
    "| 2026-12-01 | 다른 일 | 계획서 | 사용자 결정 12-01 | 마스터 | 받음 2026-12-01 | 2026-12-08 |\n"
)
SHORT_WAIT = ["--wait-minutes", "0.05"]
WAIT_ON_TEST_TIME = ["--wait", "--wait-minutes", "5", "--poll-seconds", "20"]
RERUN_WAIT_ON_TEST_TIME = ["--wait", "--poll-seconds", "20"]
SHORT_RERUN_PAUSES = (0.2, 0.5, 1.0)
GATE_POLL_SECONDS = 5.0
SHORT_PAUSE_PROGRAM = f"""
import sys
sys.path.insert(0, sys.argv[1])
from workflow_world import load_script
pr_merge = load_script("pr-merge")
pr_merge.RERUN_DELAY_SECONDS = {SHORT_RERUN_PAUSES!r}
sys.exit(pr_merge.main(sys.argv[2:]))
"""
REAL_TIME_LIMIT_SECONDS = 120.0
TEST_CLOCK_START_SECONDS = 1000.0
PR_VIEW_CALL = ["pr", "view"]
MERGEABLE = "MERGEABLE"
CONFLICTING = "CONFLICTING"
UNKNOWN = "UNKNOWN"
CLEAN = "CLEAN"
UNSTABLE = "UNSTABLE"
BLOCKED = "BLOCKED"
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
CHECK_RECORD_WORDS = ("check-runs", "check-suites", "annotations")
HEAD_COMMIT = "head"


def make_check(**values: Any) -> dict[str, Any]:
    return {**PASSED_CHECK, **values}


def make_unacquired_job(job_id: int, run_id: int) -> dict[str, Any]:
    """A job GitHub cancelled before any runner took it, as listed on 2026-12-01 (job 141958063627)."""
    return make_check(
        id=job_id,
        run_id=run_id,
        conclusion="cancelled",
        runner_id=0,
        steps=[],
        check_run_url=f"https://api.github.com/repos/owner/repo/check-runs/{job_id}",
    )


CANCELLED_CHECK = make_unacquired_job(JOB_ID, RUN_ID)
RERUN_RUNNING = make_check(id=NEW_JOB_ID, run_id=RUN_ID, status="in_progress", conclusion=None)
RERUN_PASSED = make_check(id=NEW_JOB_ID, run_id=RUN_ID)


def make_ended_job(job_id: int, conclusion: str) -> dict[str, Any]:
    """A re-run attempt's job once it ended; a cancelled one ended before any runner took it."""
    if conclusion == "cancelled":
        return make_unacquired_job(job_id, RUN_ID)
    else:
        return make_check(id=job_id, run_id=RUN_ID, conclusion=conclusion)


def make_rerun_call(job_id: int) -> list[str]:
    return ["api", f"repos/{{owner}}/{{repo}}/actions/jobs/{job_id}/rerun", "--method", "POST"]


def make_pull_request(
    checks: list[dict[str, Any]],
    state: str,
    mergeable: str = MERGEABLE,
    merge_state: str = CLEAN,
    head: str = HEAD_COMMIT,
    runs: Sequence[dict[str, Any]] = (),
) -> Any:
    """A pr-merge.PullRequest; the script is loaded at run time, so its type is not known statically."""
    return pr_merge.PullRequest(
        1, "url", state, False, mergeable, merge_state, BASE, "task-a", head, tuple(checks), tuple(runs), None, ""
    )


def list_check_record_calls(world: WorkflowWorld) -> list[list[str]]:
    """Calls to GitHub's check records, which a fine-grained key cannot make."""
    return [
        call
        for call in world.list_gh_calls()
        if (call[0] == "api" and any(word in call[1] for word in CHECK_RECORD_WORDS))
        or "statusCheckRollup" in ",".join(call)
    ]


def check_no_check_record_calls(test: unittest.TestCase, world: WorkflowWorld) -> None:
    test.assertEqual(list_check_record_calls(world), [])


def check_only_annotation_calls(test: unittest.TestCase, world: WorkflowWorld) -> None:
    test.assertEqual([call for call in list_check_record_calls(world) if "annotations" not in call[1]], [])


def make_run(run_id: int, **values: Any) -> dict[str, Any]:
    return {"id": run_id, "name": "checks", "head_sha": HEAD_COMMIT, "run_attempt": 1, "status": "completed", **values}


def make_job(job_id: int, **values: Any) -> dict[str, Any]:
    """A job as GitHub's job listing gives it, in run 1 on the head."""
    return {"id": job_id, "run_id": 1, "run_attempt": 1, "name": "checks", "head_sha": HEAD_COMMIT, **values}


def read_own_run(head: str) -> str:
    """The run the double gives a head's jobs that a test leaves without one."""
    return str(int(head[:8], 16))


class SleepClock:
    """Time for pr-merge's waits that passes only while pr-merge sleeps.

    How fast the computer runs the steps between sleeps then cannot use up a wait: on a busy laptop the steps before a
    re-run once took longer than a six-second wait, so the re-run was never asked (2026-12-05). The re-run judgment
    reads the same clock, since pr-merge hands it a deadline. A run still going after two minutes of real time, the
    limit these tests gave pr-merge as a process, fails instead of hanging. It starts at a fixed whole number rather
    than the computer's own clock, which is only a few hundred seconds on a freshly started GitHub runner: there the
    pauses' steps did not add up exactly to the pause (299.99999999999994 seconds for 300, 2026-12-17).
    """

    def __init__(self) -> None:
        self.now = TEST_CLOCK_START_SECONDS
        self.slept_seconds = 0.0
        self._real_deadline = time.monotonic() + REAL_TIME_LIMIT_SECONDS

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)

    def monotonic(self) -> float:
        self._check_real_time()
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.slept_seconds += seconds

    def _check_real_time(self) -> None:
        if time.monotonic() > self._real_deadline:
            raise AssertionError("pr-merge ran past two minutes of real time")


@dataclass(frozen=True)
class MergeRun:
    returncode: int
    stdout: str
    stderr: str


def merge_on_test_time(
    test: unittest.TestCase,
    world: WorkflowWorld,
    worktree: Path,
    clock: SleepClock,
    *arguments: str,
) -> MergeRun:
    """Run pr-merge in this process, with the environment and folder a run of the script gets and its waits on the
    given clock."""
    stdout = io.StringIO()
    stderr = io.StringIO()

    test.addCleanup(os.chdir, os.getcwd())
    os.chdir(worktree)
    with (
        mock.patch.dict(os.environ, world.environment, clear=True),
        mock.patch.object(pr_merge, "time", clock),
        mock.patch.object(workflow_rerun, "time", clock),
        world.answer_gh_in_process(),
        contextlib.redirect_stdout(stdout),
        contextlib.redirect_stderr(stderr),
    ):
        returncode = pr_merge.main(list(arguments))
    return MergeRun(returncode, stdout.getvalue(), stderr.getvalue())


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
            "cancelled": make_check(conclusion="cancelled"),
            "skipped": make_check(conclusion="skipped"),
            "neutral": make_check(conclusion="neutral"),
            "failure": make_check(conclusion="failure"),
            "in_progress": make_check(status="in_progress", conclusion=None),
        }

        for word, entry in cases.items():
            with self.subTest(word):
                problems = pr_merge.list_check_problems([entry], ["checks"])

                self.assertEqual(len(problems), 1)
                self.assertIn(word, problems[0])

    def test_merge_state_refuses_what_github_actions_does_not_show(self) -> None:
        lint_failed = make_check(name="lint", conclusion="failure")
        lint_skipped = make_check(name="lint", conclusion="skipped")
        cases: dict[str, tuple[list[dict[str, Any]], str, str | None]] = {
            "clean": ([PASSED_CHECK], CLEAN, None),
            "has hooks": ([PASSED_CHECK], "HAS_HOOKS", None),
            "outside actions": ([PASSED_CHECK, lint_skipped], UNSTABLE, "outside GitHub Actions"),
            "another job failed": ([PASSED_CHECK, lint_failed], UNSTABLE, "'lint' is failure"),
            "blocked": ([PASSED_CHECK], BLOCKED, "blocked by the repository's rules"),
            "not worked out": ([PASSED_CHECK], UNKNOWN, "run this again in a minute"),
            "dirty": ([PASSED_CHECK], "DIRTY", "merge state as dirty"),
            "behind": ([PASSED_CHECK], "BEHIND", "behind the base"),
            "empty": ([PASSED_CHECK], "", "merge state as empty"),
            "unknown value": ([PASSED_CHECK], "SOMETHING_NEW", "merge state as something_new"),
        }

        for word, (checks, merge_state, refusal) in cases.items():
            with self.subTest(word):
                problems = pr_merge.list_merge_state_problems(
                    make_pull_request(checks, "OPEN", merge_state=merge_state)
                )

                if refusal is None:
                    self.assertEqual(problems, [])
                else:
                    self.assertEqual(len(problems), 1)
                    self.assertIn(refusal, problems[0])

    def test_only_a_refused_key_is_blamed_for_an_unread_note(self) -> None:
        cases = {
            "refused": ("gh api failed: Resource not accessible by personal access token (HTTP 403)", True),
            "connection": ("gh api failed: connection reset", False),
        }

        for word, (message, blamed) in cases.items():
            failure = pr_merge.CommandError(message)

            with self.subTest(word), mock.patch.object(pr_merge, "read_json", side_effect=failure):
                with self.assertRaises(pr_merge.CommandError) as raised:
                    pr_merge.read_annotations(JOB_ID)
                self.assertEqual("fine-grained GitHub key" in str(raised.exception), blamed)

    def test_other_checks_do_not_stand_in_for_a_required_one(self) -> None:
        other = make_check(name="lint")

        self.assertIn("has not run", pr_merge.list_check_problems([other], ["checks"])[0])

    def test_waits_only_while_a_required_check_has_not_started_or_finished(self) -> None:
        lint_running = make_check(name="lint", status="in_progress", conclusion=None)
        lint_failed = make_check(name="lint", conclusion="failure")
        cases: dict[str, tuple[list[dict[str, Any]], str, str, str, bool]] = {
            "not started": ([], "OPEN", MERGEABLE, CLEAN, True),
            "running": ([RUNNING_CHECK], "OPEN", MERGEABLE, UNSTABLE, True),
            "passed": ([PASSED_CHECK], "OPEN", MERGEABLE, CLEAN, False),
            "failed": ([make_check(conclusion="failure")], "OPEN", MERGEABLE, UNSTABLE, False),
            "only another check": ([make_check(name="lint")], "OPEN", MERGEABLE, CLEAN, True),
            "merged": ([RUNNING_CHECK], "MERGED", MERGEABLE, UNSTABLE, False),
            "not started, conflict check unfinished": ([], "OPEN", UNKNOWN, UNKNOWN, True),
            "not started, conflicting": ([], "OPEN", CONFLICTING, "DIRTY", False),
            "running, conflicting": ([RUNNING_CHECK], "OPEN", CONFLICTING, "DIRTY", False),
            "passed, state not worked out": ([PASSED_CHECK], "OPEN", MERGEABLE, UNKNOWN, True),
            "passed, state blocked": ([PASSED_CHECK], "OPEN", MERGEABLE, BLOCKED, True),
            "passed, unstable from outside": ([PASSED_CHECK], "OPEN", MERGEABLE, UNSTABLE, True),
            "passed, another job running": ([PASSED_CHECK, lint_running], "OPEN", MERGEABLE, UNSTABLE, True),
            "passed, another job failed": ([PASSED_CHECK, lint_failed], "OPEN", MERGEABLE, UNSTABLE, False),
        }

        for word, (checks, state, mergeable, merge_state, waits) in cases.items():
            with self.subTest(word):
                pull_request = make_pull_request(checks, state, mergeable, merge_state)

                self.assertEqual(pr_merge.is_waiting_for_checks(pull_request, ["checks"]), waits)


class MergeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = WorkflowWorld(POLICY)
        self.addCleanup(self.world.close)
        self.addCleanup(check_no_check_record_calls, self, self.world)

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
        self.world.set_checks(head, [make_check(conclusion="skipped")])
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("skipped", result.stderr)

    def test_reads_the_checks_without_githubs_check_records(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        check_no_check_record_calls(self, self.world)

    def test_refuses_a_failed_check_from_outside_github_actions(self) -> None:
        """A same-named check another app reports does not count, and its failure still stops the merge."""
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.update_state(foreignChecks={head: [{"name": "checks", "state": "failure"}]})
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("outside GitHub Actions", result.stderr)
        self.assertEqual(self.world.remote_tip(), self.world.git(self.world.original, "rev-parse", "HEAD"))

    def test_a_same_named_pass_from_outside_github_actions_does_not_stand_in(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.set_checks(head, [])
        self.world.update_state(foreignChecks={head: [{"name": "checks", "state": "success"}]})
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("as a GitHub Actions job", result.stderr)

    def test_stops_when_this_computer_cannot_read_github_actions(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        self.world.update_state(actionsReadable=False)
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_COMMAND_FAILED)
        self.assertIn("needs read access to Actions", result.stderr)
        self.assertEqual([call for call in self.world.list_gh_calls() if call[:2] == ["pr", "merge"]], [])
        self.assertEqual(self.world.remote_tip(), self.world.git(self.world.original, "rev-parse", "HEAD"))

    def test_a_partial_or_odd_actions_listing_is_not_trusted(self) -> None:
        run = make_run(1)
        job = make_job(2)
        moving = {
            "count above the entries": [
                {"total_count": 2, "workflow_runs": [run]},
                {"total_count": 2, "workflow_runs": []},
            ],
            "one entry twice": [{"total_count": 2, "workflow_runs": [run, run]}],
            "job ahead of its run": [
                {"total_count": 1, "workflow_runs": [run]},
                {"total_count": 1, "jobs": [{**job, "run_attempt": 2}]},
            ],
        }
        odd = {
            "no list": [{"total_count": 1, "workflow_runs": None}],
            "not an object": [{"total_count": 1, "workflow_runs": [run]}, {"total_count": 2, "jobs": [job, None]}],
            "other head": [
                {"total_count": 1, "workflow_runs": [{**run, "head_sha": "other"}]},
                {"total_count": 1, "jobs": [job]},
            ],
            "no attempt": [
                {"total_count": 1, "workflow_runs": [run]},
                {"total_count": 1, "jobs": [{**job, "run_attempt": None}]},
            ],
            "run without status": [
                {"total_count": 1, "workflow_runs": [{**run, "status": None}]},
                {"total_count": 0, "jobs": []},
            ],
            "run id not a number": [
                {"total_count": 1, "workflow_runs": [run]},
                {"total_count": 1, "jobs": [{**job, "run_id": []}]},
            ],
        }

        for word, answer in [
            *((word, answer * pr_merge.LISTING_READS) for word, answer in moving.items()),
            *odd.items(),
        ]:
            with self.subTest(word), mock.patch.object(pr_merge, "read_json", side_effect=answer) as read_json:
                with self.assertRaises(pr_merge.CommandError) as raised:
                    pr_merge.read_head_records(HEAD_COMMIT)
                self.assertNotIn("needs read access to Actions", str(raised.exception))
                self.assertEqual(read_json.call_count, len(answer))

    def test_a_listing_that_moves_once_is_read_again(self) -> None:
        run = make_run(1)
        job = make_job(2)
        answers = [
            {"total_count": 2, "workflow_runs": [run]},
            {"total_count": 2, "workflow_runs": []},
            {"total_count": 1, "workflow_runs": [run]},
            {"total_count": 1, "jobs": [job]},
        ]

        with mock.patch.object(pr_merge, "read_json", side_effect=answers):
            records = pr_merge.read_head_records(HEAD_COMMIT)
        self.assertEqual((records.runs, records.jobs), ((run,), (job,)))

    def test_reads_every_page_of_a_listing(self) -> None:
        jobs = [make_job(index, name=f"job {index}") for index in range(101)]
        answers = [
            {"total_count": 1, "workflow_runs": [make_run(1)]},
            {"total_count": 101, "jobs": jobs[:100]},
            {"total_count": 101, "jobs": jobs[100:]},
        ]

        with mock.patch.object(pr_merge, "read_json", side_effect=answers) as read_json:
            records = pr_merge.read_head_records(HEAD_COMMIT)
        self.assertEqual(len(records.jobs), 101)
        self.assertTrue(read_json.call_args_list[-1].args[0][-1].endswith("&page=2"))

    def test_refuses_a_run_search_longer_than_github_shows(self) -> None:
        answers = [{"total_count": pr_merge.SEARCH_LIMIT, "workflow_runs": [make_run(1)]}]

        with mock.patch.object(pr_merge, "read_json", side_effect=answers), self.assertRaises(pr_merge.CommandError) as raised:
            pr_merge.read_head_records(HEAD_COMMIT)
        self.assertIn("at most", str(raised.exception))

    def test_reads_a_job_listing_past_the_search_limit(self) -> None:
        """Only GitHub's search for runs stops at its limit; a run's job listing pages on."""
        jobs = [make_job(index, name=f"job {index}") for index in range(pr_merge.SEARCH_LIMIT + 1)]
        pages = [jobs[start : start + pr_merge.PAGE_SIZE] for start in range(0, len(jobs), pr_merge.PAGE_SIZE)]
        answers = [
            {"total_count": 1, "workflow_runs": [make_run(1)]},
            *({"total_count": len(jobs), "jobs": page} for page in pages),
        ]

        with mock.patch.object(pr_merge, "read_json", side_effect=answers):
            records = pr_merge.read_head_records(HEAD_COMMIT)
        self.assertEqual(len(records.jobs), len(jobs))

    def test_runs_hide_what_their_jobs_do_not_show(self) -> None:
        settled = make_run(7, conclusion="success")
        rerunning = make_run(7, run_attempt=2, conclusion="success")
        job = make_check(run_id=7, run_attempt=1)
        cases: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]], str | None, bool]] = {
            "settled": ([settled], [job], None, False),
            "still going": ([make_run(7, status="in_progress")], [job], "has not finished", True),
            "queued without jobs": ([settled, make_run(8, status="queued")], [job], "has not finished", True),
            "new attempt not listed": ([rerunning], [job], "attempt 2", True),
            "failed before any job": (
                [settled, make_run(8, conclusion="startup_failure")],
                [job],
                "ended startup_failure before any job ran",
                False,
            ),
            "ended before the required check started": (
                [make_run(8, conclusion="failure")],
                [],
                "ended failure before any job ran",
                False,
            ),
            "a started check still running beside a run that ended before any job": (
                [settled, make_run(8, conclusion="failure")],
                [make_check(run_id=7, run_attempt=1, status="in_progress", conclusion=None)],
                "ended failure before any job ran",
                True,
            ),
            "failed jobs left the required job unmade": (
                [make_run(7, conclusion="failure")],
                [make_check(run_id=7, run_attempt=1, name="layout", conclusion="failure")],
                None,
                False,
            ),
        }

        for word, (runs, checks, refusal, waits) in cases.items():
            with self.subTest(word):
                pull_request = make_pull_request(checks, "OPEN", runs=runs)
                problems = pr_merge.list_run_problems(pull_request)

                self.assertEqual(pr_merge.is_waiting_for_checks(pull_request, ["checks"]), waits)
                if refusal is None:
                    self.assertEqual(problems, [])
                else:
                    self.assertTrue(any(refusal in problem for problem in problems), problems)

    def test_does_not_wait_on_a_merge_state_a_run_that_failed_before_any_job_explains(self) -> None:
        runs = [make_run(7, conclusion="success"), make_run(8, conclusion="startup_failure")]
        pull_request = make_pull_request([make_check(run_id=7, run_attempt=1)], "OPEN", merge_state=UNSTABLE, runs=runs)

        self.assertFalse(pr_merge.is_waiting_for_checks(pull_request, ["checks"]))
        self.assertIn("before any job ran", pr_merge.list_head_problems(pull_request, ["checks"])[0])

    def test_refuses_a_run_still_going_beside_a_passed_check(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.update_state(extraRuns={head: [{"id": 900, "name": "deploy preview", "status": "queued"}]})
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("'deploy preview' on its head has not finished", result.stderr)

    def test_a_re_run_in_progress_does_not_pass_on_its_earlier_success(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.update_state(runSequences={read_own_run(head): [{"run_attempt": 2}]})
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("has not finished attempt 2", result.stderr)

    def test_merges_after_reading_every_page_and_a_listing_that_moved(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        checks = [PASSED_CHECK, make_check(name="lint"), make_check(name="docs")]
        self.world.update_state(checks={head: checks}, pageSize=1, runCountSequence=[2, 1])
        result = self.merge(worktree)
        job_reads = [call for call in self.world.list_gh_calls() if call[0] == "api" and "/jobs?" in call[1]]

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertTrue(any(call[1].endswith("&page=3") for call in job_reads))

    def test_a_listing_that_keeps_moving_stops_without_a_merge(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        self.world.update_state(runCountSequence=[2])
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_COMMAND_FAILED)
        self.assertIn("changed while it was read", result.stderr)
        self.assertNotIn("needs read access to Actions", result.stderr)
        self.assertEqual([call for call in self.world.list_gh_calls() if call[:2] == ["pr", "merge"]], [])

    def test_a_same_named_skip_from_outside_github_actions_is_not_seen(self) -> None:
        """The accepted limit: GitHub's merge state counts a skipped or neutral check as passing, and a fine-grained
        key cannot read the check itself."""
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.update_state(foreignChecks={head: [{"name": "checks", "state": "skipped"}]})
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)

    def test_counts_each_run_by_its_latest_attempt(self) -> None:
        """A new attempt lists every job of its run again, those not re-run included (run 46661530983)."""
        first = make_check(id=1, run_id=7, run_attempt=1, conclusion="cancelled")
        second = make_check(id=3, run_id=7, run_attempt=2)
        copied = make_check(id=4, run_id=7, run_attempt=2, name="checks-linux")
        other_run = make_check(id=2, run_id=8, run_attempt=1, conclusion="failure")

        latest = pr_merge.select_latest_attempts([second, other_run, first, copied])

        self.assertEqual(sorted(job["id"] for job in latest), [2, 3, 4])

    def test_a_skipped_job_beside_a_same_named_pass_in_one_attempt_is_not_a_pass(self) -> None:
        skipped = make_check(id=1, run_id=7, run_attempt=1, conclusion="skipped")
        passed = make_check(id=2, run_id=7, run_attempt=1)
        latest = pr_merge.select_latest_attempts([skipped, passed])

        self.assertEqual(len(latest), 2)
        self.assertIn("skipped", pr_merge.list_check_problems(latest, ["checks"])[0])

    def test_refuses_a_skipped_job_beside_a_same_named_pass_in_one_run(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.set_checks(head, [make_check(conclusion="skipped"), PASSED_CHECK])
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("skipped", result.stderr)
        self.assertEqual([call for call in self.world.list_gh_calls() if call[:2] == ["pr", "merge"]], [])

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
        self.assertIn("No notes index names this repository, so only this line records it.", result.stdout)

    def test_hands_the_off_setting_on_once_in_the_repository_notes_index(self) -> None:
        index = self.world.home / "Documents" / "session-notes" / self.world.original.name / "INDEX.md"
        index.parent.mkdir(parents=True)
        index.write_text(NOTES_INDEX, encoding="utf-8")
        first_worktree, _ = self.make_task(1, "task-a", "a.txt")
        first = self.merge(first_worktree)
        second_worktree, _ = self.make_task(2, "task-b", "b.txt")
        second = self.merge(second_worktree)
        rows = [line for line in index.read_text(encoding="utf-8").splitlines() if "owner/repo" in line]

        self.assertEqual([first.returncode, second.returncode], [EXIT_MERGED, EXIT_MERGED], second.stderr)
        self.assertIn("Handed this on as a follow-up in the repository's notes index", first.stdout)
        self.assertIn("already holds an open follow-up", second.stdout)
        self.assertEqual(len(rows), 1)
        self.assertIn("꺼져 있어", rows[0])
        self.assertIn("| 이 저장소 마스터 | 맡김 ", rows[0])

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

    def test_warns_when_the_pull_request_changes_the_install(self) -> None:
        """The install writes the Git hook link that runs the commit check, so changing it can disconnect that check."""
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        self.world.commit_file(worktree, "scripts/install.py", "print('install')\n", "Chore: change the install")
        self.world.git(worktree, "push", "-q", "origin", "task-a")
        result = self.merge(worktree)

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertIn("changes what its own checks run (scripts/install.py)", result.stdout)

    def wait_for_gh_call(self, prefix: list[str]) -> None:
        deadline = time.monotonic() + 60

        while not any(call[: len(prefix)] == prefix for call in self.world.list_gh_calls()):
            self.assertLess(time.monotonic(), deadline, "the gh call never came")
            time.sleep(0.1)


class WaitTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = WorkflowWorld(POLICY)
        self.addCleanup(self.world.close)
        self.addCleanup(check_no_check_record_calls, self, self.world)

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

    def test_waits_for_a_run_with_no_job_yet_and_then_merges(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        finished = {"status": "completed", "conclusion": "success"}
        self.world.update_state(
            extraRuns={head: [{"id": 900, "name": "deploy preview"}]},
            runSequences={"900": [{"status": "queued"}, {"status": "in_progress"}, finished]},
        )
        result = self.wait_and_merge(worktree)

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertEqual(len(self.list_calls(["pr", "merge"])), 1)

    def test_stops_waiting_on_a_failed_check_without_merging(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.set_check_sequence(head, [*[[RUNNING_CHECK]] * 4, [make_check(conclusion="failure")]])
        result = self.wait_and_merge(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("failure", result.stderr)
        self.assertEqual(self.list_calls(["pr", "merge"]), [])

    def test_leaves_a_moved_base_out_of_a_head_whose_checks_failed(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.set_checks(head, [make_check(conclusion="failure")])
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

    def test_waits_for_githubs_merge_state_after_the_checks_pass(self) -> None:
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        self.world.update_state(mergeStateSequences={"1": [UNSTABLE, BLOCKED, UNKNOWN, CLEAN]})
        result = self.wait_and_merge(worktree)

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)

    def test_a_check_outside_github_actions_that_never_passes_ends_with_the_wait(self) -> None:
        worktree, head = self.make_task(1, "task-a", "a.txt")
        self.world.update_state(foreignChecks={head: [{"name": "deploy", "state": "pending"}]})
        result = self.wait_and_merge(worktree, *SHORT_WAIT)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("outside GitHub Actions", result.stderr)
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

    def test_leaves_a_head_github_reports_behind_to_the_session(self) -> None:
        """While the head is behind, GitHub's merge state says nothing about checks from outside GitHub Actions, so
        the base is not brought in on that state."""
        worktree, _ = self.make_task(1, "task-a", "a.txt")
        self.world.push_base_commit("other.txt", "other\n")
        self.world.update_state(mergeStateSequences={"1": ["BEHIND"]})
        result = self.wait_and_merge(worktree)

        self.assertEqual(result.returncode, EXIT_NOT_READY)
        self.assertIn("behind the base", result.stderr)
        self.assertEqual(self.list_calls(UPDATE_BRANCH_CALL), [])
        self.assertEqual(self.list_calls(["pr", "merge"]), [])

    def test_stops_before_waiting_on_a_head_that_turns_back_an_earlier_change_unless_its_body_says_so(self) -> None:
        self.world.push_base_commit(TASKS_FILE, OLD_TASKS)
        fix = self.world.push_base_commit(TASKS_FILE, NEW_TASKS)
        self.world.git(self.world.original, "fetch", "-q", "origin")
        worktree = self.world.add_worktree("task-a")
        self.world.commit_file(worktree, TASKS_FILE, OLD_TASKS, "Feat: carry over deferred work")
        self.world.open_pull_request(1, "task-a", worktree)
        stopped = self.wait_and_merge(worktree)
        calls_after_stop = self.world.list_gh_calls()
        state = self.world.load_state()
        state["pulls"]["1"]["body"] = f"Reverts {fix[:7]}: the task is open again."
        self.world.save_state(state)
        merged = self.wait_and_merge(worktree)

        self.assertEqual(stopped.returncode, EXIT_NOT_READY)
        self.assertIn(f"turns line 3 of {TASKS_FILE} back to the text before {fix[:12]}", stopped.stderr)
        self.assertIn("git cherry-pick", stopped.stderr)
        self.assertFalse([call for call in calls_after_stop if call[:2] in (["pr", "merge"], ["pr", "checks"])])
        self.assertEqual(merged.returncode, EXIT_MERGED, merged.stderr)

    def test_a_merge_without_waiting_also_stops_on_a_head_that_turns_back_an_earlier_change(self) -> None:
        self.world.push_base_commit(TASKS_FILE, OLD_TASKS)
        self.world.push_base_commit(TASKS_FILE, NEW_TASKS)
        self.world.git(self.world.original, "fetch", "-q", "origin")
        worktree = self.world.add_worktree("task-a")
        self.world.commit_file(worktree, TASKS_FILE, OLD_TASKS, "Feat: carry over deferred work")
        self.world.open_pull_request(1, "task-a", worktree)
        stopped = self.world.run_script("pr-merge", [], worktree)

        self.assertEqual(stopped.returncode, EXIT_NOT_READY)
        self.assertIn("gh pr edit 1 --body-file", stopped.stderr)
        self.assertEqual(self.list_calls(["pr", "merge"]), [])

    def test_automatic_deletion_leaves_the_task_branch_where_it_was_and_cleanup_and_the_sweep_find_it(self) -> None:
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
        self.assertEqual(self.world.git(worktree, "rev-parse", "HEAD"), head)
        self.assertEqual(self.world.git(self.world.remote, "branch", "--list", "task-a"), "")
        self.assertIn("GitHub deleted task-a after the merge.", result.stdout)
        self.assertIn("Deleted task-old (merged)", result.stdout)
        self.assertEqual(self.world.git(self.world.original, "branch", "--list", "task-old"), "")
        cleanup = self.world.run_script("worktree-cleanup", [str(worktree)], self.world.root)

        self.assertEqual(cleanup.returncode, EXIT_MERGED, cleanup.stderr)
        self.assertFalse(worktree.exists())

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
        clock = SleepClock()
        result = merge_on_test_time(
            self, self.world, worktree, clock, "--wait", "--wait-minutes", "1", "--poll-seconds", "5"
        )

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertIn("already merged", result.stdout)
        self.assertLess(clock.slept_seconds, 30)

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


class HeadBranchReportTest(unittest.TestCase):
    """Which readings of GitHub's automatic deletion hand a follow-up on, and that a failed look at the branch does not."""

    def report(self, setting: Any, branch_look: Any = False) -> tuple[list[str], str]:
        pull_request = make_pull_request([PASSED_CHECK], "MERGED")
        answers = [setting, branch_look]

        def answer(arguments: Sequence[str]) -> str:
            value = answers.pop(0)

            if isinstance(value, Exception):
                raise value
            else:
                return "refs/heads/task-a" if value is True else ("" if value is False else str(value))

        output = io.StringIO()
        with (
            mock.patch.object(pr_merge, "run_required", side_effect=answer),
            mock.patch.object(pr_merge, "record_kept_branches") as record,
            contextlib.redirect_stdout(output),
        ):
            pr_merge.report_head_branch(Path("."), pull_request)
        return [call.args[2] for call in record.call_args_list], output.getvalue()

    def test_an_empty_reading_is_handed_on_as_hidden(self) -> None:
        reasons, _ = self.report("")

        self.assertEqual(reasons, [pr_merge.AUTO_DELETE_HIDDEN_WORDS])

    def test_a_failed_reading_is_handed_on_as_unread(self) -> None:
        reasons, output = self.report(pr_merge.CommandError("gh failed"))

        self.assertEqual(reasons, [pr_merge.AUTO_DELETE_UNREAD_WORDS])
        self.assertIn("Could not read whether GitHub keeps task-a", output)

    def test_a_failed_look_at_the_branch_while_the_setting_is_on_hands_nothing_on(self) -> None:
        reasons, output = self.report("true", pr_merge.CommandError("ls-remote failed"))

        self.assertEqual(reasons, [])
        self.assertIn("could not be read", output)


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
    """A required check GitHub cancelled because no hosted runner took it is re-run up to three times (user decision,
    2026-12-01; widened from once on 2026-12-15)."""

    def setUp(self) -> None:
        self.world = WorkflowWorld(POLICY)
        self.addCleanup(self.world.close)
        self.addCleanup(check_only_annotation_calls, self, self.world)
        self.push_workflow()
        self.worktree, self.head = open_task(self.world, 1, "task-a", "a.txt")
        self.world.update_state(checksReadable=True)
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
        self.world.set_checks(head, [{**CANCELLED_CHECK, **job}])
        self.world.update_state(
            annotations={str(JOB_ID): [UNACQUIRED_ANNOTATION]},
            runs={
                str(RUN_ID): {
                    "id": RUN_ID,
                    "run_attempt": 1,
                    "head_sha": head,
                    "path": CHECKS_WORKFLOW,
                    "event": "pull_request",
                }
            },
            afterRerun={"jobs": [[RERUN_RUNNING], [RERUN_RUNNING], [RERUN_PASSED]]},
        )

    def wait_and_merge(self, *arguments: str) -> Any:
        return merge_on_test_time(self, self.world, self.worktree, SleepClock(), *RERUN_WAIT_ON_TEST_TIME, *arguments)

    def start_merge_with_short_pauses(self) -> subprocess.Popen[str]:
        """pr-merge as a process of its own, whose pauses before re-runs last a second at most, since two processes
        cannot share one test clock."""
        return subprocess.Popen(
            [sys.executable, "-c", SHORT_PAUSE_PROGRAM, str(Path(__file__).parent), *FAST_WAIT],
            cwd=self.worktree,
            env=self.world.environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            start_new_session=True,
        )

    def list_reruns(self) -> list[list[str]]:
        return [call for call in self.world.list_gh_calls() if call[:2] == ["api", RERUN_CALL_PATH]]

    def list_all_reruns(self) -> list[list[str]]:
        return [call for call in self.world.list_gh_calls() if call[:1] == ["api"] and call[1].endswith("/rerun")]

    def record_reruns(self, *conclusions: str) -> list[int]:
        """GitHub's records of re-runs whose new attempts end as given, a cancelled one before any runner took it."""
        job_ids = [NEW_JOB_ID + index for index in range(len(conclusions))]
        reruns = [
            {"jobs": [[make_check(id=job_id, run_id=RUN_ID, status="in_progress", conclusion=None)], [ended]]}
            for job_id, ended in zip(job_ids, map(make_ended_job, job_ids, conclusions))
        ]
        annotations = {str(job_id): [UNACQUIRED_ANNOTATION] for job_id in [JOB_ID, *job_ids]}

        self.world.update_state(afterReruns=reruns, annotations=annotations)
        return job_ids

    def read_rerun_record(self) -> Any:
        return json.loads((self.world.original / ".git" / "pr-merge-reruns.json").read_text(encoding="utf-8"))

    def list_calls_after(self, call: list[str], prefix: list[str]) -> list[list[str]]:
        calls = self.world.list_gh_calls()

        return [later for later in calls[calls.index(call) + 1 :] if later[: len(prefix)] == prefix]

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

    def test_a_check_cancelled_again_is_rerun_on_its_latest_attempt_until_it_passes(self) -> None:
        job_ids = self.record_reruns("cancelled", "cancelled", "success")
        result = self.wait_and_merge()

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertEqual(self.list_all_reruns(), [make_rerun_call(JOB_ID), *map(make_rerun_call, job_ids[:2])])
        self.assertEqual(
            self.read_rerun_record(), [f"{self.head} checks", f"{self.head} checks #2", f"{self.head} checks #3"]
        )

    def test_a_check_cancelled_after_its_third_rerun_is_left_to_the_session(self) -> None:
        self.record_reruns("cancelled", "cancelled", "cancelled")
        result = self.wait_and_merge()

        self.assertEqual(result.returncode, EXIT_NOT_READY, result.stderr)
        self.assertEqual(len(self.list_all_reruns()), pr_merge.MAX_RERUNS)
        self.assertIn("re-run 3 times already", result.stdout + result.stderr)
        self.assertIn("is cancelled", result.stderr)

    def test_a_rerun_attempt_a_runner_took_before_its_cancel_is_not_rerun_again(self) -> None:
        job_id = NEW_JOB_ID
        timed_out = {**make_unacquired_job(job_id, RUN_ID), "runner_id": 7, "steps": [{"name": "Set up job"}]}

        self.world.update_state(
            afterReruns=[
                {"jobs": [[make_check(id=job_id, run_id=RUN_ID, status="in_progress", conclusion=None)], [timed_out]]}
            ],
            annotations={str(JOB_ID): [UNACQUIRED_ANNOTATION], str(job_id): [UNACQUIRED_ANNOTATION]},
        )
        result = self.wait_and_merge()

        self.assertEqual(result.returncode, EXIT_NOT_READY, result.stderr)
        self.assertEqual(len(self.list_all_reruns()), 1)
        self.assertIn("a runner took it", result.stdout + result.stderr)

    def test_an_attempt_started_elsewhere_during_the_pause_is_waited_for_and_merged(self) -> None:
        self.world.update_state(
            checkSequences={self.head: [[CANCELLED_CHECK], [CANCELLED_CHECK], [RERUN_RUNNING], [RERUN_PASSED]]}
        )
        result = self.wait_and_merge()

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertEqual(self.list_all_reruns(), [])
        self.assertIn("changed while waiting", result.stdout)

    def test_a_check_that_ended_otherwise_after_a_rerun_is_not_rerun_again(self) -> None:
        self.record_reruns("failure")
        result = self.wait_and_merge()

        self.assertEqual(result.returncode, EXIT_NOT_READY, result.stderr)
        self.assertEqual(len(self.list_all_reruns()), 1)

    def test_a_cancel_without_the_runner_annotation_is_left_to_the_session(self) -> None:
        self.world.update_state(annotations={str(JOB_ID): []})
        self.assert_not_rerun(self.wait_and_merge(), "did not note")

    def test_a_job_that_ran_steps_or_got_a_runner_is_left_to_the_session(self) -> None:
        for job in ({"steps": [{"name": "Set up job"}]}, {"runner_id": 7}):
            with self.subTest(job):
                self.record_cancelled_run(self.head, **job)
                self.assert_not_rerun(self.wait_and_merge(), "a runner took it")

    def test_a_job_record_without_its_steps_is_left_to_the_session(self) -> None:
        self.record_cancelled_run(self.head, steps=None)
        self.assert_not_rerun(self.wait_and_merge(), "does not show whether it ran a step")

    def test_a_job_record_that_does_not_match_the_check_is_left_to_the_session(self) -> None:
        self.record_cancelled_run(self.head, check_run_url="https://api.github.com/repos/owner/repo/check-runs/1")
        self.assert_not_rerun(self.wait_and_merge(), "does not match the check")

    def test_a_key_that_cannot_read_githubs_note_is_left_to_the_session(self) -> None:
        self.world.update_state(checksReadable=False)
        self.assert_not_rerun(self.wait_and_merge(), "a fine-grained GitHub key cannot read GitHub's note")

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
        self.assertIn("the wait ends before the 120-second pause", after_wait.stdout + after_wait.stderr)
        self.assertEqual(self.list_reruns(), [])

    def test_a_lost_answer_is_not_asked_again_and_its_attempt_is_followed(self) -> None:
        """GitHub started the re-run but its answer was lost: the wait follows that attempt and asks nothing more."""
        self.world.update_state(rerunAnswer="lost")
        result = self.wait_and_merge()

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertIn("may or may not have started", result.stdout)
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
            afterUpdateChecks=[[make_unacquired_job(JOB_ID + 1, RUN_ID + 1)]],
            afterUpdateCancel={"runId": RUN_ID + 1, "jobId": JOB_ID + 1},
            afterRerun={"jobs": [[make_check(id=NEW_JOB_ID, run_id=RUN_ID + 1)]]},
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
        self.world.update_state(afterRerun={"jobs": [[CANCELLED_CHECK]]})
        result = merge_on_test_time(self, self.world, self.worktree, SleepClock(), *WAIT_ON_TEST_TIME)
        reruns = self.list_reruns()

        self.assertEqual(result.returncode, EXIT_NOT_READY, result.stderr)
        self.assertEqual(len(reruns), 1)
        self.assertIn("not confirmed", result.stdout)
        self.assertTrue(self.list_calls_after(reruns[0], PR_VIEW_CALL), "the wait never looked for the new attempt")

    def test_two_same_name_runs_on_the_head_are_not_rerun(self) -> None:
        self.world.update_state(earlierJobs={self.head: [{**CANCELLED_CHECK, "id": JOB_ID - 5}]})
        self.assert_not_rerun(self.wait_and_merge(), "2 runs on this commit")

    def test_odd_annotations_are_not_trusted(self) -> None:
        with mock.patch.object(pr_merge, "read_json", return_value={"message": UNACQUIRED_ANNOTATION["message"]}):
            with self.assertRaises(pr_merge.CommandError):
                pr_merge.list_annotation_problems(JOB_ID)

    def test_nothing_is_sent_once_the_wait_ends_during_the_checks(self) -> None:
        check = pr_merge.CancelledCheck(name="checks", job_id=JOB_ID, run_id=RUN_ID, attempt=1)
        ended = pr_merge.WaitLimit(deadline=time.monotonic() - 1, poll_seconds=0.05)

        with mock.patch.object(pr_merge, "run_required") as run, contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(pr_merge.send_rerun(self.worktree, self.head, check, ended))
        run.assert_not_called()

    def test_passed_checks_read_nothing_for_a_rerun(self) -> None:
        self.world.set_checks(self.head, [PASSED_CHECK])
        result = self.wait_and_merge()
        rerun_words = ("actions/jobs/", f"actions/runs/{RUN_ID}", "actions/runners", "contents/")
        rerun_calls = [
            call
            for call in self.world.list_gh_calls()
            if call[0] == "api"
            and any(word in call[1] for word in rerun_words)
            and not call[1].endswith("per_page=100")
        ]

        self.assertEqual(result.returncode, EXIT_MERGED, result.stderr)
        self.assertEqual(rerun_calls + list_check_record_calls(self.world), [])

    def test_two_waiting_merges_of_one_pull_request_ask_once(self) -> None:
        processes = [self.start_merge_with_short_pauses() for _ in range(2)]
        outcomes = [(process.wait(timeout=120), *process.communicate()) for process in processes]

        self.assertIn(EXIT_MERGED, [code for code, _, _ in outcomes], outcomes)
        self.assertEqual(len(self.list_reruns()), 1)

    def test_the_held_lock_of_a_base_update_does_not_block_the_rerun(self) -> None:
        """bring_in_base waits again inside the lock, so its re-run takes no second lock and still asks once."""
        limit = pr_merge.WaitLimit(deadline=time.monotonic() + 30, poll_seconds=0.05)

        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.worktree)
        with (
            mock.patch.dict(os.environ, self.world.environment),
            mock.patch.object(pr_merge, "RERUN_DELAY_SECONDS", SHORT_RERUN_PAUSES),
            self.world.answer_gh_in_process(),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            with integration_lock.hold_integration_lock(self.world.original / ".git", 1, lambda: None):
                finished = pr_merge.wait_for_checks_in_lock(self.worktree, 1, limit)
        self.assertEqual(len(self.list_reruns()), 1)
        self.assertEqual(finished.checks[0]["conclusion"], "success")


class RerunGateTest(unittest.TestCase):
    """When a cancelled check pauses before its re-run, what ends the pause, and what stops the re-run."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.check = pr_merge.CancelledCheck(name="checks", job_id=JOB_ID, run_id=RUN_ID, attempt=1)
        self.clock = SleepClock()
        self.waiting = make_pull_request([CANCELLED_CHECK], "OPEN")
        clock = mock.patch.object(pr_merge, "time", self.clock)

        clock.start()
        self.addCleanup(clock.stop)

    def make_limit(self, seconds: float) -> Any:
        return pr_merge.WaitLimit(deadline=self.clock.monotonic() + seconds, poll_seconds=GATE_POLL_SECONDS)

    def recover(self, pull_request: Any, required: list[str], found: list[Any]) -> tuple[Any, str]:
        stderr = io.StringIO()

        with (
            mock.patch.object(pr_merge, "find_unacquired_check", side_effect=found) as find,
            mock.patch.object(pr_merge, "pause_and_rerun") as pause,
            contextlib.redirect_stderr(stderr),
        ):
            recovery = pr_merge.recover_unacquired_checks(
                self.root, pull_request, required, self.make_limit(600), False
            )
        self.assertFalse(recovery.waits_again)
        pause.assert_not_called()
        return find, stderr.getvalue()

    def test_another_check_that_did_not_pass_stops_the_rerun(self) -> None:
        cases = {
            "required failed": ([make_check(name="checks-linux", conclusion="failure")], ["checks", "checks-linux"]),
            "required running": (
                [make_check(name="checks-linux", status="in_progress", conclusion=None)],
                ["checks", "checks-linux"],
            ),
            "required missing": ([], ["checks", "checks-linux"]),
            "other job failed": ([make_check(name="checks-macos-intel", conclusion="failure")], ["checks"]),
        }

        for name, (others, required) in cases.items():
            with self.subTest(name):
                find, stderr = self.recover(make_pull_request([CANCELLED_CHECK, *others], "OPEN"), required, [])

                find.assert_not_called()
                self.assertIn("did not pass", stderr)

    def test_a_draft_or_conflicting_pull_request_reads_nothing_for_a_rerun(self) -> None:
        cases = {
            "draft": replace(self.waiting, is_draft=True),
            "conflict": make_pull_request([CANCELLED_CHECK], "OPEN", mergeable=CONFLICTING),
        }

        for name, pull_request in cases.items():
            with self.subTest(name):
                find, stderr = self.recover(pull_request, ["checks"], [])

                find.assert_not_called()
                self.assertEqual(stderr, "")

    def test_another_job_still_running_does_not_stop_the_rerun(self) -> None:
        running = make_check(name="checks-macos-intel", status="in_progress", conclusion=None)
        pull_request = make_pull_request([CANCELLED_CHECK, running], "OPEN")

        self.assertEqual(pr_merge.list_unpassed_names(pull_request, ["checks"], ["checks"]), [])

    def test_one_cancelled_check_it_cannot_vouch_for_stops_every_rerun(self) -> None:
        lint = make_check(name="lint", conclusion="cancelled")

        self.recover(make_pull_request([CANCELLED_CHECK, lint], "OPEN"), ["checks", "lint"], [self.check, None])

    def judge_before_pause(self, judgment: workflow_rerun.RerunJudgment) -> tuple[Any, Any, str]:
        stderr = io.StringIO()

        with (
            mock.patch.object(pr_merge, "find_unacquired_check", return_value=self.check),
            mock.patch.object(pr_merge, "judge_rerun", return_value=judgment) as judge,
            mock.patch.object(pr_merge, "pause_and_rerun") as pause,
            mock.patch.object(pr_merge, "view_pull_request", return_value=self.waiting),
            contextlib.redirect_stderr(stderr),
        ):
            pr_merge.recover_unacquired_checks(self.root, self.waiting, ["checks"], self.make_limit(600), False)
        return judge, pause, stderr.getvalue()

    def test_a_workflow_it_cannot_vouch_for_refuses_the_rerun_before_the_pause(self) -> None:
        reason = "deploy.yml: it starts on workflow_run"
        judge, pause, stderr = self.judge_before_pause(workflow_rerun.RerunJudgment(False, (reason,)))

        judge.assert_called_once()
        pause.assert_not_called()
        self.assertEqual(self.clock.slept_seconds, 0)
        self.assertIn(reason, stderr)

    def test_a_refusal_before_the_pause_follows_a_head_that_moved_meanwhile(self) -> None:
        moved = make_pull_request([CANCELLED_CHECK], "OPEN", head="other")
        refusal = workflow_rerun.RerunJudgment(False, ("deploy.yml: it starts on workflow_run",))

        with (
            mock.patch.object(pr_merge, "find_unacquired_check", return_value=self.check),
            mock.patch.object(pr_merge, "judge_rerun", return_value=refusal),
            mock.patch.object(pr_merge, "view_pull_request", return_value=moved),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            recovery = pr_merge.recover_unacquired_checks(
                self.root, self.waiting, ["checks"], self.make_limit(600), False
            )
        self.assertTrue(recovery.waits_again)
        self.assertEqual(recovery.pull_request, moved)

    def test_workflows_it_vouches_for_go_on_to_the_pause(self) -> None:
        judge, pause, _ = self.judge_before_pause(workflow_rerun.RerunJudgment(True, ()))

        judge.assert_called_once_with(str(RUN_ID), self.root, mock.ANY)
        pause.assert_called_once()

    def test_a_wait_too_short_for_the_pause_judges_nothing(self) -> None:
        with (
            mock.patch.object(pr_merge, "find_unacquired_check", return_value=self.check),
            mock.patch.object(pr_merge, "judge_rerun") as judge,
            mock.patch.object(pr_merge, "pause_and_rerun") as pause,
        ):
            pr_merge.recover_unacquired_checks(self.root, self.waiting, ["checks"], self.make_limit(60), False)
        judge.assert_not_called()
        pause.assert_called_once()

    def test_two_cancelled_checks_of_one_run_are_left_to_the_session(self) -> None:
        lint = make_check(name="lint", conclusion="cancelled")
        other = replace(self.check, name="lint", job_id=JOB_ID + 2)
        _, stderr = self.recover(
            make_pull_request([CANCELLED_CHECK, lint], "OPEN"), ["checks", "lint"], [self.check, other]
        )

        self.assertIn(f"belong to workflow run {RUN_ID}", stderr)

    def pause_and_rerun(self, check: Any, seconds: float, reads: list[Any]) -> tuple[Any, Any]:
        with (
            mock.patch.object(pr_merge, "view_pull_request", side_effect=reads),
            mock.patch.object(pr_merge, "request_reruns", return_value=[]) as request,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            recovery = pr_merge.pause_and_rerun(
                self.root, self.waiting, [check], ["checks"], self.make_limit(seconds), False
            )
        return recovery, request

    def test_it_pauses_longer_before_each_later_attempt(self) -> None:
        for attempt, seconds in enumerate(pr_merge.RERUN_DELAY_SECONDS, start=1):
            with self.subTest(attempt):
                started = self.clock.slept_seconds
                _, request = self.pause_and_rerun(replace(self.check, attempt=attempt), 3600, [self.waiting] * 200)

                self.assertEqual(self.clock.slept_seconds - started, seconds)
                request.assert_called_once()

    def test_an_attempt_someone_else_started_ends_the_pause_without_a_request(self) -> None:
        started = make_pull_request([RERUN_RUNNING], "OPEN")
        recovery, request = self.pause_and_rerun(self.check, 3600, [self.waiting, started])

        request.assert_not_called()
        self.assertTrue(recovery.waits_again)
        self.assertEqual(recovery.pull_request, started)
        self.assertEqual(self.clock.slept_seconds, 10)

    def test_a_conflict_or_closing_ends_the_pause_and_the_wait(self) -> None:
        cases = {
            "conflict": make_pull_request([CANCELLED_CHECK], "OPEN", mergeable=CONFLICTING),
            "closed": make_pull_request([CANCELLED_CHECK], "CLOSED"),
        }

        for name, changed in cases.items():
            with self.subTest(name):
                recovery, request = self.pause_and_rerun(self.check, 3600, [changed])

                request.assert_not_called()
                self.assertFalse(recovery.waits_again)
                self.assertEqual(recovery.pull_request, changed)

    def test_another_job_that_fails_during_the_pause_ends_it_without_a_request(self) -> None:
        running = make_check(name="checks-macos-intel", status="in_progress", conclusion=None)
        failed_job = make_check(name="checks-macos-intel", conclusion="failure")
        failed = make_pull_request([CANCELLED_CHECK, failed_job], "OPEN")

        self.waiting = make_pull_request([CANCELLED_CHECK, running], "OPEN")
        recovery, request = self.pause_and_rerun(self.check, 3600, [self.waiting, failed])

        request.assert_not_called()
        self.assertEqual(recovery.pull_request, failed)

    def test_a_change_seen_after_the_lock_wait_holds_back_the_request(self) -> None:
        failed = make_pull_request([CANCELLED_CHECK, make_check(name="lint", conclusion="failure")], "OPEN")
        cases = {"draft": replace(self.waiting, is_draft=True), "another check failed": failed}

        for name, current in cases.items():
            with self.subTest(name):
                with (
                    mock.patch.object(pr_merge, "view_pull_request", return_value=current),
                    mock.patch.object(pr_merge, "read_rerun_record", return_value=[]),
                    mock.patch.object(pr_merge, "list_rerun_problems") as judge,
                ):
                    problems = pr_merge.list_request_problems(
                        self.root, self.waiting, [self.check], ["checks"], self.make_limit(600)
                    )
                judge.assert_not_called()
                self.assertEqual(problems, [pr_merge.LOCK_WAIT_CHANGE])

    def test_a_held_back_request_follows_a_new_head(self) -> None:
        moved = make_pull_request([CANCELLED_CHECK], "OPEN", head="other")

        with mock.patch.object(pr_merge, "view_pull_request", return_value=moved):
            recovery = pr_merge.read_recovery_after_refusal(self.waiting, ["checks"])
        self.assertTrue(recovery.waits_again)
        self.assertEqual(recovery.pull_request, moved)

    def test_a_held_back_request_follows_the_attempt_that_held_it_back(self) -> None:
        started = make_pull_request([RERUN_RUNNING], "OPEN")
        pause_polls = int(pr_merge.RERUN_DELAY_SECONDS[0] / GATE_POLL_SECONDS)
        recovery, request = self.pause_and_rerun(self.check, 3600, [self.waiting] * pause_polls + [started])

        request.assert_called_once()
        self.assertTrue(recovery.waits_again)
        self.assertEqual(recovery.pull_request, started)

    def test_nothing_is_rerun_when_the_wait_ends_before_the_pause(self) -> None:
        recovery, request = self.pause_and_rerun(self.check, 10, [])

        request.assert_not_called()
        self.assertFalse(recovery.waits_again)
        self.assertEqual(self.clock.slept_seconds, 0)

    def test_attempts_are_read_oldest_first(self) -> None:
        jobs = [make_job(2, run_attempt=2), make_job(1)]

        with mock.patch.object(pr_merge, "read_head_records", return_value=mock.Mock(jobs=jobs)):
            self.assertEqual([job["id"] for job in pr_merge.read_named_jobs(HEAD_COMMIT, "checks")], [1, 2])

    def test_the_first_attempt_keeps_the_record_key_of_the_single_rerun(self) -> None:
        self.assertEqual(pr_merge.make_rerun_key("abc", "checks", 1), "abc checks")
        self.assertEqual(pr_merge.make_rerun_key("abc", "checks", 2), "abc checks #2")


class AttemptStateTest(unittest.TestCase):
    """How the wait after a re-run reads the head's GitHub Actions jobs."""

    def setUp(self) -> None:
        self.check = pr_merge.CancelledCheck(name="checks", job_id=JOB_ID, run_id=RUN_ID, attempt=1)
        self.waiting = make_pull_request([CANCELLED_CHECK], "OPEN")

    def read_state(self, current: Any) -> Any:
        with mock.patch.object(pr_merge, "view_pull_request", return_value=current):
            return pr_merge.read_attempt_state(self.waiting, [self.check])[1]

    def test_outcomes(self) -> None:
        moved = make_pull_request([RERUN_RUNNING], "OPEN", head="other")
        cases = {
            "new attempt": (make_pull_request([RERUN_RUNNING], "OPEN"), pr_merge.AttemptWait.NEW_ATTEMPT),
            "same job": (make_pull_request([CANCELLED_CHECK], "OPEN"), None),
            "no jobs": (make_pull_request([], "OPEN"), None),
            "two entries": (make_pull_request([RERUN_RUNNING, CANCELLED_CHECK], "OPEN"), None),
            "another run": (make_pull_request([make_check(id=NEW_JOB_ID, run_id=RUN_ID + 1)], "OPEN"), None),
            "closed": (make_pull_request([RERUN_RUNNING], "CLOSED"), pr_merge.AttemptWait.CLOSED),
            "head moved": (moved, pr_merge.AttemptWait.HEAD_MOVED),
        }

        for name, (current, outcome) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.read_state(current), outcome)

    def test_every_rerun_check_must_show_its_new_attempt(self) -> None:
        other = pr_merge.CancelledCheck(name="lint", job_id=JOB_ID + 2, run_id=RUN_ID, attempt=1)
        lint_old = make_check(name="lint", id=JOB_ID + 2, run_id=RUN_ID, conclusion="cancelled")
        current = make_pull_request([RERUN_RUNNING, lint_old], "OPEN")

        with mock.patch.object(pr_merge, "view_pull_request", return_value=current):
            self.assertIsNone(pr_merge.read_attempt_state(self.waiting, [self.check, other])[1])

    def test_an_attempt_that_never_shows_stops_the_wait_unless_the_head_moved(self) -> None:
        moved = make_pull_request([CANCELLED_CHECK], "OPEN", head="other")
        cases = {
            pr_merge.AttemptWait.READ_FAILED: (self.waiting, False),
            pr_merge.AttemptWait.DEADLINE: (self.waiting, False),
            pr_merge.AttemptWait.CLOSED: (make_pull_request([CANCELLED_CHECK], "CLOSED"), False),
            pr_merge.AttemptWait.HEAD_MOVED: (moved, True),
        }
        limit = pr_merge.WaitLimit(deadline=time.monotonic() + 600, poll_seconds=GATE_POLL_SECONDS)

        for outcome, (current, waits_again) in cases.items():
            with self.subTest(outcome.name):
                with (
                    mock.patch.object(pr_merge, "wait_for_new_attempts", return_value=(outcome, current)),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    recovery = pr_merge.wait_after_rerun(self.waiting, [self.check], ["checks"], limit)
                self.assertEqual(recovery.waits_again, waits_again)
                self.assertEqual(recovery.pull_request, current)

    def test_a_failed_read_ends_the_wait(self) -> None:
        with mock.patch.object(pr_merge, "view_pull_request", side_effect=pr_merge.CommandError("down")):
            self.assertEqual(pr_merge.read_attempt_state(self.waiting, [self.check])[1], pr_merge.AttemptWait.READ_FAILED)


class SharedRunnerTest(unittest.TestCase):
    def test_a_command_past_its_limit_is_stopped_and_says_so(self) -> None:
        with (
            mock.patch.object(integration_commands, "COMMAND_TIMEOUT_SECONDS", 0.5),
            self.assertRaises(integration_commands.CommandStoppedError) as raised,
        ):
            integration_commands.run_command(["sleep", "5"])
        self.assertIn("got no answer within 0.5 seconds, counting any time this computer slept", str(raised.exception))

    def test_a_command_stopped_by_a_signal_is_stopped(self) -> None:
        with self.assertRaises(integration_commands.CommandStoppedError) as raised:
            integration_commands.run_required(["sh", "-c", "echo partial >&2; kill -TERM $$"])
        self.assertIn("stopped before it answered: partial", str(raised.exception))

    def test_a_silent_failure_names_its_exit_code(self) -> None:
        with self.assertRaises(integration_commands.CommandError) as raised:
            integration_commands.run_required(["sh", "-c", "exit 3"])
        self.assertNotIsInstance(raised.exception, integration_commands.CommandStoppedError)
        self.assertIn("exit 3 with no message", str(raised.exception))

    def test_a_command_that_cannot_start_is_a_start_error(self) -> None:
        with self.assertRaises(integration_commands.CommandStartError):
            integration_commands.run_command(["/no/such/program"])

    def test_output_that_is_not_text_says_so(self) -> None:
        with self.assertRaises(integration_commands.CommandError) as raised:
            integration_commands.run_command(["printf", "\\377"])
        self.assertNotIsInstance(raised.exception, integration_commands.CommandStartError)
        self.assertIn("wrote output that is not utf-8", str(raised.exception))


class RerunStartTest(unittest.TestCase):
    def test_a_rerun_request_that_could_not_start_leaves_no_record(self) -> None:
        folder = tempfile.TemporaryDirectory()
        root = Path(folder.name)
        check = pr_merge.CancelledCheck(name="checks", job_id=1, run_id=2, attempt=1)
        limit = pr_merge.WaitLimit(deadline=time.monotonic() + 60, poll_seconds=1)
        not_started = integration_commands.CommandStartError("`gh api` could not run")
        output = io.StringIO()

        self.addCleanup(folder.cleanup)
        subprocess.run(["git", "init", "--quiet", str(root)], check=True)
        pr_merge.save_rerun_record(root, EARLIER_RERUN)
        with mock.patch.object(pr_merge, "run_required", side_effect=not_started), contextlib.redirect_stdout(output):
            self.assertFalse(pr_merge.send_rerun(root, "a" * 40, check, limit))
        self.assertIn("could not start", output.getvalue())
        self.assertNotIn("may or may not have started", output.getvalue())
        self.assertEqual(pr_merge.read_rerun_record(root), [EARLIER_RERUN])


class MergeMessageTest(unittest.TestCase):
    pull_request = types.SimpleNamespace(
        number=7,
        url="https://github.com/o/r/pull/7",
        head_commit="a" * 40,
        base="main",
        state="MERGED",
        merge_commit="b" * 40,
    )

    def test_a_stopped_merge_command_says_the_merge_is_unknown(self) -> None:
        stopped = integration_commands.CommandStoppedError("`gh pr merge` got no answer")

        with (
            mock.patch.object(pr_merge, "run_required", side_effect=stopped),
            self.assertRaises(integration_commands.CommandStoppedError) as raised,
        ):
            pr_merge.send_merge(self.pull_request)
        self.assertIn("is not known; running this again reads", str(raised.exception))

    def test_a_merge_command_that_answered_a_failure_keeps_its_words(self) -> None:
        refused = integration_commands.CommandError("`gh pr merge` failed: head moved")

        with (
            mock.patch.object(pr_merge, "run_required", side_effect=refused),
            self.assertRaises(integration_commands.CommandError) as raised,
        ):
            pr_merge.send_merge(self.pull_request)
        self.assertNotIsInstance(raised.exception, integration_commands.CommandStoppedError)
        self.assertTrue(str(raised.exception).startswith("`gh pr merge` failed: head moved. "))
        self.assertIn("rather than GitHub refusing the merge, GitHub may have merged", str(raised.exception))

    def test_a_merge_command_that_could_not_start_keeps_its_error(self) -> None:
        not_started = integration_commands.CommandStartError("`gh pr merge` could not run: no gh")

        with (
            mock.patch.object(pr_merge, "run_required", side_effect=not_started),
            self.assertRaises(integration_commands.CommandStartError) as raised,
        ):
            pr_merge.send_merge(self.pull_request)
        self.assertIs(raised.exception, not_started)

    def test_a_failed_read_after_the_merge_command_says_it_was_accepted(self) -> None:
        failed = integration_commands.CommandStoppedError("`gh pr view` got no answer")

        with (
            mock.patch.object(pr_merge, "view_pull_request", side_effect=failed),
            self.assertRaises(integration_commands.CommandError) as raised,
        ):
            pr_merge.read_sent_merge(self.pull_request)
        self.assertIn("GitHub accepted the merge command", str(raised.exception))

    def test_a_failed_read_of_a_merged_base_says_it_is_merged(self) -> None:
        failed = integration_commands.CommandStoppedError("`git` got no answer")

        for name in ("git", "is_ancestor"):
            with (
                self.subTest(name=name),
                mock.patch.object(pr_merge, "git", return_value=""),
                mock.patch.object(pr_merge, name, side_effect=failed),
                self.assertRaises(integration_commands.CommandError) as raised,
            ):
                pr_merge.confirm_merge(Path(), self.pull_request)
            self.assertIn("as merged, but reading main from origin failed", str(raised.exception))
            self.assertIn("only finishes it and does not merge again", str(raised.exception))


class BranchSweepTest(unittest.TestCase):
    def test_the_sweep_runs_as_a_script_whose_group_is_ended_whole(self) -> None:
        finished = subprocess.CompletedProcess(["sweep"], 0, "", "")

        with (
            mock.patch.object(pr_merge, "run_script", return_value=finished) as run_script,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            pr_merge.run_branch_sweep(Path())
        run_script.assert_called_once()


if __name__ == "__main__":
    unittest.main()
