#!/usr/bin/env python3
"""A stand-in for the few `gh` commands the merge and cleanup tools run, backed by a local bare repository.

Tests put a `gh` shim that runs this file first on PATH and point
GITHUB_DOUBLE_STATE at a folder holding state.json:

    {"remote": "<bare repository>",
     "pulls": {"1": {"head": "task-a", "base": "main", "state": "OPEN", "isDraft": false,
                     "mergeable": "MERGEABLE", "mergeCommit": null, "mergedHead": null, "body": ""}},
     "checks": {"<head commit>": [<GitHub Actions jobs>]},
     "checkSequences": {"<head commit>": [[<jobs>], [<jobs>], ...]},
     "mergeableSequences": {"1": ["UNKNOWN", "MERGEABLE"]},
     "mergeStateSequences": {"1": ["UNSTABLE", "CLEAN"]},
     "afterUpdateChecks": [[<jobs>], ...],
     "defaultChecks": [<jobs for any other head>],
     "earlierJobs": {"<head commit>": [<jobs of earlier attempts>]},
     "foreignChecks": {"<head commit>": [{"name": <name>, "state": "pending" | "success" | "skipped" | "failure"}]},
     "extraRuns": {"<head commit>": [<runs with no job yet>]},
     "runSequences": {"<run id>": [<run fields at each listing>, ...]},
     "runCountSequence": [<total_count of each run listing page>, ...], "pageSize": <entries per page>,
     "actionsReadable": true, "checksReadable": false,
     "mergeDelaySeconds": 0,
     "deleteBranchOnMerge": false,
     "jobs": {"<job id>": <REST job>}, "annotations": {"<job id>": [<annotations>]},
     "runs": {"<run id>": <REST workflow run>},
     "afterRerun": {"jobs": [[<jobs>], ...]},
     "afterReruns": [{"jobs": [[<jobs>], ...]}, ...],
     "rerunAnswer": "ok" | "refused" | "lost" | "lost-unseen",
     "selfHostedRunners": <count>, "ownerType": "User" | "Organization",
     "afterUpdateCancel": {"runId": <id>, "jobId": <id>}}

It answers as a fine-grained key does: GitHub's check records (the
statusCheckRollup field, check runs and suites, and annotations) are
refused with HTTP 403, so a tool that comes to rely on them fails here as
it fails on such a key (GitHub's documented limit, read 2026-12-01);
checksReadable opens the annotations, as a classic key reads them, and
actionsReadable false refuses GitHub Actions' records too, as a key
without Actions access. Commit statuses, which such a key reads with
Commit statuses access, are not answered, since the tool does not read them. Checks are GitHub Actions jobs: each pull
request read shows its head's jobs, which the Actions run and job listings
then answer with, every attempt of each run listed (earlierJobs holds those
before a re-run), and jobs a test gives without ids get ids of their head's
own run. The mergeStateStatus is worked out from those jobs and from
foreignChecks, the checks that come from outside GitHub Actions, unless
mergeStateSequences gives it. A run is worked out from its latest jobs, so
it is finished once they all are; runSequences changes what a run shows
apart from its jobs (a status, or an attempt whose jobs are not listed yet),
extraRuns adds runs with no job yet, pageSize splits the listings into
pages, and runCountSequence makes the run listing's count move between
pages, so a test can show GitHub's run, job, and merge-state records
disagreeing in time, as nothing in GitHub's documentation rules out.

A sequence answers each pull request read with its next item and then keeps
its last, so a test can show checks that are still running or a conflict
check GitHub has not finished; afterUpdateChecks becomes the check sequence
of the head each update-branch makes. Branch tips and the compare answer come from
the bare repository; a merge really squashes the head onto the base there,
and update-branch really merges the base into the head, so a test sees both
branches move exactly as GitHub would. Before each call it points
refs/pull/<number>/head at each open pull request's head, as GitHub keeps it
for every pull request, and a merge with deleteBranchOnMerge deletes the head
branch after that ref holds it. Each call is appended to calls.jsonl.
A job re-run (POST actions/jobs/<id>/rerun) raises its run's attempt, keeps the
job among the head's earlier jobs, and makes the next entry of afterReruns,
or afterRerun's jobs once that is empty, the head's check sequence;
"refused" fails without doing that, "lost" does it and still
fails, as a request whose answer never arrived, and "lost-unseen" fails while
GitHub's records do not show the new attempt yet. afterUpdateCancel records
GitHub's note and run for a job of the head update-branch makes that was
cancelled before a runner took it. Jobs are listed across attempts only with
filter=all, as GitHub lists only the latest attempt's otherwise.
Contents are read from the bare repository at the ref asked for.
An API path may name the repository repositoryUrl stands for, in any case, as
the command guards do, or gh's {owner}/{repo} placeholder, as the merge tool
does; another repository's path is not answered. `gh config get -h github.com
user` answers the user hosts.yml in gh's settings folder names, as gh reads it
without a network call.
The response shapes follow gh 2.103.3 (`gh pr view --json`, the REST compare,
ref, and update-branch endpoints) as read on 2026-11-13 and 2026-11-17, and
the REST workflow-run listing, run-job listing, job, annotation, run, and
contents endpoints as read on 2026-12-01. A pull request's commits field lists
the head's commits the base lacks, oldest first, cut at 100, as gh 2.106.0
reads them through commits(first: 100) (read 2026-12-14).
"""

