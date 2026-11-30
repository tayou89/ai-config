#!/usr/bin/env python3
"""pr-merge.py — merge a task's pull request one at a time, on fresh evidence only.

Usage:
    pr-merge.py [--wait [--wait-minutes N] [--poll-seconds N]] [<pull request number, URL, or branch>]

Run it in the task's worktree once its pull request is ready. It works only
in a repository whose .agent-workflow.json, as committed on the base branch,
names the pull-request mode, and the shell guard sends a plain
`gh pr merge` there to this script (user decision, 2026-11-13).

Without branch protection, which private repositories get only with a paid
plan, GitHub merges a pull request whatever its checks say. So this script
holds the repository's integration lock and, inside it, reads the policy
from the freshly fetched base branch and asks GitHub again whether the pull
request's head contains the current base branch and whether every required
check passed on that head, then squash-merges that exact head with
--match-head-commit. A second session merging at the same time waits for
the lock and then finds the base moved, so two changes never land untested
together. A missing, pending, cancelled, skipped, or neutral check is not a
pass.

The lock covers the sessions that share this clone. A merge on GitHub's
website or from another computer between the check and the merge is not
stopped; the script then warns that the merge landed on a base it did not
check. The checks run the pull request's own workflow and scripts, so a
pull request that changes them gets a warning to review that change.

After the merge it waits until the fetched base branch contains the merge
commit and fast-forwards the original checkout when that checkout is clean
and on the base branch, and it fast-forwards the task branch to the merged
head, fetched from the pull request's own ref since GitHub may have deleted
the branch, so the sweep and worktree-cleanup.py find it merged. It says
whether GitHub keeps merged head branches, then runs branch_sweep.py, which
deletes this computer's merged and idle empty branches that no session uses
and never fails the merge. Run again after an interruption: a pull request
already merged is only finished, never merged twice. It does not remove the
worktree; worktree-cleanup.py does that as its own step.

With --wait, run as one background command once the pull request is open
(user decision, 2026-11-17), it first waits, outside the lock, until every
required check on the head has finished. Inside the lock it then waits for
GitHub to work out whether the pull request merges cleanly, and when the
base moved meanwhile, the merge is clean, and every required check passed
on the current head, it asks GitHub's update-branch endpoint to merge the
base into the head (refused if the head moved), fetches that new head,
waits for its checks, and merges. Holding the lock through that second wait
queues this computer's merges, so a pull request brings in the base at most
once. A conflict, a failed check, or the end of the wait leaves the pull
request unmerged with the reasons printed; when the checks fail on the head
update-branch made, that head stays on GitHub and the task branch is behind
it until the session pulls it.

While --wait waits, a required check GitHub cancelled because no hosted runner
took it is re-run once (user decision, 2026-12-01): only when it is the one run
of that name on the head, its job never got a runner or ran a step, GitHub's
annotation says no hosted runner acquired it, and its run is on its first
attempt. Inside the integration lock it reads those again, has
workflow_rerun.py judge the workflows as they are then, and records the request
in the shared Git folder (pr-merge-reruns.json) before sending it, so the
sessions sharing this clone ask once per head and check, and a request whose
answer is lost is not sent again; another clone or computer is held back only
by GitHub's own records of the new attempt. Any other cancelled or failed check is left
for the merge step to report, as before.

Exit codes:
    0  merged, or already merged and now finished
    2  not ready to merge; the reasons are printed
    3  the repository records no guarded pull-request workflow, or its file is wrong
    4  a gh or git command failed
    5  another integration held the lock longer than this one waits
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections.abc import Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import quote

from integration_commands import (
    BRANCH_REF_PREFIX,
    EXIT_COMMAND_FAILED,
    EXIT_DONE,
    EXIT_LOCK_TIMEOUT,
    EXIT_NO_POLICY,
    EXIT_NOT_READY,
    PULL_HEAD_REF,
    REMOTE,
    REMOTE_REF_PREFIX,
    CommandError,
    NotReadyError,
    announce_wait,
    git,
    has_tracked_changes,
    is_ancestor,
    print_problems,
    read_current_branch,
    read_json,
    read_worktree_root,
    run_command,
    run_required,
)
from integration_lock import DEFAULT_WAIT_SECONDS, LockTimeoutError, hold_integration_lock
from workflow_policy import (
    NO_ORIGINAL_CHECKOUT_MESSAGE,
    POLICY_FILE,
    PolicyError,
    WorkflowMode,
    WorkflowPolicy,
    read_committed_policy,
    read_common_git_directory,
    read_original_checkout,
)
from workflow_rerun import judge_rerun

PULL_REQUEST_FIELDS = (
    "number,url,state,isDraft,mergeable,baseRefName,headRefName,headRefOid,statusCheckRollup,mergeCommit"
)
OPEN_STATE = "OPEN"
MERGED_STATE = "MERGED"
CONFLICTING = "CONFLICTING"
UNKNOWN_MERGEABLE = "UNKNOWN"
COMPLETED_STATUS = "COMPLETED"
SUCCESS = "SUCCESS"
CHECK_RUN_TYPE = "CheckRun"
GATE_PATHS = (POLICY_FILE, ".github/workflows/", ".githooks/", "scripts/check-commit.py")
CONFIRM_ATTEMPTS = 6
CONFIRM_DELAY_SECONDS = 2.0
MERGEABLE = "MERGEABLE"
PENDING_STATES = ("PENDING", "EXPECTED")
UPDATE_BRANCH_PATH = "repos/{{owner}}/{{repo}}/pulls/{number}/update-branch"
REPOSITORY_PATH = "repos/{owner}/{repo}"
AUTO_DELETE_FIELD = ".delete_branch_on_merge"
AUTO_DELETE_ON = "true"
SWEEP_SCRIPT = Path(__file__).resolve().with_name("branch_sweep.py")
SWEEP_LOCK_WAIT_SECONDS = 60.0
DEFAULT_WAIT_MINUTES = 60.0
DEFAULT_POLL_SECONDS = 30.0
SECONDS_PER_MINUTE = 60.0
CANCELLED_CONCLUSION = "CANCELLED"
CHECK_RUNS_PATH = "repos/{{owner}}/{{repo}}/commits/{head}/check-runs?check_name={name}&filter=all&per_page=100"
JOB_PATH = "repos/{{owner}}/{{repo}}/actions/jobs/{job}"
RUN_PATH = "repos/{{owner}}/{{repo}}/actions/runs/{run}"
ANNOTATIONS_PATH = "repos/{{owner}}/{{repo}}/check-runs/{job}/annotations?per_page=100"
RERUN_PATH = "repos/{{owner}}/{{repo}}/actions/jobs/{job}/rerun"
ACTIONS_APP = "github-actions"
CANCELLED_RUN_CONCLUSION = "cancelled"
FAILURE_LEVEL = "failure"
UNACQUIRED_MESSAGE = "was not acquired by Runner of type hosted"
NO_RUNNER = 0
FIRST_ATTEMPT = 1
JOB_URL = re.compile(r"/actions/runs/(\d+)/job/(\d+)$")
RERUN_JUDGMENT_SECONDS = 60.0
RERUN_LOCK_WAIT_SECONDS = 300.0
RERUN_RECORD_FILE = "pr-merge-reruns.json"
RUN_ID_FIELD = "run_id"
NOT_RERUN_HEADING = "Not re-running the cancelled checks"
WAIT_OVER = "the wait is over"
MAX_RERUN_RECORDS = 500
ENCODING = "utf-8"


@dataclass(frozen=True)
class MergeOptions:
    selector: str | None
    wait: bool
    wait_seconds: float
    poll_seconds: float


@dataclass(frozen=True)
class WaitLimit:
    """When a waiting run gives up, and how often it asks GitHub again until then."""

    deadline: float
    poll_seconds: float

    def has_time_left(self) -> bool:
        return time.monotonic() < self.deadline

    def read_seconds_left(self) -> float:
        return max(self.deadline - time.monotonic(), 0.0)


@dataclass(frozen=True)
class PullRequest:
    number: int
    url: str
    state: str
    is_draft: bool
    mergeable: str
    base: str
    head_branch: str
    head_commit: str
    checks: tuple[dict[str, Any], ...]
    merge_commit: str | None


@dataclass(frozen=True)
class MergeResult:
    pull_request: PullRequest
    merge_commit: str


@dataclass(frozen=True)
class CancelledCheck:
    """A required check GitHub cancelled for want of a runner, as the job that gets re-run."""

    name: str
    job_id: int
    run_id: int


class RerunRefusedError(Exception):
    """A cancelled check this script does not re-run, with the reasons."""

    def __init__(self, problems: Sequence[str]):
        super().__init__("; ".join(problems))
        self.problems = list(problems)


class AttemptWait(str, Enum):
    NEW_ATTEMPT = "the new attempt started"
    DEADLINE = "the wait ended first"
    CLOSED = "the pull request is no longer open"
    HEAD_MOVED = "the pull request's head moved"
    READ_FAILED = "GitHub could not be read"


def main(arguments: Sequence[str]) -> int:
    options = parse_options(arguments)
    limit = WaitLimit(time.monotonic() + options.wait_seconds, options.poll_seconds)

    try:
        root = read_worktree_root()
        number = view_pull_request(options.selector).number

        if options.wait:
            wait_for_checks(root, number, limit)
        lock_wait_seconds = read_lock_wait_seconds(options, limit)

        with hold_integration_lock(read_common_git_directory(root), lock_wait_seconds, announce_wait):
            pull_request = view_pull_request(str(number))
            ready = bring_in_base(root, pull_request, limit) if options.wait else pull_request
            result = merge_when_ready(root, ready)

            update_original_checkout(root, result.pull_request.base, result.merge_commit)
            update_task_branch(root, result.pull_request)
        print(f"Merged {result.pull_request.url} into {result.pull_request.base} as {result.merge_commit[:12]}.")
        report_head_branch(result.pull_request)
        run_branch_sweep(root)
        print("Remove the worktree with worktree-cleanup.py once nothing in it is still needed.")
        return EXIT_DONE
    except NotReadyError as error:
        print_problems("Not merged", error.problems)
        return EXIT_NOT_READY
    except PolicyError as error:
        print(f"Not merged: {error}", file=sys.stderr)
        return EXIT_NO_POLICY
    except CommandError as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return EXIT_COMMAND_FAILED
    except LockTimeoutError as error:
        print(f"Not merged: {error}", file=sys.stderr)
        return EXIT_LOCK_TIMEOUT


def parse_options(arguments: Sequence[str]) -> MergeOptions:
    parser = argparse.ArgumentParser(description="Merge a task's pull request one at a time, on fresh evidence only.")

    parser.add_argument("pull_request", nargs="?", help="number, URL, or branch; the current branch's when omitted")
    parser.add_argument(
        "--wait",
        action="store_true",
        help="wait for the required checks, bring in a moved base on GitHub when it merges cleanly, then merge",
    )
    parser.add_argument(
        "--wait-minutes",
        type=parse_positive_number,
        default=DEFAULT_WAIT_MINUTES,
        help="how long --wait waits",
    )
    parser.add_argument(
        "--poll-seconds",
        type=parse_positive_number,
        default=DEFAULT_POLL_SECONDS,
        help="how often --wait asks",
    )
    parsed = parser.parse_args(arguments)

    return MergeOptions(
        selector=parsed.pull_request,
        wait=parsed.wait,
        wait_seconds=parsed.wait_minutes * SECONDS_PER_MINUTE,
        poll_seconds=parsed.poll_seconds,
    )


def parse_positive_number(text: str) -> float:
    """A wait or poll time; zero would ask GitHub without pause and a negative one cannot be slept."""
    value = float(text)

    if value > 0:
        return value
    else:
        raise argparse.ArgumentTypeError(f"{text} is not a positive number")


def read_lock_wait_seconds(options: MergeOptions, limit: WaitLimit) -> float:
    """A waiting run waits for the lock as long as its wait has left, read once the wait outside the lock is over."""
    if options.wait:
        return max(limit.read_seconds_left(), DEFAULT_WAIT_SECONDS)
    else:
        return DEFAULT_WAIT_SECONDS


def view_pull_request(selector: str | None) -> PullRequest:
    selection = [selector] if selector else []
    data = read_json(["gh", "pr", "view", *selection, "--json", PULL_REQUEST_FIELDS])

    try:
        merge_commit = data.get("mergeCommit") or {}

        return PullRequest(
            number=int(data["number"]),
            url=str(data["url"]),
            state=str(data["state"]),
            is_draft=bool(data["isDraft"]),
            mergeable=str(data["mergeable"]),
            base=str(data["baseRefName"]),
            head_branch=str(data["headRefName"]),
            head_commit=str(data["headRefOid"]),
            checks=tuple(data.get("statusCheckRollup") or ()),
            merge_commit=merge_commit.get("oid"),
        )
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise CommandError(f"`gh pr view` answered without the fields this script reads: {error}") from error


def read_base_policy(root: Path, base: str) -> WorkflowPolicy:
    """The workflow as committed on the freshly fetched base, so the task branch's own copy cannot change the gate."""
    git(root, "fetch", "--quiet", REMOTE, base)
    policy = read_committed_policy(root, REMOTE_REF_PREFIX + base)

    if policy is None:
        raise PolicyError(f"{base} records no guarded pull-request workflow; merge it as the project's rules say")
    elif policy.mode != WorkflowMode.PULL_REQUEST:
        raise PolicyError(f"{base} records the {policy.mode.value} workflow, not pull requests")
    elif policy.base != base:
        raise PolicyError(f"the pull request targets {base}, but the recorded workflow merges into {policy.base}")
    else:
        return policy


