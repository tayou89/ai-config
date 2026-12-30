#!/usr/bin/env python3
"""Hook that keeps each folder of a worktree repository to its one writer.

A repository whose .agent-workflow.json names a worktree mode gives every
writing task its own worktree and branch, because sessions that wrote in
one shared folder mixed each other's changes (user decision, 2026-11-13).
Rules alone left sessions writing in the original folder, so before a tool
call (PreToolUse) this hook refuses there:

  - Edit, Write, and NotebookEdit of a file Git does not ignore
  - shell redirections, `tee`, in-place `sed` or `perl`, and file commands
    (`rm`, `mv`, `touch`, `mkdir`, the destination of `cp` or `ln`) on such a file
  - Git commands that change the working tree, the index, or HEAD there,
    and the commit wrapper run there

Reads, `git fetch`, and `git worktree add` pass, so resident sessions can
read there and start worktrees from it. Files Git ignores, such as
claude-plans/, stay writable, since plans must outlive a task's worktree.
In any folder of such a repository it also refuses `git worktree remove`
and `git worktree move`, which skip the preservation checks of
worktree-cleanup.py.

Each linked worktree, in any repository, has one owner session
(folder_owner.py), so the commit wrapper never has to guess whose changes
are whose there (user decision, 2026-11-18). This hook records the owner
after `git worktree add` or EnterWorktree (PostToolUse) and when a session
starts in a worktree the desktop app made for it (SessionStart). Before a
call, a session that does not own a worktree may only read there: a call
that writes there, or whose program is not a known reader and runs there or
names a path there, is refused while the owner is open or its state is
unknown, and so is a command this hook cannot follow that names such a
folder. Codex counts as a reader only with a read-only sandbox. A worktree
with no owner, or whose owner the app archived, goes to the next session
that writes there; the user is asked first when it holds uncommitted
changes, and the claim is recorded once the call ran. Owner records are
written only by folder_owner.py, never by a tool call. A subagent's
EnterWorktree or ExitWorktree is refused in any repository, since either
moves its whole session's folder; it works in its own worktree by path.

What a script file or a program does inside itself is not seen, as in the
skill gate. A call the hook cannot finish judging is refused, since not
knowing must not read as safe (user decision, 2026-11-24): run_hook in
hook_failure.py answers an error before a call with FAILURE_POLICY, what it
could not read raises instead of reading as nothing there (GitReadError,
an unknown session, a command too deep to follow), and the settings entry
blocks on failure, so a crash or a timeout refuses the call too. After a
call or at session start an error only leaves an owner unrecorded, and the
folder goes to its next writer. README "Hooks" says how to recover from a
terminal when the hook itself breaks. A write approved after another
session took the folder is recorded there as a gap, which the owner's
commit asks about once; a gap the owner left there after taking it is not
asked about, since the owner's writes there pass anyway.
"""

from __future__ import annotations

import dataclasses
import functools
import glob
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from command_reading import (
    CLEANUP_SCRIPT_NAME,
    SESSION_WRITES_NAME,
    VALUE_SEPARATOR,
    WORKTREE_SUBCOMMAND,
    is_cleanup_preview,
    is_orca_rerouted,
    is_reading_call,
    is_uncertain_call,
    is_unplaced_path,
    join_folder,
    list_unseen_write_places,
    names_action,
    read_program,
)
from commit_arguments import (
    CommitArguments,
    CommitArgumentsError,
    parse_commit_arguments,
)
from dialog_relay import AGENT_ID_KEY, DialogCheck
from folder_owner import (
    CLAIM_COMMAND,
    FROM_OPTION,
    HAND_OVER_COMMAND,
    SHOW_COMMAND,
    TAKE_COMMAND,
    UNKNOWN_NAME,
    AccessKind,
    ClaimMethod,
    FolderAccess,
    FolderOwner,
    GuardGap,
    LinkedWorktree,
    OwnerState,
    SessionIdentity,
    add_gap,
    claim_folder,
    find_linked_worktree,
    is_app_worktree,
    is_protected_file,
    judge_access,
    list_asked_gaps,
    offer_gaps,
    parse_owner_command,
    read_content_mark,
    read_current_identity,
    read_gaps,
    read_identity_title,
    read_owner,
    read_owner_state,
    refresh_owner_process,
    settle_call_gaps,
    take_folder,
)
from harmless_calls import is_cache_trashing
from hook_failure import DECISION_KEY, OUTPUT_KEY, Decision, FailurePolicy, run_hook
from integration_commands import CommandError, ProcessTable, read_process_table
from orca_calls import (
    OrcaLookupError,
    OrcaTerminal,
    find_launch_folder,
    find_reopened_session,
    has_unread_messages,
    is_orca_call,
    list_path_words,
    list_stopped_terminals,
    list_terminal_holders,
    list_turn_ended_panes,
    stops_terminals,
    try_expand_command,
    writes_no_folder,
)
from path_listing import list_matching_paths
from project_rules import list_role_titles
from remote_hosts import SSH_PROGRAM, is_other_computer
from session_lineage import (
    CLAUDE_SESSION_ID_PATTERN,
    CLI_SESSION_VARIABLE,
    HOST_SESSION_VARIABLE,
    BriefLinks,
    CallReference,
    RunningSession,
    SessionRecordError,
    find_process_session,
    find_running_session,
    has_turn_ended,
    has_user_words,
    list_session_processes,
    read_call_reference,
)
from shell_command import (
    DESTINATION_WRITERS,
    EVERY_OPERAND_WRITERS,
    IN_PLACE_EDITORS,
    LONG_OPTION_PREFIX,
    MOVE_PROGRAM,
    OPTION_PREFIX,
    TEE_PROGRAM,
    CommandCall,
    GitCommand,
    expand_shell_command,
    find_literal_folder,
    find_script_index,
    parse_git_command,
)
from tool_calls import COMMAND_KEY, FILE_PATH_KEYS, SHELL_TOOLS, TERMINAL_TOOL, read_call_folder
from workflow_policy import (
    COMMONDIR_FILE,
    GIT_DIRECTORY_NAME,
    GitReadError,
    find_repository_root,
    is_original_checkout,
    is_scratch_repository,
    read_checkout_policy,
    read_original_checkout,
)

