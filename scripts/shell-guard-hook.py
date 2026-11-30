#!/usr/bin/env python3
"""PreToolUse hook: stop irreversible shell mistakes before they run.

Expands the command with shell_command (aliases, functions, wrappers,
sh -c, eval, scripts, cd and git -C) and applies these checks:

  deny  direct git commit; commits go through claude-commit.py
  deny  a commit-wrapper call whose file list is known only at run time
  deny  staging or committing .env and other credential files
  ask   a commit-wrapper call with --include-unrecorded, which commits
        lines this session's write record does not show as its own
  ask   taking over another session's uncommitted files
        (session_writes.py adopt) while that session is not archived
        (neither applies in a task worktree, where the commit wrapper
        reads the folder's owner and worktree-guard-hook.py asks before a
        takeover; user decision, 2026-11-18)
  ask   a git push that is not routine: force, deletion, mirror, tags,
        all branches, another remote or ref, unknown options, or a
        repository that sets shellGuard.askBeforePush
  ask   starting an application in production, staging, or live mode
  deny  merging a pull request with `gh pr merge` or the merge API in a
        repository whose .agent-workflow.json names the pull-request
        mode; scripts/pr-merge.py merges there, one at a time and only on
        fresh checks (user decision, 2026-11-13)
  ask   merging a pull request in any other repository, such as a team's
  ask   pushing the base branch of a pull-request repository

Routine commits and pushes need no approval (user decision, 2026-11-09):
a push of the current branch to its own remote passes without a prompt.

Prints nothing when no check matches, so the normal permission flow
decides. A command the hook cannot finish judging is refused, since not
knowing must not read as safe (user decision, 2026-11-24): each check runs
on its own through judge_checks in hook_failure.py, so a check that fails
keeps the others' findings; a Git check that fails refuses, and the
production check, which asks anyway, asks. A Git answer the hook cannot
read raises GitReadError instead of reading as nothing there, and an
error before the checks, such as a command too deep to follow, gets
FAILURE_POLICY's refusal. The settings entry blocks on failure, so a crash
or a timeout refuses the call too.

The --include-unrecorded dialog is the only question about those lines
(user decision, 2026-11-11): it lists them, and the session does not ask
in chat first. It keeps the contents it lists them from, and the commit
wrapper commits exactly those, refusing a file that changed after the
dialog. The wrapper keeps each such call it runs as approved, since it
runs only after this dialog, so a retry whose files still hold the
approved contents, such as one after HEAD moved, is not asked again,
whatever else runs meanwhile (session_writes.is_include_approved).
With --no-stage the wrapper commits its prepared index as it is, so the
dialog lists and keeps the index's contents instead of the working tree's.

A Claude session started in Orca has no app record of the session that
started it, so the hooks that skip or reword their checks for such a session
read the mark on the first line of its brief instead (`session_lineage`,
user decision, 2026-11-30). The guard refuses `orca agent launch` or `orca
worktree create` with a Claude agent unless every --prompt is literal text
whose first line marks this session as its starter, as started by it or as
top-level, and sends the other Claude starts it knows (`orca orchestration
worker-start`, `orca terminal create --command claude …`) to those two, so
the mark is never left out by habit. A brief typed later with `orca
terminal send` is out of its reach.
"""

from __future__ import annotations

import functools
import os
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from commit_arguments import CommitArguments, CommitArgumentsError, parse_commit_arguments
from folder_owner import find_linked_worktree
from hook_failure import Check, Decision, FailurePolicy, Finding, judge_checks, run_hook
from secret_files import get_credential_reason, read_file_head
from session_lineage import (
    find_brief_mark,
    find_session_record,
    is_archived,
    make_starter_line,
    make_top_level_line,
    read_session_title,
)
from session_writes import (
    INDEX_VARIABLE,
    add_include_offer,
    find_repository_paths,
    is_include_approved,
    list_unproven_lines,
    read_index_blobs,
)
from shell_command import (
    CommandCall,
    GitCommand,
    expand_shell_command,
    find_script_index,
    join_directory,
    parse_git_command,
)
from workflow_policy import (
    GitReadError,
    WorkflowMode,
    find_repository_root,
    has_git_location_variable,
    read_checkout_policy,
    read_original_checkout,
)

