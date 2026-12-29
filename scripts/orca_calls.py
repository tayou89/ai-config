"""What an Orca command line runs: its command words, the options it gives, and the Claude Code call a terminal it
creates runs, read once here for every guard (the shell guard's session-start checks, the worktree guard's folder
uses), since guards that each read Orca their own way asked about the same harmless commands in turn (2026-12-06).

Orca reads options before, between, and after its command words and gives a value to every option it does not count
as a switch (Orca 1.4.283 parseArgs, read 2026-12-01); Claude Code's own options are read by their arity in its
parser (commander, Claude Code 2.1.337, read 2026-12-06).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from integration_commands import read_process_variable
from session_lineage import CLAUDE_SESSION_ID_PATTERN
from shell_command import (
    LONG_OPTION_PREFIX,
    OPTION_PREFIX,
    CommandCall,
    ExpansionLimitError,
    count_option_mentions,
    expand_shell_command,
    find_option_positions,
    find_option_values,
)
from skill_gate_records import get_config_directory

_DYNAMIC_MARKER = "$"
_ORCA_PROGRAM = "orca"
_ORCA_PROGRAM_NAMES = frozenset({_ORCA_PROGRAM, "orca-ide", "orca-dev"})
_ORCA_AGENT_LAUNCH = ("agent", "launch")
ORCA_BRIEFED_STARTS = frozenset({_ORCA_AGENT_LAUNCH, ("worktree", "create")})
ORCA_UNCHECKED_STARTS = frozenset({("orchestration", "worker-start")})
ORCA_TERMINAL_CREATE = ("terminal", "create")
_ORCA_TERMINAL_STOPS = frozenset({("terminal", "close"), ("terminal", "stop")})
_ORCA_TERMINAL_LIST = ("terminal", "list")
_ORCA_TERMINAL_SHOW = ("terminal", "show")
# Orca's answers for a handle no live terminal of the answering server holds (Orca 1.4.323 answered
# terminal_handle_stale for two unknown handles, 2026-12-29; its message table names terminal_not_found beside it).
_UNLISTED_NOT_GONE_ERROR = "a terminal the call names is not in this computer's list, and Orca did not say it is gone"
_UNLISTED_HELD_ERROR = "a terminal the call names is not in this computer's list, yet a process still holds it"
_ORCA_GONE_CODES = frozenset({"terminal_handle_stale", "terminal_not_found"})
_ORCA_ERROR_KEY = "error"
_ORCA_CODE_KEY = "code"
_ORCA_AGENT_LIST = ("agent", "list")
_ORCA_AGENTS_KEY = "agents"
_ORCA_AGENT_PANE_KEY = "paneKey"
# Orca's state for an agent's pane, from the hooks it installs in the agent: "state" also covers the background work the
# agent left running, subagents, shells, and monitors, while "mainAgentState" is the agent's own turn (Orca 1.4.323,
# 2026-12-29: three masters whose turns had ended while a subagent or a background shell ran showed "working" and
# "done"; review, 2026-12-29: Orca's source marks background shells so). A row without the main state reads by "state".
_ORCA_STATE_KEY = "state"
_ORCA_MAIN_STATE_KEY = "mainAgentState"
_ORCA_DONE_STATE = "done"
_ORCA_PANE_SEPARATOR = ":"
_ORCA_WORKTREE_SHOW = ("worktree", "show")
_ORCA_TERMINAL_OPTION = "--terminal"
_ORCA_TERMINAL_OPTIONS = frozenset({_ORCA_TERMINAL_OPTION})
_ORCA_MESSAGE_PEEK = ("orchestration", "check", "--peek")
_ORCA_MESSAGES_KEY = "messages"
_ORCA_WORKTREE_OPTION = "--worktree"
_ORCA_ENVIRONMENT_OPTION = "--environment"
_ORCA_WORKTREE_OPTIONS = frozenset({_ORCA_WORKTREE_OPTION})
_ORCA_TAB_SWITCH = "--tab"
_ORCA_JSON_SWITCH = "--json"
_ORCA_CURRENT_SELECTOR = "current"
_ORCA_FOLDER_SELECTORS = frozenset({_ORCA_CURRENT_SELECTOR, "active"})
_ORCA_RESULT_KEY = "result"
_ORCA_TERMINALS_KEY = "terminals"
_ORCA_TRUNCATED_KEY = "truncated"
_ORCA_TOTAL_KEY = "totalCount"
_ORCA_WORKTREE_KEY = "worktree"
_ORCA_HOST_KEY = "hostId"
_ORCA_PATH_KEY = "path"
_SELECTOR_SEPARATOR = ":"
_ORCA_ID_PATH_SEPARATOR = "::"
_ORCA_PATH_KIND = "path"
_ORCA_ID_KIND = "id"
_ORCA_REMOTE_VARIABLES = frozenset({"ORCA_CLI_CWD", "ORCA_ENVIRONMENT", "ORCA_PAIRING_CODE", "ORCA_REMOTE_PAIRING"})
ORCA_HANDLE_VARIABLE = "ORCA_TERMINAL_HANDLE"
_ORCA_WORKSPACE_VARIABLES = frozenset(
    {"ORCA_AGENT_LAUNCH_TOKEN", "ORCA_PANE_KEY", ORCA_HANDLE_VARIABLE, "ORCA_WORKSPACE_ID", "ORCA_WORKTREE_ID"},
)
ORCA_ROUTING_VARIABLES = _ORCA_REMOTE_VARIABLES | _ORCA_WORKSPACE_VARIABLES
_ORCA_ROW_HANDLE_KEY = "handle"
_ORCA_ROW_TITLE_KEY = "title"
_ORCA_ROW_FOLDER_KEY = "worktreePath"
_ORCA_ROW_TAB_KEY = "tabId"
_ORCA_ROW_LEAF_KEY = "leafId"
_ORCA_ROW_CONNECTED_KEY = "connected"
_ORCA_ROW_HOST_KEY = "executionHostId"
_ORCA_LOCAL_HOST = "local"
# Options Orca 1.4.283 always reads without a value, unless a command names one as taking a value (CLI parser, read
# 2026-12-12), so a word after them is the next command word.
_ORCA_SWITCHES = frozenset(
    {
        "--accept-changed-state",
        "--activate",
        "--agent-wait",
        "--all",
        "--allow-failed-archive-hook",
        "--allow-public",
        "--allow-system-shortcut",
        "--annotate",
        "--attachments",
        "--check",
        "--children",
        "--comments",
        "--compact",
        "--connect",
        "--current",
        "--current-json",
        "--current-sqlite",
        "--debug",
        "--delete-branch",
        "--delta",
        "--dry-run",
        "--enter",
        "--focus",
        "--grant-desktop-control",
        "--force",
        "--fresh",
        "--full",
        "--full-tree",
        "--help",
        "--if-changed",
        "--inject",
        "--include-archived",
        "--include-remote",
        "--include-visual-layouts",
        "--index-status",
        "--interactive",
        "--interrupt",
        "--join",
        "--keep-open",
        "--json",
        "--latest-json",
        "--local",
        "--messages",
        "--me",
        "--mobile",
        "--mobile-pairing",
        "--no-pairing",
        "--screen",
        "--parent-current",
        "--provision",
        "--ready",
        "--recipe-json",
        "--refuse-public",
        "--reclaim-stale-lock",
        "--references",
        "--relations",
        "--relay",
        "--remove",
        "--removed",
        "--reinstall",
        "--restore-window",
        "--return-preamble",
        "--rotate",
        "--run-hooks",
        "--run-setup",
        "--show-profile",
        "--staged",
        "--supervise",
        "--switch",
        _ORCA_TAB_SWITCH,
        "--takeover-legacy",
        "--tasks",
        "--text-stdin",
        "--unread",
        "--urls",
        "--value-stdin",
        "--wait",
        "--yes",
    },
)
_ORCA_ENVIRONMENT_OPTIONS = frozenset({_ORCA_ENVIRONMENT_OPTION})
_ORCA_REMOTE_OPTIONS = _ORCA_ENVIRONMENT_OPTIONS | {"--host", "--pairing-code"}
_ORCA_LOCAL_ENVIRONMENT = "local"
_ORCA_COMMAND_READINGS = ((True, False), (False, False), (False, True))
_ORCA_TIMEOUT_SECONDS = 15
_ORCA_ERROR_LIMIT = 200
_ORCA_DATA_FOLDERS = (
    Path(".orca"),
    Path(".config", "orca"),
    Path(".config", "orca-dev"),
    Path(".local", "share", "Orca"),
    Path("Library", "Application Support", "orca"),
    Path("Library", "Application Support", "orca-dev"),
)
_ORCA_PLUGIN_PARENT = "claude-agent-view"
_ORCA_PLUGIN_NAME = "orca-agent-view"
_ORCA_PLUGIN_HASH_PATTERN = re.compile(r"[0-9a-f]{20}")
_ORCA_PLUGIN_VARIABLE = "ORCA_CLAUDE_AGENT_VIEW_PLUGIN_DIR"
_HOME_ROOTS = (("/", "home"), ("/", "Users"))
ORCA_AGENT_OPTIONS = frozenset({"--agent"})
ORCA_PROMPT_OPTIONS = frozenset({"--prompt"})
_ORCA_TEXT_OPTIONS = ORCA_PROMPT_OPTIONS | frozenset(
    {
        "--body",
        "--comment",
        "--display-name",
        "--note",
        "--objective",
        "--options",
        "--payload",
        "--phase",
        "--question",
        "--reason",
        "--resolution",
        "--result",
        "--spec",
        "--subject",
        "--task-title",
        "--title",
    }
)
ORCA_SURFACE_OPTIONS = frozenset({"--surface"})
_ORCA_COMMAND_OPTIONS = frozenset({"--command"})
_ORCA_VALUE_OPTIONS = (
    ORCA_AGENT_OPTIONS
    | _ORCA_TEXT_OPTIONS
    | ORCA_SURFACE_OPTIONS
    | _ORCA_COMMAND_OPTIONS
    | _ORCA_REMOTE_OPTIONS
    | _ORCA_WORKTREE_OPTIONS
    | frozenset(
        {
            "--ack",
            "--base-branch",
            "--body-file",
            "--branch",
            "--chat",
            "--cursor",
            "--deps",
            "--direction",
            "--dispatch",
            "--dispatch-id",
            "--effort",
            "--file",
            "--for",
            "--from",
            "--host",
            "--id",
            "--item",
            "--limit",
            "--model",
            "--name",
            "--on",
            "--on-client",
            "--parent",
            "--priority",
            "--project",
            "--repo",
            "--request",
            "--retry-request",
            "--run",
            "--setup",
            "--shell",
            "--since",
            "--source",
            "--state",
            "--status",
            "--task",
            "--task-id",
            "--terminal",
            "--terminal-state",
            "--thread-id",
            "--timeout-ms",
            "--to",
            "--type",
            "--types",
        }
    )
)
ORCA_TERMINAL_SURFACE = "terminal"
_ORCA_FOLDERLESS_COMMANDS = frozenset(
    {
        ("agent", "list"),
        ("agent", "read"),
        ("agent", "show"),
        ("orchestration", "check"),
        ("orchestration", "dispatch-show"),
        ("orchestration", "gate-list"),
        ("orchestration", "inbox"),
        ("orchestration", "request-show"),
        ("orchestration", "run-current"),
        ("orchestration", "run-list"),
        ("orchestration", "run-show"),
        ("orchestration", "task-list"),
        ("orchestration", "worker-list"),
        ("orchestration", "worker-read"),
        ("orchestration", "worker-show"),
        ("orchestration", "reply"),
        ("orchestration", "send"),
        ("terminal", "close"),
        _ORCA_TERMINAL_LIST,
        ("terminal", "read"),
        ("terminal", "rename"),
        ("terminal", "show"),
        ("terminal", "stop"),
        ("terminal", "switch"),
        ("terminal", "wait"),
        ("worktree", "current"),
        ("worktree", "list"),
        ("worktree", "ps"),
        _ORCA_WORKTREE_SHOW,
    }
)
_CLAUDE_AGENT = "claude"
_CLAUDE_AGENT_PREFIX = "claude-"
_CLAUDE_SHORT_RESUME_OPTION = "-r"
_CLAUDE_LONG_RESUME_OPTION = "--resume"
_CLAUDE_RESUME_OPTIONS = frozenset({_CLAUDE_SHORT_RESUME_OPTION, _CLAUDE_LONG_RESUME_OPTION})
_CLAUDE_PLUGIN_OPTION = "--plugin-dir"
_CLAUDE_MODEL_OPTION = "--model"
_CLAUDE_EFFORT_OPTION = "--effort"
_CLAUDE_VALUE_OPTIONS = frozenset({_CLAUDE_EFFORT_OPTION, _CLAUDE_MODEL_OPTION})
_CLAUDE_BYPASS_SWITCH = "--dangerously-skip-permissions"
_CLAUDE_SWITCHES = frozenset({_CLAUDE_BYPASS_SWITCH, "--verbose"})
_CLAUDE_COMMAND_WORD_PATTERN = re.compile(r"[A-Za-z0-9_-]+")
_OPTION_VALUE_SEPARATOR = "="
_DYNAMIC_WORKSPACE_ERROR = "the workspace is named by a word known only when the line runs"


@dataclass(frozen=True)
class _ClaudeReading:
    resume_values: tuple[str, ...]
    prompts: tuple[str, ...]
    plugin_folders: tuple[str, ...]
    options: frozenset[str]


@dataclass(frozen=True)
class ReopenOptions:
    """Which of the options that set how a conversation runs a terminal's reopening gives Claude Code: Claude Code
    keeps none of them with the conversation, so one left out falls back to the settings' default (agent-usage
    "Sessions you start in Orca", decision 2026-12-01, for --model and --effort; 2026-12-11: a tab reopened without
    the bypass switch ran in auto mode)."""

    has_bypass: bool
    has_model: bool
    has_effort: bool

    def list_missing(self, needs_bypass: bool) -> list[str]:
        """The options left out, the bypass switch only when the caller runs in permission bypass mode."""
        required = [
            (_CLAUDE_MODEL_OPTION, self.has_model),
            (_CLAUDE_EFFORT_OPTION, self.has_effort),
            (_CLAUDE_BYPASS_SWITCH, self.has_bypass or not needs_bypass),
        ]

        return [option for option, is_given in required if not is_given]


def expand_command(command: str, cwd: str | None, environment: Mapping[str, str] | None = None) -> list[CommandCall]:
    return expand_shell_command(command, cwd, get_config_directory(), environment)


def try_expand_command(
    command: str,
    cwd: str | None,
    environment: Mapping[str, str] | None = None,
) -> list[CommandCall]:
    """The calls a command line runs, or none when it holds more than the reader follows, which its callers judge as
    a line they cannot read."""
    try:
        return expand_command(command, cwd, environment)
    except ExpansionLimitError:
        return []


def find_option_items(call: CommandCall, options: frozenset[str]) -> list[tuple[str, bool]]:
    """Each value given to the options, with whether it depends on something the line does not show."""
    positions = find_option_positions(call.argv, options)

    return [(value, _is_dynamic_argument(call, index)) for index, value in positions]


def find_orca_subcommands(call: CommandCall) -> frozenset[tuple[str, ...]]:
    """The command Orca runs, read once with each option it does not know taking a value, once without, and once with
    the options before the first command word as switches, since Orca reads options before, between, and after the
    command words, gives a value to every option it does not count as a switch, and makes a value option right before
    the command words a switch, so `orca --terminal terminal close` closes (Orca 1.4.283 parseArgs, read 2026-12-01
    and 2026-12-12)."""
    if is_orca_call(call):
        return frozenset(_find_orca_command_words(call, *reading) for reading in _ORCA_COMMAND_READINGS)
    else:
        return frozenset()


def _find_orca_command_words(
    call: CommandCall, gives_unknown_value: bool, leads_with_switches: bool
) -> tuple[str, ...]:
    """The first two command words, a word known only when the line runs written as the dynamic marker."""
    words: list[str] = []
    index = 1

    while index < len(call.argv) and len(words) < 2:
        argument = call.argv[index]
        is_option = argument.startswith(LONG_OPTION_PREFIX)
        has_value_next = _has_value_next(call.argv, index)
        is_switch = argument in _ORCA_SWITCHES and argument not in _ORCA_VALUE_OPTIONS
        is_leading_switch = leads_with_switches and not words
        takes_value = (
            has_value_next
            and not is_switch
            and not is_leading_switch
            and (argument in _ORCA_VALUE_OPTIONS or gives_unknown_value)
        )

        if is_option and takes_value and _OPTION_VALUE_SEPARATOR not in argument:
            index += 2
        elif is_option:
            index += 1
        else:
            words.append(_DYNAMIC_MARKER if _is_dynamic_argument(call, index) else argument)
            index += 1
    return tuple(words)


def is_any_orca_command(subcommands: frozenset[tuple[str, ...]], commands: frozenset[tuple[str, ...]]) -> bool:
    """A command word known only when the line runs may be any word, so it matches every command."""
    return any(
        len(words) == len(command) and all(word in (part, _DYNAMIC_MARKER) for word, part in zip(words, command))
        for words in subcommands
        for command in commands
    )


def has_loose_dynamic_words(call: CommandCall) -> bool:
    """A word known only when the line runs can become an option such as --surface=chat, unless it is the value of an
    option that takes one."""
    return any(not _is_orca_option_value(call.argv, index) for index in call.dynamic_words if index > 0)


def _is_orca_option_value(argv: list[str], index: int) -> bool:
    option, separator, _ = argv[index].partition(_OPTION_VALUE_SEPARATOR)

    return (bool(separator) and option in _ORCA_VALUE_OPTIONS) or argv[index - 1] in _ORCA_VALUE_OPTIONS


def _has_value_next(argv: list[str], index: int) -> bool:
    return index + 1 < len(argv) and not argv[index + 1].startswith(LONG_OPTION_PREFIX)


def _is_dynamic_argument(call: CommandCall, index: int) -> bool:
    return index in call.dynamic_words


def is_claude_agent_id(agent_id: str) -> bool:
    return agent_id == _CLAUDE_AGENT or agent_id.startswith(_CLAUDE_AGENT_PREFIX)


def starts_claude_conversation(call: CommandCall) -> bool:
    """A terminal created to run Claude Code, judged by the programs its --command line runs, other than one that only
    reopens a conversation by its session id."""
    commands = find_option_values(call.argv[1:], _ORCA_COMMAND_OPTIONS)
    inner_calls = [inner for command in commands for inner in expand_command(command, call.cwd)]
    runs_claude = any(_is_claude_program(inner) for inner in inner_calls)

    return runs_claude and not _is_claude_reopening(call)


def _is_claude_reopening(call: CommandCall) -> bool:
    return _read_reopening(call) is not None


def find_reopened_session(call: CommandCall) -> str | None:
    """The session id a call reopens when, by any reading of its command words, it may create a terminal whose one
    command only resumes a Claude Code conversation; None for any other call. Raises OrcaLookupError when that
    terminal opens on another computer, whose running conversations this one cannot list: one the call or the variables
    Orca reads name (reviews, 2026-12-07 and 2026-12-11), or a workspace that runs over SSH, where Orca opens the
    terminal (review, 2026-12-07); when variables name the workspace too, since its computer is then unknown; with no
    workspace named, or
    `current` or `active`, Orca opens it in the workspace of the call's own folder or variables, which runs here."""
    reading = _find_reopening(call)
    is_remote = _is_remote_call(call)
    workspaces = find_option_items(call, _ORCA_WORKTREE_OPTIONS) if reading is not None else []

    if reading is not None and (
        is_remote or any(_read_workspace_host(*item, call.cwd) != _ORCA_LOCAL_HOST for item in workspaces)
    ):
        raise OrcaLookupError("the terminal opens on another computer")
    elif reading is not None:
        return reading.resume_values[0]
    else:
        return None