def merge_when_ready(root: Path, pull_request: PullRequest) -> MergeResult:
    """Merge the exact head that passed, or finish a merge an earlier run made."""
    if pull_request.state == MERGED_STATE:
        print(f"{pull_request.url} is already merged; finishing what an earlier run started.")
        return MergeResult(pull_request, confirm_merge(root, pull_request))
    else:
        policy = read_base_policy(root, pull_request.base)
        base_tip = read_remote_branch_tip(pull_request.base)
        problems = list_merge_problems(pull_request, policy, base_tip)

        if problems:
            raise NotReadyError(problems)
        else:
            warn_about_gate_changes(root, pull_request)
            run_required(
                [
                    "gh",
                    "pr",
                    "merge",
                    str(pull_request.number),
                    "--squash",
                    "--match-head-commit",
                    pull_request.head_commit,
                ],
            )
            merge_commit = confirm_merge(root, view_pull_request(str(pull_request.number)))
            warn_if_base_moved(root, merge_commit, base_tip)
            return MergeResult(pull_request, merge_commit)


def list_merge_problems(pull_request: PullRequest, policy: WorkflowPolicy, base_tip: str) -> list[str]:
    state_problems = list_state_problems(pull_request)

    if state_problems:
        return state_problems
    else:
        return [
            *list_base_problems(pull_request, base_tip),
            *list_check_problems(pull_request.checks, policy.required_checks),
        ]


