#!/usr/bin/env python3
"""workflow_rerun.py — judge whether re-running a GitHub Actions run cannot deploy or publish anything.

Re-running a job also re-runs the jobs that depend on it, and a re-run repeats the
same commit, so a deploying workflow would put an old version out again. The user
decided that a re-run is asked only where it could deploy (user decisions,
2026-12-01): pr-merge.py re-runs once a required check GitHub cancelled for want of
a runner, and the command guards stop asking about `gh run rerun`, both only when
this module allows it.

It allows a re-run only when the run's own workflow file, read at the default
branch's tip, has a simple shape it can read whole, the run's own workflow file
at the run's head commit is the same text, and, for a pull request's run, which
GitHub runs from a merge with the base, that file has not changed on the default
branch since the head branched off, so the merge held the same text. Every other
workflow file there must start only on the triggers listed below, none of which
a re-run causes, so what such a file does once started, a deploy included, is
not judged: a re-run repeats only its own run, and another workflow joins it only
through a start such as workflow_run, check_run, or check_suite (personal-website,
2026-12-31: its Pages deploy file made every check re-run there ask, though the
user's decision of 2026-12-22 lets non-deploying check re-runs pass). Such a file
is read with the same line checks, except that it may hold an empty flow mapping
(`permissions: {}`), which holds nothing, and its words, permissions, and jobs
are not read. Scanning for risky words
and allowing what it does not find would let `secrets['X']`, a flow-style mapping,
or an anchor slip through (outside review, 2026-12-01), so it lists what it accepts
and refuses everything else:

- block-style YAML only: no flow mappings, no flow sequences holding anything but
  plain words, no anchors, aliases (any value starting with & or *), merge keys,
  quoted keys, document markers, duplicate keys, tabs, control or line-separator
  characters, tags, lists at the top level, or list items holding a key it does
  not read, no double-quoted value with a backslash (which it
  reads as an escape) or not closed on its own line, no single-quoted value left
  open, and multi-line values only under `run`;
- triggers only pull_request, push, workflow_dispatch, merge_group, and schedule; a timed
  start runs the same read-only checks the rest of this list allows, so it deploys nothing
  (a daily audit of the user's own repository asked every re-run there, 2026-12-29);
- a top-level `permissions`, and every permission read, none, or read-all;
- none of the words secrets, vars, inputs, credentials, or environment anywhere in
  the file, comments included, since those are how a workflow gets a key other
  than the read-only token, except a line that is only `persist-credentials:
  false` directly under a `with:` key, which keeps checkout from saving the token;
- every `runs-on` one of GitHub's standard hosted runner labels, in a repository
  owned by a user account with no runners of its own registered, since a
  self-hosted runner may carry any label;
- no job that calls another workflow with `uses`.

The command guards judge `gh run rerun` only in the folder's own repository: the
line may name it with -R or --repo and call gh by the path PATH finds it at, but
gh's repository, the origin remote, and the name must be the same repository of
the account gh is signed in to, whose owner is checked before GitHub is read, and
every read names that repository (decisions 2026-12-06, 2026-12-22). pr-merge.py
reads the repository gh finds from the folder.

Such a run gets a read-only token and no other key, so it cannot change the
repository or reach anything that needs one. It can still send a request to a
public address or save caches and artifacts inside GitHub; those are accepted as
not deploying. Anything it cannot read in time, an answer in a shape it does not
know, or a workflow shape it does not know is a reason to ask (outside review,
2026-12-01).
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from shell_command import CommandCall, is_disk_remote, is_own_github_owner

RUN_PATH = "repos/{repository}/actions/runs/{run}"
JOB_PATH = "repos/{repository}/actions/jobs/{job}"
REPOSITORY_PATH = "repos/{repository}"
RUNNERS_PATH = "repos/{repository}/actions/runners?per_page=1"
BRANCH_PATH = "repos/{repository}/git/ref/heads/{branch}"
CONTENTS_PATH = "repos/{repository}/contents/{path}?ref={ref}"
FILE_COMMITS_PATH = "repos/{repository}/commits?sha={branch}&path={path}&per_page=1"
COMPARE_PATH = "repos/{repository}/compare/{base}...{head}"
HEAD_PULLS_PATH = "repos/{repository}/commits/{head}/pulls"
FOLDER_REPOSITORY = "{owner}/{repo}"
WORKFLOWS_FOLDER = ".github/workflows"
WORKFLOW_SUFFIXES = (".yml", ".yaml")
FILE_TYPE = "file"
FOLDER_TYPE = "dir"
MAX_WORKFLOW_FILES = 20
USER_OWNER = "User"
PULL_REQUEST_EVENT = "pull_request"
ANCESTOR_STATUSES = frozenset({"ahead", "identical"})
ALLOWED_TRIGGERS = frozenset({"pull_request", "push", "workflow_dispatch", "merge_group", "schedule"})
ALLOWED_PERMISSION_LEVELS = frozenset({"read", "none"})
ALLOWED_PERMISSION_SHORTHANDS = frozenset({"read-all"})
# The standard runner labels for public repositories, from GitHub's "GitHub-hosted runners" reference, read 2026-12-01;
# a label GitHub adds later is refused until it is listed here.
HOSTED_RUNNERS = frozenset(
    {
        "ubuntu-slim",
        "ubuntu-latest",
        "ubuntu-26.04",
        "ubuntu-24.04",
        "ubuntu-22.04",
        "ubuntu-26.04-arm",
        "ubuntu-24.04-arm",
        "ubuntu-22.04-arm",
        "windows-latest",
        "windows-2025",
        "windows-2025-vs2026",
        "windows-2022",
        "windows-11-arm",
        "windows-11-vs2026-arm",
        "macos-latest",
        "macos-26",
        "macos-15",
        "macos-26-intel",
        "macos-15-intel",
        "xcode-27",
    }
)
FORBIDDEN_WORDS = re.compile(r"secrets|vars|inputs|credentials|environment", re.IGNORECASE)
KEPT_CREDENTIALS_LINE = re.compile(r"^ +persist-credentials: false *$")
LIST_ITEM_KEY = re.compile(r":(?:\s|$)")
ANCHOR_MARKS = ("&", "*")
# Characters Python's splitlines() breaks a line at while YAML does not, or that YAML readers treat differently, so a
# comment holding one could end the block under a key early.
UNREAD_CHARACTERS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\x85\u2028\u2029\ufeff]")
EMPTY_FLOW_MAPPING = "{}"
TOP_LEVEL_LIST_PROBLEM = "a list at the top level, which may be a list of triggers it does not read"
UNREAD_LIST_KEY_PROBLEM = "a list item with a key it does not read, whose value it would not check"
UNREAD_CHARACTER_PROBLEM = "a control or line-separator character, which YAML may read another way than this check"
WITH_KEY_LINES = frozenset({"with:", "- with:"})
CLOSED_DOUBLE_QUOTED = re.compile(r'^"[^"\\]*"$')
CLOSED_SINGLE_QUOTED = re.compile(r"^'(?:[^']|'')*'$")
DOUBLE_QUOTE = '"'
SINGLE_QUOTE = "'"
TAG_MARK = "!"
PLAIN_FLOW_SEQUENCE = re.compile(r"^\[[^\[\]{}&*'\"!]*\]$")
QUOTED_KEY = re.compile(r"^(-\s+)*[\"'][^\"']*[\"']\s*:")
KEY_LINE = re.compile(r"^((?:-\s+)*)([A-Za-z0-9_.-]+)\s*:(?:\s+(.*))?$")
LIST_ITEM_MARKS = re.compile(r"^(?:-\s+)+")
ALIAS_OR_ANCHOR = re.compile(r"(^|[\s:\[,-])[&*][A-Za-z0-9_-]")
BLOCK_SCALAR = re.compile(r"^[|>][+-]?\d*$")
DOCUMENT_MARKERS = ("---", "...")
MERGE_KEY = "<<"
LIST_ITEM = "- "
RUN_KEY = "run"
TAB = "\t"
ENCODING = "utf-8"
BASE64_ENCODING = "base64"
COMMENT_MARK = "#"
PATH_FIELD = "path"
HEAD_FIELD = "head_sha"
SHA_FIELD = "sha"
TYPE_FIELD = "type"
PERMISSIONS_KEY = "permissions"
GH_PROGRAM = "gh"
GIT_PROGRAM = "git"
API_COMMAND = "api"
REPOSITORY_URL_COMMAND = ("repo", "view", "--json", "url", "--jq", ".url")
HOSTNAME_OPTION = "--hostname"
GITHUB_HOST = "github.com"
REPOSITORY_OPTIONS = frozenset({"-R", "--repo"})
LONG_REPOSITORY_OPTION = "--repo="
REPOSITORY_NAME = re.compile(r"(?:github\.com/)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")
DOT_NAMES = frozenset({".", ".."})
GIT_SUFFIX = ".git"
GITHUB_REMOTE = re.compile(
    r"(?:https://(?:[^@/]+@)?github\.com/|ssh://git@github\.com/|git@github\.com:)([A-Za-z0-9_.-]+?)/([A-Za-z0-9_.-]+?)(?:\.git)?/?",
    re.IGNORECASE,
)
URL_MARK = "://"
ERROR_TEXT_LIMIT = 200
NOT_OWNED_TEXT = "the account gh is signed in to does not own"
REMOTE_SEPARATOR = ":"
ORIGIN_REMOTE = "origin"
NO_SUCH_REMOTE_EXIT = 2
PATH_VARIABLE = "PATH"
PARENT_FOLDER = ".."
MIN_CALL_SECONDS = 0.5
# The guards' own limit is 30 seconds (settings.json); a judgment of this repository took 5 to 6 seconds (2026-12-01).
GUARD_SECONDS = 8
RERUN_COMMAND = (GH_PROGRAM, "run", "rerun")
JOB_OPTIONS = frozenset({"--job", "-j"})
DEBUG_SWITCH = "--debug"
DEBUG_SWITCHES = frozenset({DEBUG_SWITCH, "-d"})
FAILED_SWITCH = "--failed"
OPTION_PREFIX = "-"
ID_PATTERN = re.compile(r"[1-9][0-9]*")
_PLAIN_RERUN = r"(?:gh|/[A-Za-z0-9_./-]+)[ \t]+run[ \t]+rerun(?:[ \t]+[A-Za-z0-9_./=-]+)*"
PLAIN_RERUN_LINE = re.compile(rf"[ \t]*{_PLAIN_RERUN}[ \t]*")
# A re-run after one `cd` to a folder written from `/`, bare or in single quotes, as a script's working-folder setting
# writes it (`cd '<worktree>' && gh run rerun …`); `&&` keeps gh from running where the line started if `cd`
# fails, and the checkout check then reads that folder's origin (user decision, 2026-12-22: "아니 그부분은 필요한거면
# 아얘 묻자 않아도 되"; git-asks report, 2026-12-27, where six questions came from this form).
FOLDER_RERUN_LINE = re.compile(
    rf"[ \t]*cd[ \t]+(?:'(?P<quoted>/[^']*)'|(?P<bare>/[A-Za-z0-9_./@+-]*))[ \t]*&&[ \t]*(?P<rerun>{_PLAIN_RERUN})[ \t]*"
)
_FOLDER_CHANGE_PROGRAM = "cd"
GITHUB_TARGET_VARIABLES = ("GH_REPO", "GH_HOST")
ASK_BEFORE_PUSH_KEY = "shellGuard.askBeforePush"
GIT_CONFIG_UNSET_EXIT = 1
GIT_TRUE = "true"
RUN_ID_FIELD = "run_id"
CHECK_FAILED_REASON = "the re-run check failed: {error}"
REFUSAL_TEXT = "배포할 수 없는 작업인지 확인하지 못한 까닭: {reasons}"
# Six of the fourteen GitHub questions of 2026-12-26 and 27 came from a `cd` put before a re-run, by a script's
# working-folder setting or an agent (git-asks report, 2026-12-27), so the reason names the form that is judged.
LINE_NOT_ALONE_REASON = (
    "the line is more than one re-run in plain words; run it alone as `gh run rerun <run> --failed --repo <owner>/<name>`, "
    "or after one `cd` to its checkout written from `/` and `&&`, with no pipe or other command on the line"
)


@dataclass(frozen=True)
class RerunJudgment:
    allowed: bool
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class _Line:
    number: int
    indent: int
    text: str
    raw: str


@dataclass(frozen=True)
class RerunCallJudgment:
    call: CommandCall
    judgment: RerunJudgment


@dataclass(frozen=True)
class _RerunTarget:
    """`repository` is the OWNER/REPO the line names with -R or --repo, None when it names none."""

    number: str
    is_job: bool
    repository: str | None


@dataclass(frozen=True)
class _GitHub:
    """`host_options` is empty where the caller reads from gh's default server; `repository` is the OWNER/REPO every
    read names, or gh's placeholder for the folder's repository; `program` is the gh that reads."""

    cwd: Path
    deadline: float
    host_options: tuple[str, ...]
    repository: str
    program: str


class _ReadError(Exception):
    """GitHub could not be read in time, or answered in a shape this module does not know."""


class _CommandError(Exception):
    """The command's words do not name one run in a form this module reads whole."""