def find_reopen_options(call: CommandCall) -> ReopenOptions | None:
    """The options a call gives the conversation it may reopen in a terminal it creates, read as
    find_reopened_session reads the call, wherever the terminal opens; None for any other call."""
    reading = _find_reopening(call)

    if reading is not None:
        return ReopenOptions(
            _CLAUDE_BYPASS_SWITCH in reading.options,
            _CLAUDE_MODEL_OPTION in reading.options,
            _CLAUDE_EFFORT_OPTION in reading.options,
        )
    else:
        return None


def _find_reopening(call: CommandCall) -> _ClaudeReading | None:
    """How Claude Code reads the conversation a call reopens when, by any reading of its command words, it may create
    a terminal that only reopens one; None for any other call."""
    may_create = is_any_orca_command(find_orca_subcommands(call), frozenset({ORCA_TERMINAL_CREATE}))

    return _read_reopening(call) if may_create else None


def _read_reopening(call: CommandCall) -> _ClaudeReading | None:
    """How Claude Code reads the terminal's one --command when it is literal text that, read with no variables of this
    computer, since it may run on another, runs one call and nothing else, and that call resumes a conversation by its
    session id; None for any other call."""
    commands = find_option_items(call, _ORCA_COMMAND_OPTIONS)
    inner_calls = [inner for command, _ in commands for inner in expand_command(command, call.cwd, environment={})]
    is_literal = len(commands) == 1 and not any(is_dynamic for _, is_dynamic in commands)
    reading = _read_claude_arguments(inner_calls[0].argv[1:]) if is_literal and len(inner_calls) == 1 else None
    is_resume = reading is not None and _is_written_claude(inner_calls[0]) and _is_session_resume(reading)

    return reading if is_resume else None


