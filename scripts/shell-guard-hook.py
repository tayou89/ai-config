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
  deny  a command that may start a Codex model run other than through
        run-review.py or run-codex.py, which start the brief's
        reservation first, and one that sets or unsets
        CLAUDE_CODE_SESSION_ID, which those read as the running session
        (decision 2026-12-06)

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
terminal send` is out of its reach. A terminal passes when its one
--command is literal text that, read with no variables of this computer
since it may run on another, runs nothing but one call of `claude`, named
without a folder, resuming a conversation by its full session id with only
the options a reopened tab uses and at most one prompt that is not a bare
word (`claude --resume <id>`): Claude Code 2.1.337 reopens it under the same
id and transcript, keeping its first prompt and any mark in it, and stops
when none has the id (code read 2026-12-06). The check does not verify that
such a mark exists, and passing it does not authorize restarting a session;
--continue, a name or no id, a fork, a set id, background mode, Claude
Code's own commands, and any option it does not know are sent on like a
new start. Whoever runs them, it also refuses those
two starts with a Claude agent, or an agent it cannot read, unless every
--surface is terminal, since a chat tab runs Claude Code without its
terminal features (decision 2026-12-01).
"""

from __future__ import annotations

import functools
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from command_calls import add_inner_calls
from command_reading import hands_codex_over, is_codex_run_start, is_variable_change
from commit_arguments import CommitArguments, CommitArgumentsError, parse_commit_arguments
from folder_owner import find_linked_worktree
from hook_failure import (
    DECISION_KEY,
    OUTPUT_KEY,
    PRE_TOOL_USE,
    Check,
    Decision,
    FailurePolicy,
    Finding,
    judge_checks,
    make_decision,
    run_hook,
)
from secret_files import get_credential_reason, read_file_head
from session_lineage import (
    CLI_SESSION_VARIABLE,
    find_brief_mark,
    find_session_record,
    is_archived,
    make_starter_line,
    make_top_level_line,
    read_session_title,
)
from session_writes import (
    INDEX_VARIABLE,
    SessionWritesError,
    add_include_offer,
    find_repository_paths,
    is_include_approved,
    list_unproven_lines,
    name_include_contents,
    read_blob_text,
    read_content_text,
    read_include_contents,
    read_index_blobs,
    store_include_contents,
)
from shell_command import (
    GH_BUILTIN_COMMANDS,
    GH_CONFIG_VARIABLES,
    GH_OPTION_VALUE_SEPARATOR,
    GH_REPOSITORY_OPTIONS,
    GH_SHORT_OPTION_LENGTH,
    GH_STANDARD_INPUT,
    GIT_BUILTIN_COMMANDS,
    GIT_CONFIG_SUBCOMMAND,
    GIT_EXECUTABLES,
    OPTION_PREFIX,
    UNKNOWN_TEXT_START,
    CommandCall,
    GitCommand,
    SecretCodeError,
    expand_shell_command,
    find_script_index,
    is_gh_help_call,
    join_directory,
    list_gh_command_readings,
    list_git_config_changes,
    parse_git_command,
    read_gh_alias,
)
from tool_calls import SHELL_TOOLS
from work_computer import (
    FAILURE_LINE,
    REASON_VARIABLE,
    Computer,
    Settings,
    StartJudgment,
    StartRequest,
    find_target,
    judge_starts,
    read_settings,
)
from workflow_policy import (
    GitReadError,
    WorkflowMode,
    find_repository_root,
    has_git_location_variable,
    list_filter_off_options,
    read_checkout_policy,
    read_original_checkout,
)
from workflow_rerun import RerunJudgment, describe_refusal, judge_rerun_calls

FAILURE_POLICY = FailurePolicy.blocking(
    "shell-guard-hook",
    Decision.DENY,
    "The shell guard could not analyze this command ({error}), so it refuses it rather than let a commit, a push, a merge, or a production run through unchecked. Retry it or split it; if every command is refused, tell the user, since the README's Hooks section (failure handling) says how to repair the guard from a terminal.",
)
GIT_CHECK_FAILURE_REASON = "The shell guard could not finish its {check} check ({{error}}), so it refuses this command rather than let it through unchecked. Retry it; if it keeps failing, tell the user."
SESSION_START_CHECK_FAILURE_REASON = "셸 감시가 세션 시작 검사를 끝내지 못했습니다({error}). 이 명령이 Orca에서 Claude 세션을 시작하지 않거나, --prompt 첫 줄에 이 세션이 시작했다고 적혀 있을 때만 승인해 주세요."
SURFACE_CHECK_FAILURE_REASON = "셸 감시가 Orca 탭 종류 검사를 끝내지 못했습니다({error}). 이 명령이 Orca에서 Claude 세션을 시작하지 않거나, --surface terminal로 시작할 때만 승인해 주세요."
CODEX_START_CHECK_FAILURE_REASON = "The shell guard could not finish its Codex start check ({error}), so it refuses this command rather than let Codex start without its reservation checked. Retry it; if it keeps failing, tell the user."
PRODUCTION_CHECK_FAILURE_REASON = "셸 감시가 운영 모드 검사를 끝내지 못했습니다({error}). 이 명령이 운영 환경이나 배포 전 시험 환경에서 애플리케이션을 띄우지 않을 때만 승인해 주세요."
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
    "{lines}\n명령: {command}{korean_origin}"
)
INCLUDE_OFFER_UNKNOWN = "the dialog cannot keep what this call would commit of {paths}, since its session, repository, or index is not known before it runs"
INCLUDE_LINES_MORE = "  … 그 밖에 {count}줄"
STORED_CONTENT_CHANGED = (
    "Git now makes other contents of {paths} than the guard judged, since their attributes or filter settings changed "
    "meanwhile; run the command again"
)
PUSH_REASON = "이 올리기(push)는 다음 까닭으로 승인이 필요합니다: {risks}.\n명령: {command}{korean_origin}"
PRODUCTION_REASON = (
    "이 명령에서 운영 환경이나 배포 전 시험 환경을 가리키는 값({trigger})을 찾았습니다. 어떤 환경에 접속하고 무엇을 실행하는지 확인한 뒤 승인해 주세요.\n명령: {command}{korean_origin}"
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
EVENT_NAME_KEY = "hookEventName"
CONTEXT_KEY = "additionalContext"
PLACEMENT_LINE = "Start check (work-computer.py): {line}"
PLACEMENT_REFUSAL_REASON = (
    "The start check (work-computer.py) picked another computer for new sessions now: {line}. Start this worktree on "
    "{place} instead. Only when the user asked for this computer, a step needs its apps, folders, or secrets, or the "
    "work will not end today, put WORK_COMPUTER_REASON='<that reason>' before the command and run it again: "
    "{command}{origin}."
)
PLACEMENT_NOWHERE_REASON = (
    "The start check (work-computer.py) finds no computer for a new worktree now: {line}. Report the remote computer "
    "as a failure to fix and start on it once it answers. Only when the user asked for this computer, or a step needs "
    "its apps, folders, or secrets, put WORK_COMPUTER_REASON='<that reason>' before the command and run it again: "
    "{command}{origin}."
)
SURFACE_REASON = "This starts a Claude session in Orca that the guard cannot tell opens as a terminal tab, and a chat tab runs Claude Code without its terminal features such as code mode: add --surface terminal, give every other option as text, and run it again: {command}{origin}."
CODEX_START_REASON = (
    "Start Codex only through run-review.py for a review or run-codex.py for a run the user approved, which check "
    "that the reservation on the brief's first line is this session's unused one before Codex starts "
    "(skills/agent-usage/references/codex-implementation.md): {command}{origin}."
)
CODEX_NESTING_REASON = (
    "This command starts programs nested deeper than the guard reads, so it cannot tell whether one starts Codex "
    "without its reservation checked; run the inner command directly: {command}."
)
SESSION_VARIABLE_REASON = (
    "This command may set, clear, or bind {variable}, which tells the Codex budget tool which session runs it, so a "
    "run could spend another session's reservation; leave it as Claude Code set it, and if the name is only text, "
    "write it another way: {command}{origin}."
)
CODEX_HANDED_REASON = (
    "This command gives Codex's name to a program that may start it ({command}{origin}), past the check of the "
    "reservation on the brief's first line: start Codex only through run-review.py or run-codex.py. If the name is "
    "only text, such as in a message, write it so no line or option value starts with it."
)
UNCHECKED_START_REASON = (
    "Start a Claude session in Orca with orca agent launch or orca worktree create and --prompt, "
    "whose brief's first line the guard can check, so the new session's hooks know which session started it: "
    "{command}{origin}."
)
TERMINAL_START_REASON = (
    "This starts Claude in an Orca terminal, where the guard cannot check a new session's brief: start a new session "
    "with orca agent launch or orca worktree create and --prompt, so its hooks know which session started it. To "
    "reopen a conversation instead, make --command one claude call, written out word by word, that resumes it by its "
    "full session id with no options other than --plugin-dir, --effort, --model, --dangerously-skip-permissions, and "
    "--verbose and at most one notice that is not a single bare word, as in claude --resume <id> '<notice>'; the guard "
    "could not show that this one only reopens a conversation: {command}{origin}."
)
MERGE_TOOL_REASON = (
    "This repository merges pull requests through ~/.claude/scripts/pr-merge.py "
    "(its .agent-workflow.json names the pull-request mode): run that in the task's "
    "worktree instead, which merges one pull request at a time and only when its head "
    "contains the current base branch and its required checks passed: {command}{origin}."
)
MERGE_APPROVAL_REASON = (
    "이 명령은 변경 요청(PR)을 합칠 수 있는데, 이 명령에 맞는 합치기 절차를 확인하지 못했습니다. 합쳐도 되면 승인해 주세요.\n명령: {command}{korean_origin}"
)
ADOPTION_REASON = (
    "이 명령은 다른 세션({sender})이 아직 커밋하지 않은 줄을 이 세션 것으로 넘겨받습니다: {files}. "
    "그 세션은 {state}. 그 세션이 이 파일을 넘긴 것이 맞을 때만 승인해 주세요. "
    "거절하시면 커밋할 때 그 줄을 따로 여쭙니다.\n명령: {command}{korean_origin}"
)
ADOPTION_OPEN_STATE = "아직 닫히지 않았습니다"
ADOPTION_UNKNOWN_STATE = "앱 기록에 없어 닫혔는지 알 수 없습니다"
FORCE_PUSH_RISK = "원격 저장소의 기록을 고쳐 씀(force push)"
DELETE_PUSH_RISK = "원격 저장소의 브랜치나 태그를 지움"
MIRROR_PUSH_RISK = "원격 저장소를 이 컴퓨터의 모든 브랜치·태그와 똑같이 맞춤(mirror)"
ALL_BRANCHES_PUSH_RISK = "모든 브랜치를 올림"
TAG_PUSH_RISK = "태그를 원격 저장소에 올림"
OTHER_OPTION_PUSH_RISK = "평소 올리기에 쓰지 않는 옵션을 씀({options})"
DYNAMIC_PUSH_RISK = "명령 이름이나 폴더, 인자를 실행할 때만 알 수 있음"
GIT_ENVIRONMENT_PUSH_RISK = "올리는 내용을 바꾸는 Git 환경 변수를 정함({names})"
FOLLOW_TAGS_PUSH_RISK = "push.followTags 설정 때문에 태그도 원격 저장소에 올림"
UNKNOWN_FOLDER_PUSH_RISK = "감시가 볼 수 없는 폴더에서 실행함"
DETACHED_PUSH_RISK = "현재 브랜치 없이 실행함"
OTHER_REMOTE_PUSH_RISK = "브랜치의 원격 {expected} 대신 {remote}로 올림"
OTHER_REF_PUSH_RISK = "현재 브랜치 말고 다른 브랜치나 태그를 올림({refs})"
OTHER_UPSTREAM_PUSH_RISK = "현재 브랜치와 이름이 다른 원격 브랜치 {merge}로 올림"
PUSH_DEFAULT_RISK = "감시가 평범한 올리기로 확인하지 않은 설정을 씀(push.default={value})"
CONFIGURED_REFSPEC_PUSH_RISK = "remote.{remote}.push 설정에 정한 브랜치·태그를 올림"
REPOSITORY_ASKS_PUSH_RISK = "올릴 때마다 묻도록 정한 저장소임(shellGuard.askBeforePush)"
BASE_BRANCH_PUSH_RISK = "합치기 요청으로만 바뀌는 기본 브랜치에 바로 올림"
REMOTE_ADDRESS_PUSH_RISK = "-c로 올리는 곳을 바꿈({names})"
CONFIGURED_LINE_PUSH_REASON = (
    "이 줄은 Git 설정을 바꾸면서 올리기도 합니다. 올리기 검사는 줄이 실행되기 전의 설정만 읽어서, 실제 올리기는 바뀐 설정을 따를 수 있습니다. 실행해도 되면 승인해 주세요.\n명령: {command}{korean_origin}"
)
MOVED_CONFIG_SUBCOMMAND_REASON = (
    "This git command runs a subcommand Git does not have while the line moves or adds Git settings, so an alias "
    "the guard cannot read could commit or push: {command}{origin}. Write the Git command out."
)
HIDDEN_SUBCOMMAND_REASON = (
    "This git command's subcommand, or an option before it, is known only when it runs, so it could commit or push "
    "past the checks: {command}{origin}. Write the subcommand and its options out."
)
UNREAD_CODE_REASON = (
    "This command runs shell code the guard cannot read before it runs, so it could commit or push past the checks: "
    "{command}{origin}. Write the commands out, or save the code to a file in one call and run that file in the next."
)
UNREAD_MATH_REASON = (
    "This command reads a value again as math, where a subscript runs the commands in it, and the guard cannot "
    "show the value is a number, so it could commit or push past the checks: {command}{origin}. Cut it back to the "
    "digits it starts with, as in n=${{n%%[!0123456789]*}}, or take the number from $(( )) or from wc reading its "
    "input."
)
LOW_LEVEL_PUSH_REASON = (
    "이 명령은 git push가 아닌 Git 명령으로 커밋을 원격 저장소에 보낼 수 있어서 올리기 검사를 거치지 않습니다. git push로 하면 검사를 거칩니다. 실행해도 되면 승인해 주세요.\n명령: {command}{korean_origin}"
)
REMOTE_ADDRESS_REASON = (
    "이 명령은 원격으로 올리는 곳을 바꿉니다. 그 원격에 나중에 올릴 때는 바뀐 곳이 명령에 드러나지 않습니다. 바꿔도 되면 승인해 주세요.\n명령: {command}{korean_origin}"
)
GITHUB_WRITE_REASON = (
    "이 gh 명령은 미리 허용해 둔 명령이 아닙니다. GitHub의 내용이나 이 컴퓨터를 바꾸거나 다른 프로그램을 실행할 수 있으니, 실행하려면 승인해 주세요.\n명령: {command}{korean_origin}"
)
GH_PROGRAM = "gh"
GH_PULL_REQUEST_MERGE = ["pr", "merge"]
GH_API_COMMAND = "api"
GH_OPEN_COMMANDS = frozenset({"browse", "completion", "search", "status", "version"})
GH_ALLOWED_SUBCOMMANDS = {
    "alias": frozenset({"delete", "list", "set"}),
    "auth": frozenset({"status", "token"}),
    "cache": frozenset({"list"}),
    "config": frozenset({"get", "list"}),
    "extension": frozenset({"browse", "list", "search"}),
    "gist": frozenset({"list", "view"}),
    "issue": frozenset({"list", "status", "view"}),
    "label": frozenset({"list"}),
    "org": frozenset({"list"}),
    "pr": frozenset({"checkout", "checks", "comment", "create", "diff", "edit", "list", "merge", "status", "view"}),
    "project": frozenset({"field-list", "item-list", "list", "view"}),
    "release": frozenset({"download", "list", "view"}),
    "repo": frozenset({"clone", "list", "set-default", "view"}),
    "ruleset": frozenset({"check", "list", "view"}),
    "run": frozenset({"download", "list", "view", "watch"}),
    "secret": frozenset({"list"}),
    "variable": frozenset({"get", "list"}),
    "workflow": frozenset({"list", "view"}),
}
GH_READING_METHODS = frozenset({"GET", "HEAD"})
GH_INPUT_OPTION = "--input"
GH_INPUT_OPTIONS = frozenset({GH_INPUT_OPTION})
GH_SHORT_FIELD_OPTIONS = frozenset({"-f", "-F"})
GH_FIELD_VALUE_OPTIONS = GH_SHORT_FIELD_OPTIONS | frozenset({"--field", "--raw-field"})
GH_FIELD_OPTIONS = GH_FIELD_VALUE_OPTIONS | GH_INPUT_OPTIONS
SHORT_METHOD_OPTION = "-X"
GH_METHOD_OPTIONS = frozenset({SHORT_METHOD_OPTION, "--method"})
GH_API_OPTIONS_WITH_VALUE = GH_FIELD_OPTIONS | GH_METHOD_OPTIONS | frozenset({
    "-H",
    "--header",
    "-q",
    "--jq",
    "-t",
    "--template",
    "-p",
    "--preview",
    "--cache",
    "--hostname",
})
GRAPHQL_MUTATION = "mutation"
MERGE_METHOD = "PUT"
BRANCH_MERGE_METHOD = "POST"
DEFAULT_API_METHOD = "GET"
FIELD_API_METHOD = "POST"
MERGE_API_PATH = re.compile(r"(?:^|/)repos/[^/]+/[^/]+/pulls/\d+/merge/?$")
BRANCH_MERGE_API_PATH = re.compile(r"(?:^|/)repos/[^/]+/[^/]+/merges/?$")
GRAPHQL_PATH = "graphql"
GRAPHQL_BRANCH_CHANGES = (
    "mergePullRequest",
    "mergeBranch",
    "enablePullRequestAutoMerge",
    "updateRef",
    "updateRefs",
    "deleteRef",
    "createCommitOnBranch",
)
GRAPHQL_QUERY_FIELD = "query"
GRAPHQL_FILE_MARK = "@"
GH_CONFIG_FILE_NAMES = frozenset({"config.yml", "hosts.yml"})
GH_CONFIG_FOLDER_NAME = "gh"
RISK_SEPARATOR = "; "
MAX_SHOWN_COMMAND_LENGTH = 160
COMMIT_WRAPPER_NAME = "claude-commit.py"
SESSION_WRITES_NAME = "session_writes.py"
ADOPT_COMMAND = "adopt"
FROM_OPTION = "--from"
LOW_LEVEL_PUSH_SUBCOMMANDS = frozenset({"send-pack", "http-push"})
FOREIGN_PUSH_ACTIONS = {"subtree": "push", "p4": "submit", "svn": "dcommit"}
REMOTE_HELPER_PREFIX = "remote-"
DASHED_GIT_PREFIX = "git-"
GIT_PROGRAM = "git"
REMOTE_SUBCOMMAND = "remote"
REMOTE_ADDRESS_ACTIONS = frozenset({"add", "rename", "set-url"})
REMOTE_ADDRESS_KEY_PATTERN = re.compile(
    r"^(?:remote\..+\.(?:url|pushurl)|url\..+\.(?:insteadof|pushinsteadof))$",
    re.IGNORECASE,
)
PUSH_ROUTE_KEY_PATTERN = re.compile(
    r"^(?:remote\..+|branch\..+\.(?:remote|pushremote|merge)|push\..+|url\..+|include\..+|includeif\..+|alias\..+)$",
    re.IGNORECASE,
)
PUSH_ROUTE_SECTION_PATTERN = re.compile(r"^(?:remote|branch|push|url|include|includeif|alias)(?:\..+)?$", re.IGNORECASE)
CONFIG_ENV_OPTION = "--config-env"
OPTION_VALUE_SEPARATOR = "="
CONFIG_OPTION = "-c"
CONFIG_INCLUDE_KEY_PATTERN = re.compile(r"^include(?:if)?\.", re.IGNORECASE)
GIT_CONFIG_LOCATION_VARIABLES = frozenset({"HOME", "XDG_CONFIG_HOME"})
GIT_CONFIG_VARIABLE_PREFIX = "GIT_CONFIG"
GIT_CONFIG_FILE_SUFFIXES = ("/.gitconfig", "/.git/config", "/git/config")
DYNAMIC_MARKER = "$"
ORCA_PROGRAM = "orca"
ORCA_BRIEFED_STARTS = frozenset({("agent", "launch"), ("worktree", "create")})
ORCA_UNCHECKED_STARTS = frozenset({("orchestration", "worker-start")})
ORCA_TERMINAL_CREATE = ("terminal", "create")
ORCA_AGENT_OPTIONS = frozenset({"--agent"})
ORCA_PROMPT_OPTIONS = frozenset({"--prompt"})
ORCA_SURFACE_OPTIONS = frozenset({"--surface"})
ORCA_ENVIRONMENT_OPTIONS = frozenset({"--environment"})
ORCA_PAIRING_OPTIONS = frozenset({"--pairing-code"})
ORCA_WORKTREE_STARTS = frozenset({("worktree", "create")})
ORCA_COMMAND_OPTIONS = frozenset({"--command"})
ORCA_VALUE_OPTIONS = (
    ORCA_AGENT_OPTIONS
    | ORCA_PROMPT_OPTIONS
    | ORCA_SURFACE_OPTIONS
    | ORCA_COMMAND_OPTIONS
    | frozenset(
        {
            "--base-branch",
            "--branch",
            "--comment",
            "--effort",
            "--environment",
            "--host",
            "--model",
            "--name",
            "--pairing-code",
            "--project",
            "--repo",
            "--spec",
            "--worktree",
        }
    )
)
ORCA_TERMINAL_SURFACE = "terminal"
CLAUDE_AGENT = "claude"
CLAUDE_AGENT_PREFIX = "claude-"
CLAUDE_SHORT_RESUME_OPTION = "-r"
CLAUDE_LONG_RESUME_OPTION = "--resume"
CLAUDE_RESUME_OPTIONS = frozenset({CLAUDE_SHORT_RESUME_OPTION, CLAUDE_LONG_RESUME_OPTION})
CLAUDE_VALUE_OPTIONS = frozenset({"--plugin-dir", "--effort", "--model"})
CLAUDE_SWITCHES = frozenset({"--dangerously-skip-permissions", "--verbose"})
CLAUDE_SESSION_ID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
CLAUDE_COMMAND_WORD_PATTERN = re.compile(r"[A-Za-z0-9_-]+")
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
NO_FILE_MONITOR_OPTIONS = ("-c", "core.fsmonitor=false")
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
class ClaudeReading:
    resume_values: tuple[str, ...]
    prompts: tuple[str, ...]


@dataclass(frozen=True)
class IncludeOffer:
    """The contents a --include-unrecorded dialog shows: `paths` in the repository at `root`, in the command's order,
    as the Git objects they make, and `contents` as the guard read the files a call stages, which the hook stores
    only once it asks; None for an index's objects, which Git keeps already (decision 2026-12-01)."""

    root: str
    paths: list[str]
    blobs: dict[str, str | None]
    contents: dict[str, bytes | None] | None


class IncludeOfferError(Exception):
    """The --include-unrecorded dialog cannot keep or list what the commit would take, so the call is refused."""


@dataclass(frozen=True)
class Judgment:
    """The answer, the contents each --include-unrecorded dialog in it shows, and the Claude starts in Orca the start
    check places. Judging writes no record and measures no computer, so a test or a replay that judges a command leaves
    every session's records as they were; the hook keeps the contents once it asks (decision 2026-12-01), and runs the
    start check once no other check answers."""

    output: dict[str, Any] | None
    offers: list[IncludeOffer]
    placed_starts: list[CommandCall]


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
    judgment = judge(command, cwd, session_id) if command else None

    if judgment is None:
        return None
    elif judgment.output is None:
        return find_placement_answer(judgment.placed_starts)
    elif session_id:
        return store_offers(judgment, session_id)
    else:
        return judgment.output


def store_offers(judgment: Judgment, session_id: str) -> dict[str, Any] | None:
    """Keep what each --include-unrecorded dialog shows once the answer is to ask, as the commit wrapper commits only
    that; when it cannot be kept, refuse, since the wrapper would refuse the approved call anyway."""
    output = judgment.output
    is_asking = output is not None and output[OUTPUT_KEY][DECISION_KEY] == Decision.ASK.value

    try:
        for offer in judgment.offers if is_asking else []:
            add_include_offer(session_id, offer.root, offer.paths, store_offer(offer))
    except SessionWritesError as error:
        return make_decision(Decision.DENY, [make_git_failure_reason("unrecorded lines").format(error=error)])
    else:
        return output


def store_offer(offer: IncludeOffer) -> dict[str, str | None]:
    """The objects of what the dialog shows, stored from the very contents the guard judged rather than read again,
    since a file may change meanwhile (review of the plan, 2026-12-01). Git converts the contents again as it stores
    them, so objects other than the judged ones raise SessionWritesError (review of the code, 2026-12-02)."""
    stored = offer.blobs if offer.contents is None else store_include_contents(offer.root, offer.contents)

    check_stored_as_judged(offer, stored)
    return stored


def check_stored_as_judged(offer: IncludeOffer, stored: dict[str, str | None]) -> None:
    changed = [path for path in offer.paths if stored.get(path) != offer.blobs.get(path)]

    if changed:
        raise SessionWritesError(STORED_CONTENT_CHANGED.format(paths=", ".join(changed)))


def read_tool_command(payload: dict) -> tuple[str, str | None]:
    """The command a shell tool runs; any other tool runs none, such as the patch tool a Codex shell line it applies
    itself becomes (tool_protocol), whose patch text would otherwise read as commands."""
    tool_name = payload.get("tool_name")
    tool_input = payload.get("tool_input") or {}
    command = tool_input.get("command") if tool_name in SHELL_TOOLS else None
    cwd = payload.get("cwd")

    if tool_name == TERMINAL_TOOL and tool_input.get("tab_id"):
        cwd = None
    elif tool_name == TERMINAL_TOOL and tool_input.get("cwd"):
        cwd = join_directory(cwd, tool_input["cwd"])
    return (command if isinstance(command, str) else ""), cwd


def decide(command: str, cwd: str | None, session_id: str | None = None) -> dict[str, Any] | None:
    return judge(command, cwd, session_id).output if command else None


def judge(command: str, cwd: str | None, session_id: str | None) -> Judgment:
    """An error before the checks, such as a command too deep to follow, raises to the failure policy, except a line
    that runs a credential file or a secret-looking variable's value as code, which is refused with its own reason,
    since the guard works as meant there (plan-secret-mask-v2, 2026-12-01)."""
    try:
        calls = expand_command(command, cwd)
    except SecretCodeError as error:
        return Judgment(make_decision(Decision.DENY, [str(error)]), [], [])
    else:
        return _judge_calls(command, calls, session_id)


def _judge_calls(command: str, calls: list[CommandCall], session_id: str | None) -> Judgment:
    """Run each check on its own, so a check that fails gives its own answer and keeps the others' findings."""
    offers: list[IncludeOffer] = []
    git_commands = find_git_commands(calls)
    merge_calls = [call for call in calls if is_pull_request_merge(call)]
    git_environment = find_git_environment_names(calls)
    checks = [
        make_git_check("commit", Decision.DENY, functools.partial(find_commit_reasons, git_commands)),
        make_git_check("hidden subcommand", Decision.DENY, functools.partial(find_hidden_subcommand_reasons, calls)),
        make_git_check("unread code", Decision.DENY, functools.partial(find_unread_code_reasons, calls)),
        make_git_check(
            "moved settings",
            Decision.DENY,
            functools.partial(find_moved_config_reasons, calls, git_commands),
        ),
        make_git_check("commit file list", Decision.DENY, functools.partial(find_dynamic_file_reasons, calls)),
        make_git_check("credential", Decision.DENY, functools.partial(find_credential_reasons, calls, git_commands)),
        Check(functools.partial(find_merge_findings, merge_calls), Decision.DENY, make_git_failure_reason("merge")),
        make_git_check("push", Decision.ASK, functools.partial(find_push_reasons, git_commands, git_environment)),
        make_git_check("push route", Decision.ASK, functools.partial(find_push_route_reasons, calls, git_commands)),
        make_git_check("GitHub write", Decision.ASK, functools.partial(find_github_write_reasons, command, calls)),
        make_git_check(
            "unrecorded lines",
            Decision.ASK,
            functools.partial(find_unrecorded_include_reasons, calls, session_id, offers),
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
        Check(
            functools.partial(make_findings, Decision.DENY, functools.partial(find_surface_reasons, calls)),
            Decision.ASK,
            SURFACE_CHECK_FAILURE_REASON,
        ),
        Check(
            functools.partial(
                make_findings,
                Decision.DENY,
                functools.partial(find_codex_start_reasons, command, calls),
            ),
            Decision.DENY,
            CODEX_START_CHECK_FAILURE_REASON,
        ),
    ]

    return Judgment(judge_checks(checks), offers, [call for call in calls if is_placed_start(call)])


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


def expand_command(command: str, cwd: str | None, environment: Mapping[str, str] | None = None) -> list[CommandCall]:
    config_directory = Path(os.path.expanduser(os.environ.get(CONFIG_DIRECTORY_VARIABLE) or DEFAULT_CONFIG_DIRECTORY))

    return expand_shell_command(command, cwd, config_directory, environment)


def find_git_commands(calls: list[CommandCall]) -> list[tuple[CommandCall, GitCommand]]:
    found: list[tuple[CommandCall, GitCommand]] = []

    for call in calls:
        git_command = (
            parse_git_command(call.argv, call.cwd) or parse_dashed_git_command(call) or parse_dynamic_git_command(call)
        )

        if git_command:
            found.append((call, git_command))
    return found


def parse_dashed_git_command(call: CommandCall) -> GitCommand | None:
    """`git-commit` and the other programs in Git's own folder run their subcommand directly."""
    name = os.path.basename(call.argv[0]) if call.argv else ""
    subcommand = name[len(DASHED_GIT_PREFIX) :]

    if name.startswith(DASHED_GIT_PREFIX) and subcommand:
        return parse_git_command([GIT_PROGRAM, subcommand, *call.argv[1:]], call.cwd)
    else:
        return None


def parse_dynamic_git_command(call: CommandCall) -> GitCommand | None:
    git_command = parse_git_command(["git", *call.argv[1:]], call.cwd) if call.dynamic_name else None

    if git_command and git_command.subcommand in RISKY_GIT_SUBCOMMANDS:
        return git_command
    else:
        return None


def find_commit_reasons(git_commands: list[tuple[CommandCall, GitCommand]]) -> list[str]:
    has_commit = any(git_command.subcommand == COMMIT_SUBCOMMAND for _, git_command in git_commands)

    return [COMMIT_REASON] if has_commit else []


def find_unread_code_reasons(calls: list[CommandCall]) -> list[str]:
    """Refuse shell code the hook cannot read before it runs, as from a variable, a pipe whose text it cannot work out,
    or a file the line changes in ways it cannot follow, since that code could commit or push past every check. A
    value read again as math gets a reason that shows how to keep only its digits (plan-parser-math-values,
    2026-12-05)."""
    return [
        describe_call(UNREAD_MATH_REASON if call.rereads_unknown_value else UNREAD_CODE_REASON, call)
        for call in calls
        if call.runs_unread_code
    ]


def find_hidden_subcommand_reasons(calls: list[CommandCall]) -> list[str]:
    return [describe_call(HIDDEN_SUBCOMMAND_REASON, call) for call in calls if has_hidden_git_subcommand(call)]


def has_hidden_git_subcommand(call: CommandCall) -> bool:
    """A subcommand known only when the line runs: a word the line does not set, words `xargs` or a wrapper adds
    after a git with no subcommand, or the first word after a program that is itself hidden. That last one counts only
    in the line itself and only when the program's own name is hidden too: a script on disk runs its own arguments,
    which the hook does not read, and launchers such as Orca's and Paseo's run `"$APP" "$@"` on every call."""
    name = os.path.basename(call.argv[0]) if call.argv else ""
    git_command = parse_git_command(call.argv, call.cwd)
    hides_program = call.dynamic_name and not call.is_from_script_file and not has_written_name(call.argv[0])
    hidden_program = parse_git_command([GIT_PROGRAM, *call.argv[1:]], call.cwd) if hides_program else None
    is_hidden = git_command is not None and call.is_dynamic_word(git_command.subcommand_index)
    is_appended = name in GIT_EXECUTABLES and git_command is None and call.unknown_arguments
    hides_both = hidden_program is not None and call.is_dynamic_word(hidden_program.subcommand_index)

    return is_hidden or is_appended or hides_both


def has_written_name(program: str) -> bool:
    """Whether a program's own name, after its last `/`, is written out, as in `"$VENV/bin/pip"`."""
    _, separator, name = program.rpartition("/")

    return bool(separator) and UNKNOWN_TEXT_START not in name


def find_push_route_reasons(calls: list[CommandCall], git_commands: list[tuple[CommandCall, GitCommand]]) -> list[str]:
    """Ask before a low-level or foreign push, a change to where a remote's pushes go, and any settings change in a
    line that also pushes, since the push check knows remotes by name and reads the settings before the line runs; it
    reads them with the push's own `-c` options, so those count only in the push check."""
    low_level = [call for call, git_command in git_commands if is_low_level_push(git_command)]
    rerouting = [call for call, git_command in git_commands if is_push_route_change(git_command)]
    pushes = [call for call, git_command in git_commands if is_listed_push(git_command)]
    has_push = bool(low_level) or bool(pushes)
    configuring = [call for call in list_configuring_calls(calls, git_commands) if call not in [*rerouting, *pushes]]

    return [
        *(describe_call(LOW_LEVEL_PUSH_REASON, call) for call in low_level),
        *(describe_call(REMOTE_ADDRESS_REASON, call) for call in rerouting),
        *(describe_call(CONFIGURED_LINE_PUSH_REASON, call) for call in (configuring if has_push else [])),
    ]


def is_low_level_push(git_command: GitCommand) -> bool:
    """A push that skips `git push`: the plumbing commands, a remote helper run by hand, and the bridges that send
    commits to another system."""
    subcommand = git_command.subcommand
    foreign_action = FOREIGN_PUSH_ACTIONS.get(subcommand)
    is_foreign_push = foreign_action is not None and foreign_action in git_command.arguments

    return subcommand in LOW_LEVEL_PUSH_SUBCOMMANDS or subcommand.startswith(REMOTE_HELPER_PREFIX) or is_foreign_push


def is_listed_push(git_command: GitCommand) -> bool:
    return is_real_push(git_command, list_push_flags(git_command.arguments))


def list_configuring_calls(
    calls: list[CommandCall],
    git_commands: list[tuple[CommandCall, GitCommand]],
) -> list[CommandCall]:
    """Calls that change Git settings: a `git config` write, a setting given with `-c` or `--config-env`, or a
    shell write to a Git settings file. Settings given through variables count in the push check itself."""
    writing = [call for call, git_command in git_commands if changes_git_settings(git_command)]
    editing = [call for call in calls if any(is_git_config_file(path) for path in call.list_written_files())]

    return [*writing, *(call for call in editing if not any(call is other for other in writing))]


def changes_git_settings(git_command: GitCommand) -> bool:
    is_config_write = git_command.subcommand == GIT_CONFIG_SUBCOMMAND and bool(
        list_git_config_changes(git_command.arguments),
    )
    gives_settings = CONFIG_OPTION in git_command.global_options or gives_config_environment(git_command)

    return is_config_write or gives_settings


def is_git_config_file(path: str) -> bool:
    return f"/{path}".endswith(GIT_CONFIG_FILE_SUFFIXES)


def find_moved_config_reasons(
    calls: list[CommandCall],
    git_commands: list[tuple[CommandCall, GitCommand]],
) -> list[str]:
    """Refuse a subcommand Git does not have, which runs an alias, when the line moves Git's settings or writes them by
    hand, since the alias the expansion read may not be the one that runs; a plain `git config alias.x` write is
    followed by the expansion itself."""
    moves_settings = moves_git_settings(calls) or any(is_git_config_file(path) for path in list_line_writes(calls))
    unknown = [
        call
        for call, git_command in git_commands
        if git_command.subcommand not in GIT_BUILTIN_COMMANDS and (moves_settings or includes_settings(git_command))
    ]

    return [describe_call(MOVED_CONFIG_SUBCOMMAND_REASON, call) for call in unknown]


def moves_git_settings(calls: list[CommandCall]) -> bool:
    names = {name for call in calls for name, _ in list_call_assignments(call)}

    return any(name in GIT_CONFIG_LOCATION_VARIABLES or name.startswith(GIT_CONFIG_VARIABLE_PREFIX) for name in names)


def includes_settings(git_command: GitCommand) -> bool:
    included = any(CONFIG_INCLUDE_KEY_PATTERN.match(key) for key in git_command.config_values)

    return included or gives_config_environment(git_command)


def gives_config_environment(git_command: GitCommand) -> bool:
    attached = f"{CONFIG_ENV_OPTION}{OPTION_VALUE_SEPARATOR}"

    return any(option == CONFIG_ENV_OPTION or option.startswith(attached) for option in git_command.global_options)


def list_line_writes(calls: list[CommandCall]) -> list[str]:
    return [path for call in calls for path in call.list_written_files()]


def is_push_route_change(git_command: GitCommand) -> bool:
    """`git remote add` and `rename` count too, since renaming a remote away and adding one under its name sends
    later pushes elsewhere. A `git config` call counts when it writes a remote, a branch's remote or upstream, a push,
    a URL rewrite, an include, or an alias setting, or opens an editor that may change any of them."""
    if git_command.subcommand == REMOTE_SUBCOMMAND:
        return bool(set(list_positionals(git_command.arguments, frozenset())[:1]) & REMOTE_ADDRESS_ACTIONS)
    elif git_command.subcommand == GIT_CONFIG_SUBCOMMAND:
        changes = list_git_config_changes(git_command.arguments)

        return any(change.name is None or is_push_route_setting(change.name) for change in changes)
    else:
        return False


def is_push_route_setting(name: str) -> bool:
    """A key, or a section a `--remove-section` or `--rename-section` call takes away whole, such as `remote` or
    `branch.task`."""
    return bool(PUSH_ROUTE_KEY_PATTERN.match(name) or PUSH_ROUTE_SECTION_PATTERN.match(name))


def find_github_write_reasons(command: str, calls: list[CommandCall]) -> list[str]:
    """The merge check already refuses or asks before a merge, so a merge is not asked about twice; a re-run the
    workflow judge allows passes, since the user decided a re-run that cannot deploy needs no question (2026-12-01)."""
    moves_settings = moves_gh_settings(calls)
    reruns = {id(item.call): item.judgment for item in judge_rerun_calls(command, calls, os.environ)}
    writing = [
        call
        for call in calls
        if is_github_write(call, moves_settings)
        and not is_pull_request_merge(call)
        and not is_allowed_rerun(reruns.get(id(call)), moves_settings)
    ]

    return [describe_github_write(call, reruns.get(id(call))) for call in writing]


def is_allowed_rerun(judgment: RerunJudgment | None, moves_settings: bool) -> bool:
    return judgment is not None and judgment.allowed and not moves_settings


def describe_github_write(call: CommandCall, judgment: RerunJudgment | None) -> str:
    reason = describe_call(GITHUB_WRITE_REASON, call)

    if judgment is None or judgment.allowed:
        return reason
    else:
        return f"{reason}\n{describe_refusal(judgment)}"


def moves_gh_settings(calls: list[CommandCall]) -> bool:
    """Whether the line points gh at other settings or writes its settings file, so the aliases the expansion read
    may not be the ones that run."""
    names = {name for call in calls for name, _ in list_call_assignments(call)}
    writes_settings = any(is_gh_settings_file(path) for path in list_line_writes(calls))

    return bool(names & set(GH_CONFIG_VARIABLES)) or writes_settings


def is_gh_settings_file(path: str) -> bool:
    folder, name = os.path.split(path)

    return name in GH_CONFIG_FILE_NAMES and os.path.basename(folder) == GH_CONFIG_FOLDER_NAME


def is_github_write(call: CommandCall, moves_settings: bool) -> bool:
    """A gh call that changes a repository on GitHub directly, or may: see `reads_github_write`. Each way gh may
    read its command words counts."""
    is_gh = bool(call.argv) and os.path.basename(call.argv[0]) == GH_PROGRAM
    readings = list_gh_command_readings(call.argv) if is_gh and not is_gh_help_call(call) else []

    return any(reads_github_write(call, reading, moves_settings) for reading in readings)


def reads_github_write(call: CommandCall, reading: list[int], moves_settings: bool) -> bool:
    """A writing API request, one of gh's own commands outside the list known to only read or to write what the
    pull-request flow writes, a command word known only when it runs, or a word that is neither gh's own command nor
    an alias gh is known to have, such as an extension. The merge check judges `gh pr merge` itself."""
    words = [call.argv[index] for index in reading]
    is_api = words[:1] == [GH_API_COMMAND]
    hides_command = any(call.is_dynamic_word(index) for index in (reading[:1] if is_api else reading))
    is_own_command = not words or words[0] in GH_BUILTIN_COMMANDS
    is_unknown = not is_own_command and (moves_settings or read_gh_alias(words[0]) is None)

    if is_api:
        return hides_command or is_writing_api_call(call, call.argv[reading[0] + 1 :])
    else:
        return hides_command or (is_own_command and not is_allowed_gh_command(words)) or is_unknown


def is_allowed_gh_command(words: list[str]) -> bool:
    """gh alone or a listed command group alone prints help; anything else must be on the list."""
    if not words or words[0] in GH_OPEN_COMMANDS:
        return True
    elif len(words) == 1:
        return words[0] in GH_ALLOWED_SUBCOMMANDS
    else:
        return words[1] in GH_ALLOWED_SUBCOMMANDS.get(words[0], frozenset())


def is_writing_api_call(call: CommandCall, arguments: list[str]) -> bool:
    """gh api sends GET unless a method or a field says otherwise, whatever endpoint a hidden word names; a GraphQL
    request writes when its query is a mutation or cannot be read, since its other fields only fill variables."""
    positionals = list_positionals(arguments, GH_API_OPTIONS_WITH_VALUE)

    if positionals[:1] == [GRAPHQL_PATH]:
        return hides_graphql_query(call, arguments) or any(
            GRAPHQL_MUTATION in text.lower() for text in list_graphql_texts(call, arguments)
        )
    else:
        return read_api_method(arguments) not in GH_READING_METHODS


def read_api_method(arguments: list[str]) -> str:
    methods = [method.upper() for method, _ in find_api_methods(arguments)]
    has_fields = any(is_api_field_option(argument) for argument in arguments)

    if methods:
        return methods[-1]
    elif has_fields:
        return FIELD_API_METHOD
    else:
        return DEFAULT_API_METHOD


def hides_graphql_query(call: CommandCall, arguments: list[str]) -> bool:
    """Whether a GraphQL query is read from a file or from standard input the line does not show, or is a word known
    only when it runs; other fields only fill its variables."""
    inputs = find_option_values(arguments, GH_INPUT_OPTIONS)
    reads_input = any(value != GH_STANDARD_INPUT or not call.stdin_texts or call.hides_stdin for value in inputs)

    return reads_input or any(hides_query_field(call, field) for field in list_api_fields(arguments))


def list_graphql_texts(call: CommandCall, arguments: list[str]) -> list[str]:
    """The query a GraphQL request sends: its query fields and the standard input --input reads; the other fields
    only fill its variables, so a search for the word updateRef is not a branch change."""
    fields = [field.partition(GH_OPTION_VALUE_SEPARATOR) for field in list_api_fields(arguments)]
    queries = [value for name, _, value in fields if name == GRAPHQL_QUERY_FIELD]
    reads_stdin = GH_STANDARD_INPUT in find_option_values(arguments, GH_INPUT_OPTIONS)

    return [*queries, *(call.stdin_texts if reads_stdin else [])]


def list_api_fields(arguments: list[str]) -> list[str]:
    attached = [field for field in map(find_attached_field, arguments) if field is not None]

    return [*find_option_values(arguments, GH_FIELD_VALUE_OPTIONS), *attached]


def find_attached_field(argument: str) -> str | None:
    """The field a short option carries in the same word, as `-fquery=...` does."""
    is_attached = argument[:GH_SHORT_OPTION_LENGTH] in GH_SHORT_FIELD_OPTIONS and len(argument) > GH_SHORT_OPTION_LENGTH

    return argument[GH_SHORT_OPTION_LENGTH:] if is_attached else None


def hides_query_field(call: CommandCall, field: str) -> bool:
    name, _, value = field.partition(GH_OPTION_VALUE_SEPARATOR)
    is_dynamic = call.is_dynamic_text(field) or any(call.is_dynamic_text(word) and field in word for word in call.argv)
    may_be_query = name == GRAPHQL_QUERY_FIELD or UNKNOWN_TEXT_START in name

    return may_be_query and (is_dynamic or value.startswith(GRAPHQL_FILE_MARK))


def is_api_field_option(argument: str) -> bool:
    name = argument.split(GH_OPTION_VALUE_SEPARATOR, 1)[0]

    return name in GH_FIELD_OPTIONS or find_attached_field(argument) is not None


def find_api_methods(arguments: list[str]) -> list[tuple[str, int]]:
    """Each method gh api is given, in the order gh reads them, with the position of the word holding it; gh uses
    the last, so an attached `-XGET` before `-X PUT` still sends PUT."""
    methods: list[tuple[str, int]] = []

    for index, argument in enumerate(arguments):
        option, separator, inline_value = argument.partition(GH_OPTION_VALUE_SEPARATOR)

        if argument in GH_METHOD_OPTIONS and index + 1 < len(arguments):
            methods.append((arguments[index + 1], index + 1))
        elif separator and option in GH_METHOD_OPTIONS:
            methods.append((inline_value, index))
        elif argument.startswith(SHORT_METHOD_OPTION) and len(argument) > len(SHORT_METHOD_OPTION):
            methods.append((argument[len(SHORT_METHOD_OPTION) :], index))
    return methods


def find_dynamic_file_reasons(calls: list[CommandCall]) -> list[str]:
    dynamic_calls = [call for call in calls if has_dynamic_wrapper_files(call)]

    return [DYNAMIC_FILES_REASON.format(command=show_command(call), origin=show_origin(call)) for call in dynamic_calls]


def has_dynamic_wrapper_files(call: CommandCall) -> bool:
    is_wrapper = find_commit_wrapper_index(call.argv) >= 0
    paths = find_commit_wrapper_files(call.argv)

    return is_wrapper and (call.unknown_arguments or any(is_dynamic_path(call, path) for path in paths))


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
    literal_pathspecs = [pathspec for pathspec in add_arguments.pathspecs if not call.is_dynamic_text(pathspec)]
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
    location named by an option or inherited from the environment counts as a repository, as Git reads it so. The
    guard only judges, so Git lists them with the file monitor and every filter program off, the line's own settings
    included (review of the code, 2026-12-02)."""
    work_dir = git_command.work_dir or ""
    base = make_git_base(git_command, work_dir)
    ignored = ["--ignored=matching"] if add_arguments.includes_ignored else []
    status = ["status", "--porcelain=v1", "-z", "--untracked-files=all", *ignored, OPTION_END, *pathspecs]
    names_location = has_git_location_option(git_command) or has_git_location_variable()
    is_repository = find_repository_root(Path(work_dir)) is not None or names_location
    root = run_git_output([*base, "rev-parse", "--show-toplevel"]).strip() if is_repository else ""
    programs_off = [*NO_FILE_MONITOR_OPTIONS, *list_filter_off_options(base)] if root else []
    output = run_git_output([*base, *programs_off, *status]) if root else ""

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


def find_unrecorded_include_reasons(
    calls: list[CommandCall],
    session_id: str | None,
    offers: list[IncludeOffer],
) -> list[str]:
    reasons: list[str] = []

    for call in calls:
        arguments = read_commit_wrapper_arguments(call.argv)
        included = arguments.included_paths if arguments is not None and not is_task_worktree_call(call) else ()

        if arguments is not None and included:
            reasons.extend(find_include_reasons(call, arguments, session_id, offers))
    return reasons


def find_include_reasons(
    call: CommandCall,
    arguments: CommitArguments,
    session_id: str | None,
    offers: list[IncludeOffer],
) -> list[str]:
    """Ask before committing lines the write record cannot show as this session's, unless the user approved these
    very contents already, adding the contents the dialog shows to `offers`; a dialog that cannot list them raises,
    so the call is refused."""
    if session_id is not None:
        offer = offer_include(call, arguments)
        is_approved = is_include_approved(session_id, offer.root, offer.blobs)

        offers.extend([] if is_approved else [offer])
        return [] if is_approved else [make_include_reason(call, arguments.included_paths, offer, session_id)]
    else:
        raise make_include_offer_error(arguments.included_paths)


def offer_include(call: CommandCall, arguments: CommitArguments) -> IncludeOffer:
    """The files' contents as the dialog will show them, which the commit wrapper then commits exactly.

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
        return make_offer(*scope, arguments.no_stage, index_file)
    else:
        raise make_include_offer_error(included)


def make_include_offer_error(paths: Sequence[str]) -> IncludeOfferError:
    return IncludeOfferError(INCLUDE_OFFER_UNKNOWN.format(paths=", ".join(paths)))


def list_index_values(call: CommandCall) -> list[str]:
    """The GIT_INDEX_FILE values a call sets for its git commands; none means the repository's own index."""
    return [value for name, value in list_call_assignments(call) if name == INDEX_VARIABLE]


def make_offer(root: str, paths: list[str], from_index: bool, index_file: str | None) -> IncludeOffer:
    """The dialog's contents: the objects of the index the call commits, which Git keeps already, or the files read
    now and named without storing them, so judging writes nothing; a file or an index that cannot be read raises
    SessionWritesError."""
    if from_index:
        return IncludeOffer(root, paths, read_index_blobs(root, paths, index_file), None)
    else:
        contents = read_include_contents(root, paths)

        return IncludeOffer(root, paths, name_include_contents(root, contents), contents)


def make_include_reason(call: CommandCall, paths: Sequence[str], offer: IncludeOffer, session_id: str) -> str:
    listing = "\n".join(describe_unproven_lines(offer, index, path, session_id) for index, path in enumerate(paths))

    return INCLUDE_UNRECORDED_REASON.format(lines=listing, command=show_command(call), korean_origin=show_korean_origin(call))


def describe_unproven_lines(offer: IncludeOffer, index: int, path: str, session_id: str) -> str:
    """The lines --include-unrecorded adds for one file as the dialog shows them; a record that cannot be read
    raises, since a dialog that cannot list them would ask about lines the user cannot see."""
    repository_path = offer.paths[index]
    lines = list_unproven_lines(session_id, offer.root, repository_path, read_offer_text(offer, repository_path))
    shown = [f"  {shorten_line(line)}" for line in lines[:MAX_SHOWN_INCLUDE_LINES]]
    hidden = len(lines) - MAX_SHOWN_INCLUDE_LINES
    more = [INCLUDE_LINES_MORE.format(count=hidden)] if hidden > 0 else []

    return "\n".join([f"{path}:", *shown, *more])


def read_offer_text(offer: IncludeOffer, path: str) -> str:
    if offer.contents is not None:
        return read_content_text(offer.contents[path])
    else:
        return read_blob_text(offer.root, offer.blobs[path]) or ""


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
        korean_origin=show_korean_origin(call),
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
    overrides = sorted(key for key in git_command.config_values if REMOTE_ADDRESS_KEY_PATTERN.match(key))
    risks = [
        *find_push_option_risks(flags, positionals[1:]),
        *([GIT_ENVIRONMENT_PUSH_RISK.format(names=names)] if environment_names else []),
        *([REMOTE_ADDRESS_PUSH_RISK.format(names=", ".join(overrides))] if overrides else []),
    ]
    is_dynamic = call.dynamic_name or call.unknown_arguments or bool(call.dynamic_words)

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

    return PUSH_REASON.format(risks=unique_risks, command=show_command(call), korean_origin=show_korean_origin(call))


def find_production_reasons(calls: list[CommandCall]) -> list[str]:
    reasons: list[str] = []

    for call in calls:
        trigger = find_production_trigger(call)

        if trigger:
            reason = PRODUCTION_REASON.format(
                trigger=trigger,
                command=show_command(call),
                korean_origin=show_korean_origin(call),
            )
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
    subcommands = find_orca_subcommands(call)
    is_claude_agent = names_claude_agent(call)

    if is_any_orca_command(subcommands, ORCA_BRIEFED_STARTS) and is_claude_agent:
        return find_brief_reason(call, session_id)
    elif is_any_orca_command(subcommands, ORCA_UNCHECKED_STARTS) and is_claude_agent:
        return describe_call(UNCHECKED_START_REASON, call)
    elif is_any_orca_command(subcommands, frozenset({ORCA_TERMINAL_CREATE})) and starts_claude_conversation(call):
        return describe_call(TERMINAL_START_REASON, call)
    else:
        return None


def names_claude_agent(call: CommandCall) -> bool:
    return any(is_claude_agent_id(value) for value in find_option_values(call.argv[1:], ORCA_AGENT_OPTIONS))


def find_placement_answer(starts: list[CommandCall]) -> dict[str, Any] | None:
    """The Claude starts in Orca of a line no other check refuses or asks about get the start check's load line, or a
    refusal for a worktree on a computer the check did not pick (plan-work-computer-tool v2, 2026-12-07). Its failures
    give a line and never refuse or ask, since the user dropped asking before starts (2026-11-29)."""
    try:
        return judge_placements(read_settings(), starts) if starts else None
    except Exception as error:
        failure = FAILURE_LINE.format(error=f"{type(error).__name__}: {error}")

        return make_context_answer([PLACEMENT_LINE.format(line=failure)])


def is_placed_start(call: CommandCall) -> bool:
    return is_any_orca_command(find_orca_subcommands(call), ORCA_BRIEFED_STARTS) and names_claude_agent(call)


def judge_placements(settings: Settings, starts: list[CommandCall]) -> dict[str, Any] | None:
    requests = [make_start_request(settings, call) for call in starts]
    judgments = judge_starts(settings, requests)
    refusals = [
        describe_placement_refusal(settings, judgment, call)
        for call, judgment in zip(starts, judgments)
        if judgment.refuses
    ]
    lines = list(dict.fromkeys(PLACEMENT_LINE.format(line=judgment.line) for judgment in judgments))

    if refusals:
        return make_decision(Decision.DENY, refusals)
    else:
        return make_context_answer(lines)


def make_start_request(settings: Settings, call: CommandCall) -> StartRequest:
    target = find_target(settings, read_start_environment(call))

    return StartRequest(target, read_placement_reason(call), is_worktree_start(call))


def make_context_answer(lines: list[str]) -> dict[str, Any] | None:
    if lines:
        return {OUTPUT_KEY: {EVENT_NAME_KEY: PRE_TOOL_USE, CONTEXT_KEY: "\n".join(lines)}}
    else:
        return None


def read_start_environment(call: CommandCall) -> str | None:
    """The `--environment` value an Orca start names; a value known only at run time, several values, or a pairing code
    is one the check cannot place, which it marks with an empty name."""
    values = find_option_items(call, ORCA_ENVIRONMENT_OPTIONS)
    is_unplaceable = (
        len(values) > 1
        or any(is_dynamic for _, is_dynamic in values)
        or count_option_mentions(call.argv, ORCA_PAIRING_OPTIONS) > 0
        or len(values) != count_option_mentions(call.argv, ORCA_ENVIRONMENT_OPTIONS)
    )

    if is_unplaceable:
        return ""
    elif values:
        return values[0][0]
    else:
        return None


def read_placement_reason(call: CommandCall) -> str:
    reasons = [value for name, value in call.assignments if name == REASON_VARIABLE and value.strip()]

    return reasons[-1] if reasons else ""


def is_worktree_start(call: CommandCall) -> bool:
    """A word known only at run time may be `worktree create`, as it may be a start (is_placed_start)."""
    return is_any_orca_command(find_orca_subcommands(call), ORCA_WORKTREE_STARTS)


def describe_placement_refusal(settings: Settings, judgment: StartJudgment, call: CommandCall) -> str:
    if judgment.picked is None:
        return describe_call(PLACEMENT_NOWHERE_REASON, call, line=judgment.line)
    else:
        place = describe_placement_route(settings, judgment.picked)

        return describe_call(PLACEMENT_REFUSAL_REASON, call, line=judgment.line, place=place)


def describe_placement_route(settings: Settings, picked: Computer) -> str:
    if picked == Computer.REMOTE and settings.remote is not None:
        return f"{settings.remote.label} (--environment {settings.remote.orca_environment})"
    else:
        return f"{settings.this_label} (no --environment)"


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


def find_codex_start_reasons(command: str, calls: list[CommandCall]) -> list[str]:
    """Codex starts only through the two scripts that start its reservation first, and no command names another
    session for them to read (decision 2026-12-06, after runs started on a refused and on another session's
    reservation). The calls a package runner or ssh starts count too, a program given Codex's name counts as one that
    may start it, and a line read only part of the way refuses."""
    expanded = add_inner_calls(calls)
    starts = [describe_call(CODEX_START_REASON, call) for call in expanded.calls if is_codex_run_start(call)]
    handed = [describe_call(CODEX_HANDED_REASON, call) for call in expanded.calls if hands_codex_over(call)]
    nesting = [] if expanded.is_complete else [CODEX_NESTING_REASON.format(command=command)]
    variables = [
        describe_call(SESSION_VARIABLE_REASON, call, variable=CLI_SESSION_VARIABLE)
        for call in expanded.calls
        if is_variable_change(call, CLI_SESSION_VARIABLE)
    ]

    return list(dict.fromkeys([*starts, *handed, *nesting, *variables]))


def find_surface_reasons(calls: list[CommandCall]) -> list[str]:
    """Every Claude start in Orca opens as a terminal, whoever runs it (decision 2026-12-01)."""
    reasons = [find_surface_reason(call) for call in calls]

    return [reason for reason in reasons if reason]


def find_surface_reason(call: CommandCall) -> str | None:
    """A start passes only when every --surface is terminal; an agent the guard cannot read counts as Claude."""
    is_start = is_any_orca_command(find_orca_subcommands(call), ORCA_BRIEFED_STARTS)

    if is_start and may_start_claude(call) and not is_terminal_surface(call):
        return describe_call(SURFACE_REASON, call)
    else:
        return None


def may_start_claude(call: CommandCall) -> bool:
    agents = find_option_items(call, ORCA_AGENT_OPTIONS)

    return has_loose_dynamic_words(call) or any(is_dynamic or is_claude_agent_id(value) for value, is_dynamic in agents)


def is_terminal_surface(call: CommandCall) -> bool:
    """Every --surface has the value terminal, and no word the line leaves to run time can add another."""
    surfaces = find_option_items(call, ORCA_SURFACE_OPTIONS)
    is_each_option_valued = len(surfaces) == count_option_mentions(call.argv, ORCA_SURFACE_OPTIONS)
    is_line_known = not call.unknown_arguments and not has_loose_dynamic_words(call)

    return (
        bool(surfaces)
        and is_each_option_valued
        and is_line_known
        and all(value == ORCA_TERMINAL_SURFACE and not is_dynamic for value, is_dynamic in surfaces)
    )


def find_option_items(call: CommandCall, options: frozenset[str]) -> list[tuple[str, bool]]:
    """Each value given to the options, with whether it depends on something the line does not show."""
    positions = find_option_positions(call.argv, options)

    return [(value, is_dynamic_argument(call, index)) for index, value in positions]


def find_orca_subcommands(call: CommandCall) -> frozenset[tuple[str, ...]]:
    """The command Orca runs, read once with each option it does not know taking a value and once without, since
    Orca reads options before, between, and after the command words and gives a value to every option it does not
    count as a switch (Orca 1.4.283 parseArgs, read 2026-12-01)."""
    name = os.path.basename(call.argv[0]) if call.argv else ""

    if name == ORCA_PROGRAM:
        return frozenset(find_orca_command_words(call, gives_unknown_value) for gives_unknown_value in (True, False))
    else:
        return frozenset()


def find_orca_command_words(call: CommandCall, gives_unknown_value: bool) -> tuple[str, ...]:
    """The first two command words, a word known only when the line runs written as the dynamic marker."""
    words: list[str] = []
    index = 1

    while index < len(call.argv) and len(words) < 2:
        argument = call.argv[index]
        is_option = argument.startswith(LONG_OPTION_PREFIX)
        has_value_next = index + 1 < len(call.argv) and not call.argv[index + 1].startswith(LONG_OPTION_PREFIX)
        takes_value = has_value_next and (argument in ORCA_VALUE_OPTIONS or gives_unknown_value)

        if is_option and takes_value and OPTION_VALUE_SEPARATOR not in argument:
            index += 2
        elif is_option:
            index += 1
        else:
            words.append(DYNAMIC_MARKER if is_dynamic_argument(call, index) else argument)
            index += 1
    return tuple(words)


def is_any_orca_command(subcommands: frozenset[tuple[str, ...]], commands: frozenset[tuple[str, ...]]) -> bool:
    """A command word known only when the line runs may be any word, so it matches every command."""
    return any(
        len(words) == len(command) and all(word in (part, DYNAMIC_MARKER) for word, part in zip(words, command))
        for words in subcommands
        for command in commands
    )


def has_loose_dynamic_words(call: CommandCall) -> bool:
    """A word known only when the line runs can become an option such as --surface=chat, unless it is the value of an
    option that takes one."""
    return any(not is_orca_option_value(call.argv, index) for index in call.dynamic_words if index > 0)


def is_orca_option_value(argv: list[str], index: int) -> bool:
    option, separator, _ = argv[index].partition(OPTION_VALUE_SEPARATOR)

    return (bool(separator) and option in ORCA_VALUE_OPTIONS) or argv[index - 1] in ORCA_VALUE_OPTIONS


def is_dynamic_argument(call: CommandCall, index: int) -> bool:
    return index in call.dynamic_words


def is_claude_agent_id(agent_id: str) -> bool:
    return agent_id == CLAUDE_AGENT or agent_id.startswith(CLAUDE_AGENT_PREFIX)


def starts_claude_conversation(call: CommandCall) -> bool:
    """A terminal created to run Claude Code, judged by the programs its --command line runs, other than one that only
    reopens a conversation by its session id."""
    commands = find_option_values(call.argv[1:], ORCA_COMMAND_OPTIONS)
    inner_calls = [inner for command in commands for inner in expand_command(command, call.cwd)]
    runs_claude = any(is_claude_program(inner) for inner in inner_calls)

    return runs_claude and not is_claude_reopening(call)


def is_claude_reopening(call: CommandCall) -> bool:
    """The terminal's one --command is literal text that, read with no variables of this computer, since it may run on
    another, runs one call and nothing else, and that call resumes a conversation by its session id."""
    commands = find_option_items(call, ORCA_COMMAND_OPTIONS)
    inner_calls = [inner for command, _ in commands for inner in expand_command(command, call.cwd, environment={})]
    is_literal = len(commands) == 1 and not any(is_dynamic for _, is_dynamic in commands)

    return is_literal and len(inner_calls) == 1 and is_claude_resume(inner_calls[0])


def is_claude_resume(call: CommandCall) -> bool:
    """A call of `claude`, named without a folder since a file of that name in the working folder could run anything,
    written out word by word and not through an alias, a function, or an assignment, that resumes one conversation by
    its full session id, which Claude Code 2.1.337 reopens under the same id and transcript, stopping when none has
    it, while a name or no value picks one from a list (code read 2026-12-06). It has at most one prompt, and that
    prompt is not a bare word, since Claude Code runs one of its own commands, such as `attach`, for a bare word in
    that place. A plain wrapper such as exec or nohup, which runs the same words, or a redirection leaves it as it
    is."""
    reading = read_claude_arguments(call.argv[1:])
    is_bare_claude = bool(call.argv) and call.argv[0] == CLAUDE_AGENT
    is_written_out = not (
        call.unknown_arguments or call.dynamic_name or call.dynamic_words or call.assignments or call.origin
    )

    if is_bare_claude and is_written_out and reading is not None:
        return is_session_resume(reading)
    else:
        return False


def is_session_resume(reading: ClaudeReading) -> bool:
    values = reading.resume_values
    names_session = len(values) == 1 and bool(CLAUDE_SESSION_ID_PATTERN.fullmatch(values[0]))
    has_plain_prompt = len(reading.prompts) <= 1 and not any(
        CLAUDE_COMMAND_WORD_PATTERN.fullmatch(prompt) for prompt in reading.prompts
    )

    return names_session and has_plain_prompt


def read_claude_arguments(arguments: list[str]) -> ClaudeReading | None:
    """How Claude Code reads the words after `claude` when every option among them is one a reopened tab uses, by
    each option's arity in its parser (commander, Claude Code 2.1.337, read 2026-12-06): a value option takes the next
    word or the text after its `=`, `-r` its value from the rest of its word or the next word, and `--resume` the next
    word, or the text after its `=`, only when that word does not start with `-`. None for any other word that starts
    with `-`, `--` included, and for an option value that does, since an option this reading does not know may take
    the words after it and Claude Code also reads some options from the raw words before its parser."""
    resume_values: list[str] = []
    prompts: list[str] = []
    index = 0

    while index < len(arguments):
        word = arguments[index]
        name, separator, value = word.partition(OPTION_VALUE_SEPARATOR)
        has_next_value = index + 1 < len(arguments) and not is_option_word(arguments[index + 1])

        if not is_option_word(word):
            prompts.append(word)
            index += 1
        elif word in CLAUDE_SWITCHES or (name in CLAUDE_VALUE_OPTIONS and separator and not is_option_word(value)):
            index += 1
        elif word in CLAUDE_VALUE_OPTIONS and has_next_value:
            index += 2
        elif name == CLAUDE_LONG_RESUME_OPTION and separator:
            resume_values.append(value)
            index += 1
        elif word in CLAUDE_RESUME_OPTIONS:
            resume_values.append(arguments[index + 1] if has_next_value else "")
            index += 2 if has_next_value else 1
        elif word.startswith(CLAUDE_SHORT_RESUME_OPTION):
            resume_values.append(word.removeprefix(CLAUDE_SHORT_RESUME_OPTION))
            index += 1
        else:
            return None
    return ClaudeReading(tuple(resume_values), tuple(prompts))


def is_claude_program(call: CommandCall) -> bool:
    return bool(call.argv) and os.path.basename(call.argv[0]) == CLAUDE_AGENT


def is_option_word(word: str) -> bool:
    """A word Claude Code's parser reads as an option: one that starts with `-` and is not `-` alone."""
    return len(word) > 1 and word.startswith(OPTION_PREFIX)


def describe_call(template: str, call: CommandCall, **fields: str) -> str:
    origin = show_origin(call)
    korean_origin = show_korean_origin(call)

    return template.format(**fields, command=show_command(call), origin=origin, korean_origin=korean_origin)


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
        return f"{name} 스크립트 {script}" if has_production_token(script) else None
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

    return f"compose 설정 파일 {production_files[0]}" if production_files else None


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


def count_option_mentions(arguments: list[str], options: frozenset[str]) -> int:
    return sum(1 for argument in arguments if argument.partition(OPTION_VALUE_SEPARATOR)[0] in options)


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


def is_dynamic_path(call: CommandCall, path: str) -> bool:
    return call.is_dynamic_text(path) or bool(set(path) & GLOB_CHARACTERS)


def is_branch_refspec(refspec: str, branch: str) -> bool:
    source, separator, destination = refspec.partition(REFSPEC_SEPARATOR)
    names = {HEAD_REF, branch, f"{BRANCH_REF_PREFIX}{branch}"}

    return source in names and (not separator or destination in names - {HEAD_REF})


def is_pull_request_merge(call: CommandCall) -> bool:
    """`gh pr merge` in any way gh may read its command words, or a `gh api` request that merges or may."""
    name = os.path.basename(call.argv[0]) if call.argv else ""
    readings = list_gh_command_readings(call.argv) if name == GH_PROGRAM and not is_gh_help_call(call) else []

    return any(reads_pull_request_merge(call, reading) for reading in readings)


def reads_pull_request_merge(call: CommandCall, reading: list[int]) -> bool:
    words = [call.argv[index] for index in reading]

    if words == GH_PULL_REQUEST_MERGE:
        return True
    elif words[:1] == [GH_API_COMMAND]:
        return is_merge_api_call(call, reading[0] + 1)
    else:
        return False


def is_merge_api_call(call: CommandCall, start: int) -> bool:
    """PUT to a pull request's merge endpoint or POST to a repository's merges endpoint; a writing request to an
    endpoint, or with a method, known only when it runs, which may be either; or a GraphQL request that merges or
    moves a branch, or whose query cannot be read."""
    arguments = call.argv[start:]
    positionals = list_positionals(arguments, GH_API_OPTIONS_WITH_VALUE)
    endpoint = positionals[0] if positionals else ""
    method = read_api_method(arguments)
    hides_method = any(call.is_dynamic_word(start + index) for _, index in find_api_methods(arguments))
    is_merge = method == MERGE_METHOD and any(MERGE_API_PATH.search(argument) for argument in arguments)
    is_branch_merge = method == BRANCH_MERGE_METHOD and any(
        BRANCH_MERGE_API_PATH.search(argument) for argument in arguments
    )
    hides_target = (call.is_dynamic_text(endpoint) and method not in GH_READING_METHODS) or hides_method

    if endpoint == GRAPHQL_PATH:
        texts = list_graphql_texts(call, arguments)
        changes_branch = any(name in text for name in GRAPHQL_BRANCH_CHANGES for text in texts)

        return hides_graphql_query(call, arguments) or changes_branch
    else:
        return is_merge or is_branch_merge or hides_target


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


def show_korean_origin(call: CommandCall) -> str:
    return f" (거쳐 온 곳: {call.origin})" if call.origin else ""


if __name__ == "__main__":
    sys.exit(main())