def judge_rerun_calls(
    command: str,
    calls: Sequence[CommandCall],
    environment: Mapping[str, str],
) -> list[RerunCallJudgment]:
    """A judgment for each `gh run rerun` call of `command`, which a guard lets through without asking only when it
    allows; `environment` is the one the line runs in. Never raises: a failure leaves the calls without a judgment,
    which the guards ask about, since the bypass guard lets a line through when the guard itself fails."""
    try:
        reruns = [call for call in calls if is_rerun_call(call)]
        deadline = time.monotonic() + GUARD_SECONDS

        return [
            RerunCallJudgment(call, _judge_line_rerun(command, calls, call, environment, deadline)) for call in reruns
        ]
    except Exception:
        return []


def is_rerun_call(call: CommandCall) -> bool:
    """`gh run rerun`, with gh called by name or by a path, which judge_rerun_call checks."""
    words = call.argv[: len(RERUN_COMMAND)]

    return bool(words) and os.path.basename(words[0]) == GH_PROGRAM and tuple(words[1:]) == RERUN_COMMAND[1:]


def describe_refusal(judgment: RerunJudgment) -> str:
    return REFUSAL_TEXT.format(reasons="; ".join(judgment.reasons))


def _judge_line_rerun(
    command: str,
    calls: Sequence[CommandCall],
    call: CommandCall,
    environment: Mapping[str, str],
    deadline: float,
) -> RerunJudgment:
    problems = _list_line_problems(command, calls, environment)

    if problems:
        return _make_refusal(problems)
    else:
        return judge_rerun_call(call, environment, deadline)