def stops_terminals(call: CommandCall) -> bool:
    """Whether any reading of the call's command words closes or stops terminals, which ends the sessions in them; a
    command word known only when the line runs may be either."""
    return is_any_orca_command(find_orca_subcommands(call), _ORCA_TERMINAL_STOPS)


def writes_no_folder(call: CommandCall) -> bool:
    """An Orca call that changes no file in any folder itself: it sends or reads messages, lists or reads terminals,
    worktrees, agents, and orchestration runs, tasks, workers, and gates, closes, stops, names, or shows terminals, or opens a terminal that only reopens a Claude Code
    conversation by its session id, whose own session's guards judge each file it writes, while a terminal with no
    command starts a shell that later keys can drive and a fresh Claude start may take options that change which
    settings and hooks load (review, 2026-12-07) (Orca CLI command specs and handlers, read 2026-12-06; the listing and
    reading commands of agents and orchestration from Orca 1.4.283 command help, read 2026-12-11). Each
    reading of its command words must be one of these, and a word known only when the line runs may be any command,
    so it is none of them; a word Orca may read as an option, or a hidden argument, leaves the reading unknown."""
    subcommands = find_orca_subcommands(call)
    is_plain = bool(subcommands) and not call.unknown_arguments and not has_loose_dynamic_words(call)
    is_folderless = all(words in _ORCA_FOLDERLESS_COMMANDS for words in subcommands)
    is_claude_terminal = all(words == ORCA_TERMINAL_CREATE for words in subcommands) and _is_claude_reopening(call)

    return is_plain and (is_folderless or is_claude_terminal)


