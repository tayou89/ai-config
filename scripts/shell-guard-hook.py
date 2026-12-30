#!/usr/bin/env python3
"""PreToolUse hook: stop irreversible shell mistakes before they run.

Expands the command with shell_command (aliases, functions, wrappers,
sh -c, eval, scripts, cd and git -C) and applies these checks:

  deny  direct git commit; commits go through claude-commit.py
  deny  a git command that makes a commit by itself: a merge, pull,
        cherry-pick, or revert not written to stop before committing
        (--no-commit, --ff-only, --squash), any am or rebase but the
        lone arguments that end or show a stopped run, and the
        commit-building commands (commit-tree, replay, fast-import,
        filter-branch, filter-repo, quiltimport, history, subtree)
  deny  a commit-wrapper call whose file list is known only at run time
  deny  staging or committing .env and other credential files
  ask   a commit-wrapper call with --include-unrecorded, which commits
        lines this session's write record does not show as its own
  ask   taking over another session's uncommitted files
        (session_writes.py adopt) while that session is not archived
        (neither applies in a task worktree, where the commit wrapper
        reads the folder's owner and worktree-guard-hook.py asks before a
        takeover; user decision, 2026-11-18)
  deny  a git push it cannot read (its program, arguments, or folder
        known only when it runs), a push that skips git push, and a line
        that changes Git settings or a remote's address and also pushes;
        each reason says how to write it so the push check reads it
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
Each question's first line names the ask tests that make it the user's,
or says the guard could not judge it (decision 2026-12-20).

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
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from command_calls import add_inner_calls, hands_gh_over
from command_reading import (
    PLAIN_CALL_VARIABLES,
    REMOTE_READING_GIT_SUBCOMMANDS,
    GhLine,
    gives_only_display_settings,
    hands_codex_over,
    is_codex_run_start,
    is_plain_git_call,
    is_reading_call,
    is_remote,
    is_variable_change,
    join_folder,
    may_change_repositories,
    may_make_links,
    may_move_git_subcommand,
    may_trust_gh_help,
    moves_gh_repository,
    read_gh_line,
    show_call_words,
)
from commit_arguments import CommitArguments, CommitArgumentsError, parse_commit_arguments
from dialog_relay import DialogCheck
from folder_owner import find_linked_worktree
from hook_failure import (
    DECISION_KEY,
    OUTPUT_KEY,
    Check,
    Decision,
    FailurePolicy,
    Finding,
    judge_checks,
    make_decision,
    run_hook,
)
from orca_calls import (
    ORCA_AGENT_OPTIONS,
    ORCA_BRIEFED_STARTS,
    ORCA_PROMPT_OPTIONS,
    ORCA_SURFACE_OPTIONS,
    ORCA_TERMINAL_CREATE,
    ORCA_TERMINAL_SURFACE,
    ORCA_UNCHECKED_STARTS,
    expand_command,
    find_option_items,
    find_orca_subcommands,
    find_reopen_options,
    has_loose_dynamic_words,
    is_any_orca_command,
    is_claude_agent_id,
    starts_claude_conversation,
)
from own_lines import limit_judgment_time
from plain_files import is_single_plain_file
from secret_files import get_credential_reason, read_file_head
from session_lineage import (
    CLI_SESSION_VARIABLE,
    CallReference,
    find_brief_mark,
    find_session_record,
    is_archived,
    make_starter_line,
    make_top_level_line,
    read_call_reference,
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
    DYNAMIC_PLACEHOLDER,
    GH_ADDRESS_SCHEME_PATTERN,
    GH_BUILTIN_COMMANDS,
    GH_CONFIG_VARIABLES,
    GH_EXECUTABLES,
    GH_HOST_VARIABLE,
    GH_OPTION_VALUE_SEPARATOR,
    GH_REPOSITORY_OPTIONS,
    GH_REPOSITORY_VARIABLE,
    GH_SHORT_OPTION_LENGTH,
    GH_STANDARD_INPUT,
    GH_SUBCOMMANDS,
    GIT_BUILTIN_COMMANDS,
    GIT_CONFIG_FILE_SUFFIXES,
    GIT_CONFIG_SUBCOMMAND,
    GIT_EXECUTABLES,
    NAME_REFERENCE_KEY,
    OPTION_PREFIX,
    REPLACE_ERRORS,
    UNKNOWN_TEXT_START,
    CommandCall,
    GhGuard,
    GitCommand,
    PullRequestWriteRisk,
    SecretCodeError,
    count_option_mentions,
    find_option_values,
    find_script_index,
    has_only_own_remotes,
    is_gh_help_call,
    is_gh_settings_file,
    is_own_pull_request_write,
    is_passed_gh_command,
    join_directory,
    list_gh_command_readings,
    list_git_config_changes,
    list_pull_request_write_risks,
    listens_to_own_repository,
    parse_git_command,
    read_gh_alias,
    read_printed_text,
    writes_other_repository,
)
from tool_calls import SHELL_TOOLS, read_call_folder
from workflow_policy import (
    GIT_DIRECTORY_NAME,
    GIT_SETTINGS_FILE_NAME,
    WORKTREE_SETTINGS_FILE_NAME,
    GitReadError,
    WorkflowMode,
    find_git_repository,
    find_repository_root,
    has_active_hooks,
    has_git_location_variable,
    has_session_repository_variable,
    holds_nested_repositories,
    is_scratch_path,
    is_session_scratch_repository,
    list_filter_off_options,
    list_setting_names,
    list_text_setting_names,
    read_checkout_policy,
    read_original_checkout,
)
from workflow_rerun import RerunJudgment, describe_refusal, judge_rerun_calls


class AskTest(str, Enum):
    """Why a question reaches the user: one of the four ask tests (decision 2026-12-20), or an unjudged check."""

    HARD_TO_UNDO = "되돌리기 어려운 일"
    OUTSIDE = "돈·바깥·권한에 닿는 일"
    INTERRUPTS = "지금 쓰는 것을 끊는 일"
    USERS_OWN = "사용자 몫으로 남긴 일"
    UNJUDGED = "감시가 판단하지 못한 일"


@dataclass(frozen=True)
class PushRisk:
    text: str
    test: AskTest

    def fill(self, **values: str) -> PushRisk:
        return PushRisk(self.text.format(**values), self.test)


class CommitChoice(str, Enum):
    COMMIT = "commit"
    SQUASH = "squash"
    FAST_FORWARD = "fast-forward"
    REBASE = "rebase"


class ChoiceValue(str, Enum):
    """`CONFIGURED` stands for a choice the call leaves to Git's settings, such as `pull.rebase`."""

    YES = "yes"
    NO = "no"
    ONLY = "only"
    CONFIGURED = "configured"


@dataclass(frozen=True)
class CommitStop:
    """How a git subcommand that makes a commit by itself is written so it stops before one: the arguments that pass
    when they stand alone (`--abort`), the options it reads as choices, `(option, choice, value)`, the last of each
    choice winning as in Git, with a value after `=` only for `valued_choices`, the choices it starts from
    (`defaults`), the sets of choices any one of which stops it, the options that resume a stopped run and commit,
    the options that change nothing here, taking no value (`flags`), a value in the next word or after `=`
    (`value_options`), or a value only when attached (`attached_options`), and the actions, named by the first word
    that is no option, that another check judges (`git subtree push`, a push). A subcommand with no stopping choices
    always commits, apart from its lone arguments and those actions; any option outside these lists leaves the call
    unread, since Git also takes a shortened long option (`--comm` for `--commit`; checked with Git 2.54,
    2026-12-30)."""

    route: str
    alone: frozenset[str] = frozenset()
    choices: tuple[tuple[str, CommitChoice, ChoiceValue], ...] = ()
    valued_choices: frozenset[str] = frozenset()
    defaults: tuple[tuple[CommitChoice, ChoiceValue], ...] = ()
    stops: tuple[frozenset[tuple[CommitChoice, ChoiceValue]], ...] = ()
    resuming: frozenset[str] = frozenset()
    flags: frozenset[str] = frozenset()
    value_options: frozenset[str] = frozenset()
    attached_options: frozenset[str] = frozenset()
    actions_elsewhere: frozenset[str] = frozenset()


@dataclass
class CommitReading:
    """`options_end` is the index in the arguments of the word that ends the options, or their count when none does."""

    choices: dict[CommitChoice, ChoiceValue]
    options_end: int
    unread_option: str | None = None
    resumes: bool = False


