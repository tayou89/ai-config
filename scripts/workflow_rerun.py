#!/usr/bin/env python3
"""workflow_rerun.py — judge whether re-running a GitHub Actions run cannot deploy or publish anything.

Re-running a job also re-runs the jobs that depend on it, and a re-run repeats the
same commit, so a deploying workflow would put an old version out again. The user
decided that a re-run is asked only where it could deploy (user decisions,
2026-12-01): pr-merge.py re-runs once a required check GitHub cancelled for want of
a runner, and the command guards stop asking about `gh run rerun`, both only when
this module allows it.

It allows a re-run only when every workflow file of the repository, read at the
default branch's tip, has a simple shape it can read whole, the run's own
workflow file at the run's head commit is the same text, and, for a pull
request's run, which GitHub runs from a merge with the base, that file has not
changed on the default branch since the head branched off, so the merge held the
same text. Scanning for risky words
and allowing what it does not find would let `secrets['X']`, a flow-style mapping,
or an anchor slip through (outside review, 2026-12-01), so it lists what it accepts
and refuses everything else:

- block-style YAML only: no flow mappings, no flow sequences holding anything but
  plain words, no anchors, aliases, merge keys, quoted keys, document markers,
  duplicate keys, tabs, or backslashes (which a double-quoted value would read as
  escapes), and multi-line values only under `run`;
- triggers only pull_request, push, workflow_dispatch, and merge_group;
- a top-level `permissions`, and every permission read, none, or read-all;
- none of the words secrets, vars, inputs, credentials, or environment anywhere in
  the file, comments included, since those are how a workflow gets a key other
  than the read-only token;
- every `runs-on` one of GitHub's standard hosted runner labels, in a repository
  owned by a user account with no runners of its own registered, since a
  self-hosted runner may carry any label;
- no job that calls another workflow with `uses`.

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
import re
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from shell_command import CommandCall

RUN_PATH = "repos/{{owner}}/{{repo}}/actions/runs/{run}"
JOB_PATH = "repos/{{owner}}/{{repo}}/actions/jobs/{job}"
REPOSITORY_PATH = "repos/{owner}/{repo}"
RUNNERS_PATH = "repos/{owner}/{repo}/actions/runners?per_page=1"
BRANCH_PATH = "repos/{{owner}}/{{repo}}/git/ref/heads/{branch}"
CONTENTS_PATH = "repos/{{owner}}/{{repo}}/contents/{path}?ref={ref}"
FILE_COMMITS_PATH = "repos/{{owner}}/{{repo}}/commits?sha={branch}&path={path}&per_page=1"
COMPARE_PATH = "repos/{{owner}}/{{repo}}/compare/{base}...{head}"
HEAD_PULLS_PATH = "repos/{{owner}}/{{repo}}/commits/{head}/pulls"
WORKFLOWS_FOLDER = ".github/workflows"
WORKFLOW_SUFFIXES = (".yml", ".yaml")
FILE_TYPE = "file"
FOLDER_TYPE = "dir"
MAX_WORKFLOW_FILES = 20
USER_OWNER = "User"
PULL_REQUEST_EVENT = "pull_request"
ANCESTOR_STATUSES = frozenset({"ahead", "identical"})
ALLOWED_TRIGGERS = frozenset({"pull_request", "push", "workflow_dispatch", "merge_group"})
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
PLAIN_FLOW_SEQUENCE = re.compile(r"^\[[^\[\]{}&*'\"]*\]$")
QUOTED_KEY = re.compile(r"^(-\s+)?[\"'][^\"']*[\"']\s*:")
KEY_LINE = re.compile(r"^(-\s+)?([A-Za-z0-9_.-]+)\s*:(?:\s+(.*))?$")
ALIAS_OR_ANCHOR = re.compile(r"(^|[\s:\[,-])[&*][A-Za-z0-9_-]")
BLOCK_SCALAR = re.compile(r"^[|>][+-]?\d*$")
DOCUMENT_MARKERS = ("---", "...")
MERGE_KEY = "<<"
LIST_ITEM = "- "
RUN_KEY = "run"
TAB = "\t"
BACKSLASH = "\\"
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
PLAIN_RERUN_LINE = re.compile(r"[ \t]*gh[ \t]+run[ \t]+rerun(?:[ \t]+[A-Za-z0-9-]+)*[ \t]*")
GITHUB_TARGET_VARIABLES = ("GH_REPO", "GH_HOST")
ASK_BEFORE_PUSH_KEY = "shellGuard.askBeforePush"
GIT_CONFIG_UNSET_EXIT = 1
GIT_TRUE = "true"
RUN_ID_FIELD = "run_id"
CHECK_FAILED_REASON = "the re-run check failed: {error}"
REFUSAL_TEXT = "배포할 수 없는 작업인지 확인하지 못한 까닭: {reasons}"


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
    number: str
    is_job: bool


@dataclass(frozen=True)
class _GitHub:
    """`host_options` is empty where the caller reads from gh's default server."""

    cwd: Path
    deadline: float
    host_options: tuple[str, ...]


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
    return tuple(call.argv[: len(RERUN_COMMAND)]) == RERUN_COMMAND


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
        return judge_rerun_call(call, deadline)