def list_state_problems(pull_request: PullRequest) -> list[str]:
    if pull_request.state != OPEN_STATE:
        return [f"the pull request is {pull_request.state.lower()}"]
    elif pull_request.is_draft:
        return ["the pull request is a draft"]
    elif pull_request.mergeable == CONFLICTING:
        return [f"it conflicts with {pull_request.base}; merge {pull_request.base} into the task branch and resolve it"]
    elif pull_request.mergeable == UNKNOWN_MERGEABLE:
        return ["GitHub has not finished checking it for conflicts; run this again in a minute"]
    else:
        return []


def list_base_problems(pull_request: PullRequest, base_tip: str) -> list[str]:
    """Whether the head contains the base branch as GitHub has it now, not as it was when the checks ran."""
    missing = count_missing_base_commits(pull_request, base_tip)

    if missing > 0:
        return [
            f"its head lacks {missing} commits now on {pull_request.base}; merge {pull_request.base} into the task "
            "branch, push it, and wait for its checks",
        ]
    else:
        return []


def count_missing_base_commits(pull_request: PullRequest, base_tip: str) -> int:
    compare_path = f"repos/{{owner}}/{{repo}}/compare/{base_tip}...{pull_request.head_commit}"
    answer = run_required(["gh", "api", compare_path, "--jq", ".behind_by"])

    if answer.isdigit():
        return int(answer)
    else:
        raise CommandError(f"GitHub's compare answer is not a count: {answer!r}")