def list_path_words(call: CommandCall) -> list[str]:
    """The words after a call's program that may name a path. For Orca they leave out the values of the options it
    takes as text, such as a new agent's prompt, a message's subject and body, a worktree's comment, a task's spec and
    notes, and a terminal's title, which it stores or passes on but never opens (Orca 1.4.283 command help, read
    2026-12-11), since a brief naming
    another session's folder read as a use of that folder (2026-12-11). A word Orca would read as an option rather
    than as that value stays."""
    text_indexes = _list_text_indexes(call.argv) if is_orca_call(call) else set()

    return [word for index, word in enumerate(call.argv) if index > 0 and index not in text_indexes]


def find_launch_folder(call: CommandCall) -> str | None:
    """The folder an `orca agent launch` starts its agent in when that is not the workspace of the call's own folder,
    since the launch writes no file where it runs from: Orca keeps an option's last value and maps `current` and
    `active`, like no --worktree at all, to the workspace holding the call's folder (Orca 1.4.283 parseArgs and
    selector reader, read 2026-12-11). None for any other call, for a launch in the call's own workspace, and for a
    call Orca might read otherwise, whose folder counts as for any program. Raises OrcaLookupError when a word known
    only when the line runs names the workspace, when the launch runs on another computer or in a workspace a variable
    names, or when Orca cannot say where a selector points, since a launch into another session's folder would pass
    unseen (review, 2026-12-11)."""
    subcommands = find_orca_subcommands(call)
    is_launch = _ORCA_AGENT_LAUNCH in subcommands
    is_plain = is_launch and not call.unknown_arguments and not has_loose_dynamic_words(call)
    items = find_option_items(call, _ORCA_WORKTREE_OPTIONS) if is_plain else []
    named = [(value, is_dynamic) for value, is_dynamic in items if not value.startswith(LONG_OPTION_PREFIX)]

    if not is_plain:
        return None
    elif len(subcommands) > 1:
        raise OrcaLookupError("Orca may read the options before the command words otherwise")
    elif _is_last_mention_valueless(call.argv[1:], _ORCA_WORKTREE_OPTIONS):
        return None
    elif _is_remote_call(call):
        raise OrcaLookupError("the launch runs on another computer or in a workspace a variable names")
    elif named and (named[-1][1] or named[-1][0] not in _ORCA_FOLDER_SELECTORS):
        return _find_workspace_folder(named[-1][0], named[-1][1], call.cwd)
    else:
        return None