def judge_rerun_call(call: CommandCall, deadline: float) -> RerunJudgment:
    """Judged on the run it names in the repository gh finds from its folder; never raises."""
    try:
        target = _read_rerun_target(call.argv[len(RERUN_COMMAND) :])

        if call.cwd is None:
            return _make_refusal(["the folder it runs in is not known"])
        elif _is_asked_before_push(call.cwd, deadline):
            return _make_refusal([f"the repository asks before each push ({ASK_BEFORE_PUSH_KEY})"])
        else:
            return _judge_target(target, Path(call.cwd), deadline)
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
    problems = [
        (not PLAIN_RERUN_LINE.fullmatch(command), "the line is more than one re-run in plain words"),
        (len(calls) != 1 or calls[0].argv != command.split(), "the shell would run other words than the line's"),
        (bool(named), f"{', '.join(named)} points gh at another repository"),
    ]

    return [text for applies, text in problems if applies]


def _read_rerun_target(arguments: Sequence[str]) -> _RerunTarget:
    """The run or job the words name, in the forms `<run>`, `--job <job>` or `-j <job>` (which gh prefers to a run),
    with `--failed` and `--debug` at most once each; any other word or a repeat is not read."""
    positionals: list[str] = []
    jobs: list[str] = []
    switches: list[str] = []
    takes_job = False

    for argument in arguments:
        if takes_job:
            jobs.append(argument)
            takes_job = False
        elif argument in JOB_OPTIONS:
            takes_job = True
        elif argument == FAILED_SWITCH or argument in DEBUG_SWITCHES:
            switches.append(FAILED_SWITCH if argument == FAILED_SWITCH else DEBUG_SWITCH)
        elif argument.startswith(OPTION_PREFIX):
            raise _CommandError(f"it has an option this check does not read: {argument}")
        else:
            positionals.append(argument)
    return _make_rerun_target(positionals, jobs, switches, takes_job)


def _make_rerun_target(positionals: list[str], jobs: list[str], switches: list[str], takes_job: bool) -> _RerunTarget:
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
        return _RerunTarget(number=jobs[0], is_job=True)
    else:
        return _RerunTarget(number=positionals[0], is_job=False)


