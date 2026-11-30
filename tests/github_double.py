#!/usr/bin/env python3
"""A stand-in for the few `gh` commands the merge and cleanup tools run, backed by a local bare repository.

Tests put a `gh` shim that runs this file first on PATH and point
GITHUB_DOUBLE_STATE at a folder holding state.json:

    {"remote": "<bare repository>",
     "pulls": {"1": {"head": "task-a", "base": "main", "state": "OPEN", "isDraft": false,
                     "mergeable": "MERGEABLE", "mergeCommit": null, "mergedHead": null}},
     "checks": {"<head commit>": [<statusCheckRollup entries>]},
     "checkSequences": {"<head commit>": [[<entries>], [<entries>], ...]},
     "mergeableSequences": {"1": ["UNKNOWN", "MERGEABLE"]},
     "afterUpdateChecks": [[<entries>], ...],
     "defaultChecks": [<entries for any other head>],
     "mergeDelaySeconds": 0,
     "deleteBranchOnMerge": false}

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
The response shapes follow gh 2.103.3 (`gh pr view --json`, the REST compare,
ref, and update-branch endpoints) as read on 2026-11-13 and 2026-11-17.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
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
    elif arguments[:1] == ["api"]:
        return answer_api(state, arguments[1], arguments[2:])
    elif arguments[:2] == ["alias", "list"]:
        return EXIT_SUCCESS
    else:
        print(f"github_double: unsupported command {arguments}", file=sys.stderr)
        return EXIT_FAILED


def view_pull_request(state: dict[str, Any], arguments: list[str]) -> int:
    selector = arguments[0] if arguments and not arguments[0].startswith("-") else None
    number = find_pull_number(state, selector)
    fields = arguments[arguments.index("--json") + 1].split(",")

    if number is None:
        print("no pull requests found for branch", file=sys.stderr)
        return EXIT_FAILED
    else:
        record = describe_pull_request(state, number)
        print(json.dumps({field: record[field] for field in fields}))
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

    print(json.dumps([{field: record[field] for field in fields} for record in matching[:limit]]))
    return 0


def read_option(arguments: list[str], name: str) -> str | None:
    return arguments[arguments.index(name) + 1] if name in arguments else None


def merge_pull_request(state: dict[str, Any], arguments: list[str]) -> int:
    number = arguments[0]
    pull = state["pulls"][number]
    expected_head = arguments[arguments.index("--match-head-commit") + 1]
    head = read_branch_tip(state, pull["head"])

    time.sleep(float(state.get("mergeDelaySeconds", 0)))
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
    if path.startswith(REF_PATH):
        print(read_branch_tip(state, path[len(REF_PATH) :]))
        return 0
    elif path.startswith(COMPARE_PATH):
        base, head = path[len(COMPARE_PATH) :].split("...")
        print(run_git(state["remote"], ["rev-list", "--count", f"{head}..{base}"]))
        return 0
    elif path.startswith(PULLS_PATH) and path.endswith(UPDATE_BRANCH_SUFFIX):
        return update_pull_branch(state, path[len(PULLS_PATH) : -len(UPDATE_BRANCH_SUFFIX)], options)
    elif path == REPOSITORY_PATH and options == ["--jq", ".delete_branch_on_merge"]:
        print(json.dumps(bool(state.get(AUTO_DELETE_KEY, False))))
        return 0
    else:
        print(f"github_double: unsupported API path {path}", file=sys.stderr)
        return EXIT_FAILED


def update_pull_branch(state: dict[str, Any], number: str, options: list[str]) -> int:
    """Merge the base into the head as update-branch does, refused when the head is not the expected one."""
    pull = state["pulls"][number]
    expected = next(option[len(EXPECTED_HEAD_FIELD) :] for option in options if option.startswith(EXPECTED_HEAD_FIELD))

    if read_branch_tip(state, pull["head"]) != expected:
        print("expected_head_sha does not match the pull request's head (HTTP 422)", file=sys.stderr)
        return EXIT_FAILED
    else:
        code = merge_base_into_head(state["remote"], pull["base"], pull["head"])

        if code == 0 and AFTER_UPDATE_CHECKS in state:
            state.setdefault("checkSequences", {})[read_branch_tip(state, pull["head"])] = state[AFTER_UPDATE_CHECKS]
        return code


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
    merge_commit = {"oid": pull["mergeCommit"]} if pull["mergeCommit"] else None

    return {
        "number": int(number),
        "url": URL_PREFIX + number,
        "state": pull["state"],
        "isDraft": pull.get("isDraft", False),
        "mergeable": mergeable,
        "baseRefName": pull["base"],
        "mergedAt": pull.get("mergedAt") or time.strftime(MERGED_DAY_FORMAT, time.gmtime()),
        "headRefName": pull["head"],
        "headRefOid": head,
        "statusCheckRollup": checks,
        "mergeCommit": merge_commit,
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