FAILURE_POLICY = FailurePolicy.blocking(
    "worktree-guard-hook",
    Decision.DENY,
    "The folder guard could not finish judging this call ({error}), so it refuses it rather than let a write reach the original checkout or another session's worktree unjudged. Retry it or split it; if every call is refused, tell the user, since the README's Hooks section (failure handling) says how to repair the guard from a terminal.",
)
_CONFIG_DIRECTORY_VARIABLE = "CLAUDE_CONFIG_DIR"
_DEFAULT_CONFIG_DIRECTORY = "~/.claude"
_DETACHED_TOOLS = frozenset({"Monitor", TERMINAL_TOOL})
_BACKGROUND_INPUT_KEY = "run_in_background"
_BACKGROUND_TASK_KEY = "backgroundTaskId"
_BACKGROUND_AMPERSAND = re.compile(r"(?<![&>|<])&(?![&>])")
_DETACHING_WORDS = re.compile(r"\b(?:nohup|setsid|disown|daemonize|screen|tmux|coproc|systemd-run)\b")
_SCHEDULING_PROGRAMS = frozenset({"at", "batch"})
_SSH_BACKGROUND_SWITCH = "f"
_CONTAINER_PROGRAMS = frozenset({"docker", "podman"})
_CONTAINER_DETACH_OPTION = "--detach"
_CONTAINER_DETACH_SWITCH = "d"
_LATER_RUNNING_ACTIONS = (
    ("orca", "agent", "launch"),
    ("orca", "automations", "run"),
    ("orca", "orchestration", "worker-start"),
    ("orca", "terminal", "create"),
    ("orca", "terminal", "send"),
    ("orca", "terminal", "split"),
    ("orca", "worktree", "create"),
)
_ENTER_WORKTREE_TOOL = "EnterWorktree"
_EXIT_WORKTREE_TOOL = "ExitWorktree"
_WORKTREE_MOVING_TOOLS = frozenset({_ENTER_WORKTREE_TOOL, _EXIT_WORKTREE_TOOL})
_EVENT_KEY = "hook_event_name"
_SESSION_KEY = "session_id"
_TOOL_NAME_KEY = "tool_name"
_TOOL_INPUT_KEY = "tool_input"
_TOOL_RESPONSE_KEY = "tool_response"
_CWD_KEY = "cwd"
_TOOL_USE_KEY = "tool_use_id"
_SESSION_ARGUMENT = "session"
_SCRIPTS_DIRECTORY = Path(__file__).resolve().parent
_TAB_REVIVE_SCRIPT_NAME = "tab-revive.py"
_TAB_REVIVE_SCRIPT = _SCRIPTS_DIRECTORY / _TAB_REVIVE_SCRIPT_NAME
_TAB_REVIVE_REOPEN = "reopen"
_TAB_REVIVE_OPTIONS_START = 2
_TAB_REVIVE_NO_BYPASS = "--no-bypass"
_TAB_REVIVE_VALUE_OPTIONS = frozenset({"--model", "--effort", "--cwd", "--worktree"})
_ENCODING = "utf-8"
_PENDING_ADDS_DIRECTORY = Path("folder-owner") / "pending-adds"
_PENDING_PATTERN = "*.json"
_PENDING_LIFETIME_SECONDS = 24 * 60 * 60
_PRE_TOOL_USE = "PreToolUse"
_POST_TOOL_USE = "PostToolUse"
_POST_TOOL_USE_FAILURE = "PostToolUseFailure"
# PostToolUseFailure follows a call that ran and failed, so it gets the same after-step as PostToolUse. Claude Code
# 2.1.337 sends neither for a call its permission step turned down, so a refused call never takes a folder;
# PermissionDenied fires only when auto mode refuses a call (binary read 2026-12-06).
_AFTER_CALL_EVENTS = frozenset({_POST_TOOL_USE, _POST_TOOL_USE_FAILURE})
_TRANSCRIPT_KEY = "transcript_path"
_SESSION_START = "SessionStart"
_WRITING_GIT_SUBCOMMANDS = frozenset(
    {
        "add",
        "am",
        "apply",
        "checkout",
        "checkout-index",
        "cherry-pick",
        "clean",
        "commit",
        "merge",
        "mv",
        "pull",
        "read-tree",
        "rebase",
        "reset",
        "restore",
        "revert",
        "rm",
        "stage",
        "stash",
        "switch",
        "update-index",
    },
)
_CATCH_UP_SUBCOMMANDS = frozenset({"checkout", "merge", "pull", "rebase", "reset", "switch"})
_SESSION_VARIABLES = frozenset({HOST_SESSION_VARIABLE, CLI_SESSION_VARIABLE})
_WORKTREE_RECORD_PATTERN = "worktrees/*/gitdir"
_OWNER_RECORD_PATTERNS = ("claude-owner*", "*/claude-owner*", "*/*/claude-owner*")
_WILDCARD_CHARACTERS = "*?["
_ONLY_REMOVING_PROGRAMS = frozenset({"rm", "rmdir", "unlink"})
_REMOVING_PROGRAMS = _ONLY_REMOVING_PROGRAMS | {MOVE_PROGRAM}
_WORKTREE_ADD_ACTION = "add"
_WORKTREE_ADD_OPTIONS_WITH_VALUE = frozenset({"-b", "-B", "--reason"})
_UNGUARDED_WORKTREE_ACTIONS = frozenset({"remove", "move"})
_COMMIT_WRAPPER_NAME = "claude-commit.py"
_FOLDER_OWNER_NAME = "folder_owner.py"
_ADOPT_COMMAND = "adopt"
_READING_OWNER_COMMANDS = frozenset({SHOW_COMMAND, HAND_OVER_COMMAND})
_ABSOLUTE_PATH_PATTERN = re.compile(r"""(?:^|(?<=[\s'"=(:]))((?:/|~/)[^\s'"<>|;&()`$]+)""")
_HOME_PREFIX = "~"
_GIT_TIMEOUT_SECONDS = 5
_MAX_SHOWN_GAPS = 5
_DENY = "deny"
_ASK = "ask"
_READ_ONLY_REASON = (
    "{root} is the original checkout of a repository whose .agent-workflow.json gives every writing task "
    "its own worktree, so it stays read-only ({what}). Write in a worktree: a subagent keeps to the worktree it "
    "was given, writing that worktree's absolute paths, and never calls EnterWorktree or ExitWorktree, which move "
    "its whole session, or, given none, returns its writing step to the session that started it; a main session "
    "enters one with EnterWorktree or starts sessions with use_worktree. Files Git ignores, such as claude-plans/, "
    "stay writable here."
)
_SUBAGENT_WORKTREE_MOVE_REASON = (
    "A subagent does not call {tool}: it moves the working folder of the whole session, its starter and every other "
    "subagent included (2026-12-22: a subagent's EnterWorktree moved its session and stopped another subagent's Git "
    "commands, twice). Keep working in the worktree you were given by writing its absolute paths, as in "
    "`cd <worktree> && ...` or `git -C <worktree> ...`; given none, finish the reading part and return the writing "
    "step to the session that started you, which can start you again with a worktree of your own."
)
_CATCH_UP_HINT = (
    "To bring this checkout up to date, let the tools move it: the merge or integration tool fast-forwards it when it "
    "is clean and has the base branch checked out, and in ai-config `python3 scripts/install.py --from-upstream "
    "--apply`, run on any computer, installs what is merged and fast-forwards the original checkout it has on record "
    "under the same conditions. Meanwhile, without changing the working files, `git show <base>:<path>` reads the "
    "merged files where the merge happened in this repository, and `git fetch <remote>` then "
    "`git show <remote>/<base>:<path>` reads them where it happened on a remote."
)
_WORKTREE_REMOVAL_REASON = (
    "Remove a task's worktree with ~/.claude/scripts/worktree-cleanup.py, which first checks that its work "
    "is committed, integrated, and not in use ({what})."
)
_OWNER_FILE_REASON = (
    "{path} records which session owns a task worktree, so only ~/.claude/scripts/folder_owner.py changes it ({what})."
)
_OTHERS_FOLDER_REASON = (
    "{root} is the task worktree of another session, {owner}, which {state}, so this session may only read there "
    "({what}). Write in a worktree of your own. If that session handed this task to you, ask it to run "
    "`python3 ~/.claude/scripts/folder_owner.py hand-over --to {me}`; if it has ended or the user wants you to take "
    "over, run `python3 ~/.claude/scripts/folder_owner.py take --from {owner_id} {root}`, which asks the user first."
)
_STOP_BUSY_QUESTION = (
    "이 명령은 터미널을 닫아, 그 안에서 돌고 있는 것을 멈춥니다: {terminals}\n"
    "개발 서버나 다른 세션이 돌고 있을 수 있어 여쭙니다. 사용자가 쓰는 앱이나 세션을 멈출지는 사용자만 정할 수 있습니다. "
    "승인하시면 닫히고, 다시 쓰려면 그 터미널을 새로 열어야 합니다. 거절하시면 이 명령은 실행되지 않습니다.\n하려던 일: {what}"
)
_STOP_WORKING_REASON = (
    "A Claude Code session in the terminals this command would close is in the middle of a turn, waiting for a "
    "script's result or a dialog, so closing now would stop its work half done: {terminals} ({what}). Close it once "
    "its turn has ended and it waits for its next message; if it stays stuck, tell the user which tab it is."
)
# Claude Code keeps the computer awake during its work with `caffeinate -i -t <seconds>`, started as its own child
# (2.1.351, seen under Claude Code processes between turns on the Mac, 2026-12-21).
_CLAUDE_SLEEP_GUARD_PATTERN = re.compile(r"^(?:\S*/)?caffeinate -i -t \d+$")
_CLAUDE_SETTINGS_FILE = ".claude.json"
_PROJECTS_KEY = "projects"
_MCP_SERVERS_KEY = "mcpServers"
_LSP_SERVERS_KEY = "lspServers"
_PLUGINS_FOLDER = "plugins"
_INSTALLED_PLUGINS_FILE = "installed_plugins.json"
_PLUGINS_KEY = "plugins"
_INSTALL_PATH_KEY = "installPath"
_PLUGIN_MANIFEST_PATH = Path(".claude-plugin") / "plugin.json"
_PLUGIN_MCP_FILE = ".mcp.json"
_PLUGIN_LSP_FILE = ".lsp.json"
_SERVER_COMMAND_KEY = "command"
_SERVER_ARGUMENTS_KEY = "args"
_PLUGIN_ROOT_VARIABLE = "${CLAUDE_PLUGIN_ROOT}"
_VARIABLE_MARK = "${"
# Programs that run the server they are given rather than being one (review, 2026-12-21).
_SERVER_LAUNCHERS = frozenset(
    {
        "bash", "bun", "bunx", "deno", "node", "npm", "npx", "pnpm",
        "python", "python3", "sh", "tsx", "uv", "uvx", "yarn",
    },
)
_NO_OPERATION_PROGRAM = "true"
_ORCA_ROUTING_QUESTION = (
    "이 명령은 Orca가 어느 컴퓨터·어느 폴더에서 움직일지 정하는 설정을 같은 줄에서 바꾼 뒤 Orca를 부릅니다"
    "(바꿀 설정 이름이 실행할 때 정해지거나 미리 읽지 못한 코드를 함께 실행하는 경우 포함).\n"
    "그래서 Orca가 다른 컴퓨터나 다른 폴더의 탭을 닫거나 열지 미리 알 수 없어 여쭙니다. "
    "승인하시면 실행되고, 거절하시면 실행되지 않습니다.\n하려던 일: {what}"
)
_STOP_UNKNOWN_QUESTION = (
    "이 명령이 닫을 터미널에서 무엇이 돌고 있는지 확인하지 못했습니다({error}).\n"
    "개발 서버나 다른 세션일 수 있어 여쭙니다. 사용자가 쓰는 앱이나 세션을 멈출지는 사용자만 정할 수 있습니다. "
    "승인하시면 닫히고, 거절하시면 이 명령은 실행되지 않습니다.\n하려던 일: {what}"
)
_REOPEN_RUNNING_REASON = (
    "Conversation {session} is still running in process {pid}, so opening it in a new terminal would run one "
    "conversation in two places, whose replies and file writes would clash ({what}). Send it a message with "
    "`orca orchestration send` instead, or reopen it once that process has ended."
)
_REOPEN_UNKNOWN_QUESTION = (
    "이 명령은 대화 하나를 새 터미널에서 다시 엽니다. 그 대화가 다른 곳에서 아직 돌고 있는지 확인하지 못했습니다({error}).\n"
    "돌고 있다면 같은 대화가 두 곳에서 돌아 답과 파일 쓰기가 엉킬 수 있어 여쭙니다. 사용자가 쓰는 세션을 겹쳐 열지는 사용자만 정할 수 "
    "있습니다. 승인하시면 열리고, 거절하시면 이 명령은 실행되지 않습니다.\n하려던 일: {what}"
)
_REOPEN_NAMED_QUESTION = (
    "이 명령은 대화 하나를 새 터미널에서 다시 엽니다. 실행 중인 프로그램(프로세스 {processes})의 명령줄에 그 대화 번호가 있어, "
    "그 대화가 이미 다른 곳에서 돌고 있을 수 있습니다.\n"
    "돌고 있다면 같은 대화가 두 곳에서 돌아 답과 파일 쓰기가 엉킬 수 있어 여쭙니다. 사용자가 쓰는 세션을 겹쳐 열지는 사용자만 정할 수 "
    "있습니다. 승인하시면 열리고, 거절하시면 이 명령은 실행되지 않습니다.\n하려던 일: {what}"
)
_LAUNCH_UNKNOWN_QUESTION = (
    "이 명령은 에이전트를 작업 폴더 하나에 띄웁니다. 그 폴더가 어디인지 확인하지 못했습니다({error}).\n"
    "다른 세션이 쓰는 폴더라면 두 세션이 같은 파일을 고쳐 작업이 엉킬 수 있어 여쭙니다. "
    "승인하시면 띄우고, 거절하시면 이 명령은 실행되지 않습니다.\n하려던 일: {what}"
)
_UNKNOWN_FOLDER = "폴더 모름"
_OWNER_OPEN_STATE = "is still open"
_OWNER_UNKNOWN_STATE = "may still be open (its state is unknown)"
_SESSION_IDENTITY_REASON = (
    "This call sets the session id the owner record and the commit wrapper read ({what}), so it could act as "
    "another session; run it without setting CLAUDE_CODE_HOST_SESSION_ID or CLAUDE_CODE_SESSION_ID."
)
_LOST_CLAIM_REASON = "{root} was just claimed by {owner}, so this session may only read there ({what})."
_UNPLACED_FILE_REASON = (
    "{what} names a relative path and the call gives no folder, so the hook cannot tell which folder it writes; give "
    "the file's absolute path."
)
_LOST_AFTER_CALL_GAP = "{what} ran after the user approved taking the folder, but {owner} took it first"
_GUESSED_WRITE_GAP = "{what} named this folder and may have written in it; the user approved it without taking the folder"
_GUESSED_WRITE_QUESTION = (
    "무엇을 하는지 알 수 없는 프로그램이 이 작업 폴더를 적고 있어, 그 안에 쓸 수도 있습니다: {root}\n"
    "이 폴더에는 아직 커밋하지 않은 바뀜이 있습니다(주인: {owner}). 승인하셔도 이 세션({me})은 폴더를 맡지 않고, "
    "이 폴더의 다음 커밋이 이 명령이 남겼을 수 있는 줄을 여쭙니다. 거절하시면 이 명령은 실행되지 않습니다.\n하려던 일: {what}"
)
_NO_OWNER = "기록 없음"
_PENDING_GUESSED_GAP = "{what} was asked to run where it may write in this folder; if the user approved, nothing after it recorded that"
_PENDING_TAKE_GAP = "{what} was asked to take the folder; if the user approved, it ran before its owner was recorded"
_UNCERTAIN_COMMAND_WHAT = "a command that hides where it writes"
_GUESSED_SUFFIX = ", whose folder the line hides, so judged where it most likely runs; give the folder's absolute path"
_LOST_FOLDER_REASON = (
    "{what} may write in a folder the line hides, and the hook has no folder to guess, so it cannot tell whether that "
    "is another session's task worktree or a read-only original checkout; cd to the folder's absolute path first."
)
_UNPLACED_OWNER_REASON = (
    "{what} changes a folder's owner, but the line hides the folder it runs in, so the hook cannot tell which folder "
    "that is; name the folder by its absolute path, or cd to its absolute path first."
)
_UNKNOWN_SESSION_ERROR = "this session's id is unknown, so the hook cannot tell whose folder this is"
_UNKNOWN_DIALOG_CALL_REASON = (
    "The dialog for these gaps cannot be kept with this call, since the hook was given no call id or no transcript "
    "that exists, so the commit could not tell whether the user saw it. Run the command again; a new conversation's "
    "transcript may not be written yet. If it is refused again, the hook still finds no call id or transcript, as for "
    "an agent whose transcript is kept elsewhere, so tell the user rather than retrying."
)
_CLAIM_QUESTION = (
    "이 작업 폴더에는 주인 세션 기록이 없고, 아직 커밋하지 않은 바뀜이 있습니다: {root}\n"
    "이 세션({me})이 이 폴더를 맡아 써도 되면 승인해 주세요. 승인하시면 이 세션이 주인이 되어 그 바뀜도 함께 커밋할 수 있고, "
    "거절하시면 이 세션은 이 폴더에 쓰지 않습니다.\n하려던 일: {what}"
)
_TAKE_LEFT_QUESTION = (
    "이 작업 폴더의 주인 세션({owner})은 닫혔지만, 커밋하지 않은 바뀜이 남아 있습니다: {root}\n"
    "이 세션({me})이 넘겨받아 이어 써도 되면 승인해 주세요. 거절하시면 이 세션은 이 폴더에 쓰지 않습니다.\n하려던 일: {what}"
)
_TAKE_OPEN_QUESTION = (
    "이 명령은 {state} 세션({owner})의 작업 폴더를 이 세션({me})으로 넘겨받습니다: {root}\n"
    "그 세션이 넘긴 것이 맞을 때만 승인해 주세요. 넘겨받으면 그 세션은 이 폴더에 더는 쓰지 못합니다.\n명령: {what}"
)
_OPEN_STATE_WORDS = "아직 닫히지 않은"
_UNKNOWN_STATE_WORDS = "닫혔는지 알 수 없는"
_GAPS_QUESTION = "이 작업 폴더에는 어느 세션의 작업인지 확인을 끝내지 못한 요청이 {count}개 남아 있습니다. 실행되지 않은 요청일 수도 있고, 그때 다른 세션이 이 폴더에 썼을 수도 있습니다: {root}\n{gaps}\n이번 커밋에 그 요청으로 생긴 변경이 포함되어도 되면 승인해 주세요. 승인하신 요청은 이 커밋이 실패해도 다시 묻지 않습니다. 거절하시면 커밋하지 않습니다."
_GAP_LINE = "  - {session}: {what}"
_MORE_GAPS_LINE = "  … 그 밖에 {count}건"


_IdentityReader = Callable[[], "SessionIdentity | None"]


@dataclass(frozen=True)
class _FolderUse:
    """A task worktree a call writes, and what the call does there, for messages; `checks_saved_work` marks a program
    that itself refuses to touch unsaved or merged-not-yet work, so a folder whose owner left is not asked about."""

    worktree: LinkedWorktree
    what: str
    is_guessed: bool = False
    may_take_left: bool = True
    checks_saved_work: bool = False


@dataclass(frozen=True)
class _PendingCall:
    """The call a pending gap notes, and the transcript of the session that asks to run it, which tells whether it
    ran; `read_reference` names the call by the transcript that records it, a subagent's own, which the gaps a dialog
    lists keep, None when the hook input names no such call, read only for such a dialog."""

    call_id: str | None
    transcript: str | None
    read_reference: Callable[[], CallReference | None]


@dataclass(frozen=True)
class _OwnerCommand:
    """A folder_owner.py command as that script reads it; `command` is None for one it would refuse."""

    command: str | None
    sender: str | None
    folder: Path | None


@dataclass(frozen=True)
class _Verdict:
    """`pending` are the folders the call may write in once the user approves taking them, noted as gaps before it
    runs so that a step after it that fails still leaves them to be asked about."""

    deny: list[str]
    ask: list[str]
    claims: list[_FolderUse]
    pending: list[_FolderUse] = field(default_factory=list)
    refreshes: list[tuple[LinkedWorktree, FolderOwner, SessionIdentity]] = field(default_factory=list)
    offered_gaps: list[tuple[LinkedWorktree, list[GuardGap]]] = field(default_factory=list)


_NO_VERDICT = _Verdict([], [], [])


class _UnknownSessionError(Exception):
    """A call touches a task worktree, but the hook cannot tell which session makes it."""


def main() -> int:
    return run_hook(decide, FAILURE_POLICY)