from __future__ import annotations

import base64
import fcntl
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from urllib.parse import parse_qs, unquote, urlparse
from pathlib import Path
from typing import Any

STATE_VARIABLE = "GITHUB_DOUBLE_STATE"
STATE_FILE = "state.json"
CALLS_FILE = "calls.jsonl"
LOCK_FILE = "state.lock"
REF_PATH = "repos/{owner}/{repo}/git/ref/heads/"
COMPARE_PATH = "repos/{owner}/{repo}/compare/"
PULLS_PATH = "repos/{owner}/{repo}/pulls/"
REPOSITORY_PATH = "repos/{owner}/{repo}"
AUTO_DELETE_KEY = "deleteBranchOnMerge"
MERGED_SINCE_PREFIX = "merged:>="
MERGED_DAY_FORMAT = "%Y-%m-%d"
PULL_HEAD_REF = "refs/pull/{number}/head"
UPDATE_BRANCH_SUFFIX = "/update-branch"
EXPECTED_HEAD_FIELD = "expected_head_sha="
AFTER_UPDATE_CHECKS = "afterUpdateChecks"
URL_PREFIX = "https://github.com/owner/repo/pull/"
COMMITS_FIELD = "commits"
LISTED_COMMIT_LIMIT = 100
CHECK_RECORD_PATH = re.compile(
    r"^repos/\{owner\}/\{repo\}/(check-runs|check-suites|commits/[0-9a-f]+/(check-runs|check-suites))"
)
HEAD_RUNS_PATH = re.compile(r"^repos/\{owner\}/\{repo\}/actions/runs\?(.*)$")
RUN_JOBS_PATH = re.compile(r"^repos/\{owner\}/\{repo\}/actions/runs/(\d+)/jobs\?(.*)$")
JOB_PATH = re.compile(r"^repos/\{owner\}/\{repo\}/actions/jobs/(\d+)(/rerun)?$")
RUN_PATH = re.compile(r"^repos/\{owner\}/\{repo\}/actions/runs/(\d+)$")
ANNOTATIONS_PATH = re.compile(r"^repos/\{owner\}/\{repo\}/check-runs/(\d+)/annotations(\?.*)?$")
CONTENTS_PATH = re.compile(r"^repos/\{owner\}/\{repo\}/contents/(.+)\?ref=(.+)$")
RUNNERS_PATH = re.compile(r"^repos/\{owner\}/\{repo\}/actions/runners(\?.*)?$")
FILE_COMMITS_PATH = re.compile(r"^repos/\{owner\}/\{repo\}/commits\?(.*)$")
HEAD_PULLS_PATH = re.compile(r"^repos/\{owner\}/\{repo\}/commits/([0-9a-f]+)/pulls$")
ACTIONS_PREFIX = "repos/{owner}/{repo}/actions/"
ROLLUP_FIELD = "statusCheckRollup"
KEY_REFUSAL = "Resource not accessible by personal access token (HTTP 403)"
ACTIONS_READABLE_KEY = "actionsReadable"
CHECKS_READABLE_KEY = "checksReadable"
COMPLETED_STATUS = "completed"
SUCCESS_CONCLUSION = "success"
GITHUB_PASSING_CONCLUSIONS = (SUCCESS_CONCLUSION, "skipped", "neutral")
JOBS_PER_RUN = 100
DEFAULT_PAGE_SIZE = 100
PAGE_SIZE_KEY = "pageSize"
HOSTNAME_OPTION = "--hostname"
GITHUB_HOST = "github.com"
REPOSITORY_URL_COMMAND = ["repo", "view", "--json", "url", "--jq", ".url"]
REPOSITORY_URL_KEY = "repositoryUrl"
LOGIN_COMMAND = ["config", "get", "-h", GITHUB_HOST, "user"]
HOSTS_FILE = "hosts.yml"
HOST_LINE = f"{GITHUB_HOST}:"
USER_LINE = re.compile(r"^\s+user:\s*(\S+)\s*$")
GH_FOLDER = "gh"
GH_SETTINGS_VARIABLE = "GH_CONFIG_DIR"
USER_SETTINGS_VARIABLE = "XDG_CONFIG_HOME"
USER_SETTINGS_FOLDER = ".config"
API_DELAY_KEY = "apiDelaySeconds"
MERGE_DELAY_KEY = "mergeDelaySeconds"
DELAY_KEYS = (API_DELAY_KEY, MERGE_DELAY_KEY)
AFTER_UPDATE_CANCEL = "afterUpdateCancel"
CHECKS_WORKFLOW = ".github/workflows/checks.yml"
LOST_ANSWER = "connection reset before the answer"
UNACQUIRED_MESSAGE = "The job was not acquired by Runner of type hosted even after multiple attempts"
CHECK_RUN_URL = "https://api.github.com/repos/owner/repo/check-runs/{job}"
JOB_DETAILS_URL = "https://github.com/owner/repo/actions/runs/{run}/job/{job}"
ENCODING = "utf-8"
EXIT_FAILED = 1
EXIT_SUCCESS = 0