FAILURE_POLICY = FailurePolicy.blocking(
    "shell-guard-hook",
    Decision.DENY,
    "The shell guard could not analyze this command ({error}), so it refuses it rather than let a commit, a push, a merge, or a production run through unchecked. Retry it or split it; if every command is refused, tell the user, since the README's Hooks section (failure handling) says how to repair the guard from a terminal.",
)
GIT_CHECK_FAILURE_REASON = "The shell guard could not finish its {check} check ({{error}}), so it refuses this command rather than let it through unchecked. Retry it; if it keeps failing, tell the user."
SESSION_START_CHECK_FAILURE_REASON = "The shell guard could not finish its session-start check ({error}). Approve only if this command does not start a Claude session in Orca, or the first line of its --prompt marks this session as its starter."
PRODUCTION_CHECK_FAILURE_REASON = "The shell guard could not finish its production-mode check ({error}). Approve only if this command does not start an application in production, staging, or live mode."
TERMINAL_TOOL = "mcp__terminal__run_in_terminal"
CONFIG_DIRECTORY_VARIABLE = "CLAUDE_CONFIG_DIR"
DEFAULT_CONFIG_DIRECTORY = "~/.claude"
SESSION_KEY = "session_id"
MAX_SHOWN_INCLUDE_LINES = 8
MAX_SHOWN_LINE_LENGTH = 160
COMMIT_REASON = (
    "Direct git commit blocked. Use ~/.claude/scripts/claude-commit.py "
    "with message and files as args (prepend --amend if amending). "
    "The wrapper validates subject/body format (type prefix, line "
    "length, body lines, bullet count, no internal terms), runs "
    "amend check, stages exact files, prints diff --cached --stat "
    "plus verification table, then invokes git commit via subprocess "
    "so this hook does not re-fire."
)
CREDENTIAL_REASON = (
    "Staging or committing credential files is blocked: {files}. Keep "
    "secrets out of git: add the file to .gitignore and commit a redacted "
    "copy named like .env.example instead. If the user really wants this "
    "file committed, the user must run the command personally."
)
DYNAMIC_FILES_REASON = (
    "The commit wrapper got file names known only when the command runs (a "
    "variable, a wildcard, or a list piped in): "
    "{command}{origin}. List each file you changed by name, never from git "
    "status output, so the commit holds only your own work."
)
INCLUDE_UNRECORDED_REASON = (
    "이 커밋에는 쓰기 기록으로는 이 세션이 썼다고 확인되지 않은 줄이 함께 들어갑니다. "
    "아래 줄이 이 커밋에 들어가도 되면 승인해 주세요. 거절하시면 세션이 그 파일을 빼고 커밋합니다.\n"
    "{lines}\n명령: {command}{origin}"
)
INCLUDE_OFFER_UNKNOWN = "the dialog cannot keep what this call would commit of {paths}, since its session, repository, or index is not known before it runs"
INCLUDE_LINES_MORE = "  … 그 밖에 {count}줄"
PUSH_REASON = "This push needs your approval because it {risks}: {command}{origin}."
PRODUCTION_REASON = (
    "This starts an application in production, staging, or live mode "
    "({trigger}): {command}{origin}. Approve only after checking which "
    "config and endpoints it loads."
)
STARTER_LINE_REASON = (
    "This starts a Claude session in Orca, which keeps no record of which session started it, so "
    "make the first line of the --prompt brief {line}, or {top_line} for a session that leads on its own such as a "
    "new master, and run it again; the new session's hooks read that line: {command}{origin}."
)
MISSING_BRIEF_REASON = (
    "This starts a Claude session in Orca without a brief, so its hooks cannot tell which session "
    "started it: give --prompt a brief whose first line is {line}, or {top_line} for a session that leads on its own "
    "such as a new master or a tab the user leads: {command}{origin}."
)
UNREADABLE_BRIEF_REASON = (
    "This starts a Claude session in Orca with a brief that comes partly from a variable or a "
    "command, which the guard cannot read: give the brief as text in --prompt, whose first line is {line}, or "
    "{top_line} for a session that leads on its own: {command}{origin}."
)
UNCHECKED_START_REASON = (
    "Start a Claude session in Orca with orca agent launch or orca worktree create and --prompt, "
    "whose brief's first line the guard can check, so the new session's hooks know which session started it: "
    "{command}{origin}."
)
MERGE_TOOL_REASON = (
    "This repository merges pull requests through ~/.claude/scripts/pr-merge.py "
    "(its .agent-workflow.json names the pull-request mode): run that in the task's "
    "worktree instead, which merges one pull request at a time and only when its head "
    "contains the current base branch and its required checks passed: {command}{origin}."
)
MERGE_APPROVAL_REASON = (
    "This merges a pull request in a repository that records no guarded pull-request "
    "workflow, so it needs your approval: {command}{origin}."
)
ADOPTION_REASON = (
    "이 명령은 다른 세션({sender})이 아직 커밋하지 않은 줄을 이 세션 것으로 넘겨받습니다: {files}. "
    "그 세션은 {state}. 그 세션이 이 파일을 넘긴 것이 맞을 때만 승인해 주세요. "
    "거절하시면 커밋할 때 그 줄을 따로 여쭙니다.\n명령: {command}{origin}"
)
ADOPTION_OPEN_STATE = "아직 닫히지 않았습니다"
ADOPTION_UNKNOWN_STATE = "앱 기록에 없어 닫혔는지 알 수 없습니다"
FORCE_PUSH_RISK = "rewrites history on the remote (force push)"
DELETE_PUSH_RISK = "deletes a branch or tag on the remote"
MIRROR_PUSH_RISK = "makes the remote match every local ref (mirror)"
ALL_BRANCHES_PUSH_RISK = "pushes every branch"
TAG_PUSH_RISK = "publishes tags"
OTHER_OPTION_PUSH_RISK = "uses options outside a routine push ({options})"
DYNAMIC_PUSH_RISK = "has a command name, folder, or arguments known only when it runs"
GIT_ENVIRONMENT_PUSH_RISK = "sets Git environment variables that change what it pushes ({names})"
FOLLOW_TAGS_PUSH_RISK = "publishes tags through push.followTags"
UNKNOWN_FOLDER_PUSH_RISK = "runs in a folder the guard cannot see"
DETACHED_PUSH_RISK = "runs with no current branch"
OTHER_REMOTE_PUSH_RISK = "pushes to {remote} instead of the branch's remote {expected}"
OTHER_REF_PUSH_RISK = "pushes refs other than the current branch ({refs})"
OTHER_UPSTREAM_PUSH_RISK = "pushes to the upstream branch {merge}, not one named like the current branch"
PUSH_DEFAULT_RISK = "relies on push.default={value}, which pushes more than the current branch"
CONFIGURED_REFSPEC_PUSH_RISK = "follows the refs set in remote.{remote}.push"
REPOSITORY_ASKS_PUSH_RISK = "is in a repository that asks before every push (shellGuard.askBeforePush)"
BASE_BRANCH_PUSH_RISK = "pushes the base branch of a pull-request repository, which only merged pull requests change"
GH_PROGRAM = "gh"
GH_PULL_REQUEST_MERGE = ["pr", "merge"]
GH_API_COMMAND = "api"
GH_REPOSITORY_OPTIONS = frozenset({"-R", "--repo"})
SHORT_METHOD_OPTION = "-X"
GH_METHOD_OPTIONS = frozenset({SHORT_METHOD_OPTION, "--method"})
MERGE_METHOD = "PUT"
MERGE_API_PATH = re.compile(r"(?:^|/)repos/[^/]+/[^/]+/pulls/\d+/merge/?$")
GRAPHQL_PATH = "graphql"
GRAPHQL_MERGE = "mergePullRequest"
RISK_SEPARATOR = "; "
MAX_SHOWN_COMMAND_LENGTH = 160
COMMIT_WRAPPER_NAME = "claude-commit.py"
SESSION_WRITES_NAME = "session_writes.py"
ADOPT_COMMAND = "adopt"
FROM_OPTION = "--from"
DYNAMIC_MARKER = "$"
ORCA_PROGRAM = "orca"
ORCA_BRIEFED_STARTS = frozenset({("agent", "launch"), ("worktree", "create")})
ORCA_UNCHECKED_STARTS = frozenset({("orchestration", "worker-start")})
ORCA_TERMINAL_CREATE = ("terminal", "create")
ORCA_GLOBAL_VALUE_OPTIONS = frozenset({"--pairing-code", "--environment"})
ORCA_AGENT_OPTIONS = frozenset({"--agent"})
ORCA_PROMPT_OPTIONS = frozenset({"--prompt"})
ORCA_COMMAND_OPTIONS = frozenset({"--command"})
CLAUDE_AGENT = "claude"
CLAUDE_AGENT_PREFIX = "claude-"
COMMIT_SUBCOMMAND = "commit"
PUSH_SUBCOMMAND = "push"
STAGE_SUBCOMMANDS = frozenset({"add", "stage"})
RISKY_GIT_SUBCOMMANDS = frozenset({COMMIT_SUBCOMMAND, PUSH_SUBCOMMAND}) | STAGE_SUBCOMMANDS
ADD_ALL_FLAGS = frozenset({"-A", "--all", "--no-ignore-removal"})
ADD_UPDATE_FLAGS = frozenset({"-u", "--update"})
ADD_FORCE_FLAGS = frozenset({"-f", "--force"})
DRY_RUN_FLAGS = frozenset({"-n", "--dry-run"})
HELP_FLAGS = frozenset({"-h", "--help"})
PATHSPEC_FILE_OPTION = "--pathspec-from-file"
ADD_OPTIONS_WITH_ARGUMENT = frozenset({PATHSPEC_FILE_OPTION})
WHOLE_TREE_PATHSPEC = ":/"
PATHSPEC_MAGIC_PREFIX = ":"
OPTION_END = "--"
STATUS_TIMEOUT_SECONDS = 10
GIT_LOCATION_OPTIONS = ("--git-dir", "--work-tree")
NO_CURRENT_BRANCH_EXIT_CODES = frozenset({1})
UNTRACKED_STATUS = "??"
IGNORED_STATUS = "!!"
RENAME_OR_COPY_STATUSES = "RC"
UNSTAGED_UNCHANGED_OR_DELETED = " D"
PUSH_FORCE_FLAGS = frozenset({"-f", "--force", "--force-with-lease", "--force-if-includes"})
PUSH_DELETE_FLAGS = frozenset({"-d", "--delete", "--prune"})
PUSH_MIRROR_FLAG = "--mirror"
PUSH_ALL_BRANCH_FLAGS = frozenset({"--all", "--branches"})
PUSH_TAG_FLAGS = frozenset({"--tags", "--follow-tags"})
RISKY_PUSH_FLAGS = PUSH_FORCE_FLAGS | PUSH_DELETE_FLAGS | PUSH_ALL_BRANCH_FLAGS | PUSH_TAG_FLAGS | {PUSH_MIRROR_FLAG}
ROUTINE_PUSH_FLAGS = frozenset({
    "-q",
    "--quiet",
    "-v",
    "--verbose",
    "-u",
    "--set-upstream",
    "--porcelain",
    "--progress",
    "--no-progress",
})
ROUTINE_PUSH_DEFAULTS = frozenset({"", "simple", "current", "upstream"})
UPSTREAM_PUSH_DEFAULT = "upstream"
PUSH_DEFAULT_KEY = "push.default"
PUSH_FOLLOW_TAGS_KEY = "push.followtags"
REMOTE_PUSH_DEFAULT_KEY = "remote.pushdefault"
ASK_BEFORE_PUSH_KEY = "shellguard.askbeforepush"
BRANCH_PUSH_REMOTE_KEY = "branch.{branch}.pushremote"
BRANCH_REMOTE_KEY = "branch.{branch}.remote"
BRANCH_MERGE_KEY = "branch.{branch}.merge"
REMOTE_PUSH_REFSPEC_KEY = "remote.{remote}.push"
REMOTE_MIRROR_KEY = "remote.{remote}.mirror"
CURRENT_BRANCH_ARGUMENTS = ["symbolic-ref", "--quiet", "--short", "HEAD"]
CONFIG_LIST_ARGUMENTS = ["config", "--list", "-z"]
CONFIG_ENTRY_SEPARATOR = "\0"
CONFIG_VALUE_SEPARATOR = "\n"
GIT_VARIABLE_PREFIX = "GIT_"
NO_DRY_RUN_FLAG = "--no-dry-run"
GLOB_CHARACTERS = frozenset("*?")
DEFAULT_REMOTE = "origin"
HEAD_REF = "HEAD"
BRANCH_REF_PREFIX = "refs/heads/"
REFSPEC_SEPARATOR = ":"
GIT_TRUE_VALUES = frozenset({"true", "yes", "on", "1"})
IMPLICIT_TRUE = "true"
PUSH_OPTIONS_WITH_ARGUMENT = frozenset({"-o", "--push-option", "--repo", "--receive-pack", "--exec"})
FORCE_REFSPEC_PREFIX = "+"
DELETE_REFSPEC_PREFIX = ":"
PRODUCTION_TOKENS = frozenset({
    "production",
    "prod",
    "prd",
    "preprod",
    "preproduction",
    "live",
    "staging",
    "stage",
    "stg",
})
TOKEN_SPLIT_PATTERN = re.compile(r"[^A-Za-z0-9]+")
NAME_SEPARATOR_PATTERN = re.compile(r"[.-]")
ENV_NAME_PATTERN = re.compile(
    r"^(?:[A-Z0-9]+_)*(?:ENV|ENVIRONMENT|STAGE|MODE|PROFILE|PROFILES|PROFILES_ACTIVE|SETTINGS_MODULE|ENV_FILE)$"
)
EXPORT_COMMANDS = frozenset({"export", "declare", "typeset", "local", "readonly", "setenv"})
NON_APPLICATION_COMMANDS = frozenset({
    "grep", "egrep", "fgrep", "rg", "ag", "ack", "sed", "awk", "gawk", "cat",
    "less", "more", "head", "tail", "echo", "printf", "wc", "sort", "uniq",
    "cut", "tr", "jq", "yq", "find", "ls", "file", "stat", "diff", "git",
    "test", "[", "[[", "true", "false", "man", "which", "type", "whence",
    "where", "strings", "xxd", "od", "hexdump", "base64", "md5", "shasum",
    "sha256sum", "column", "nl", "tee", "touch", "mkdir", "rm", "cp", "mv",
    "ln", "chmod", "chown", "basename", "dirname", "realpath", "readlink",
    "date", "sleep", "cd", "pushd", "popd", "pwd",
})
PRODUCTION_VALUE_OPTIONS = frozenset({
    "--env",
    "--environment",
    "--mode",
    "--profile",
    "--profiles",
    "--stage",
    "--configuration",
    "--config",
    "--settings",
    "--env-file",
})
SHORT_ENVIRONMENT_OPTION = "-e"
PRODUCTION_FLAGS = frozenset({"--prod", "--production"})
JVM_PROPERTY_PREFIX = "-D"
LONG_OPTION_PREFIX = "--"
PACKAGE_MANAGERS = frozenset({"npm", "yarn", "pnpm", "bun"})
PACKAGE_RUN_WORDS = frozenset({"run", "run-script"})
INSTALL_WORDS = frozenset({
    "install", "i", "ci", "add", "prune", "update", "upgrade", "remove",
    "rm", "uninstall", "dedupe", "rebuild", "link", "audit", "outdated",
})
BUILD_PREFIX = "build"
BUILD_EXECUTABLES = frozenset({"webpack", "rollup", "esbuild", "tsc"})
TASK_RUNNERS = frozenset({"make", "gmake", "just", "task", "rake", "mage"})
SERVICE_ACTIONS = {
    "pm2": frozenset({"start", "restart", "reload", "stop", "delete"}),
    "systemctl": frozenset({"start", "restart", "reload", "stop", "enable"}),
    "service": frozenset({"start", "restart", "reload", "stop"}),
}
CONTAINER_TOOLS = frozenset({"docker", "podman"})
COMPOSE_TOOL = "docker-compose"
COMPOSE_SUBCOMMAND = "compose"
COMPOSE_FILE_OPTIONS = frozenset({"-f", "--file", "--env-file"})
COMPOSE_OPTIONS_WITH_ARGUMENT = frozenset({
    "-f",
    "--file",
    "-p",
    "--project-name",
    "--profile",
    "--env-file",
    "--project-directory",
    "--ansi",
    "--parallel",
    "--progress",
})


