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

It reads the checks from GitHub Actions' records of the workflow runs on the
head, which a fine-grained key reads with Actions access while GitHub's
check records stay closed to it (GitHub's documented limit, read
2026-12-01): a required check counts only as a GitHub Actions job of that
name, among every job of each run's latest attempt, and every such job
must have succeeded. It reads every page of those records, and reads them
again while they change under the reading. A run still going, or one whose
newest attempt GitHub has not listed jobs for yet, is waited for, and a run
that ended badly before any job ran is refused; --wait does not wait for a
required check that has not started once a run on the head finished without
passing (2026-12-31). Checks and statuses from
outside GitHub Actions cannot be read that way, so it also refuses a pull
request whose merge state GitHub reports as having a check or status that
has not passed, as blocked by the repository's rules, as behind the base,
which says nothing about those checks, or as not worked out yet; --wait
waits for that state while no finished job or run explains it. GitHub's
merge state counts a skipped or neutral check as passing, so another app's
check of a required name that ends that way goes unseen; the user accepted
that case (decision, 2026-12-02).

The lock covers the sessions that share this clone. A merge on GitHub's
website or from another computer between the check and the merge is not
stopped; the script then warns that the merge landed on a base it did not
check. The checks run the pull request's own workflow and scripts, so a
pull request that changes them gets a warning to review that change.

Before merging it refuses a head that turns lines an earlier commit changed
back to their text before that commit, unless the pull request's body names
that commit or its pull request (reverted_lines.py; 2026-12-22, a ttogallae
pull request copied a whole file from an older branch and brought back three
lines other merges had changed); a waiting run checks this before it waits.

After the merge it waits until the fetched base branch contains the merge
commit and fast-forwards the original checkout when that checkout is clean
and on the base branch. It leaves the task branch where it is: the sweep and
worktree-cleanup.py find a merged branch by the merged pull request's head and
commit list (2026-12-14), so a branch behind the head update-branch made needs
no fast-forward. It says whether GitHub keeps merged head branches and, when
the setting is off or unreadable, hands that on as a follow-up in the
repository's notes index, which the daily reminder reads (master's decision,
2026-12-30), then runs branch_sweep.py, which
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
took it is re-run up to three times (user decision, 2026-12-01, widened from
once on 2026-12-15 after GitHub's arm64 Mac runners stayed short for longer
than one re-run covered): only when every attempt of that name on the head
is one attempt of the same workflow run, numbered from the first, whose job
never got a runner or ran a step and which GitHub's annotation says no
hosted runner acquired, its run is on the check's latest attempt, every
other required check passed, and no other job ended without passing. A key
that cannot read that annotation, as a fine-grained key cannot, leaves the
check to the session. Since the shortage lasts minutes, it pauses 2, 5,
then 10 minutes before the re-runs, outside the integration lock unless the
caller holds it, and ends a pause early when the pull request changes; it has
workflow_rerun.py judge the workflows before the pause too, so a re-run it
cannot vouch for is refused at once (2026-12-31). Inside the lock it reads
those again, has
workflow_rerun.py judge the workflows as they are then, and records the
request in the shared Git folder (pr-merge-reruns.json) before sending it,
so the sessions sharing this clone ask once per head, check, and attempt,
and a request whose answer is lost is not sent again; another clone or
computer is held back only by GitHub's own records of the new attempt.
Any other cancelled or failed check is left for the merge step to report,
as before.

Exit codes:
    0  merged, or already merged and now finished
    2  not ready to merge; the reasons are printed
    3  the repository records no guarded pull-request workflow, or its file is wrong
    4  a gh or git command failed
    5  another integration held the lock longer than this one waits
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
import time
from collections.abc import Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any

from handed_decisions import FollowUpRow, FollowUpWrite, add_follow_up_row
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
    CommandStartError,
    CommandStoppedError,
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
    run_script,
)
from integration_lock import DEFAULT_WAIT_SECONDS, LockTimeoutError, hold_integration_lock
from project_rules import read_master_titles
from reverted_lines import RevertedChange, find_reverted_changes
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
    "number,url,state,isDraft,mergeable,mergeStateStatus,baseRefName,headRefName,headRefOid,mergeCommit,body"
)
OPEN_STATE = "OPEN"
MERGED_STATE = "MERGED"
CONFLICTING = "CONFLICTING"
UNKNOWN_MERGEABLE = "UNKNOWN"
COMPLETED_STATUS = "completed"
SUCCESS = "success"
GITHUB_PASSING_CONCLUSIONS = (SUCCESS, "skipped", "neutral")
PASSING_MERGE_STATES = ("CLEAN", "HAS_HOOKS")
BEHIND_MERGE_STATE = "BEHIND"
UNSTABLE_MERGE_STATE = "UNSTABLE"
BLOCKED_MERGE_STATE = "BLOCKED"
UNKNOWN_MERGE_STATE = "UNKNOWN"
SETTLING_MERGE_STATES = (UNSTABLE_MERGE_STATE, BLOCKED_MERGE_STATE, UNKNOWN_MERGE_STATE)
# install.py writes the Git hook link that runs the commit check, so a change to it can disconnect that check.
GATE_PATHS = (POLICY_FILE, ".github/workflows/", ".githooks/", "scripts/check-commit.py", "scripts/install.py")
CONFIRM_ATTEMPTS = 6
CONFIRM_DELAY_SECONDS = 2.0
MERGE_RERUN_NOTE = "running this again reads GitHub's state first and does not merge twice"
MERGEABLE = "MERGEABLE"
UPDATE_BRANCH_PATH = "repos/{{owner}}/{{repo}}/pulls/{number}/update-branch"
REPOSITORY_PATH = "repos/{owner}/{repo}"
AUTO_DELETE_FIELD = ".delete_branch_on_merge"
AUTO_DELETE_ON = "true"
AUTO_DELETE_MARKER = "GitHub 합친 가지 자동 삭제 확인: {repository}"
AUTO_DELETE_OFF_WORDS = "꺼져 있어 합친 가지가 GitHub에 남습니다"
AUTO_DELETE_HIDDEN_WORDS = "이 컴퓨터의 열쇠로는 읽을 수 없습니다(관리자만 봄)"
AUTO_DELETE_UNREAD_WORDS = "합친 뒤 읽지 못했습니다"
AUTO_DELETE_STEP = (
    "{marker}: {reason}. 저장소 설정에서 켜고(gh api -X PATCH repos/{repository} -F delete_branch_on_merge=true, "
    "셸 감시가 물음) 남은 합친 가지는 미리 보기와 되살림 목록을 만든 뒤 확인 창으로 정리"
)
AUTO_DELETE_REQUEST = "pr-merge.py가 {url} 합친 뒤 남김"
AUTO_DELETE_APPROVAL = "마스터 결정 2026-12-30(#144 닫음의 대신 장치); 켜기와 가지 지우기는 확인 창"
DEFAULT_OWNER = "이 저장소 마스터"
PULL_REQUEST_URL = re.compile(r"github\.com/(?P<repository>[^/]+/[^/]+)/pull/")
AUTO_DELETE_RECORD_LINES = {
    FollowUpWrite.ADDED: "Handed this on as a follow-up in the repository's notes index, which the daily reminder reads.",
    FollowUpWrite.ALREADY_OPEN: "The repository's notes index already holds an open follow-up for this.",
    FollowUpWrite.NO_INDEX: "No notes index names this repository, so only this line records it.",
    FollowUpWrite.NO_TABLE: "The repository's notes index has no follow-up table to hand this on in, so only this line records it.",
    FollowUpWrite.BUSY: "The repository's notes index kept changing while this wrote to it, so only this line records it.",
}
SWEEP_SCRIPT = Path(__file__).resolve().with_name("branch_sweep.py")
SWEEP_LOCK_WAIT_SECONDS = 60.0
DEFAULT_WAIT_MINUTES = 120.0
DEFAULT_POLL_SECONDS = 30.0
SECONDS_PER_MINUTE = 60.0
CANCELLED_CONCLUSION = "cancelled"
HEAD_RUNS_PATH = "repos/{{owner}}/{{repo}}/actions/runs?head_sha={head}"
RUN_JOBS_PATH = "repos/{{owner}}/{{repo}}/actions/runs/{run}/jobs?filter=all"
FIRST_PAGE = 1
PAGE_SIZE = 100
SEARCH_LIMIT = 1000
LISTING_READS = 3
KEY_REFUSED = "HTTP 403"
ACTIONS_ACCESS_HINT = "; a fine-grained GitHub key needs read access to Actions for this"
ANNOTATIONS_ACCESS_HINT = "; a fine-grained GitHub key cannot read GitHub's note on why it was cancelled, so this computer leaves the check to the session"
SHORT_COMMIT_LENGTH = 12
SHOWN_LINE_COUNT = 5
RUN_PATH = "repos/{{owner}}/{{repo}}/actions/runs/{run}"
ANNOTATIONS_PATH = "repos/{{owner}}/{{repo}}/check-runs/{job}/annotations?per_page=100"
RERUN_PATH = "repos/{{owner}}/{{repo}}/actions/jobs/{job}/rerun"
WORKFLOW_RUNS_FIELD = "workflow_runs"
JOBS_FIELD = "jobs"
TOTAL_COUNT_FIELD = "total_count"
HEAD_SHA_FIELD = "head_sha"
ID_FIELD = "id"
NAME_FIELD = "name"
STATUS_FIELD = "status"
CONCLUSION_FIELD = "conclusion"
ATTEMPT_FIELD = "run_attempt"
OUTSIDE_ACTIONS = "no GitHub Actions job shows it, so it comes from outside GitHub Actions, which this script cannot read, or GitHub's records have not caught up yet; see the pull request's checks on GitHub"
FAILURE_LEVEL = "failure"
UNACQUIRED_MESSAGE = "was not acquired by Runner of type hosted"
NO_RUNNER = 0
FIRST_ATTEMPT = 1
RERUN_JUDGMENT_SECONDS = 60.0
RERUN_LOCK_WAIT_SECONDS = 300.0
RERUN_RECORD_FILE = "pr-merge-reruns.json"
RUN_ID_FIELD = "run_id"
NOT_RERUN_HEADING = "Not re-running the cancelled checks"
WAIT_OVER = "the wait is over"
LOCK_WAIT_CHANGE = "the pull request or its other checks changed while this waited for the lock"
MAX_RERUN_RECORDS = 500
RERUN_DELAY_SECONDS = (120.0, 300.0, 600.0)
MAX_RERUNS = len(RERUN_DELAY_SECONDS)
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
    """A pull request as GitHub shows it; while it is open, runs holds the GitHub Actions runs on its head and checks
    the latest attempt of each of their jobs, and both hold nothing once it is closed or merged."""

    number: int
    url: str
    state: str
    is_draft: bool
    mergeable: str
    merge_state: str
    base: str
    head_branch: str
    head_commit: str
    checks: tuple[dict[str, Any], ...]
    runs: tuple[dict[str, Any], ...]
    merge_commit: str | None
    body: str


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
    attempt: int