def decide(payload: dict[str, Any]) -> dict[str, Any] | None:
    event = payload.get(_EVENT_KEY) or _PRE_TOOL_USE

    if event in _AFTER_CALL_EVENTS:
        _record_owners_after_call(payload)
        return None
    elif event == _SESSION_START:
        _claim_app_worktree(payload)
        return None
    else:
        return _decide_before_call(payload)


def _decide_before_call(payload: dict[str, Any]) -> dict[str, Any] | None:
    identity = _make_identity_reader(payload)
    read_reference = functools.partial(read_call_reference, payload)
    call = _PendingCall(_read_tool_use_id(payload), _read_transcript_path(payload), read_reference)
    dialog = DialogCheck(payload)
    verdict = judge_before_call(payload, identity)
    decision = dialog.relay_unseen_ask(_settle_verdict(verdict, identity, call, dialog.is_shown))
    is_refused = decision is not None and (decision[OUTPUT_KEY][DECISION_KEY] == _DENY or not dialog.is_shown())

    if _read_tool_name(payload) in SHELL_TOOLS and not is_refused:
        _note_folders_to_add(payload)
    return decision


def judge_before_call(payload: dict[str, Any], identity: _IdentityReader) -> _Verdict:
    """What the call may do, writing no record, so a test or a replay that judges a call leaves every folder's owner
    and gap records as they were; settling the verdict writes them (decision 2026-12-01)."""
    tool_name = _read_tool_name(payload)
    tool_input = _read_tool_input(payload)
    cwd = _read_call_folder(payload)
    file_path = tool_input.get(FILE_PATH_KEYS.get(tool_name, ""))

    if tool_name in _WORKTREE_MOVING_TOOLS and payload.get(AGENT_ID_KEY):
        return _Verdict([_SUBAGENT_WORKTREE_MOVE_REASON.format(tool=tool_name)], [], [])
    elif isinstance(file_path, str) and file_path:
        return _judge_file_tool(_join(cwd, file_path), f"{tool_name} {os.path.basename(file_path)}", identity)
    elif tool_name in SHELL_TOOLS:
        return _judge_command(str(tool_input.get(COMMAND_KEY) or ""), cwd, _read_folder_guess(payload), identity)
    else:
        return _NO_VERDICT


def _settle_verdict(
    verdict: _Verdict,
    identity: _IdentityReader,
    call: _PendingCall,
    is_shown: Callable[[], bool],
) -> dict[str, Any] | None:
    """Refuse, ask, or claim the folders the call takes and let it through. A folder may change between the judgment
    and the claim: another session's claim refuses, and new uncommitted changes ask first. Before asking, the call is
    noted as a pending gap in every folder it takes that is not claimed yet, the ones it asks about and the ones it
    would have claimed without asking, which its step after the call settles, and the gaps the dialog lists are marked
    offered with the call, which the commit counts only while the call runs, as its transcript shows, since another
    hook may refuse the call and the user may decline it, which end it (follow-up of 2026-12-11); an ask nobody would
    see, Codex's included, is turned down instead (`dialog_relay`), so it notes and offers nothing."""
    for worktree, owner, caller in verdict.refreshes:
        refresh_owner_process(worktree, owner, caller)
    current = identity() if verdict.claims and not verdict.deny and not verdict.ask else None
    claims = [_claim_before_call(use, current) for use in verdict.claims] if current is not None else []
    claimed = _merge_verdicts(claims)
    unclaimed = verdict.claims if current is None else []

    if verdict.deny or claimed.deny:
        return _make_decision(_DENY, [*verdict.deny, *claimed.deny])
    elif verdict.ask or claimed.ask:
        questions = [*verdict.ask, *claimed.ask]
        pending = [*verdict.pending, *unclaimed, *claimed.pending]

        return _ask_before_call(verdict.offered_gaps, questions, pending, identity, call, is_shown)
    else:
        return None


def _ask_before_call(
    offered_gaps: list[tuple[LinkedWorktree, list[GuardGap]]],
    questions: list[str],
    pending: list[_FolderUse],
    identity: _IdentityReader,
    call: _PendingCall,
    is_shown: Callable[[], bool],
) -> dict[str, Any]:
    """Ask, noting the pending gaps and the offered ones once the dialog reaches someone; a dialog listing gaps that
    cannot be kept with its call is refused, since the commit would refuse the approved call anyway."""
    is_seen = is_shown()
    needs_reference = is_seen and bool(offered_gaps)
    reference = call.read_reference() if needs_reference else None

    if needs_reference and reference is None:
        return _make_decision(_DENY, [_UNKNOWN_DIALOG_CALL_REASON])
    else:
        if is_seen:
            _offer_listed_gaps(offered_gaps, reference)
            _add_pending_gaps(pending, identity, call)
        return _make_decision(_ASK, questions)


def _offer_listed_gaps(
    offered_gaps: list[tuple[LinkedWorktree, list[GuardGap]]],
    reference: CallReference | None,
) -> None:
    """A dialog listing no gaps names no call to keep them with."""
    if reference is not None:
        for worktree, gaps in offered_gaps:
            offer_gaps(worktree, gaps, reference)


def _add_pending_gaps(uses: list[_FolderUse], identity: _IdentityReader, call: _PendingCall) -> None:
    """A guessed use also notes what a commit in the folder could take in before the call, so the step after it
    records a write only when that changed."""
    for use in uses:
        text = _PENDING_GUESSED_GAP if use.is_guessed else _PENDING_TAKE_GAP
        mark = _try_read_content_mark(use.worktree) if use.is_guessed else None

        add_gap(use.worktree, identity(), text.format(what=use.what), call.call_id, call.transcript, mark)


def _try_read_content_mark(worktree: LinkedWorktree) -> str | None:
    """None when the folder cannot be read, which leaves the step after the call recording the write as before."""
    try:
        return read_content_mark(worktree)
    except (GitReadError, OSError):
        return None


def _judge_file_tool(path: Path, what: str, identity: _IdentityReader) -> _Verdict:
    original = _Verdict(_list_file_reasons(path, what), [], [])

    if is_unplaced_path(str(path)):
        return _Verdict([_UNPLACED_FILE_REASON.format(what=what)], [], [])
    elif is_protected_file(path):
        return _merge_verdicts([original, _Verdict([_OWNER_FILE_REASON.format(path=path, what=what)], [], [])])
    else:
        return _merge_verdicts([original, _judge_uses(_list_folder_uses([path], what), identity)])


def _judge_command(command: str, cwd: str | None, guess: str | None, identity: _IdentityReader) -> _Verdict:
    """Judge each call; when a call that may write hides where it writes (a variable, an unknown folder), also refuse
    the whole command if it names a folder another open session owns, and when a file it writes is named by a word
    known only when it runs, if it names or runs in a read-only original checkout, since not knowing must not read
    as safe. A command too deep to follow raises ExpansionLimitError, which the failure policy refuses, and so does
    one that runs a credential file or a secret-looking variable as shell code (SecretCodeError, a kind of it). A
    call whose folder the line hides is also judged in each folder it most likely runs in, or refused where it may
    write and nothing can be guessed."""
    calls = _mark_lookup_changes(expand_shell_command(command, cwd, _get_config_directory(), cwd_guess=guess))
    placed = _place_calls(calls)
    moved = [call for call in calls if call not in placed]
    is_uncertain = any(is_uncertain_call(call) for call in calls)
    fallback = _judge_uncertain_command(command, cwd, identity) if is_uncertain else _NO_VERDICT

    return _merge_verdicts(
        [
            *(_judge_call(call, identity) for call in placed),
            *(_judge_hidden_folder(call, identity) for call in placed),
            *(_keep_refusals(_judge_call(call, identity)) for call in moved),
            *(_keep_refusals(_judge_hidden_folder(call, identity)) for call in moved),
            fallback,
            _judge_hidden_writes(calls),
            _judge_orca_routing(command, calls),
        ],
    )


def _keep_refusals(verdict: _Verdict) -> _Verdict:
    """The refusals of an Orca call read as acting here, kept on a line that changes where Orca acts, since the hook
    reads both shells' readings of a line together and one of them may leave the call here (review of plan v2,
    2026-12-27, after `X[${a:-"}"]=1 ORCA_ENVIRONMENT=laptop; : }; orca worktree rm …` was asked instead of
    refused)."""
    return _Verdict(verdict.deny, [], [])


def _place_calls(calls: list[CommandCall]) -> list[CommandCall]:
    """The calls as they act on this computer: on a line that changes where Orca acts, an Orca call acts elsewhere, so
    only its redirections, which the shell opens here, count, judged as a call that only reads, and the same reading
    serves the check before the call and the record after it (review, 2026-12-12)."""
    is_rerouted = is_orca_rerouted(calls)

    return [
        dataclasses.replace(call, argv=[_NO_OPERATION_PROGRAM]) if is_rerouted and is_orca_call(call) else call
        for call in calls
    ]


def _mark_lookup_changes(calls: list[CommandCall]) -> list[CommandCall]:
    """The calls, each marked when the line also runs something that may change what a machine lookup reads before
    or while a copy or an ssh call runs, since the guard looks machines up before the line runs: code the hook could
    not read, a program not known to only read other than an ssh, scp, or rsync that leaves the machine to the user's
    ssh settings, or a file written, such as the ssh settings, a program's file, or rsync's popt settings (checklist
    review of the code, 2026-12-17: `hash -p`, an ssh settings line written first, and `eval` let a copy into the
    original checkout pass)."""
    changes_lookup = any(map(_may_change_lookup, calls))

    return [dataclasses.replace(call, line_changes_lookup=True) for call in calls] if changes_lookup else calls


def _may_change_lookup(call: CommandCall) -> bool:
    is_known = is_reading_call(call) or call.keeps_host_lookup()

    return call.runs_unread_code or not is_known or bool(_list_written_paths(call))


def _judge_orca_routing(command: str, calls: list[CommandCall]) -> _Verdict:
    """A line that changes where Orca acts before calling it is asked about whole, since the call's own reading would
    look at this computer and this folder (review, 2026-12-11)."""
    questions = [_ORCA_ROUTING_QUESTION.format(what=command)] if is_orca_rerouted(calls) else []

    return _Verdict([], questions, [])


def _judge_uncertain_command(command: str, cwd: str | None, identity: _IdentityReader) -> _Verdict:
    """A command that hides where it writes is refused where it names a folder another open session owns."""
    named = [_join(cwd, path) for path in _ABSOLUTE_PATH_PATTERN.findall(command)]
    verdict = _judge_uses(_list_folder_uses([*_optional_path(cwd), *named], _UNCERTAIN_COMMAND_WHAT), identity)

    return _Verdict(verdict.deny, [], [])


def _judge_hidden_folder(call: CommandCall, identity: _IdentityReader) -> _Verdict:
    """A call whose folder, or Git's, the line hides is judged in each folder it most likely runs in, and with none
    to guess, refused where it may write there."""
    guesses = _list_folder_guesses(call)

    if guesses is None:
        return _NO_VERDICT
    elif guesses:
        return _merge_verdicts([_judge_guessed_call(call, folder, identity) for folder in guesses])
    elif _may_write_in_folder(call):
        return _Verdict([_LOST_FOLDER_REASON.format(what=_describe_call(call))], [], [])
    else:
        return _NO_VERDICT


def _list_folder_guesses(call: CommandCall) -> tuple[str, ...] | None:
    """The folders a call most likely runs in when the line hides its folder, or Git's, as `git -C "$X"` does, which
    is guessed from the literal part of `-C` as for `cd`; None when both are known."""
    git_command = parse_git_command(call.argv, call.cwd) if call.cwd else None

    if call.cwd is None:
        return call.cwd_guesses
    elif git_command is not None and git_command.work_dir is None:
        return (find_literal_folder(git_command.work_dir_text, call.cwd) or call.cwd,)
    else:
        return None


def _judge_guessed_call(call: CommandCall, folder: str, identity: _IdentityReader) -> _Verdict:
    """A call judged in a folder it most likely runs in, as a guess, so it may write anywhere there: that folder and
    the relative paths it writes or names are refused where another open session owns them and asked about where an
    owner left changes, but never claimed or taken, and an original checkout is refused unless Git ignores the whole
    folder. Its absolute paths were judged already, and nothing that needs the exact place, such as an owner change or
    accepted gaps, follows from a guess."""
    placed = dataclasses.replace(call, cwd=folder, cwd_guesses=())
    git_command = parse_git_command(placed.argv, folder)
    work_dir = (git_command.work_dir if git_command else None) or folder
    what = f"{_describe_call(call)}{_GUESSED_SUFFIX}"
    relative = _list_relative_written_paths(call)
    named = [] if _changes_no_folder(call) else _list_relative_named_paths(placed)
    folders = [_resolve(work_dir)] if _may_write_in_folder(call) else []
    paths = [*folders, *(_join(folder, path) for path in relative), *named]
    uses = [_FolderUse(worktree, what, True) for worktree in _find_worktrees(paths)]
    file_reasons = _list_hidden_file_reasons(Path(folder), what) if relative else []
    reasons = [*file_reasons, *_list_command_reasons(placed, git_command, work_dir, _GUESSED_SUFFIX)]

    return _merge_verdicts([_Verdict(reasons, [], []), _judge_uses(uses, identity)])


def _may_write_in_folder(call: CommandCall) -> bool:
    """Whether a call may write in the folder it runs in: a relative path it writes, or a program not known to only
    read, Git's writing commands included."""
    return bool(_list_relative_written_paths(call)) or not _changes_no_folder(call)


def _changes_no_folder(call: CommandCall) -> bool:
    """A program known to only read, a file command judged by the paths it names, or an Orca call that writes no
    folder."""
    return is_reading_call(call) or _is_file_command(call) or writes_no_folder(call) or _is_cleanup_preview(call)