@dataclass(frozen=True)
class IncludeOffer:
    """The contents a --include-unrecorded dialog shows: `paths` in the repository at `root`, in the command's order."""

    root: str
    paths: list[str]
    blobs: dict[str, str | None]


class IncludeOfferError(Exception):
    """The --include-unrecorded dialog cannot keep or list what the commit would take, so the call is refused."""


@dataclass
class AddArguments:
    pathspecs: list[str]
    stages_all: bool
    stages_tracked_only: bool
    includes_ignored: bool
    is_dry_run: bool
    reads_pathspec_file: bool


def main() -> int:
    return run_hook(make_output, FAILURE_POLICY)


def make_output(payload: dict[str, Any]) -> dict[str, Any] | None:
    command, cwd = read_tool_command(payload)
    session_id = payload.get(SESSION_KEY) or None

    return decide(command, cwd, session_id) if command else None


def read_tool_command(payload: dict) -> tuple[str, str | None]:
    tool_input = payload.get("tool_input") or {}
    command = tool_input.get("command")
    cwd = payload.get("cwd")

    if payload.get("tool_name") == TERMINAL_TOOL and tool_input.get("tab_id"):
        cwd = None
    elif payload.get("tool_name") == TERMINAL_TOOL and tool_input.get("cwd"):
        cwd = join_directory(cwd, tool_input["cwd"])
    return (command if isinstance(command, str) else ""), cwd


def decide(command: str, cwd: str | None, session_id: str | None = None) -> dict[str, Any] | None:
    """Run each check on its own, so a check that fails gives its own answer and keeps the others' findings; an error
    before them, such as a command too deep to follow, raises to the failure policy."""
    calls = expand_command(command, cwd)
    git_commands = find_git_commands(calls)
    merge_calls = [call for call in calls if is_pull_request_merge(call)]
    git_environment = find_git_environment_names(calls)
    checks = [
        make_git_check("commit", Decision.DENY, functools.partial(find_commit_reasons, git_commands)),
        make_git_check("commit file list", Decision.DENY, functools.partial(find_dynamic_file_reasons, calls)),
        make_git_check("credential", Decision.DENY, functools.partial(find_credential_reasons, calls, git_commands)),
        Check(functools.partial(find_merge_findings, merge_calls), Decision.DENY, make_git_failure_reason("merge")),
        make_git_check("push", Decision.ASK, functools.partial(find_push_reasons, git_commands, git_environment)),
        make_git_check(
            "unrecorded lines",
            Decision.ASK,
            functools.partial(find_unrecorded_include_reasons, calls, session_id),
        ),
        make_git_check("file takeover", Decision.ASK, functools.partial(find_adoption_reasons, calls)),
        Check(
            functools.partial(make_findings, Decision.ASK, functools.partial(find_production_reasons, calls)),
            Decision.ASK,
            PRODUCTION_CHECK_FAILURE_REASON,
        ),
        Check(
            functools.partial(
                make_findings,
                Decision.DENY,
                functools.partial(find_session_start_reasons, calls, session_id),
            ),
            Decision.ASK,
            SESSION_START_CHECK_FAILURE_REASON,
        ),
    ]

    return judge_checks(checks)