def wait_for_checks(root: Path, number: int, limit: WaitLimit) -> PullRequest:
    """Wait outside the integration lock, taking it only around a re-run request."""
    return wait_for_checks_with_rerun(root, number, limit, False)


def wait_for_checks_in_lock(root: Path, number: int, limit: WaitLimit) -> PullRequest:
    """Wait inside the integration lock the caller holds, so a re-run request takes no second hold of it."""
    return wait_for_checks_with_rerun(root, number, limit, True)


def wait_for_checks_with_rerun(root: Path, number: int, limit: WaitLimit, holds_lock: bool) -> PullRequest:
    """Wait until every required check on the head has finished, passed or not, re-running once each one GitHub
    cancelled for want of a runner; the merge step then judges them."""
    pull_request = view_pull_request(str(number))
    required = read_base_policy(root, pull_request.base).required_checks
    finished = wait_for_finished_checks(pull_request, required, limit)
    rerun = rerun_unacquired_checks(root, finished, required, limit, holds_lock)

    if rerun:
        return wait_after_rerun(finished, rerun, required, limit)
    else:
        return finished


def wait_for_finished_checks(pull_request: PullRequest, required: Sequence[str], limit: WaitLimit) -> PullRequest:
    current = pull_request

    while is_waiting_for_checks(current, required) and limit.has_time_left():
        time.sleep(limit.poll_seconds)
        current = view_pull_request(str(current.number))
    return current


def rerun_unacquired_checks(
    root: Path,
    pull_request: PullRequest,
    required: Sequence[str],
    limit: WaitLimit,
    holds_lock: bool,
) -> list[CancelledCheck]:
    """Re-run once each required check GitHub cancelled for want of a runner (user decision, 2026-12-01).

    Reads nothing more when no required check was cancelled, and leaves every check it cannot
    vouch for to the merge step, which reports it as before.
    """
    names = list_cancelled_names(pull_request, required)

    if names and not limit.has_time_left():
        print_problems(NOT_RERUN_HEADING, [WAIT_OVER])
        return []
    else:
        found = [find_unacquired_check(pull_request, name) for name in names]
        eligible = [check for check in found if check is not None]

        return request_reruns(root, pull_request, eligible, limit, holds_lock) if eligible else []


def list_cancelled_names(pull_request: PullRequest, required: Sequence[str]) -> list[str]:
    names = [
        read_check_name(entry)
        for entry in pull_request.checks
        if entry.get("__typename") == CHECK_RUN_TYPE and entry.get("conclusion") == CANCELLED_CONCLUSION
    ]

    return [name for name in required if name in names]


def find_unacquired_check(pull_request: PullRequest, name: str) -> CancelledCheck | None:
    """The check as a job to re-run when GitHub cancelled it because no hosted runner took it; None otherwise."""
    heading = f"Not re-running the cancelled check {name!r}"

    try:
        return read_unacquired_check(pull_request.head_commit, name)
    except RerunRefusedError as error:
        print_problems(heading, error.problems)
        return None
    except (CommandError, AttributeError, KeyError, TypeError, ValueError) as error:
        print_problems(heading, [f"could not read why GitHub cancelled it ({error})"])
        return None


def read_unacquired_check(head: str, name: str) -> CancelledCheck:
    check_runs = read_check_runs(head, name)

    check_refusal(list_unacquired_problems(check_runs))
    job_id = int(check_runs[0]["id"])
    job = read_json(["gh", "api", JOB_PATH.format(job=job_id)])

    check_refusal(list_job_problems(job, job_id))
    check_refusal(list_annotation_problems(job_id))
    run_id = int(job[RUN_ID_FIELD])

    check_refusal(list_attempt_problems(run_id))
    return CancelledCheck(name=name, job_id=job_id, run_id=run_id)


def read_check_runs(head: str, name: str) -> list[dict[str, Any]]:
    """Every run of this check on the head, across attempts and workflow runs; a partial or odd list is an error."""
    data = read_json(["gh", "api", CHECK_RUNS_PATH.format(head=head, name=quote(name, safe=""))])
    check_runs = data.get("check_runs") if isinstance(data, dict) else None

    if isinstance(check_runs, list) and is_list_of_objects(check_runs) and data.get("total_count") == len(check_runs):
        return check_runs
    else:
        raise CommandError(f"GitHub did not list every run of {name!r} on {head[:12]}")