def main(arguments: Sequence[str]) -> int:
    folder = Path(os.environ[STATE_VARIABLE])

    with open(folder / CALLS_FILE, "a", encoding=ENCODING) as calls:
        calls.write(json.dumps({"argv": list(arguments), "cwd": os.getcwd()}) + "\n")
    with open(folder / LOCK_FILE, "a", encoding=ENCODING) as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        state = json.loads((folder / STATE_FILE).read_text(encoding=ENCODING))
        update_pull_refs(state)
        code = dispatch(state, list(arguments))
        (folder / STATE_FILE).write_text(json.dumps(state, indent=2), encoding=ENCODING)
        return code


def dispatch(state: dict[str, Any], arguments: list[str]) -> int:
    if arguments[:2] == ["pr", "view"]:
        return view_pull_request(state, arguments[2:])
    elif arguments[:2] == ["pr", "list"]:
        return list_pull_requests(state, arguments[2:])
    elif arguments[:2] == ["pr", "merge"]:
        return merge_pull_request(state, arguments[2:])
    elif arguments[:1] == ["api"] and HOSTNAME_OPTION in arguments[2:]:
        return answer_named_host_api(state, arguments[1], arguments[2:])
    elif arguments[:1] == ["api"]:
        return answer_api(state, read_api_path(state, arguments[1]), arguments[2:])
    elif arguments == REPOSITORY_URL_COMMAND:
        print(read_repository_url(state))
        return EXIT_SUCCESS
    elif arguments == LOGIN_COMMAND:
        return print_login()
    elif arguments[:2] == ["alias", "list"]:
        return EXIT_SUCCESS
    else:
        print(f"github_double: unsupported command {arguments}", file=sys.stderr)
        return EXIT_FAILED


def read_repository_url(state: dict[str, Any]) -> str:
    return state.get(REPOSITORY_URL_KEY, f"https://{GITHUB_HOST}/owner/repo")


def answer_named_host_api(state: dict[str, Any], path: str, options: list[str]) -> int:
    """A read naming its server, as the command guards send: it is answered only on the server the repository is on and
    only when its path names the repository, so a read that kept gh's placeholder fails here (code review,
    2026-12-22)."""
    host = urlparse(read_repository_url(state)).hostname or ""
    is_placeholder = path == REPOSITORY_PATH or path.startswith(f"{REPOSITORY_PATH}/")

    if options[:2] == [HOSTNAME_OPTION, host] and not is_placeholder:
        return answer_api(state, read_api_path(state, path), options[2:])
    else:
        print(f"github_double: no answer for {path} with {' '.join(options[:2])}", file=sys.stderr)
        return EXIT_FAILED


def read_api_path(state: dict[str, Any], path: str) -> str:
    """The path with the repository this double stands for written as gh's placeholder, which the answers below read."""
    named = f"repos/{urlparse(read_repository_url(state)).path.strip('/')}"
    is_named = path.lower() == named.lower() or path.lower().startswith(f"{named.lower()}/")

    return REPOSITORY_PATH + path[len(named) :] if is_named else path


def print_login() -> int:
    login = read_hosts_login(find_gh_folder() / HOSTS_FILE)

    if login:
        print(login)
        return EXIT_SUCCESS
    else:
        print(f"could not find key \"user\" for {GITHUB_HOST}", file=sys.stderr)
        return EXIT_FAILED


def find_gh_folder() -> Path:
    """gh's settings folder as gh finds it: GH_CONFIG_DIR, then XDG_CONFIG_HOME/gh, then ~/.config/gh."""
    gh_settings = os.environ.get(GH_SETTINGS_VARIABLE)
    user_settings = os.environ.get(USER_SETTINGS_VARIABLE)

    if gh_settings:
        return Path(gh_settings)
    elif user_settings:
        return Path(user_settings) / GH_FOLDER
    else:
        return Path.home() / USER_SETTINGS_FOLDER / GH_FOLDER