def make_git_check(name: str, decision: Decision, find_reasons: Callable[[], list[str]]) -> Check:
    """A Git check gives its reasons its usual answer, and refuses when it cannot finish, whatever it usually answers."""
    return Check(functools.partial(make_findings, decision, find_reasons), Decision.DENY, make_git_failure_reason(name))


def make_git_failure_reason(name: str) -> str:
    return GIT_CHECK_FAILURE_REASON.format(check=name)


def make_findings(decision: Decision, find_reasons: Callable[[], list[str]]) -> list[Finding]:
    return [Finding(decision, reason) for reason in find_reasons()]


def find_merge_findings(merge_calls: list[CommandCall]) -> list[Finding]:
    """Refuse a pull request merge where the repository records the pull-request workflow, and ask before any other."""
    return [make_merge_finding(call) for call in merge_calls]


def make_merge_finding(call: CommandCall) -> Finding:
    if is_guarded_merge(call):
        return Finding(Decision.DENY, describe_call(MERGE_TOOL_REASON, call))
    else:
        return Finding(Decision.ASK, describe_call(MERGE_APPROVAL_REASON, call))


def expand_command(command: str, cwd: str | None) -> list[CommandCall]:
    config_directory = Path(os.path.expanduser(os.environ.get(CONFIG_DIRECTORY_VARIABLE) or DEFAULT_CONFIG_DIRECTORY))

    return expand_shell_command(command, cwd, config_directory)


def find_git_commands(calls: list[CommandCall]) -> list[tuple[CommandCall, GitCommand]]:
    found: list[tuple[CommandCall, GitCommand]] = []

    for call in calls:
        git_command = parse_git_command(call.argv, call.cwd) or parse_dynamic_git_command(call)

        if git_command:
            found.append((call, git_command))
    return found


def parse_dynamic_git_command(call: CommandCall) -> GitCommand | None:
    git_command = parse_git_command(["git", *call.argv[1:]], call.cwd) if call.dynamic_name else None

    if git_command and git_command.subcommand in RISKY_GIT_SUBCOMMANDS:
        return git_command
    else:
        return None


def find_commit_reasons(git_commands: list[tuple[CommandCall, GitCommand]]) -> list[str]:
    has_commit = any(git_command.subcommand == COMMIT_SUBCOMMAND for _, git_command in git_commands)

    return [COMMIT_REASON] if has_commit else []


def find_dynamic_file_reasons(calls: list[CommandCall]) -> list[str]:
    dynamic_calls = [call for call in calls if has_dynamic_wrapper_files(call)]

    return [DYNAMIC_FILES_REASON.format(command=show_command(call), origin=show_origin(call)) for call in dynamic_calls]


def has_dynamic_wrapper_files(call: CommandCall) -> bool:
    is_wrapper = find_commit_wrapper_index(call.argv) >= 0
    paths = find_commit_wrapper_files(call.argv)

    return is_wrapper and (call.unknown_arguments or any(is_dynamic_path(path) for path in paths))


def find_credential_reasons(
    calls: list[CommandCall],
    git_commands: list[tuple[CommandCall, GitCommand]],
) -> list[str]:
    findings: list[str] = []

    for call, git_command in git_commands:
        if git_command.subcommand in STAGE_SUBCOMMANDS:
            findings.extend(find_staged_credentials(call, git_command))
    for call in calls:
        findings.extend(find_commit_wrapper_credentials(call))
    if findings:
        return [CREDENTIAL_REASON.format(files=", ".join(dict.fromkeys(findings)))]
    else:
        return []


def find_staged_credentials(call: CommandCall, git_command: GitCommand) -> list[str]:
    add_arguments = parse_add_arguments(git_command.arguments)
    literal_pathspecs = [pathspec for pathspec in add_arguments.pathspecs if DYNAMIC_MARKER not in pathspec]
    has_unknown_paths = call.unknown_arguments or len(literal_pathspecs) < len(add_arguments.pathspecs)

    if add_arguments.is_dry_run:
        return []
    else:
        plain_pathspecs = [pathspec for pathspec in literal_pathspecs if not pathspec.startswith(PATHSPEC_MAGIC_PREFIX)]
        named = describe_credentials(plain_pathspecs, git_command.work_dir)
        candidates = list_add_candidates(git_command, add_arguments, literal_pathspecs, has_unknown_paths)
        return named + candidates


def parse_add_arguments(arguments: list[str]) -> AddArguments:
    flags: set[str] = set()
    pathspecs: list[str] = []
    index = 0
    reads_pathspec_file = False

    while index < len(arguments):
        argument = arguments[index]

        if argument == OPTION_END:
            pathspecs.extend(arguments[index + 1:])
            break
        elif argument.startswith("-"):
            flags.update(expand_short_flags(argument))
            reads_pathspec_file = reads_pathspec_file or argument.split("=", 1)[0] == PATHSPEC_FILE_OPTION
            index += 2 if argument in ADD_OPTIONS_WITH_ARGUMENT else 1
        else:
            pathspecs.append(argument)
            index += 1
    return AddArguments(
        pathspecs=pathspecs,
        stages_all=bool(flags & ADD_ALL_FLAGS),
        stages_tracked_only=bool(flags & ADD_UPDATE_FLAGS),
        includes_ignored=bool(flags & ADD_FORCE_FLAGS),
        is_dry_run=bool(flags & DRY_RUN_FLAGS),
        reads_pathspec_file=reads_pathspec_file,
    )


def list_add_candidates(
    git_command: GitCommand,
    add_arguments: AddArguments,
    literal_pathspecs: list[str],
    has_unknown_paths: bool,
) -> list[str]:
    stages_whole_tree = add_arguments.stages_all or add_arguments.stages_tracked_only
    uses_whole_tree = (
        has_unknown_paths or
        add_arguments.reads_pathspec_file or
        (stages_whole_tree and not literal_pathspecs)
    )
    pathspecs = [WHOLE_TREE_PATHSPEC] if uses_whole_tree else literal_pathspecs

    if pathspecs and git_command.work_dir:
        root, paths = run_status(git_command, pathspecs, add_arguments)
        return describe_credentials(paths, root)
    else:
        return []


def run_status(git_command: GitCommand, pathspecs: list[str], add_arguments: AddArguments) -> tuple[str, list[str]]:
    """The files a `git add` would stage; outside a repository there are none, since the add itself fails there. A Git
    location named by an option or inherited from the environment counts as a repository, as Git reads it so."""
    work_dir = git_command.work_dir or ""
    base = make_git_base(git_command, work_dir)
    ignored = ["--ignored=matching"] if add_arguments.includes_ignored else []
    status = ["status", "--porcelain=v1", "-z", "--untracked-files=all", *ignored, OPTION_END, *pathspecs]
    names_location = has_git_location_option(git_command) or has_git_location_variable()
    is_repository = find_repository_root(Path(work_dir)) is not None or names_location
    root = run_git_output([*base, "rev-parse", "--show-toplevel"]).strip() if is_repository else ""
    output = run_git_output([*base, *status]) if root else ""

    return root, parse_status_paths(output, add_arguments)


def has_git_location_option(git_command: GitCommand) -> bool:
    return any(option.startswith(GIT_LOCATION_OPTIONS) for option in git_command.global_options)


def make_git_base(git_command: GitCommand, work_dir: str) -> list[str]:
    return ["git", "--no-optional-locks", "-C", work_dir, *git_command.global_options]