def _is_remote_call(call: CommandCall) -> bool:
    """Orca keeps the last `--environment` and runs on this computer for `local` (Orca 1.4.283, read 2026-12-11); a
    pairing code, an option without a value, or a value known only when the line runs counts as another computer."""
    mentions = count_option_mentions(call.argv[1:], _ORCA_REMOTE_OPTIONS)
    environments = find_option_items(call, _ORCA_ENVIRONMENT_OPTIONS)
    names_here = mentions == len(environments) and environments[-1:] == [(_ORCA_LOCAL_ENVIRONMENT, False)]
    names_elsewhere = mentions > 0 and not names_here

    return names_elsewhere or _is_routed_by_variables(call)


def is_routing_assigned(call: CommandCall) -> bool:
    """Whether the call's own assignments may set a variable Orca reads to choose the computer or workspace: one by
    name, or one whose name is known only when the line runs."""
    assigned = {name for name, _ in call.assignments}
    names_unknown = any(_DYNAMIC_MARKER in name for name in assigned)

    return bool(assigned & ORCA_ROUTING_VARIABLES) or names_unknown


def _is_routed_by_variables(call: CommandCall) -> bool:
    """Whether variables Orca reads send the call to another computer or name its workspace: set on the call, or, for
    another computer, in this session's own variables (Orca 1.4.283 client and selector reader, read 2026-12-11)."""
    is_remote_here = any(os.environ.get(name, "").strip() for name in _ORCA_REMOTE_VARIABLES)

    return is_routing_assigned(call) or is_remote_here


def _find_workspace_folder(selector: str, is_dynamic: bool, cwd: str | None) -> str:
    """The folder a --worktree value names: a `path:` value from the call's folder, the path an `id:` value ends
    with, or the path Orca shows for any other selector."""
    kind, separator, rest = selector.partition(_SELECTOR_SEPARATOR)
    _, id_separator, id_path = rest.rpartition(_ORCA_ID_PATH_SEPARATOR)

    if is_dynamic:
        raise OrcaLookupError(_DYNAMIC_WORKSPACE_ERROR)
    elif separator and kind == _ORCA_PATH_KIND and (cwd is not None or os.path.isabs(rest)):
        return os.path.normpath(os.path.join(cwd or "", rest))
    elif separator and kind == _ORCA_ID_KIND and id_separator and os.path.isabs(id_path):
        return os.path.normpath(id_path)
    else:
        return _read_workspace_path(selector, cwd)


def _read_workspace_path(selector: str, cwd: str | None) -> str:
    path = _read_workspace(selector, cwd).get(_ORCA_PATH_KEY)

    if isinstance(path, str) and os.path.isabs(path):
        return path
    else:
        raise OrcaLookupError("Orca did not say which folder the workspace is")


def is_orca_call(call: CommandCall) -> bool:
    """Orca's command under each name its install gives it: `orca-ide` runs the same command line (~/.orca/cli/bin, read
    2026-12-12)."""
    return bool(call.argv) and os.path.basename(call.argv[0]) in _ORCA_PROGRAM_NAMES


def _list_text_indexes(argv: list[str]) -> set[int]:
    """The positions of the values Orca takes as text: the word after a text option, unless Orca reads that word as an
    option of its own, or the option word itself when it holds its value after `=`."""
    indexes: set[int] = set()

    for index, word in enumerate(argv):
        option, separator, _ = word.partition(_OPTION_VALUE_SEPARATOR)
        has_value_next = _has_value_next(argv, index)

        if separator and option in _ORCA_TEXT_OPTIONS:
            indexes.add(index)
        elif word in _ORCA_TEXT_OPTIONS and has_value_next:
            indexes.add(index + 1)
    return indexes


def _is_written_claude(call: CommandCall) -> bool:
    """A call of `claude`, named without a folder, written out word by word and not through an alias, a function, or
    an assignment."""
    is_bare_claude = bool(call.argv) and call.argv[0] == _CLAUDE_AGENT
    is_written_out = not (
        call.unknown_arguments or call.dynamic_name or call.dynamic_words or call.assignments or call.origin
    )

    return is_bare_claude and is_written_out


def _is_session_resume(reading: _ClaudeReading) -> bool:
    """A reading that resumes one conversation by its full session id, which Claude Code 2.1.337 reopens under the same
    id and transcript, stopping when none has it, while a name or no value picks one from a list (code read
    2026-12-06). It has at most one prompt, and that prompt is not a bare word, since Claude Code runs one of its own
    commands, such as `attach`, for a bare word in that place. Its plugins, if any, are those Orca gives its tabs."""
    values = reading.resume_values
    names_session = len(values) == 1 and bool(CLAUDE_SESSION_ID_PATTERN.fullmatch(values[0]))
    has_plain_prompt = len(reading.prompts) <= 1 and not any(
        _CLAUDE_COMMAND_WORD_PATTERN.fullmatch(prompt) for prompt in reading.prompts
    )
    loads_orca_plugins = all(_is_orca_plugin_folder(folder) for folder in reading.plugin_folders)

    return names_session and has_plain_prompt and loads_orca_plugins


def _is_orca_plugin_folder(folder: str) -> bool:
    """The plugin folder Orca gives its Claude Code tabs, `claude-agent-view/<hash>/orca-agent-view` in its data
    folder (Orca 1.4.283 code read 2026-12-08), the only plugin reopened tabs were seen to load: under `~/.orca` for 36
    of 36 Claude Code processes on the laptop (2026-12-07), and under `~/Library/Application Support/orca` in a Mac
    terminal's variables (review-shell-function-args-code.log). A plugin elsewhere runs code of its own when the
    conversation starts, which no guard judges (review, 2026-12-07). The data folder is one Orca may use in a home
    folder, this computer's or a Linux or macOS home of any name, since the starting session may write the folder of
    the computer the terminal opens on, or the one Orca gave the caller's own terminal. The folder is judged by its
    path and shape, not by what it holds (review, 2026-12-08)."""
    path = Path(os.path.normpath(folder))

    return path.is_absolute() and _is_orca_plugin_shape(path) and path.parent.parent in _list_orca_plugin_parents(path)