_PULL_REQUEST_RISK_TESTS = {
    PullRequestWriteRisk.REWRITES: (AskTest.HARD_TO_UNDO,),
    PullRequestWriteRisk.DELETES_HERE: (AskTest.HARD_TO_UNDO, AskTest.INTERRUPTS),
    PullRequestWriteRisk.UNREAD: (AskTest.UNJUDGED,),
    PullRequestWriteRisk.COMMAND_OUTPUT: (AskTest.UNJUDGED,),
}
ASK_TEST_LINE = "여쭙는 까닭: {tests}.\n"
ASK_TEST_SEPARATOR = " · "
UNJUDGED_LINE = ASK_TEST_LINE.format(tests=AskTest.UNJUDGED.value)
GIT_CONFIG_FILE_WRITE_TESTS = (AskTest.OUTSIDE, AskTest.UNJUDGED)
FAILURE_POLICY = FailurePolicy.blocking(
    "shell-guard-hook",
    Decision.DENY,
    "The shell guard could not analyze this command ({error}), so it refuses it rather than let a commit, a push, a merge, or a production run through unchecked. Retry it or split it; if every command is refused, tell the user, since the README's Hooks section (failure handling) says how to repair the guard from a terminal.",
)
GIT_CHECK_FAILURE_REASON = "The shell guard could not finish its {check} check ({{error}}), so it refuses this command rather than let it through unchecked. Retry it; if it keeps failing, tell the user."
SESSION_START_CHECK_FAILURE_REASON = UNJUDGED_LINE + "셸 감시가 세션 시작 검사를 끝내지 못했습니다({error}). 이 명령이 Orca에서 Claude 세션을 시작하지 않거나, --prompt 첫 줄에 이 세션이 시작했다고 적혀 있을 때만 승인해 주세요."
REOPEN_CHECK_FAILURE_REASON = UNJUDGED_LINE + "셸 감시가 Orca 탭 다시 열기 옵션 검사를 끝내지 못했습니다({error}). 이 명령이 Claude 대화를 다시 열지 않거나, --model과 --effort(우회 모드 세션이면 --dangerously-skip-permissions도)를 적었을 때만 승인해 주세요."
SURFACE_CHECK_FAILURE_REASON = UNJUDGED_LINE + "셸 감시가 Orca 탭 종류 검사를 끝내지 못했습니다({error}). 이 명령이 Orca에서 Claude 세션을 시작하지 않거나, --surface terminal로 시작할 때만 승인해 주세요."
CODEX_START_CHECK_FAILURE_REASON = "The shell guard could not finish its Codex start check ({error}), so it refuses this command rather than let Codex start without its reservation checked. Retry it; if it keeps failing, tell the user."
PRODUCTION_CHECK_FAILURE_REASON = UNJUDGED_LINE + "셸 감시가 운영 모드 검사를 끝내지 못했습니다({error}). 이 명령이 운영 환경이나 배포 전 시험 환경에서 애플리케이션을 띄우지 않을 때만 승인해 주세요."
SESSION_KEY = "session_id"
PERMISSION_MODE_KEY = "permission_mode"
BYPASS_MODE = "bypassPermissions"
MAX_SHOWN_INCLUDE_LINES = 8
MAX_SHOWN_LINE_LENGTH = 160
# Telling lines apart for all files of all commit calls in one command, so the hook answers within its 30-second limit
# with time left for starting, reading the record, and listing each file's every change once the limit has passed.
INCLUDE_JUDGMENT_SECONDS = 15.0
PRACTICE_SETTING_NAMES = frozenset(
    {
        "core.repositoryformatversion",
        "core.filemode",
        "core.bare",
        "core.logallrefupdates",
        "core.ignorecase",
        "core.precomposeunicode",
        "core.symlinks",
        "user.name",
        "user.email",
        "init.defaultbranch",
        "commit.gpgsign",
    },
)
PLAIN_SETTING_WORD_COUNT = 2
SETTINGS_ENCODING = "utf-8"
COMMIT_REASON = (
    "Direct git commit blocked. Use ~/.claude/scripts/claude-commit.py "
    "with message and files as args (prepend --amend if amending). "
    "The wrapper validates subject/body format (type prefix, line "
    "length, body lines, bullet count, no internal terms), runs "
    "amend check, stages exact files, prints diff --cached --stat "
    "plus verification table, then invokes git commit via subprocess "
    "so this hook does not re-fire."
)
COMMIT_MAKING_REASON = (
    "{command}{origin} makes a commit by itself, outside ~/.claude/scripts/claude-commit.py, the only way commits are "
    "made, so the wrapper's checks would not run on it. {route}"
)
UNREAD_COMMIT_OPTION_REASON = (
    "{command}{origin} holds an option the shell guard does not read ({option}), so it cannot tell whether the call "
    "stops before committing: write each option in full and apart, as git {subcommand} -h lists them, or leave it out. "
    "{route}"
)
UNREAD_COMMIT_WORDS_REASON = (
    "{command}{origin} holds words known only when the line runs before its end of options (a variable, a pattern, "
    "or words another program adds), so the shell guard cannot tell whether the call stops before committing: write "
    "them out, or put the ones that name commits after --. {route}"
)
MERGE_COMMIT_ROUTE = (
    "Run it with --no-commit (or --ff-only), resolve any conflicts, and commit with claude-commit.py --no-stage and a "
    "Merge: message; git merge --abort and --quit pass alone, and --continue commits, so finish with the wrapper "
    "instead."
)
PULL_COMMIT_ROUTE = (
    "Run git pull --ff-only, or git pull --no-rebase --no-commit and then commit with claude-commit.py --no-stage and "
    "a Merge: message."
)
PICK_COMMIT_ROUTE = (
    "Run it with -n (--no-commit) and commit with claude-commit.py --no-stage; git {subcommand} --abort and --quit "
    "pass alone, and --continue and --skip commit, so finish with the wrapper instead."
)
AM_COMMIT_ROUTE = (
    "Apply the patch with git apply --3way and commit through claude-commit.py; git am --abort, --quit, and "
    "--show-current-patch pass alone."
)
REBASE_COMMIT_ROUTE = (
    "Merge the base in with git merge --no-commit, or carry commits over with git cherry-pick -n, and commit with "
    "claude-commit.py --no-stage; git rebase --abort, --quit, --show-current-patch, and --edit-todo pass alone."
)
BUILT_COMMIT_ROUTE = (
    "It builds or rewrites commits by hand, which the wrapper cannot check: make the change as files and commit them "
    "through claude-commit.py, or leave this step and report it to the user."
)
PRACTICE_REFUSAL_NOTE = (
    " A commit in a throwaway practice repository in the scratch root needs no wrapper, but this line does not "
    "count as one: {reason}."
)
PRACTICE_INNER_CALLS = "it starts commands through another program"
PRACTICE_REPOSITORY_CHANGE = (
    "a command on it may make or move a link, make, replace, remove, or fill a repository or its Git folder, by name "
    "or through a link, or change its remotes, before the commit runs (run git init, clones, and file changes in a "
    "call of their own first)"
)
PRACTICE_SETTING_CHANGE = (
    "it gives or writes a Git setting other than the ones git init writes, the author, the default branch, and commit "
    "signing, writes settings text the hook cannot read before the line runs, or writes one settings file more than "
    "once (write it in one command)"
)
PRACTICE_VARIABLES_REFUSAL = (
    "it sets HOME, XDG_CONFIG_HOME, or a Git variable other than the author and committer ones, or the session sets "
    "one that moves the repository or adds settings"
)
PRACTICE_STEP_REFUSAL = (
    "it runs git {subcommand}, while a practice line only stages, commits, sets a setting by name and value, or reads "
    "without running another program"
)
PRACTICE_PLAIN_REFUSAL = (
    "it runs git {subcommand} with a variable other than the author, committer, time zone, and language ones, words "
    "known only when the line runs, or an option that picks another git"
)
PRACTICE_OUTSIDE = (
    "{folder} is no practice repository: one already there in this session's own temporary folder (its session id's "
    "folders in the scratch root, its scratchpad included), as Git finds it, with a Git folder of its own that "
    "shares no file through a link, no setting beyond those git init writes, the author, the default branch, and "
    "commit signing, no hook, and no repository inside"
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
INCLUDE_CALL_UNKNOWN = (
    "the dialog for these lines cannot be kept with this call, since the hook was given no call id or no transcript "
    "that exists, so the commit could not tell whether the user approved it; run the command again, since a new "
    "conversation's transcript may not be written yet, and if it is refused again, the hook still finds no call id "
    "or transcript, as for an agent whose transcript is kept elsewhere, so tell the user rather than retrying"
)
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
    "reopen a conversation instead, run python3 ~/.claude/scripts/tab-revive.py reopen <conversation id>, or make "
    "--command one claude call, written out word by word, that resumes it by its full session id with --model and "
    "--effort, --dangerously-skip-permissions where this session runs in permission bypass mode, no options other "
    "than those, --verbose, and --plugin-dir naming the plugin folder Orca gives its tabs "
    "(claude-agent-view/<hash>/orca-agent-view in Orca's data folder), and at most one notice that is not a single "
    "bare word, as in claude --resume <id> --model <model> --effort <level> '<notice>'; the guard could not show that "
    "this one only reopens a conversation: {command}{origin}."
)
REOPEN_OPTIONS_REASON = (
    "This reopens a Claude conversation in an Orca terminal without {missing}, so it would not run as it ran before: "
    "Claude Code keeps none of these with the conversation, so without --model and --effort it falls to the settings' "
    "default model and level, and from a session in permission bypass mode without --dangerously-skip-permissions it "
    "stops at permission dialogs (2026-12-11: a tab reopened so ran in auto mode). Reopen it with "
    "python3 ~/.claude/scripts/tab-revive.py reopen <conversation id> on the computer that holds the conversation, "
    "which uses the options a record keeps (give --cwd, --model, --effort, and --bypass or --no-bypass for a "
    "conversation no record holds, as on the Mac, and --no-bypass to open a tab without bypass from a session in "
    "it), or write the missing options into --command, as a terminal on another computer (--environment) needs: "
    "{command}{origin}."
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
FORCE_PUSH_RISK = PushRisk("원격 저장소의 기록을 고쳐 씀(force push)", AskTest.HARD_TO_UNDO)
DELETE_PUSH_RISK = PushRisk("원격 저장소의 브랜치나 태그를 지움", AskTest.HARD_TO_UNDO)
MIRROR_PUSH_RISK = PushRisk("원격 저장소를 이 컴퓨터의 모든 브랜치·태그와 똑같이 맞춤(mirror)", AskTest.HARD_TO_UNDO)
ALL_BRANCHES_PUSH_RISK = PushRisk("모든 브랜치를 올림", AskTest.OUTSIDE)
TAG_PUSH_RISK = PushRisk("태그를 원격 저장소에 올림", AskTest.OUTSIDE)
OTHER_OPTION_PUSH_RISK = PushRisk("평소 올리기에 쓰지 않는 옵션을 씀({options})", AskTest.UNJUDGED)
GIT_ENVIRONMENT_PUSH_RISK = PushRisk("올리는 내용을 바꾸는 Git 환경 변수를 정함({names})", AskTest.UNJUDGED)
FOLLOW_TAGS_PUSH_RISK = PushRisk("push.followTags 설정 때문에 태그도 원격 저장소에 올림", AskTest.OUTSIDE)
DETACHED_PUSH_RISK = PushRisk("현재 브랜치 없이 실행함", AskTest.UNJUDGED)
OTHER_REMOTE_PUSH_RISK = PushRisk("브랜치의 원격 {expected} 대신 {remote}로 올림", AskTest.OUTSIDE)
OTHER_REF_PUSH_RISK = PushRisk("현재 브랜치 말고 다른 브랜치나 태그를 올림({refs})", AskTest.OUTSIDE)
OTHER_UPSTREAM_PUSH_RISK = PushRisk("현재 브랜치와 이름이 다른 원격 브랜치 {merge}로 올림", AskTest.OUTSIDE)
PUSH_DEFAULT_RISK = PushRisk("감시가 평범한 올리기로 확인하지 않은 설정을 씀(push.default={value})", AskTest.UNJUDGED)
MATCHING_PUSH_DEFAULT_RISK = PushRisk("이름이 같은 모든 브랜치를 올리는 설정을 씀(push.default=matching)", AskTest.OUTSIDE)
CONFIGURED_REFSPEC_PUSH_RISK = PushRisk("remote.{remote}.push 설정에 정한 브랜치·태그를 올림", AskTest.OUTSIDE)
REPOSITORY_ASKS_PUSH_RISK = PushRisk("올릴 때마다 묻도록 정한 저장소임(shellGuard.askBeforePush)", AskTest.USERS_OWN)
BASE_BRANCH_PUSH_RISK = PushRisk("합치기 요청으로만 바뀌는 기본 브랜치에 바로 올림", AskTest.USERS_OWN)
REMOTE_ADDRESS_PUSH_RISK = PushRisk("-c로 올리는 곳을 바꿈({names})", AskTest.OUTSIDE)
UNREAD_PUSH_REASON = "The guard cannot tell what this push sends or where, since its program, arguments, or folder are known only when it runs: {command}{origin}. Write git push out with a literal remote and branch, quote any * in it, and cd to the folder's absolute path first; the rewritten push is checked again."
BYPASSING_PUSH_REASON = "This command sends commits without git push, so the push check cannot read it: {command}{origin}. Use git push, which the check reads."
SETTINGS_LINE_PUSH_REASON = "This line changes Git settings or a remote's address and also pushes, but the push check reads the settings before the line runs: {command}{origin}. Run the settings change and the push as two separate calls."
FOREIGN_PUSH_REASON = "이 명령은 git push로 바꿔 쓸 수 없는 다른 시스템 올리기라 올리기 검사를 거치지 않습니다. 보내도 되면 승인해 주세요.\n명령: {command}{korean_origin}"
GIT_CONFIG_FILE_WRITE_REASON = "이 명령은 Git 설정 파일을 직접 고칩니다. 원격 주소나 올리기 설정이 바뀌어도 뒤의 올리기 명령에는 드러나지 않습니다. 고쳐도 되면 승인해 주세요.\n명령: {command}{korean_origin}"
MOVED_CONFIG_SUBCOMMAND_REASON = (
    "This git command runs a subcommand Git does not have while the line moves or adds Git settings, so an alias "
    "the guard cannot read could commit or push: {command}{origin}. Write the Git command out."
)
MOVED_SUBCOMMAND_REASON = (
    "A word before this git command's subcommand may stand for several words, which may come before the subcommand "
    "written and replace it: {command}{origin}. Quote that word so it stays one word."
)
HIDDEN_SUBCOMMAND_REASON = (
    "This git command's subcommand, or an option before it, is known only when it runs, so it could commit or push "
    "past the checks: {command}{origin}. Write the subcommand and its options out."
)
UNREAD_CODE_REASON = (
    "This command runs shell code the guard cannot read before it runs, so it could commit or push past the checks: "
    "{command}{origin}. Write the commands out, or save the code to a file in one call and run that file in the next."
)
QUALIFIER_CODE_REASON = (
    "This command holds an unquoted ( ) group in or among its words, which zsh reads as file name pattern syntax "
    "rather than plain words, and bash, outside ${{ }} and its extended patterns, refuses as a syntax error; a zsh "
    "qualifier there (e or +, or a $ or ` expansion that may give one) can run code the guard cannot read ahead, so "
    "it could commit or push past the checks: {command}{origin}. To pass parentheses to a program such as find, quote "
    "them: '(' and ')', or \\( and \\)."
)
UNREAD_MATH_REASON = (
    "This command reads a value again as math, where a subscript runs the commands in it, and the guard cannot "
    "show the value is a number, so it could commit or push past the checks: {command}{origin}. Cut it back to the "
    "digits it starts with, as in n=${{n%%[!0123456789]*}}, or take the number from $(( )) or from wc reading its "
    "input."
)
REMOTE_ADDRESS_REASON = (
    "이 명령은 원격으로 올리는 곳을 바꿉니다. 그 원격에 나중에 올릴 때는 바뀐 곳이 명령에 드러나지 않습니다. 바꿔도 되면 승인해 주세요.\n명령: {command}{korean_origin}"
)
GITHUB_WRITE_REASON = (
    "이 gh 명령은 미리 허용해 둔 명령이 아닙니다. GitHub의 내용이나 이 컴퓨터를 바꾸거나 다른 프로그램을 실행할 수 있으니, 실행하려면 승인해 주세요.\n명령: {command}{korean_origin}"
)
GH_HANDED_REASON = (
    "이 명령은 gh를 다른 프로그램에 넘겨 실행하게 할 수 있어, 감시가 그 gh 명령을 읽지 못합니다. GitHub의 내용을 바꿀 수 있으니, 실행하려면 승인해 주세요. gh는 다른 프로그램을 거치지 않고 바로 실행하면 감시가 읽고 판단합니다.\n명령: {command}{korean_origin}"
)
GH_PROGRAM = "gh"
GH_PULL_REQUEST_MERGE = ["pr", "merge"]
GH_API_COMMAND = "api"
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
COMMIT_SUBCOMMAND = "commit"
PUSH_SUBCOMMAND = "push"
STAGE_SUBCOMMANDS = frozenset({"add", "stage"})
PRACTICE_GIT_SUBCOMMANDS = STAGE_SUBCOMMANDS | {COMMIT_SUBCOMMAND}
MERGE_SUBCOMMAND = "merge"
PULL_SUBCOMMAND = "pull"
CHERRY_PICK_SUBCOMMAND = "cherry-pick"
REVERT_SUBCOMMAND = "revert"
AM_SUBCOMMAND = "am"
REBASE_SUBCOMMAND = "rebase"
PRACTICE_COMMIT_MAKING_SUBCOMMANDS = PRACTICE_GIT_SUBCOMMANDS | {
    MERGE_SUBCOMMAND,
    CHERRY_PICK_SUBCOMMAND,
    REVERT_SUBCOMMAND,
    AM_SUBCOMMAND,
    REBASE_SUBCOMMAND,
}
COMMIT_CHOICES = (
    ("--commit", CommitChoice.COMMIT, ChoiceValue.YES),
    ("--no-commit", CommitChoice.COMMIT, ChoiceValue.NO),
    ("--squash", CommitChoice.SQUASH, ChoiceValue.YES),
    ("--no-squash", CommitChoice.SQUASH, ChoiceValue.NO),
    ("--ff", CommitChoice.FAST_FORWARD, ChoiceValue.YES),
    ("--no-ff", CommitChoice.FAST_FORWARD, ChoiceValue.NO),
    ("--ff-only", CommitChoice.FAST_FORWARD, ChoiceValue.ONLY),
)
REBASE_OPTION = "--rebase"
REBASE_CHOICES = (
    (REBASE_OPTION, CommitChoice.REBASE, ChoiceValue.YES),
    ("-r", CommitChoice.REBASE, ChoiceValue.YES),
    ("--rebase=false", CommitChoice.REBASE, ChoiceValue.NO),
    ("--no-rebase", CommitChoice.REBASE, ChoiceValue.NO),
)
PICK_CHOICES = (
    ("-n", CommitChoice.COMMIT, ChoiceValue.NO),
    ("--no-commit", CommitChoice.COMMIT, ChoiceValue.NO),
    ("--commit", CommitChoice.COMMIT, ChoiceValue.YES),
)
NO_COMMIT_STOP = frozenset({(CommitChoice.COMMIT, ChoiceValue.NO)})
SQUASH_STOP = frozenset({(CommitChoice.SQUASH, ChoiceValue.YES)})
FAST_FORWARD_ONLY_STOP = frozenset({(CommitChoice.FAST_FORWARD, ChoiceValue.ONLY)})
NO_REBASE_STOP = frozenset({(CommitChoice.REBASE, ChoiceValue.NO)})
CONFIGURED_REBASE_STOP = frozenset({(CommitChoice.REBASE, ChoiceValue.CONFIGURED)})
STOPPED_RUN_ACTIONS = frozenset({"--abort", "--quit"})
RESUMING_ACTIONS = frozenset({"--continue", "--skip"})
SIGNING_OPTIONS = frozenset({"-S", "--gpg-sign"})
MERGE_FLAGS = frozenset({
    "-n",
    "--stat",
    "--no-stat",
    "--summary",
    "--no-summary",
    "--compact-summary",
    "--no-compact-summary",
    "--no-log",
    "-e",
    "--edit",
    "--no-edit",
    "--rerere-autoupdate",
    "--no-rerere-autoupdate",
    "--verify-signatures",
    "--no-verify-signatures",
    "-v",
    "--verbose",
    "-q",
    "--quiet",
    "--allow-unrelated-histories",
    "--progress",
    "--no-progress",
    "--autostash",
    "--no-autostash",
    "--overwrite-ignore",
    "--no-overwrite-ignore",
    "--signoff",
    "--no-signoff",
    "--verify",
    "--no-verify",
    "--no-gpg-sign",
})
MERGE_VALUE_OPTIONS = frozenset({
    "-s",
    "--strategy",
    "-X",
    "--strategy-option",
    "-m",
    "--message",
    "-F",
    "--file",
    "--into-name",
    "--cleanup",
})
PULL_FLAGS = frozenset({
    "-v",
    "--verbose",
    "-q",
    "--quiet",
    "--progress",
    "--no-progress",
    "--no-recurse-submodules",
    "-n",
    "--stat",
    "--no-stat",
    "--compact-summary",
    "--no-compact-summary",
    "--no-log",
    "--no-signoff",
    "--edit",
    "--no-edit",
    "--verify",
    "--no-verify",
    "--verify-signatures",
    "--no-verify-signatures",
    "--autostash",
    "--no-autostash",
    "--allow-unrelated-histories",
    "--all",
    "-a",
    "--append",
    "-f",
    "--force",
    "-t",
    "--tags",
    "--no-tags",
    "-p",
    "--prune",
    "--dry-run",
    "-k",
    "--keep",
    "--unshallow",
    "--update-shallow",
    "-4",
    "--ipv4",
    "-6",
    "--ipv6",
    "--show-forced-updates",
    "--no-show-forced-updates",
    "--set-upstream",
    "--no-gpg-sign",
})
PULL_VALUE_OPTIONS = frozenset({
    "-s",
    "--strategy",
    "-X",
    "--strategy-option",
    "--cleanup",
    "--upload-pack",
    "--depth",
    "--shallow-since",
    "--shallow-exclude",
    "--deepen",
    "--refmap",
    "-o",
    "--server-option",
    "--negotiation-tip",
})
PULL_ATTACHED_OPTIONS = SIGNING_OPTIONS | {"--recurse-submodules", "--log", "--signoff", "-j", "--jobs"}
PICK_FLAGS = frozenset({
    "-e",
    "--edit",
    "--no-edit",
    "-s",
    "--signoff",
    "--no-signoff",
    "--rerere-autoupdate",
    "--no-rerere-autoupdate",
    "--no-gpg-sign",
})
CHERRY_PICK_FLAGS = PICK_FLAGS | {
    "-x",
    "--allow-empty",
    "--no-allow-empty",
    "--allow-empty-message",
    "--no-allow-empty-message",
    "--keep-redundant-commits",
    "--no-keep-redundant-commits",
}
REVERT_FLAGS = PICK_FLAGS | {"--reference", "--no-reference"}
PICK_VALUE_OPTIONS = frozenset({"-m", "--mainline", "--strategy", "-X", "--strategy-option", "--cleanup"})
SUBTREE_SUBCOMMAND = "subtree"
COMMIT_STOPS: dict[str, CommitStop] = {
    MERGE_SUBCOMMAND: CommitStop(
        MERGE_COMMIT_ROUTE,
        alone=STOPPED_RUN_ACTIONS,
        choices=COMMIT_CHOICES,
        stops=(NO_COMMIT_STOP, SQUASH_STOP, FAST_FORWARD_ONLY_STOP),
        resuming=RESUMING_ACTIONS,
        flags=MERGE_FLAGS,
        value_options=MERGE_VALUE_OPTIONS,
        attached_options=SIGNING_OPTIONS | {"--log"},
    ),
    PULL_SUBCOMMAND: CommitStop(
        PULL_COMMIT_ROUTE,
        choices=COMMIT_CHOICES + REBASE_CHOICES,
        valued_choices=frozenset({REBASE_OPTION}),
        defaults=((CommitChoice.REBASE, ChoiceValue.CONFIGURED),),
        stops=(
            FAST_FORWARD_ONLY_STOP | CONFIGURED_REBASE_STOP,
            FAST_FORWARD_ONLY_STOP | NO_REBASE_STOP,
            NO_COMMIT_STOP | NO_REBASE_STOP,
            SQUASH_STOP | NO_REBASE_STOP,
        ),
        flags=PULL_FLAGS,
        value_options=PULL_VALUE_OPTIONS,
        attached_options=PULL_ATTACHED_OPTIONS,
    ),
    CHERRY_PICK_SUBCOMMAND: CommitStop(
        PICK_COMMIT_ROUTE,
        alone=STOPPED_RUN_ACTIONS,
        choices=PICK_CHOICES,
        stops=(NO_COMMIT_STOP,),
        resuming=RESUMING_ACTIONS,
        flags=CHERRY_PICK_FLAGS,
        value_options=PICK_VALUE_OPTIONS | {"--empty"},
        attached_options=SIGNING_OPTIONS,
    ),
    REVERT_SUBCOMMAND: CommitStop(
        PICK_COMMIT_ROUTE,
        alone=STOPPED_RUN_ACTIONS,
        choices=PICK_CHOICES,
        stops=(NO_COMMIT_STOP,),
        resuming=RESUMING_ACTIONS,
        flags=REVERT_FLAGS,
        value_options=PICK_VALUE_OPTIONS,
        attached_options=SIGNING_OPTIONS,
    ),
    AM_SUBCOMMAND: CommitStop(
        AM_COMMIT_ROUTE,
        alone=STOPPED_RUN_ACTIONS | {"--show-current-patch"},
    ),
    REBASE_SUBCOMMAND: CommitStop(
        REBASE_COMMIT_ROUTE,
        alone=STOPPED_RUN_ACTIONS | {"--show-current-patch", "--edit-todo"},
    ),
    "commit-tree": CommitStop(BUILT_COMMIT_ROUTE),
    "replay": CommitStop(BUILT_COMMIT_ROUTE),
    "fast-import": CommitStop(BUILT_COMMIT_ROUTE),
    "filter-branch": CommitStop(BUILT_COMMIT_ROUTE),
    "filter-repo": CommitStop(BUILT_COMMIT_ROUTE),
    "quiltimport": CommitStop(BUILT_COMMIT_ROUTE),
    "history": CommitStop(BUILT_COMMIT_ROUTE),
    SUBTREE_SUBCOMMAND: CommitStop(
        BUILT_COMMIT_ROUTE,
        value_options=frozenset({"-P", "--prefix", "-m", "--message", "-b", "--branch", "--onto", "--annotate"}),
        actions_elsewhere=frozenset({PUSH_SUBCOMMAND}),
    ),
}
END_OF_OPTIONS = "--end-of-options"
SHORT_OPTION_LENGTH = 2
RISKY_GIT_SUBCOMMANDS = frozenset({COMMIT_SUBCOMMAND, PUSH_SUBCOMMAND}) | STAGE_SUBCOMMANDS
PUSH_ROUTE_SUBCOMMANDS = (
    frozenset({REMOTE_SUBCOMMAND, GIT_CONFIG_SUBCOMMAND}) | LOW_LEVEL_PUSH_SUBCOMMANDS | frozenset(FOREIGN_PUSH_ACTIONS)
)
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
OPTION_ENDS = frozenset({OPTION_END, END_OF_OPTIONS})
ATTACHED_REPOSITORY_PREFIX = "-R"
GIT_FOLDER_SUFFIX = "/.git"
GH_TARGET_VARIABLES = frozenset({GH_REPOSITORY_VARIABLE, GH_HOST_VARIABLE})
STATUS_TIMEOUT_SECONDS = 10
NO_FILE_MONITOR_OPTIONS = ("-c", "core.fsmonitor=false")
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
MATCHING_PUSH_DEFAULT = "matching"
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
    """The answer and the contents each --include-unrecorded dialog in it shows. Judging writes no record, so a test or
    a replay that judges a command leaves every session's records as they were; the hook keeps the contents once it
    asks (decision 2026-12-01)."""

    output: dict[str, Any] | None
    offers: list[IncludeOffer]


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
    """The answer, an ask nobody would see turned down with its question (`dialog_relay`)."""
    command, cwd = read_tool_command(payload)
    session_id = payload.get(SESSION_KEY) or None
    mode = read_permission_mode(payload)
    dialog = DialogCheck(payload)

    if command and session_id:
        read_reference = functools.partial(read_call_reference, payload)
        output = store_offers(judge(command, cwd, session_id, mode), session_id, dialog.is_shown, read_reference)
    else:
        output = decide(command, cwd, permission_mode=mode)
    return dialog.relay_unseen_ask(output)


def store_offers(
    judgment: Judgment,
    session_id: str,
    is_shown: Callable[[], bool],
    read_reference: Callable[[], CallReference | None],
) -> dict[str, Any] | None:
    """Keep what each --include-unrecorded dialog shows, with the call it asks about, once the answer is to ask and the
    dialog reaches someone, as the commit wrapper commits only that; an ask nobody would see is turned down instead, so
    it keeps nothing. Another hook may still refuse the call and the user may decline it, which ends the call, so the
    wrapper counts the dialog only while its call runs, as the call's transcript shows (follow-up of 2026-12-11). When
    the dialog cannot be kept, or kept with its call, refuse, since the wrapper would refuse the approved call anyway.
    The call is read only for such a dialog. Codex shows no dialog, so there it keeps nothing either."""
    output = judgment.output
    is_asking = output is not None and output[OUTPUT_KEY][DECISION_KEY] == Decision.ASK.value
    offers = judgment.offers if is_asking and is_shown() else []
    call = read_reference() if offers else None

    if offers and call is not None:
        return _keep_offers(output, offers, session_id, call)
    elif offers:
        return make_decision(Decision.DENY, [INCLUDE_CALL_UNKNOWN])
    else:
        return output


def _keep_offers(
    output: dict[str, Any] | None,
    offers: list[IncludeOffer],
    session_id: str,
    call: CallReference,
) -> dict[str, Any] | None:
    try:
        for offer in offers:
            add_include_offer(session_id, offer.root, offer.paths, call, store_offer(offer))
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


def read_permission_mode(payload: dict[str, Any]) -> str | None:
    """The calling session's permission mode, which Claude Code sends with each call and Codex always as the default."""
    mode = payload.get(PERMISSION_MODE_KEY)

    return mode if isinstance(mode, str) else None


def read_tool_command(payload: dict) -> tuple[str, str | None]:
    """The command a shell tool runs; any other tool runs none, such as the patch tool a Codex shell line it applies
    itself becomes (tool_protocol), whose patch text would otherwise read as commands."""
    tool_name = payload.get("tool_name")
    tool_input = payload.get("tool_input") or {}
    command = tool_input.get("command") if tool_name in SHELL_TOOLS else None
    cwd = payload.get("cwd")
    folder = read_call_folder(str(tool_name or ""), tool_input, cwd if isinstance(cwd, str) else None)

    return (command if isinstance(command, str) else ""), folder


def decide(
    command: str,
    cwd: str | None,
    session_id: str | None = None,
    permission_mode: str | None = None,
) -> dict[str, Any] | None:
    return judge(command, cwd, session_id, permission_mode).output if command else None


def judge(command: str, cwd: str | None, session_id: str | None, permission_mode: str | None = None) -> Judgment:
    """An error before the checks, such as a command too deep to follow, raises to the failure policy, except a line
    that runs a credential file or a secret-looking variable's value as code, which is refused with its own reason,
    since the guard works as meant there (plan-secret-mask-v2, 2026-12-01)."""
    try:
        calls = expand_command(command, cwd)
    except SecretCodeError as error:
        return Judgment(make_decision(Decision.DENY, [str(error)]), [])
    else:
        return _judge_calls(command, calls, session_id, permission_mode)


def _judge_calls(
    command: str,
    calls: list[CommandCall],
    session_id: str | None,
    permission_mode: str | None,
) -> Judgment:
    """Run each check on its own, so a check that fails gives its own answer and keeps the others' findings."""
    offers: list[IncludeOffer] = []
    git_commands = find_git_commands(calls)
    inner_calls = add_inner_calls(calls).calls
    merge_calls = [call for call in inner_calls if is_pull_request_merge(call) and not is_remote(call)]
    git_environment = find_git_environment_names(calls)
    practice = PracticeLine(calls, git_commands, session_id)
    checks = [
        make_git_check("commit", Decision.DENY, functools.partial(find_commit_reasons, git_commands, practice)),
        make_git_check(
            "commit-making command",
            Decision.DENY,
            functools.partial(find_commit_making_reasons, git_commands, practice),
        ),
        make_git_check("hidden subcommand", Decision.DENY, functools.partial(find_hidden_subcommand_reasons, calls)),
        make_git_check("unread code", Decision.DENY, functools.partial(find_unread_code_reasons, calls)),
        make_git_check("moved subcommand", Decision.ASK, functools.partial(find_moved_subcommand_reasons, calls)),
        make_git_check(
            "moved settings",
            Decision.DENY,
            functools.partial(find_moved_config_reasons, calls, git_commands),
        ),
        make_git_check("commit file list", Decision.DENY, functools.partial(find_dynamic_file_reasons, calls)),
        make_git_check("credential", Decision.DENY, functools.partial(find_credential_reasons, calls, git_commands)),
        Check(
            functools.partial(find_merge_findings, merge_calls, inner_calls),
            Decision.DENY,
            make_git_failure_reason("merge"),
        ),
        make_git_check("unread push", Decision.DENY, functools.partial(find_unread_push_reasons, git_commands)),
        make_git_check(
            "bypassing push",
            Decision.DENY,
            functools.partial(find_bypassing_push_reasons, calls, git_commands),
        ),
        make_git_check("push", Decision.ASK, functools.partial(find_push_reasons, git_commands, git_environment)),
        make_git_check(
            "push route",
            Decision.ASK,
            functools.partial(find_push_route_reasons, calls, git_commands, practice),
        ),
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
            functools.partial(
                make_findings,
                Decision.DENY,
                functools.partial(find_reopen_option_reasons, inner_calls, permission_mode),
            ),
            Decision.ASK,
            REOPEN_CHECK_FAILURE_REASON,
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

    return Judgment(judge_checks(checks), offers)


def make_git_check(name: str, decision: Decision, find_reasons: Callable[[], list[str]]) -> Check:
    """A Git check gives its reasons its usual answer, and refuses when it cannot finish, whatever it usually answers."""
    return Check(functools.partial(make_findings, decision, find_reasons), Decision.DENY, make_git_failure_reason(name))


def make_git_failure_reason(name: str) -> str:
    return GIT_CHECK_FAILURE_REASON.format(check=name)


def make_findings(decision: Decision, find_reasons: Callable[[], list[str]]) -> list[Finding]:
    return [Finding(decision, reason) for reason in find_reasons()]


def find_merge_findings(merge_calls: list[CommandCall], calls: list[CommandCall]) -> list[Finding]:
    """Refuse a pull request merge where the repository records the pull-request workflow, and ask before any other."""
    moves_repository = moves_gh_repository(calls)

    return [make_merge_finding(call, moves_repository) for call in merge_calls]


def make_merge_finding(call: CommandCall, moves_repository: bool) -> Finding:
    if is_guarded_merge(call):
        return Finding(Decision.DENY, describe_call(MERGE_TOOL_REASON, call))
    else:
        reason = describe_call(MERGE_APPROVAL_REASON, call)

        return Finding(Decision.ASK, label_ask(list_merge_tests(call, moves_repository), reason))


def list_merge_tests(call: CommandCall, moves_repository: bool) -> list[AskTest]:
    """Every merge reaches GitHub. The guard reads no remote repository's workflow record, so a merge it cannot read,
    one that names its repository or server, and one in a folder it cannot place or whose remotes include another
    owner's are unjudged; one in the user's own checkout asks because its recorded workflow is not pull requests, which
    the user decides (code review, 2026-12-22)."""
    is_own_checkout = has_only_own_remotes(call.cwd, os.environ)

    if call.knows_every_word() and is_own_checkout and not names_merge_repository(call, moves_repository):
        return [AskTest.OUTSIDE, AskTest.USERS_OWN]
    else:
        return [AskTest.OUTSIDE, AskTest.UNJUDGED]


def names_merge_repository(call: CommandCall, moves_repository: bool) -> bool:
    """Whether a merge names its repository or server: -R/--repo, a pull request address, GH_REPO or GH_HOST, or a gh
    api request, whose path or GraphQL query names one."""
    readings = list_gh_command_readings(call.argv)
    names_address = any(GH_ADDRESS_SCHEME_PATTERN.match(word) for word in call.argv[1:])
    assigned = {name for name, _ in list_call_assignments(call)}
    names_variable = bool((assigned | set(os.environ)) & GH_TARGET_VARIABLES)
    is_api = any(call.argv[reading[0]] == GH_API_COMMAND for reading in readings if reading)

    return has_gh_repository_option(call.argv[1:]) or names_address or names_variable or is_api or moves_repository


def has_gh_repository_option(arguments: list[str]) -> bool:
    """-R or --repo with its value apart or after `=`, and any word that may be -R with its value attached, which gh's
    option reader takes too; it labels questions only, since the pull-request merge refusal must not become a question
    (code review, 2026-12-22)."""
    options = arguments[: arguments.index(OPTION_END)] if OPTION_END in arguments else arguments
    has_attached = any(word.startswith(ATTACHED_REPOSITORY_PREFIX) for word in options)

    return bool(find_option_values(arguments, GH_REPOSITORY_OPTIONS)) or has_attached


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
    """A git whose program is hidden, as `$(which git) push` is. A subcommand that pushes around git push, changes
    where pushes go, changes Git's settings, or makes a commit by itself (`COMMIT_STOPS`) counts only where the line
    itself hides the program's name, as has_hidden_git_subcommand reads it, since launchers and scripts on disk pass
    such words to other programs (code review, 2026-12-22)."""
    git_command = parse_git_command(["git", *call.argv[1:]], call.cwd) if call.dynamic_name else None
    hides_program = call.dynamic_name and not call.is_from_script_file and not has_written_name(call.argv[0])
    is_risky = git_command is not None and git_command.subcommand in RISKY_GIT_SUBCOMMANDS
    is_route = git_command is not None and hides_program and is_push_route_subcommand(git_command.subcommand)
    makes_commit = git_command is not None and hides_program and git_command.subcommand in COMMIT_STOPS

    if is_risky or is_route or makes_commit:
        return git_command
    else:
        return None


def is_push_route_subcommand(subcommand: str) -> bool:
    return subcommand in PUSH_ROUTE_SUBCOMMANDS or subcommand.startswith(REMOTE_HELPER_PREFIX)


def find_commit_reasons(git_commands: list[tuple[CommandCall, GitCommand]], practice: PracticeLine) -> list[str]:
    """Commits go through the commit wrapper, apart from those on a line that works only in throwaway practice
    repositories (`PracticeLine`), which are no repositories of the user's (decision 2026-12-27: `연습용 저장소는
    예야`); a refused commit in the scratch root says why its repository or line did not count as practice."""
    commits = [git_command for _, git_command in git_commands if git_command.subcommand == COMMIT_SUBCOMMAND]
    in_scratch = any(git_command.work_dir and is_scratch_path(git_command.work_dir) for git_command in commits)
    refusal = practice.refusal if commits else None
    note = PRACTICE_REFUSAL_NOTE.format(reason=refusal) if refusal and in_scratch else ""

    return [f"{COMMIT_REASON}{note}"] if refusal else []


def find_commit_making_reasons(
    git_commands: list[tuple[CommandCall, GitCommand]],
    practice: PracticeLine,
) -> list[str]:
    """Commits go through the commit wrapper whatever makes them, so a git call that commits by itself, as a merge
    that needs no help does (follow-up of 2026-12-07: a merge committed past the wrapper), is refused unless it is
    written to stop before committing (`COMMIT_STOPS`), apart from those on a line that works only in throwaway
    practice repositories, judged as for a commit with these subcommands counted as practice steps too."""
    makers = [
        (git_command, reason)
        for call, git_command in git_commands
        if (reason := describe_commit_making(call, git_command)) is not None
    ]
    in_scratch = any(git_command.work_dir and is_scratch_path(git_command.work_dir) for git_command, _ in makers)
    refusal = practice.commit_making_refusal if makers else None
    note = PRACTICE_REFUSAL_NOTE.format(reason=refusal) if refusal and in_scratch else ""

    return [f"{reason}{note}" for _, reason in makers] if refusal else []


def describe_commit_making(call: CommandCall, git_command: GitCommand) -> str | None:
    """Why a git call makes a commit by itself, or None when it does not: a subcommand outside `COMMIT_STOPS`, or a
    lone argument that only ends or shows a stopped run or asks for help."""
    stop = COMMIT_STOPS.get(git_command.subcommand)
    arguments = git_command.arguments
    lone = arguments[0].partition(OPTION_VALUE_SEPARATOR)[0] if len(arguments) == 1 else None

    if (
        stop is None
        or lone in stop.alone
        or lone in HELP_FLAGS
        or find_action(stop, arguments) in stop.actions_elsewhere
    ):
        return None
    else:
        return describe_commit_options(call, git_command, stop)


def find_action(stop: CommitStop, arguments: list[str]) -> str | None:
    """The first word that is neither an option nor the value of one, which names a subcommand's action."""
    words = iter(arguments)

    for argument in words:
        if argument in stop.value_options:
            next(words, None)
        elif not argument.startswith(OPTION_PREFIX):
            return argument
    return None


def describe_commit_options(call: CommandCall, git_command: GitCommand, stop: CommitStop) -> str | None:
    """Why a call of a subcommand that commits by itself still commits, or None when its options stop it first; one
    with no stopping choices always commits, whatever its options."""
    reading = read_commit_options(stop, git_command.arguments)
    route = stop.route.format(subcommand=git_command.subcommand)

    if stop.stops and hides_commit_options(call, git_command, reading.options_end):
        return describe_call(UNREAD_COMMIT_WORDS_REASON, call, route=route)
    elif stop.stops and reading.unread_option:
        return describe_call(
            UNREAD_COMMIT_OPTION_REASON,
            call,
            option=reading.unread_option,
            subcommand=git_command.subcommand,
            route=route,
        )
    elif stops_before_commit(stop, reading):
        return None
    else:
        return describe_call(COMMIT_MAKING_REASON, call, route=route)


def hides_commit_options(call: CommandCall, git_command: GitCommand, options_end: int) -> bool:
    """Whether a word known only when the line runs may change how a git call reads its options: a hidden program, words
    another program adds, or, among its own words before the end of options, one known only then or one that may vanish
    or split, which moves the words after it (`git merge -m $EMPTY --no-commit`, `git merge -m -- $X`; reviews of the
    code, 2026-12-30). Its own words are the last words of the call in each way it is parsed."""
    start = len(call.argv) - len(git_command.arguments)
    hidden = call.dynamic_words | call.uncounted_words

    return call.dynamic_name or call.unknown_arguments or any(start <= index < start + options_end for index in hidden)


def read_commit_options(stop: CommitStop, arguments: list[str]) -> CommitReading:
    """Read a call's options up to its end of options, skipping words that are an option's value; the first option
    the guard does not know ends the reading, since the words after it may be its value."""
    choice_options = {option: (choice, value) for option, choice, value in stop.choices}
    reading = CommitReading(dict(stop.defaults), len(arguments))
    words = iter(enumerate(arguments))

    for index, argument in words:
        name = argument.partition(OPTION_VALUE_SEPARATOR)[0]
        choice = choice_options.get(argument) or (choice_options.get(name) if name in stop.valued_choices else None)
        is_option = argument.startswith(OPTION_PREFIX) and argument != OPTION_PREFIX

        if argument in OPTION_ENDS:
            reading.options_end = index
            break
        elif choice:
            reading.choices[choice[0]] = choice[1]
        elif argument in stop.resuming:
            reading.resumes = True
        elif argument in stop.value_options:
            next(words, None)
        elif is_option and not is_known_option(stop, argument):
            reading.unread_option = argument
            break
    return reading


def is_known_option(stop: CommitStop, argument: str) -> bool:
    """An option that changes nothing here: a flag, an option whose value follows `=` or is attached to a short
    name, or one whose value can only be attached."""
    name, separator, _ = argument.partition(OPTION_VALUE_SEPARATOR)
    short_name = "" if argument.startswith(LONG_OPTION_PREFIX) else argument[:SHORT_OPTION_LENGTH]
    has_attached_value = bool(short_name) and len(argument) > SHORT_OPTION_LENGTH
    is_value_option = (bool(separator) and name in stop.value_options) or (
        has_attached_value and short_name in stop.value_options
    )
    is_attached_option = name in stop.attached_options or short_name in stop.attached_options

    return argument in stop.flags or is_value_option or is_attached_option


def stops_before_commit(stop: CommitStop, reading: CommitReading) -> bool:
    chosen = set(reading.choices.items())

    return not reading.resumes and any(choices <= chosen for choices in stop.stops)


@dataclass
class SettingsWrite:
    """A shell write of text the hook knows whose places, links resolved, are all Git settings files."""

    call: CommandCall
    paths: list[str]


@dataclass
class PracticeLine:
    """Whether a line works only in throwaway practice repositories, judged once for the checks that ask it."""

    calls: list[CommandCall]
    git_commands: list[tuple[CommandCall, GitCommand]]
    session_id: str | None

    @functools.cached_property
    def settings_writes(self) -> list[SettingsWrite]:
        printing = [call for call in self.calls if is_known_printing(call)]
        writes = [SettingsWrite(call, list_placed_writes(call)) for call in printing]

        return [write for write in writes if write.paths and all(map(is_settings_file_path, write.paths))]

    @functools.cached_property
    def refusal(self) -> str | None:
        return find_practice_refusal(self)

    @functools.cached_property
    def commit_making_refusal(self) -> str | None:
        return find_practice_refusal(self, PRACTICE_COMMIT_MAKING_SUBCOMMANDS)


def find_practice_refusal(practice: PracticeLine, steps: frozenset[str] = PRACTICE_GIT_SUBCOMMANDS) -> str | None:
    """Why a line is no practice line, or None when it is one: no variable but the author, committer, time zone, and
    language ones on the line, and no repository one in the session; nothing on the line that may make or move a link
    (`may_make_links`), whose target the hook cannot resolve before the line runs, or may make, change, or fill a
    repository or its Git folder before the commit, links that exist resolved (a `git init` included, since a
    template may copy another repository into it); git calls that only stage, commit, set a plain setting, or read
    (`is_practice_step`), each a plain call of the installed git (`is_plain_git_call`) with no setting beyond the
    practice ones; settings writes that leave only those (`are_practice_settings_writes`); and each git call run in
    a practice repository Git itself finds (`is_practice_git_command`), with no write to another Git settings file;
    reviews of the code and plan, 2026-12-29 and 12-30."""
    calls = practice.calls
    git_commands = practice.git_commands
    written = [write.call for write in practice.settings_writes]
    settings_roots = [find_settings_root(path) for write in practice.settings_writes for path in write.paths]
    folders = [git_command.work_dir for _, git_command in git_commands] + settings_roots
    others = [call for call in calls if call not in written]
    refused_steps = [
        git_command for call, git_command in git_commands if not is_practice_step(call, git_command, steps)
    ]
    unplain_steps = [
        git_command
        for call, git_command in git_commands
        if not is_plain_git_call(call, git_command, PLAIN_CALL_VARIABLES)
    ]
    sets_settings = any(sets_other_settings(git_command) for _, git_command in git_commands)
    writes_other_settings = any(call not in written for call in list_git_config_file_writes(calls))

    if len(add_inner_calls(calls).calls) > len(calls):
        return PRACTICE_INNER_CALLS
    elif has_session_repository_variable() or any(map(sets_git_variables, calls)):
        return PRACTICE_VARIABLES_REFUSAL
    elif any(map(may_make_links, calls)) or may_change_repositories(others, folders):
        return PRACTICE_REPOSITORY_CHANGE
    elif refused_steps:
        return PRACTICE_STEP_REFUSAL.format(subcommand=refused_steps[0].subcommand)
    elif unplain_steps:
        return PRACTICE_PLAIN_REFUSAL.format(subcommand=unplain_steps[0].subcommand)
    elif sets_settings or writes_other_settings or not are_practice_settings_writes(practice):
        return PRACTICE_SETTING_CHANGE
    else:
        return find_outside_refusal(practice)


def find_outside_refusal(practice: PracticeLine) -> str | None:
    """Why a git call of the line runs outside a practice repository, asked last since it reads Git for each call."""
    outside = next(
        (
            git_command
            for _, git_command in practice.git_commands
            if not is_practice_git_command(git_command, practice.session_id)
        ),
        None,
    )

    return PRACTICE_OUTSIDE.format(folder=outside.work_dir) if outside else None


def is_practice_step(call: CommandCall, git_command: GitCommand, steps: frozenset[str]) -> bool:
    """A git call whose subcommand is one of `steps` (staging and committing, and for the commit-making check also a
    merge, pick, revert, am, or rebase), sets one setting by name and value, or only reads without reaching a remote
    (`REMOTE_READING_GIT_SUBCOMMANDS`), so no step on the line can remove or move what makes the folder a repository,
    as `git update-ref -d HEAD` does, or run a program, as a fetch from `<name>::` runs `git-remote-<name>`
    (reviews of the code, 2026-12-30)."""
    arguments = git_command.arguments
    sets_one_setting = (
        git_command.subcommand == GIT_CONFIG_SUBCOMMAND
        and len(arguments) == PLAIN_SETTING_WORD_COUNT
        and not any(argument.startswith(OPTION_PREFIX) for argument in arguments)
    )
    is_local_reading = is_reading_call(call) and git_command.subcommand not in REMOTE_READING_GIT_SUBCOMMANDS

    return git_command.subcommand in steps or sets_one_setting or is_local_reading


def is_practice_git_command(git_command: GitCommand, session_id: str | None) -> bool:
    """A git call whose folder is known, given no option that moves its repository, whose repository, as Git finds it
    from that folder with links resolved, is a practice repository."""
    root = find_git_repository(git_command.work_dir) if git_command.work_dir else None

    return root is not None and not git_command.moves_repository() and is_practice_repository(root, session_id)


def is_practice_repository(root: Path, session_id: str | None) -> bool:
    """A repository in one of the session's own temporary folders whose Git folder is its own
    (`is_session_scratch_repository`), with no worktree
    settings file Git may read beside its settings, whose settings are all practice ones (`is_practice_setting`),
    which holds no hook, and which holds no repository of its own inside (`holds_nested_repositories`), so nothing
    in it leads to a repository of the user's or GitHub, or runs code the line does not show (decision 2026-12-27:
    `연습용 저장소는 예야`); settings or files Git cannot read count as other ones."""
    git_folder = root / GIT_DIRECTORY_NAME

    try:
        is_own = is_session_scratch_repository(root, session_id) and not os.path.lexists(
            git_folder / WORKTREE_SETTINGS_FILE_NAME
        )
        names = list_setting_names(git_folder / GIT_SETTINGS_FILE_NAME) if is_own else None
        is_practice = names is not None and all(map(is_practice_setting, names)) and not has_active_hooks(root)

        return is_practice and not holds_nested_repositories(root)
    except GitReadError:
        return False


def sets_other_settings(git_command: GitCommand) -> bool:
    """A git call that gives a setting other than the practice ones with `-c`, any setting with `--config-env`, or
    writes one with `git config`, which may also open an editor on any."""
    changes = list_git_config_changes(git_command.arguments) if git_command.subcommand == GIT_CONFIG_SUBCOMMAND else []

    return (
        gives_config_environment(git_command)
        or not all(map(is_practice_setting, git_command.config_values))
        or any(change.name is None or not is_practice_setting(change.name) for change in changes)
    )


def sets_git_variables(call: CommandCall) -> bool:
    """A call that sets `HOME` or `XDG_CONFIG_HOME`, where Git finds its own settings, or a Git variable other than the
    author and committer ones, which may point Git at other repositories, objects, settings, or programs."""
    names = {*call.list_set_variables(), *call.shell_changes}
    other_names = names - PLAIN_CALL_VARIABLES

    return any(names & GIT_CONFIG_LOCATION_VARIABLES) or any(
        name.startswith(GIT_VARIABLE_PREFIX) for name in other_names
    )


def is_practice_setting(name: str) -> bool:
    """A setting `git init` writes, the author, the default branch, or commit signing: an allowlist, since every
    review found another setting that makes Git run a program, as `gpg.ssh.defaultKeyCommand` and
    `interactive.diffFilter` do (review of the code, 2026-12-30)."""
    return name.casefold() in PRACTICE_SETTING_NAMES


def find_unread_code_reasons(calls: list[CommandCall]) -> list[str]:
    """Refuse shell code the hook cannot read before it runs, as from a variable, a pipe whose text it cannot work out,
    or a file the line changes in ways it cannot follow, since that code could commit or push past every check. A
    value read again as math gets a reason that shows how to keep only its digits (plan-parser-math-values,
    2026-12-05), and an unquoted ( ) group one that shows how to quote the parentheses (follow-up of 2026-12-22)."""
    return [describe_call(_choose_unread_code_reason(call), call) for call in calls if call.runs_unread_code]


def _choose_unread_code_reason(call: CommandCall) -> str:
    if call.rereads_unknown_value:
        return UNREAD_MATH_REASON
    elif call.runs_qualifier_code:
        return QUALIFIER_CODE_REASON
    else:
        return UNREAD_CODE_REASON


def find_hidden_subcommand_reasons(calls: list[CommandCall]) -> list[str]:
    return [describe_call(HIDDEN_SUBCOMMAND_REASON, call) for call in calls if has_hidden_git_subcommand(call)]


def has_hidden_git_subcommand(call: CommandCall) -> bool:
    """A subcommand known only when the line runs: a word the line does not set, words `xargs` or a wrapper adds
    after a git with no subcommand, or the first word after a program that is itself hidden. That last one counts only
    in the line itself and only when the program's own name is hidden too: a script on disk runs its own arguments,
    which the hook does not read, and launchers such as Orca's and Paseo's run `"$APP" "$@"` on every call. A git with
    no written subcommand after a word that may stand for several words hides it too, as `git -C "${(z)x}"`
    does when the value holds `. commit` (check of the code, 2026-12-22)."""
    name = os.path.basename(call.argv[0]) if call.argv else ""
    git_command = parse_git_command(call.argv, call.cwd)
    hides_program = call.dynamic_name and not call.is_from_script_file and not has_written_name(call.argv[0])
    hidden_program = parse_git_command([GIT_PROGRAM, *call.argv[1:]], call.cwd) if hides_program else None
    is_hidden = git_command is not None and call.is_dynamic_word(git_command.subcommand_index)
    is_appended = name in GIT_EXECUTABLES and git_command is None and call.unknown_arguments
    hides_both = hidden_program is not None and call.is_dynamic_word(hidden_program.subcommand_index)
    hides_behind_folder = git_command is None and may_move_git_subcommand(call)

    return is_hidden or is_appended or hides_both or hides_behind_folder


def find_moved_subcommand_reasons(calls: list[CommandCall]) -> list[str]:
    """A git call with a word that may stand for several words before a written subcommand, as in `for r in …; do
    git -C $r push; done` or `git -C "${(z)x}" status`: the words it brings may come before that subcommand and
    replace it, so the call asks rather than being read by the subcommand written (check of the code, 2026-12-22).
    One with no written subcommand is refused as hidden instead."""
    return [
        label_ask([AskTest.UNJUDGED], describe_call(MOVED_SUBCOMMAND_REASON, call))
        for call in calls
        if may_move_git_subcommand(call) and parse_git_command(call.argv, call.cwd) is not None
    ]


def has_written_name(program: str) -> bool:
    """Whether a program's own name, after its last `/`, is written out, as in `"$VENV/bin/pip"`."""
    _, separator, name = program.rpartition("/")

    return bool(separator) and UNKNOWN_TEXT_START not in name


def find_push_route_reasons(
    calls: list[CommandCall],
    git_commands: list[tuple[CommandCall, GitCommand]],
    practice: PracticeLine,
) -> list[str]:
    """Ask before a push to another system, and before a change to where a remote's pushes go or a shell write to a Git
    settings file on a line that does not push, since a later push names the remote alone; a line that also pushes is
    refused by find_bypassing_push_reasons."""
    has_push = has_line_push(git_commands)
    foreign = [call for call, git_command in git_commands if is_foreign_push(git_command)]
    rerouting = [] if has_push else [call for call, git_command in git_commands if is_push_route_change(git_command)]
    practice_writes = find_practice_settings_writes(practice)
    editing = [
        call
        for call in ([] if has_push else list_git_config_file_writes(calls))
        if call not in rerouting and call not in practice_writes
    ]
    file_write_reasons = [describe_call(GIT_CONFIG_FILE_WRITE_REASON, call) for call in editing]

    return [
        *(label_ask([AskTest.OUTSIDE], describe_call(FOREIGN_PUSH_REASON, call)) for call in foreign),
        *(label_ask([AskTest.OUTSIDE], describe_call(REMOTE_ADDRESS_REASON, call)) for call in rerouting),
        *(label_ask(GIT_CONFIG_FILE_WRITE_TESTS, reason) for reason in file_write_reasons),
    ]


def find_bypassing_push_reasons(
    calls: list[CommandCall],
    git_commands: list[tuple[CommandCall, GitCommand]],
) -> list[str]:
    """Refuse a push that skips git push, and a settings or remote change on a line that pushes, since the push check
    reads the settings before the line runs; it reads a git push's own -c options, so those count only there."""
    bypassing = [call for call, git_command in git_commands if is_bypassing_push(git_command)]
    listed_pushes = [call for call, git_command in git_commands if is_listed_push(git_command)]
    rerouting = [call for call, git_command in git_commands if is_push_route_change(git_command)]
    configuring = [call for call in list_configuring_calls(calls, git_commands) if call not in listed_pushes]
    changes = [*configuring, *(call for call in rerouting if call not in configuring)]
    changing = changes if has_line_push(git_commands) else []

    return [
        *(describe_call(BYPASSING_PUSH_REASON, call) for call in bypassing),
        *(describe_call(SETTINGS_LINE_PUSH_REASON, call) for call in changing),
    ]


def find_unread_push_reasons(git_commands: list[tuple[CommandCall, GitCommand]]) -> list[str]:
    """Refuse a push the guard cannot read and say how to write it out, since the ask tests judge only what is known
    (decision 2026-12-20); the rewritten push is judged again."""
    return [
        describe_call(UNREAD_PUSH_REASON, call)
        for call, git_command in git_commands
        if is_listed_push(git_command) and not (git_command.work_dir and call.knows_every_word())
    ]


def is_bypassing_push(git_command: GitCommand) -> bool:
    """A push that skips `git push`: the plumbing commands and a remote helper run by hand."""
    subcommand = git_command.subcommand

    return subcommand in LOW_LEVEL_PUSH_SUBCOMMANDS or subcommand.startswith(REMOTE_HELPER_PREFIX)


def is_foreign_push(git_command: GitCommand) -> bool:
    """A bridge that sends commits to another system, which git push cannot replace."""
    foreign_action = FOREIGN_PUSH_ACTIONS.get(git_command.subcommand)

    return foreign_action is not None and foreign_action in git_command.arguments


def is_line_push(git_command: GitCommand) -> bool:
    return is_listed_push(git_command) or is_bypassing_push(git_command) or is_foreign_push(git_command)


def has_line_push(git_commands: list[tuple[CommandCall, GitCommand]]) -> bool:
    return any(is_line_push(git_command) for _, git_command in git_commands)


def is_listed_push(git_command: GitCommand) -> bool:
    return is_real_push(git_command, list_push_flags(git_command.arguments))


def list_configuring_calls(
    calls: list[CommandCall],
    git_commands: list[tuple[CommandCall, GitCommand]],
) -> list[CommandCall]:
    """Calls that change Git settings: a `git config` write, a setting given with `-c` or `--config-env`, or a
    shell write to a Git settings file. Settings given through variables count in the push check itself."""
    writing = [call for call, git_command in git_commands if changes_git_settings(git_command)]
    editing = list_git_config_file_writes(calls)

    return [*writing, *(call for call in editing if not any(call is other for other in writing))]


def find_practice_settings_writes(practice: PracticeLine) -> list[CommandCall]:
    """The shell writes to Git settings files that need no ask: those of a practice line (`find_practice_refusal`),
    which each go once to a practice repository's own settings file and leave only practice settings there
    (`are_practice_settings_writes`); a remote written by hand would send a later push on, which `git remote add`
    asks about (decision 2026-12-27: `연습용 저장소는 예야`; GitHub-linked ones stay asked)."""
    is_line_practice = bool(practice.settings_writes) and practice.refusal is None

    return [write.call for write in practice.settings_writes] if is_line_practice else []


def is_known_printing(call: CommandCall) -> bool:
    """An `echo` or `printf` whose printed text the hook knows before the line runs (`read_printed_text`), with no
    words `xargs` adds."""
    return not call.appends_words and read_printed_text(call) is not None


def is_settings_file_path(path: str) -> bool:
    return Path(path).parts[-2:] == (GIT_DIRECTORY_NAME, GIT_SETTINGS_FILE_NAME)


def list_placed_writes(call: CommandCall) -> list[str]:
    """Where a call writes, links resolved, so a link an earlier call made cannot hide a write into a Git folder or
    give one file two spellings (review of the code, 2026-12-30); a place relative to a folder known only when the
    line runs stays as written, which no practice check accepts."""
    places = [join_folder(call.cwd, path) for path in call.list_changed_files()]

    return [os.path.realpath(place) if os.path.isabs(place) else place for place in places]


def find_settings_root(path: str) -> str:
    """The repository folder whose `.git/config` a path names."""
    return str(Path(path).parent.parent)


def are_practice_settings_writes(practice: PracticeLine) -> bool:
    """Whether each settings write goes to a file, links resolved, that no other write on the line names, since a
    setting can be written in pieces under two spellings of one path (review of the code, 2026-12-30), and leaves
    only practice settings there (`leaves_practice_settings`)."""
    writes = practice.settings_writes
    paths = [path for write in writes for path in write.paths]

    return all(
        paths.count(path) == 1 and leaves_practice_settings(path, write.call, practice.session_id)
        for write in writes
        for path in write.paths
    )


def leaves_practice_settings(path: str, call: CommandCall, session_id: str | None) -> bool:
    """Whether a practice repository's `.git/config`, an ordinary file with one name or not there yet, so the write
    cannot reach another repository's settings through a hard link, still holds only practice settings after the
    write, read by Git from the text it would hold whether the write appends or replaces."""
    try:
        is_own_file = is_single_plain_file(path)
    except FileNotFoundError:
        current = ""
        is_own_file = True
    else:
        current = Path(path).read_text(encoding=SETTINGS_ENCODING, errors=REPLACE_ERRORS) if is_own_file else ""
    text = read_printed_text(call) or ""

    return (
        is_own_file
        and is_practice_repository(Path(find_settings_root(path)), session_id)
        and all(reads_as_practice_settings(start + text) for start in (current, ""))
    )


def reads_as_practice_settings(text: str) -> bool:
    try:
        names = list_text_setting_names(text)
    except GitReadError:
        return False
    else:
        return all(map(is_practice_setting, names))


def list_git_config_file_writes(calls: list[CommandCall]) -> list[CommandCall]:
    """Calls that write or replace a Git settings file, copies and moves included, read from the folder each runs in
    (code review, 2026-12-22)."""
    return [
        call for call in calls if any(is_git_config_file(path, call.cwd) for path in call.list_changed_files())
    ]


def changes_git_settings(git_command: GitCommand) -> bool:
    """A `git config` write, settings from the environment, or a `-c` setting other than how Git prints: a `-c` lasts
    only for its own call, so only one that may run a program, such as `core.pager` or `core.fsmonitor`, can change
    the settings a later push reads (follow-up of 2026-12-07, after `git -c core.quotepath=false status` beside a push
    was refused as a settings change)."""
    is_config_write = git_command.subcommand == GIT_CONFIG_SUBCOMMAND and bool(
        list_git_config_changes(git_command.arguments),
    )
    has_config_option = CONFIG_OPTION in git_command.global_options
    gives_program_settings = has_config_option and not gives_only_display_settings(git_command)
    gives_settings = gives_program_settings or gives_config_environment(git_command)

    return is_config_write or gives_settings


def is_git_config_file(path: str, folder: str | None) -> bool:
    """A Git settings file, or a `.git` folder a copy or move may put one into, as `cp x .git/` does (code review,
    2026-12-22)."""
    expanded = os.path.expanduser(path)
    placed = os.path.join(folder, expanded) if folder else expanded
    normalized = f"/{os.path.normpath(placed).casefold()}"

    return normalized.endswith(GIT_CONFIG_FILE_SUFFIXES) or normalized.endswith(GIT_FOLDER_SUFFIX)


def find_moved_config_reasons(
    calls: list[CommandCall],
    git_commands: list[tuple[CommandCall, GitCommand]],
) -> list[str]:
    """Refuse a subcommand Git does not have, which runs an alias, when the line moves Git's settings or writes them by
    hand, since the alias the expansion read may not be the one that runs; a plain `git config alias.x` write is
    followed by the expansion itself."""
    moves_settings = moves_git_settings(calls) or bool(list_git_config_file_writes(calls))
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
    """The gh writes of the line that ask, as `is_asked_github_write` judges each, the gh calls ssh runs on another
    machine and a package runner starts included (plan-guard-misreads-3, 2026-12-21, after `ssh host 'gh repo delete
    o/r --yes'` passed); a re-run is judged by this machine's workflow files, so only a local one may pass."""
    inner_calls = add_inner_calls(calls).calls
    moves_settings = moves_gh_settings(inner_calls)
    line = read_gh_line(inner_calls)
    reruns = {id(item.call): item.judgment for item in judge_rerun_calls(command, calls, os.environ)}
    writing = [
        call
        for call in inner_calls
        if is_asked_github_write(call, inner_calls, moves_settings, line, reruns.get(id(call)))
    ]
    handed = [
        label_ask([AskTest.UNJUDGED], describe_call(GH_HANDED_REASON, call))
        for call in inner_calls
        if hands_gh_over(call, inner_calls)
    ]

    return [*(describe_github_write(call, line, reruns.get(id(call))) for call in writing), *handed]


def is_asked_github_write(
    call: CommandCall,
    calls: list[CommandCall],
    moves_settings: bool,
    line: GhLine,
    judgment: RerunJudgment | None,
) -> bool:
    """A gh write outside the pull-request flow, or one of its writes that names another owner's repository (decision
    2026-12-06: `남의 저장소는 그대로 묻음`). The pull-request writes of `GH_OWN_PULL_REQUEST_WRITES` pass in the user's
    own repository as `is_own_pull_request_write` reads them, on a line that leaves gh's settings as the hook reads
    them (decision 2026-12-22: `깃허브 관련해서도 필요한건 진행할수 았도록`). Help on this computer writes nothing, so it does
    not ask whatever repository it names, as in the bypass guard (30-day replay, 2026-12-22, after `gh pr ready --help`
    asked where the folder was gone). The merge check already refuses or asks before a merge, so a merge is not asked
    about twice; a re-run the workflow judge allows passes, since the user decided a re-run that cannot deploy needs
    no question (2026-12-01). On another machine the account and the repository gh picks are unknown, so a write the
    pull-request flow allows here asks there, and so does a merge, which the merge check reads only here
    (plan-guard-misreads-3, 2026-12-21). gh's settings there, its aliases included, are that machine's, so a call
    there is read as if the line had moved them (review of the code, 2026-12-21, after `ssh host 'gh pv'` passed on
    this Mac's alias)."""
    is_remote_call = is_remote(call)
    has_unknown_settings = moves_settings or is_remote_call
    trusts_line = not has_unknown_settings and may_trust_gh_help(call, calls)
    is_merge = is_pull_request_merge(call)
    is_own_write = not has_unknown_settings and is_own_pull_request_write(
        call, os.environ, line.moves_repository, line.changes_gh(), line.trusts_literal_text
    )
    is_local_help = not is_remote_call and is_gh_help_call(call, trusts_line)
    moves_target = line.moves_repository or is_remote_call
    writes = (
        (is_github_write(call, has_unknown_settings, trusts_line) and not is_own_write)
        or (not is_local_help and writes_other_repository(call, os.environ, moves_target))
        or (is_merge and is_remote_call)
    )

    return writes and (is_remote_call or not is_merge) and not is_allowed_rerun(judgment, has_unknown_settings)


def is_allowed_rerun(judgment: RerunJudgment | None, moves_settings: bool) -> bool:
    return judgment is not None and judgment.allowed and not moves_settings


def describe_github_write(call: CommandCall, line: GhLine, judgment: RerunJudgment | None) -> str:
    reaches_other = writes_other_repository(call, os.environ, line.moves_repository or is_remote(call))
    tests = list_github_write_tests(call, reaches_other, line.trusts_literal_text)
    reason = label_ask(tests, describe_call(GITHUB_WRITE_REASON, call))

    if judgment is None or judgment.allowed:
        return reason
    else:
        return f"{reason}\n{describe_refusal(judgment)}"


def list_github_write_tests(call: CommandCall, reaches_other: bool, trusts_literal_text: bool) -> list[AskTest]:
    """The ask tests a gh write's question names: a pull-request write that deletes a comment, rewrites the branch, or
    deletes the checked-out branch is hard to undo, the last also interrupting the checkout in use, and one whose
    options cannot be read is unjudged, whatever repository its unread words may name; a write to another owner's
    repository, and any other gh write, reaches outside (decision 2026-12-20, review of the code 2026-12-22)."""
    risks = list_pull_request_write_risks(call, trusts_literal_text)
    tests = [test for risk in PullRequestWriteRisk if risk in risks for test in _PULL_REQUEST_RISK_TESTS[risk]]
    is_unread = PullRequestWriteRisk.UNREAD in risks

    return [*tests, AskTest.OUTSIDE] if (reaches_other and not is_unread) or not tests else tests


def moves_gh_settings(calls: list[CommandCall]) -> bool:
    """Whether the line points gh at other settings or writes, copies, or moves its settings file, so the aliases the
    expansion read may not be the ones that run."""
    names = {name for call in calls for name, _ in list_call_assignments(call)}
    writes_settings = any(is_gh_settings_file(path) for call in calls for path in call.list_changed_files())

    return bool(names & set(GH_CONFIG_VARIABLES)) or writes_settings


def is_github_write(call: CommandCall, moves_settings: bool, trusts_line: bool) -> bool:
    """A gh call that changes a repository on GitHub directly, or may: see `reads_github_write`. Each way gh may
    read its command words counts; help counts as reading, an unknown word's too, and listening to the user's own pull
    request passes, where the line lets gh's lookup and settings be read first (`trusts_line`, `may_trust_gh_help`)."""
    is_gh = bool(call.argv) and os.path.basename(call.argv[0]).casefold() in GH_EXECUTABLES
    is_help = is_gh_help_call(call, trusts_line)
    readings = list_gh_command_readings(call.argv) if is_gh and not is_help else []

    return any(reads_github_write(call, reading, moves_settings, trusts_line) for reading in readings)


def reads_github_write(call: CommandCall, reading: list[int], moves_settings: bool, trusts_line: bool) -> bool:
    """A writing API request, one of gh's own commands outside the list known to only read or to write what the
    pull-request flow writes, a command word known only when it runs, or a word that is neither gh's own command nor
    an alias gh is known to have, such as an extension. The merge check judges `gh pr merge` itself. Words that stop
    at gh, `gh api`, or a group while words the guard cannot read follow, as `xargs gh auth` and `xargs gh api` add,
    hide the command (follow-up of 2026-12-22; review of the code, 2026-12-27)."""
    words = [call.argv[index] for index in reading]
    is_api = words[:1] == [GH_API_COMMAND]
    is_cut = call.unknown_arguments and (is_api or not words or (len(words) == 1 and (words[0],) in GH_SUBCOMMANDS))
    hides_command = is_cut or any(call.is_dynamic_word(index) for index in (reading[:1] if is_api else reading))
    is_own_command = not words or words[0] in GH_BUILTIN_COMMANDS
    is_unknown = not is_own_command and (moves_settings or read_gh_alias(words[0]) is None)

    if is_api:
        return hides_command or is_writing_api_call(call, call.argv[reading[0] + 1 :])
    else:
        return hides_command or (is_own_command and not is_allowed_own_command(call, words, trusts_line)) or is_unknown


def is_allowed_own_command(call: CommandCall, words: list[str], trusts_line: bool) -> bool:
    return is_allowed_gh_command(words) or (trusts_line and listens_to_own_repository(call, os.environ))


def is_allowed_gh_command(words: list[str]) -> bool:
    """gh alone prints help; anything else must be a command the shared table lets the shell guard run, read by the
    words as written, so an alias such as `cs` asks (follow-up of 2026-12-27). `gh pr merge` passes here, since the
    merge check judges it."""
    return not words or words == GH_PULL_REQUEST_MERGE or is_passed_gh_command(tuple(words), GhGuard.SHELL)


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
    names_location = git_command.moves_repository() or has_git_location_variable()
    is_repository = find_repository_root(Path(work_dir)) is not None or names_location
    root = run_git_output([*base, "rev-parse", "--show-toplevel"]).strip() if is_repository else ""
    programs_off = [*NO_FILE_MONITOR_OPTIONS, *list_filter_off_options(base)] if root else []
    output = run_git_output([*base, *programs_off, *status]) if root else ""

    return root, parse_status_paths(output, add_arguments)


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
    """The dialogs' reasons; telling lines apart takes at most INCLUDE_JUDGMENT_SECONDS for all files of all calls
    together, after which a file's every change is listed, so the guard answers within its hook's 30-second limit."""
    reasons: list[str] = []

    with limit_judgment_time(INCLUDE_JUDGMENT_SECONDS):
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

    reason = INCLUDE_UNRECORDED_REASON.format(
        lines=listing,
        command=show_command(call),
        korean_origin=show_korean_origin(call),
    )

    return label_ask([AskTest.INTERRUPTS], reason)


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

    reason = ADOPTION_REASON.format(
        sender=shown,
        files=", ".join(files),
        state=state,
        command=show_command(call),
        korean_origin=show_korean_origin(call),
    )

    return label_ask([AskTest.INTERRUPTS], reason)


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
    """The variables a call sets with their values: before its program, through `export` or a task runner, and in the
    shell through math, a `${name:=value}`, or a zsh builtin, whose values only the run knows
    (plan-command-reading-tighten, 2026-12-27)."""
    name = os.path.basename(call.argv[0]) if call.argv else ""
    changed = [
        (variable, DYNAMIC_PLACEHOLDER) for variable in sorted(call.shell_changes) if variable != NAME_REFERENCE_KEY
    ]

    return call.assignments + list_command_assignments(name, call.argv[1:]) + changed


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
) -> list[PushRisk]:
    """A push the guard cannot read is refused by find_unread_push_reasons, so only its option risks count here."""
    positionals = list_positionals(git_command.arguments, PUSH_OPTIONS_WITH_ARGUMENT)
    names = ", ".join(environment_names)
    overrides = sorted(key for key in git_command.config_values if REMOTE_ADDRESS_KEY_PATTERN.match(key))
    risks = [
        *find_push_option_risks(flags, positionals[1:]),
        *([GIT_ENVIRONMENT_PUSH_RISK.fill(names=names)] if environment_names else []),
        *([REMOTE_ADDRESS_PUSH_RISK.fill(names=", ".join(overrides))] if overrides else []),
    ]
    work_dir = git_command.work_dir

    if work_dir and call.knows_every_word():
        return [*risks, *find_target_push_risks(git_command, work_dir, positionals)]
    else:
        return risks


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


def find_push_option_risks(flags: set[str], refspecs: list[str]) -> list[PushRisk]:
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
        (bool(other_options), OTHER_OPTION_PUSH_RISK.fill(options=", ".join(other_options))),
    ]

    return [risk for applies, risk in risks if applies]