def read_hosts_login(path: Path) -> str | None:
    lines = path.read_text(encoding=ENCODING).splitlines() if path.is_file() else []
    start = lines.index(HOST_LINE) + 1 if HOST_LINE in lines else len(lines)
    block = itertools.takewhile(lambda line: not line or line[0].isspace(), lines[start:])
    matches = [match.group(1) for match in (USER_LINE.match(line) for line in block) if match]

    return matches[0] if matches else None


def view_pull_request(state: dict[str, Any], arguments: list[str]) -> int:
    selector = arguments[0] if arguments and not arguments[0].startswith("-") else None
    number = find_pull_number(state, selector)
    fields = arguments[arguments.index("--json") + 1].split(",")

    if number is None:
        print("no pull requests found for branch", file=sys.stderr)
        return EXIT_FAILED
    elif ROLLUP_FIELD in fields:
        print(f"GraphQL: {KEY_REFUSAL} ({ROLLUP_FIELD})", file=sys.stderr)
        return EXIT_FAILED
    else:
        record = describe_pull_request(state, number)
        print(json.dumps(select_fields(state["remote"], record, fields)))
        return 0


def list_pull_requests(state: dict[str, Any], arguments: list[str]) -> int:
    """Newest first like gh, filtered by --head, --base, --state (open by default), and a --search of
    "merged:>=<day>", and cut at --limit."""
    head = read_option(arguments, "--head")
    base = read_option(arguments, "--base")
    wanted_state = (read_option(arguments, "--state") or "open").upper()
    limit = int(read_option(arguments, "--limit") or "30")
    search = read_option(arguments, "--search") or ""
    since = search.removeprefix(MERGED_SINCE_PREFIX) if search.startswith(MERGED_SINCE_PREFIX) else ""
    fields = arguments[arguments.index("--json") + 1].split(",")
    records = [describe_pull_request(state, number) for number in sorted(state["pulls"], key=int, reverse=True)]
    matching = [
        record
        for record in records
        if record["state"] == wanted_state
        and head in (None, record["headRefName"])
        and base in (None, record["baseRefName"])
        and record["mergedAt"] >= since
    ]

    print(json.dumps([select_fields(state["remote"], record, fields) for record in matching[:limit]]))
    return 0


def select_fields(remote: str, record: dict[str, Any], fields: list[str]) -> dict[str, Any]:
    """Commits are read only when asked, since each read is a Git call and some tests record merged pull requests
    whose heads they never pushed."""
    commits = (
        {COMMITS_FIELD: list_pull_commits(remote, record["headRefOid"], record["baseRefName"])}
        if COMMITS_FIELD in fields
        else {}
    )
    shown = {**record, **commits}

    return {field: shown[field] for field in fields}


def list_pull_commits(remote: str, head: str, base: str) -> list[dict[str, str]]:
    """As gh lists them: the head's commits the base lacks, oldest first, only the first 100, as its
    commits(first: 100) query reads them (gh 2.106.0, read 2026-12-14)."""
    listed = run_git(remote, ["rev-list", "--reverse", head, "--not", f"refs/heads/{base}"]).split()

    return [{"oid": commit} for commit in listed[:LISTED_COMMIT_LIMIT]]


def read_option(arguments: list[str], name: str) -> str | None:
    return arguments[arguments.index(name) + 1] if name in arguments else None


def merge_pull_request(state: dict[str, Any], arguments: list[str]) -> int:
    number = arguments[0]
    pull = state["pulls"][number]
    expected_head = arguments[arguments.index("--match-head-commit") + 1]
    head = read_branch_tip(state, pull["head"])

    time.sleep(float(state.get(MERGE_DELAY_KEY, 0)))
    if pull["state"] != "OPEN" or head != expected_head:
        print("Pull request head has changed or the pull request is not open", file=sys.stderr)
        return EXIT_FAILED
    else:
        pull["mergeCommit"] = squash_onto_base(state["remote"], pull["base"], pull["head"])
        pull["mergedHead"] = head
        pull["state"] = "MERGED"
        pull["mergedAt"] = time.strftime(MERGED_DAY_FORMAT, time.gmtime())
        run_git(state["remote"], ["update-ref", PULL_HEAD_REF.format(number=number), head])
        if state.get(AUTO_DELETE_KEY, False):
            run_git(state["remote"], ["update-ref", "-d", f"refs/heads/{pull['head']}", head])
        return 0