def _list_orca_plugin_parents(path: Path) -> set[Path]:
    named_homes = [Path(*path.parts[:3]) for root in _HOME_ROOTS if path.parts[:2] == root and len(path.parts) > 3]
    own = Path(os.path.normpath(os.environ.get(_ORCA_PLUGIN_VARIABLE, "")))
    parents = {home / data / _ORCA_PLUGIN_PARENT for home in [Path.home(), *named_homes] for data in _ORCA_DATA_FOLDERS}

    if own.is_absolute() and _is_orca_plugin_shape(own):
        parents.add(own.parent.parent)
    return parents


def _is_orca_plugin_shape(path: Path) -> bool:
    return (
        path.name == _ORCA_PLUGIN_NAME
        and bool(_ORCA_PLUGIN_HASH_PATTERN.fullmatch(path.parent.name))
        and path.parent.parent.name == _ORCA_PLUGIN_PARENT
    )


def _read_claude_arguments(arguments: list[str]) -> _ClaudeReading | None:
    """How Claude Code reads the words after `claude` when every option among them is one a reopened tab uses, by
    each option's arity in its parser (commander, Claude Code 2.1.337, read 2026-12-06): a value option takes the next
    word or the text after its `=`, `-r` its value from the rest of its word or the next word, and `--resume` the next
    word, or the text after its `=`, only when that word does not start with `-`. None for any other word that starts
    with `-`, `--` included, and for an option value that does, since an option this reading does not know may take
    the words after it and Claude Code also reads some options from the raw words before its parser."""
    resume_values: list[str] = []
    prompts: list[str] = []
    plugin_folders: list[str] = []
    options: set[str] = set()
    blank_options: set[str] = set()
    index = 0

    while index < len(arguments):
        word = arguments[index]
        name, separator, value = word.partition(_OPTION_VALUE_SEPARATOR)
        has_next_value = index + 1 < len(arguments) and not _is_option_word(arguments[index + 1])

        if not _is_option_word(word):
            prompts.append(word)
            index += 1
        elif name == _CLAUDE_PLUGIN_OPTION and separator and not _is_option_word(value):
            plugin_folders.append(value)
            index += 1
        elif word == _CLAUDE_PLUGIN_OPTION and has_next_value:
            plugin_folders.append(arguments[index + 1])
            index += 2
        elif word in _CLAUDE_SWITCHES:
            options.add(word)
            index += 1
        elif name in _CLAUDE_VALUE_OPTIONS and separator and not _is_option_word(value):
            options.add(name)
            if _is_blank(value):
                blank_options.add(name)
            index += 1
        elif word in _CLAUDE_VALUE_OPTIONS and has_next_value:
            options.add(word)
            if _is_blank(arguments[index + 1]):
                blank_options.add(word)
            index += 2
        elif name == _CLAUDE_LONG_RESUME_OPTION and separator:
            resume_values.append(value)
            index += 1
        elif word in _CLAUDE_RESUME_OPTIONS:
            resume_values.append(arguments[index + 1] if has_next_value else "")
            index += 2 if has_next_value else 1
        elif word.startswith(_CLAUDE_SHORT_RESUME_OPTION):
            resume_values.append(word.removeprefix(_CLAUDE_SHORT_RESUME_OPTION))
            index += 1
        else:
            return None
    given = frozenset(options - blank_options)

    return _ClaudeReading(tuple(resume_values), tuple(prompts), tuple(plugin_folders), given)


def _is_blank(value: str) -> bool:
    """A blank value names no model or level, so an option given one anywhere in the call counts as left out, whichever
    of its values Claude Code keeps (reviews of the plan and the code, 2026-12-29)."""
    return not value.strip()


def _is_claude_program(call: CommandCall) -> bool:
    return bool(call.argv) and os.path.basename(call.argv[0]) == _CLAUDE_AGENT


def _is_option_word(word: str) -> bool:
    """A word Claude Code's parser reads as an option: one that starts with `-` and is not `-` alone."""
    return len(word) > 1 and word.startswith(OPTION_PREFIX)


class OrcaLookupError(Exception):
    """Orca could not answer a lookup, or answered too little to rely on, such as which terminals a call would end."""


@dataclass(frozen=True)
class OrcaTerminal:
    """A terminal as `orca terminal list --json` shows it (Orca 1.4.283, fields read 2026-12-07): the computer that
    runs it (`executionHostId`, "local" for this one) and whether Orca holds a process for it (`connected`)."""

    handle: str
    title: str
    folder: Path | None
    tab: str | None
    is_remote: bool
    is_connected: bool
    pane: str | None = None


def list_terminal_holders(handles: Collection[str]) -> dict[str, set[int]]:
    """The processes whose environment holds each terminal's handle, which Orca sets in every terminal it starts (on
    the laptop on 2026-12-07, each of the 27 listed terminals had processes holding its handle); every process under
    them runs in that terminal too, wherever its folder is. Raises CommandError when the processes cannot be
    listed."""
    holders = read_process_variable(ORCA_HANDLE_VARIABLE)

    return {handle: {pid for pid, value in holders.items() if value == handle} for handle in handles}


def list_orca_terminals(environment: str | None) -> list[OrcaTerminal]:
    """Every terminal Orca lists on this computer, or on the saved Orca environment named; Orca lists every
    workspace's terminals from any folder, so the call names none. Raises OrcaLookupError when Orca cannot answer or
    cuts the list short."""
    arguments = [_ORCA_ENVIRONMENT_OPTION, environment] if environment else []

    return _list_terminals(arguments, None)


def list_turn_ended_panes() -> set[str]:
    """The panes whose agent Orca shows done with its own turn, whatever background work it left running, keyed as Orca
    keys an agent's pane and `OrcaTerminal.pane` holds it (`<tabId>:<leafId>`, Orca 1.4.323, read 2026-12-29). Orca
    marks the turn working when the prompt is sent (its hook on Claude Code's UserPromptSubmit), before the prompt
    reaches the transcript. A pane any of whose rows shows another state, and a pane Orca does not list, as one cut from
    a shortened list, is not among them. Raises OrcaLookupError when Orca cannot answer."""
    result = _read_orca_result([*_ORCA_AGENT_LIST, _ORCA_JSON_SWITCH], None)
    rows = result.get(_ORCA_AGENTS_KEY)

    if isinstance(rows, list):
        return _find_turn_ended_panes([row for row in rows if isinstance(row, dict)])
    else:
        raise OrcaLookupError("Orca listed no agents")