def _list_relative_written_paths(call: CommandCall) -> list[str]:
    return [path for path in _list_written_paths(call) if not os.path.isabs(os.path.expanduser(path))]


def _judge_hidden_writes(calls: list[CommandCall]) -> _Verdict:
    """A call that writes a file named by a word known only when it runs, or that may change files the line does not
    name at all, as a file command given words by `xargs` or a `find -delete` does, is refused where that file may
    land in an original checkout that stays read-only, judged by that call alone, so another call that only reads there
    is not. A folder Git ignores stays writable, since Git cannot take back any file inside an ignored folder."""
    folders = [found for call in calls for found in _list_hidden_write_folders(call)]
    reasons = [reason for folder in folders for reason in _list_hidden_file_reasons(Path(folder))]

    return _Verdict(list(dict.fromkeys(reasons)), [], [])


def _list_hidden_write_folders(call: CommandCall) -> list[str]:
    """Where the files a call writes under names known only when it runs, or changes without the line naming them,
    may land: under the literal part of each name, from the call's folder or each folder it most likely runs in, both
    as written and past symbolic links, so a link into an original checkout's folder counts (review of the plan,
    2026-12-28: `find /tmp/link -delete` passed) and a link in one still does when it leads out of it or into a
    folder Git ignores, since the call may change the link itself (review of the code, 2026-12-28)."""
    written = [path for path in _list_written_paths(call) if call.is_dynamic_text(path)]
    paths = [*written, *list_unseen_write_places(call)]
    places: list[str | None] = [call.cwd] if call.cwd else [*call.cwd_guesses] or [None]
    found = [folder for path in paths for place in places if (folder := find_literal_folder(path, place)) is not None]

    return list(dict.fromkeys([*found, *(str(_resolve(folder)) for folder in found)]))


def _judge_call(call: CommandCall, identity: _IdentityReader) -> _Verdict:
    written_paths = [*_list_written_absolute_paths(call), *_list_removed_worktrees(call)]
    protected = [path for path in [*written_paths, *_list_removed_owner_records(call)] if is_protected_file(path)]
    owner_command = _read_owner_command(call)
    is_owner_command = owner_command is not None and owner_command.command is not None
    what = _describe_call(call)
    uses = _list_folder_uses(written_paths, what) if is_owner_command else _list_call_uses(call, written_paths)
    kept_uses = [] if is_cache_trashing(call) else uses
    owner_verdict = _judge_owner_command(call, owner_command, identity) if owner_command is not None else _NO_VERDICT

    if protected:
        reasons = [_OWNER_FILE_REASON.format(path=path, what=_describe_call(call)) for path in protected]

        return _Verdict(reasons, [], [])
    elif _sets_session_identity(call):
        return _Verdict([_SESSION_IDENTITY_REASON.format(what=_describe_call(call))], [], [])
    else:
        return _merge_verdicts(
            [
                _Verdict(_list_original_reasons(call), [], []),
                _judge_uses(kept_uses, identity),
                _judge_terminal_stops(call, identity),
                _judge_reopenings(call),
                _judge_launch_folder(call),
                owner_verdict,
                _judge_gap_acceptance(call),
            ],
        )


def _judge_terminal_stops(call: CommandCall, identity: _IdentityReader) -> _Verdict:
    """Closing or stopping terminals writes no file but ends what runs in them, so the user is asked when Orca lists a
    terminal the call would end, other than the caller's own terminal and those in its own task worktree, in which a
    process is at work besides idle shells, or whose processes cannot be seen; the user is asked too when the
    terminals or processes cannot be listed (reviews, 2026-12-07); a terminal whose Claude Code session is in the
    middle of a turn is not closed. Orca's list covers a terminal named by its handle and every workspace selector,
    which the folder's owner record did not, and sees the dev servers and shells that no owner record names."""
    if stops_terminals(call):
        return _ask_terminal_stops(call, identity)
    else:
        return _NO_VERDICT


def _ask_terminal_stops(call: CommandCall, identity: _IdentityReader) -> _Verdict:
    what = _describe_call(call)

    try:
        work = _read_terminal_work(call, identity)
    except (OrcaLookupError, CommandError, OSError) as error:
        return _Verdict([], [_STOP_UNKNOWN_QUESTION.format(what=what, error=error)], [])
    else:
        return _judge_terminal_work(work, what)


def _judge_terminal_work(work: _TerminalWork, what: str) -> _Verdict:
    """A terminal whose Claude Code session is known to be in the middle of a turn is not closed, in the caller's own
    task worktree too, since the same dialog for every close let one be approved half done (2026-12-17 11:44: a tab
    holding a lock and unsaved changes was closed); the others are asked about when something in them would stop, or
    when a session's state among them cannot be read."""
    working = [terminal for terminal in work.terminals if work.is_mid_turn(terminal)]
    busy = [
        terminal
        for terminal in work.terminals
        if work.is_leaving_work(terminal) or (terminal in work.judged and work.is_busy(terminal))
    ]

    if working:
        return _Verdict([_STOP_WORKING_REASON.format(terminals=_describe_terminals(working), what=what)], [], [])
    elif work.unread:
        error = "; ".join(dict.fromkeys(work.unread.values()))

        return _Verdict([], [_STOP_UNKNOWN_QUESTION.format(what=what, error=error)], [])
    elif busy:
        return _Verdict([], [_STOP_BUSY_QUESTION.format(what=what, terminals=_describe_terminals(busy))], [])
    else:
        return _NO_VERDICT


def _judge_reopenings(call: CommandCall) -> _Verdict:
    """Reopening a conversation that still runs elsewhere would run it twice, so it is refused, and the user is asked
    when its running state cannot be read, or when a process with no running-session file names it on its command
    line (review, 2026-12-07); one that ended, as after a restart, reopens without a question (decision 2026-12-07:
    "그리고 작업탭은 당연히 자동으로 열어야지 왜 확인창이 필요한거지?", for the rule text that checks the conversation
    runs nowhere else first)."""
    what = _describe_call(call)

    try:
        session = find_reopened_session(call)
        running = find_running_session(session) if session is not None else None
        holders = list_session_processes(session) if session is not None and running is None else []
    except (OrcaLookupError, OSError, CommandError) as error:
        return _Verdict([], [_REOPEN_UNKNOWN_QUESTION.format(error=error, what=what)], [])
    else:
        return _judge_running_conversation(session, running, holders, what)


def _judge_launch_folder(call: CommandCall) -> _Verdict:
    """The user is asked when the folder an Orca launch starts its agent in cannot be read, since another open
    session's folder would pass unseen; the call's own folder then counts as for any program (review, 2026-12-11)."""
    try:
        find_launch_folder(call)
    except OrcaLookupError as error:
        return _Verdict([], [_LAUNCH_UNKNOWN_QUESTION.format(error=error, what=_describe_call(call))], [])
    else:
        return _NO_VERDICT


def _judge_running_conversation(
    session: str | None,
    running: RunningSession | None,
    holders: list[int],
    what: str,
) -> _Verdict:
    if running is not None:
        return _Verdict([_REOPEN_RUNNING_REASON.format(session=session, pid=running.pid, what=what)], [], [])
    elif holders:
        processes = ", ".join(str(pid) for pid in holders)

        return _Verdict([], [_REOPEN_NAMED_QUESTION.format(processes=processes, what=what)], [])
    else:
        return _NO_VERDICT


@dataclass(frozen=True)
class _TerminalWork:
    """What runs where, read once for the terminals a call would close: those judged, outside the caller's own task
    worktree, the processes in each terminal, the Claude Code sessions among them, and the processes that do not count,
    those of the finished task tabs below the caller. Closing a terminal ends only the processes under its shell, since
    Orca's terminal host lists the shell's descendants from the process table, signals them, and then kills the shell
    (orcad 0.1.0 `tl`, `Pu`, and `ai`, read 2026-12-14), and the hangup of its closed pty reaches only programs attached
    to that terminal, so a program another terminal or no terminal runs in its folder keeps running and does not count
    (2026-12-14: closing tabs whose session had ended asked twice, and each dialog stopped a master for two hours,
    because the folder's dev server and four other sessions worked in that folder)."""

    terminals: list[OrcaTerminal]
    judged: list[OrcaTerminal]
    processes: ProcessTable
    in_terminals: dict[str, set[int]]
    sessions: dict[int, RunningSession]
    working: set[int]
    waiting: set[int]
    unread: dict[int, str]

    def is_busy(self, terminal: OrcaTerminal) -> bool:
        """A terminal on another computer, one in no known folder, and one Orca holds a process for while no process
        but a resident helper holds its handle, as when Orca gave the terminal a new handle or macOS hides its shell's,
        cannot be seen, so they count as busy. A shell above a finished task tab's session rests only when everything
        under it rests, so a program such as an editor or a runner that started that session still counts (review,
        2026-12-21)."""
        inside = self.in_terminals.get(terminal.handle, set())
        is_hidden = terminal.is_connected and not self.processes.has_non_helper(inside)
        is_unseen = terminal.is_remote or terminal.folder is None or is_hidden

        return is_unseen or bool(self.processes.list_busy(inside, self.waiting))

    def is_mid_turn(self, terminal: OrcaTerminal) -> bool:
        """Whether a Claude Code session in the terminal is known to be at work: in a turn, which includes waiting for a
        script's result, waiting for a permission dialog (status files read 2026-12-17), or running a background
        subagent between turns. A status this does not know, as a later Claude Code may write, is neither at work nor
        between turns, so closing asks (review, 2026-12-21); a session that ended its turn while only background
        commands run is not at work either, so those commands make closing ask (2026-12-23: such a tab was refused)."""
        inside = self.in_terminals.get(terminal.handle, set())

        return any(pid in self.working for pid in inside)

    def is_leaving_work(self, terminal: OrcaTerminal) -> bool:
        """Whether a Claude Code session in the terminal ended its turn while background work it started still runs,
        which closing would stop, so the close is asked about in the caller's own task worktree too (review of the code,
        2026-12-29: such a tab there would have closed unasked)."""
        inside = self.in_terminals.get(terminal.handle, set())

        return any(self.sessions[pid].is_busy for pid in inside if pid in self.sessions and pid not in self.working)


def _read_terminal_work(call: CommandCall, identity: _IdentityReader) -> _TerminalWork:
    """The listed terminals with what runs in each: the processes holding the terminal's handle and those under them,
    wherever they work (review, 2026-12-07: a program outside the folder was missed), and the Claude Code sessions
    among them, found by their own running-session files rather than by the folder's owner record, which a tab in the
    original checkout or a role folder lacks (2026-12-17: 13 of 17 dialogs on the Mac closed such finished tabs). The
    terminals' holders are read before the process table, so that one starting between the readings is still in the
    table (review, 2026-12-08). Finished tabs below the caller are not looked for once a terminal is in the middle of a
    turn or a session's state cannot be read, since the answer is then decided (review of the code, 2026-12-29)."""
    terminals = list_stopped_terminals(call)
    current = _require_identity(identity)
    folders = {terminal.folder for terminal in terminals if terminal.folder is not None}
    own = {folder for folder in folders if _is_own_folder(_list_folder_accesses(folder, current))}
    judged = [terminal for terminal in terminals if terminal.folder not in own]
    holders = list_terminal_holders([terminal.handle for terminal in terminals])
    processes = read_process_table()
    in_terminals = {handle: processes.list_terminal_processes(found) for handle, found in holders.items()}
    found = _find_terminal_sessions({pid for inside in in_terminals.values() for pid in inside})
    callers = _Callers({name for name in (current.cli_session, current.app_session) if name}, current)
    links = BriefLinks()
    working = _list_working_sessions(terminals, in_terminals, found.sessions, links)
    is_decided = bool(found.unread) or bool(working)
    finished = [] if is_decided else _list_finished_descendants(judged, in_terminals, found.sessions, callers, links)
    servers = _read_registered_servers() if finished else ()
    waiting = {pid for session in finished for pid in _list_waiting_processes(session.pid, processes, servers)}

    return _TerminalWork(terminals, judged, processes, in_terminals, found.sessions, working, waiting, found.unread)


def _list_working_sessions(
    terminals: list[OrcaTerminal],
    in_terminals: dict[str, set[int]],
    sessions: dict[int, RunningSession],
    links: BriefLinks,
) -> set[int]:
    """The sessions known to be at work. A "busy" file also covers a session whose turn ended while a background
    command it started still runs (2026-12-23: such a tab, idle at its prompt with a preview server running, was
    refused as mid-turn), so a busy session counts as at work unless its transcript shows the turn ended with no
    background agent or workflow left and Orca shows its pane done, both agent and subagents: Orca's hook marks the pane
    working when a turn starts, before the prompt reaches the transcript, and a turn's start does not write a busy
    file again. The transcripts are read before Orca, so a turn starting between the readings shows in Orca's (review
    of the code, 2026-12-29). A session whose pane, transcript, or Orca's answer cannot be read stays at work."""
    panes = {pid: terminal.pane for terminal in terminals for pid in in_terminals.get(terminal.handle, set())}
    ended = {
        pid
        for pid, session in sessions.items()
        if session.is_busy and panes.get(pid) and _has_turn_ended(session, links)
    }
    turn_ended_panes = _list_turn_ended_panes() if ended else set()

    return {
        pid
        for pid, session in sessions.items()
        if session.is_working and not (pid in ended and panes.get(pid) in turn_ended_panes)
    }


def _list_turn_ended_panes() -> set[str]:
    try:
        return list_turn_ended_panes()
    except OrcaLookupError:
        return set()


def _has_turn_ended(session: RunningSession, links: BriefLinks) -> bool:
    transcript = links.find_transcript(session.session_id)

    try:
        return transcript is not None and has_turn_ended(transcript)
    except OSError:
        return False