def answer_api(state: dict[str, Any], path: str, options: list[str]) -> int:
    time.sleep(state.get(API_DELAY_KEY, 0))
    actions_answer = answer_actions_api(state, path, options)

    if actions_answer is not None:
        return actions_answer
    elif path.startswith(REF_PATH):
        tip = read_branch_tip(state, path[len(REF_PATH) :])
        print(tip if "--jq" in options else json.dumps({"object": {"sha": tip}}))
        return 0
    elif path.startswith(COMPARE_PATH):
        base, head = path[len(COMPARE_PATH) :].split("...")
        return compare_commits(state["remote"], base, head, options)
    elif path.startswith(PULLS_PATH) and path.endswith(UPDATE_BRANCH_SUFFIX):
        return update_pull_branch(state, path[len(PULLS_PATH) : -len(UPDATE_BRANCH_SUFFIX)], options)
    elif path == REPOSITORY_PATH and options == ["--jq", ".delete_branch_on_merge"]:
        print(json.dumps(bool(state.get(AUTO_DELETE_KEY, False))))
        return 0
    elif path == REPOSITORY_PATH and not options:
        owner = {"type": state.get("ownerType", "User")}
        deletes = bool(state.get(AUTO_DELETE_KEY, False))

        print(json.dumps({"default_branch": "main", "owner": owner, "delete_branch_on_merge": deletes}))
        return 0
    else:
        print(f"github_double: unsupported API path {path}", file=sys.stderr)
        return EXIT_FAILED


def answer_actions_api(state: dict[str, Any], path: str, options: list[str]) -> int | None:
    """The Actions run, job, annotation, runner, and contents endpoints, or None for another path; GitHub's check
    records are refused as a fine-grained key is refused them."""
    head_runs = HEAD_RUNS_PATH.match(path)
    run_jobs = RUN_JOBS_PATH.match(path)
    job = JOB_PATH.match(path)
    run = RUN_PATH.match(path)
    annotations = ANNOTATIONS_PATH.match(path)
    contents = CONTENTS_PATH.match(path)
    runners = RUNNERS_PATH.match(path)
    file_commits = FILE_COMMITS_PATH.match(path)
    head_pulls = HEAD_PULLS_PATH.match(path)

    if annotations and state.get(CHECKS_READABLE_KEY, False):
        return print_json(state.get("annotations", {}).get(annotations.group(1), []))
    elif CHECK_RECORD_PATH.match(path) or (
        path.startswith(ACTIONS_PREFIX) and not state.get(ACTIONS_READABLE_KEY, True)
    ):
        print(KEY_REFUSAL, file=sys.stderr)
        return EXIT_FAILED
    elif runners:
        return print_json({"total_count": state.get("selfHostedRunners", 0), "runners": []})
    elif file_commits:
        return print_last_change(state["remote"], parse_qs(file_commits.group(1)))
    elif head_pulls:
        return print_json(list_head_pulls(state, head_pulls.group(1)))
    elif head_runs:
        return answer_head_runs(state, parse_qs(head_runs.group(1)))
    elif run_jobs:
        return answer_run_jobs(state, int(run_jobs.group(1)), parse_qs(run_jobs.group(2)))
    elif job and job.group(2):
        return rerun_job(state, job.group(1)) if "POST" in options else EXIT_FAILED
    elif job:
        return print_record(state.get("jobs", {}).get(job.group(1)))
    elif run:
        return print_record(state.get("runs", {}).get(run.group(1)))
    elif contents:
        return print_contents(state["remote"], unquote(contents.group(1)), unquote(contents.group(2)))
    else:
        return None


def answer_head_runs(state: dict[str, Any], query: dict[str, list[str]]) -> int:
    """A page of the head's runs, with runCountSequence's next count in place of the true one while it lasts."""
    runs = list_head_runs(state, query["head_sha"][0])
    total = take_next(state.get("runCountSequence"), len(runs))

    return print_json({"total_count": total, "workflow_runs": cut_page(state, runs, query)})


def answer_run_jobs(state: dict[str, Any], run_id: int, query: dict[str, list[str]]) -> int:
    jobs = list_run_jobs(state, run_id, query)

    return print_json({"total_count": len(jobs), "jobs": cut_page(state, jobs, query)})


def cut_page(state: dict[str, Any], entries: list[dict[str, Any]], query: dict[str, list[str]]) -> list[dict[str, Any]]:
    """The page asked for, of the size asked for or of pageSize, which a test sets to make several pages."""
    size = int(state.get(PAGE_SIZE_KEY, query.get("per_page", [DEFAULT_PAGE_SIZE])[0]))
    page = int(query.get("page", [1])[0])

    return entries[(page - 1) * size : page * size]