def list_unacquired_problems(check_runs: Sequence[dict[str, Any]]) -> list[str]:
    if len(check_runs) != 1:
        return [f"it has {len(check_runs)} runs on this commit, so a run or re-run already exists"]
    elif (check_runs[0].get("app") or {}).get("slug") != ACTIONS_APP:
        return ["it is not a GitHub Actions check"]
    elif check_runs[0].get("conclusion") != CANCELLED_RUN_CONCLUSION:
        return [f"its run ended {check_runs[0].get('conclusion')}, not cancelled"]
    else:
        return []


def list_job_problems(job: dict[str, Any], job_id: int) -> list[str]:
    url = str(job.get("check_run_url") or "")
    runner = job.get("runner_id")
    steps = job.get("steps")

    if not url.endswith(f"/check-runs/{job_id}") or not isinstance(job.get(RUN_ID_FIELD), int):
        return ["GitHub's job record does not match the check"]
    elif runner not in (None, NO_RUNNER) or not isinstance(steps, list) or steps:
        return ["a runner took it, so it was cancelled for another reason"]
    else:
        return []


def list_annotation_problems(job_id: int) -> list[str]:
    annotations = read_json(["gh", "api", ANNOTATIONS_PATH.format(job=job_id)])

    if not is_list_of_objects(annotations):
        raise CommandError("GitHub's annotations are not a list of notes")
    elif any(is_unacquired_annotation(entry) for entry in annotations):
        return []
    else:
        return ["GitHub did not note that no hosted runner took it"]


def is_unacquired_annotation(entry: dict[str, Any]) -> bool:
    return entry.get("annotation_level") == FAILURE_LEVEL and UNACQUIRED_MESSAGE in str(entry.get("message") or "")


def is_list_of_objects(data: Any) -> bool:
    return isinstance(data, list) and all(isinstance(entry, dict) for entry in data)


def list_attempt_problems(run_id: int) -> list[str]:
    """A run past its first attempt was re-run already, by a person or by a request whose answer was lost."""
    attempt = read_json(["gh", "api", RUN_PATH.format(run=run_id)]).get("run_attempt")

    return [] if attempt == FIRST_ATTEMPT else [f"its workflow run is on attempt {attempt}, so it was re-run already"]


def request_reruns(
    root: Path,
    pull_request: PullRequest,
    checks: Sequence[CancelledCheck],
    limit: WaitLimit,
    holds_lock: bool,
) -> list[CancelledCheck]:
    """Check again and judge the workflows inside the lock, record each request in this clone before sending it, so
    the sessions sharing the clone ask GitHub once per head and check even when an answer is lost."""
    try:
        with hold_rerun_lock(root, limit, holds_lock):
            problems = list_request_problems(root, pull_request, checks, limit)

            if problems:
                print_problems(NOT_RERUN_HEADING, problems)
                return []
            else:
                return [check for check in checks if send_rerun(root, pull_request.head_commit, check, limit)]
    except (LockTimeoutError, CommandError) as error:
        print(f"{NOT_RERUN_HEADING}: {error}.")
        return []


def hold_rerun_lock(root: Path, limit: WaitLimit, holds_lock: bool) -> AbstractContextManager[None]:
    if holds_lock:
        return nullcontext()
    else:
        wait_seconds = min(RERUN_LOCK_WAIT_SECONDS, limit.read_seconds_left())

        return hold_integration_lock(read_common_git_directory(root), wait_seconds, announce_wait)


def list_request_problems(
    root: Path,
    pull_request: PullRequest,
    checks: Sequence[CancelledCheck],
    limit: WaitLimit,
) -> list[str]:
    try:
        current = view_pull_request(str(pull_request.number))
        asked = read_rerun_record(root)

        if not limit.has_time_left():
            return [WAIT_OVER]
        elif current.state != OPEN_STATE:
            return [f"the pull request is {current.state.lower()}"]
        elif current.head_commit != pull_request.head_commit:
            return [AttemptWait.HEAD_MOVED.value]
        else:
            return list_rerun_problems(root, pull_request.head_commit, checks, asked, limit)
    except (CommandError, AttributeError) as error:
        return [f"could not check GitHub again ({error})"]


def list_rerun_problems(
    root: Path,
    head: str,
    checks: Sequence[CancelledCheck],
    asked: Sequence[str],
    limit: WaitLimit,
) -> list[str]:
    """The checks again, then the workflows judged now, since another merge may have changed them while this waited."""
    deadline = min(limit.deadline, time.monotonic() + RERUN_JUDGMENT_SECONDS)
    problems = [
        f"{check.name!r}: {problem}" for check in checks for problem in list_check_problems_again(head, check, asked)
    ]
    run_ids = sorted({check.run_id for check in checks})

    return problems or [reason for run_id in run_ids for reason in judge_rerun(str(run_id), root, deadline).reasons]


def list_check_problems_again(head: str, check: CancelledCheck, asked: Sequence[str]) -> list[str]:
    if make_rerun_key(head, check.name) in asked:
        return ["this clone already asked GitHub to re-run it on this commit"]
    else:
        return [*list_unacquired_problems(read_check_runs(head, check.name)), *list_attempt_problems(check.run_id)]