@dataclass(frozen=True)
class Recovery:
    """The pull request as last read after a look at its cancelled checks, and whether to wait for its checks again,
    since a re-run or another attempt is on its way."""

    pull_request: PullRequest
    waits_again: bool


class RerunRefusedError(Exception):
    """A cancelled check this script does not re-run, with the reasons."""

    def __init__(self, problems: Sequence[str]):
        super().__init__("; ".join(problems))
        self.problems = list(problems)


class ListingChangedError(CommandError):
    """GitHub's listing moved while it was read, so reading it again may give a whole one."""


@dataclass(frozen=True)
class HeadRecords:
    """The head's GitHub Actions runs and every attempt of their jobs, read as one listing."""

    runs: tuple[dict[str, Any], ...]
    jobs: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class ListingSource:
    """A GitHub listing and the words a message calls it by."""

    path: str
    field: str
    label: str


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
        first_read = view_pull_request(options.selector)
        number = first_read.number

        if options.wait:
            check_no_reverted_lines(root, first_read)
            wait_for_checks(root, number, limit)
        lock_wait_seconds = read_lock_wait_seconds(options, limit)

        with hold_integration_lock(read_common_git_directory(root), lock_wait_seconds, announce_wait):
            pull_request = view_pull_request(str(number))
            ready = bring_in_base(root, pull_request, limit) if options.wait else pull_request
            result = merge_when_ready(root, ready)

            update_original_checkout(root, result.pull_request.base, result.merge_commit)
        print(f"Merged {result.pull_request.url} into {result.pull_request.base} as {shorten_commit(result.merge_commit)}.")
        report_head_branch(root, result.pull_request)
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
    """The pull request with its head's GitHub Actions runs and jobs, read only while it is open, so finishing a
    merged one needs no Actions access."""
    selection = [selector] if selector else []
    pull_request = parse_pull_request(read_json(["gh", "pr", "view", *selection, "--json", PULL_REQUEST_FIELDS]))

    if pull_request.state == OPEN_STATE:
        records = read_head_records(pull_request.head_commit)

        return replace(pull_request, runs=records.runs, checks=select_latest_attempts(records.jobs))
    else:
        return pull_request


def parse_pull_request(data: Any) -> PullRequest:
    try:
        merge_commit = data.get("mergeCommit") or {}

        return PullRequest(
            number=int(data["number"]),
            url=str(data["url"]),
            state=str(data["state"]),
            is_draft=bool(data["isDraft"]),
            mergeable=str(data["mergeable"]),
            merge_state=str(data["mergeStateStatus"]),
            base=str(data["baseRefName"]),
            head_branch=str(data["headRefName"]),
            head_commit=str(data["headRefOid"]),
            checks=(),
            runs=(),
            merge_commit=merge_commit.get("oid"),
            body=str(data.get("body") or ""),
        )
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise CommandError(f"`gh pr view` answered without the fields this script reads: {error}") from error


def read_head_records(head: str) -> HeadRecords:
    """Every GitHub Actions run on the head and every attempt of its jobs.

    A fine-grained key reads these with Actions access, while GitHub's check records stay
    closed to it (GitHub's documented limit, read 2026-12-01). A partial or odd answer is an
    error, never fewer checks, and only a refusal is put down to the key.
    """
    try:
        return read_whole_records(head, LISTING_READS)
    except CommandError as error:
        hint = describe_key_refusal(error, ACTIONS_ACCESS_HINT)

        raise CommandError(
            f"could not read GitHub Actions' records of the checks on {shorten_commit(head)} ({error}){hint}"
        ) from error


def describe_key_refusal(error: CommandError, hint: str) -> str:
    """The hint only when GitHub refused this computer's key, since other failures say nothing about what it may
    read."""
    return hint if KEY_REFUSED in str(error) else ""