def _is_asked_before_push(folder: str, deadline: float) -> bool:
    """Whether the checkout sets `shellGuard.askBeforePush`, which marks a repository whose pushes deploy."""
    seconds = deadline - time.monotonic()

    if seconds < MIN_CALL_SECONDS:
        raise _ReadError("the time for reading the checkout ran out")
    else:
        try:
            result = subprocess.run(
                [GIT_PROGRAM, "-C", folder, "config", "--bool", "--get", ASK_BEFORE_PUSH_KEY],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding=ENCODING,
                timeout=seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise _ReadError(f"git config {ASK_BEFORE_PUSH_KEY}: {error}") from error
        if result.returncode == 0:
            return result.stdout.strip() == GIT_TRUE
        elif result.returncode == GIT_CONFIG_UNSET_EXIT:
            return False
        else:
            raise _ReadError(f"git config {ASK_BEFORE_PUSH_KEY} failed: {result.stderr.strip()[:200]}")


def _judge_target(target: _RerunTarget, cwd: Path, deadline: float) -> RerunJudgment:
    """`gh api` reads from the server gh is signed in to by default while `gh run rerun` goes to the repository's own
    server (gh 2.103.3, outside review, 2026-12-01), so every read names the repository's server."""
    host = _read_repository_host(_GitHub(cwd=cwd, deadline=deadline, host_options=()))

    if host == GITHUB_HOST:
        github = _GitHub(cwd=cwd, deadline=deadline, host_options=(HOSTNAME_OPTION, host))

        return _judge_run(_read_target_run(target, github), github)
    else:
        return _make_refusal([f"the repository is on {host}, not {GITHUB_HOST}"])


def _read_repository_host(github: _GitHub) -> str:
    url = _run_gh(REPOSITORY_URL_COMMAND, github).strip()
    host = urlparse(url).hostname

    if host:
        return host
    else:
        raise _ReadError(f"gh named no server for the repository: {url[:200]}")


def _read_target_run(target: _RerunTarget, github: _GitHub) -> str:
    if target.is_job:
        return _read_job_run(target.number, github)
    else:
        return target.number


def _read_job_run(job_id: str, github: _GitHub) -> str:
    run_id = _read_object(JOB_PATH.format(job=job_id), github).get(RUN_ID_FIELD)

    if isinstance(run_id, int) and not isinstance(run_id, bool):
        return str(run_id)
    else:
        raise _ReadError(f"job {job_id} names no run")


def _make_refusal(reasons: Sequence[str]) -> RerunJudgment:
    return RerunJudgment(allowed=False, reasons=tuple(reasons))


def judge_rerun(run_id: str, cwd: Path, deadline: float) -> RerunJudgment:
    """Whether re-running this run of the repository gh finds at `cwd` cannot deploy, read from gh's default server as
    pr-merge's own re-run request is sent; never raises."""
    return _judge_run(run_id, _GitHub(cwd=cwd, deadline=deadline, host_options=()))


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
    problems = [*_list_word_problems(text), *_list_syntax_problems(lines), *_list_duplicate_keys(lines)]

    if problems:
        return problems
    else:
        return [*_list_trigger_problems(lines), *_list_permission_problems(lines), *_list_job_problems(lines)]


def _list_rerun_problems(run_id: str, github: _GitHub) -> list[str]:
    run = _read_object(RUN_PATH.format(run=run_id), github)
    workflow_path = _read_text_field(run, PATH_FIELD)
    head = _read_text_field(run, HEAD_FIELD)
    repository = _read_object(REPOSITORY_PATH, github)
    branch = _read_text_field(repository, "default_branch")
    tip = _read_text_field(_read_object(BRANCH_PATH.format(branch=branch), github).get("object"), SHA_FIELD)
    files = _read_workflow_files(tip, github)
    shape_problems = [
        f"{path}: {problem}" for path, text in sorted(files.items()) for problem in find_shape_problems(text)
    ]

    if shape_problems:
        return shape_problems
    elif workflow_path not in files:
        return [f"{workflow_path} is not one of the workflows on {branch}"]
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
        count = _read_object(RUNNERS_PATH, github).get("total_count")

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
        commits_path = FILE_COMMITS_PATH.format(branch=quote(branch, safe=""), path=quote(workflow_path))
        commits = _read_api(commits_path, github)
        change = _read_text_field(_read_only_entry(commits), SHA_FIELD)
        status = _read_text_field(_read_object(COMPARE_PATH.format(base=change, head=head), github), "status")

        if status in ANCESTOR_STATUSES:
            return []
        else:
            return [f"{workflow_path} changed on {branch} after the run's commit branched off, so what ran is not known"]


def _read_pull_request_bases(head: str, github: _GitHub) -> set[str]:
    pulls = _read_api(HEAD_PULLS_PATH.format(head=head), github)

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
    listing = _read_api(CONTENTS_PATH.format(path=WORKFLOWS_FOLDER, ref=ref), github)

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
    answer = _read_object(CONTENTS_PATH.format(path=path, ref=ref), github)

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


def _read_api(path: str, github: _GitHub) -> Any:
    return _parse_json(path, _run_gh([API_COMMAND, path, *github.host_options], github))


def _run_gh(arguments: Sequence[str], github: _GitHub) -> str:
    seconds = github.deadline - time.monotonic()
    command = " ".join([GH_PROGRAM, *arguments])

    if seconds < MIN_CALL_SECONDS:
        raise _ReadError("the time for reading GitHub ran out")
    else:
        try:
            result = subprocess.run(
                [GH_PROGRAM, *arguments],
                cwd=github.cwd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding=ENCODING,
                timeout=seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise _ReadError(f"{command}: {error}") from error
        if result.returncode == 0:
            return result.stdout
        else:
            raise _ReadError(f"{command} failed: {result.stderr.strip()[:200]}")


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


def _list_word_problems(text: str) -> list[str]:
    words = sorted({match.group(0).lower() for match in FORBIDDEN_WORDS.finditer(text)})

    return [f"it mentions {word}" for word in words]


def _list_syntax_problems(lines: list[_Line]) -> list[str]:
    problems = [(line.number, _describe_syntax_problem(line)) for line in lines]

    return [f"line {number}: {problem}" for number, problem in problems if problem]


def _describe_syntax_problem(line: _Line) -> str:
    text = line.text
    match = KEY_LINE.match(text)
    value = (match.group(3) or "") if match else text.removeprefix(LIST_ITEM).strip()

    if TAB in line.raw:
        return "a tab"
    elif BACKSLASH in text:
        return "a backslash, which a double-quoted value reads as an escape"
    elif text in DOCUMENT_MARKERS:
        return "a document marker"
    elif QUOTED_KEY.match(text) or text.startswith(MERGE_KEY):
        return "a quoted or merge key"
    elif ALIAS_OR_ANCHOR.search(text):
        return "an anchor or alias"
    elif value.startswith("{"):
        return "a flow mapping"
    elif value.startswith("[") and not PLAIN_FLOW_SEQUENCE.match(value):
        return "a flow sequence with more than plain words"
    elif BLOCK_SCALAR.match(value) and not (match and match.group(2) == RUN_KEY):
        return "a multi-line value outside run"
    elif match is None and not text.startswith(LIST_ITEM):
        return "a line that is not a key or a list item"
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
    elif value:
        triggers = [word.strip() for word in value.strip("[]").split(",")]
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