def run_git_output(command: list[str], empty_exit_codes: frozenset[int] = frozenset()) -> str:
    """Git's output; an exit code in `empty_exit_codes` means there is nothing to read, and any other failure raises
    GitReadError, since a guard that cannot read Git must not read it as nothing there."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=STATUS_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise GitReadError(f"`{' '.join(command)}` did not run: {error}") from error
    else:
        return read_git_result(command, result, empty_exit_codes)


def read_git_result(
    command: list[str],
    result: subprocess.CompletedProcess[str],
    empty_exit_codes: frozenset[int],
) -> str:
    if result.returncode == 0:
        return result.stdout
    elif result.returncode in empty_exit_codes:
        return ""
    else:
        raise GitReadError(f"`{' '.join(command)}` failed: {result.stderr.strip() or result.returncode}")


def parse_status_paths(output: str, add_arguments: AddArguments) -> list[str]:
    entries = output.split("\0")
    paths: list[str] = []
    index = 0

    while index < len(entries):
        entry = entries[index]
        status = entry[:2]

        index += 2 if status[:1] and status[0] in RENAME_OR_COPY_STATUSES else 1
        if len(entry) > 3 and is_add_candidate(status, add_arguments):
            paths.append(entry[3:])
    return paths


def is_add_candidate(status: str, add_arguments: AddArguments) -> bool:
    if status == UNTRACKED_STATUS:
        return not add_arguments.stages_tracked_only
    elif status == IGNORED_STATUS:
        return add_arguments.includes_ignored and not add_arguments.stages_tracked_only
    else:
        return status[1:2] not in UNSTAGED_UNCHANGED_OR_DELETED


def find_commit_wrapper_credentials(call: CommandCall) -> list[str]:
    return describe_credentials(find_commit_wrapper_files(call.argv), call.cwd)


def find_unrecorded_include_reasons(calls: list[CommandCall], session_id: str | None) -> list[str]:
    reasons: list[str] = []

    for call in calls:
        arguments = read_commit_wrapper_arguments(call.argv)
        included = arguments.included_paths if arguments is not None and not is_task_worktree_call(call) else ()

        if arguments is not None and included:
            reasons.extend(find_include_reasons(call, arguments, session_id))
    return reasons


def find_include_reasons(call: CommandCall, arguments: CommitArguments, session_id: str | None) -> list[str]:
    """Ask before committing lines the write record cannot show as this session's, unless the user approved these
    very contents already; a dialog that cannot keep or list them raises, so the call is refused."""
    if session_id is not None:
        offer = offer_include(call, arguments, session_id)
        is_approved = is_include_approved(session_id, offer.root, offer.blobs)

        return [] if is_approved else [make_include_reason(call, arguments.included_paths, offer, session_id)]
    else:
        raise make_include_offer_error(arguments.included_paths)


def offer_include(call: CommandCall, arguments: CommitArguments, session_id: str) -> IncludeOffer:
    """Keep the files' contents as the dialog will show them, which the commit wrapper then commits exactly.

    With --no-stage they are the contents of the index the call commits. A
    call outside a repository, or one that names an index whose place is
    known only when it runs, raises IncludeOfferError, and a file that
    cannot be stored raises too: the dialog could not show what the commit
    would take (user decision, 2026-11-24).
    """
    included = arguments.included_paths
    scope = find_repository_paths(call.cwd, included) if call.cwd else None
    index_values = list_index_values(call) if arguments.no_stage else []
    index_file = join_directory(call.cwd, index_values[-1]) if index_values else None
    is_index_known = not index_values or index_file is not None

    if scope is not None and is_index_known:
        return add_offer(session_id, *scope, arguments.no_stage, index_file)
    else:
        raise make_include_offer_error(included)


def make_include_offer_error(paths: Sequence[str]) -> IncludeOfferError:
    return IncludeOfferError(INCLUDE_OFFER_UNKNOWN.format(paths=", ".join(paths)))


def list_index_values(call: CommandCall) -> list[str]:
    """The GIT_INDEX_FILE values a call sets for its git commands; none means the repository's own index."""
    return [value for name, value in list_call_assignments(call) if name == INDEX_VARIABLE]


def add_offer(
    session_id: str,
    root: str,
    paths: list[str],
    from_index: bool,
    index_file: str | None,
) -> IncludeOffer:
    """Keep the dialog's contents; a file or an index that cannot be read or stored raises SessionWritesError."""
    index_blobs = read_index_blobs(root, paths, index_file) if from_index else None

    return IncludeOffer(root, paths, add_include_offer(session_id, root, paths, index_blobs))


def make_include_reason(call: CommandCall, paths: Sequence[str], offer: IncludeOffer, session_id: str) -> str:
    listing = "\n".join(describe_unproven_lines(offer, index, path, session_id) for index, path in enumerate(paths))

    return INCLUDE_UNRECORDED_REASON.format(lines=listing, command=show_command(call), origin=show_origin(call))


def describe_unproven_lines(offer: IncludeOffer, index: int, path: str, session_id: str) -> str:
    """The lines --include-unrecorded adds for one file as the dialog shows them; a record that cannot be read
    raises, since a dialog that cannot list them would ask about lines the user cannot see."""
    repository_path = offer.paths[index]
    lines = list_unproven_lines(session_id, offer.root, repository_path, offer.blobs[repository_path])
    shown = [f"  {shorten_line(line)}" for line in lines[:MAX_SHOWN_INCLUDE_LINES]]
    hidden = len(lines) - MAX_SHOWN_INCLUDE_LINES
    more = [INCLUDE_LINES_MORE.format(count=hidden)] if hidden > 0 else []

    return "\n".join([f"{path}:", *shown, *more])


def shorten_line(line: str) -> str:
    if len(line) > MAX_SHOWN_LINE_LENGTH:
        return line[:MAX_SHOWN_LINE_LENGTH] + "…"
    else:
        return line


def find_adoption_reasons(calls: list[CommandCall]) -> list[str]:
    """Ask before a takeover of files from a session the app has not archived, since it may still commit them."""
    takeovers = [
        (call, takeover)
        for call in calls
        if (takeover := read_adoption_arguments(call.argv)) is not None and not is_task_worktree_call(call)
    ]
    reasons: list[str] = []

    for call, (sender, files) in takeovers:
        record = find_session_record(sender)

        if not is_archived(record):
            reasons.append(make_adoption_reason(call, sender, files, record))
    return reasons


def is_task_worktree_call(call: CommandCall) -> bool:
    """In a task worktree the commit wrapper reads the folder's owner, and the folder guard asks before a takeover,
    so neither dialog about recorded lines applies there. The folder comes from the command's `cd` words, so a link
    loop resolves without raising (os.path.realpath)."""
    return call.cwd is not None and find_linked_worktree(Path(os.path.realpath(call.cwd))) is not None


def read_adoption_arguments(argv: list[str]) -> tuple[str, list[str]] | None:
    """The session and files of a `session_writes.py adopt --from <session> <file>...` call, or None for any other."""
    script_index = find_script_index(argv, SESSION_WRITES_NAME)
    arguments = argv[script_index + 1 :] if script_index >= 0 else []

    if arguments[:2] == [ADOPT_COMMAND, FROM_OPTION] and len(arguments) > 3:
        return arguments[2], arguments[3:]
    else:
        return None


def make_adoption_reason(call: CommandCall, sender: str, files: list[str], record: dict[str, object] | None) -> str:
    title = read_session_title(record) if record is not None else ""
    shown = f"{title}, {sender}" if title else sender
    state = ADOPTION_OPEN_STATE if record is not None else ADOPTION_UNKNOWN_STATE

    return ADOPTION_REASON.format(
        sender=shown,
        files=", ".join(files),
        state=state,
        command=show_command(call),
        origin=show_origin(call),
    )


def find_commit_wrapper_files(argv: list[str]) -> list[str]:
    arguments = read_commit_wrapper_arguments(argv)

    return list(arguments.files) if arguments is not None else []