def read_whole_records(head: str, reads_left: int) -> HeadRecords:
    """The runs and their jobs, read again while GitHub's listings move under the reading, since GitHub promises no
    single moment across them."""
    try:
        runs = read_search_listing(make_runs_source(head))
        jobs = [job for run in runs for job in read_listing(make_jobs_source(run[ID_FIELD]))]

        check_head_records(runs, jobs, head)
        return HeadRecords(runs=tuple(runs), jobs=tuple(jobs))
    except ListingChangedError:
        if reads_left > 1:
            return read_whole_records(head, reads_left - 1)
        else:
            raise


def make_runs_source(head: str) -> ListingSource:
    return ListingSource(HEAD_RUNS_PATH.format(head=head), WORKFLOW_RUNS_FIELD, f"workflow runs on {shorten_commit(head)}")


def make_jobs_source(run_id: int) -> ListingSource:
    return ListingSource(RUN_JOBS_PATH.format(run=run_id), JOBS_FIELD, f"jobs of workflow run {run_id}")


def read_search_listing(source: ListingSource) -> list[dict[str, Any]]:
    """Every page of a GitHub search, which shows at most SEARCH_LIMIT results, so a longer one is refused; a run's
    job listing is no search and has no such limit."""
    first = read_listing_page(source, FIRST_PAGE)

    check_search_limit(first[TOTAL_COUNT_FIELD], source)
    return complete_listing(source, first)


def read_listing(source: ListingSource) -> list[dict[str, Any]]:
    return complete_listing(source, read_listing_page(source, FIRST_PAGE))


def complete_listing(source: ListingSource, first: dict[str, Any]) -> list[dict[str, Any]]:
    """Every page from the first one on, read page by page since gh 2.45 has no --slurp.

    A count that moves between pages, or an entry listed twice or missed, means the listing
    changed while it was read.
    """
    total = first[TOTAL_COUNT_FIELD]
    pages = read_later_pages(source, [first], total)
    entries = [entry for page in pages for entry in page[source.field]]
    identifiers = {entry[ID_FIELD] for entry in entries}

    if any(page[TOTAL_COUNT_FIELD] != total for page in pages) or len(entries) != total or len(identifiers) != total:
        raise ListingChangedError(f"GitHub's list of {source.label} changed while it was read")
    else:
        return entries


def read_later_pages(source: ListingSource, pages: list[dict[str, Any]], total: int) -> list[dict[str, Any]]:
    """The pages after those read, stopping by the count rather than by a page's size, since a page may hold fewer
    entries than asked for, or at an empty page."""
    if sum(len(page[source.field]) for page in pages) >= total or not pages[-1][source.field]:
        return pages
    else:
        return read_later_pages(source, [*pages, read_listing_page(source, len(pages) + 1)], total)


def read_listing_page(source: ListingSource, page: int) -> dict[str, Any]:
    data = read_json(["gh", "api", f"{source.path}&per_page={PAGE_SIZE}&page={page}"])

    if is_listing_page(data, source.field):
        return dict(data)
    else:
        raise CommandError(f"GitHub answered page {page} of the {source.label} without a count and a list of them")


def check_search_limit(total: int, source: ListingSource) -> None:
    if total >= SEARCH_LIMIT:
        raise CommandError(f"GitHub's search shows at most {SEARCH_LIMIT} results, so it cannot list all {total} {source.label}")


def check_records_on_head(
    runs: Sequence[dict[str, Any]],
    jobs: Sequence[dict[str, Any]],
    head: str,
    attempts: dict[int, Any],
) -> None:
    records = [*(is_run_record(run, head) for run in runs), *(is_job_record(job, head, attempts) for job in jobs)]

    if not all(records):
        raise CommandError(f"GitHub listed a workflow run or job that is not one on {shorten_commit(head)}")


def check_jobs_within_runs(jobs: Sequence[dict[str, Any]], head: str, attempts: dict[int, Any]) -> None:
    if any(job[ATTEMPT_FIELD] > attempts[job[RUN_ID_FIELD]] for job in jobs):
        raise ListingChangedError(f"GitHub listed a job ahead of its workflow run on {shorten_commit(head)}")


def check_head_records(runs: Sequence[dict[str, Any]], jobs: Sequence[dict[str, Any]], head: str) -> None:
    """Every run and job is one on the head, and no job is from a later attempt than its run's listing shows."""
    attempts = {run[ID_FIELD]: run.get(ATTEMPT_FIELD) for run in runs}

    check_records_on_head(runs, jobs, head, attempts)
    check_jobs_within_runs(jobs, head, attempts)


def select_latest_attempts(jobs: Sequence[dict[str, Any]]) -> tuple[dict[str, Any], ...]:
    """Every job of each run's latest attempt, as GitHub counts them.

    A new attempt lists every job of the run again, those not re-run included (run 46661530983,
    read 2026-12-02), so the whole latest attempt stands in for the earlier ones, and two jobs
    of one name in it both count; a name does not say which earlier job a job replaces.
    """
    latest: dict[int, int] = {}

    for job in jobs:
        latest[job[RUN_ID_FIELD]] = max(job[ATTEMPT_FIELD], latest.get(job[RUN_ID_FIELD], FIRST_ATTEMPT))
    return tuple(job for job in jobs if job[ATTEMPT_FIELD] == latest[job[RUN_ID_FIELD]])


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
        problems = [*list_merge_problems(pull_request, policy, base_tip), *list_revert_problems(root, pull_request)]

        if problems:
            raise NotReadyError(problems)
        else:
            warn_about_gate_changes(root, pull_request)
            send_merge(pull_request)
            merge_commit = confirm_merge(root, read_sent_merge(pull_request))
            warn_if_base_moved(root, merge_commit, base_tip)
            return MergeResult(pull_request, merge_commit)


def check_no_reverted_lines(root: Path, pull_request: PullRequest) -> None:
    """Stop a waiting run before its long wait, since the merge step would refuse the same head after it; a base
    without the guarded workflow stops it first, as the wait itself would (exit 3)."""
    if pull_request.state == OPEN_STATE:
        read_base_policy(root, pull_request.base)
    problems = list_revert_problems(root, pull_request)

    if problems:
        raise NotReadyError(problems)


def list_revert_problems(root: Path, pull_request: PullRequest) -> list[str]:
    """One line per earlier commit whose change this head turns back without its body naming that commit."""
    if pull_request.state == OPEN_STATE:
        git(root, "fetch", "--quiet", REMOTE, pull_request.base, PULL_HEAD_REF.format(number=pull_request.number))
        return list_fetched_revert_problems(root, pull_request)
    else:
        return []


def list_fetched_revert_problems(root: Path, pull_request: PullRequest) -> list[str]:
    """A head pushed again between the read and the fetch is not here yet; the next run reads the new one."""
    if is_commit_present(root, pull_request.head_commit):
        base = REMOTE_REF_PREFIX + pull_request.base
        changes = find_reverted_changes(root, base, pull_request.head_commit, pull_request.body)

        return [describe_reverted_change(pull_request.number, change) for change in changes]
    else:
        return [f"its head moved after {shorten_commit(pull_request.head_commit)} was read; run this again"]


def is_commit_present(root: Path, commit: str) -> bool:
    return run_command(["git", "-C", str(root), "cat-file", "-e", f"{commit}^{{commit}}"]).returncode == 0