def _find_turn_ended_panes(rows: list[dict[str, Any]]) -> set[str]:
    panes = {row.get(_ORCA_AGENT_PANE_KEY) for row in rows}
    unfinished = {row.get(_ORCA_AGENT_PANE_KEY) for row in rows if _read_turn_state(row) != _ORCA_DONE_STATE}

    return {pane for pane in panes if isinstance(pane, str) and pane not in unfinished}


def _read_turn_state(row: dict[str, Any]) -> object:
    return row.get(_ORCA_MAIN_STATE_KEY, row.get(_ORCA_STATE_KEY))


def has_unread_messages(handle: str) -> bool:
    """Whether Orca holds a message for the terminal that its agent has not read, as one sent in the seconds between
    its turn's end and Orca typing the notice in, read without marking it read (`--peek`, Orca 1.4.283 help, read
    2026-12-21). Raises OrcaLookupError when Orca cannot answer."""
    result = _read_orca_result([*_ORCA_MESSAGE_PEEK, _ORCA_TERMINAL_OPTION, handle, _ORCA_JSON_SWITCH], None)
    messages = result.get(_ORCA_MESSAGES_KEY)

    if isinstance(messages, list):
        return bool(messages)
    else:
        raise OrcaLookupError("Orca answered no list of messages")


def list_stopped_terminals(call: CommandCall) -> list[OrcaTerminal]:
    """The live terminals, other than the caller's own, that a close or stop call may end, as Orca 1.4.283 resolves
    them (CLI close handler and terminal selector, read 2026-12-07): `--terminal` names one pane, and `--tab` adds the
    rest of its tab; with no handle Orca closes the active pane of the workspace that holds the call's folder, which
    the hook cannot tell, so every terminal there counts; `--worktree <selector> --all`, and the older `terminal
    stop`, end every terminal of the workspace, a selector such as `current` read from the call's folder as Orca
    reads it. Raises OrcaLookupError when the call runs against another computer, holds a word known only when it
    runs, has no known folder, or Orca cannot list the terminals or lists only part of them, since not knowing must
    not read as harmless."""
    arguments = call.argv[1:]
    handles = set(find_option_values(arguments, _ORCA_TERMINAL_OPTIONS))
    selectors = find_option_values(arguments, _ORCA_WORKTREE_OPTIONS)
    lacks_value = _has_valueless_option(arguments, _ORCA_TERMINAL_OPTIONS | _ORCA_WORKTREE_OPTIONS)
    is_remote = _is_remote_call(call)
    cwd = call.cwd

    if is_remote or lacks_value or call.unknown_arguments or call.dynamic_words or cwd is None:
        raise OrcaLookupError("the call runs elsewhere, holds words known only when it runs, or has no folder")
    else:
        named = _list_named_terminals(handles, _ORCA_TAB_SWITCH in arguments, cwd) if handles else []
        workspaces = selectors or ([] if handles else [_ORCA_CURRENT_SELECTOR])
        listings = [_list_terminals([_ORCA_WORKTREE_OPTION, selector], cwd) for selector in workspaces]
        selected = [terminal for listing in listings for terminal in listing]
        own = os.environ.get(ORCA_HANDLE_VARIABLE)

        return [terminal for terminal in [*named, *selected] if terminal.handle != own]


def _has_valueless_option(arguments: list[str], options: frozenset[str]) -> bool:
    """Whether a mention of the options gets no value as Orca reads it: Orca makes an option followed by `--...` or by
    nothing a switch, which overrides an earlier value, and an empty value names nothing (Orca 1.4.283 parseArgs, read
    2026-12-12)."""
    values = find_option_values(arguments, options)
    given = [value for value in values if value and not value.startswith(LONG_OPTION_PREFIX)]

    return count_option_mentions(arguments, options) != len(given)


def _is_last_mention_valueless(arguments: list[str], options: frozenset[str]) -> bool:
    """Whether the mention whose value Orca keeps, the last, gets none, so an earlier value no longer counts and Orca
    acts in the call's own workspace (Orca 1.4.283 parseArgs, read 2026-12-12)."""
    mentions = [index for index, argument in enumerate(arguments) if argument.partition("=")[0] in options]
    last = mentions[-1] if mentions else -1
    _, separator, inline_value = arguments[last].partition("=") if mentions else ("", "", "")
    value = inline_value if separator else (arguments[last + 1] if 0 <= last < len(arguments) - 1 else "")

    return bool(mentions) and (not value or value.startswith(LONG_OPTION_PREFIX))


def _list_named_terminals(handles: set[str], closes_tab: bool, cwd: str) -> list[OrcaTerminal]:
    """The terminals named by handle and, when the call closes their tab, every terminal of the same tab. A handle
    missing from the list names a terminal that is already gone, as when a task tab closed itself before its starter
    closed it too (2026-12-14: that second close asked and stopped a master), once Orca says so; otherwise it may be
    another's, and the call is asked about."""
    listed = _list_terminals([], cwd)
    missing = handles - {terminal.handle for terminal in listed}
    tabs = {terminal.tab for terminal in listed if terminal.handle in handles and terminal.tab} if closes_tab else set()

    for handle in sorted(missing):
        _check_terminal_gone(handle, cwd)
    if missing:
        _check_still_unlisted(missing, cwd)
    return [terminal for terminal in listed if terminal.handle in handles or terminal.tab in tabs]


def _check_terminal_gone(handle: str, cwd: str) -> None:
    """Orca closes nothing for a value of `--terminal` it answers holds no live terminal: `terminal show` and
    `terminal close` turn the value, a copied tab reference included, into a terminal the same way (getTerminalHandle
    in terminal-selector.js, called from terminal.js and terminal-close.js), and the close ends with the same error when
    the pane is gone (Orca 1.4.323: show answered terminal_handle_stale, "No live terminal matches … on this server",
    for two unknown handles, read 2026-12-29); a call routed elsewhere was refused before this. A process still
    holding the handle, as after Orca reattaches a terminal it restarted, keeps the terminal live. Raises
    OrcaLookupError when Orca shows the terminal, as one listed after the list was read, answers anything else, or a
    process holds the handle; CommandError when the processes cannot be listed."""
    completed = _run_orca([*_ORCA_TERMINAL_SHOW, _ORCA_TERMINAL_OPTION, handle, _ORCA_JSON_SWITCH], cwd)
    is_gone = completed.returncode != 0 and _read_error_code(completed.stdout) in _ORCA_GONE_CODES

    if not is_gone:
        raise OrcaLookupError(_UNLISTED_NOT_GONE_ERROR)
    elif list_terminal_holders([handle])[handle]:
        raise OrcaLookupError(_UNLISTED_HELD_ERROR)