def judge_rerun_call(call: CommandCall, environment: Mapping[str, str], deadline: float) -> RerunJudgment:
    """Judged on the run it names in the repository gh finds from its folder, which a name the line gives must be;
    a named repository of another owner is refused before anything is read (decision 2026-12-06: `남의 저장소는 그대로
    묻음`). Never raises."""
    try:
        target = _read_rerun_target(call.argv[len(RERUN_COMMAND) :])
        program = _find_gh_program(call.argv[0], environment)

        if call.cwd is None:
            return _make_refusal(["the folder it runs in is not known"])
        else:
            return _judge_checkout(target, call.cwd, deadline, program, environment)
    except _CommandError as error:
        return _make_refusal([str(error)])
    except _ReadError as error:
        return _make_refusal([f"could not read the run on GitHub: {error}"])
    except Exception as error:
        # A guard lets a call through when the guard itself fails, so any failure here must become a refusal.
        return _make_refusal([CHECK_FAILED_REASON.format(error=repr(error))])


def _list_line_problems(command: str, calls: Sequence[CommandCall], environment: Mapping[str, str]) -> list[str]:
    """Only a line that is the re-run alone, in plain words, is judged: a loop, a wrapper such as `env` or `sudo`, a
    function, or a variable set earlier in the line changes how often, as whom, or where gh runs, which the expanded
    calls do not keep (outside review, 2026-12-01)."""
    named = [name for name in GITHUB_TARGET_VARIABLES if environment.get(name)]
    folder_line = FOLDER_RERUN_LINE.fullmatch(command)
    is_folder_line = folder_line is not None and _runs_rerun_in_folder(folder_line, calls)
    is_plain_line = PLAIN_RERUN_LINE.fullmatch(command) is not None
    problems = [
        (not (is_plain_line or is_folder_line), LINE_NOT_ALONE_REASON),
        (
            is_plain_line and (len(calls) != 1 or calls[0].argv != command.split()),
            "the shell would run other words than the line's",
        ),
        (bool(named), f"{', '.join(named)} points gh at another repository"),
    ]

    return [text for applies, text in problems if applies]


def _runs_rerun_in_folder(line: re.Match[str], calls: Sequence[CommandCall]) -> bool:
    """Whether the parser reads a `FOLDER_RERUN_LINE` as the shell runs it: `cd` to that folder, which exists and
    steps up through no `..`, which a shell that follows links resolves after the link while the parser drops both,
    then the re-run's words in it, and nothing else (review of the code, 2026-12-27)."""
    folder = line.group("quoted") if line.group("quoted") is not None else line.group("bare")
    words = [[_FOLDER_CHANGE_PROGRAM, folder], line.group("rerun").split()]

    return (
        PARENT_FOLDER not in Path(folder).parts
        and os.path.isdir(folder)
        and [call.argv for call in calls] == words
        and calls[1].cwd is not None
        and os.path.normpath(calls[1].cwd) == os.path.normpath(folder)
    )


def _read_rerun_target(arguments: Sequence[str]) -> _RerunTarget:
    """The run or job the words name, in the forms `<run>`, `--job <job>` or `-j <job>` (which gh prefers to a run),
    with `--failed` and `--debug` at most once each and the repository `-R`, `--repo`, or `--repo=` names; any other
    word or a repeat is not read."""
    positionals: list[str] = []
    jobs: list[str] = []
    repositories: list[str] = []
    switches: list[str] = []
    takes_job = False
    takes_repository = False

    for argument in arguments:
        if takes_job:
            jobs.append(argument)
            takes_job = False
        elif takes_repository:
            repositories.append(argument)
            takes_repository = False
        elif argument in JOB_OPTIONS:
            takes_job = True
        elif argument in REPOSITORY_OPTIONS:
            takes_repository = True
        elif argument.startswith(LONG_REPOSITORY_OPTION):
            repositories.append(argument[len(LONG_REPOSITORY_OPTION) :])
        elif argument == FAILED_SWITCH or argument in DEBUG_SWITCHES:
            switches.append(FAILED_SWITCH if argument == FAILED_SWITCH else DEBUG_SWITCH)
        elif argument.startswith(OPTION_PREFIX):
            raise _CommandError(f"it has an option this check does not read: {argument}")
        else:
            positionals.append(argument)
    if takes_repository:
        raise _CommandError("its repository option has no value")
    else:
        return _make_rerun_target(positionals, jobs, switches, takes_job, _read_named_repository(repositories))