def _list_folder_accesses(folder: Path, current: SessionIdentity) -> list[FolderAccess]:
    return [judge_access(worktree, current) for worktree in _find_worktrees([folder])]


def _is_own_folder(accesses: list[FolderAccess]) -> bool:
    return bool(accesses) and all(access.kind == AccessKind.OWN for access in accesses)


@dataclass(frozen=True)
class _FoundSessions:
    """The Claude Code sessions among some processes, and the error of each process whose session state cannot be
    read."""

    sessions: dict[int, RunningSession]
    unread: dict[int, str]


def _find_terminal_sessions(pids: set[int]) -> _FoundSessions:
    """A state that cannot be read is kept apart rather than raised, so a terminal in the middle of a turn in the same
    call is still refused (follow-up of 2026-12-22: the closed tab's own broken state turned that refusal into a
    question)."""
    found = {pid: _read_process_session(pid) for pid in sorted(pids)}
    sessions = {pid: item for pid, item in found.items() if isinstance(item, RunningSession)}
    unread = {pid: str(item) for pid, item in found.items() if isinstance(item, OSError)}

    return _FoundSessions(sessions, unread)


def _read_process_session(pid: int) -> RunningSession | OSError | None:
    try:
        return find_process_session(pid)
    except OSError as error:
        return error


@dataclass(frozen=True)
class _Callers:
    """The ids the calling session goes by, and the session itself."""

    ids: set[str]
    current: SessionIdentity


def _is_top_caller(current: SessionIdentity, links: BriefLinks) -> bool:
    """Only the session at the top of a chain, the one no recorded starter is above, such as a project master or a
    main session, closes the finished tabs below the tabs it started (master's reading of the user's words, 2026-12-22
    01:39: "그리고 또갈래의 경우 마스터가 상위 세션인대 닫아도 되는거 안니가?"); one whose standing cannot be read is
    not."""
    try:
        transcript = links.find_transcript(current.cli_session) if current.cli_session else None
        is_top = links.is_top_level(current.cli_session, transcript)
    except (OSError, SessionRecordError):
        return False
    else:
        return is_top


def _list_finished_descendants(
    terminals: list[OrcaTerminal],
    in_terminals: dict[str, set[int]],
    sessions: dict[int, RunningSession],
    callers: _Callers,
    links: BriefLinks,
) -> list[RunningSession]:
    """The task tabs below the caller whose Claude Code session has finished its turn and has no message waiting for
    it, outside the project's role tabs, which the user works with directly: the conditions the user approved (dialog
    survey, 2026-12-17, "사용자께 여쭐 문장": "그 뒤 새 메시지나 기다리는 일이 없습니다", "역할 탭과 마스터 탭 … 은
    지금처럼 여쭙니다")."""
    found = [
        (terminal, sessions[pid])
        for terminal in terminals
        for pid in sorted(in_terminals.get(terminal.handle, set()))
        if pid in sessions and sessions[pid].is_idle
    ]

    return [session for terminal, session in found if _is_finished_descendant(terminal, session, callers, links)]


def _is_finished_descendant(
    terminal: OrcaTerminal, session: RunningSession, callers: _Callers, links: BriefLinks
) -> bool:
    """A lookup that fails, the project's role list included, leaves this tab asked about rather than the whole call, so
    a tab in the middle of a turn in the same call is still refused (review, 2026-12-22: an unreadable record turned
    that refusal into a question)."""
    try:
        is_finished = (
            not _is_role_tab(terminal)
            and _is_closable_descendant(session, callers, links)
            and not has_unread_messages(terminal.handle)
        )
    except (OSError, OrcaLookupError, CommandError, SessionRecordError):
        return False
    else:
        return is_finished


def _is_role_tab(terminal: OrcaTerminal) -> bool:
    titles = list_role_titles(terminal.folder) if terminal.folder is not None else set()

    return terminal.title.strip() in titles


def _is_closable_descendant(session: RunningSession, callers: _Callers, links: BriefLinks) -> bool:
    """A session in which the user never wrote is the caller's to close when its brief's first line names the caller
    as its starter, other than one that leads on its own, such as a new master (user decision, 2026-12-18: "예 해주고
    어떤 작업을 마쳤는지는 간략하게라도 마스터가 알고 있든지 기록해뒀으면 좋겠는데 가능한가?", to the question that
    listed "사용자가 그 탭에 직접 말을 건 적이 없습니다"), or, for a caller at the top of its chain, when it names a
    session the caller started that way, at any depth, and every session between has closed, since an open one closes
    its own tab (user words, 2026-12-22 01:39: "아니면 그 연 상위 새션이 직접 닫도록 하면되잖아"). A conversation that
    cannot be read or found once makes the tab not closable; a running session, the processes, or a record that cannot
    be read raises OSError, CommandError, or SessionRecordError."""
    transcript = links.find_transcript(session.session_id)
    chain = links.find_chain(session.session_id, callers.ids)
    is_own_task = chain == []
    is_task_below = (
        chain is not None
        and len(chain) > 0
        and _is_top_caller(callers.current, links)
        and all(map(links.is_closed, chain))
    )

    return (is_own_task or is_task_below) and transcript is not None and not has_user_words(transcript)


def _list_waiting_processes(pid: int, processes: ProcessTable, servers: tuple[tuple[str, ...], ...]) -> set[int]:
    """The Claude Code process of a finished child and the helpers Claude Code itself keeps beside it, which hold no
    work of the child's. Programs the child started through its shell tool, such as a dev server or a test run left in
    the background, still count, as do helpers nothing here recognizes: the shell tool's own shell is a child of the
    Claude Code process too, so a shell is never taken for a helper whatever its command names (review, 2026-12-21);
    Git's monitor wrapper, a shell, rests on its own once the monitor under it does."""
    children = [child for child, parent in processes.parents.items() if parent == pid and not processes.is_shell(child)]
    helpers = [child for child in children if _is_claude_helper(processes.commands.get(child, ""), servers)]

    return {pid, *processes.list_tree(helpers)}


def _is_claude_helper(command: str, servers: tuple[tuple[str, ...], ...]) -> bool:
    """A program Claude Code starts itself beside a session, read from its command line: its sleep guard, or a
    connection or language server registered in Claude Code's settings or an installed plugin. Claude Code 2.1.351
    starts them as its own children (Mac, 2026-12-17), so a program the session's shell tool starts, under a shell, is
    never taken for one."""
    return bool(_CLAUDE_SLEEP_GUARD_PATTERN.match(command)) or any(
        _has_every_word(command, words) for words in servers
    )


def _has_every_word(command: str, words: tuple[str, ...]) -> bool:
    """Whether each word stands whole in the command line, or as the last part of a path, as `npx` shows its package
    after renaming itself `npm exec`, and `node` shows a server's path."""
    return all(re.search(rf"(?:^|[\s/]){re.escape(word)}(?:\s|$)", command) for word in words)


def _read_registered_servers() -> tuple[tuple[str, ...], ...]:
    """The words that name each local server Claude Code may start: the user's and each project's connection servers
    in Claude Code's settings file, and the connection and language servers of every installed plugin. A file that
    cannot be read adds none, and servers registered elsewhere, such as in a project's own file or a plugin given at
    start, are not read, so they stay unrecognized and closing asks."""
    configs = [
        *(_read_settings_servers(path) for path in _list_settings_files()),
        *(_read_plugin_servers(Path(root)) for root in _list_plugin_roots()),
    ]

    return tuple(sorted({words for servers in configs for words in servers}))


def _list_settings_files() -> list[Path]:
    """Claude Code keeps its settings file in the home folder, or in the folder CLAUDE_CONFIG_DIR names; both are read,
    since a server registered in either one is still Claude Code's."""
    return sorted({Path.home() / _CLAUDE_SETTINGS_FILE, _get_config_directory() / _CLAUDE_SETTINGS_FILE})


def _read_settings_servers(path: Path) -> list[tuple[str, ...]]:
    settings = _read_json_object(path)
    projects = settings.get(_PROJECTS_KEY)
    project_settings = list(projects.values()) if isinstance(projects, dict) else []
    entries = [settings, *(value for value in project_settings if isinstance(value, dict))]

    return [words for entry in entries for words in _list_server_words(entry.get(_MCP_SERVERS_KEY), Path())]


def _list_plugin_roots() -> list[str]:
    """The folders of the installed plugins, as Claude Code records them in its plugins folder."""
    installed = _read_json_object(_get_config_directory() / _PLUGINS_FOLDER / _INSTALLED_PLUGINS_FILE).get(_PLUGINS_KEY)
    versions = [value for value in installed.values() if isinstance(value, list)] if isinstance(installed, dict) else []
    entries = [entry for listed in versions for entry in listed if isinstance(entry, dict)]

    return [entry[_INSTALL_PATH_KEY] for entry in entries if isinstance(entry.get(_INSTALL_PATH_KEY), str)]


def _read_plugin_servers(root: Path) -> list[tuple[str, ...]]:
    """A plugin's servers, from its `.mcp.json` and `.lsp.json` files and from its manifest's `mcpServers` and
    `lspServers`, each a table of servers, the path of a file holding one, or a list of either."""
    manifest = _read_json_object(root / _PLUGIN_MANIFEST_PATH)
    declared = [manifest.get(key) for key in (_MCP_SERVERS_KEY, _LSP_SERVERS_KEY)]
    entries = [item for value in declared for item in (value if isinstance(value, list) else [value])]
    tables = [
        _read_server_table(root / _PLUGIN_MCP_FILE),
        _read_server_table(root / _PLUGIN_LSP_FILE),
        *(_resolve_server_table(entry, root) for entry in entries),
    ]

    return [words for table in tables for words in _list_server_words(table, root)]


def _resolve_server_table(value: object, root: Path) -> object:
    if isinstance(value, str):
        return _read_server_table(root / value)
    else:
        return value


def _read_server_table(path: Path) -> object:
    """A file's table of servers, under `mcpServers` or `lspServers`, or at its top."""
    content = _read_json_object(path)
    wrapped = [content[key] for key in (_MCP_SERVERS_KEY, _LSP_SERVERS_KEY) if key in content]

    return wrapped[0] if wrapped else content


def _list_server_words(table: object, root: Path) -> list[tuple[str, ...]]:
    """The words that name each server of a table, with the plugin's folder put in for `${CLAUDE_PLUGIN_ROOT}`. A
    server whose words hold another variable, known only when it starts, is left out, so it stays unrecognized."""
    servers = [server for server in table.values() if isinstance(server, dict)] if isinstance(table, dict) else []
    found = [_find_server_words(server, root) for server in servers]

    return [words for words in found if words is not None]


def _find_server_words(server: dict[str, Any], root: Path) -> tuple[str, ...] | None:
    """The program's name and each argument that is not an option, all of which a server's command line holds. A
    launcher such as `npx` or `node` names no server by itself, and `npx` shows itself as `npm exec`, so its words are
    its arguments alone, and a launcher given only options names nothing (review, 2026-12-21: an option's value, or a
    bare launcher, matched other programs)."""
    command = server.get(_SERVER_COMMAND_KEY)
    arguments = server.get(_SERVER_ARGUMENTS_KEY, [])

    if isinstance(command, str) and isinstance(arguments, list) and all(isinstance(word, str) for word in arguments):
        expanded = [word.replace(_PLUGIN_ROOT_VARIABLE, str(root)) for word in [command, *arguments]]
        program = os.path.basename(expanded[0])
        operands = [word for word in expanded[1:] if not word.startswith(OPTION_PREFIX)]
        words = tuple(operands) if program in _SERVER_LAUNCHERS else (program, *operands)
        is_known = bool(words) and all(word and _VARIABLE_MARK not in word for word in words)

        return words if is_known else None
    else:
        return None


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        content = json.loads(path.read_text(encoding=_ENCODING))
    except (OSError, RecursionError, ValueError):
        return {}
    else:
        return content if isinstance(content, dict) else {}


def _describe_terminals(terminals: list[OrcaTerminal]) -> str:
    names = [f"'{terminal.title or terminal.handle}' ({terminal.folder or _UNKNOWN_FOLDER})" for terminal in terminals]

    return ", ".join(names)


def _list_call_uses(call: CommandCall, written_paths: list[Path]) -> list[_FolderUse]:
    """The task worktrees a call writes: the files it writes and, for a program not known to only read, its folder.
    The other paths a program other than Git names are guessed uses: they refuse another open session's folder but
    never claim or take one, since the program may only read them. Git's stay known, since its writing commands,
    such as `git worktree add`, write where they name. Only a known write takes a folder whose owner left: a call
    not known to read or write once took nine such folders without a question (2026-12-05)."""
    what = _describe_call(call)
    git_command = parse_git_command(call.argv, call.cwd)
    cleanup_folders = _list_cleanup_folders(call)

    if _changes_no_folder(call):
        return _list_folder_uses(written_paths, what)
    elif cleanup_folders is not None:
        named = _list_folder_uses(cleanup_folders, what, False)
        checked = [dataclasses.replace(use, is_guessed=True, checks_saved_work=True) for use in named]

        return [*_list_folder_uses(written_paths, what), *checked]
    elif git_command is not None:
        is_known_write = git_command.subcommand in _WRITING_GIT_SUBCOMMANDS
        named = [*_list_work_dirs(call), *_list_named_paths(call)]

        return [*_list_folder_uses(written_paths, what), *_list_folder_uses(named, what, is_known_write)]
    else:
        return _list_program_uses(call, written_paths, what)


def _is_cleanup_preview(call: CommandCall) -> bool:
    return _read_cleanup_arguments(call) is not None and is_cleanup_preview(call) and not is_uncertain_call(call)