def send_rerun(root: Path, head: str, check: CancelledCheck, limit: WaitLimit) -> bool:
    if not limit.has_time_left():
        print(f"Not re-running {check.name!r}: {WAIT_OVER}.")
        return False
    elif save_rerun_record(root, make_rerun_key(head, check.name)):
        return post_rerun(check)
    else:
        return False


def post_rerun(check: CancelledCheck) -> bool:
    try:
        run_required(["gh", "api", RERUN_PATH.format(job=check.job_id), "--method", "POST"])
        print(f"GitHub cancelled {check.name!r} because no hosted runner took it; re-running it once (job {check.job_id}).")
        return True
    except CommandError as error:
        print(f"Asking GitHub to re-run {check.name!r} failed ({error}); it may or may not have started, so it is not asked again.")
        return False


def make_rerun_key(head: str, name: str) -> str:
    return f"{head} {name}"


def read_rerun_record(root: Path) -> list[str]:
    """The re-runs this clone asked for, one per head and check, kept before each request is sent."""
    path = read_common_git_directory(root) / RERUN_RECORD_FILE

    try:
        keys = json.loads(path.read_text(encoding=ENCODING)) if path.exists() else []
    except (OSError, ValueError) as error:
        raise CommandError(f"could not read {path} ({error})") from error
    if isinstance(keys, list) and all(isinstance(key, str) for key in keys):
        return keys
    else:
        raise CommandError(f"{path} is not a list of re-runs")


def save_rerun_record(root: Path, key: str) -> bool:
    """Add the request before it is sent, so a lost answer still counts; False, with the reason, when it cannot."""
    try:
        path = read_common_git_directory(root) / RERUN_RECORD_FILE
        keys = [*read_rerun_record(root), key][-MAX_RERUN_RECORDS:]
        temporary = path.with_name(f"{path.name}.{os.getpid()}")

        temporary.write_text(json.dumps(keys, indent=1), encoding=ENCODING)
        os.replace(temporary, path)
        return True
    except (OSError, CommandError) as error:
        print(f"Not re-running the cancelled check: could not record the request ({error}).")
        return False


def wait_after_rerun(
    pull_request: PullRequest,
    rerun: Sequence[CancelledCheck],
    required: Sequence[str],
    limit: WaitLimit,
) -> PullRequest:
    outcome, current = wait_for_new_attempts(pull_request, rerun, limit)

    if outcome == AttemptWait.NEW_ATTEMPT:
        return wait_for_finished_checks(current, required, limit)
    else:
        print(f"Re-run requested, but its new attempt was not confirmed: {outcome.value}.")
        return current


def wait_for_new_attempts(
    pull_request: PullRequest,
    rerun: Sequence[CancelledCheck],
    limit: WaitLimit,
) -> tuple[AttemptWait, PullRequest]:
    """GitHub answers the re-run before the summary the merge step reads shows it; wait until it shows every one."""
    current = pull_request
    outcome: AttemptWait | None = None

    while outcome is None and limit.has_time_left():
        time.sleep(limit.poll_seconds)
        current, outcome = read_attempt_state(pull_request, rerun)
    return outcome or AttemptWait.DEADLINE, current


def read_attempt_state(
    pull_request: PullRequest,
    rerun: Sequence[CancelledCheck],
) -> tuple[PullRequest, AttemptWait | None]:
    try:
        current = view_pull_request(str(pull_request.number))

        if current.state != OPEN_STATE:
            return current, AttemptWait.CLOSED
        elif current.head_commit != pull_request.head_commit:
            return current, AttemptWait.HEAD_MOVED
        elif all(has_new_attempt(current, check) for check in rerun):
            return current, AttemptWait.NEW_ATTEMPT
        else:
            return current, None
    except CommandError:
        return pull_request, AttemptWait.READ_FAILED


def has_new_attempt(pull_request: PullRequest, check: CancelledCheck) -> bool:
    """The summary shows this check once, as another job of the same workflow run."""
    urls = [str(entry.get("detailsUrl") or "") for entry in pull_request.checks if read_check_name(entry) == check.name]
    matches = [JOB_URL.search(url) for url in urls]

    return (
        len(matches) == 1
        and matches[0] is not None
        and int(matches[0].group(1)) == check.run_id
        and int(matches[0].group(2)) != check.job_id
    )


def bring_in_base(root: Path, pull_request: PullRequest, limit: WaitLimit) -> PullRequest:
    """Inside the lock, merge a moved base into the head on GitHub when it merges cleanly, then wait for its checks.

    GitHub's update-branch endpoint makes the merge commit itself, so no session commits
    lines the base branch already brought through its own checks; a conflict is left to the
    session, and the merge step then reports it.
    """
    settled = wait_for_mergeable(pull_request, limit)
    required = read_base_policy(root, settled.base).required_checks

    if is_ready_to_bring_in_base(settled, required, limit):
        update_head_on_github(settled)
        moved = wait_for_new_head(root, settled, limit)
        return wait_for_checks_in_lock(root, moved.number, limit)
    else:
        return settled