def read_commit_wrapper_arguments(argv: list[str]) -> CommitArguments | None:
    script_index = find_commit_wrapper_index(argv)

    if script_index < 0:
        return None
    else:
        return parse_wrapper_arguments(argv[script_index + 1 :])


def parse_wrapper_arguments(arguments: list[str]) -> CommitArguments | None:
    try:
        return parse_commit_arguments(arguments)
    except CommitArgumentsError:
        return None


def find_commit_wrapper_index(argv: list[str]) -> int:
    return find_script_index(argv, COMMIT_WRAPPER_NAME)


def describe_credentials(paths: list[str], base: str | None) -> list[str]:
    findings: list[str] = []

    for path in paths:
        full_path = join_directory(base, path) or path
        reason = get_credential_reason(path, functools.partial(read_file_head, full_path))

        if reason:
            findings.append(f"{path} ({reason})")
    return findings


def find_git_environment_names(calls: list[CommandCall]) -> list[str]:
    assignments = [assignment for call in calls for assignment in list_call_assignments(call)]

    return sorted({name for name, _ in assignments if name.startswith(GIT_VARIABLE_PREFIX)})


def list_call_assignments(call: CommandCall) -> list[tuple[str, str]]:
    name = os.path.basename(call.argv[0]) if call.argv else ""

    return call.assignments + list_command_assignments(name, call.argv[1:])


def find_push_reasons(git_commands: list[tuple[CommandCall, GitCommand]], environment_names: list[str]) -> list[str]:
    reasons: list[str] = []

    for call, git_command in git_commands:
        flags = list_push_flags(git_command.arguments)
        is_push = is_real_push(git_command, flags)
        risks = find_push_risks(call, git_command, set(flags), environment_names) if is_push else []

        if risks:
            reasons.append(describe_push(call, risks))
    return reasons


def find_push_risks(
    call: CommandCall,
    git_command: GitCommand,
    flags: set[str],
    environment_names: list[str],
) -> list[str]:
    positionals = list_positionals(git_command.arguments, PUSH_OPTIONS_WITH_ARGUMENT)
    names = ", ".join(environment_names)
    risks = [
        *find_push_option_risks(flags, positionals[1:]),
        *([GIT_ENVIRONMENT_PUSH_RISK.format(names=names)] if environment_names else []),
    ]
    texts = [*git_command.arguments, git_command.work_dir or ""]
    is_dynamic = call.dynamic_name or call.unknown_arguments or any(DYNAMIC_MARKER in text for text in texts)

    if is_dynamic:
        return [*risks, DYNAMIC_PUSH_RISK]
    elif git_command.work_dir:
        return [*risks, *find_target_push_risks(git_command, git_command.work_dir, positionals)]
    else:
        return [*risks, UNKNOWN_FOLDER_PUSH_RISK]


def list_push_flags(arguments: list[str]) -> list[str]:
    flags: list[str] = []
    index = 0

    while index < len(arguments) and arguments[index] != OPTION_END:
        argument = arguments[index]
        takes_value = argument in PUSH_OPTIONS_WITH_ARGUMENT

        if argument.startswith("-") and len(argument) > 1:
            flags.extend(sorted(expand_short_flags(argument)))
        index += 2 if takes_value else 1
    return flags


def find_push_option_risks(flags: set[str], refspecs: list[str]) -> list[str]:
    names = {flag.split("=", 1)[0] for flag in flags}
    forces = bool(names & PUSH_FORCE_FLAGS) or any(refspec.startswith(FORCE_REFSPEC_PREFIX) for refspec in refspecs)
    deletes = bool(names & PUSH_DELETE_FLAGS) or any(refspec.startswith(DELETE_REFSPEC_PREFIX) for refspec in refspecs)
    other_options = sorted(names - ROUTINE_PUSH_FLAGS - RISKY_PUSH_FLAGS)
    risks = [
        (forces, FORCE_PUSH_RISK),
        (deletes, DELETE_PUSH_RISK),
        (PUSH_MIRROR_FLAG in names, MIRROR_PUSH_RISK),
        (bool(names & PUSH_ALL_BRANCH_FLAGS), ALL_BRANCHES_PUSH_RISK),
        (bool(names & PUSH_TAG_FLAGS), TAG_PUSH_RISK),
        (bool(other_options), OTHER_OPTION_PUSH_RISK.format(options=", ".join(other_options))),
    ]

    return [risk for applies, risk in risks if applies]


def find_target_push_risks(git_command: GitCommand, work_dir: str, positionals: list[str]) -> list[str]:
    """Git answers 1 for a detached HEAD, which is no branch rather than a failure."""
    branch = read_git_output(git_command, work_dir, CURRENT_BRANCH_ARGUMENTS, NO_CURRENT_BRANCH_EXIT_CODES).strip()

    if branch:
        return find_branch_push_risks(git_command, work_dir, branch, positionals)
    else:
        return [DETACHED_PUSH_RISK]


def find_branch_push_risks(git_command: GitCommand, work_dir: str, branch: str, positionals: list[str]) -> list[str]:
    config = read_git_config(git_command, work_dir)
    remote = find_push_remote(config, branch)
    target = positionals[0] if positionals else remote
    refspecs = positionals[1:]
    other_refspecs = [refspec for refspec in refspecs if not is_branch_refspec(refspec, branch)]
    push_default = read_config_value(config, PUSH_DEFAULT_KEY)
    merge = read_config_value(config, BRANCH_MERGE_KEY.format(branch=branch))
    pushes_other_upstream = (
        push_default == UPSTREAM_PUSH_DEFAULT
        and bool(merge)
        and merge != f"{BRANCH_REF_PREFIX}{branch}"
    )
    configured_refspecs = config.get(REMOTE_PUSH_REFSPEC_KEY.format(remote=target))
    risks = [
        (target != remote, OTHER_REMOTE_PUSH_RISK.format(remote=target, expected=remote)),
        (bool(other_refspecs), OTHER_REF_PUSH_RISK.format(refs=", ".join(other_refspecs))),
        (not refspecs and push_default not in ROUTINE_PUSH_DEFAULTS, PUSH_DEFAULT_RISK.format(value=push_default)),
        (not refspecs and pushes_other_upstream, OTHER_UPSTREAM_PUSH_RISK.format(merge=merge)),
        (bool(configured_refspecs), CONFIGURED_REFSPEC_PUSH_RISK.format(remote=target)),
        (is_config_true(read_config_value(config, REMOTE_MIRROR_KEY.format(remote=target))), MIRROR_PUSH_RISK),
        (is_config_true(read_config_value(config, PUSH_FOLLOW_TAGS_KEY)), FOLLOW_TAGS_PUSH_RISK),
        (is_config_true(read_config_value(config, ASK_BEFORE_PUSH_KEY)), REPOSITORY_ASKS_PUSH_RISK),
        (is_guarded_base_branch(work_dir, branch), BASE_BRANCH_PUSH_RISK),
    ]

    return [risk for applies, risk in risks if applies]


def find_push_remote(config: dict[str, list[str]], branch: str) -> str:
    keys = [
        BRANCH_PUSH_REMOTE_KEY.format(branch=branch),
        REMOTE_PUSH_DEFAULT_KEY,
        BRANCH_REMOTE_KEY.format(branch=branch),
    ]
    values = [read_config_value(config, key) for key in keys]
    remotes = [value for value in values if value]

    return remotes[0] if remotes else DEFAULT_REMOTE


def read_git_config(git_command: GitCommand, work_dir: str) -> dict[str, list[str]]:
    config: dict[str, list[str]] = {}

    for entry in read_git_output(git_command, work_dir, CONFIG_LIST_ARGUMENTS).split(CONFIG_ENTRY_SEPARATOR):
        key, separator, value = entry.partition(CONFIG_VALUE_SEPARATOR)

        if key:
            config.setdefault(key, []).append(value if separator else IMPLICIT_TRUE)
    return config