def _read_named_repository(repositories: list[str]) -> str | None:
    """The OWNER/REPO a -R or --repo value names, written as OWNER/REPO or github.com/OWNER/REPO; another host, an
    address, a .git name, a dot name, or a second value is not read."""
    if not repositories:
        return None
    elif len(repositories) > 1:
        raise _CommandError("it names the repository more than once")
    else:
        return _read_repository_name(repositories[0])


def _read_repository_name(value: str) -> str:
    match = REPOSITORY_NAME.fullmatch(value)

    if match is None or _is_unread_repository_name(match.group(1), match.group(2)):
        raise _CommandError(f"it names a repository this check does not read as OWNER/REPO on {GITHUB_HOST}: {value}")
    else:
        return f"{match.group(1)}/{match.group(2)}"


def _is_unread_repository_name(owner: str, name: str) -> bool:
    return owner in DOT_NAMES or name in DOT_NAMES or name.lower().endswith(GIT_SUFFIX)


def _is_own_repository_name(repository: str, environment: Mapping[str, str]) -> bool:
    owner, _, _ = repository.partition("/")

    return is_own_github_owner(owner, environment)


def _find_gh_program(program: str, environment: Mapping[str, str]) -> str:
    """The gh the call runs: `gh` itself, or the path PATH finds gh at or the file that path links to. A gh elsewhere
    could be swapped while the judge reads GitHub, so it is not judged, and the judge reads GitHub with the gh found."""
    found = shutil.which(GH_PROGRAM)
    line_path = environment.get(PATH_VARIABLE)
    found_for_line = shutil.which(GH_PROGRAM, path=line_path) if line_path is not None else None

    if found is None or found != found_for_line or not _is_found_through_absolute_entries(found, line_path or ""):
        raise _CommandError("the gh the line would run is not the one this check finds on PATH")
    elif program == GH_PROGRAM or _is_found_gh(program, found):
        return found
    else:
        raise _CommandError(f"gh is called by a path other than the one PATH finds it at: {program}")


def _is_found_through_absolute_entries(found: str, search_path: str) -> bool:
    """Whether every PATH entry up to the one that finds gh is absolute: a relative or empty entry is looked up from the
    folder the line runs in, which this check's own lookup does not share (code review, 2026-12-22)."""
    folder = os.path.normpath(os.path.dirname(found))
    entries = [os.path.normpath(entry) if entry else entry for entry in search_path.split(os.pathsep)]
    searched = entries[: entries.index(folder) + 1] if folder in entries else []

    return bool(searched) and all(entry and os.path.isabs(entry) for entry in searched)


def _is_found_gh(program: str, found: str) -> bool:
    return program in (found, str(Path(found).resolve())) and PARENT_FOLDER not in Path(program).parts


def _make_rerun_target(
    positionals: list[str],
    jobs: list[str],
    switches: list[str],
    takes_job: bool,
    repository: str | None,
) -> _RerunTarget:
    ids = [*positionals, *jobs]

    if takes_job:
        raise _CommandError("its job option has no value")
    elif len(positionals) > 1 or len(jobs) > 1 or len(switches) != len(set(switches)):
        raise _CommandError("it repeats a run, a job, or an option")
    elif not ids:
        raise _CommandError("it names no run, so gh would ask which one")
    elif not all(ID_PATTERN.fullmatch(value) for value in ids):
        raise _CommandError(f"a run or job is not a number: {' '.join(ids)}")
    elif jobs:
        return _RerunTarget(number=jobs[0], is_job=True, repository=repository)
    else:
        return _RerunTarget(number=positionals[0], is_job=False, repository=repository)


def _is_asked_before_push(folder: str, deadline: float) -> bool:
    """Whether the checkout sets `shellGuard.askBeforePush`, which marks a repository whose pushes deploy."""
    result = _run_git(folder, ["config", "--bool", "--get", ASK_BEFORE_PUSH_KEY], deadline)

    if result.returncode == 0:
        return result.stdout.strip() == GIT_TRUE
    elif result.returncode == GIT_CONFIG_UNSET_EXIT:
        return False
    else:
        raise _ReadError(f"git config {ASK_BEFORE_PUSH_KEY} failed: {result.stderr.strip()[:ERROR_TEXT_LIMIT]}")


def _read_origin_address(folder: str, deadline: float) -> str:
    """The address the origin remote fetches from, URL rewrites applied as gh sees them; "" when there is none."""
    result = _run_git(folder, ["remote", "get-url", ORIGIN_REMOTE], deadline)

    if result.returncode == 0:
        return result.stdout.strip()
    elif result.returncode == NO_SUCH_REMOTE_EXIT:
        return ""
    else:
        raise _ReadError(f"git remote get-url {ORIGIN_REMOTE} failed: {result.stderr.strip()[:ERROR_TEXT_LIMIT]}")


def _run_git(folder: str, arguments: list[str], deadline: float) -> subprocess.CompletedProcess[str]:
    return _run_program([GIT_PROGRAM, "-C", folder, *arguments], None, deadline, "the checkout")