def wait_for_mergeable(pull_request: PullRequest, limit: WaitLimit) -> PullRequest:
    """GitHub works out whether an open pull request merges cleanly after its base moves; wait for that answer.

    GitHub answers UNKNOWN for a merged pull request every time, so only an open one is waited for.
    """
    current = pull_request

    while current.state == OPEN_STATE and current.mergeable == UNKNOWN_MERGEABLE and limit.has_time_left():
        time.sleep(limit.poll_seconds)
        current = view_pull_request(str(current.number))
    return current


def update_head_on_github(pull_request: PullRequest) -> None:
    """Ask GitHub to merge the base into the head, refused if the head moved since it was read."""
    update_path = UPDATE_BRANCH_PATH.format(number=pull_request.number)

    print(f"Bringing {pull_request.base} into {pull_request.head_branch} on GitHub, then waiting for its checks.")
    run_required(
        ["gh", "api", update_path, "--method", "PUT", "-f", f"expected_head_sha={pull_request.head_commit}"],
    )


def wait_for_new_head(root: Path, pull_request: PullRequest, limit: WaitLimit) -> PullRequest:
    """GitHub answers update-branch before the merge commit exists; wait until the head shows it, then fetch it.

    The merge commit exists only on GitHub, and the gate-change warning and the
    task branch's fast-forward read it from this clone.
    """
    current = view_pull_request(str(pull_request.number))

    while current.head_commit == pull_request.head_commit and limit.has_time_left():
        time.sleep(limit.poll_seconds)
        current = view_pull_request(str(pull_request.number))
    git(root, "fetch", "--quiet", REMOTE, current.head_branch)
    return current


def list_check_problems(checks: Sequence[dict[str, Any]], required: Sequence[str]) -> list[str]:
    """One line per required check that did not pass on the head; one that never ran is not a pass."""
    problems: list[str] = []

    for name in required:
        entries = [entry for entry in checks if read_check_name(entry) == name]

        if entries:
            problems.extend(
                f"the required check {name!r} is {describe_check(entry)}" for entry in entries if not is_passed(entry)
            )
        else:
            problems.append(f"the required check {name!r} has not run on the pull request's latest commit")
    return problems


def read_remote_branch_tip(branch: str) -> str:
    return run_required(["gh", "api", f"repos/{{owner}}/{{repo}}/git/ref/heads/{branch}", "--jq", ".object.sha"])


def report_head_branch(pull_request: PullRequest) -> None:
    """Say whether GitHub keeps the merged head branch, since only a sweep the user asks for deletes it there.

    GitHub's documentation does not say whether its automatic deletion runs for
    merges through the API (read 2026-11-30), and it deletes after the merge, so
    this line shows what happened; only the repository's admins read the setting.
    """
    branch = pull_request.head_branch

    try:
        setting = run_required(["gh", "api", REPOSITORY_PATH, "--jq", AUTO_DELETE_FIELD])

        if setting == AUTO_DELETE_ON:
            report_automatic_deletion(branch)
        elif setting:
            print(f"GitHub keeps {branch}: its automatic deletion of merged branches is off.")
        else:
            print(f"GitHub keeps {branch} unless its automatic deletion is on, which only the repository's admins see.")
    except CommandError as error:
        print(f"Could not read whether GitHub keeps {pull_request.head_branch} ({error}); the merge is done.")


def report_automatic_deletion(branch: str) -> None:
    if is_remote_branch_present(branch):
        print(f"GitHub still had {branch} right after the merge; its automatic deletion may come a moment later.")
    else:
        print(f"GitHub deleted {branch} after the merge.")


def run_branch_sweep(root: Path) -> None:
    """The merge's last step, in a process of its own under the command deadline, so a missing, broken, failing, or
    stuck sweep never changes the merge's result or exit code."""
    arguments = [sys.executable, str(SWEEP_SCRIPT), "--after-merge", "--lock-wait", str(SWEEP_LOCK_WAIT_SECONDS)]

    try:
        result = run_command(arguments, root)
    except CommandError as error:
        print(f"Branch sweep stopped ({error}); the next merge sweeps again.")
    else:
        print(result.stdout + result.stderr, end="")
        if result.returncode != EXIT_DONE:
            print(f"Branch sweep stopped (exit {result.returncode}); the next merge sweeps again.")


def is_remote_branch_present(branch: str) -> bool:
    return bool(run_required(["git", "ls-remote", REMOTE, BRANCH_REF_PREFIX + branch]))


def read_check_name(entry: dict[str, Any]) -> str:
    if entry.get("__typename") == CHECK_RUN_TYPE:
        return str(entry.get("name") or "")
    else:
        return str(entry.get("context") or "")


def describe_check(entry: dict[str, Any]) -> str:
    if entry.get("__typename") == CHECK_RUN_TYPE and entry.get("status") == COMPLETED_STATUS:
        return str(entry.get("conclusion") or "finished without a result").lower()
    elif entry.get("__typename") == CHECK_RUN_TYPE:
        return str(entry.get("status") or "not started").lower()
    else:
        return str(entry.get("state") or "not reported").lower()