def read_config_value(config: dict[str, list[str]], key: str) -> str:
    values = config.get(key, [])

    return values[-1] if values else ""


def read_git_output(
    git_command: GitCommand,
    work_dir: str,
    arguments: list[str],
    empty_exit_codes: frozenset[int] = frozenset(),
) -> str:
    return run_git_output([*make_git_base(git_command, work_dir), *arguments], empty_exit_codes)


def describe_push(call: CommandCall, risks: list[str]) -> str:
    unique_risks = RISK_SEPARATOR.join(dict.fromkeys(risks))

    return PUSH_REASON.format(risks=unique_risks, command=show_command(call), origin=show_origin(call))


def find_production_reasons(calls: list[CommandCall]) -> list[str]:
    reasons: list[str] = []

    for call in calls:
        trigger = find_production_trigger(call)

        if trigger:
            reason = PRODUCTION_REASON.format(trigger=trigger, command=show_command(call), origin=show_origin(call))
            reasons.append(reason)
    return reasons


def find_session_start_reasons(calls: list[CommandCall], session_id: str | None) -> list[str]:
    """A Claude session started in Orca learns who started it only from its brief's first line (`session_lineage`)."""
    if session_id:
        reasons = [find_session_start_reason(call, session_id) for call in calls]

        return [reason for reason in reasons if reason]
    else:
        return []


def find_session_start_reason(call: CommandCall, session_id: str) -> str | None:
    name = os.path.basename(call.argv[0]) if call.argv else ""
    subcommand = find_orca_subcommand(call.argv) if name == ORCA_PROGRAM else ()
    is_claude_agent = any(is_claude_agent_id(value) for value in find_option_values(call.argv[1:], ORCA_AGENT_OPTIONS))

    if subcommand in ORCA_BRIEFED_STARTS and is_claude_agent:
        return find_brief_reason(call, session_id)
    elif (subcommand in ORCA_UNCHECKED_STARTS and is_claude_agent) or (
        subcommand == ORCA_TERMINAL_CREATE and is_claude_command(call)
    ):
        return describe_call(UNCHECKED_START_REASON, call)
    else:
        return None


def find_brief_reason(call: CommandCall, session_id: str) -> str | None:
    """A start passes when every --prompt is literal text whose first line names this session as its starter."""
    prompts = find_option_items(call, ORCA_PROMPT_OPTIONS)
    marks = [find_brief_mark(text) for text, _ in prompts]
    mark_lines = {"line": make_starter_line(session_id), "top_line": make_top_level_line(session_id)}

    if not prompts:
        return describe_call(MISSING_BRIEF_REASON, call, **mark_lines)
    elif call.unknown_arguments or any(is_dynamic for _, is_dynamic in prompts):
        return describe_call(UNREADABLE_BRIEF_REASON, call, **mark_lines)
    elif all(mark is not None and mark.starter_id == session_id for mark in marks):
        return None
    else:
        return describe_call(STARTER_LINE_REASON, call, **mark_lines)


def find_option_items(call: CommandCall, options: frozenset[str]) -> list[tuple[str, bool]]:
    """Each value given to the options, with whether it depends on something the line does not show."""
    positions = find_option_positions(call.argv, options)

    return [(value, is_dynamic_argument(call, index)) for index, value in positions]


def find_orca_subcommand(argv: list[str]) -> tuple[str, ...]:
    """The first two words after the program, past the options Orca also takes before them, such as --json."""
    value_positions = {index for index, _ in find_option_positions(argv, ORCA_GLOBAL_VALUE_OPTIONS)}
    words = [argument for index, argument in enumerate(argv) if index > 0 and index not in value_positions]
    commands = [word for word in words if not word.startswith("-")]

    return tuple(commands[:2])


def is_dynamic_argument(call: CommandCall, index: int) -> bool:
    return index in call.dynamic_words


def is_claude_agent_id(agent_id: str) -> bool:
    return agent_id == CLAUDE_AGENT or agent_id.startswith(CLAUDE_AGENT_PREFIX)


def is_claude_command(call: CommandCall) -> bool:
    """A terminal created to run Claude Code, judged by the programs its --command line runs."""
    commands = find_option_values(call.argv[1:], ORCA_COMMAND_OPTIONS)
    inner_calls = [inner for command in commands for inner in expand_command(command, call.cwd)]

    return any(inner.argv and os.path.basename(inner.argv[0]) == CLAUDE_AGENT for inner in inner_calls)


def describe_call(template: str, call: CommandCall, **fields: str) -> str:
    return template.format(**fields, command=show_command(call), origin=show_origin(call))


def read_pull_request_base(directory: str | None) -> str | None:
    """The base branch when the folder's repository records the pull-request workflow, else None.

    It reads the original checkout's copy, so a task branch that drops the file does not turn a refusal into a question.
    Git that cannot tell the original checkout raises GitReadError, and a file that cannot be read raises PolicyError,
    so the check that asked refuses instead of reading the repository as unguarded.
    """
    root = find_repository_root(Path(directory)) if directory else None
    original = read_original_checkout(root) if root else None
    policy = read_checkout_policy(original) if original else None

    if policy is not None and policy.mode == WorkflowMode.PULL_REQUEST:
        return policy.base
    else:
        return None


def find_production_trigger(call: CommandCall) -> str | None:
    name = os.path.basename(call.argv[0]) if call.argv else ""
    arguments = call.argv[1:]
    assignment = find_production_assignment(call.assignments + list_command_assignments(name, arguments))

    if name and is_build_or_install(name, arguments):
        return None
    elif assignment:
        return assignment
    elif not name or name in NON_APPLICATION_COMMANDS:
        return None
    else:
        return find_production_option(arguments) or find_production_target(name, arguments)


def list_command_assignments(name: str, arguments: list[str]) -> list[tuple[str, str]]:
    if name in EXPORT_COMMANDS or name in TASK_RUNNERS:
        assignments = [argument for argument in arguments if "=" in argument and not argument.startswith("-")]
        return [split_assignment(argument) for argument in assignments]
    else:
        return []


def find_production_assignment(assignments: list[tuple[str, str]]) -> str | None:
    matches = [f"{name}={value}" for name, value in assignments if is_production_assignment(name, value)]

    return matches[0] if matches else None


def find_production_option(arguments: list[str]) -> str | None:
    for index, argument in enumerate(arguments):
        option, separator, inline_value = argument.partition("=")
        value = inline_value if separator else (arguments[index + 1] if index + 1 < len(arguments) else "")
        trigger = match_production_option(argument, option, separator, value)

        if trigger:
            return trigger
    return None


def match_production_option(argument: str, option: str, separator: str, value: str) -> str | None:
    if argument in PRODUCTION_FLAGS:
        return argument
    elif option in PRODUCTION_VALUE_OPTIONS or option == SHORT_ENVIRONMENT_OPTION:
        return match_production_value(option, value)
    elif separator and option.startswith(JVM_PROPERTY_PREFIX) and not option.startswith(LONG_OPTION_PREFIX):
        return argument if is_production_assignment(option[len(JVM_PROPERTY_PREFIX):], value) else None
    elif separator and option.startswith(LONG_OPTION_PREFIX):
        return argument if is_production_assignment(option[len(LONG_OPTION_PREFIX):], value) else None
    else:
        return None


def match_production_value(option: str, value: str) -> str | None:
    shown = f"{option} {value}"

    if "=" in value:
        return shown if is_production_assignment(*split_assignment(value)) else None
    elif option == SHORT_ENVIRONMENT_OPTION:
        return shown if value.lower() in PRODUCTION_TOKENS else None
    else:
        return shown if has_production_token(value) else None