def _check_still_unlisted(handles: set[str], cwd: str) -> None:
    """Orca answers stale for a moment while it reattaches its terminals after a restart (review, 2026-12-29: its
    reattach wait), so a handle that the list shows again after Orca said it is gone is asked about."""
    if handles & {terminal.handle for terminal in _list_terminals([], cwd)}:
        raise OrcaLookupError("a terminal the call names came back into this computer's list while it was looked up")


def _read_error_code(output: str) -> str | None:
    try:
        payload = json.loads(output)
    except ValueError:
        return None
    else:
        error = payload.get(_ORCA_ERROR_KEY) if isinstance(payload, dict) else None
        code = error.get(_ORCA_CODE_KEY) if isinstance(error, dict) else None

        return code if isinstance(code, str) else None


def _list_terminals(arguments: list[str], cwd: str | None) -> list[OrcaTerminal]:
    """Every terminal `orca terminal list` shows from the call's folder, or from the caller's when it names none,
    those it marks orphaned or not connected included: an orphaned terminal is one whose pane is gone while its process
    still runs, as after Orca's window restarts, and closing a workspace's terminals ends those too (Orca 1.4.283
    server, buildPtyTerminalSummary and closeTerminalsForWorktree, read 2026-12-07)."""
    result = _read_orca_result([*_ORCA_TERMINAL_LIST, *arguments, _ORCA_JSON_SWITCH], cwd)
    rows = result.get(_ORCA_TERMINALS_KEY)

    if isinstance(rows, list) and _is_whole_list(result, rows):
        return [_read_terminal(row) for row in rows]
    else:
        raise OrcaLookupError("Orca listed only part of the terminals")


def _read_workspace_host(selector: str, is_dynamic: bool, cwd: str | None) -> str:
    """The computer that runs the workspace a --worktree value names, as Orca shows it (`hostId`, "local" for each of
    the laptop's 27 workspaces, Orca 1.4.283, read 2026-12-07); a value Orca reads from the call's own folder names
    this one. Raises OrcaLookupError when the value is known only when the line runs or Orca cannot tell."""
    if is_dynamic:
        raise OrcaLookupError(_DYNAMIC_WORKSPACE_ERROR)
    elif selector in _ORCA_FOLDER_SELECTORS:
        return _ORCA_LOCAL_HOST
    else:
        host = _read_workspace(selector, cwd).get(_ORCA_HOST_KEY)

        if isinstance(host, str):
            return host
        else:
            raise OrcaLookupError("Orca did not say which computer runs the workspace")


def _read_workspace(selector: str, cwd: str | None) -> dict[str, Any]:
    result = _read_orca_result([*_ORCA_WORKTREE_SHOW, _ORCA_WORKTREE_OPTION, selector, _ORCA_JSON_SWITCH], cwd)
    worktree = result.get(_ORCA_WORKTREE_KEY)

    if isinstance(worktree, dict):
        return worktree
    else:
        raise OrcaLookupError("Orca did not show the workspace")


def _read_orca_result(arguments: list[str], cwd: str | None) -> dict[str, Any]:
    """What Orca answers to a command run from the call's folder. Raises OrcaLookupError when Orca cannot run, fails,
    or answers anything but a result."""
    completed = _run_orca(arguments, cwd)
    result = _read_result(completed.stdout) if completed.returncode == 0 else None

    if result is not None:
        return result
    else:
        raise OrcaLookupError(f"Orca could not answer: {_describe_failure(completed)}")


def _run_orca(arguments: list[str], cwd: str | None) -> subprocess.CompletedProcess[str]:
    """Raises OrcaLookupError when Orca cannot run or does not answer in time."""
    try:
        return subprocess.run(
            [_ORCA_PROGRAM, *arguments],
            capture_output=True,
            text=True,
            timeout=_ORCA_TIMEOUT_SECONDS,
            check=False,
            stdin=subprocess.DEVNULL,
            cwd=cwd,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise OrcaLookupError(f"Orca could not answer: {error}") from error


def _read_result(output: str) -> dict[str, Any] | None:
    try:
        payload = json.loads(output)
    except ValueError:
        return None
    else:
        result = payload.get(_ORCA_RESULT_KEY) if isinstance(payload, dict) else None

        return result if isinstance(result, dict) else None


def _describe_failure(completed: subprocess.CompletedProcess[str]) -> str:
    return (completed.stderr.strip() or completed.stdout.strip())[:_ORCA_ERROR_LIMIT]


def _is_whole_list(result: dict[str, Any], rows: list[Any]) -> bool:
    """A list Orca cut short leaves out terminals the call may end (`truncated` and `totalCount`, Orca 1.4.283)."""
    total = result.get(_ORCA_TOTAL_KEY)
    is_terminal_rows = all(isinstance(row, dict) and isinstance(row.get(_ORCA_ROW_HANDLE_KEY), str) for row in rows)
    is_cut_short = result.get(_ORCA_TRUNCATED_KEY) is True or (isinstance(total, int) and total > len(rows))

    return is_terminal_rows and not is_cut_short


def _read_terminal(row: dict[str, Any]) -> OrcaTerminal:
    """A terminal whose connection Orca does not report counts as holding a process."""
    folder = row.get(_ORCA_ROW_FOLDER_KEY)
    title = row.get(_ORCA_ROW_TITLE_KEY)
    listed_tab = row.get(_ORCA_ROW_TAB_KEY)
    tab = listed_tab if isinstance(listed_tab, str) and listed_tab else None
    leaf = row.get(_ORCA_ROW_LEAF_KEY)
    host = row.get(_ORCA_ROW_HOST_KEY)
    has_pane = tab is not None and isinstance(leaf, str) and bool(leaf)

    return OrcaTerminal(
        handle=row[_ORCA_ROW_HANDLE_KEY],
        title=title if isinstance(title, str) else "",
        folder=Path(folder) if isinstance(folder, str) and folder else None,
        tab=tab,
        is_remote=isinstance(host, str) and host != _ORCA_LOCAL_HOST,
        is_connected=row.get(_ORCA_ROW_CONNECTED_KEY) is not False,
        pane=f"{tab}{_ORCA_PANE_SEPARATOR}{leaf}" if has_pane else None,
    )