def describe_reverted_change(number: int, change: RevertedChange) -> str:
    """Where and what, so a reader tells a real revert from a coincidence, and both ways on, so the session acts on it.
    --body-file replaces the whole body, so the way to add a line keeps the rest."""
    short = shorten_commit(change.commit)
    names = f"{short} or #{change.pull_request}" if change.pull_request else short
    shown = ", ".join(str(line) for line in change.head_lines[:SHOWN_LINE_COUNT])
    more = f" and {len(change.head_lines) - SHOWN_LINE_COUNT} more" if len(change.head_lines) > SHOWN_LINE_COUNT else ""
    lines = f"line {shown}" if len(change.head_lines) == 1 else f"lines {shown}{more}"

    return (
        f"it turns {lines} of {change.path} back to the text before {short} ({change.subject}), such as "
        f"{change.sample.strip()!r}; if that is meant, add a line saying it reverts {names} to the pull request's body "
        f"(save it with gh pr view {number} --json body --jq .body, add the line, and set it back with "
        f"gh pr edit {number} --body-file <file>) and run this again; otherwise carry the work onto the current base as "
        "a change (git cherry-pick -n and the commit wrapper, or a saved diff with git apply -3), not by copying the file"
    )


def list_merge_problems(pull_request: PullRequest, policy: WorkflowPolicy, base_tip: str) -> list[str]:
    state_problems = list_state_problems(pull_request)

    if state_problems:
        return state_problems
    else:
        return [*list_base_problems(pull_request, base_tip), *list_head_problems(pull_request, policy.required_checks)]


def list_head_problems(pull_request: PullRequest, required: Sequence[str]) -> list[str]:
    """The head's required checks and runs, and once they pass, GitHub's merge state for what GitHub Actions does not
    show."""
    problems = [*list_check_problems(pull_request.checks, required), *list_run_problems(pull_request)]

    return problems or list_merge_state_problems(pull_request)


def list_run_problems(pull_request: PullRequest) -> list[str]:
    """What the jobs alone hide: a run still going, an attempt whose jobs GitHub has not listed yet, or a run that
    ended badly before any job ran."""
    return [problem for run in pull_request.runs for problem in list_single_run_problems(run, pull_request.checks)]


def list_single_run_problems(run: dict[str, Any], checks: Sequence[dict[str, Any]]) -> list[str]:
    jobs = select_run_jobs(run, checks)
    name = run.get(NAME_FIELD)

    if is_run_ended_before_jobs(run, jobs):
        return [f"the GitHub Actions run {name!r} ended {run.get(CONCLUSION_FIELD)} before any job ran"]
    elif is_run_settled(run, jobs):
        return []
    else:
        return [f"the GitHub Actions run {name!r} on its head has not finished attempt {run[ATTEMPT_FIELD]}"]