def list_head_runs(state: dict[str, Any], head: str) -> list[dict[str, Any]]:
    """One run for each run the head's jobs belong to, worked out from its latest jobs, then extraRuns, runs with no
    job yet; runs gives a run's fixed fields, and runSequences what it shows at each listing, apart from its jobs."""
    shown = read_shown_jobs(state, head)
    run_ids = sorted({job["run_id"] for job in list_head_jobs(state, head)})
    derived = [make_run(head, run_id, [job for job in shown if job["run_id"] == run_id]) for run_id in run_ids]
    extra = [{**make_run(head, run["id"], []), **run} for run in state.get("extraRuns", {}).get(head, [])]

    return [
        {
            **run,
            **state.get("runs", {}).get(str(run["id"]), {}),
            **take_next(state.get("runSequences", {}).get(str(run["id"])), {}),
        }
        for run in [*derived, *extra]
    ]


def list_run_jobs(state: dict[str, Any], run_id: int, query: dict[str, list[str]]) -> list[dict[str, Any]]:
    """The run's jobs on whichever head shows them, every attempt with filter=all and the latest one otherwise."""
    read = list_head_jobs if query.get("filter") == ["all"] else read_shown_jobs

    return [job for head in list_known_heads(state) for job in read(state, head) if job["run_id"] == run_id]


def list_head_jobs(state: dict[str, Any], head: str) -> list[dict[str, Any]]:
    """Every attempt of the head's jobs: those before a re-run, then those the last pull request read showed, each
    job once, as GitHub lists a job that a re-run has not replaced yet."""
    shown = read_shown_jobs(state, head)
    shown_ids = {job["id"] for job in shown}
    earlier = complete_jobs(state, head, state.get("earlierJobs", {}).get(head, []))

    return [*(job for job in earlier if job["id"] not in shown_ids), *shown]


def read_shown_jobs(state: dict[str, Any], head: str) -> list[dict[str, Any]]:
    """The jobs the last pull request read showed for the head, or those the next read will show."""
    shown = state.get("shownChecks", {})
    sequence = state.get("checkSequences", {}).get(head)
    upcoming = sequence[0] if sequence else state.get("checks", {}).get(head, state.get("defaultChecks", []))

    return complete_jobs(state, head, shown.get(head, upcoming))