def confirm_merge(root: Path, pull_request: PullRequest) -> str:
    """Wait until the fetched base branch contains the merge commit, so the next integration sees it."""
    if pull_request.state != MERGED_STATE or not pull_request.merge_commit:
        raise CommandError(f"GitHub does not report {pull_request.url} as merged")
    else:
        merge_commit = pull_request.merge_commit

        for _ in range(CONFIRM_ATTEMPTS):
            git(root, "fetch", "--quiet", REMOTE, pull_request.base)
            if is_ancestor(root, merge_commit, REMOTE_REF_PREFIX + pull_request.base):
                return merge_commit
            time.sleep(CONFIRM_DELAY_SECONDS)
        raise CommandError(
            f"GitHub reports {pull_request.url} as merged, but {pull_request.base} on {REMOTE} does not contain "
            f"{merge_commit[:12]} yet; run this again to finish",
        )


def warn_about_gate_changes(root: Path, pull_request: PullRequest) -> None:
    """The checks ran the pull request's own workflow and scripts, so a change to them deserves a second look."""
    try:
        changed = git(
            root, "diff", "--name-only", f"{REMOTE_REF_PREFIX}{pull_request.base}...{pull_request.head_commit}"
        )
        touched = [path for path in changed.splitlines() if path.startswith(GATE_PATHS)]

        if touched:
            print(f"Warning: this pull request changes what its own checks run ({', '.join(touched)}).")
    except CommandError as error:
        print(f"Warning: could not list the files this pull request changes ({error}).")


def warn_if_base_moved(root: Path, merge_commit: str, checked_base: str) -> None:
    """A merge from outside this clone between the check and the merge lands this one on a base it did not check."""
    try:
        parent = git(root, "rev-parse", f"{merge_commit}^1")

        if parent != checked_base:
            print(
                f"Warning: the merge landed on {parent[:12]}, not on the checked base {checked_base[:12]}; "
                "another merge happened outside this computer's sessions, so run the checks on the base now.",
            )
    except CommandError as error:
        print(f"Warning: could not compare the merge with the checked base ({error}).")


def update_original_checkout(root: Path, base: str, merge_commit: str) -> None:
    """Fast-forward the original checkout, which sessions only read; leave it when it is unclean or off the base."""
    try:
        original = read_original_checkout(root)

        if original is None:
            print(f"Left the original checkout as it is: {NO_ORIGINAL_CHECKOUT_MESSAGE.format(folder=root)}.")
        elif read_current_branch(original) != base or has_tracked_changes(original):
            print(f"Left {original} as it is: it is not a clean checkout of {base}.")
        else:
            git(original, "merge", "--ff-only", "--quiet", merge_commit)
            print(f"Fast-forwarded {original} to {merge_commit[:12]}.")
    except CommandError as error:
        print(f"Could not update the original checkout ({error}); the merge itself is done.")


def update_task_branch(root: Path, pull_request: PullRequest) -> None:
    """Fast-forward the task branch to the head that was merged, which update-branch may have moved past it.

    worktree-cleanup.py finds a squash-merged branch by its last commit, so a
    branch left behind GitHub's merge commit would look unmerged.
    """
    try:
        if read_current_branch(root) == pull_request.head_branch and not has_tracked_changes(root):
            git(root, "fetch", "--quiet", REMOTE, PULL_HEAD_REF.format(number=pull_request.number))
            git(root, "merge", "--ff-only", "--quiet", pull_request.head_commit)
        else:
            print(f"Left {root} as it is: it is not a clean checkout of {pull_request.head_branch}.")
    except CommandError as error:
        print(f"Could not fast-forward {pull_request.head_branch} to the merged head ({error}); the merge is done.")


def check_refusal(problems: Sequence[str]) -> None:
    if problems:
        raise RerunRefusedError(problems)


def is_passed(entry: dict[str, Any]) -> bool:
    if entry.get("__typename") == CHECK_RUN_TYPE:
        return entry.get("status") == COMPLETED_STATUS and entry.get("conclusion") == SUCCESS
    else:
        return entry.get("state") == SUCCESS


def is_finished(entry: dict[str, Any]) -> bool:
    if entry.get("__typename") == CHECK_RUN_TYPE:
        return entry.get("status") == COMPLETED_STATUS
    else:
        return entry.get("state") not in PENDING_STATES


def is_waiting_for_checks(pull_request: PullRequest, required: Sequence[str]) -> bool:
    """An open pull request without conflicts whose required checks have not all started and finished on its head.

    GitHub starts no pull_request workflow on a head that conflicts with its base, so a check
    that has not started there never will; the merge step then reports the conflict.
    """
    entries = [entry for entry in pull_request.checks if read_check_name(entry) in required]
    started = {read_check_name(entry) for entry in entries}

    return (
        pull_request.state == OPEN_STATE
        and pull_request.mergeable != CONFLICTING
        and (not set(required) <= started or not all(is_finished(entry) for entry in entries))
    )


def is_ready_to_bring_in_base(pull_request: PullRequest, required: Sequence[str], limit: WaitLimit) -> bool:
    """An open, cleanly merging pull request whose head passed its checks but lacks commits now on the base.

    A head whose checks failed, or a wait already over, is left as it is rather than
    given a merge commit nobody will wait for.
    """
    return (
        pull_request.state == OPEN_STATE
        and pull_request.mergeable == MERGEABLE
        and limit.has_time_left()
        and not list_check_problems(pull_request.checks, required)
        and count_missing_base_commits(pull_request, read_remote_branch_tip(pull_request.base)) > 0
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