def find_production_target(name: str, arguments: list[str]) -> str | None:
    positionals = list_positionals(arguments, frozenset())

    if name in PACKAGE_MANAGERS:
        script = find_package_script(arguments)
        return f"{name} script {script}" if has_production_token(script) else None
    elif name in TASK_RUNNERS:
        targets = [target for target in positionals if "=" not in target and has_production_token(target)]
        return f"{name} {targets[0]}" if targets else None
    elif name in SERVICE_ACTIONS and positionals[:1] and positionals[0] in SERVICE_ACTIONS[name]:
        targets = [target for target in positionals[1:] if has_production_token(target)]
        return f"{name} {positionals[0]} {targets[0]}" if targets else None
    else:
        return find_compose_file_trigger(name, arguments)


def find_compose_file_trigger(name: str, arguments: list[str]) -> str | None:
    compose_arguments = list_compose_arguments(name, arguments)
    files = find_option_values(compose_arguments or [], COMPOSE_FILE_OPTIONS)
    production_files = [file for file in files if has_production_token(file)]

    return f"compose file {production_files[0]}" if production_files else None


def is_build_or_install(name: str, arguments: list[str]) -> bool:
    action = find_action_word(name, arguments)
    positionals = list_positionals(arguments, frozenset())
    is_install = name in PACKAGE_MANAGERS and bool(positionals) and positionals[0] in INSTALL_WORDS

    return name in BUILD_EXECUTABLES or is_install or action.lower().startswith(BUILD_PREFIX)


def find_action_word(name: str, arguments: list[str]) -> str:
    compose_arguments = list_compose_arguments(name, arguments)
    positionals = list_positionals(arguments, frozenset())

    if compose_arguments is not None:
        compose_positionals = list_positionals(compose_arguments, COMPOSE_OPTIONS_WITH_ARGUMENT)
        return compose_positionals[0] if compose_positionals else ""
    elif name in PACKAGE_MANAGERS:
        return find_package_script(arguments)
    else:
        return positionals[0] if positionals else ""


def find_package_script(arguments: list[str]) -> str:
    positionals = list_positionals(arguments, frozenset())

    if positionals[:1] and positionals[0] in PACKAGE_RUN_WORDS:
        return positionals[1] if len(positionals) > 1 else ""
    else:
        return positionals[0] if positionals else ""


def list_compose_arguments(name: str, arguments: list[str]) -> list[str] | None:
    if name == COMPOSE_TOOL:
        return arguments
    elif name in CONTAINER_TOOLS and arguments[:1] == [COMPOSE_SUBCOMMAND]:
        return arguments[1:]
    else:
        return None


def list_positionals(arguments: list[str], options_with_argument: frozenset[str]) -> list[str]:
    positionals: list[str] = []
    index = 0

    while index < len(arguments):
        argument = arguments[index]

        if argument == OPTION_END:
            positionals.extend(arguments[index + 1:])
            break
        elif argument.startswith("-") and len(argument) > 1:
            index += 2 if argument in options_with_argument else 1
        else:
            positionals.append(argument)
            index += 1
    return positionals


def find_option_values(arguments: list[str], options: frozenset[str]) -> list[str]:
    return [value for _, value in find_option_positions(arguments, options)]


def find_option_positions(arguments: list[str], options: frozenset[str]) -> list[tuple[int, str]]:
    """Each value given to the options, with its position in `arguments`."""
    positions: list[tuple[int, str]] = []

    for index, argument in enumerate(arguments):
        option, separator, inline_value = argument.partition("=")

        if option in options and separator:
            positions.append((index, inline_value))
        elif argument in options and index + 1 < len(arguments):
            positions.append((index + 1, arguments[index + 1]))
    return positions


def collect_flags(arguments: list[str]) -> set[str]:
    flags: set[str] = set()

    for argument in arguments:
        if argument == OPTION_END:
            break
        elif argument.startswith("-"):
            flags.update(expand_short_flags(argument))
    return flags


def expand_short_flags(argument: str) -> set[str]:
    is_short_cluster = argument.startswith("-") and not argument.startswith(LONG_OPTION_PREFIX) and len(argument) > 2

    if is_short_cluster:
        return {f"-{letter}" for letter in argument[1:]}
    else:
        return {argument.split("=", 1)[0], argument}


def is_production_assignment(name: str, value: str) -> bool:
    normalized_name = NAME_SEPARATOR_PATTERN.sub("_", name).upper()

    return bool(ENV_NAME_PATTERN.match(normalized_name)) and has_production_token(value)


def has_production_token(value: str) -> bool:
    tokens = {token.lower() for token in TOKEN_SPLIT_PATTERN.split(value) if token}

    return bool(tokens & PRODUCTION_TOKENS)


def split_assignment(text: str) -> tuple[str, str]:
    name, _, value = text.partition("=")

    return name, value


def is_real_push(git_command: GitCommand, flags: list[str]) -> bool:
    return git_command.subcommand == PUSH_SUBCOMMAND and not is_dry_run(flags) and not set(flags) & HELP_FLAGS


def is_dry_run(flags: list[str]) -> bool:
    dry_run_positions = [index for index, flag in enumerate(flags) if flag in DRY_RUN_FLAGS]
    real_run_positions = [index for index, flag in enumerate(flags) if flag == NO_DRY_RUN_FLAG]

    return bool(dry_run_positions) and max(dry_run_positions) > max(real_run_positions, default=-1)


def is_dynamic_path(path: str) -> bool:
    return DYNAMIC_MARKER in path or bool(set(path) & GLOB_CHARACTERS)


def is_branch_refspec(refspec: str, branch: str) -> bool:
    source, separator, destination = refspec.partition(REFSPEC_SEPARATOR)
    names = {HEAD_REF, branch, f"{BRANCH_REF_PREFIX}{branch}"}

    return source in names and (not separator or destination in names - {HEAD_REF})


def is_pull_request_merge(call: CommandCall) -> bool:
    """`gh pr merge`, `gh api` sending PUT to a pull request's merge endpoint, or the GraphQL merge mutation."""
    name = os.path.basename(call.argv[0]) if call.argv else ""
    arguments = call.argv[1:]

    if name == GH_PROGRAM and arguments[:2] == GH_PULL_REQUEST_MERGE:
        return True
    elif name == GH_PROGRAM and arguments[:1] == [GH_API_COMMAND]:
        return is_merge_api_call(arguments[1:])
    else:
        return False


def is_merge_api_call(arguments: list[str]) -> bool:
    attached = [
        argument[len(SHORT_METHOD_OPTION) :]
        for argument in arguments
        if argument.startswith(SHORT_METHOD_OPTION) and len(argument) > len(SHORT_METHOD_OPTION)
    ]
    methods = [*find_option_values(arguments, GH_METHOD_OPTIONS), *attached]
    has_merge_path = any(MERGE_API_PATH.search(argument) for argument in arguments)
    is_graphql_merge = arguments[:1] == [GRAPHQL_PATH] and any(GRAPHQL_MERGE in argument for argument in arguments)

    return is_graphql_merge or (has_merge_path and any(method.upper() == MERGE_METHOD for method in methods))


def is_guarded_merge(call: CommandCall) -> bool:
    """Whether the merge runs in a pull-request repository; one that names a repository with --repo is not known to."""
    names_repository = bool(find_option_values(call.argv[1:], GH_REPOSITORY_OPTIONS))

    return not names_repository and not call.dynamic_name and read_pull_request_base(call.cwd) is not None


def is_guarded_base_branch(work_dir: str, branch: str) -> bool:
    return read_pull_request_base(work_dir) == branch


def is_config_true(value: str) -> bool:
    lowered = value.lower()
    is_nonzero_number = lowered.lstrip("-").isdigit() and int(lowered) != 0

    return lowered in GIT_TRUE_VALUES or is_nonzero_number


def show_command(call: CommandCall) -> str:
    text = " ".join(call.argv)

    if len(text) > MAX_SHOWN_COMMAND_LENGTH:
        return text[:MAX_SHOWN_COMMAND_LENGTH] + "..."
    else:
        return text


def show_origin(call: CommandCall) -> str:
    return f" (via {call.origin})" if call.origin else ""


if __name__ == "__main__":
    sys.exit(main())