def _read_cleanup_arguments(call: CommandCall) -> list[str] | None:
    """The arguments a call gives the installed cleanup tool, or None when it runs another program."""
    index = _find_installed_script(call, CLEANUP_SCRIPT_NAME)

    return call.argv[index + 1 :] if index >= 0 else None


def _list_cleanup_folders(call: CommandCall) -> list[Path] | None:
    """The folders a call of the installed cleanup tool acts on, its working folder and its operands, when it runs with
    no option, which proves the work kept; None for any other call, `--check` only reading (_is_cleanup_preview). The
    tool removes a worktree only once its branch is merged and nothing in it is unsaved or in use, so a folder whose
    owner left is not asked about and an open session's stays refused; `--abandoned`, which skips the merge proof for a
    task the user gave up, stays judged as any program (decision 2026-12-06)."""
    arguments = _read_cleanup_arguments(call)
    words = arguments or []
    options = {word for word in words if word.startswith(OPTION_PREFIX)}
    operands = [_join(call.cwd, word) for word in words if not word.startswith(OPTION_PREFIX)]
    is_proving = arguments is not None and not options and not is_uncertain_call(call)

    return [*_list_work_dirs(call), *operands] if is_proving else None


def _list_program_uses(call: CommandCall, written_paths: list[Path], what: str) -> list[_FolderUse]:
    """A program's folder counts, except for an Orca launch that starts its agent in another workspace, whose folder
    counts instead."""
    launch_folder = _read_launch_folder(call)
    work_dirs = [Path(launch_folder)] if launch_folder is not None else _list_work_dirs(call)
    reopened = _read_reopened_session(call)
    work_dir_uses = _skip_reopened_owner_folders(_list_folder_uses(work_dirs, what, False), reopened)
    known = [*_list_folder_uses(written_paths, what), *work_dir_uses]
    known_worktrees = [use.worktree for use in known]
    named_paths = [path for path in _list_named_paths(call) if reopened is None or path != _TAB_REVIVE_SCRIPT]
    named = _skip_reopened_owner_folders(_list_folder_uses(named_paths, what), reopened)
    guessed = [dataclasses.replace(use, is_guessed=True) for use in named if use.worktree not in known_worktrees]

    return [*known, *guessed]


def _read_reopened_session(call: CommandCall) -> str | None:
    """The conversation the installed `tab-revive.py reopen <conversation id>` opens again, None for any other call:
    one with other words than the options that only say how to open it (so not `--bypass`, which widens what the
    reopened conversation may do, nor `--b`, which argparse reads as it), a word known only when the line runs, a
    variable set on the line (the tool's own `TAB_REVIVE_*` settings, Python's, or the search path), a Python from
    outside the system folders, or a run on another computer, as another user, or through a wrapper (reviews of the
    plan and the code, 2026-12-28). Running the installed tool writes nothing in the folder it is installed in, which
    is a task worktree only while its own tests run there."""
    index = _find_installed_script(call, _TAB_REVIVE_SCRIPT_NAME)
    is_installed_start = index == 0 or (index == 1 and call.read_installed_name() != "")
    arguments = call.argv[index + 1 :] if index >= 0 else []
    is_plain = not (call.origin or call.assignments or call.line_variables or call.runs_unread_code)
    is_reopen = (
        is_installed_start
        and is_plain
        and call.knows_every_word()
        and arguments[:1] == [_TAB_REVIVE_REOPEN]
        and len(arguments) >= _TAB_REVIVE_OPTIONS_START
        and _has_plain_reopen_options(arguments[_TAB_REVIVE_OPTIONS_START:])
    )

    return arguments[1].lower() if is_reopen and CLAUDE_SESSION_ID_PATTERN.fullmatch(arguments[1]) else None


def _has_plain_reopen_options(words: list[str]) -> bool:
    """Only `--no-bypass` and the options that name a model, an effort, or a folder, each written in full with a value
    that is no option (`tab-revive.py reopen --help`)."""
    index = 0

    while index < len(words):
        value = words[index + 1] if index + 1 < len(words) else OPTION_PREFIX

        if words[index] == _TAB_REVIVE_NO_BYPASS:
            index += 1
        elif words[index] in _TAB_REVIVE_VALUE_OPTIONS and not value.startswith(OPTION_PREFIX):
            index += 2
        else:
            return False
    return True


def _skip_reopened_owner_folders(uses: list[_FolderUse], session_id: str | None) -> list[_FolderUse]:
    """Uses of a folder whose recorded owner is the conversation a reopen opens again, and has left, are no writes of
    this session: the reopened conversation runs there as that owner, under its own guards, and the reopen refuses a
    conversation still running; an owner still open keeps the folder refused (follow-up of 2026-12-11, after two
    reopens of a closed tab in its own folder asked to take that folder over)."""
    return [use for use in uses if session_id is None or not _is_left_by(use.worktree, session_id)]


def _is_left_by(worktree: LinkedWorktree, session_id: str) -> bool:
    """Whether the folder's recorded owner is this conversation, its record says it left, and it runs nowhere now,
    since a conversation reopened earlier under a new process keeps the old record until it writes there (review of
    the plan, 2026-12-28)."""
    owner = read_owner(worktree)

    if owner is not None and (owner.owner.cli_session or "").lower() == session_id:
        return read_owner_state(owner) == OwnerState.GONE and not _runs_anywhere(session_id)
    else:
        return False


def _runs_anywhere(session_id: str) -> bool:
    """True also when the running conversations cannot be read, so the folder stays refused."""
    try:
        return find_running_session(session_id) is not None or bool(list_session_processes(session_id))
    except (OSError, CommandError):
        return True


def _read_launch_folder(call: CommandCall) -> str | None:
    """A launch whose folder cannot be read counts where it runs, and _judge_launch_folder asks about it."""
    try:
        return find_launch_folder(call)
    except OrcaLookupError:
        return None


def _list_work_dirs(call: CommandCall) -> list[Path]:
    return _optional_path(_find_call_work_dir(call))


def _find_call_work_dir(call: CommandCall) -> str | None:
    git_command = parse_git_command(call.argv, call.cwd)

    return git_command.work_dir if git_command else call.cwd


def _list_named_paths(call: CommandCall) -> list[Path]:
    """Every path the call's words or variables name, such as Git's GIT_WORK_TREE, but not the text Orca passes on."""
    return [_join(call.cwd, candidate) for candidate in _list_named_candidates(call)]


def _list_relative_named_paths(call: CommandCall) -> list[Path]:
    candidates = _list_named_candidates(call)

    return [_join(call.cwd, candidate) for candidate in candidates if not os.path.isabs(os.path.expanduser(candidate))]


def _list_named_candidates(call: CommandCall) -> list[str]:
    path_words = list_path_words(call)
    local_words = path_words[: len(path_words) - call.count_remote_command_words(is_other_computer)]
    words = [*local_words, *(value for _, value in call.assignments)]

    return [candidate for word in words for candidate in _list_path_candidates(word)]


def _list_path_candidates(word: str) -> list[str]:
    """The paths a word may name: itself or an option's value when it looks like a path, and absolute paths in it."""
    is_option_value = word.startswith(OPTION_PREFIX) and VALUE_SEPARATOR in word
    value = word.split(VALUE_SEPARATOR, 1)[1] if is_option_value else word
    direct = [value] if os.sep in value or value.startswith(_HOME_PREFIX) else []

    return [*direct, *_ABSOLUTE_PATH_PATTERN.findall(word)]


def _list_folder_uses(paths: Iterable[Path], what: str, may_take_left: bool = True) -> list[_FolderUse]:
    return [_FolderUse(worktree, what, may_take_left=may_take_left) for worktree in _find_worktrees(paths)]


def _judge_uses(uses: list[_FolderUse], identity: _IdentityReader) -> _Verdict:
    """Refuse writes to another open session's folder, ask before taking one with changes, and claim the rest; a session
    the hook cannot name raises, since whose folder it is cannot be judged then."""
    if uses:
        current = _require_identity(identity)
        accesses = [_judge_use_access(use, current) for use in uses]
        takeable = [(use, access) for use, access in accesses if not use.is_guessed]
        asking = [(use, access) for use, access in accesses if access.kind.is_asking and not use.checks_saved_work]
        guessed_asking = [(use, access) for use, access in asking if use.is_guessed]
        questions = [
            *(_make_take_question(use, access, current) for use, access in takeable if access.kind.is_asking),
            *(_make_guessed_write_question(use, access, current) for use, access in guessed_asking),
        ]

        return _Verdict(
            [_make_others_reason(use, access, current) for use, access in accesses if access.kind == AccessKind.OTHERS],
            questions,
            [use for use, access in takeable if access.kind in (AccessKind.CLAIM, AccessKind.TAKE)],
            [use for use, _ in asking],
            [
                (use.worktree, access.owner, current)
                for use, access in accesses
                if access.kind == AccessKind.OWN and access.owner is not None
            ],
        )
    else:
        return _NO_VERDICT


def _judge_use_access(use: _FolderUse, identity: SessionIdentity) -> tuple[_FolderUse, FolderAccess]:
    """A use that may not take a folder whose owner left counts there as guessed: it asks about changes left behind
    and otherwise goes ahead, leaving the owner record for the next known write."""
    access = judge_access(use.worktree, identity)
    is_left = access.kind in (AccessKind.TAKE, AccessKind.TAKE_ASKING)

    if is_left and not use.may_take_left:
        return dataclasses.replace(use, is_guessed=True), access
    else:
        return use, access


def _judge_owner_command(call: CommandCall, owner_command: _OwnerCommand, identity: _IdentityReader) -> _Verdict:
    """Ask before taking an open session's folder, or one left with changes, and refuse taking a folder the line hides,
    since a change of owner needs the exact folder; the command itself checks the rest."""
    folder = owner_command.folder
    worktree = find_linked_worktree(folder) if folder is not None else None
    command = owner_command.command
    is_taking = command is not None and command not in _READING_OWNER_COMMANDS

    if is_taking and (folder is None or is_unplaced_path(str(folder))):
        return _Verdict([_UNPLACED_OWNER_REASON.format(what=_describe_call(call))], [], [])
    elif worktree is not None and is_taking and command is not None:
        use = _FolderUse(worktree, _describe_call(call))

        return _ask_before_taking(use, command, owner_command.sender, _require_identity(identity))
    else:
        return _NO_VERDICT


def _ask_before_taking(use: _FolderUse, command: str, sender: str | None, identity: SessionIdentity) -> _Verdict:
    access = judge_access(use.worktree, identity)
    is_taking_from_open = command != CLAIM_COMMAND and access.kind == AccessKind.OTHERS and sender is not None

    if access.kind.is_asking or is_taking_from_open:
        return _Verdict([], [_make_take_question(use, access, identity)], [])
    else:
        return _NO_VERDICT


def _judge_gap_acceptance(call: CommandCall) -> _Verdict:
    """The commit wrapper's --accept-gaps commits over calls the guard could not match to the owner record, so the
    user decides, and the gaps the dialog shows are kept, so the wrapper takes in only those."""
    arguments = _read_commit_arguments(call)
    accepts = arguments is not None and arguments.accept_gaps
    worktree = find_linked_worktree(_resolve(call.cwd)) if accepts and call.cwd else None
    gaps = list_asked_gaps(worktree, read_gaps(worktree)) if worktree is not None else []

    if worktree is not None and gaps:
        return _Verdict([], [_make_gaps_question(worktree, gaps)], [], offered_gaps=[(worktree, gaps)])
    else:
        return _NO_VERDICT


def _claim_before_call(use: _FolderUse, identity: SessionIdentity) -> _Verdict:
    access = judge_access(use.worktree, identity)
    owner = take_folder(access, identity) if access.kind in (AccessKind.CLAIM, AccessKind.TAKE) else access.owner

    if access.kind.is_asking:
        return _Verdict([], [_make_take_question(use, access, identity)], [], [use])
    elif owner is not None and not owner.owner.is_same(identity):
        reason = _LOST_CLAIM_REASON.format(root=use.worktree.root, owner=owner.describe(), what=use.what)

        return _Verdict([reason], [], [])
    else:
        return _NO_VERDICT


def _record_owners_after_call(payload: dict[str, Any]) -> None:
    """After a call ran: own the worktrees it added or entered, and those it took after the user approved."""
    identity = read_current_identity(payload.get(_SESSION_KEY) or None)

    if identity is not None:
        _record_call_owners(payload, identity)


def _record_call_owners(payload: dict[str, Any], identity: SessionIdentity) -> None:
    tool_name = _read_tool_name(payload)
    tool_input = _read_tool_input(payload)
    cwd = _read_call_folder(payload)
    file_path = tool_input.get(FILE_PATH_KEYS.get(tool_name, ""))
    call_id = _read_tool_use_id(payload)
    is_finished = _has_finished(tool_name, tool_input, payload.get(_TOOL_RESPONSE_KEY))

    if tool_name == _ENTER_WORKTREE_TOOL:
        _claim_created([*_list_response_paths(payload.get(_TOOL_RESPONSE_KEY)), *_optional_path(cwd)], identity)
    elif isinstance(file_path, str) and file_path:
        _take_after_call(_list_folder_uses([_join(cwd, file_path)], tool_name), identity, call_id, is_finished)
    elif tool_name in SHELL_TOOLS:
        added = _read_added_folders(payload)
        command = str(tool_input.get(COMMAND_KEY) or "")

        _record_command_owners(command, cwd, identity, added, call_id, is_finished)