def select_run_jobs(run: dict[str, Any], checks: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [job for job in checks if job[RUN_ID_FIELD] == run[ID_FIELD]]


def list_merge_state_problems(pull_request: PullRequest) -> list[str]:
    """GitHub's merge state also counts the checks and statuses from outside GitHub Actions this script cannot read."""
    if pull_request.merge_state in PASSING_MERGE_STATES:
        return []
    elif pull_request.merge_state == UNSTABLE_MERGE_STATE:
        return [f"GitHub reports a check or status on its head that has not passed: {describe_unpassed(pull_request)}"]
    elif pull_request.merge_state == BLOCKED_MERGE_STATE:
        return ["GitHub reports the merge as blocked by the repository's rules, such as a required check or review"]
    elif pull_request.merge_state == BEHIND_MERGE_STATE:
        return [
            "GitHub reports the head as behind the base, and while it is GitHub does not say whether the checks from outside GitHub Actions passed; bring the base into the head and run this again"
        ]
    elif pull_request.merge_state == UNKNOWN_MERGE_STATE:
        return ["GitHub has not finished working out whether everything on its head passed; run this again in a minute"]
    else:
        return [f"GitHub reports its merge state as {pull_request.merge_state.lower() or 'empty'}"]


def describe_unpassed(pull_request: PullRequest) -> str:
    unpassed = [
        f"{read_check_name(entry)!r} is {describe_check(entry)}"
        for entry in pull_request.checks
        if not is_github_passing(entry)
    ]

    return ", ".join(unpassed) if unpassed else OUTSIDE_ACTIONS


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
    """Wait until every required check on the head has finished, passed or not, re-running up to MAX_RERUNS times
    each one GitHub cancelled for want of a runner; the merge step then judges the pull request as last read.

    A round waits again only after a re-run it asked for, which MAX_RERUNS bounds per head, or after a change it saw
    at a poll, such as another attempt someone else started, so every further round spends wait time.
    """
    pull_request = view_pull_request(str(number))
    required = read_base_policy(root, pull_request.base).required_checks
    finished = wait_for_finished_checks(pull_request, required, limit)
    recovery = recover_unacquired_checks(root, finished, required, limit, holds_lock)

    while recovery.waits_again and limit.has_time_left():
        finished = wait_for_finished_checks(recovery.pull_request, required, limit)
        recovery = recover_unacquired_checks(root, finished, required, limit, holds_lock)
    return recovery.pull_request


def wait_for_finished_checks(pull_request: PullRequest, required: Sequence[str], limit: WaitLimit) -> PullRequest:
    current = pull_request

    while is_waiting_for_checks(current, required) and limit.has_time_left():
        time.sleep(limit.poll_seconds)
        current = view_pull_request(str(current.number))
    return current


def recover_unacquired_checks(
    root: Path,
    pull_request: PullRequest,
    required: Sequence[str],
    limit: WaitLimit,
    holds_lock: bool,
) -> Recovery:
    """Re-run each required check GitHub cancelled for want of a runner, after a pause that grows with each attempt
    (user decision, 2026-12-01; up to MAX_RERUNS times since 2026-12-15).

    Reads nothing more when no required check was cancelled, re-runs nothing while another check did not pass,
    since the merge would stop on it anyway, and leaves every check it cannot vouch for to the merge step, which
    reports it as before.
    """
    names = list_cancelled_names(pull_request, required)
    unpassed = list_unpassed_names(pull_request, required, names)

    if not names or not is_still_mergeable(pull_request):
        return Recovery(pull_request, False)
    elif not limit.has_time_left():
        print_problems(NOT_RERUN_HEADING, [WAIT_OVER])
        return Recovery(pull_request, False)
    elif unpassed:
        print_problems(
            NOT_RERUN_HEADING, [f"{name!r} did not pass, so the merge would stop on it" for name in unpassed]
        )
        return Recovery(pull_request, False)
    else:
        found = [find_unacquired_check(pull_request, name) for name in names]
        eligible = [check for check in found if check is not None]
        shared = list_shared_run_problems(eligible)

        if len(eligible) == len(names) and not shared:
            return judge_and_pause(root, pull_request, eligible, required, limit, holds_lock)
        elif shared:
            print_problems(NOT_RERUN_HEADING, shared)
            return Recovery(pull_request, False)
        else:
            return Recovery(pull_request, False)


def list_unpassed_names(pull_request: PullRequest, required: Sequence[str], cancelled: Sequence[str]) -> list[str]:
    """Checks other than the cancelled required ones that did not pass: a required one not passed on every latest job
    of its name, and any other job that ended without passing, which GitHub's merge state then reports."""
    required_unpassed = [name for name in required if name not in cancelled and not is_name_passed(pull_request, name)]
    other_unpassed = {
        read_check_name(entry)
        for entry in pull_request.checks
        if read_check_name(entry) not in required and is_finished(entry) and not is_github_passing(entry)
    }

    return [*required_unpassed, *sorted(other_unpassed)]


def is_name_passed(pull_request: PullRequest, name: str) -> bool:
    entries = [entry for entry in pull_request.checks if read_check_name(entry) == name]

    return bool(entries) and all(is_passed(entry) for entry in entries)


def list_shared_run_problems(checks: Sequence[CancelledCheck]) -> list[str]:
    """Re-running one job starts a new attempt of its whole workflow run, so a second job of that run cannot be asked
    for until the first finishes; such checks are left to the session."""
    run_ids = [check.run_id for check in checks]

    return [
        f"{run_ids.count(run_id)} of them belong to workflow run {run_id}, and re-running one job starts a new attempt of the whole run"
        for run_id in sorted(set(run_ids))
        if run_ids.count(run_id) > 1
    ]


def judge_and_pause(
    root: Path,
    pull_request: PullRequest,
    checks: Sequence[CancelledCheck],
    required: Sequence[str],
    limit: WaitLimit,
    holds_lock: bool,
) -> Recovery:
    """Judge the workflows before the pause too, so a repository whose re-run workflow_rerun.py cannot vouch for is
    refused at once rather than after minutes of pause (personal-website, 2026-12-31: a Pages deploy file made every
    re-run there wait 2 minutes, then refused); the judgment inside the lock after the pause still decides. A wait too
    short for the pause is left to pause_and_rerun to report, judging nothing."""
    refusals = list_workflow_refusals(root, checks, limit) if is_pause_within_wait(checks, limit) else []

    if refusals:
        print_problems(NOT_RERUN_HEADING, refusals)
        return read_recovery_after_refusal(pull_request, required)
    else:
        return pause_and_rerun(root, pull_request, checks, required, limit, holds_lock)


def pause_and_rerun(
    root: Path,
    pull_request: PullRequest,
    checks: Sequence[CancelledCheck],
    required: Sequence[str],
    limit: WaitLimit,
    holds_lock: bool,
) -> Recovery:
    """Pause before asking, longer at each attempt, since the runner shortage lasts minutes, and ask only when the
    pull request still shows the same cancelled checks once the pause ends."""
    pause_seconds = read_pause_seconds(checks)

    if is_pause_within_wait(checks, limit):
        latest = pause_before_rerun(pull_request, required, time.monotonic() + pause_seconds, limit)

        return rerun_after_pause(root, pull_request, latest, checks, required, limit, holds_lock)
    else:
        print_problems(
            NOT_RERUN_HEADING, [f"the wait ends before the {pause_seconds:.0f}-second pause before the re-run"]
        )
        return Recovery(pull_request, False)


def read_pause_seconds(checks: Sequence[CancelledCheck]) -> float:
    return RERUN_DELAY_SECONDS[max(check.attempt for check in checks) - FIRST_ATTEMPT]


def is_pause_within_wait(checks: Sequence[CancelledCheck], limit: WaitLimit) -> bool:
    return limit.read_seconds_left() > read_pause_seconds(checks)


def pause_before_rerun(
    pull_request: PullRequest,
    required: Sequence[str],
    pause_end: float,
    limit: WaitLimit,
) -> PullRequest:
    """Read the pull request at each poll of the pause, ending it early once something changed."""
    current = pull_request

    while is_unchanged_since(pull_request, current, required) and time.monotonic() < pause_end:
        time.sleep(min(limit.poll_seconds, max(pause_end - time.monotonic(), 0.0)))
        current = view_pull_request(str(pull_request.number))
    return current


def rerun_after_pause(
    root: Path,
    before: PullRequest,
    latest: PullRequest,
    checks: Sequence[CancelledCheck],
    required: Sequence[str],
    limit: WaitLimit,
    holds_lock: bool,
) -> Recovery:
    """Ask for the re-runs when nothing changed during the pause; otherwise wait for what did change, such as an
    attempt someone else started or a new head, instead of ending on the pull request as it was before the pause."""
    if is_unchanged_since(before, latest, required):
        rerun = request_reruns(root, before, checks, required, limit, holds_lock)

        if rerun:
            return wait_after_rerun(before, rerun, required, limit)
        else:
            return read_recovery_after_refusal(before, required)
    else:
        print("The pull request changed while waiting to re-run its cancelled checks; reading it again.")
        return Recovery(latest, is_still_mergeable(latest))


def read_recovery_after_refusal(pull_request: PullRequest, required: Sequence[str]) -> Recovery:
    """A request held back, perhaps by an attempt another clone just started or a new head: wait for it when the
    checks run again or the head moved, so the next round judges the new head."""
    latest = view_pull_request(str(pull_request.number))
    moved = latest.head_commit != pull_request.head_commit

    return Recovery(latest, is_still_mergeable(latest) and (moved or is_waiting_for_checks(latest, required)))


def list_cancelled_names(pull_request: PullRequest, required: Sequence[str]) -> list[str]:
    names = [
        read_check_name(entry) for entry in pull_request.checks if entry.get(CONCLUSION_FIELD) == CANCELLED_CONCLUSION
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
    """The latest attempt of the check as the job to re-run, once every attempt of it shows no runner took it."""
    jobs = read_named_jobs(head, name)

    check_refusal(list_unacquired_problems(jobs))
    check_refusal([problem for job in jobs for problem in list_cancelled_job_problems(job)])
    latest = jobs[-1]
    run_id = int(latest[RUN_ID_FIELD])

    check_refusal(list_attempt_problems(run_id, len(jobs)))
    return CancelledCheck(name=name, job_id=int(latest[ID_FIELD]), run_id=run_id, attempt=len(jobs))


def read_named_jobs(head: str, name: str) -> list[dict[str, Any]]:
    """Every attempt of this check on the head, across workflow runs, oldest attempt first.

    A job re-run lists every job of the run again under new ids, a copy of each job it did not re-run included
    (run 47857324099, read 2026-12-15), so a check copied into another check's re-run counts as an attempt too.
    """
    jobs = [job for job in read_head_records(head).jobs if read_check_name(job) == name]

    return sorted(jobs, key=read_job_attempt)


def read_job_attempt(job: dict[str, Any]) -> int:
    return int(job.get(ATTEMPT_FIELD) or FIRST_ATTEMPT)


def list_unacquired_problems(jobs: Sequence[dict[str, Any]]) -> list[str]:
    attempts = [read_job_attempt(job) for job in jobs]
    ended = [str(job.get(CONCLUSION_FIELD)) for job in jobs if job.get(CONCLUSION_FIELD) != CANCELLED_CONCLUSION]

    if len({job.get(RUN_ID_FIELD) for job in jobs}) != 1 or attempts != list(range(FIRST_ATTEMPT, len(jobs) + 1)):
        listing = ", ".join(str(attempt) for attempt in attempts)

        return [
            f"it has {len(jobs)} runs on this commit, from attempt {listing} of their workflow runs, not one per attempt of one run from the first, so another run or re-run exists"
        ]
    elif ended:
        return [f"its run ended {', '.join(ended)}, not cancelled"]
    elif len(jobs) > MAX_RERUNS:
        return [f"it was re-run {len(jobs) - 1} times already, the most this script asks"]
    else:
        return []


def list_cancelled_job_problems(job: dict[str, Any]) -> list[str]:
    job_id = int(job[ID_FIELD])

    return list_job_problems(job, job_id) or list_annotation_problems(job_id)


def list_job_problems(job: dict[str, Any], job_id: int) -> list[str]:
    url = str(job.get("check_run_url") or "")
    runner = job.get("runner_id")
    steps = job.get("steps")

    if not url.endswith(f"/check-runs/{job_id}") or not isinstance(job.get(RUN_ID_FIELD), int):
        return ["GitHub's job record does not match the check"]
    elif not isinstance(steps, list):
        return ["GitHub's job record does not show whether it ran a step"]
    elif runner not in (None, NO_RUNNER) or steps:
        return ["a runner took it, so it was cancelled for another reason"]
    else:
        return []


def list_annotation_problems(job_id: int) -> list[str]:
    annotations = read_annotations(job_id)

    if not is_list_of_objects(annotations):
        raise CommandError("GitHub's annotations are not a list of notes")
    elif any(is_unacquired_annotation(entry) for entry in annotations):
        return []
    else:
        return ["GitHub did not note that no hosted runner took it"]


def read_annotations(job_id: int) -> Any:
    """GitHub's notes on the job, part of its check records, which only a key that reads those can read."""
    try:
        return read_json(["gh", "api", ANNOTATIONS_PATH.format(job=job_id)])
    except CommandError as error:
        raise CommandError(f"{error}{describe_key_refusal(error, ANNOTATIONS_ACCESS_HINT)}") from error


def is_unacquired_annotation(entry: dict[str, Any]) -> bool:
    return entry.get("annotation_level") == FAILURE_LEVEL and UNACQUIRED_MESSAGE in str(entry.get("message") or "")


def is_list_of_objects(data: Any) -> bool:
    return isinstance(data, list) and all(isinstance(entry, dict) for entry in data)


def list_attempt_problems(run_id: int, check_attempt: int) -> list[str]:
    """A run past the check's latest attempt was re-run already, by a person or by a request whose answer was lost."""
    attempt = read_json(["gh", "api", RUN_PATH.format(run=run_id)]).get("run_attempt")

    if attempt == check_attempt:
        return []
    else:
        return [
            f"its workflow run is on attempt {attempt}, past the check's attempt {check_attempt}, so it was re-run already"
        ]


def request_reruns(
    root: Path,
    pull_request: PullRequest,
    checks: Sequence[CancelledCheck],
    required: Sequence[str],
    limit: WaitLimit,
    holds_lock: bool,
) -> list[CancelledCheck]:
    """Check again and judge the workflows inside the lock, record each request in this clone before sending it, so
    the sessions sharing the clone ask GitHub once per head, check, and attempt even when an answer is lost."""
    try:
        with hold_rerun_lock(root, limit, holds_lock):
            problems = list_request_problems(root, pull_request, checks, required, limit)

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
    required: Sequence[str],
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
        elif not is_unchanged_since(pull_request, current, required):
            return [LOCK_WAIT_CHANGE]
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
    problems = [
        f"{check.name!r}: {problem}" for check in checks for problem in list_check_problems_again(head, check, asked)
    ]

    return problems or list_workflow_refusals(root, checks, limit)


def list_workflow_refusals(root: Path, checks: Sequence[CancelledCheck], limit: WaitLimit) -> list[str]:
    """workflow_rerun.py's reasons against re-running the checks' workflow runs, judged on the workflows as they are
    now; empty when it allows every one."""
    deadline = min(limit.deadline, time.monotonic() + RERUN_JUDGMENT_SECONDS)
    run_ids = sorted({check.run_id for check in checks})

    return [reason for run_id in run_ids for reason in judge_rerun(str(run_id), root, deadline).reasons]


def list_check_problems_again(head: str, check: CancelledCheck, asked: Sequence[str]) -> list[str]:
    jobs = read_named_jobs(head, check.name)

    if make_rerun_key(head, check.name, check.attempt) in asked:
        return ["this clone already asked GitHub to re-run this attempt of it on this commit"]
    elif len(jobs) != check.attempt:
        return [f"it now has {len(jobs)} attempts on this commit, not {check.attempt}, so another re-run started"]
    else:
        return [*list_unacquired_problems(jobs), *list_attempt_problems(check.run_id, check.attempt)]


def send_rerun(root: Path, head: str, check: CancelledCheck, limit: WaitLimit) -> bool:
    key = make_rerun_key(head, check.name, check.attempt)

    if not limit.has_time_left():
        print(f"Not re-running {check.name!r}: {WAIT_OVER}.")
        return False
    elif save_rerun_record(root, key):
        return post_rerun(root, check, key)
    else:
        return False


def post_rerun(root: Path, check: CancelledCheck, key: str) -> bool:
    try:
        run_required(["gh", "api", RERUN_PATH.format(job=check.job_id), "--method", "POST"])
        print(
            f"GitHub cancelled {check.name!r} because no hosted runner took it; re-running it ({check.attempt} of at most {MAX_RERUNS} re-runs, job {check.job_id})."
        )
        return True
    except CommandStartError as error:
        print(f"Asking GitHub to re-run {check.name!r} could not start ({error}), so nothing was sent.")
        remove_rerun_record(root, key)
        return False
    except CommandError as error:
        print(f"Asking GitHub to re-run {check.name!r} failed ({error}); it may or may not have started, so it is not asked again.")
        return False


def make_rerun_key(head: str, name: str, attempt: int) -> str:
    """The first attempt keeps the key the single re-run used, so records from before 2026-12-15 still count."""
    if attempt == FIRST_ATTEMPT:
        return f"{head} {name}"
    else:
        return f"{head} {name} #{attempt}"


def read_rerun_record(root: Path) -> list[str]:
    """The re-runs this clone asked for, one per head, check, and attempt, kept before each request is sent."""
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
        write_rerun_record(root, [*read_rerun_record(root), key][-MAX_RERUN_RECORDS:])
        return True
    except (OSError, CommandError) as error:
        print(f"Not re-running the cancelled check: could not record the request ({error}).")
        return False


def remove_rerun_record(root: Path, key: str) -> None:
    """A request that could not start sent nothing, so its record goes and the next run may ask again."""
    try:
        write_rerun_record(root, [kept for kept in read_rerun_record(root) if kept != key])
    except (OSError, CommandError) as error:
        print(f"Could not take the unsent re-run out of the record ({error}), so this clone does not ask for it again.")


def write_rerun_record(root: Path, keys: list[str]) -> None:
    path = read_common_git_directory(root) / RERUN_RECORD_FILE
    temporary = path.with_name(f"{path.name}.{os.getpid()}")

    temporary.write_text(json.dumps(keys, indent=1), encoding=ENCODING)
    os.replace(temporary, path)


def wait_after_rerun(
    pull_request: PullRequest,
    rerun: Sequence[CancelledCheck],
    required: Sequence[str],
    limit: WaitLimit,
) -> Recovery:
    """Wait for the attempt asked for to finish; when it never shows, stop on the pull request as last read, or follow
    a new head, rather than judge the cancel it replaced again."""
    outcome, current = wait_for_new_attempts(pull_request, rerun, limit)

    if outcome == AttemptWait.NEW_ATTEMPT:
        return Recovery(wait_for_finished_checks(current, required, limit), True)
    else:
        print(f"Re-run requested, but its new attempt was not confirmed: {outcome.value}.")
        return Recovery(current, outcome == AttemptWait.HEAD_MOVED and is_still_mergeable(current))


def wait_for_new_attempts(
    pull_request: PullRequest,
    rerun: Sequence[CancelledCheck],
    limit: WaitLimit,
) -> tuple[AttemptWait, PullRequest]:
    """GitHub answers the re-run before its job records show the new attempt; wait until they show every one."""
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
    """The head shows this check once, as another job of the same workflow run."""
    entries = [entry for entry in pull_request.checks if read_check_name(entry) == check.name]

    return len(entries) == 1 and entries[0][RUN_ID_FIELD] == check.run_id and entries[0][ID_FIELD] != check.job_id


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
    """GitHub works out whether an open pull request merges cleanly, and its merge state, after its base moves; wait
    for both answers.

    GitHub answers UNKNOWN for a merged pull request every time, so only an open one is waited for.
    """
    current = pull_request

    while current.state == OPEN_STATE and is_merge_unknown(current) and limit.has_time_left():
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

    The merge commit exists only on GitHub, and the gate-change warning reads it from this clone.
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
            problems.append(
                f"the required check {name!r} has not run on the pull request's latest commit as a GitHub Actions job; checks from elsewhere are not read"
            )
    return problems


def read_remote_branch_tip(branch: str) -> str:
    return run_required(["gh", "api", f"repos/{{owner}}/{{repo}}/git/ref/heads/{branch}", "--jq", ".object.sha"])


def report_head_branch(root: Path, pull_request: PullRequest) -> None:
    """Say whether GitHub keeps the merged head branch, and hand it on as a follow-up when it does.

    GitHub's documentation does not say whether its automatic deletion runs for
    merges through the API (read 2026-11-30), and it deletes after the merge, so
    this line shows what happened; only the repository's admins read the setting.
    The setting is off by default in each new repository, and no step turned it on
    when startup switched to pull requests, so merged branches piled up there
    (master's decision, 2026-12-30). This script does not turn it on, since the
    shell guard asks before that command; it leaves the follow-up the daily reminder
    reads in the repository's notes index.
    """
    branch = pull_request.head_branch

    try:
        setting = run_required(["gh", "api", REPOSITORY_PATH, "--jq", AUTO_DELETE_FIELD])
    except CommandError as error:
        print(f"Could not read whether GitHub keeps {branch} ({error}); the merge is done.")
        record_kept_branches(root, pull_request, AUTO_DELETE_UNREAD_WORDS)
    else:
        report_setting(root, pull_request, setting)


def report_setting(root: Path, pull_request: PullRequest, setting: str) -> None:
    branch = pull_request.head_branch

    if setting == AUTO_DELETE_ON:
        report_automatic_deletion(branch)
    elif setting:
        print(f"GitHub keeps {branch}: its automatic deletion of merged branches is off.")
        record_kept_branches(root, pull_request, AUTO_DELETE_OFF_WORDS)
    else:
        print(f"GitHub keeps {branch} unless its automatic deletion is on, which only the repository's admins see.")
        record_kept_branches(root, pull_request, AUTO_DELETE_HIDDEN_WORDS)


def record_kept_branches(root: Path, pull_request: PullRequest, reason: str) -> None:
    """Auxiliary to the merge, so any failure here only says so and never changes the merge's result or skips the
    branch sweep after it."""
    try:
        checkout = read_original_checkout(root) or root
        repository = read_repository_name(pull_request.url)
        marker = AUTO_DELETE_MARKER.format(repository=repository)
        row = FollowUpRow(
            marker=marker,
            step=AUTO_DELETE_STEP.format(marker=marker, reason=reason, repository=repository),
            request=AUTO_DELETE_REQUEST.format(url=pull_request.url),
            approval=AUTO_DELETE_APPROVAL,
            owner=read_master_title(checkout),
        )

        print(AUTO_DELETE_RECORD_LINES[add_follow_up_row(checkout, row, datetime.date.today())])
    except Exception as error:
        print(f"Could not hand this on in the notes index ({error}); the merge is done.")


def read_repository_name(url: str) -> str:
    match = PULL_REQUEST_URL.search(url)

    return match.group("repository") if match else url


def read_master_title(root: Path) -> str:
    """The project master's current title from its role list; without one, the master is named by role."""
    titles = read_master_titles(root)

    return titles.current if titles is not None else DEFAULT_OWNER


def report_automatic_deletion(branch: str) -> None:
    """The setting is on, so a failed look at the branch says so and hands nothing on."""
    try:
        if is_remote_branch_present(branch):
            print(f"GitHub still had {branch} right after the merge; its automatic deletion may come a moment later.")
        else:
            print(f"GitHub deleted {branch} after the merge.")
    except CommandError as error:
        print(f"GitHub deletes merged branches here, but whether it deleted {branch} could not be read ({error}).")


def run_branch_sweep(root: Path) -> None:
    """The merge's last step, in a process of its own under the command deadline, so a missing, broken, failing, or
    stuck sweep never changes the merge's result or exit code."""
    arguments = [sys.executable, str(SWEEP_SCRIPT), "--after-merge", "--lock-wait", str(SWEEP_LOCK_WAIT_SECONDS)]

    try:
        result = run_script(arguments, root)
    except CommandError as error:
        print(f"Branch sweep stopped ({error}); the next merge sweeps again.")
    else:
        print(result.stdout + result.stderr, end="")
        if result.returncode != EXIT_DONE:
            print(f"Branch sweep stopped (exit {result.returncode}); the next merge sweeps again.")


def is_remote_branch_present(branch: str) -> bool:
    return bool(run_required(["git", "ls-remote", REMOTE, BRANCH_REF_PREFIX + branch]))


def read_check_name(entry: dict[str, Any]) -> str:
    return str(entry.get(NAME_FIELD) or "")


def shorten_commit(commit: str) -> str:
    return commit[:SHORT_COMMIT_LENGTH]


def describe_check(entry: dict[str, Any]) -> str:
    if is_finished(entry):
        return str(entry.get(CONCLUSION_FIELD) or "finished without a result")
    else:
        return str(entry.get(STATUS_FIELD) or "not started")


def send_merge(pull_request: PullRequest) -> None:
    """A merge command stopped before it answered may have merged on GitHub, and so may one whose connection broke
    after GitHub took it; the next run reads the state first (merge_when_ready), so it finishes that merge instead of
    making a second one. One that could not start did nothing, so its error stays as it was."""
    arguments = [
        "gh",
        "pr",
        "merge",
        str(pull_request.number),
        "--squash",
        "--match-head-commit",
        pull_request.head_commit,
    ]

    try:
        run_required(arguments)
    except CommandStartError:
        raise
    except CommandStoppedError as error:
        raise CommandStoppedError(
            f"{error}. Whether GitHub merged {pull_request.url} is not known; {MERGE_RERUN_NOTE}",
        ) from error
    except CommandError as error:
        raise CommandError(
            f"{error}. If the connection broke rather than GitHub refusing the merge, GitHub may have merged {pull_request.url} all the same; {MERGE_RERUN_NOTE}",
        ) from error


def read_sent_merge(pull_request: PullRequest) -> PullRequest:
    try:
        return view_pull_request(str(pull_request.number))
    except CommandError as error:
        raise CommandError(
            f"GitHub accepted the merge command for {pull_request.url}, but reading it back failed ({error}); {MERGE_RERUN_NOTE}",
        ) from error


def confirm_merge(root: Path, pull_request: PullRequest) -> str:
    """Wait until the fetched base branch contains the merge commit, so the next integration sees it."""
    if pull_request.state != MERGED_STATE or not pull_request.merge_commit:
        raise CommandError(f"GitHub does not report {pull_request.url} as merged")
    else:
        merge_commit = pull_request.merge_commit

        for _ in range(CONFIRM_ATTEMPTS):
            if has_merge_after_fetching(root, pull_request, merge_commit):
                return merge_commit
            else:
                time.sleep(CONFIRM_DELAY_SECONDS)
        raise CommandError(
            f"GitHub reports {pull_request.url} as merged, but {pull_request.base} on {REMOTE} does not contain "
            f"{shorten_commit(merge_commit)} yet; run this again to finish",
        )


def has_merge_after_fetching(root: Path, pull_request: PullRequest, merge_commit: str) -> bool:
    """GitHub already reports the pull request as merged here, so a read that fails says so, and that a rerun only
    finishes."""
    try:
        git(root, "fetch", "--quiet", REMOTE, pull_request.base)
        return is_ancestor(root, merge_commit, REMOTE_REF_PREFIX + pull_request.base)
    except CommandError as error:
        raise CommandError(
            f"GitHub reports {pull_request.url} as merged, but reading {pull_request.base} from {REMOTE} failed ({error}); running this again only finishes it and does not merge again",
        ) from error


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
                f"Warning: the merge landed on {shorten_commit(parent)}, not on the checked base {shorten_commit(checked_base)}; "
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
            git(original, "merge", "--ff-only", "--no-overwrite-ignore", "--quiet", merge_commit)
            print(f"Fast-forwarded {original} to {shorten_commit(merge_commit)}.")
    except CommandError as error:
        print(f"Could not update the original checkout ({error}); the merge itself is done.")


def check_refusal(problems: Sequence[str]) -> None:
    if problems:
        raise RerunRefusedError(problems)


def is_listing_page(data: Any, field: str) -> bool:
    return (
        isinstance(data, dict)
        and isinstance(data.get(TOTAL_COUNT_FIELD), int)
        and is_list_of_objects(data.get(field))
        and all(isinstance(entry.get(ID_FIELD), int) for entry in data[field])
    )


def is_run_record(run: dict[str, Any], head: str) -> bool:
    return (
        run.get(HEAD_SHA_FIELD) == head
        and isinstance(run.get(ATTEMPT_FIELD), int)
        and isinstance(run.get(STATUS_FIELD), str)
    )


def is_job_record(job: dict[str, Any], head: str, attempts: dict[int, Any]) -> bool:
    return (
        isinstance(job.get(RUN_ID_FIELD), int)
        and job[RUN_ID_FIELD] in attempts
        and job.get(HEAD_SHA_FIELD) == head
        and isinstance(job.get(ID_FIELD), int)
        and isinstance(job.get(ATTEMPT_FIELD), int)
        and isinstance(job.get(NAME_FIELD), str)
    )


def is_passed(entry: dict[str, Any]) -> bool:
    return is_finished(entry) and entry.get(CONCLUSION_FIELD) == SUCCESS


def is_github_passing(entry: dict[str, Any]) -> bool:
    """A job GitHub's merge state counts as passing, which a skipped or neutral one is; the gate itself is stricter."""
    return is_finished(entry) and entry.get(CONCLUSION_FIELD) in GITHUB_PASSING_CONCLUSIONS


def is_finished(entry: dict[str, Any]) -> bool:
    return entry.get(STATUS_FIELD) == COMPLETED_STATUS


def is_merge_unknown(pull_request: PullRequest) -> bool:
    return pull_request.mergeable == UNKNOWN_MERGEABLE or pull_request.merge_state == UNKNOWN_MERGE_STATE


def is_waiting_for_checks(pull_request: PullRequest, required: Sequence[str]) -> bool:
    """An open pull request without conflicts whose required checks have not all started and finished on its head,
    or whose merge state is not clean while no finished job explains it.

    GitHub starts no pull_request workflow on a head that conflicts with its base, so a check
    that has not started there never will; the merge step then reports the conflict. GitHub
    works out the merge state after the jobs finish, and a check from outside GitHub Actions
    may still run, so such a state is waited out until a finished job explains it or the wait ends.
    """
    return (
        pull_request.state == OPEN_STATE
        and pull_request.mergeable != CONFLICTING
        and (
            is_waiting_for_required_checks(pull_request, required)
            or is_waiting_for_runs(pull_request)
            or is_waiting_for_merge_state(pull_request)
        )
    )


def is_waiting_for_required_checks(pull_request: PullRequest, required: Sequence[str]) -> bool:
    """A required check that has not finished, or one not started while no finished run that did not pass explains it.

    A finished run starts no job later unless someone re-runs it, which is_waiting_for_runs then waits for, so a
    required check it would have held never appears, and the merge step refuses the head anyway, for that run or its
    jobs; such as a run GitHub ended before any job, which the spending cap may also cause (not seen live), or one whose
    failed first jobs left the required job unmade (review of personal-website's checks split, 2026-12-31: --wait would
    wait out its 120 minutes)."""
    entries = [entry for entry in pull_request.checks if read_check_name(entry) in required]
    started = {read_check_name(entry) for entry in entries}
    is_missing = not set(required) <= started

    return (is_missing and not has_finished_unpassed_run(pull_request)) or not all(
        is_finished(entry) for entry in entries
    )


def has_finished_unpassed_run(pull_request: PullRequest) -> bool:
    return any(is_finished(run) and not is_github_passing(run) for run in pull_request.runs)


def is_waiting_for_runs(pull_request: PullRequest) -> bool:
    return not all(is_run_settled(run, select_run_jobs(run, pull_request.checks)) for run in pull_request.runs)


def is_run_settled(run: dict[str, Any], jobs: Sequence[dict[str, Any]]) -> bool:
    """A finished run whose latest attempt GitHub already lists jobs for, or one that ran no job."""
    attempts = [job[ATTEMPT_FIELD] for job in jobs]

    return is_finished(run) and (not attempts or max(attempts) >= run[ATTEMPT_FIELD])


def is_run_ended_before_jobs(run: dict[str, Any], jobs: Sequence[dict[str, Any]]) -> bool:
    """A finished run that ran no job and did not pass, such as one GitHub could not start."""
    return is_finished(run) and not jobs and not is_github_passing(run)


def is_unchanged_since(before: PullRequest, current: PullRequest, required: Sequence[str]) -> bool:
    """The pull request still waits on the same head for nothing: the same required checks stay cancelled, no new
    attempt started, no other check ended without passing, and nothing else moved."""
    cancelled = list_cancelled_names(before, required)

    return (
        is_still_mergeable(current)
        and current.head_commit == before.head_commit
        and not is_waiting_for_checks(current, required)
        and list_cancelled_names(current, required) == cancelled
        and not list_unpassed_names(current, required, cancelled)
    )


def is_still_mergeable(pull_request: PullRequest) -> bool:
    return pull_request.state == OPEN_STATE and not pull_request.is_draft and pull_request.mergeable != CONFLICTING


def is_waiting_for_merge_state(pull_request: PullRequest) -> bool:
    """A merge state GitHub may still change, while no finished job or run already explains it."""
    return (
        pull_request.merge_state in SETTLING_MERGE_STATES
        and all(is_github_passing(entry) or not is_finished(entry) for entry in pull_request.checks)
        and not has_run_ended_before_jobs(pull_request)
    )


def has_run_ended_before_jobs(pull_request: PullRequest) -> bool:
    return any(is_run_ended_before_jobs(run, select_run_jobs(run, pull_request.checks)) for run in pull_request.runs)


def is_ready_to_bring_in_base(pull_request: PullRequest, required: Sequence[str], limit: WaitLimit) -> bool:
    """An open, cleanly merging pull request whose head passed its checks but lacks commits now on the base.

    A head whose checks failed, or a wait already over, is left as it is rather than
    given a merge commit nobody will wait for.
    """
    return (
        pull_request.state == OPEN_STATE
        and pull_request.mergeable == MERGEABLE
        and limit.has_time_left()
        and not list_head_problems(pull_request, required)
        and count_missing_base_commits(pull_request, read_remote_branch_tip(pull_request.base)) > 0
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