def complete_jobs(state: dict[str, Any], head: str, jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Jobs as GitHub lists them, with the ids, head, attempt, and runner a test leaves out; ids a test leaves out
    belong to a run of the head's own."""
    own_run = int(head[:8], 16)
    runs = state.get("runs", {})
    completed = [{"run_id": own_run, "id": own_run * JOBS_PER_RUN + index, **job} for index, job in enumerate(jobs)]

    return [
        {
            "head_sha": head,
            "run_attempt": runs.get(str(job["run_id"]), {}).get("run_attempt", 1),
            "runner_id": 1,
            "steps": [{"name": "Set up job"}],
            "check_run_url": CHECK_RUN_URL.format(job=job["id"]),
            **job,
        }
        for job in completed
    ]


def list_known_heads(state: dict[str, Any]) -> list[str]:
    keys = ("shownChecks", "checks", "checkSequences", "earlierJobs")

    return sorted({head for key in keys for head in state.get(key, {})})


def make_run(head: str, run_id: int, jobs: list[dict[str, Any]]) -> dict[str, Any]:
    """A run as GitHub lists it, finished once all of its latest jobs are, and ended as the first of them that did
    not pass."""
    finished = all(job.get("status") == COMPLETED_STATUS for job in jobs)

    return {
        "id": run_id,
        "name": "checks",
        "head_sha": head,
        "run_attempt": 1,
        "path": CHECKS_WORKFLOW,
        "event": "pull_request",
        "status": COMPLETED_STATUS if finished else "in_progress",
        "conclusion": derive_run_conclusion(jobs) if finished else None,
    }


def derive_run_conclusion(jobs: list[dict[str, Any]]) -> str:
    unpassed = [str(job.get("conclusion")) for job in jobs if not is_passing_job(job)]

    return unpassed[0] if unpassed else SUCCESS_CONCLUSION


def derive_merge_state(
    state: dict[str, Any], pull: dict[str, Any], head: str, jobs: list[dict[str, Any]], mergeable: str
) -> str:
    """GitHub's mergeStateStatus in a repository without rules: every job and every outside check must pass."""
    foreign = state.get("foreignChecks", {}).get(head, [])

    if pull.get("isDraft", False):
        return "DRAFT"
    elif mergeable == "CONFLICTING":
        return "DIRTY"
    elif mergeable == "UNKNOWN":
        return "UNKNOWN"
    elif all(is_passing_job(job) for job in jobs) and all(
        check["state"] in GITHUB_PASSING_CONCLUSIONS for check in foreign
    ):
        return "CLEAN"
    else:
        return "UNSTABLE"


def is_passing_job(job: dict[str, Any]) -> bool:
    return job.get("status") == COMPLETED_STATUS and job.get("conclusion") in GITHUB_PASSING_CONCLUSIONS


def print_last_change(remote: str, query: dict[str, list[str]]) -> int:
    commit = run_git(remote, ["log", "-1", "--format=%H", query["sha"][0], "--", query["path"][0]])

    return print_json([{"sha": commit}] if commit else [])


def list_head_pulls(state: dict[str, Any], head: str) -> list[dict[str, Any]]:
    return [
        {"number": int(number), "base": {"ref": pull["base"]}}
        for number, pull in state["pulls"].items()
        if read_branch_tip(state, pull["head"]) == head
    ]


def compare_commits(remote: str, base: str, head: str, options: list[str]) -> int:
    behind = run_git(remote, ["rev-list", "--count", f"{head}..{base}"])
    ahead = run_git(remote, ["rev-list", "--count", f"{base}..{head}"])
    status = {(True, True): "identical", (True, False): "ahead", (False, True): "behind"}.get(
        (behind == "0", ahead == "0"),
        "diverged",
    )

    if options:
        print(behind)
    else:
        print(json.dumps({"status": status, "behind_by": int(behind), "ahead_by": int(ahead)}))
    return EXIT_SUCCESS


def rerun_job(state: dict[str, Any], job_id: str) -> int:
    """Start a new attempt of the job's run as GitHub does, unless the test refuses it; "lost" starts it and fails."""
    answer = state.get("rerunAnswer", "ok")

    if answer == "refused":
        print("re-run refused (HTTP 403)", file=sys.stderr)
        return EXIT_FAILED
    elif answer == "lost-unseen":
        print(LOST_ANSWER, file=sys.stderr)
        return EXIT_FAILED
    else:
        head, job = next(
            (head, job)
            for head in list_known_heads(state)
            for job in read_shown_jobs(state, head)
            if job["id"] == int(job_id)
        )

        state["runs"][str(job["run_id"])]["run_attempt"] += 1
        state.setdefault("earlierJobs", {}).setdefault(head, []).append(job)
        state.setdefault("checkSequences", {})[head] = take_rerun_jobs(state)
        state.get("shownChecks", {}).pop(head, None)
        if answer == "lost":
            print(LOST_ANSWER, file=sys.stderr)
            return EXIT_FAILED
        else:
            return EXIT_SUCCESS


def take_rerun_jobs(state: dict[str, Any]) -> list[list[dict[str, Any]]]:
    """The check sequence of the next re-run: one entry of afterReruns per re-run, then afterRerun's for the rest."""
    queued = state.get("afterReruns") or []

    if queued:
        return list(queued.pop(0)["jobs"])
    else:
        return list(state["afterRerun"]["jobs"])


def print_contents(remote: str, path: str, ref: str) -> int:
    kind = subprocess.run(["git", "-C", remote, "cat-file", "-t", f"{ref}:{path}"], capture_output=True, text=True)

    if kind.stdout.strip() == "tree":
        names = run_git(remote, ["ls-tree", "--name-only", f"{ref}:{path}"]).splitlines()

        return print_json([{"name": name, "path": f"{path}/{name}", "type": "file"} for name in names])
    elif kind.stdout.strip() == "blob":
        content = subprocess.run(["git", "-C", remote, "show", f"{ref}:{path}"], capture_output=True, check=True).stdout

        return print_json({"encoding": "base64", "content": base64.encodebytes(content).decode(ENCODING)})
    else:
        print(f"Not Found (HTTP 404): {path} at {ref}", file=sys.stderr)
        return EXIT_FAILED


def print_record(record: Any) -> int:
    if record is None:
        print("Not Found (HTTP 404)", file=sys.stderr)
        return EXIT_FAILED
    else:
        return print_json(record)


def print_json(data: Any) -> int:
    print(json.dumps(data))
    return EXIT_SUCCESS


def update_pull_branch(state: dict[str, Any], number: str, options: list[str]) -> int:
    """Merge the base into the head as update-branch does, refused when the head is not the expected one."""
    pull = state["pulls"][number]
    expected = next(option[len(EXPECTED_HEAD_FIELD) :] for option in options if option.startswith(EXPECTED_HEAD_FIELD))

    if read_branch_tip(state, pull["head"]) != expected:
        print("expected_head_sha does not match the pull request's head (HTTP 422)", file=sys.stderr)
        return EXIT_FAILED
    else:
        code = merge_base_into_head(state["remote"], pull["base"], pull["head"])
        new_head = read_branch_tip(state, pull["head"])

        if code == 0 and AFTER_UPDATE_CHECKS in state:
            state.setdefault("checkSequences", {})[new_head] = state[AFTER_UPDATE_CHECKS]
        if code == 0 and AFTER_UPDATE_CANCEL in state:
            record_unacquired_cancel(state, new_head, state[AFTER_UPDATE_CANCEL])
        return code


def record_unacquired_cancel(state: dict[str, Any], head: str, ids: dict[str, int]) -> None:
    """GitHub's note and run for a job on this head cancelled before any runner took it; the job itself comes from
    afterUpdateChecks."""
    job, run = str(ids["jobId"]), str(ids["runId"])

    state.setdefault("annotations", {})[job] = [{"annotation_level": "failure", "message": UNACQUIRED_MESSAGE}]
    state.setdefault("runs", {})[run] = {
        "id": int(run),
        "run_attempt": 1,
        "head_sha": head,
        "path": CHECKS_WORKFLOW,
        "event": "pull_request",
    }


def merge_base_into_head(remote: str, base: str, head: str) -> int:
    with tempfile.TemporaryDirectory() as folder:
        run_git(folder, ["clone", "--quiet", "--branch", head, remote, "."])
        merged = subprocess.run(
            ["git", "-C", folder, "merge", "--quiet", "--no-edit", f"origin/{base}"],
            capture_output=True,
            check=False,
        )

        if merged.returncode == 0:
            run_git(folder, ["push", "--quiet", "origin", f"HEAD:{head}"])
            return 0
        else:
            print("merge conflict between base and head (HTTP 422)", file=sys.stderr)
            return EXIT_FAILED


def update_pull_refs(state: dict[str, Any]) -> None:
    """Point each open pull request's ref at its head branch; a test may list a pull request it never pushed."""
    for number, pull in state["pulls"].items():
        if pull["state"] == "OPEN":
            pull_ref = PULL_HEAD_REF.format(number=number)
            subprocess.run(
                ["git", "-C", state["remote"], "update-ref", pull_ref, f"refs/heads/{pull['head']}"],
                capture_output=True,
                check=False,
            )


def find_pull_number(state: dict[str, Any], selector: str | None) -> str | None:
    branch = selector or run_git(os.getcwd(), ["symbolic-ref", "--short", "HEAD"])
    numbers = [number for number, pull in state["pulls"].items() if number == branch or pull["head"] == branch]

    return numbers[0] if numbers else None


def describe_pull_request(state: dict[str, Any], number: str) -> dict[str, Any]:
    pull = state["pulls"][number]
    head = pull["mergedHead"] if pull["state"] == "MERGED" else read_branch_tip(state, pull["head"])
    fixed_checks = state.get("checks", {}).get(head, state.get("defaultChecks", []))
    checks = take_next(state.get("checkSequences", {}).get(head), fixed_checks)
    mergeable = take_next(state.get("mergeableSequences", {}).get(number), pull.get("mergeable", "MERGEABLE"))
    derived = derive_merge_state(state, pull, head, checks, mergeable)
    merge_state = take_next(state.get("mergeStateSequences", {}).get(number), derived)
    merge_commit = {"oid": pull["mergeCommit"]} if pull["mergeCommit"] else None

    state.setdefault("shownChecks", {})[head] = checks
    return {
        "number": int(number),
        "url": URL_PREFIX + number,
        "state": pull["state"],
        "isDraft": pull.get("isDraft", False),
        "mergeable": mergeable,
        "mergeStateStatus": merge_state,
        "baseRefName": pull["base"],
        "mergedAt": pull.get("mergedAt") or time.strftime(MERGED_DAY_FORMAT, time.gmtime()),
        "headRefName": pull["head"],
        "headRefOid": head,
        "mergeCommit": merge_commit,
        "body": pull.get("body", ""),
    }


def take_next(sequence: list[Any] | None, fallback: Any) -> Any:
    """The sequence's first item, removed while others follow, so the last one answers every later read."""
    if sequence:
        return sequence.pop(0) if len(sequence) > 1 else sequence[0]
    else:
        return fallback


def squash_onto_base(remote: str, base: str, head: str) -> str:
    with tempfile.TemporaryDirectory() as folder:
        run_git(folder, ["clone", "--quiet", "--branch", base, remote, "."])
        run_git(folder, ["merge", "--squash", "--quiet", f"origin/{head}"])
        run_git(folder, ["commit", "--quiet", "--no-verify", "-m", f"Squash {head}"])
        run_git(folder, ["push", "--quiet", "origin", f"HEAD:{base}"])
        return run_git(folder, ["rev-parse", "HEAD"])


def read_branch_tip(state: dict[str, Any], branch: str) -> str:
    return run_git(state["remote"], ["rev-parse", f"refs/heads/{branch}"])


def run_git(folder: str, arguments: list[str]) -> str:
    result = subprocess.run(
        ["git", "-C", folder, *arguments],
        capture_output=True,
        text=True,
        encoding=ENCODING,
        check=True,
    )

    return result.stdout.strip()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