def _record_command_owners(
    command: str,
    cwd: str | None,
    identity: SessionIdentity,
    added: list[Path],
    call_id: str | None,
    is_finished: bool,
) -> None:
    """Own the worktrees this call made, which the step before it found missing, and take those it wrote after the
    user approved."""
    calls = _mark_lookup_changes(try_expand_command(command, cwd))
    placed = _place_calls(calls)
    writing = [call for call in placed if _read_owner_command(call) is None and not is_cache_trashing(call)]
    uses = [use for call in writing for use in _list_call_uses(call, _list_written_absolute_paths(call))]
    has_ended = is_finished and not _may_keep_running(command, calls)

    _claim_created(added, identity)
    _take_after_call(uses, identity, call_id, has_ended)


def _has_finished(tool_name: str, tool_input: dict[str, Any], response: Any) -> bool:
    """Whether the step after the call can see all it wrote: not a call Claude Code moved to the background, nor a
    tool that keeps running, such as a monitor or a terminal (review, 2026-12-07)."""
    in_background = tool_input.get(_BACKGROUND_INPUT_KEY) is True or (
        isinstance(response, dict) and _BACKGROUND_TASK_KEY in response
    )

    return tool_name not in _DETACHED_TOOLS and not in_background


def _may_keep_running(command: str, calls: list[CommandCall]) -> bool:
    """A line with a background job or a detaching program, a job scheduled for later, an ssh or container run left in
    the background, or a call that runs a command in another terminal, may write after its step; a quoted `&` counts
    too, which only records the call as before."""
    is_detached = bool(_BACKGROUND_AMPERSAND.search(command) or _DETACHING_WORDS.search(command))
    runs_later = any(names_action(call, action) for call in calls for action in _LATER_RUNNING_ACTIONS)

    return is_detached or runs_later or any(_leaves_background_job(call) for call in calls)


def _leaves_background_job(call: CommandCall) -> bool:
    """`at` and `batch` run their job later, `ssh -f` goes to the background once connected, and a container started
    with `-d` or `--detach` runs on after its command returns; a short-option cluster such as `-fN` counts, and
    an option value read as one only records the call as before."""
    program = read_program(call)
    switches = {letter for word in call.argv[1:] if _is_short_cluster(word) for letter in word[1:]}

    if program in _SCHEDULING_PROGRAMS:
        return True
    elif program == SSH_PROGRAM:
        return _SSH_BACKGROUND_SWITCH in switches
    elif program in _CONTAINER_PROGRAMS:
        return _CONTAINER_DETACH_OPTION in call.argv or _CONTAINER_DETACH_SWITCH in switches
    else:
        return False


def _is_short_cluster(word: str) -> bool:
    return word.startswith(OPTION_PREFIX) and not word.startswith(LONG_OPTION_PREFIX) and len(word) > 1


def _claim_created(paths: Iterable[Path], identity: SessionIdentity) -> None:
    for worktree in _find_worktrees(paths):
        if read_owner(worktree) is None:
            claim_folder(worktree, identity, read_identity_title(identity), ClaimMethod.CREATED)


def _take_after_call(
    uses: list[_FolderUse],
    identity: SessionIdentity,
    call_id: str | None,
    is_finished: bool,
) -> None:
    """Take the folders a call wrote after the user approved taking them. When another session took one first, the
    call wrote in that session's folder, so the folder records a gap, which its owner's commit asks about. The pending
    gap the step before the call noted is settled only after that, so a failure here leaves it to be asked about."""
    for judged, access in (_judge_use_access(use, identity) for use in uses):
        if judged.is_guessed:
            _note_guessed_use(judged, access, identity, call_id, is_finished)
        else:
            _take_known_use(judged, access, identity)
        if call_id is not None:
            settle_call_gaps(judged.worktree, call_id)


def _take_known_use(use: _FolderUse, access: FolderAccess, identity: SessionIdentity) -> None:
    owner = take_folder(access, identity) if access.kind.is_taking else access.owner

    if owner is not None and not owner.owner.is_same(identity):
        add_gap(use.worktree, identity, _LOST_AFTER_CALL_GAP.format(owner=owner.describe(), what=use.what), None)


def _note_guessed_use(
    use: _FolderUse,
    access: FolderAccess,
    identity: SessionIdentity,
    call_id: str | None,
    is_finished: bool,
) -> None:
    """A guessed use never takes a folder; one the user was asked about records the write as a gap, unless the call
    has finished and what a commit there could take in is what the pending gap noted before the call, since then the
    call changed nothing the owner's commit would take in (proposal from another project's sessions, adopted
    2026-12-06). A call that may go on writing after its step, in the background or another terminal, is recorded as
    before (review, 2026-12-07)."""
    is_unchanged = is_finished and _is_left_unchanged(use.worktree, call_id)

    if access.kind.is_asking and not use.checks_saved_work and not is_unchanged:
        add_gap(use.worktree, identity, _GUESSED_WRITE_GAP.format(what=use.what), None)


def _is_left_unchanged(worktree: LinkedWorktree, call_id: str | None) -> bool:
    marks = [gap.mark for gap in read_gaps(worktree) if call_id is not None and gap.call_id == call_id and gap.mark]

    return bool(marks) and _try_read_content_mark(worktree) in marks


def _claim_app_worktree(payload: dict[str, Any]) -> None:
    cwd = payload.get(_CWD_KEY)
    worktree = find_linked_worktree(_resolve(cwd)) if isinstance(cwd, str) and cwd else None
    identity = read_current_identity(payload.get(_SESSION_KEY) or None) if worktree is not None else None
    is_unclaimed_app_worktree = (
        worktree is not None
        and identity is not None
        and read_owner(worktree) is None
        and is_app_worktree(worktree, identity)
    )

    if is_unclaimed_app_worktree and worktree is not None and identity is not None:
        claim_folder(worktree, identity, read_identity_title(identity), ClaimMethod.APP_WORKTREE)


def _list_original_reasons(call: CommandCall) -> list[str]:
    """Why a call may not run in the original checkout of a worktree repository, which stays read-only."""
    written = [path for path in _list_written_paths(call) if not _removes_nothing(call, path)]
    file_reasons = [
        reason for path in written for reason in _list_file_reasons(_join(call.cwd, path), f"writes {path}")
    ]
    git_command = parse_git_command(call.argv, call.cwd)
    work_dir = git_command.work_dir if git_command else call.cwd

    return [*file_reasons, *_list_command_reasons(call, git_command, work_dir, "")]


def _list_command_reasons(
    call: CommandCall,
    git_command: GitCommand | None,
    work_dir: str | None,
    suffix: str,
) -> list[str]:
    """Why a call's Git writing command, worktree change, or commit may not run in `work_dir`, which belongs to a
    read-only original checkout, with `suffix` after what the call does."""
    if git_command and work_dir and git_command.subcommand in _WRITING_GIT_SUBCOMMANDS:
        reasons = _list_folder_reasons(work_dir, f"git {git_command.subcommand}{suffix}")
        catches_up = bool(reasons) and git_command.subcommand in _CATCH_UP_SUBCOMMANDS

        return [*reasons, _CATCH_UP_HINT] if catches_up else reasons
    elif git_command and work_dir and _is_unguarded_worktree_change(git_command.subcommand, git_command.arguments):
        return _list_worktree_removal_reasons(work_dir, f"git worktree {git_command.arguments[0]}{suffix}")
    elif call.cwd and find_script_index(call.argv, _COMMIT_WRAPPER_NAME) >= 0:
        return _list_folder_reasons(call.cwd, f"the commit wrapper{suffix}")
    else:
        return []


def _list_file_reasons(path: Path, what: str) -> list[str]:
    return _list_place_reasons(path, str(path), what)


def _list_hidden_file_reasons(folder: Path, what: str = _UNCERTAIN_COMMAND_WHAT) -> list[str]:
    """A file whose name or folder is known only when it runs may land anywhere in `folder`, so the folder is checked
    with a closing separator: a pattern for folders only, such as `claude-plans/`, then matches it before it exists."""
    return _list_place_reasons(folder, f"{folder}{os.sep}", what)


def _list_place_reasons(path: Path, ignore_path: str, what: str) -> list[str]:
    root = _find_guarded_original(path)

    if root and not _is_inside(path, root / GIT_DIRECTORY_NAME) and not _is_ignored(root, ignore_path):
        return [_READ_ONLY_REASON.format(root=root, what=what)]
    else:
        return []


def _list_folder_reasons(folder: str, what: str) -> list[str]:
    root = _find_guarded_original(Path(folder))

    if root:
        return [_READ_ONLY_REASON.format(root=root, what=what)]
    else:
        return []


def _list_written_paths(call: CommandCall) -> list[str]:
    return call.list_placed_files(is_other_computer)


def _list_worktree_removal_reasons(folder: str, what: str) -> list[str]:
    root = find_repository_root(Path(folder))
    original = read_original_checkout(root) if root else None

    if original and _is_worktree_workflow(original):
        return [_WORKTREE_REMOVAL_REASON.format(what=what)]
    else:
        return []


def _read_owner_command(call: CommandCall) -> _OwnerCommand | None:
    """A call of the installed folder_owner.py, read by its own parser with the folder it acts on, or of
    `session_writes.py adopt`, which takes the folder it runs in; None for any other call."""
    owner_index = _find_installed_script(call, _FOLDER_OWNER_NAME)
    writes_index = _find_installed_script(call, SESSION_WRITES_NAME)
    parsed = parse_owner_command(call.argv[owner_index + 1 :]) if owner_index >= 0 else None
    adopt = call.argv[writes_index + 1 : writes_index + 4] if writes_index >= 0 else []
    folder = _resolve(call.cwd) if call.cwd else None

    if parsed is not None:
        named = _join(call.cwd, parsed.folder) if parsed.folder else folder

        return _OwnerCommand(parsed.command, getattr(parsed, _SESSION_ARGUMENT, None), named)
    elif owner_index >= 0:
        return _OwnerCommand(None, None, None)
    elif adopt[:2] == [_ADOPT_COMMAND, FROM_OPTION] and len(adopt) == 3:
        return _OwnerCommand(TAKE_COMMAND, adopt[2], folder)
    else:
        return None


def _read_added_worktree(call: CommandCall) -> Path | None:
    """The folder a `git worktree add` call makes: its first operand after the options."""
    git_command = parse_git_command(call.argv, call.cwd)
    arguments = git_command.arguments if git_command and git_command.subcommand == WORKTREE_SUBCOMMAND else []
    positionals = _list_worktree_add_operands(arguments[1:]) if arguments[:1] == [_WORKTREE_ADD_ACTION] else []

    if git_command is not None and git_command.work_dir and positionals:
        return _join(git_command.work_dir, positionals[0])
    else:
        return None


def _note_folders_to_add(payload: dict[str, Any]) -> None:
    """Before a call runs, keep the folders its `git worktree add` calls name that do not exist yet, so the step
    after it owns only a worktree this call made, never one a skipped command named. A failure here raises, so the
    failure policy refuses the call rather than leave the new worktree to whichever session writes there first."""
    tool_use_id = payload.get(_TOOL_USE_KEY)
    command = str(_read_tool_input(payload).get(COMMAND_KEY) or "")
    has_id = isinstance(tool_use_id, str) and bool(tool_use_id)
    calls = try_expand_command(command, _read_call_folder(payload)) if has_id else []
    missing = [path for call in calls if (path := _read_added_worktree(call)) is not None and not os.path.exists(path)]

    if missing and isinstance(tool_use_id, str):
        _write_pending_adds(tool_use_id, missing)


def _read_added_folders(payload: dict[str, Any]) -> list[Path]:
    """The folders noted before this call that exist now; the note is removed once read. A note that cannot be read
    raises, so the step shows a hook error rather than leave the new worktree to whichever session writes first."""
    tool_use_id = _read_tool_use_id(payload)
    pending = _get_pending_adds_directory() / f"{tool_use_id}.json" if tool_use_id is not None else None
    noted = json.loads(pending.read_text(encoding=_ENCODING)) if pending is not None and pending.exists() else []

    if pending is not None:
        pending.unlink(missing_ok=True)
    return [Path(path) for path in noted if isinstance(path, str) and os.path.exists(path)]


def _list_worktree_add_operands(arguments: list[str]) -> list[str]:
    operands: list[str] = []
    skip_next = False

    for argument in arguments:
        if skip_next:
            skip_next = False
        elif argument in _WORKTREE_ADD_OPTIONS_WITH_VALUE:
            skip_next = True
        elif not argument.startswith(OPTION_PREFIX):
            operands.append(argument)
    return operands


def _list_response_paths(response: Any) -> list[Path]:
    """Every absolute path a tool's response names, wherever in it, since EnterWorktree's shape is not documented."""
    if isinstance(response, str):
        return [Path(path) for path in _ABSOLUTE_PATH_PATTERN.findall(response)]
    elif isinstance(response, dict):
        return [path for value in response.values() for path in _list_response_paths(value)]
    elif isinstance(response, list):
        return [path for value in response for path in _list_response_paths(value)]
    else:
        return []


def _make_others_reason(use: _FolderUse, access: FolderAccess, identity: SessionIdentity) -> str:
    owner = access.owner

    return _OTHERS_FOLDER_REASON.format(
        root=use.worktree.root,
        owner=owner.describe() if owner is not None else UNKNOWN_NAME,
        state=_describe_owner_state(owner),
        what=use.what,
        me=identity.name,
        owner_id=owner.owner.name if owner is not None else UNKNOWN_NAME,
    )


def _describe_owner_state(owner: FolderOwner | None) -> str:
    is_open = owner is not None and read_owner_state(owner) == OwnerState.ACTIVE

    return _OWNER_OPEN_STATE if is_open else _OWNER_UNKNOWN_STATE