def find_target_push_risks(git_command: GitCommand, work_dir: str, positionals: list[str]) -> list[PushRisk]:
    """Git answers 1 for a detached HEAD, which is no branch rather than a failure."""
    branch = read_git_output(git_command, work_dir, CURRENT_BRANCH_ARGUMENTS, NO_CURRENT_BRANCH_EXIT_CODES).strip()

    if branch:
        return find_branch_push_risks(git_command, work_dir, branch, positionals)
    else:
        return [DETACHED_PUSH_RISK]


def find_branch_push_risks(
    git_command: GitCommand,
    work_dir: str,
    branch: str,
    positionals: list[str],
) -> list[PushRisk]:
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
    push_default_risk = (
        MATCHING_PUSH_DEFAULT_RISK
        if push_default == MATCHING_PUSH_DEFAULT
        else PUSH_DEFAULT_RISK.fill(value=push_default)
    )
    risks = [
        (target != remote, OTHER_REMOTE_PUSH_RISK.fill(remote=target, expected=remote)),
        (bool(other_refspecs), OTHER_REF_PUSH_RISK.fill(refs=", ".join(other_refspecs))),
        (not refspecs and push_default not in ROUTINE_PUSH_DEFAULTS, push_default_risk),
        (not refspecs and pushes_other_upstream, OTHER_UPSTREAM_PUSH_RISK.fill(merge=merge)),
        (bool(configured_refspecs), CONFIGURED_REFSPEC_PUSH_RISK.fill(remote=target)),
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


def describe_push(call: CommandCall, risks: list[PushRisk]) -> str:
    unique_risks = RISK_SEPARATOR.join(dict.fromkeys(risk.text for risk in risks))
    reason = PUSH_REASON.format(risks=unique_risks, command=show_command(call), korean_origin=show_korean_origin(call))

    return label_ask([risk.test for risk in risks], reason)


def label_ask(tests: Iterable[AskTest], reason: str) -> str:
    """Each question's first line names the tests that make it the user's (decision 2026-12-20)."""
    names = ASK_TEST_SEPARATOR.join(dict.fromkeys(test.value for test in tests))

    if names:
        return ASK_TEST_LINE.format(tests=names) + reason
    else:
        raise ValueError("a question must name at least one ask test")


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
            reasons.append(label_ask([AskTest.OUTSIDE], reason))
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
    is_claude_agent = any(is_claude_agent_id(value) for value in find_option_values(call.argv[1:], ORCA_AGENT_OPTIONS))

    if is_any_orca_command(subcommands, ORCA_BRIEFED_STARTS) and is_claude_agent:
        return find_brief_reason(call, session_id)
    elif is_any_orca_command(subcommands, ORCA_UNCHECKED_STARTS) and is_claude_agent:
        return describe_call(UNCHECKED_START_REASON, call)
    elif is_any_orca_command(subcommands, frozenset({ORCA_TERMINAL_CREATE})) and starts_claude_conversation(call):
        return describe_call(TERMINAL_START_REASON, call)
    else:
        return None


def find_reopen_option_reasons(calls: list[CommandCall], permission_mode: str | None) -> list[str]:
    """A conversation reopened in an Orca terminal by hand runs with the options the line gives, so a reopening that
    leaves out --model or --effort, or, from a session in permission bypass mode, the bypass switch, is refused and
    pointed to tab-revive.py reopen (follow-up of 2026-12-11: a tab reopened without the switch ran in auto mode).
    A session not in bypass mode is not asked to widen its tab's permissions; Codex always reports the default mode."""
    reasons = []

    for call in calls:
        options = find_reopen_options(call)
        missing = options.list_missing(permission_mode == BYPASS_MODE) if options is not None else []

        if missing:
            reasons.append(describe_call(REOPEN_OPTIONS_REASON, call, missing=", ".join(missing)))
    return reasons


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
    handed = [
        describe_call(CODEX_HANDED_REASON, call) for call in expanded.calls if hands_codex_over(call, expanded.calls)
    ]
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
    name = os.path.basename(call.argv[0]).casefold() if call.argv else ""
    readings = list_gh_command_readings(call.argv) if name in GH_EXECUTABLES and not is_gh_help_call(call) else []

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
    text = show_call_words(call)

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