def _run_program(
    command: list[str],
    cwd: Path | None,
    deadline: float,
    source: str,
) -> subprocess.CompletedProcess[str]:
    """One read of `source` within the time left; a start failure or a timeout is a read error."""
    seconds = deadline - time.monotonic()

    if seconds < MIN_CALL_SECONDS:
        raise _ReadError(f"the time for reading {source} ran out")
    else:
        try:
            return subprocess.run(
                command,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding=ENCODING,
                timeout=seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise _ReadError(f"{' '.join([os.path.basename(command[0]), *command[1:]])}: {error}") from error


def _judge_checkout(
    target: _RerunTarget,
    folder: str,
    deadline: float,
    program: str,
    environment: Mapping[str, str],
) -> RerunJudgment:
    """The checkout's origin must be a github.com repository of the signed-in account and the one a name on the line
    gives, both read on this computer, so another owner's repository is refused before GitHub is read, and gh cannot
    pick another remote's repository past this checkout's deploy mark (decision 2026-12-06; code review, 2026-12-22)."""
    origin = _read_origin_remote_repository(folder, deadline)
    problems = _list_named_problems(target, origin, environment)

    if problems:
        return _make_refusal(problems)
    elif _is_asked_before_push(folder, deadline):
        return _make_refusal([f"the repository asks before each push ({ASK_BEFORE_PUSH_KEY})"])
    else:
        return _judge_target(target, origin, Path(folder), deadline, program, environment)


def _list_named_problems(target: _RerunTarget, origin: str, environment: Mapping[str, str]) -> list[str]:
    named = target.repository
    problems = [
        (
            named is not None and not _is_own_repository_name(named, environment),
            f"it names {named}, which {NOT_OWNED_TEXT}",
        ),
        (not _is_own_repository_name(origin, environment), f"the origin remote is {origin}, which {NOT_OWNED_TEXT}"),
        (named is not None and named.lower() != origin.lower(), f"it names {named}, but the origin remote is {origin}"),
    ]

    return [text for applies, text in problems if applies]


def _judge_target(
    target: _RerunTarget,
    origin: str,
    cwd: Path,
    deadline: float,
    program: str,
    environment: Mapping[str, str],
) -> RerunJudgment:
    """`gh api` reads from the server gh is signed in to by default while `gh run rerun` goes to the repository's own
    server (gh 2.103.3, outside review, 2026-12-01), so every read names the repository's server. `gh repo view` may
    pick another repository than the checkout's (`gh repo set-default`, an upstream remote) while the deploy mark is
    read from the checkout, so the repository gh picks must be the origin remote's and the one the line names, and every
    read names it (review of the plan, 2026-12-22)."""
    host, repository = _read_viewed_repository(_GitHub(cwd, deadline, (), FOLDER_REPOSITORY, program))

    if host == GITHUB_HOST:
        return _judge_repository(target, origin, repository, cwd, deadline, program, environment)
    else:
        return _make_refusal([f"the repository is on {host}, not {GITHUB_HOST}"])


def _judge_repository(
    target: _RerunTarget,
    origin: str,
    repository: str,
    cwd: Path,
    deadline: float,
    program: str,
    environment: Mapping[str, str],
) -> RerunJudgment:
    problems = _list_repository_problems(origin, repository, environment)

    if problems:
        return _make_refusal(problems)
    else:
        github = _GitHub(cwd, deadline, (HOSTNAME_OPTION, GITHUB_HOST), repository, program)

        return _judge_run(_read_target_run(target, github), github)


def _list_repository_problems(origin: str, repository: str, environment: Mapping[str, str]) -> list[str]:
    problems = [
        (not _is_own_repository_name(repository, environment), f"gh picks {repository}, which {NOT_OWNED_TEXT}"),
        (
            origin.lower() != repository.lower(),
            f"the origin remote is {origin}, but gh picks {repository} in this folder",
        ),
    ]

    return [text for applies, text in problems if applies]


def _read_origin_remote_repository(folder: str, deadline: float) -> str:
    """The OWNER/REPO of the checkout's github.com origin; a missing, local, or other origin is refused, since gh may
    then pick another remote's repository, whose deploy mark this checkout does not hold (code review, 2026-12-22)."""
    address = _read_origin_address(folder, deadline)
    match = GITHUB_REMOTE.fullmatch(address)

    if match and not _is_unread_repository_name(match.group(1), match.group(2)):
        return f"{match.group(1)}/{match.group(2)}"
    elif not address:
        raise _CommandError(f"the checkout has no {ORIGIN_REMOTE} remote")
    elif is_disk_remote(address):
        raise _CommandError(f"the origin remote is not a {GITHUB_HOST} repository: it is a local path")
    else:
        host = _read_address_host(address)

        raise _CommandError(f"the origin remote is not a {GITHUB_HOST} repository: it is on {host}")


def _read_address_host(address: str) -> str:
    """The server of a remote address without its user part, which may hold a key."""
    host = urlparse(address).hostname if URL_MARK in address else address.partition(REMOTE_SEPARATOR)[0]

    return (host or "").rpartition("@")[2][:ERROR_TEXT_LIMIT]


def _read_viewed_repository(github: _GitHub) -> tuple[str, str]:
    """The server and OWNER/REPO of the repository gh picks in the folder."""
    url = _run_gh(REPOSITORY_URL_COMMAND, github).strip()
    parsed = urlparse(url)
    parts = [part for part in parsed.path.split("/") if part]

    if parsed.hostname and len(parts) == 2:
        return parsed.hostname, "/".join(parts)
    else:
        raise _ReadError(f"gh named no repository: {url[:ERROR_TEXT_LIMIT]}")


def _read_target_run(target: _RerunTarget, github: _GitHub) -> str:
    if target.is_job:
        return _read_job_run(target.number, github)
    else:
        return target.number


def _read_job_run(job_id: str, github: _GitHub) -> str:
    run_id = _read_object(_make_path(JOB_PATH, github, job=job_id), github).get(RUN_ID_FIELD)

    if isinstance(run_id, int) and not isinstance(run_id, bool):
        return str(run_id)
    else:
        raise _ReadError(f"job {job_id} names no run")


def _make_refusal(reasons: Sequence[str]) -> RerunJudgment:
    return RerunJudgment(allowed=False, reasons=tuple(reasons))


def judge_rerun(run_id: str, cwd: Path, deadline: float) -> RerunJudgment:
    """Whether re-running this run of the repository gh finds at `cwd` cannot deploy, read from gh's default server as
    pr-merge's own re-run request is sent; never raises."""
    return _judge_run(run_id, _GitHub(cwd, deadline, (), FOLDER_REPOSITORY, GH_PROGRAM))


def _judge_run(run_id: str, github: _GitHub) -> RerunJudgment:
    try:
        reasons = _list_rerun_problems(run_id, github)

        return RerunJudgment(allowed=not reasons, reasons=tuple(reasons))
    except _ReadError as error:
        return _make_refusal([f"could not read the workflows on GitHub: {error}"])
    except Exception as error:
        # A guard lets a call through when the guard itself fails, so any failure here must become a refusal.
        return _make_refusal([CHECK_FAILED_REASON.format(error=repr(error))])


def find_shape_problems(text: str) -> list[str]:
    """What keeps a workflow file outside the simple shape this module can read whole; empty when it fits."""
    lines = _list_structure_lines(_list_lines(text))
    problems = [
        *_list_character_problems(text),
        *_list_word_problems(text),
        *_list_syntax_problems(lines, _describe_syntax_problem),
        *_list_duplicate_keys(lines),
    ]

    if problems:
        return problems
    else:
        return [*_list_trigger_problems(lines), *_list_permission_problems(lines), *_list_job_problems(lines)]


def find_start_problems(text: str) -> list[str]:
    """What keeps another workflow file from showing that it starts only on triggers a re-run cannot cause; empty when
    it shows that. Its triggers are read only where every line has the shape the line checks read whole, so a start
    hidden in a flow mapping, an anchor, a tag, or a key written twice is refused rather than missed."""
    lines = _list_structure_lines(_list_lines(text))
    problems = [
        *_list_character_problems(text),
        *_list_syntax_problems(lines, _describe_start_syntax_problem),
        *_list_duplicate_keys(lines),
    ]

    if problems:
        return problems
    else:
        return _list_trigger_problems(lines)


def _list_rerun_problems(run_id: str, github: _GitHub) -> list[str]:
    run = _read_object(_make_path(RUN_PATH, github, run=run_id), github)
    workflow_path = _read_text_field(run, PATH_FIELD)
    head = _read_text_field(run, HEAD_FIELD)
    repository = _read_object(_make_path(REPOSITORY_PATH, github), github)
    branch = _read_text_field(repository, "default_branch")
    branch_ref = _read_object(_make_path(BRANCH_PATH, github, branch=branch), github)
    tip = _read_text_field(branch_ref.get("object"), SHA_FIELD)
    files = _read_workflow_files(tip, github)
    shape_problems = [
        f"{path}: {problem}"
        for path, text in sorted(files.items())
        for problem in (find_shape_problems(text) if path == workflow_path else find_start_problems(text))
    ]

    if workflow_path not in files:
        return [f"{workflow_path} is not one of the workflows on {branch}", *shape_problems]
    elif shape_problems:
        return shape_problems
    elif _read_file(workflow_path, head, github) != files[workflow_path]:
        return [f"{workflow_path} at the run's commit differs from {branch}, so the file that ran is not known"]
    else:
        return [
            *_list_runner_problems(repository, github),
            *_list_merge_problems(run, workflow_path, branch, github),
        ]


def _list_runner_problems(repository: dict[str, Any], github: _GitHub) -> list[str]:
    """A self-hosted runner may carry any label, so labels vouch for GitHub's machines only where none is registered."""
    owner = repository.get("owner")

    if not isinstance(owner, dict) or owner.get("type") != USER_OWNER:
        return ["an organization owns the repository, and its own runners are not listed here"]
    else:
        count = _read_object(_make_path(RUNNERS_PATH, github), github).get("total_count")

        if count == 0:
            return []
        elif isinstance(count, int):
            return [f"the repository has {count} runners of its own"]
        else:
            raise _ReadError("the runner list has no count")


def _list_merge_problems(
    run: dict[str, Any],
    workflow_path: str,
    branch: str,
    github: _GitHub,
) -> list[str]:
    """A pull request's run uses the workflow file of its merge with the base, whose commit the run does not record.

    The file at the head equals the default branch's; when every pull request of the head targets that branch and the
    file's last change there is already in the head, every base commit since the head branched off held the same text,
    so the merge did too.
    """
    head = _read_text_field(run, HEAD_FIELD)

    if run.get("event") != PULL_REQUEST_EVENT:
        return []
    elif _read_pull_request_bases(head, github) != {branch}:
        return [f"the run's pull request does not target only {branch}"]
    else:
        commits_path = _make_path(FILE_COMMITS_PATH, github, branch=quote(branch, safe=""), path=quote(workflow_path))
        commits = _read_api(commits_path, github)
        change = _read_text_field(_read_only_entry(commits), SHA_FIELD)
        comparison = _read_object(_make_path(COMPARE_PATH, github, base=change, head=head), github)
        status = _read_text_field(comparison, "status")

        if status in ANCESTOR_STATUSES:
            return []
        else:
            return [f"{workflow_path} changed on {branch} after the run's commit branched off, so what ran is not known"]


def _read_pull_request_bases(head: str, github: _GitHub) -> set[str]:
    pulls = _read_api(_make_path(HEAD_PULLS_PATH, github, head=head), github)

    if isinstance(pulls, list) and pulls:
        return {_read_text_field(_read_dict(pull).get("base"), "ref") for pull in pulls}
    else:
        raise _ReadError("no pull request lists the run's commit")


def _read_only_entry(data: Any) -> Any:
    if isinstance(data, list) and len(data) == 1:
        return data[0]
    else:
        raise _ReadError("GitHub did not list one commit")


def _read_workflow_files(ref: str, github: _GitHub) -> dict[str, str]:
    listing = _read_api(_make_path(CONTENTS_PATH, github, path=WORKFLOWS_FOLDER, ref=ref), github)

    if not isinstance(listing, list):
        raise _ReadError(f"the {WORKFLOWS_FOLDER} listing is not a list")
    else:
        paths = [path for path in (_read_workflow_path(entry) for entry in listing) if path]

        if len(paths) > MAX_WORKFLOW_FILES:
            raise _ReadError(f"{len(paths)} workflow files is more than {MAX_WORKFLOW_FILES}")
        else:
            return {path: _read_file(path, ref, github) for path in paths}


def _read_workflow_path(entry: Any) -> str:
    """The entry's path when GitHub would run it, "" for a folder or another file; any other entry is unknown."""
    path = _read_text_field(_read_dict(entry), PATH_FIELD)
    kind = _read_text_field(entry, TYPE_FIELD)

    if kind == FILE_TYPE:
        return path if path.endswith(WORKFLOW_SUFFIXES) else ""
    elif kind == FOLDER_TYPE:
        return ""
    else:
        raise _ReadError(f"{path} is a {kind}, not a file")


def _read_file(path: str, ref: str, github: _GitHub) -> str:
    answer = _read_object(_make_path(CONTENTS_PATH, github, path=path, ref=ref), github)

    if answer.get("encoding") != BASE64_ENCODING:
        raise _ReadError(f"{path} did not come as base64")
    else:
        try:
            return base64.b64decode(_read_text_field(answer, "content")).decode(ENCODING)
        except (binascii.Error, UnicodeDecodeError) as error:
            raise _ReadError(f"{path} could not be decoded: {error}") from error


def _read_object(path: str, github: _GitHub) -> dict[str, Any]:
    return _read_dict(_read_api(path, github))


def _read_dict(data: Any) -> dict[str, Any]:
    if isinstance(data, dict):
        return data
    else:
        raise _ReadError("GitHub answered with something other than an object")


def _read_text_field(data: Any, field: str) -> str:
    value = data.get(field) if isinstance(data, dict) else None

    if isinstance(value, str) and value:
        return value
    else:
        raise _ReadError(f"the answer has no {field}")


def _make_path(template: str, github: _GitHub, **values: str) -> str:
    return template.format(repository=github.repository, **values)


def _read_api(path: str, github: _GitHub) -> Any:
    return _parse_json(path, _run_gh([API_COMMAND, path, *github.host_options], github))


def _run_gh(arguments: Sequence[str], github: _GitHub) -> str:
    result = _run_program([github.program, *arguments], github.cwd, github.deadline, "GitHub")

    if result.returncode == 0:
        return result.stdout
    else:
        raise _ReadError(f"{' '.join([GH_PROGRAM, *arguments])} failed: {result.stderr.strip()[:ERROR_TEXT_LIMIT]}")


def _parse_json(path: str, text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError as error:
        raise _ReadError(f"gh api {path} did not answer JSON") from error


def _list_lines(text: str) -> list[_Line]:
    """The lines that carry YAML, with comments and blank lines left out; comments were already searched for words."""
    lines = []

    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()

        if stripped and not stripped.startswith(COMMENT_MARK):
            lines.append(_Line(number, len(raw) - len(raw.lstrip(" ")), _drop_comment(stripped), raw))
    return lines


def _list_structure_lines(lines: list[_Line]) -> list[_Line]:
    """The lines outside multi-line values, which the shape checks read; the words check reads the whole file."""
    structure = []
    block_indent: int | None = None

    for line in lines:
        if block_indent is None or line.indent <= block_indent:
            block_indent = _read_key_indent(line) if _is_block_scalar_start(line.text) else None
            structure.append(line)
    return structure


def _read_key_indent(line: _Line) -> int:
    """The column of the line's key, which for a list item sits after the dash and its spaces."""
    if line.text.startswith(LIST_ITEM):
        return line.indent + len(line.text) - len(line.text[1:].lstrip())
    else:
        return line.indent


def _drop_comment(text: str) -> str:
    """A comment after a value starts at a space and a hash; a hash inside quotes is left, the stricter reading."""
    position = text.find(" " + COMMENT_MARK)

    if position >= 0 and text.count('"', 0, position) % 2 == 0 and text.count("'", 0, position) % 2 == 0:
        return text[:position].rstrip()
    else:
        return text


def _list_character_problems(text: str) -> list[str]:
    return [UNREAD_CHARACTER_PROBLEM] if UNREAD_CHARACTERS.search(text) else []


def _list_word_problems(text: str) -> list[str]:
    raw_lines = text.splitlines()
    searched = [line for index, line in enumerate(raw_lines) if not _keeps_credentials_out(raw_lines, index)]
    words = sorted({match.group(0).lower() for line in searched for match in FORBIDDEN_WORDS.finditer(line)})

    return [f"it mentions {word}" for word in words]


def _keeps_credentials_out(raw_lines: list[str], index: int) -> bool:
    """A line that is only `persist-credentials: false` directly under a `with:` key, as checkout's option that keeps
    the token out of the checkout; no comment, quote, or other value."""
    line = raw_lines[index]

    return bool(KEPT_CREDENTIALS_LINE.match(line)) and _read_parent_text(raw_lines, index) in WITH_KEY_LINES


def _read_parent_text(raw_lines: list[str], index: int) -> str:
    """The nearest line above that holds YAML and is indented less, stripped; "" when there is none."""
    indent = len(raw_lines[index]) - len(raw_lines[index].lstrip(" "))
    parents = [
        line.strip()
        for line in reversed(raw_lines[:index])
        if line.strip() and not line.strip().startswith(COMMENT_MARK) and len(line) - len(line.lstrip(" ")) < indent
    ]

    return parents[0] if parents else ""


def _list_syntax_problems(lines: list[_Line], describe: Callable[[_Line], str]) -> list[str]:
    problems = [(line.number, describe(line)) for line in lines]

    return [f"line {number}: {problem}" for number, problem in problems if problem]


def _read_line_value(line: _Line) -> str:
    """The value after a line's key, or a list item's text after its dashes."""
    match = KEY_LINE.match(line.text)

    return (match.group(3) or "") if match else LIST_ITEM_MARKS.sub("", line.text).strip()


def _describe_syntax_problem(line: _Line) -> str:
    return _describe_line_problem(line, False)


def _describe_start_syntax_problem(line: _Line) -> str:
    """The line checks with an empty flow mapping allowed, since it holds nothing that could start the file."""
    return _describe_line_problem(line, True)


def _describe_line_problem(line: _Line, allows_empty_mapping: bool) -> str:
    text = line.text
    match = KEY_LINE.match(text)
    value = _read_line_value(line)

    if TAB in line.raw:
        return "a tab"
    elif value.startswith(TAG_MARK):
        return "a tag, which may read the value another way"
    elif value.startswith(DOUBLE_QUOTE) and not CLOSED_DOUBLE_QUOTED.match(value):
        return "a double-quoted value with a backslash, which it reads as an escape, or not closed on its line"
    elif value.startswith(SINGLE_QUOTE) and not CLOSED_SINGLE_QUOTED.match(value):
        return "a single-quoted value not closed on its line"
    elif text in DOCUMENT_MARKERS:
        return "a document marker"
    elif QUOTED_KEY.match(text) or text.startswith(MERGE_KEY):
        return "a quoted or merge key"
    elif ALIAS_OR_ANCHOR.search(text) or value.startswith(ANCHOR_MARKS):
        return "an anchor or alias"
    elif value.startswith("{") and not (allows_empty_mapping and value == EMPTY_FLOW_MAPPING):
        return "a flow mapping"
    elif value.startswith("[") and not PLAIN_FLOW_SEQUENCE.match(value):
        return "a flow sequence with more than plain words"
    elif BLOCK_SCALAR.match(value) and not (match and match.group(2) == RUN_KEY and match.group(1).count("-") <= 1):
        return "a multi-line value outside run"
    elif line.indent == 0 and text.startswith(LIST_ITEM):
        return TOP_LEVEL_LIST_PROBLEM
    elif match is None:
        return _describe_unkeyed_problem(text, value)
    else:
        return ""


def _describe_unkeyed_problem(text: str, value: str) -> str:
    """A line KEY_LINE does not read: only a list item whose text holds no key is read whole."""
    if not text.startswith(LIST_ITEM):
        return "a line that is not a key or a list item"
    elif not value.startswith((DOUBLE_QUOTE, SINGLE_QUOTE)) and LIST_ITEM_KEY.search(value):
        return UNREAD_LIST_KEY_PROBLEM
    else:
        return ""


def _list_duplicate_keys(lines: list[_Line]) -> list[str]:
    """A key written twice in one mapping, which one reader may take from its first line and GitHub from its last."""
    scopes: list[tuple[int, set[str]]] = []
    problems = []

    for line in lines:
        is_item = line.text.startswith(LIST_ITEM)
        key_indent = _read_key_indent(line)
        key = _read_key(line.text)

        while scopes and (scopes[-1][0] > key_indent or (is_item and scopes[-1][0] >= key_indent)):
            scopes.pop()
        if not scopes or scopes[-1][0] < key_indent:
            scopes.append((key_indent, set()))
        if key in scopes[-1][1]:
            problems.append(f"line {line.number}: {key} is written twice")
        elif key:
            scopes[-1][1].add(key)
    return problems


def _is_block_scalar_start(text: str) -> bool:
    match = KEY_LINE.match(text)

    return bool(match and BLOCK_SCALAR.match(match.group(3) or ""))


def _list_trigger_problems(lines: list[_Line]) -> list[str]:
    value, children = _read_top_level(lines, "on")

    if value is None:
        return ["it has no top-level on"]
    elif value and children:
        return ["it has both a value and lines under on, which YAML reads as one value"]
    elif value:
        triggers = [word.strip() for word in value.strip("[]").split(",")]
    elif not children:
        return ["it lists no trigger it reads under on"]
    else:
        triggers = [_read_trigger(line) for line in children if line.indent == min(child.indent for child in children)]
    return [f"it starts on {trigger}" for trigger in triggers if trigger not in ALLOWED_TRIGGERS]


def _read_trigger(line: _Line) -> str:
    """A trigger written as a key (`push:`) or as a list item (`- push`); a list item with a key is not a trigger."""
    if line.text.startswith(LIST_ITEM):
        return line.text[len(LIST_ITEM) :].strip()
    else:
        return _read_key(line.text)


def _list_permission_problems(lines: list[_Line]) -> list[str]:
    value, _ = _read_top_level(lines, PERMISSIONS_KEY)
    blocks = [line for line in lines if _read_key(line.text) == PERMISSIONS_KEY]

    return [
        *(["it has no top-level permissions"] if value is None else []),
        *(problem for block in blocks for problem in _list_permission_block_problems(lines, block)),
    ]


def _list_permission_block_problems(lines: list[_Line], block: _Line) -> list[str]:
    value = _read_value(block.text)
    nested = _list_nested(lines, block)
    children = _list_direct_children(nested)

    if value:
        return [] if value in ALLOWED_PERMISSION_SHORTHANDS else [f"line {block.number}: permissions {value}"]
    elif not children or len(children) != len(nested):
        return [f"line {block.number}: permissions it cannot read as one level of scopes"]
    else:
        return [
            f"line {child.number}: {_read_key(child.text)} {_read_value(child.text) or 'with no level'}"
            for child in children
            if _read_value(child.text) not in ALLOWED_PERMISSION_LEVELS
        ]


def _list_job_problems(lines: list[_Line]) -> list[str]:
    value, children = _read_top_level(lines, "jobs")
    jobs = _list_direct_children(children)
    problems = ["it has no jobs block"] if value is None or value else []

    for job in jobs:
        for key_line in _list_direct_children(_list_nested(lines, job)):
            key = _read_key(key_line.text)

            if key == "uses":
                problems.append(f"line {key_line.number}: job {_read_key(job.text)} calls another workflow")
            elif key == "runs-on" and _read_value(key_line.text) not in HOSTED_RUNNERS:
                problems.append(f"line {key_line.number}: runs-on is not a standard GitHub-hosted runner")
    return problems


def _read_top_level(lines: list[_Line], key: str) -> tuple[str | None, list[_Line]]:
    """A top-level key's own value ("" for a block) and the lines nested under it; None when the key is missing."""
    found = next((line for line in lines if line.indent == 0 and _read_key(line.text) == key), None)

    if found is None:
        return None, []
    else:
        return _read_value(found.text), _list_nested(lines, found)


def _list_nested(lines: list[_Line], parent: _Line) -> list[_Line]:
    start = lines.index(parent) + 1
    nested = []

    for line in lines[start:]:
        if line.indent <= parent.indent:
            break
        nested.append(line)
    return nested


def _list_direct_children(nested: list[_Line]) -> list[_Line]:
    indent = min((line.indent for line in nested), default=0)

    return [line for line in nested if line.indent == indent and not line.text.startswith(LIST_ITEM)]


def _read_key(text: str) -> str:
    match = KEY_LINE.match(text)

    return match.group(2) if match else ""


def _read_value(text: str) -> str:
    match = KEY_LINE.match(text)

    return (match.group(3) or "").strip().strip("\"'") if match else ""