def _make_guessed_write_question(use: _FolderUse, access: FolderAccess, identity: SessionIdentity) -> str:
    owner = access.owner.describe() if access.owner is not None else _NO_OWNER

    return _GUESSED_WRITE_QUESTION.format(root=use.worktree.root, owner=owner, me=identity.name, what=use.what)


def _make_take_question(use: _FolderUse, access: FolderAccess, identity: SessionIdentity) -> str:
    owner = access.owner

    if owner is None:
        return _CLAIM_QUESTION.format(root=use.worktree.root, me=identity.name, what=use.what)
    elif access.kind == AccessKind.TAKE_ASKING:
        return _TAKE_LEFT_QUESTION.format(
            owner=owner.describe(),
            root=use.worktree.root,
            me=identity.name,
            what=use.what,
        )
    else:
        state = _OPEN_STATE_WORDS if read_owner_state(owner) == OwnerState.ACTIVE else _UNKNOWN_STATE_WORDS

        return _TAKE_OPEN_QUESTION.format(
            state=state, owner=owner.describe(), me=identity.name, root=use.worktree.root, what=use.what
        )


def _make_gaps_question(worktree: LinkedWorktree, gaps: list[GuardGap]) -> str:
    shown = [_GAP_LINE.format(session=gap.session or UNKNOWN_NAME, what=gap.what) for gap in gaps[:_MAX_SHOWN_GAPS]]
    hidden = len(gaps) - _MAX_SHOWN_GAPS
    more = [_MORE_GAPS_LINE.format(count=hidden)] if hidden > 0 else []

    return _GAPS_QUESTION.format(count=len(gaps), root=worktree.root, gaps="\n".join([*shown, *more]))


def _merge_verdicts(verdicts: list[_Verdict]) -> _Verdict:
    return _Verdict(
        list(dict.fromkeys(reason for verdict in verdicts for reason in verdict.deny)),
        list(dict.fromkeys(question for verdict in verdicts for question in verdict.ask)),
        [use for verdict in verdicts for use in verdict.claims],
        [use for verdict in verdicts for use in verdict.pending],
        [refresh for verdict in verdicts for refresh in verdict.refreshes],
        [offered for verdict in verdicts for offered in verdict.offered_gaps],
    )


def _find_guarded_original(path: Path) -> Path | None:
    """The repository root when the path is in an original checkout whose workflow uses worktrees, else None. A copy in
    Claude Code's scratch root with a Git folder of its own (`is_scratch_repository`), such as a test clone that
    carries the workflow file, is a session's own, not the checkout sessions share (approved 2026-12-27: `응 그렇게
    해줘`, row on a test clone in a temporary folder); one whose `.git` leads to that checkout stays guarded."""
    root = find_repository_root(path)

    if root and is_original_checkout(root) and not is_scratch_repository(root) and _is_worktree_workflow(root):
        return root
    else:
        return None


def _is_worktree_workflow(root: Path) -> bool:
    """Direct and team repositories record a workflow without task worktrees, so their original checkout stays writable."""
    policy = read_checkout_policy(root)

    return policy is not None and policy.mode.is_worktree_mode


def _make_decision(decision: str, reasons: list[str]) -> dict[str, Any]:
    return {
        OUTPUT_KEY: {
            "hookEventName": _PRE_TOOL_USE,
            DECISION_KEY: decision,
            "permissionDecisionReason": "\n".join(dict.fromkeys(reasons)),
        },
    }


def _read_call_folder(payload: dict[str, Any]) -> str | None:
    cwd = payload.get(_CWD_KEY)

    return read_call_folder(_read_tool_name(payload), _read_tool_input(payload), cwd if isinstance(cwd, str) else None)


def _read_folder_guess(payload: dict[str, Any]) -> str | None:
    """The folder a call whose folder is unknown most likely starts in: an existing terminal tab's, which may have
    moved, is guessed to be the session's."""
    cwd = payload.get(_CWD_KEY)

    return cwd if isinstance(cwd, str) and cwd and _read_call_folder(payload) is None else None


def _read_tool_name(payload: dict[str, Any]) -> str:
    return str(payload.get(_TOOL_NAME_KEY) or "")


def _read_transcript_path(payload: dict[str, Any]) -> str | None:
    path = payload.get(_TRANSCRIPT_KEY)

    return path if isinstance(path, str) and path else None


def _read_tool_use_id(payload: dict[str, Any]) -> str | None:
    tool_use_id = payload.get(_TOOL_USE_KEY)

    return tool_use_id if isinstance(tool_use_id, str) and tool_use_id else None


def _read_tool_input(payload: dict[str, Any]) -> dict[str, Any]:
    tool_input = payload.get(_TOOL_INPUT_KEY)

    return tool_input if isinstance(tool_input, dict) else {}


def _read_commit_arguments(call: CommandCall) -> CommitArguments | None:
    """The commit wrapper's arguments in a call, read by its own parser, or None for any other call."""
    script_index = find_script_index(call.argv, _COMMIT_WRAPPER_NAME)

    try:
        return parse_commit_arguments(call.argv[script_index + 1 :]) if script_index >= 0 else None
    except CommitArgumentsError:
        return None


def _list_written_absolute_paths(call: CommandCall) -> list[Path]:
    """The files a call writes, resolved, with wildcards expanded as the shell would."""
    joined = [_join(call.cwd, path) for path in _list_written_paths(call)]

    return [match for path in joined for match in _expand_wildcards(path)]


def _expand_wildcards(path: Path) -> list[Path]:
    if any(character in str(path) for character in _WILDCARD_CHARACTERS):
        return [_resolve(match) for match in glob.glob(str(path))] or [path]
    else:
        return [path]


def _list_removed_worktrees(call: CommandCall) -> list[Path]:
    """The task worktrees inside the folders a removing command deletes or moves, which their own paths do not name."""
    removed = _list_removed_folders(call)

    return [root for folder in removed for root in _list_contained_worktree_roots(folder)]


def _list_removed_owner_records(call: CommandCall) -> list[Path]:
    """Owner records inside a Git folder a removing command deletes or moves."""
    removed = [folder for folder in _list_removed_folders(call) if GIT_DIRECTORY_NAME in folder.parts]

    return [
        record
        for folder in removed
        for pattern in _OWNER_RECORD_PATTERNS
        for record in list_matching_paths(folder, pattern)
    ]


def _list_removed_folders(call: CommandCall) -> list[Path]:
    program = _read_call_program(call)
    removes = program in _REMOVING_PROGRAMS or call.removes_rsync_sources()
    folders = _list_written_absolute_paths(call) if removes else []

    return [folder for folder in folders if os.path.isdir(folder)]


def _list_contained_worktree_roots(folder: Path) -> list[Path]:
    """Linked worktrees of the repository holding a folder that lie inside it, read from the repository's own list."""
    root = find_repository_root(folder)
    common = _read_common_directory(root) if root is not None else None
    records = list_matching_paths(common, _WORKTREE_RECORD_PATTERN) if common is not None else []
    roots = [_read_worktree_root(record) for record in records]

    return [path for path in roots if path == folder or folder in path.parents]


def _read_common_directory(root: Path) -> Path | None:
    git_path = root / GIT_DIRECTORY_NAME
    worktree = find_linked_worktree(root) if git_path.is_file() else None

    if git_path.is_dir():
        return git_path.resolve()
    elif worktree is not None:
        return _read_text_path(worktree.git_directory / COMMONDIR_FILE, worktree.git_directory)
    else:
        return None


def _read_worktree_root(record: Path) -> Path:
    """A worktree's folder from its `gitdir` record, which names the worktree's `.git` file."""
    return _read_text_path(record, record.parent).parent


def _read_text_path(path: Path, base: Path) -> Path:
    """A path Git keeps in a file of its own folder. Raises GitReadError when the file cannot be read or is empty, so a
    worktree inside a folder being removed is never left out."""
    try:
        text = path.read_text(encoding=_ENCODING).strip()
    except (OSError, UnicodeDecodeError) as error:
        raise GitReadError(f"{path} cannot be read: {error}") from error
    else:
        if text:
            return (base / text).resolve()
        else:
            raise GitReadError(f"{path} is empty")


def _find_worktrees(paths: Iterable[Path]) -> list[LinkedWorktree]:
    """The task worktrees holding these paths, each once."""
    worktrees = {worktree.root: worktree for path in paths if (worktree := find_linked_worktree(path)) is not None}

    return list(worktrees.values())


def _read_call_program(call: CommandCall) -> str:
    return os.path.basename(call.argv[0]) if call.argv else ""


def _describe_call(call: CommandCall) -> str:
    return " ".join(call.argv[:4]) or "a command"


def _join(cwd: str | None, path: str) -> Path:
    """The absolute path with symbolic links resolved, so a linked folder cannot hide the original checkout. A relative
    path in a folder the hook does not know lands in a folder that holds nothing, never in the hook's own folder."""
    return _resolve(join_folder(cwd, path))


def _resolve(path: str) -> Path:
    """Resolve symbolic links as far as they go. Paths come from a command's words, so a link loop or a name longer
    than the system allows resolves without raising (os.path.realpath), where Path.resolve raises on a loop."""
    return Path(os.path.realpath(path))


def _optional_path(folder: str | None) -> list[Path]:
    return [_resolve(folder)] if folder else []


def _run_git(root: Path, arguments: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *arguments],
        capture_output=True,
        text=True,
        errors="surrogateescape",
        timeout=_GIT_TIMEOUT_SECONDS,
        check=False,
    )


def _write_pending_adds(tool_use_id: str, paths: list[Path]) -> None:
    directory = _get_pending_adds_directory()

    directory.mkdir(parents=True, exist_ok=True)
    for stale in directory.glob(_PENDING_PATTERN):
        if _read_modified_time(stale) < time.time() - _PENDING_LIFETIME_SECONDS:
            stale.unlink(missing_ok=True)
    (directory / f"{tool_use_id}.json").write_text(json.dumps([str(path) for path in paths]), encoding=_ENCODING)


def _read_modified_time(path: Path) -> float:
    """Another hook run may remove the file meanwhile; a missing file reads as fresh, so it is left alone."""
    try:
        return path.stat().st_mtime
    except FileNotFoundError:
        return time.time()


def _get_pending_adds_directory() -> Path:
    return _get_config_directory() / _PENDING_ADDS_DIRECTORY


def _find_installed_script(call: CommandCall, name: str) -> int:
    """Where a call runs this hook's sibling script, or -1; a script elsewhere with the same name is any program."""
    index = find_script_index(call.argv, name)
    path = _join(call.cwd, call.argv[index]) if index >= 0 else None

    return index if path is not None and path == _SCRIPTS_DIRECTORY / name else -1


def _get_config_directory() -> Path:
    return Path(os.path.expanduser(os.environ.get(_CONFIG_DIRECTORY_VARIABLE) or _DEFAULT_CONFIG_DIRECTORY))


def _make_identity_reader(payload: dict[str, Any]) -> _IdentityReader:
    """This session's identity, read only when a call touches a task worktree, since finding a terminal session's
    process takes several `ps` runs."""
    session_id = payload.get(_SESSION_KEY) or None

    @functools.cache
    def read_identity() -> SessionIdentity | None:
        return read_current_identity(session_id)

    return read_identity


def _require_identity(identity: _IdentityReader) -> SessionIdentity:
    current = identity()

    if current is not None:
        return current
    else:
        raise _UnknownSessionError(_UNKNOWN_SESSION_ERROR)


def _is_file_command(call: CommandCall) -> bool:
    """File commands and in-place editors change only the files they name, which the written paths already hold,
    unless `xargs` adds words the line does not show (review of the plan, 2026-12-28: `cd -; echo README.md | xargs
    rm` passed in an original checkout, as it did after a `cd` into another session's worktree)."""
    program = _read_call_program(call)
    is_in_place = program in IN_PLACE_EDITORS and bool(call.list_written_files())
    is_writer = program in EVERY_OPERAND_WRITERS or program in DESTINATION_WRITERS or program == TEE_PROGRAM

    return not call.appends_words and (is_writer or is_in_place)


def _sets_session_identity(call: CommandCall) -> bool:
    """Whether a call names a session for the owner record or the commit wrapper, which read it from the variables
    Claude Code sets, so a call could otherwise speak as another session."""
    names = {name for name, _ in call.assignments}
    is_owner_tool = _read_owner_command(call) is not None or find_script_index(call.argv, _COMMIT_WRAPPER_NAME) >= 0

    return is_owner_tool and bool(names & _SESSION_VARIABLES)


def _is_ignored(root: Path, path: str) -> bool:
    return _run_git(root, ["check-ignore", "--quiet", path]).returncode == 0


def _is_inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def _removes_nothing(call: CommandCall, path: str) -> bool:
    """Whether a call only removes a path that is not there now, an operand rather than a file it writes, with every
    word known, which a pattern or a zsh qualifier such as `README.md(N)` is not, and no words `xargs` adds: it
    leaves the checkout as it is, as a cleanup after a `cd` that may not have run does (approved 2026-12-27: `응
    그렇게 해줘`, row on a test-folder cleanup read as a write here)."""
    is_known = call.knows_every_word() and not call.appends_words
    is_remover = _read_call_program(call) in _ONLY_REMOVING_PROGRAMS and is_known
    is_operand = path not in call.list_written_files()

    return is_remover and is_operand and not os.path.lexists(join_folder(call.cwd, path))


def _is_unguarded_worktree_change(subcommand: str, arguments: list[str]) -> bool:
    return subcommand == WORKTREE_SUBCOMMAND and bool(arguments) and arguments[0] in _UNGUARDED_WORKTREE_ACTIONS


if __name__ == "__main__":
    sys.exit(main())
