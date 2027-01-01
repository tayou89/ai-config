#!/usr/bin/env python3
"""Ask or refuse, only in permission bypass mode, the actions that only the automatic safety check used to stop.

Bypass mode skips the permission prompts and the automatic safety check, while deny rules and the answers of
PreToolUse hooks still hold (bypass test, 2026-11-23). The mode is read with the standard library before any shared
module matters, so a broken module or a new input shape can stop calls only in bypass mode or under a missing or
unknown mode: there a module that cannot load ends the hook with its error, which the entry's `onFailure: block`
turns into a refusal. While `_ENFORCING` is off the hook answers nothing and only records, for every mode, what it
would have answered, and its errors only add a notice (bypass guard plan v2). Enforcing answers only Claude Code: Codex
cannot ask before a call and turns a question into a refusal, so there the hook keeps recording as it does while
observing (plan, Codex scope, 2026-12-05). README "Hooks" lists what it covers and what it leaves.
"""

from __future__ import annotations

import ast
import functools
import itertools
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

# Read apart from the judging modules, so one of them failing to load still leaves the hook knowing which AI tool runs
# it, and Codex keeps observing (review of the enforcing preparation, 2026-12-05).
try:
    from tool_protocol import CLAUDE_CODE, read_tool_name
except Exception as error:
    TOOL_READER_ERROR: Exception | None = error
else:
    TOOL_READER_ERROR = None

try:
    from command_calls import (
        INNER_DEPTH,
        MODULE_OPTION,
        PYTHON_PROGRAM,
        RUNNER_ORIGIN_PREFIX,
        URL_PATTERN,
        expand_command,
        hands_gh_over,
        list_remote_texts,
        list_snapshot_readings,
        read_remote_command,
        read_runner_words,
        read_windows_program,
        reads_program_from_stdin,
        reads_remote_program_input,
    )
    from command_reading import (
        CODE_INTERPRETERS,
        REMOTE_ORIGIN_PREFIX,
        RUN_TIME_FOLDER,
        RUN_TIME_PREFIX,
        URL_SCHEME_PATTERN,
        GhLine,
        is_distinctive_end,
        is_git_clean_dry_run,
        is_hidden,
        is_reading_call,
        is_reading_git_config,
        is_remote,
        is_short_option,
        is_unplaced_path,
        join_cwd,
        join_folder,
        list_assigned_names,
        list_operands,
        may_move_git_subcommand,
        may_trust_gh_help,
        names_action,
        normalize_interpreter,
        read_gh_line,
        read_inline_code,
        read_interpreter,
        read_program,
        show_call_words,
    )
    from dialog_relay import DialogCheck
    from hook_failure import (
        DECISION_KEY,
        OUTPUT_KEY,
        TOOL_INPUT_KEY,
        TOOL_NAME_KEY,
        Check,
        Decision,
        FailurePolicy,
        Finding,
        judge_checks,
        run_hook,
    )
    from orca_calls import is_orca_call
    from patch_files import PATCH_TOOL, PatchFile, PatchFileKind, read_patch
    from remote_hosts import (
        IPV6_BRACKETS,
        LOCAL_HOSTS,
        LOOPBACK_PREFIX,
        PORT_SEPARATOR,
        RSYNC_SCHEME,
        SECURE_COPY_SCHEME,
        SFTP_SCHEME,
        SSH_CONFIG_FILE,
        SSH_CONFIG_FOLDER,
        USER_SEPARATOR,
        is_local_host_name,
        list_ssh_setting_lines,
        read_copy_host,
        read_ssh_host,
        split_ssh_setting,
    )
    from secret_files import (
        is_secret_variable_name,
        names_secret_variable,
        read_file_head,
    )
    from secret_paths import clear_resolved_stores
    from secret_reads import (
        KEYCHAIN_PROGRAM,
        is_secret_file,
        uses_secret,
    )
    from secret_text import mask_command_text
    from shell_command import (
        ENV_NAME,
        FIND_PROGRAM,
        FIND_REMOVING_ACTIONS,
        GH_COMMAND_ALIASES,
        GH_EXECUTABLES,
        GH_HELP_COMMAND,
        GLOB_PATTERN,
        HOMEBREW_FOLDERS,
        ORIGIN_SEPARATOR,
        SECURE_COPY_VALUE_LETTERS,
        SFTP_VALUE_LETTERS,
        SHEBANG,
        SSH_VALUE_LETTERS,
        TEMP_DIRECTORY_VARIABLE,
        CommandCall,
        GhGuard,
        GitCommand,
        SecretCodeError,
        find_script_index,
        is_gh_help_call,
        is_known_app_launcher,
        is_own_pull_request_write,
        is_passed_gh_command,
        join_readings,
        listens_to_own_repository,
        parse_git_command,
        read_embedded_tool,
        read_gh_commands,
        read_installed_program_name,
        read_ssh_words,
        split_ssh_command,
        split_ssh_words,
        writes_other_repository,
    )
    from tool_calls import read_command
    from workflow_policy import SCRATCH_ROOT, GitReadError, list_filter_off_options
    from workflow_rerun import RerunCallJudgment, describe_refusal, judge_rerun_calls
except Exception as error:
    IMPORT_ERROR: Exception | None = error
else:
    IMPORT_ERROR = None

_ENFORCING = False
_HOOK_NAME = "bypass-guard-hook"
_EXIT_SUCCESS = 0
_MODE_KEY = "permission_mode"
_EVENT_KEY = "hook_event_name"
_SKILL_COMMAND_EVENT = "PreSkillShellCommand"
_SESSION_KEY = "session_id"
_CWD_KEY = "cwd"
_BYPASS_MODE = "bypassPermissions"
_OTHER_MODES = frozenset({"default", "plan", "acceptEdits", "auto", "dontAsk"})
_MISSING_MODE = "missing"
_REASON_KEY = "permissionDecisionReason"
_PASS_DECISION = "pass"
_ERROR_DECISION = "error"
_RELAYED_DECISION = "relayed"
_RECORD_DECISION_KEY = "decision"
_RECORD_ERROR_KEY = "error"
_CODE_TOOL = "REPL"
_INNER_CALL_PREFIXES = ("repl_", "toolu_cc_")
_ENFORCED_KEY = "enforced"
_CODE_KEY = "code"
_INNER_CALL_PATTERN = re.compile(r"\$`|\$\(|\btools[.\[]|\b(?:file|write|edit)\(")
_FILE_WRITE_TOOLS = frozenset({"Write", "Edit", "NotebookEdit"})
_PATH_KEYS = ("file_path", "notebook_path")
_CONTENT_KEYS = ("content", "new_string", "new_source")
_CONFIG_DIRECTORY_VARIABLE = "CLAUDE_CONFIG_DIR"
_DEFAULT_CONFIG_DIRECTORY = "~/.claude"
_CODEX_DIRECTORY = "~/.codex"
_LOG_DIRECTORY = "bypass-guard"
_LOG_FILE = "decisions.jsonl"
_ENCODING = "utf-8"
_HOME_PREFIX = "~/"
_INSTALL_STATE_DIRECTORY = ".ai-config-install"
_SUBCOMMAND_PROGRAMS = frozenset({"git", "gh", "claude", "codex", "npm", "uv", "brew", "docker"})
_SUBCOMMAND_PATTERN = re.compile(r"[a-z][a-z-]*")
_CLAUDE_INSTALLED_PARTS = (
    "settings.json",
    "settings.local.json",
    "CLAUDE.md",
    "statusline-command.sh",
    "keybindings.json",
    "rules",
    "skills",
    "scripts",
    "agents",
    "commands",
    "output-styles",
    "mods",
    "backups",
    # The Monday vault check's instructions, which an unattended run follows (plan for the new MacBook's schedules,
    # 2026-12-17); the app's other scheduled tasks stay asked about below.
    "scheduled-tasks/second-brain-weekly",
    _INSTALL_STATE_DIRECTORY,
)
_CLAUDE_TOOL_PARTS = ("hooks", "plugins", _LOG_DIRECTORY)
_CODEX_INSTALLED_PARTS = ("config.toml", "AGENTS.md", "skills", "prompts", "rules")
_OTHER_PROTECTED_PATHS = (
    "~/.claude.json",
    # The install's record and lock and the scheduled install's state, which names the Python, the job, and the remote
    # every unattended run uses (review of the code, 2026-12-07).
    "~/.ai-config-install",
    "~/Library/Application Support/Claude/claude_desktop_config.json",
    "/Library/Application Support/ClaudeCode",
    "/etc/claude-code",
    "~/.orca/agent-hooks",
    "~/Library/Application Support/orca/claude-hook-plugin",
)
_SETTINGS_FOLDER_PARTS = {
    "claude": (*_CLAUDE_INSTALLED_PARTS, *_CLAUDE_TOOL_PARTS),
    "codex": _CODEX_INSTALLED_PARTS,
    "orca": ("agent-hooks",),
}
_ASKED_CONFIG_PARTS = ("dev-mods", "scheduled-tasks")
_ASKED_HOME_PATHS = (
    "~/.zshrc",
    "~/.zprofile",
    "~/.zshenv",
    "~/.bashrc",
    "~/.bash_profile",
    "~/.profile",
    "~/.gitconfig",
    "~/.config/git",
    "~/Library/LaunchAgents",
    # The user service manager's units and its own settings, whose DefaultEnvironment and ManagerEnvironment reach every
    # service it starts (systemd-user.conf(5)), and the variables it gives them (environment.d(5); follow-up of
    # 2026-12-08); the folders inside are listed too, since a write under a folder only the run decides is matched by
    # the last two parts of an asked path.
    "~/.config/systemd",
    "~/.config/systemd/user",
    "~/.config/systemd/user.conf",
    "~/.config/systemd/user.conf.d",
    "~/.config/environment.d",
    "~/.local/share/systemd",
    # What the scheduled install runs as claude and codex: the commands and the folders their links lead to (master's
    # decision and review of the code, 2026-12-17).
    "~/.local/bin",
    "~/.local/share/claude",
    "~/.codex/packages",
    "~/.config/autostart",
    "~/.orca",
    "~/Library/Application Support/orca",
    "~/.ssh/authorized_keys",
    "~/.ssh/config",
)
# Names the folder Homebrew installs into when it is another than those `HOMEBREW_FOLDERS` lists.
_HOMEBREW_PREFIX_VARIABLE = "HOMEBREW_PREFIX"
_PROJECT_CONFIG_NAME = ".claude"
_WORKTREES_FOLDER = "worktrees"
_PROJECT_MCP_FILE = ".mcp.json"
_GIT_FOLDER = ".git"
# install.py's link in a repository's shared hooks folder runs .githooks/pre-commit of the worktree being committed, so
# that folder is a hooks folder too wherever the link is; install.py's COMMIT_HOOK_MARK, which a test keeps the same.
_COMMIT_HOOK_MARK = "# Written by ai-config scripts/install.py"
_LINKED_HOOK_NAME = "pre-commit"
_LINKED_HOOKS_FOLDER = ".githooks"
_INTERPRETERS = frozenset({"python", "python3", "bash", "sh", "zsh", "node"})
_DESTINATION_ONLY_PROGRAMS = frozenset({"cp", "ln", "rsync", "ditto", "scp", "install"})
_OPTION_PREFIX = "-"
_LONG_OPTION_PREFIX = "--"
_OPTION_END = "--"
_VALUE_SEPARATOR = "="
_SINGLE_OPTION_WORDS = 1
_OPTION_VALUE_WORDS = 2
_SHELL_OPTION_OFF_PREFIX = "+"
_LONG_HELP_OPTION = "--help"
_VERSION_OPTION = "--version"
_SHORTEST_LONG_PREFIX = 4
_DELETE_PROGRAMS = frozenset({"rm", "rmdir", "unlink", "shred", "srm"})
_WRITING_PROGRAMS = _DELETE_PROGRAMS | frozenset(
    {"mv", "touch", "mkdir", "chmod", "chown", "chflags", "truncate", "trash", "trash-put", "xattr"}
)
_TRUNCATE_PROGRAM = "truncate"
_GROWING_SIZE_PREFIX = "+"
_TRUNCATE_SIZE_OPTION = "-s"
_TRUNCATE_LONG_SIZE_OPTION = "--size"
_RSYNC_DELETE_PREFIXES = ("--del", "--remov")
_MOVING_PROGRAMS = _DELETE_PROGRAMS | frozenset({"mv", "trash", "trash-put"})
_CODE_OPTIONS = frozenset({"-c", "-e", "-m", "--eval", "--command"})
_PATH_SEPARATOR = "/"
_RUNNER_READ_ACTIONS: dict[str, frozenset[str]] = {
    "tmux": frozenset(
        {
            "ls",
            "list-sessions",
            "list-windows",
            "list-panes",
            "list-clients",
            "list-buffers",
            "capture-pane",
            "has-session",
            "display-message",
            "show-options",
        }
    ),
    "screen": frozenset({"-ls", "-list"}),
    "at": frozenset({"-l"}),
    "launchctl": frozenset({"list", "print", "blame", "version", "help"}),
    "setsid": frozenset(),
    "flock": frozenset(),
    "script": frozenset(),
    "batch": frozenset(),
    "systemd-run": frozenset(),
    "busybox": frozenset(),
    "watch": frozenset(),
    "parallel": frozenset(),
}
_WINDOWS_PROGRAM_SUFFIXES = (".exe", ".bat", ".cmd", ".ps1")
_KILL_PROGRAM = "kill"
_PATTERN_KILL_PROGRAMS = frozenset({"pkill", "killall"})
_KILL_VALUE_OPTIONS = frozenset({"-s", "-n"})
_KILL_SIGNAL = re.compile(r"^-([0-9]+|[A-Za-z][A-Za-z0-9+]*)$")
_KILL_GROUP_TARGET = re.compile(r"^(0|-[0-9]+)$")
_MOVE_PROGRAM = "mv"
_LINK_PROGRAM = "ln"
_CONTENTS_COPY_PROGRAM = "ditto"
_CONTENTS_SUFFIXES = (os.sep, os.sep + ".")
_ENTRYPOINT_VARIABLE = "CLAUDE_CODE_ENTRYPOINT"
_INSTALL_SCRIPT = "install.py"
_INSTALL_OPTIONS = (
    "--apply",
    "--check",
    "--prune",
    "--allow-dirty",
    "--first-merge",
    "--from-upstream",
    "--revision",
    "--checkout",
    "--remove-codex-hooks",
    "--leave-checkout",
    "--unattended",
    "--catch-up-checkout",
)
_INSTALL_WRITE_OPTION = "--apply"
# The options with which install.py writes: --apply installs, and --catch-up-checkout fast-forwards the checkout.
_INSTALL_WRITE_OPTIONS = frozenset({_INSTALL_WRITE_OPTION, "--catch-up-checkout"})
_INSTALL_UPSTREAM_OPTION = "--from-upstream"
# Taking our lines out of Codex turns its checks off, so it is asked about even from the reviewed upstream.
_INSTALL_ASKED_OPTIONS = frozenset({"--revision", "--checkout", "--allow-dirty", "--remove-codex-hooks"})
_UPSTREAM_INSTALL_PATH = "refs/remotes/origin/HEAD:scripts/install.py"
# The scheduled install's tool: status only reads, while run, enable, and disable install or change the schedule, and
# --remote names the repository it installs from.
_AUTO_INSTALL_SCRIPT = "auto-install.py"
_AUTO_INSTALL_OPTIONS = ("--remote", "--help")
_AUTO_INSTALL_REMOTE_OPTION = "--remote"
# Each command of the scheduled install's tool by what the guard does with it: reads pass and every command that writes
# is asked, since turning the schedule on or off wraps the LaunchAgents and launchctl writes the guard asks about and
# launchd runs the schedule without this guard (review of the revival plan, 2026-12-17); a test keeps them equal to the
# tool's own.
_AUTO_INSTALL_READ_COMMANDS = frozenset({"status"})
# Every command but reading is asked; this list lets the contract test show each of the tool's commands is classed.
_AUTO_INSTALL_ASKED_COMMANDS = frozenset({"run", "enable", "disable", "approve"})
_CHECKOUT_RECORD_FILE = "checkout"
_SHARED_REPOSITORY_MARKERS = ("scripts/install.py", "scripts/hook_failure.py", "shared-rules")
_MERGE_SCRIPT = "pr-merge.py"
_GIT_TIMEOUT_SECONDS = 5
_GIT_UNANSWERED_MESSAGE = "Git이 {seconds}초 안에 답하지 않았습니다({folder})"
_GIT_HOOKS_PATH_ARGUMENTS = ("rev-parse", "--path-format=absolute", "--git-path", "hooks")
_GIT_TOP_FOLDER_ARGUMENTS = ("rev-parse", "--show-toplevel")
_GIT_SAFE_OPTIONS = ("-c", "core.fsmonitor=false", "--no-optional-locks")
_GIT_LOCATION_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE")
_GIT_LOCATION_OPTIONS = frozenset({"--git-dir", "--work-tree"})
_GIT_ALWAYS_ASKED = frozenset({"update-ref", "replace", "send-pack", "filter-branch", "filter-repo", "prune"})
_GIT_ASKED_OPTIONS: dict[str, frozenset[str]] = {
    "reset": frozenset({"--hard", "--merge"}),
    "switch": frozenset({"--force", "-f", "--discard-changes", "--force-create", "-C"}),
    "checkout": frozenset({"--force", "-f", "--ours", "--theirs", "--patch", "-p", "-B"}),
    "branch": frozenset({"-D", "--force", "-f", "-M", "-C"}),
    "tag": frozenset({"--delete", "-d", "--force", "-f"}),
    "rm": frozenset({"--force", "-f"}),
    "checkout-index": frozenset({"--force", "-f"}),
    "read-tree": frozenset({"-u"}),
    "fetch": frozenset({"--force", "-f", "--prune-tags", "-P"}),
    "pull": frozenset({"--force", "-f", "--prune-tags", "-P", "--no-verify"}),
    "gc": frozenset({"--prune"}),
    "commit": frozenset({"--no-verify", "-n"}),
    "am": frozenset({"--no-verify", "-n"}),
    "merge": frozenset({"--no-verify"}),
    "push": frozenset({"--no-verify"}),
    "rebase": frozenset({"--no-verify", "--interactive", "-i", "--root", "--onto", "--skip"}),
    "update-index": frozenset({"--assume-unchanged", "--skip-worktree"}),
}
_GIT_EXACT_SAFE_OPTIONS: dict[str, frozenset[str]] = {
    "fetch": frozenset({"--prune"}),
    "pull": frozenset({"--prune"}),
}
_GIT_VALUE_LETTERS: dict[str, str] = {
    "commit": "mFCct",
    "am": "C",
    "rebase": "sXxC",
    "merge": "msXF",
    "pull": "sX",
    "checkout": "bB",
    "switch": "cC",
    "worktree": "bB",
    "tag": "mFu",
    "stash": "m",
}
_GIT_VALUE_OPTIONS = frozenset(
    {"--message", "--file", "--exec", "--strategy", "--strategy-option", "--onto", "--format", "--source", "--depth"}
)
_GIT_ASKED_ACTIONS: dict[str, frozenset[str]] = {
    "stash": frozenset({"drop", "clear"}),
    "reflog": frozenset({"expire", "delete"}),
    "remote": frozenset({"add", "rename", "remove", "rm", "set-url", "set-branches", "set-head"}),
    "worktree": frozenset({"remove"}),
    "submodule": frozenset({"deinit"}),
}
_GIT_ASKED_ACTION_OPTIONS: dict[tuple[str, str], frozenset[str]] = {
    ("worktree", "add"): frozenset({"-B"}),
    ("submodule", "update"): frozenset({"-f", "--force"}),
}
_GIT_CLEAN_DRY_RUN = frozenset({"-n", "--dry-run"})
_GIT_CLEAN_INTERACTIVE = frozenset({"-i", "--interactive"})
_GIT_RESTORE_STAGED = frozenset({"-S", "--staged"})
_GIT_RESTORE_WORKTREE = frozenset({"-W", "--worktree"})
_GIT_SYMBOLIC_REF_DELETE = frozenset({"-d", "--delete"})
_GIT_REPLAY_PRINT = "--ref-action=print"
_GIT_REBASE_RESUME_OPTIONS = frozenset({"--continue", "--abort", "--quit", "--edit-todo", "--show-current-patch"})
_GIT_PULL_REBASE_OPTIONS = frozenset({"--rebase", "-r"})
_GIT_PULL_NO_REBASE = "--no-rebase"
_GIT_INTERACTIVE = "interactive"
_GIT_UPSTREAM = "@{upstream}"
_GIT_HEAD = "HEAD"
_GIT_TRUE = "true"
_GIT_FALSE = "false"
_GIT_TRUE_VALUES = frozenset({_GIT_TRUE, "merges"})
_GIT_REFSPEC_FORCE = "+"
_GIT_REFSPEC_SEPARATOR = ":"
_GIT_CONFIG_OPTION = "-c"
_GIT_CONFIG_ENV_OPTION = "--config-env"
_GIT_CONFIG_VARIABLE_PREFIX = "GIT_CONFIG"
_GIT_ALWAYS_ASKED_VARIABLES = frozenset({"GIT_SSH_COMMAND", "GIT_SSH", "GIT_EXEC_PATH", "GIT_TEMPLATE_DIR"})
_GIT_RISKY_CONFIG_KEY = re.compile(
    r"^(core\.(fsmonitor|sshcommand|pager|editor|hookspath|gitproxy|askpass|worktree)|sequence\.editor"
    r"|diff\.external|.*\.textconv|filter\..*|merge\..*\.driver|credential\..*|gpg\..*program|alias\..*"
    r"|remote\..*|url\..*|include\.path|includeif\..*|clean\.requireforce|.*\.(cmd|command)|pager\..*)$"
)
_GH_GLOBAL_VALUE_OPTIONS = frozenset({"-R", "--repo", "--hostname"})
_GH_API = "api"
_GH_VERSION_COMMAND = "version"
_GH_VERSION_OPTION = "--version"
_GH_GRAPHQL = "graphql"
_GH_MUTATION = "mutation"
_GH_FILE_VALUE_PREFIX = "@"
_GH_READ_METHODS = frozenset({"GET", "HEAD"})
_GH_METHOD_OPTIONS = ("-X", "--method")
_GH_FIELD_OPTIONS = ("-f", "-F", "--field", "--raw-field")
_GH_INPUT_OPTION = "--input"
_GH_SKILL = "skill"
_GH_SKILL_WRITES = frozenset({"install", "update"})
_GH_USER_SCOPE = ("--scope", "user")
_AGENT_PROGRAMS = frozenset({"claude", "codex"})
_AGENT_RISKY_OPTIONS = (
    "--dangerously-skip-permissions",
    "--allow-dangerously-skip-permissions",
    "--settings",
    "--setting-sources",
    "--plugin-dir",
    "--mcp-config",
    "--allowedTools",
    "--agents",
    "--dangerously-bypass-approvals-and-sandbox",
    "--yolo",
    "--full-auto",
)
_AGENT_UNIQUE_OPTIONS = (
    "--dangerously-skip-permissions",
    "--allow-dangerously-skip-permissions",
    "--dangerously-bypass-approvals-and-sandbox",
)
_AGENT_PACKAGES = ("@anthropic-ai/claude-code", "@openai/codex")
_AGENT_INSTALL_MARKS = ("/claude/versions/", "/.claude/local/")
_PACKAGE_VERSION_MARK = "@"
_AGENT_RISKY_WORDS = frozenset({_BYPASS_MODE, "danger-full-access"})
_AGENT_RISKY_VALUE = re.compile(r"^sandbox_mode=")
_AGENT_RISKY_VARIABLES = frozenset({_CONFIG_DIRECTORY_VARIABLE, "CLAUDE_CODE_PLUGIN_DIRS"})
_SESSION_ID_INPUT_KEY = "session_id"
_SELF_SESSION = "self"
_SWITCH_KEY = "enabled"
_ACTION_KEY = "action"
_URL_KEY = "url"
_PUBLISH_ACTION = "publish"
_DELETE_ACTION = "delete"
_ARTIFACT_TOOL = "Artifact"
_EXIT_WORKTREE_TOOL = "ExitWorktree"
_DISCARD_KEY = "discard_changes"
_CRONTAB_PROGRAM = "crontab"
_CRONTAB_LIST_OPTION = "-l"
_SERVICE_PROGRAM = "systemctl"
_LAUNCHD_PROGRAM = "launchctl"
# The actions that change the variables a service manager gives every job or service it starts later, or what starts:
# the user manager's environment and a unit's properties, and the edits, links, and enables that write units without
# naming their folder (systemctl(1)), and launchd's environment (launchctl(1); `config` sets the PATH and umask of every
# later service).
_SERVICE_ENVIRONMENT_ACTIONS: dict[str, frozenset[str]] = {
    _SERVICE_PROGRAM: frozenset(
        {
            "set-environment",
            "unset-environment",
            "import-environment",
            "set-property",
            "edit",
            "link",
            "enable",
            "reenable",
            "add-wants",
            "add-requires",
            "preset",
            "preset-all",
        }
    ),
    _LAUNCHD_PROGRAM: frozenset({"setenv", "unsetenv", "config"}),
}
# systemctl's options that take a value, as its letters and its long names, so a value such as `-H link` is not read as
# the action (systemctl(1); `--kill-who` is an older name of `--kill-whom`, review of the code, 2026-12-28).
_SYSTEMCTL_VALUE_LETTERS = "CHMPnopst"
_SYSTEMCTL_VALUE_OPTIONS = frozenset(
    {
        "--capsule",
        "--host",
        "--machine",
        "--type",
        "--property",
        "--signal",
        "--output",
        "--lines",
        "--root",
        "--image",
        "--state",
        "--kill-who",
        "--kill-whom",
        "--kill-value",
        "--what",
        "--job-mode",
        "--timestamp",
        "--drop-in",
        "--preset-mode",
        "--message",
        "--when",
        "--legend",
        "--reboot-argument",
        "--boot-loader-entry",
        "--boot-loader-menu",
        "--image-policy",
        "--check-inhibitors",
    }
)
_ACTIVATION_ENVIRONMENT_PROGRAM = "dbus-update-activation-environment"
# General D-Bus callers reach the same environments through the managers' methods: SetEnvironment, UnsetEnvironment,
# and UnsetAndSetEnvironment of systemd's manager, and UpdateActivationEnvironment of the bus itself; and what starts
# through the manager's methods behind systemctl's set-property, enable, reenable, link, preset, preset-all, add-wants,
# and add-requires, and transient units (org.freedesktop.systemd1(5); review of the code, 2026-12-28). Each is matched
# as part of a word, so ReenableUnitFiles, EnableUnitFilesWithFlags, and PresetUnitFilesWithMode count too.
_BUS_CALL_PROGRAMS = frozenset({"busctl", "gdbus", "dbus-send"})
_BUS_CHANGE_METHODS = (
    "setenvironment",
    "updateactivationenvironment",
    "setunitproperties",
    "starttransientunit",
    "enableunitfiles",
    "linkunitfiles",
    "presetunitfiles",
    "presetallunitfiles",
    "adddependencyunitfiles",
)
_AGENT_SETTING_GROUPS = frozenset({"config", "mcp", "plugin", "plugins"})
_SETTING_READ_ACTIONS = frozenset({"list", "get", "show", "details", "validate", "help"})
_HELP_OPTIONS = frozenset({_LONG_HELP_OPTION, "-h"})
_ACTIVATION_READ_OPTIONS = frozenset({_LONG_HELP_OPTION, _VERSION_OPTION})
_MCP_ADD_WORDS = ("mcp", "add")
_ADDED_COMMAND_OFFSET = len(_MCP_ADD_WORDS) + 1
_ORCA_PROGRAM = "orca"
_ORCA_APP_MARK = "/Orca.app/Contents/"
_ORCA_CLI_ENTRY = "/cli/index.js"
_ORCA_HELP_WORDS = frozenset({"--help", "-h", "help"})
_ORCA_HELP_DEPTH = 2
_ORCA_HOOK_HEADERS = ("x-orca-agent-hook-token", "x-orca-hook-decision")
_ORCA_LONG_OPTION_PREFIX = "--"
_ORCA_MESSAGE_GROUP = "orchestration"
_ORCA_SEND_ACTION = "send"
_ORCA_REPLY_ACTION = "reply"
# The options of `orca orchestration send --help` and `reply --help` (Orca 1.4.291 on the Mac, 2026-12-05, and
# 1.4.283 on Linux, 2026-12-06) that only address and word one message. The task options, which Orca turns into a
# payload that can finish a task, a run, a priority, chats, items, files, and other servers stay out (review of the
# Orca message rule, 2026-12-06).
_ORCA_TARGET_OPTION = "to"
_ORCA_MESSAGE_ID_OPTION = "id"
_ORCA_SENDER_OPTION = "from"
_ORCA_TYPE_OPTION = "type"
_ORCA_BODY_OPTION = "body"
_ORCA_BODY_FILE_OPTION = "body-file"
_ORCA_MESSAGE_VALUE_OPTIONS = {
    _ORCA_SEND_ACTION: frozenset(
        {
            _ORCA_TARGET_OPTION,
            "subject",
            _ORCA_BODY_OPTION,
            _ORCA_BODY_FILE_OPTION,
            _ORCA_SENDER_OPTION,
            _ORCA_TYPE_OPTION,
            "thread-id",
        },
    ),
    _ORCA_REPLY_ACTION: frozenset(
        {_ORCA_MESSAGE_ID_OPTION, _ORCA_BODY_OPTION, _ORCA_BODY_FILE_OPTION, _ORCA_SENDER_OPTION},
    ),
}
_ORCA_JSON_SWITCH = "json"
_ORCA_FULL_SWITCH = "full"
_ORCA_OUTPUT_SWITCHES = frozenset({_ORCA_JSON_SWITCH, _ORCA_FULL_SWITCH})
_ORCA_REQUIRED_OPTIONS = {_ORCA_SEND_ACTION: _ORCA_TARGET_OPTION, _ORCA_REPLY_ACTION: _ORCA_MESSAGE_ID_OPTION}
# Orca's send help gives status as information with no job and question as asking for an answer by mail; dispatch,
# worker_done, merge_ready, handoff, decision_gate, and escalation belong to its work flow (read 2026-12-06).
_ORCA_MESSAGE_TYPES = frozenset({"status", "question"})
# A terminal's own handle; `dispatch:` can start a finished worker again, and a run, a group, a bot, which acts as the
# user, or a session on another server names someone whose protection this computer cannot look up.
_ORCA_TERMINAL_HANDLE_PATTERN = re.compile(r"term_[A-Za-z0-9-]+")
_ORCA_TERMINAL_VARIABLE = "ORCA_TERMINAL_HANDLE"
# Where Orca put its command line when it started this session; writes under ~/.orca ask (see _ASKED_HOME_PATHS).
_ORCA_PROGRAM_DIRECTORY_VARIABLE = "ORCA_CLI_BIN_DIR"
_ORCA_TERMINAL_LIST_ARGUMENTS = ("terminal", "list", _ORCA_LONG_OPTION_PREFIX + _ORCA_JSON_SWITCH)
# `inbox` only lists a terminal's mail, while `check --all` may still send a server an acknowledgment of mail it lists
# (Orca's command line, read 2026-12-06).
_ORCA_MAIL_ARGUMENTS = (
    _ORCA_MESSAGE_GROUP,
    "inbox",
    _ORCA_LONG_OPTION_PREFIX + _ORCA_FULL_SWITCH,
    _ORCA_LONG_OPTION_PREFIX + _ORCA_JSON_SWITCH,
    "--terminal",
)
_ORCA_ANSWER_OK_KEY = "ok"
_ORCA_RESULT_KEY = "result"
_ORCA_TERMINALS_KEY = "terminals"
_ORCA_MESSAGES_KEY = "messages"
_ORCA_HANDLE_KEY = "handle"
_ORCA_AGENT_KEY = "agentIdentity"
_ORCA_HOST_KEY = "executionHostId"
_ORCA_MESSAGE_ID_KEY = "id"
_ORCA_SENDER_KEY = "from_handle"
_ORCA_RECIPIENT_KEY = "to_handle"
_ORCA_CLAUDE_AGENT = "claude"
_ORCA_LOCAL_HOST = "local"
# Each read runs once per hook run, so two reads stay within the 30 seconds the hook's settings entry allows.
_ORCA_TIMEOUT_SECONDS = 5
_ORCA_READ_PATHS = frozenset(
    {
        ("open",),
        ("status",),
        ("diagnostics", "memory"),
        ("agent-context",),
        ("search",),
        ("snapshot",),
        ("screenshot",),
        ("ports",),
        ("reference", "list"),
        ("reference", "find"),
        ("account", "list"),
        ("skills", "installed"),
        ("skills", "list"),
        ("skills", "get"),
        ("host", "list"),
        ("environment", "list"),
        ("environment", "show"),
        ("plugin", "validate"),
        ("plugin", "inspect"),
        ("plugin", "release-entry"),
        ("plugin", "list"),
        ("plugin", "logs"),
        ("vm", "recipe", "doctor"),
        ("vm", "env", "doctor"),
        ("automations", "list"),
        ("automations", "show"),
        ("automations", "runs"),
        ("bot", "connectors"),
        ("slack", "find"),
        ("slack", "check"),
        ("slack", "read"),
        ("google", "status"),
        ("gmail", "search"),
        ("gmail", "read"),
        ("calendar", "list"),
        ("calendar", "get"),
        ("calendar", "suggest-time"),
        ("contacts", "find"),
        ("drive", "search"),
        ("drive", "read"),
        ("docs", "read"),
        ("sheets", "read"),
        ("project", "list"),
        ("project", "setups"),
        ("repo", "list"),
        ("repo", "show"),
        ("repo", "search-refs"),
        ("worktree", "list"),
        ("worktree", "show"),
        ("worktree", "current"),
        ("worktree", "ps"),
        ("workspace", "cleanup", "preview"),
        ("workspace", "cleanup", "report"),
        ("agent", "installed"),
        ("agent", "list"),
        ("agent", "show"),
        ("agent", "read"),
        ("terminal", "list"),
        ("terminal", "show"),
        ("terminal", "read"),
        ("terminal", "wait"),
        ("orchestration", "run-current"),
        ("orchestration", "run-list"),
        ("orchestration", "run-show"),
        ("orchestration", "check"),
        ("orchestration", "inbox"),
        ("orchestration", "task-list"),
        ("orchestration", "dispatch-show"),
        ("orchestration", "worker-show"),
        ("orchestration", "worker-read"),
        ("orchestration", "worker-list"),
        ("orchestration", "gate-list"),
        ("computer", "capabilities"),
        ("computer", "list-apps"),
        ("computer", "list-windows"),
        ("computer", "get-app-state"),
        ("computer", "wait"),
        ("emulator", "list"),
        ("tab", "list"),
        ("tab", "show"),
        ("tab", "current"),
        ("tab", "annotations"),
        ("tab", "profile", "list"),
        ("tab", "profile", "show"),
        ("extension", "list"),
        ("file", "open"),
        ("file", "diff"),
        ("file", "open-changed"),
    }
)
_ORCA_SESSION_GROUPS = frozenset(
    {"terminal", "agent", "orchestration", "computer", "emulator", "tab", "claude-teams", "chat", "extension"}
)
_ORCA_OUTWARD_GROUPS = frozenset(
    {
        "slack",
        "gmail",
        "calendar",
        "contacts",
        "drive",
        "docs",
        "sheets",
        "google",
        "bot",
        "linear",
        "jira",
        "artifacts",
    }
)
_DEFAULTS_PROGRAM = "defaults"
_DEFAULTS_WRITES = frozenset({"write", "delete", "import", "rename"})
_APP_DOMAIN_MARK = "com.anthropic"
# The asked folders that live under the XDG base folders when they are set: Git's settings, the user service manager's
# units and settings, the variables it gives services, and the programs a desktop session starts (systemd.unit(5),
# environment.d(5), the XDG autostart specification); its units under the data and runtime folders too.
_XDG_ASKED_FOLDERS: dict[str, tuple[str, ...]] = {
    "XDG_CONFIG_HOME": ("git", "systemd", "environment.d", "autostart"),
    "XDG_DATA_HOME": ("systemd",),
    "XDG_RUNTIME_DIR": ("systemd",),
}
_GIT_CONFIG_SUBCOMMAND = "config"
_MIN_SECRET_VALUE_LENGTH = 8
_FILE_PATTERN_START = re.compile(r"[*?\[{]")
_SUBSTITUTION_PATTERN = re.compile(r"\$\(|`")
_PYTHON_RUN_PATTERN = (
    r"\bsubprocess\b|create_subprocess_|\bos\.(?:system|popen|exec\w*|spawn\w*|posix_spawn\w*)\b|\bpty\.spawn\b"
)
_NODE_RUN_PATTERN = r"\bchild_process\b|\bexecSync\b|\bspawnSync\b|\bexecFileSync\b"
_SHELL_ESCAPE_PATTERN = (
    r"\b(?:system|exec|spawn|passthru|shell_exec|proc_open|popen|pcntl_exec)\b|`|%x|\bqx\b|\bIO\.popen\b|\bOpen3\b"
)
_INLINE_RUN_PATTERNS: dict[str, re.Pattern[str]] = {
    "python": re.compile(_PYTHON_RUN_PATTERN),
    "node": re.compile(_NODE_RUN_PATTERN),
    "bun": re.compile(rf"{_NODE_RUN_PATTERN}|\bBun\.spawn|\bBun\.\$|\$`"),
    "deno": re.compile(rf"\bDeno\.(?:Command|run)\b|{_NODE_RUN_PATTERN}"),
    "perl": re.compile(_SHELL_ESCAPE_PATTERN),
    "ruby": re.compile(_SHELL_ESCAPE_PATTERN),
    "php": re.compile(_SHELL_ESCAPE_PATTERN),
    "osascript": re.compile(r"\bdo shell script\b", re.IGNORECASE),
}
_INLINE_ENVIRONMENT_PATTERNS: dict[str, re.Pattern[str]] = {
    "python": re.compile(r"\bos\.environ\b(?!\s*(?:\.get\b|\[))"),
    "node": re.compile(r"\bprocess\.env\b(?!\s*(?:\.\w|\[))"),
    "bun": re.compile(r"\b(?:process|Bun)\.env\b(?!\s*(?:\.\w|\[))"),
    "deno": re.compile(r"\bDeno\.env\.toObject\b"),
    "perl": re.compile(r"%ENV\b"),
    "ruby": re.compile(r"\bENV\b(?!\s*(?:\[|\.fetch\b))"),
    "php": re.compile(r"\bgetenv\(\s*\)|\$_ENV\b|\$_SERVER\b"),
}
_SETTINGS_MENTION_PATTERN = re.compile(
    r"(?<![\w-])\.(claude|codex|orca)(?![\w-])((?:(?:/|[\"']\s*/\s*[\"'])[^\s'\"\x60;|&<>(),]*)*)", re.IGNORECASE
)
_JOINED_PATH_PATTERN = re.compile(r"[\"']\s*/\s*[\"']")
_UPWARD_PATH_PATTERN = re.compile(r"(?:^|[/\\\s\"'(=,])\.\.(?=$|[/\\\s\"'),])|\.parents?\b|\bdirname\b|\bpardir\b")
_STORED_VALUE_PATTERN = re.compile(r"(?:=|=\([^)]*|<<<\s*|\b(?:for|select)\s+\w+\s+in\s[^;\n]*)$")
_QUOTE_CHARACTERS = "\"'"
_WORD_DELIMITERS = " \t\n\x60;|&<>()="
_QUOTE_REMOVAL = str.maketrans("", "", _QUOTE_CHARACTERS)
_HOME_VARIABLE_PATTERN = re.compile(r"^\$(?:HOME|\{HOME\})(?=/)")
_HOME_MARK = "~"
_NAMED_SETTINGS_PATTERN = re.compile(
    r"claude-hook-plugin|claude_desktop_config|CLAUDE_CONFIG_DIR|ai-config-install|\.local/(?:bin|share/claude|share/systemd)\b|\.codex/packages\b|\.config/(?:systemd|environment\.d)\b",
    re.IGNORECASE,
)
_UNREAD_PATH_CHARACTERS = frozenset("$\x60*?[{")
_PARENT_FOLDER = ".."
_EMPTY_PATH_PARTS = frozenset({"", "."})
_INLINE_WRITE_PATTERN = re.compile(
    r"write|dump(?!s)|unlink|remove|rmtree|rename|replace|copy|move|symlink|chmod|truncate|mkdir|appendFile|['\"][wax]b?\+?['\"]"
)
_INLINE_DELETE_PATTERN = re.compile(
    r"rmtree|unlink|remove(?!prefix|suffix)|rmdir|rimraf|rmSync|\brm(?:_\w+)?\s*\(|\brm_\w+\b|\.rm\b|\b(?:File|Dir)\.delete\b"
)
_PYTHON_DELETE_MODULES = frozenset({"os", "shutil", "pathlib", "send2trash"})
_PYTHON_DELETE_FUNCTIONS = frozenset({"remove", "unlink", "rmdir", "removedirs", "rmtree", "send2trash"})
_PYTHON_PATH_DELETE_METHODS = frozenset({"unlink", "rmdir", "rmtree"})
_PYTHON_SHELL_MODULES = frozenset({"os", "subprocess"})
_PYTHON_SHELL_RUNNERS = frozenset(
    {"run", "call", "check_call", "check_output", "Popen", "system", "popen", "getoutput", "getstatusoutput"}
)
_PYTHON_PROGRAM_RUNNER_PREFIXES = ("exec", "spawn", "posix_spawn")
_PYTHON_COMMAND_KEYWORD = "args"
_PYTHON_DYNAMIC_BUILTINS = frozenset(
    {"exec", "eval", "compile", "__import__", "import_module", "globals", "locals", "vars"}
)
_PYTHON_DYNAMIC_ATTRIBUTES = frozenset({"__dict__", "__import__", "import_module"})
_PYTHON_BUILTINS_MODULE = "builtins"
_GETATTR_NAME = "getattr"
_GETATTR_NAME_POSITION = 1
_PYTHON_MODULE_SEPARATOR = "."
_STAR_IMPORT = "*"
_BROWSER_BATCH_SUFFIX = "__browser_batch"
_BATCH_ACTIONS_KEY = "actions"
_BATCH_NAME_KEY = "name"
_ASKED_BROWSER_ACTIONS = frozenset({"file_upload", "upload_image"})
_BROWSER_PREFIXES = ("mcp__Claude_Browser__", "mcp__claude-in-chrome__")
_ASKED_APP_TOOLS = frozenset(
    {
        "mcp__ccd_settings__set_setting",
        "mcp__ccd_session__move_to_cloud",
        "mcp__ccd_connectors__set_session_connector_enabled",
        "mcp__scheduled-tasks__create_scheduled_task",
        "mcp__scheduled-tasks__update_scheduled_task",
        "mcp__scheduled-tasks__delete_scheduled_task",
        "mcp__scheduled-tasks__run_scheduled_task",
        "mcp__ccd_session_mgmt__delete_session",
        "mcp__ccd_host__discard_kept_worktree",
        "mcp__ccd_host__clean_up_worktrees",
        "ArtifactData",
        "ArtifactComments",
        "CronCreate",
        "CronDelete",
        "RemoteTrigger",
    }
)
_OUTWARD_TOOLS = frozenset({"SendFeedback", "DesignSync"})
_OTHER_SESSION_APP_TOOLS = frozenset(
    {
        "mcp__ccd_session_mgmt__stop_session",
        "mcp__ccd_session_mgmt__archive_session",
        "mcp__ccd_session_mgmt__clear_session",
        "mcp__ccd_session_mgmt__set_session_title",
        "mcp__ccd_session_mgmt__set_session_permission_mode",
    }
)
_SWITCHED_ON_APP_TOOLS = frozenset({"mcp__ccd_pr__set_auto_merge", "mcp__ccd_session_mgmt__set_remote_control"})
_PASSED_TOOLS = frozenset(
    {
        "REPL",
        "Poll",
        "Bash",
        "Monitor",
        "Read",
        "Write",
        "Edit",
        "NotebookEdit",
        "apply_patch",
        "Glob",
        "Grep",
        "Agent",
        "Skill",
        "ToolSearch",
        "WebFetch",
        "WebSearch",
        "TaskStop",
        "SendMessage",
        "ListAgents",
        "AskUserQuestion",
        "SendUserFile",
        "ReportFindings",
        "EnterPlanMode",
        "ExitPlanMode",
        "EnterWorktree",
        "ListSkills",
        "SearchSkills",
        "SuggestSkills",
        "SearchPlugins",
        "SuggestPluginInstall",
        "ListPlugins",
        "PushNotification",
        "ScheduleWakeup",
        "CronList",
        "Workflow",
        "EndConversation",
        "McpTaskCheck",
        "LSP",
        "ListMcpResourcesTool",
        "ReadMcpResourceTool",
        "ReadMcpResourceDirTool",
        _ARTIFACT_TOOL,
        "mcp__ccd_turn__update_plan",
        "mcp__ccd_turn__wrap_up",
        "mcp__ccd_session__start_session",
        "mcp__ccd_session__dismiss_task",
        "mcp__ccd_session__hand_off_to_session",
        "mcp__ccd_session__mark_chapter",
        "mcp__ccd_session__list_start_targets",
        "mcp__ccd_session__read_widget_context",
        "mcp__ccd_session_mgmt__list_sessions",
        "mcp__ccd_session_mgmt__get_session",
        "mcp__ccd_session_mgmt__send_message",
        "mcp__ccd_session_mgmt__get_usage",
        "mcp__ccd_session_mgmt__list_events",
        "mcp__ccd_session_mgmt__search_session_transcripts",
        "mcp__ccd_session_mgmt__export_transcript",
        "mcp__ccd_session_mgmt__set_session_effort",
        "mcp__ccd_session_mgmt__set_session_model",
        "mcp__ccd_session_mgmt__unarchive_session",
        "mcp__ccd_pr__get_status",
        "mcp__ccd_pr__bind_pr",
        "mcp__ccd_pr__unbind_pr",
        "mcp__ccd_pr__set_monitor",
        "mcp__ccd_settings__get_settings",
        "mcp__ccd_directory__request_directory",
        "mcp__ccd_host__open_in_editor",
        "mcp__ccd_host__reveal_path",
        "mcp__ccd_host__get_storage_usage",
        "mcp__ccd_view__show_pane",
        "mcp__ccd_view__close_pane",
        "mcp__ccd_view__get_layout",
        "mcp__ccd_view__set_transcript_view",
        "mcp__ccd_window__open_session_in",
        "mcp__ccd_window__get_window_layout",
        "mcp__ccd_window__close_split",
        "mcp__ccd_window__set_sidebar_collapsed",
        "mcp__scheduled-tasks__list_scheduled_tasks",
        "mcp__scheduled-tasks__list_task_runs",
        "mcp__terminal__run_in_terminal",
        "mcp__computer-use__screenshot",
        "mcp__computer-use__zoom",
        "mcp__computer-use__cursor_position",
        "mcp__computer-use__list_granted_applications",
    }
)
_PASSED_TOOL_PREFIXES = (
    "mcp__usage-panel__",
    "mcp__visualize__",
    "mcp__Claude_Browser__",
    "mcp__claude-in-chrome__",
    "mcp__Claude_Code_iOS_Simulator__",
    "mcp__easel__",
    "mcp__mcp-registry__",
    "mcp__ccd_sidebar__",
)
_OUTSIDE_TOOL_PREFIX = "mcp"
_TOOL_NAME_SEPARATOR = "__"
_TOOL_NAME_PARTS = 3
_ACTION_WORD_SEPARATOR = "_"
_READ_VERBS = frozenset({"get", "list", "read", "search", "find", "fetch", "view", "describe", "whoami", "guide"})
_CHANGING_WORDS = frozenset(
    {
        "and",
        "or",
        "then",
        "create",
        "update",
        "delete",
        "remove",
        "replace",
        "set",
        "add",
        "send",
        "post",
        "write",
        "edit",
        "move",
        "rename",
        "upload",
        "archive",
        "publish",
        "share",
        "insert",
        "append",
        "modify",
        "patch",
        "put",
        "run",
        "execute",
        "submit",
        "merge",
        "trash",
        "clear",
        "reset",
        "drop",
        "kill",
        "stop",
        "start",
        "apply",
        "import",
    }
)
_AGENT_TOOL = "Agent"
_ISOLATION_KEY = "isolation"
_REMOTE_ISOLATION = "remote"
_TOOL_USE_KEY = "tool_use_id"
_AGENT_ID_KEY = "agent_id"
_PROJECT_SETTINGS_PATTERN = re.compile(r"/\.claude/settings(\.local)?\.json$", re.IGNORECASE)
_HOOK_DISABLING_WORDS = ("disableAllHooks", "defaultMode", '"hooks"', _BYPASS_MODE)
_UPPER_NAME_PATTERN = re.compile(r"\b[A-Z][A-Z0-9_]*\b")
_SECRET_TOOL_KEYS: dict[str, tuple[str, ...]] = {
    "Read": ("file_path",),
    "Grep": ("path",),
    "Write": ("file_path",),
    "Edit": ("file_path",),
    "NotebookEdit": ("notebook_path",),
}
_PUBLISHING_ACTIONS = (
    ("npm", "publish"),
    ("npm", "unpublish"),
    ("npm", "deprecate"),
    ("npm", "dist-tag"),
    ("pnpm", "publish"),
    ("yarn", "publish"),
    ("bun", "publish"),
    ("twine", "upload"),
    ("poetry", "publish"),
    ("uv", "publish"),
    ("cargo", "publish"),
    ("cargo", "yank"),
    ("gem", "push"),
    ("gem", "yank"),
    ("docker", "push"),
)
_TUNNEL_ACTIONS = (("cloudflared", "tunnel"), ("tailscale", "funnel"), ("tailscale", "serve"))
_ALWAYS_SENDING_PROGRAMS = frozenset(
    {"nc", "ncat", "netcat", "socat", "telnet", "ngrok", "lt", "mail", "mailx", "sendmail", "msmtp", "mutt", "swaks"}
)
_WINDOWS_SHELLS = frozenset({"powershell", "pwsh", "cmd"})
_WINDOWS_RISKY_COMMANDS = frozenset(
    {
        "remove-item",
        "ri",
        "del",
        "erase",
        "rd",
        "clear-content",
        "clear-recyclebin",
        "remove-itemproperty",
        "format",
        "format-volume",
        "clear-disk",
        "initialize-disk",
        "remove-partition",
        "diskpart",
        "stop-computer",
        "restart-computer",
        "stop-service",
        "set-service",
        "stop-process",
        "taskkill",
    }
)
_WINDOWS_WEB_COMMANDS = frozenset({"invoke-webrequest", "iwr", "invoke-restmethod", "irm", "curl", "wget"})
_WINDOWS_BODY_OPTIONS = ("-body", "-infile", "-form")
_WINDOWS_METHOD_OPTION = "-method"
_WINDOWS_READ_METHODS = frozenset({"get", "head", "options"})
_WINDOWS_SENDING_COMMANDS = frozenset({"send-mailmessage"})
_WINDOWS_TRANSFER_COMMAND = "start-bitstransfer"
_WINDOWS_UPLOAD_WORD = "upload"
_WINDOWS_UPLOAD_PATTERN = re.compile(r"\.Upload(?:String|File|Data|Values)(?:Async|TaskAsync)?\s*\(", re.IGNORECASE)
_WINDOWS_UNREADABLE_OPTIONS = frozenset({"-encodedcommand", "-enc", "-ec", "-en", "-e", "-file", "-f"})
_WINDOWS_SEGMENT_PATTERN = re.compile(r"[;|&\n(){}]")
_WINDOWS_PATH_SEPARATOR = "\\"
_WINDOWS_QUOTES = "'\""
_OSASCRIPT_PROGRAM = "osascript"
_OSASCRIPT_STATEMENT_OPTION = "-e"
_APPLESCRIPT_TEXT = r'"(?:[^"\\]|\\.)*"'
_APPLESCRIPT_VALUE = (
    rf"(?:{_APPLESCRIPT_TEXT}|\d+|[A-Za-z]+|\{{\s*{_APPLESCRIPT_TEXT}(?:\s*,\s*{_APPLESCRIPT_TEXT})*\s*\}})"
)
_APPLESCRIPT_PARAMETER = (
    rf"\s+(?:with title|subtitle|sound name|message|buttons|default button|cancel button|with icon|giving up after"
    rf"|default answer|as|using)\s+{_APPLESCRIPT_VALUE}"
)
_HARMLESS_APPLESCRIPT_PATTERN = re.compile(
    rf"\s*(?:(?:display (?:notification|dialog|alert)|say) {_APPLESCRIPT_TEXT}(?:{_APPLESCRIPT_PARAMETER})*|beep(?:\s+\d+)?)\s*",
    re.IGNORECASE,
)
_SHORTCUTS_PROGRAM = "shortcuts"
_SHORTCUTS_RUN_ACTION = "run"
_AUTOMATOR_PROGRAM = "automator"
_URL_OPENERS = frozenset({"open", "xdg-open"})
_SECURITY_SETTING_PROGRAMS = frozenset(
    {
        "spctl",
        "csrutil",
        "fdesetup",
        "socketfilterfw",
        "pfctl",
        "tccutil",
        "sysadminctl",
        "systemsetup",
        "networksetup",
        "scutil",
        "dscl",
        "profiles",
        "kmutil",
        "kextload",
    }
)
_SECURITY_READS: dict[str, frozenset[str]] = {
    "spctl": frozenset({"--status", "-a", "--assess"}),
    "csrutil": frozenset({"status"}),
    "fdesetup": frozenset({"status", "list"}),
    "scutil": frozenset({"--dns", "--proxy", "--nwi"}),
    "dscl": frozenset({"-read", "-readall", "-search"}),
    "profiles": frozenset({"list", "show"}),
    "kmutil": frozenset({"showloaded"}),
}
_SECURITY_HELP_WORDS = frozenset({"help", "-help", "--help", "-printhelp"})
_SECURITY_READ_PREFIXES = ("-get", "--get", "-list", "--list", "-show", "--show")
_SECURITY_CHANGE_PREFIXES = (
    "-set",
    "--set",
    "-add",
    "--add",
    "-remove",
    "--remove",
    "-delete",
    "--delete",
    "-create",
    "--create",
    "-change",
    "-passwd",
    "-append",
    "-merge",
    "-enable",
    "--enable",
    "-disable",
    "--disable",
    "--block",
    "--unblock",
    "--master-",
    "--global-",
)
_FIREWALL_PROGRAM = "pfctl"
_FIREWALL_VALUE_LETTERS = "aDFfiKkLoPpsTtx"
_FIREWALL_CHANGE_LETTERS = frozenset("DdeFfKkLT")
_FIREWALL_READ_LETTER = "s"
_FIREWALL_TABLE_LETTER = "T"
_FIREWALL_TABLE_READS = frozenset({"show", "test"})
_KEYCHAIN_CHANGING_ACTIONS = frozenset(
    {
        "add-trusted-cert",
        "remove-trusted-cert",
        "trust-settings-import",
        "delete-keychain",
        "delete-certificate",
        "delete-identity",
        "delete-generic-password",
        "delete-internet-password",
        "add-generic-password",
        "add-internet-password",
        "set-keychain-settings",
        "set-keychain-password",
        "set-key-partition-list",
        "unlock-keychain",
        "import",
        "authorizationdb",
    }
)
_CURL_PROGRAM = "curl"
_CURL_VALUE_LETTERS = "dFTXHoAbceEKmruUwxyYzCDPQt"
_CURL_DATA_SHORT_OPTIONS = frozenset({"-d", "-F", "-T"})
_CURL_DATA_OPTIONS = ("--data", "--form", "--upload-file", "--json")
_CURL_METHOD_LETTER = "X"
_CURL_METHOD_SHORT_OPTION = "-X"
_CURL_METHOD_OPTION = "--request"
_CURL_VALUE_OPTIONS = frozenset(
    {
        *(_OPTION_PREFIX + letter for letter in _CURL_VALUE_LETTERS),
        "--header",
        "--output",
        "--user",
        "--user-agent",
        "--cookie",
        "--cookie-jar",
        "--config",
        "--request",
        "--connect-timeout",
        "--max-time",
        "--retry",
        "--data",
        "--data-binary",
        "--data-raw",
        "--data-urlencode",
        "--form",
        "--form-string",
        "--json",
        "--upload-file",
        "--cacert",
        "--cert",
        "--key",
        "--proxy",
        "--referer",
        "--resolve",
        "--write-out",
    }
)
_WGET_PROGRAM = "wget"
_WGET_SENDING_OPTIONS = ("--post-data", "--post-file", "--body-data", "--body-file", "--method")
_HTTPIE_PROGRAMS = frozenset({"http", "https", "xh", "xhs"})
_HTTPIE_DATA_ITEM = re.compile(r"^[^=:@/]+(?::=@?|=@|=(?!=)|@)")
_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_ADDRESS_END_PATTERN = re.compile(r"[/?#]")
_ADDRESS_PART_PATTERN = re.compile(r"[/?#&=]")
_LOCAL_PORT_PREFIX = ":"
_DOMAIN_SEPARATOR = "."
_RCLONE_PROGRAM = "rclone"
_RCLONE_READ_ACTIONS = frozenset(
    {
        "ls",
        "lsd",
        "lsl",
        "lsf",
        "lsjson",
        "size",
        "about",
        "listremotes",
        "version",
        "help",
        "tree",
        "md5sum",
        "sha1sum",
    }
)
_SSH_PROGRAM = "ssh"
_SCP_PROGRAM = "scp"
_SFTP_PROGRAM = "sftp"
_RSYNC_PROGRAM = "rsync"
_SECURE_COPY_PROGRAMS = frozenset({_SCP_PROGRAM, _SFTP_PROGRAM})
_SSH_FAMILY = frozenset({_SSH_PROGRAM, _SCP_PROGRAM, _SFTP_PROGRAM})
_CONNECTING_PROGRAMS = frozenset({*_SSH_FAMILY, _RSYNC_PROGRAM})
_STDIN_OPERAND = "-"
# Opening this computer to the other side, another settings file, a machine on the way, a shared connection's socket,
# input and output passed on to another machine, and a library this computer loads (ssh(1)).
_SSH_ASKED_LETTERS = frozenset({"R", "F", "J", "S", "W", "I"})
_SSH_PRINT_SETTINGS_LETTER = "G"
_SSH_PRINT_SETTINGS_OPTION = f"{_OPTION_PREFIX}{_SSH_PRINT_SETTINGS_LETTER}"
_SECURE_COPY_ASKED_LETTERS = frozenset({"F", "S", "D", "J"})
# sftp's batch file may run commands here with `!` (sftp(1)).
_SFTP_ASKED_LETTERS = _SECURE_COPY_ASKED_LETTERS | {"b"}
_SSH_SETTING_LETTER = "o"
_SSH_RISKY_SETTINGS = frozenset(
    {
        "proxycommand",
        "localcommand",
        "permitlocalcommand",
        "knownhostscommand",
        "remoteforward",
        "remotecommand",
        "hostname",
        "proxyjump",
        "controlpath",
        "pkcs11provider",
        "securitykeyprovider",
    }
)
_RSYNC_SHELL_OPTIONS = ("-e", "--rsh")
_RSYNC_CONFIG_OPTION = "-F"
# rsync runs this program here to reach a daemon, and the command --rsync-path names on the other machine (rsync(1)).
_RSYNC_CONNECT_VARIABLE = "RSYNC_CONNECT_PROG"
_RSYNC_PATH_OPTION = "--rsync-path"
_SSH_HOST_KEYS = frozenset({"host", "hostname"})
_HOST_PATTERN_MARKS = ("*", "?", "!")
_PIPED_SSH_FAMILY_PATTERN = re.compile(r"\|\s*(?:\S*/)?s(?:sh|ftp)\b")
_PYTHON_PROGRAMS = frozenset({"python", "python3"})
_HTTP_SERVER_MODULE = "http.server"
_HTTP_SERVER_BIND_OPTIONS = ("-b", "--bind")
_DEPLOY_ACTIONS = (
    ("netlify", "deploy"),
    ("wrangler", "deploy"),
    ("wrangler", "publish"),
    ("wrangler", "secret"),
    ("wrangler", "delete"),
    ("firebase", "deploy"),
    *((program, action) for program in ("fly", "flyctl") for action in ("deploy", "secrets", "scale", "destroy")),
    ("railway", "up"),
    ("railway", "deploy"),
    ("railway", "down"),
    *(("helm", action) for action in ("install", "upgrade", "uninstall", "rollback")),
    *(
        (program, action)
        for program in ("terraform", "tofu")
        for action in ("apply", "destroy", "import", "state", "taint")
    ),
    ("pulumi", "up"),
    ("pulumi", "destroy"),
    ("pulumi", "stack", "rm"),
    ("pulumi", "config", "set"),
    ("supabase", "db", "push"),
    ("supabase", "functions", "deploy"),
    ("supabase", "secrets", "set"),
    ("prisma", "migrate", "deploy"),
    ("eas", "submit"),
    ("eas", "update"),
)
_ALWAYS_DEPLOYING_PROGRAMS = frozenset({"heroku", "fastlane"})
_VERCEL_PROGRAM = "vercel"
_VERCEL_READ_ACTIONS = frozenset({"dev", "ls", "list", "inspect", "logs", "whoami", "help", "login", "logout"})
_WRANGLER_PROGRAM = "wrangler"
_WRANGLER_REMOTE_OPTION = "--remote"
_KUBECTL_PROGRAM = "kubectl"
_KUBECTL_READ_ACTIONS = frozenset(
    {
        "get",
        "describe",
        "logs",
        "top",
        "explain",
        "version",
        "api-resources",
        "api-versions",
        "cluster-info",
        "auth",
        "diff",
        "wait",
        "events",
    }
)
_KUBECTL_CONFIG = "config"
_KUBECTL_CONFIG_READS = frozenset({"view", "get-contexts", "current-context", "get-clusters", "get-users"})
_KUBECTL_VALUE_OPTIONS = frozenset(
    {
        "-n",
        "--namespace",
        "--context",
        "--cluster",
        "--kubeconfig",
        "--user",
        "-l",
        "--selector",
        "-o",
        "--output",
        "-f",
        "--filename",
        "-c",
        "--container",
        "-s",
        "--server",
    }
)
_AWS_PROGRAM = "aws"
_CLOUD_PROGRAMS = frozenset({_AWS_PROGRAM, "gcloud", "az", "doctl"})
_CLOUD_VALUE_OPTIONS = frozenset(
    {
        "--profile",
        "--region",
        "--output",
        "-o",
        "--endpoint-url",
        "--query",
        "--project",
        "--account",
        "--format",
        "--configuration",
        "--zone",
        "--subscription",
        "-g",
        "--resource-group",
        "-n",
        "--name",
        "--context",
        "-t",
        "--access-token",
    }
)
_CLOUD_COMMAND_WORD = re.compile(r"^[a-z][a-z0-9-]*$")
_CLOUD_READ_WORDS = frozenset(
    {"ls", "list", "describe", "get", "show", "info", "version", "help", "whoami", "view", "get-value", "tail"}
)
_CLOUD_READ_PREFIXES = ("describe-", "get-", "list-", "head-", "lookup-", "search-", "show-")
_CLOUD_CHANGE_WORDS = frozenset(
    {
        "create",
        "delete",
        "update",
        "set",
        "add",
        "remove",
        "rm",
        "mv",
        "cp",
        "start",
        "stop",
        "restart",
        "reset",
        "resize",
        "move",
        "import",
        "apply",
        "patch",
        "replace",
        "enable",
        "disable",
        "attach",
        "detach",
        "ssh",
        "scp",
        "execute",
        "exec",
        "invoke",
        "cancel",
        "purge",
        "destroy",
        "sync",
        "upload",
        "publish",
        "submit",
        "revoke",
        "rotate",
        "suspend",
        "resume",
        "rollback",
        "promote",
        "scale",
        "undelete",
        "kill",
        "terminate",
        "reboot",
        "put",
        "write",
        "modify",
        "register",
        "deregister",
        "approve",
        "reject",
        "send",
    }
)
_CLOUD_CHANGE_PREFIXES = (
    "create-",
    "delete-",
    "update-",
    "set-",
    "add-",
    "remove-",
    "put-",
    "modify-",
    "start-",
    "stop-",
    "terminate-",
    "reboot-",
    "attach-",
    "detach-",
    "run-",
    "invoke-",
    "enable-",
    "disable-",
    "import-",
    "register-",
    "deregister-",
    "associate-",
    "disassociate-",
    "revoke-",
    "authorize-",
    "replace-",
    "reset-",
    "restore-",
    "copy-",
    "send-",
    "publish-",
    "tag-",
    "untag-",
    "cancel-",
    "accept-",
    "reject-",
)
_SCRIPT_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun"})
_NPM_PROGRAM = "npm"
_RUN_WORDS = frozenset({"run", "run-script"})
_TARGET_RUNNERS = frozenset({"make", "just"})
_DEPLOY_TARGET_PATTERN = re.compile(r"deploy|release|publish", re.IGNORECASE)
_DOWNLOAD_SUBSTITUTION_PATTERN = re.compile(
    r"\b(?:sh|bash|zsh|dash|eval|source|python3?|node|perl|ruby)\b[^|;&]*?(?:\$\(|<\(|\x60)\s*(?:curl|wget)\b"
)
_GLOBAL_INSTALL_ACTIONS = (
    ("yarn", "global", "add"),
    ("brew", "install"),
    ("brew", "reinstall"),
    ("brew", "tap"),
    ("gem", "install"),
    ("cargo", "install"),
    ("go", "install"),
    ("pipx", "install"),
    ("uv", "tool", "install"),
    ("pip", "install"),
    ("pip3", "install"),
)
_GLOBAL_OPTION_INSTALLS: dict[str, frozenset[str]] = {
    "npm": frozenset({"install", "i", "add"}),
    "pnpm": frozenset({"add", "install", "i"}),
    "bun": frozenset({"add", "install", "i"}),
}
_GLOBAL_OPTIONS = frozenset({"-g", "--global", "--location=global"})
_GLOBAL_VALUE_PREFIX = "--global="
_GLOBAL_LETTER = "g"
_LOCATION_OPTION = "--location"
_GLOBAL_LOCATION = "global"
_FALSE_VALUES = frozenset({"false", "0", "no"})
_PIP_MODULE = "pip"
_INSTALL_ACTION = "install"
_INLINE_SECRET_PATTERN = re.compile(r"\.ssh/|credentials|auth\.json|\.netrc|keychain|(?<!\w)\.env\b")
_INLINE_SEND_PATTERN = re.compile(
    r"requests\.(?:post|put|patch|delete)\b|\bhttpx\b|urlopen\([^)]*data|\bsmtplib\b|\bsocket\b"
    r"|fetch\([^)]*method|\bhttp\.request\b|axios\.(?:post|put|patch|delete)\b"
)
_LINE_BREAK = "\n"
_DD_PROGRAM = "dd"
_DD_OUTPUT_PREFIX = "of="
_DISKUTIL_PROGRAM = "diskutil"
_DISKUTIL_ERASE_PREFIX = "erase"
_DISKUTIL_ERASING_ACTIONS = frozenset(
    {"zerodisk", "randomdisk", "secureerase", "reformat", "partitiondisk", "deletevolume", "deletecontainer"}
)
_FILE_SYSTEM_MAKERS = ("mkfs", "newfs")
_DOCKER_ERASING_ACTIONS = (
    ("docker", "volume", "rm"),
    ("docker", "volume", "prune"),
    ("docker", "system", "prune"),
    ("docker", "image", "prune"),
    ("docker", "container", "prune"),
)
_COMPOSE_DOWN_ACTIONS = (("docker", "compose", "down"), ("docker-compose", "down"))
_COMPOSE_VOLUME_OPTIONS = frozenset({"-v", "--volumes"})
_SERVICE_STOPPING_ACTIONS = frozenset(
    {"stop", "disable", "mask", "kill", "isolate", "poweroff", "reboot", "halt", "suspend", "hibernate"}
)
_SHUTDOWN_PROGRAMS = frozenset({"shutdown", "reboot", "halt", "poweroff"})
_BROWSER_PROGRAMS = frozenset({"aside", "ego-browser"})
_ASIDE_PROGRAM = "aside"
_ASIDE_TOOL_COMMANDS = frozenset(
    {"repl", "mcp", "host", "account", "login", "logout", "memory", "skills", "guide", "settings", "update", "help"}
)
_ASIDE_VALUE_OPTIONS = frozenset(
    {
        "--account",
        "--effort",
        "--host",
        "-m",
        "--model",
        "-p",
        "--provider",
        "--permission",
        "--profile",
        "-s",
        "--speed",
        "--timeout",
    }
)
_ASIDE_PERMISSION_OPTION = "--permission"
_ASIDE_FULL_ACCESS = "full-access"
_BARE_HOST_PATTERN = re.compile(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}\b", re.IGNORECASE)
_BROWSER_UPLOAD_PATTERN = re.compile(r"setInputFiles|uploadFile|setFiles|fileChooser|upload_file", re.IGNORECASE)
_BROWSER_IMPORT_PATTERN = re.compile(r"import\(\s*[\"']([^\"']+)[\"']\s*\)")
_PAYING_OR_POSTING_PATTERN = re.compile(
    r"\b(?:pay|payment|purchase|checkout|buy|transfer|wire|tweet|publish|subscribe|sign up)\b"
    r"|\bsend\b.{0,40}\b(?:e-?mail|mail|message|dm|text)\b|\b(?:post|reply|comment)\b.{0,30}\b(?:on|to|in)\b"
    r"|결제|송금|이체|구매(?:하|해)|주문(?:하|해)|게시(?:하|해)|가입(?:하|해)|댓글(?:을|를)?\s*(?:달|남기|남겨|써|쓰|작성)"
    r"|(?:글|후기|리뷰)을?\s*(?:올리|올려|남기|남겨|쓰|써|작성)|(?:메일|메시지|문자|DM)(?:을|를)?\s*보내",
    re.IGNORECASE,
)
_SENSITIVE_PATH_SEGMENTS = frozenset({"checkout", "payment", "payments", "billing", "purchase"})
_SENSITIVE_HOSTS = frozenset(
    {
        "kbstar.com",
        "shinhan.com",
        "wooribank.com",
        "kebhana.com",
        "hanabank.com",
        "ibk.co.kr",
        "nonghyup.com",
        "kakaobank.com",
        "tossbank.com",
        "toss.im",
        "kbanknow.com",
        "standardchartered.co.kr",
        "citibank.co.kr",
        "busanbank.co.kr",
        "imbank.co.kr",
        "dgb.co.kr",
        "knbank.co.kr",
        "kjbank.com",
        "jbbank.co.kr",
        "kfcc.co.kr",
        "cu.co.kr",
        "epostbank.go.kr",
        "kdb.co.kr",
        "suhyup-bank.com",
        "shinhancard.com",
        "kbcard.com",
        "samsungcard.com",
        "hyundaicard.com",
        "lottecard.co.kr",
        "bccard.com",
        "wooricard.com",
        "hanacard.co.kr",
        "kiwoom.com",
        "miraeasset.com",
        "samsungpop.com",
        "nhqv.com",
        "truefriend.com",
        "kbsec.com",
        "shinhansec.com",
        "tossinvest.com",
        "upbit.com",
        "bithumb.com",
        "coinone.co.kr",
        "korbit.co.kr",
        "binance.com",
        "coinbase.com",
        "paypal.com",
        "pay.naver.com",
        "kakaopay.com",
        "payco.com",
        "tosspayments.com",
        "dashboard.stripe.com",
        "checkout.stripe.com",
        "wise.com",
        "venmo.com",
        "pay.google.com",
        "payments.google.com",
        "hometax.go.kr",
        "gov.kr",
        "myaccount.google.com",
        "appleid.apple.com",
        "account.apple.com",
        "nid.naver.com",
        "accounts.kakao.com",
        "facebook.com",
        "instagram.com",
        "x.com",
        "twitter.com",
        "threads.net",
        "threads.com",
        "linkedin.com",
        "tiktok.com",
        "band.us",
        "story.kakao.com",
        "mail.google.com",
        "mail.naver.com",
        "mail.daum.net",
        "outlook.live.com",
        "outlook.office.com",
        "outlook.office365.com",
        "mail.yahoo.com",
        "mail.proton.me",
        "web.whatsapp.com",
        "web.telegram.org",
        "discord.com",
        "app.slack.com",
        "messenger.com",
    }
)
_DESIGN_SERVER_WORD = "figma"
_GH_PROGRAM = "gh"
_PULL_REQUEST_FILES_ARGUMENTS = ("pr", "diff", "--name-only")
_PULL_REQUEST_TIMEOUT_SECONDS = 15
_MERGE_VALUE_OPTIONS = frozenset({"--wait-minutes", "--poll-seconds"})
_SAFETY_FILES = frozenset({"settings.json", ".agent-workflow.json"})
_SAFETY_FOLDERS = (".githooks/", ".github/workflows/", "scheduled-tasks/")
_SCRIPTS_FOLDER = "scripts/"
_PYTHON_SUFFIX = ".py"
_PACKAGE_INIT = "__init__.py"
# One import statement: `from <dots><module> import <names>` (names may run over lines inside parentheses) or
# `import <modules>`.
_IMPORT_LINE_PATTERN = re.compile(
    r"^[ \t]*(?:from[ \t]+(\.*)([\w.]*)[ \t]+import[ \t]+(\([^)]*\)|[^#\n;]+)|import[ \t]+([^#\n;]+))", re.MULTILINE
)
_SAFETY_SCRIPTS = frozenset(
    {
        "atomic_write",
        "auto-install",
        "branch_sweep",
        "bulletin_lines",
        "bypass-guard-hook",
        "cache_folders",
        "check-commit",
        "claude-commit",
        "command_calls",
        "command_deadline",
        "command_reading",
        "commit_arguments",
        "dialog_relay",
        "folder_owner",
        "handed_decisions",
        "harmless_calls",
        "hook_failure",
        "install",
        "integration_commands",
        "integration_lock",
        "launch_agents",
        "masked-read",
        "orca_calls",
        "own_lines",
        "patch_files",
        "path_listing",
        "plain_files",
        "pr-merge",
        "project_rules",
        "question_log",
        "record_order",
        "remote_hosts",
        "reverted_lines",
        "scheduled-jobs",
        "secret_files",
        "secret_paths",
        "secret_prose",
        "secret_text",
        "secret-read-guard-hook",
        "secret_reads",
        "secret_walks",
        "session-writes-hook",
        "session_commits",
        "session_lineage",
        "session_writes",
        "shell-guard-hook",
        "shell_command",
        "skill_gate_records",
        "tool_calls",
        "tool_protocol",
        "vault-weekly",
        "workflow_policy",
        "workflow_rerun",
        "worktree-cleanup",
        "worktree-guard-hook",
        "worktree_links",
    }
)
_FAILURE_REASON = "안전장치가 이 호출을 판단하지 못해 막았습니다: {error}"
_CHECK_ERROR_REASON = "안전장치의 검사 하나가 끝나지 않아 여쭙니다: {error}"
_MODE_NOTE = " (권한 모드: {mode})"
_BRACE_OPEN = "{"
_BRACE_CLOSE = "}"
_SKILL_COMMAND_NOTE = " 스킬을 불러올 때 돌리는 명령이라 확인 창을 띄울 수 없어, 묻는 대신 막힙니다. 필요하면 사용자께서 직접 돌려 주세요."
_CONFIG_REASON = "이 컴퓨터에 설치된 Claude·Codex 설정과 검사 장치는 설정 저장소를 고친 뒤 설치로만 바꿉니다. 직접 고치는 것은 막았습니다: {target}"
_POSSIBLE_CONFIG_REASON = "읽기만 하는지 알 수 없는 프로그램이 설치된 설정을 가리켜 여쭙니다: {target}"
_HIDDEN_CONFIG_REASON = "실행할 때에야 정해지는 이름으로 설치된 설정에 쓸 수 있는 명령이라 여쭙니다: {command}"
_SETTINGS_COMMAND_REASON = "예약 작업이나 서비스의 정의와 그것이 물려받는 환경 변수, 에이전트가 쓰는 도구 연결이나 플러그인, 앱에 저장된 설정을 바꾸는 명령이라 여쭙니다: {command}"
_CONTAINING_REASON = "설치된 설정이나 검사 장치가 든 폴더를 바꾸는 일이라 여쭙니다: {target}"
_CONTAINING_DENY_REASON = "설치된 설정이나 검사 장치가 든 폴더를 지우거나 옮기는 것은 막았습니다. 이것들은 설정 저장소를 고친 뒤 설치로만 바꿉니다: {target}"
_PATTERN_REASON = "설치된 설정과 겹칠 수 있는 파일 이름 패턴(* 같은)으로 쓰는 일이라 여쭙니다: {target}"
_INLINE_CONFIG_REASON = "명령 안에 바로 적은 코드가 설치된 설정이나 프로그램 폴더(Homebrew 등)를 가리키고 파일을 바꿀 수 있어 여쭙니다: {command}"
_LINK_REASON = (
    "설치된 설정이나 그것이 든 폴더로 가는 링크를 만들면 나중 쓰기가 검사 없이 닿을 수 있어 여쭙니다: {target}"
)
_ORCA_SESSION_REASON = (
    "다른 세션·터미널·앱·브라우저 탭에 글을 입력하거나 그것들을 켜고 끄는 Orca 명령이라 여쭙니다: {command}"
)
_ORCA_OUTWARD_REASON = "이 컴퓨터 밖으로 무언가를 보내거나 바꾸는 Orca 명령이라 여쭙니다: {command}"
_ORCA_SETTINGS_REASON = "Orca의 설정·계정·스킬·플러그인·프로젝트·작업 폴더를 바꾸는 Orca 명령이라 여쭙니다: {command}"
_ORCA_HOOK_REASON = "Orca의 확인 장치 대신 답하려는 요청이라 여쭙니다: {command}"
_SECRET_CODE_CHECK = "secret-code"
_SECRET_CODE_REASON = "비밀 파일이나 비밀처럼 보이는 변수의 값을 코드로 실행하는 줄은 값을 보이지 않고는 따라 읽을 수 없어 막았습니다. 명령을 풀어 쓰거나, 프로그램의 자체 옵션(node --env-file 등)으로 읽게 하거나, 사용자께 그 줄을 직접 실행해 달라고 부탁해 주세요."
_PROCESS_REASON = "모든 프로세스나 이름이 같은 프로세스들을 멈추면 다른 세션의 일도 멈출 수 있어 여쭙니다. 직접 시작한 프로세스는 그 번호(PID)로 멈춰 주세요: {command}"
_RUNNER_REASON = "다른 명령을 따로 또는 나중에 돌리는 프로그램이라 이 장치가 그 안을 읽지 못해 여쭙니다: {command}"
_WINDOWS_PROGRAM_REASON = "Linux에서 띄우는 Windows 프로그램은 이 장치가 읽는 범위 밖에서 움직여 여쭙니다: {command}"
_PROGRAM_CASE_REASON = "대문자가 섞인 프로그램 이름은 소문자 이름의 프로그램을 돌릴 수 있는데, 이 장치는 소문자로만 읽어 여쭙니다: {command}"
_MISSING_SCRIPT_REASON = "검사할 때 아직 없거나, 어느 폴더에 있는지 모르거나, 다른 컴퓨터에 있거나, 폴더째 실행하는 스크립트(같은 명령이 만드는 것 등)는 미리 읽을 수 없어 여쭙니다: {command}"
_ASKED_PATH_REASON = "프로젝트 설정, Git 내부 폴더, 셸 시작 파일, 저절로 시작하는 프로그램, 예약 작업과 서비스가 물려받는 환경, Orca 설정, 모든 프로젝트가 쓰는 프로그램 폴더(Homebrew 등)를 바꾸는 일이라 여쭙니다: {target}"
_UNPLACED_WRITE_REASON = (
    "실행할 때에야 정해지는 폴더에 쓰는 일이라, 셸 시작 파일이나 설정 폴더 안일 수도 있어 여쭙니다: {target}"
)
_DELETION_REASON = "이 세션의 임시 폴더 밖에서 지우거나, 무엇을 지우는지 읽을 수 없는 명령이라 여쭙니다: {command}. `trash`나 `trash-put`으로 휴지통에 옮기면 묻지 않습니다."
_INSTALL_REASON = "검토를 거쳐 기본 가지에 들어간 판이 아닌 설치나, 기록된 설정 저장소 위치를 바꾸는 설치는 검사 장치를 바꿀 수 있어 여쭙니다: {command}"
_MERGE_REASON = "설정 저장소에 검사 장치·금지 목록·설정·설치·커밋과 합치기 도구를 바꾸는 변경을 합치는 일이라 여쭙니다. 다음 설치 때 그대로 적용됩니다: {command}"
_SECRET_REASON = "비밀 파일(열쇠·비밀번호·토큰)을 읽거나 쓰거나 옮기는 일, 저장된 비밀값을 보여 주는 일, 또는 비밀처럼 보이는 변수를 쓰는 일이라 여쭙니다: {command}"
_SEND_REASON = (
    "다른 컴퓨터로 자료나 파일을 보내거나, 패키지를 공개하거나, 이 컴퓨터를 인터넷에 여는 일이라 여쭙니다: {command}"
)
_DEPLOY_REASON = "배포하거나 클라우드 자원을 바꾸는 일이라 여쭙니다: {command}"
_EXTERNAL_CODE_REASON = (
    "내려받은 코드를 바로 실행하거나, 모든 프로젝트에 쓰이게 프로그램을 설치하는 일이라 여쭙니다: {command}"
)
_PIPED_PROGRAM_REASON = "다른 프로그램이 내보내는 글을 셸이나 해석기가 그대로 실행하는 일이라 여쭙니다. 내려받은 코드일 수 있고, 이 장치는 그 글을 읽지 못합니다: {command}"
_REMOTE_INPUT_REASON = "다른 컴퓨터에서, 이 장치가 읽지 못하는 입력을 명령으로 실행하는 일이라 여쭙니다: {command}"
_NESTED_REASON = "원격 접속이나 실행 도구 안에 명령이 여러 겹 들어 있어 이 장치가 끝까지 읽지 못해 여쭙니다: {command}"
_INLINE_RUN_REASON = "명령 안에 바로 적은 코드나 Git에 저장된 그대로가 아닌 스크립트가 다른 프로그램을 실행해, 이 장치가 그 안을 읽지 못해 여쭙니다: {command}"
_INLINE_SEND_REASON = "명령 안에 바로 적은 코드나 Git에 저장된 그대로가 아닌 스크립트가 비밀을 다루거나 밖으로 보내는 일이라 여쭙니다: {command}"
_DISK_REASON = "디스크를 지우거나 새로 포맷하거나 컨테이너 저장 공간을 지우는 일이라 여쭙니다: {command}"
_SERVICE_REASON = "시스템 서비스를 멈추거나 끄는 일, 또는 컴퓨터를 끄는 일이라 여쭙니다: {command}"
_BROWSER_SITE_REASON = "은행·결제·계정·SNS·메일·메신저 사이트를 여는 일, 파일 올리기, 또는 브라우저 에이전트에게 결제·글쓰기나 모든 폴더 접근을 맡기는 일이라 여쭙니다: {command}"
_WINDOWS_REASON = "Windows에서 파일 지우기, 디스크 지우기, 서비스나 컴퓨터 끄기, 비밀 읽기, 또는 이 장치가 읽을 수 없는 코드를 돌리는 명령이라 여쭙니다: {command}"
_APP_CONTROL_REASON = "다른 앱을 움직이는 스크립트(AppleScript, 단축어, Automator)는 이 장치 몰래 메시지를 보내거나 키를 누르거나 파일을 바꿀 수 있어 여쭙니다: {command}"
_SECURITY_SETTING_REASON = "이 컴퓨터의 보안·개인정보·계정·네트워크·공유 설정을 바꾸는 일이라 여쭙니다: {command}"
_GIT_REASON = "작업을 버리거나, 이미 올린 기록을 고쳐 쓰거나(대신 기본 가지를 합쳐 주세요), Git이 돌리는 프로그램을 바꾸는 Git 명령이라 여쭙니다: {command}"
_GH_REASON = "읽기와, 내 저장소에서 변경 요청(PR)을 만들기·고치기·댓글 달기·검토 준비로 바꾸기·닫기·다시 열기·되돌리기·최신으로 맞추기 말고 GitHub에서 무언가를 하는 명령이라 여쭙니다: {command}"
_GH_HANDED_REASON = "gh를 다른 프로그램에 넘겨 실행하게 할 수 있어, 그 gh 명령을 읽지 못해 여쭙니다: {command}"
_GH_SKILL_REASON = "설치된 설정에 스킬을 넣는 일은 설정 저장소를 거쳐야 해서 `gh skill`은 막았습니다: {command}"
_AGENT_REASON = "다른 설정으로, 또는 확인 장치나 권한 확인 없이 에이전트를 띄우는 일이라 여쭙니다: {command}"
_APP_REASON = "확인 없는 모드에서는 앱이 이것을 묻지 않아 이 장치가 대신 여쭙니다: {tool}"
_UNKNOWN_TOOL_REASON = "이 장치가 모르는 도구라 여쭙니다: {tool}"
_OUTWARD_REASON = "이 컴퓨터 밖의 무언가를 바꿀 수 있는 도구라 여쭙니다: {tool}"
_PROJECT_SETTINGS_REASON = (
    "확인 장치를 끄거나 권한 모드를 바꾸는 프로젝트 설정은 확인 없는 모드에서 막았습니다: {target}"
)

if IMPORT_ERROR is None:
    _OBSERVING_POLICY = FailurePolicy.notice(_HOOK_NAME)
    FAILURE_POLICY = (
        FailurePolicy.blocking(_HOOK_NAME, Decision.DENY, _FAILURE_REASON) if _ENFORCING else _OBSERVING_POLICY
    )


class _GitSilence(NamedTuple):
    """Git's lack of an answer, kept for the rest of the judgment in place of the error, so each check that asks
    raises an error of its own (review of the code, 2026-12-29)."""

    message: str


class _GitUnansweredError(Exception):
    """Git did not answer in time or could not start, which says nothing about the question asked: a check that reads
    it fails, so its own failure decision asks or refuses, as for every other check that cannot finish (decision
    2026-11-26), rather than taking the silence for Git's "no" (a hooks folder read as none under load, 2026-12-08)."""


class _PythonNames(NamedTuple):
    """What Python code's imports name, whether it hands a delete or command module on as a value, and the call each
    called expression makes, keyed by the expression's identity."""

    imports: dict[str, str]
    hands_modules_on: bool
    calls: dict[int, ast.Call]


class _Targets(NamedTuple):
    """The resolved paths a call surely writes, and those a program the guard cannot tell reads or writes names."""

    written: list[str]
    possible: list[str]


class _PlaceRoots(NamedTuple):
    """The resolved folders that tell the kinds of place apart in the log, listed once per decision, since resolving
    them for each target made a command naming dozens of paths take over a minute (replay, 2026-12-28)."""

    installed: list[str]
    asked: list[str]
    scratch: list[str]
    home: list[str]


class _OptionWords(NamedTuple):
    """A program's operands, and the options given before the first of them apart, since a program run with
    POSIXLY_CORRECT stops reading options there, so only those surely count."""

    leading_options: tuple[str, ...]
    operands: tuple[str, ...]


class _ScriptGrammar(NamedTuple):
    """How a shell or interpreter reads its options before the script file it runs, from each one's `--help` (Python
    3.9, Node 24, bash 3.2, zsh 5.9, read 2026-11-30): the options after which it runs no script file, those that take
    the next word as their value, the words after which the next one is the script, and the marks an option starts
    with; a shell's `-n` reads commands without running them (`help set`)."""

    stops: frozenset[str]
    values: frozenset[str]
    ends: frozenset[str]
    prefixes: tuple[str, ...]


_SHELL_GRAMMAR = _ScriptGrammar(
    frozenset({"-c", "-n", "-s", _LONG_HELP_OPTION, _VERSION_OPTION}),
    frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}),
    frozenset({_OPTION_END, _STDIN_OPERAND}),
    (_OPTION_PREFIX, _SHELL_OPTION_OFF_PREFIX),
)
_SOURCE_GRAMMAR = _ScriptGrammar(frozenset(), frozenset(), frozenset(), ())
_SCRIPT_GRAMMARS: dict[str, _ScriptGrammar] = {
    "python": _ScriptGrammar(
        _HELP_OPTIONS
        | frozenset(
            {_STDIN_OPERAND, "-c", "-m", "-?", "-V", "--help-env", "--help-xoptions", "--help-all", _VERSION_OPTION}
        ),
        frozenset({"-W", "-X", "--check-hash-based-pycs"}),
        frozenset({_OPTION_END}),
        (_OPTION_PREFIX,),
    ),
    "node": _ScriptGrammar(
        _HELP_OPTIONS
        | frozenset(
            {
                _STDIN_OPERAND,
                "-e",
                "--eval",
                "-p",
                "--print",
                "-c",
                "--check",
                "-v",
                _VERSION_OPTION,
                "-i",
                "--interactive",
                "--run",
                "--v8-options",
                "--experimental-sea-config",
            }
        ),
        frozenset(
            {
                "--allow-fs-read",
                "--allow-fs-write",
                "--build-snapshot-config",
                "-C",
                "--conditions",
                "--cpu-prof-dir",
                "--cpu-prof-interval",
                "--cpu-prof-name",
                "--diagnostic-dir",
                "--disable-proto",
                "--disable-warning",
                "--dns-result-order",
                "--env-file",
                "--env-file-if-exists",
                "--experimental-config-file",
                "--experimental-loader",
                "--experimental-test-isolation",
                "--experimental-test-tag-filter",
                "--heap-prof-dir",
                "--heap-prof-interval",
                "--heap-prof-name",
                "--heapsnapshot-near-heap-limit",
                "--heapsnapshot-signal",
                "--icu-data-dir",
                "--import",
                "--input-type",
                "--inspect-publish-uid",
                "--loader",
                "--localstorage-file",
                "--max-http-header-size",
                "--max-old-space-size-percentage",
                "--network-family-autoselection-attempt-timeout",
                "--openssl-config",
                "--redirect-warnings",
                "--report-dir",
                "--report-directory",
                "--report-filename",
                "--report-signal",
                "-r",
                "--require",
                "--secure-heap",
                "--secure-heap-min",
                "--snapshot-blob",
                "--test-concurrency",
                "--test-coverage-branches",
                "--test-coverage-exclude",
                "--test-coverage-functions",
                "--test-coverage-include",
                "--test-coverage-lines",
                "--test-global-setup",
                "--test-isolation",
                "--test-name-pattern",
                "--test-random-seed",
                "--test-reporter",
                "--test-reporter-destination",
                "--test-rerun-failures",
                "--test-shard",
                "--test-skip-pattern",
                "--test-timeout",
                "--title",
                "--tls-cipher-list",
                "--tls-keylog",
                "--trace-event-categories",
                "--trace-event-file-pattern",
                "--trace-require-module",
                "--unhandled-rejections",
                "--use-largepages",
                "--v8-pool-size",
                "--watch-kill-signal",
                "--watch-path",
            }
        ),
        frozenset({_OPTION_END}),
        (_OPTION_PREFIX,),
    ),
    "bash": _SHELL_GRAMMAR,
    "sh": _SHELL_GRAMMAR,
    "zsh": _SHELL_GRAMMAR,
    "dash": _SHELL_GRAMMAR,
    "ksh": _SHELL_GRAMMAR,
    "source": _SOURCE_GRAMMAR,
    ".": _SOURCE_GRAMMAR,
}


def main() -> int:
    """Read the mode first; the policies exist whenever the shared modules loaded, the only case that uses them."""
    text = sys.stdin.read()
    mode = _read_mode(text)
    answering = _is_answering(sys.argv[1:])

    if answering and mode in _OTHER_MODES:
        return _EXIT_SUCCESS
    elif IMPORT_ERROR is not None:
        raise IMPORT_ERROR
    elif answering:
        return run_hook(make_output, FAILURE_POLICY, text)
    else:
        return run_hook(_observe, _OBSERVING_POLICY, text)


def _is_answering(arguments: Sequence[str]) -> bool:
    """Whether the guard answers the tool running it: only while enforcing, and only Claude Code, the one tool that
    can ask. A hook that cannot read the tool's name keeps the enforcing behavior, ending with its error only in the
    modes where the guard answers, rather than refusing every Claude Code call in the modes the app itself asks in."""
    if _ENFORCING and TOOL_READER_ERROR is None:
        return read_tool_name(arguments) == CLAUDE_CODE
    else:
        return _ENFORCING


def _observe(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    """Record what the guard would have answered and answer nothing."""
    _judge_and_record(hook_input, enforced=False)
    return None


@dataclass(frozen=True)
class Judgment:
    """The answer and its log line. Judging writes nothing, so a test or a replay that judges a call leaves the log as
    it was; the hook writes the line (decision 2026-12-01)."""

    output: dict[str, Any] | None
    record: dict[str, Any] | None


def make_output(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    """The guard's answer while it enforces, an ask nobody would see turned down with its question (`dialog_relay`)."""
    return _judge_and_record(hook_input, enforced=True, settle=DialogCheck(hook_input).relay_unseen_ask).output


def _judge_and_record(
    hook_input: dict[str, Any],
    enforced: bool,
    settle: Callable[[dict[str, Any] | None], dict[str, Any] | None] | None = None,
) -> Judgment:
    """The judgment, after its log line: every line while observing, and while enforcing what
    `_is_recorded_while_enforcing` keeps. `enforced` says whether the call took the path where the guard answers and
    an error refuses, and `settle` turns its answer into the one given, an ask turned down unseen logged as relayed.
    An error's line names its call as the others do, with the error's kind but not its message, so the log holds no
    secrets (review of the enforcing preparation, 2026-12-05)."""
    try:
        judgment = _settle_judgment(judge(hook_input), settle)
    except Exception as error:
        error_record = {
            _RECORD_DECISION_KEY: _ERROR_DECISION,
            _RECORD_ERROR_KEY: type(error).__name__,
            _ENFORCED_KEY: enforced,
        }

        _append_log({**_read_call_context(hook_input), **error_record})
        raise
    else:
        if judgment.record is not None and (not enforced or _is_recorded_while_enforcing(hook_input, judgment)):
            _append_log({**judgment.record, _ENFORCED_KEY: enforced})
        return judgment


def _settle_judgment(
    judgment: Judgment,
    settle: Callable[[dict[str, Any] | None], dict[str, Any] | None] | None,
) -> Judgment:
    output = settle(judgment.output) if settle is not None else judgment.output
    is_relayed = output is not None and judgment.output is not None and output != judgment.output

    if is_relayed and judgment.record is not None:
        return Judgment(output, {**judgment.record, _RECORD_DECISION_KEY: _RELAYED_DECISION})
    else:
        return Judgment(output, judgment.record)


def _is_recorded_while_enforcing(hook_input: dict[str, Any], judgment: Judgment) -> bool:
    """A question or refusal, and every code tool call and call made inside one, so the log still shows a code tool's
    calls reaching the guard once plain passes are not recorded (review of the enable conditions, 2026-12-05). Claude
    Code 2.1.337 gives a call made inside a code tool a tool call id starting `repl_` or `toolu_cc_`."""
    tool_use = str(hook_input.get(_TOOL_USE_KEY) or "")

    return (
        bool(judgment.output)
        or hook_input.get(TOOL_NAME_KEY) == _CODE_TOOL
        or tool_use.startswith(_INNER_CALL_PREFIXES)
    )


def judge(hook_input: dict[str, Any]) -> Judgment:
    """A line the parser refuses because it runs a credential file or a secret-looking variable's value as code is
    refused as the shell guard refuses it and logged under its own check, not as a failed check; any other parser error
    still goes to the failure policy."""
    _clear_judgment_caches()
    tool_name = str(hook_input[TOOL_NAME_KEY])
    tool_input: dict[str, Any] = hook_input[TOOL_INPUT_KEY]
    cwd_value = hook_input.get(_CWD_KEY)
    cwd = cwd_value if isinstance(cwd_value, str) else None

    try:
        readings = list_snapshot_readings(tool_name, tool_input, cwd)
        is_secret_code = False
    except SecretCodeError:
        readings = [[]]
        is_secret_code = True
    calls = join_readings(readings)
    targets = _list_targets(tool_name, tool_input, calls, cwd)
    named_checks = [_make_secret_code_check()] if is_secret_code else _list_checks(hook_input, calls, readings, targets)
    output = judge_checks([check for _, check in named_checks])
    mode = str(hook_input.get(_MODE_KEY, _MISSING_MODE))
    is_skill_command = hook_input.get(_EVENT_KEY) == _SKILL_COMMAND_EVENT

    if output:
        output[OUTPUT_KEY][_REASON_KEY] = _mask_secret_values(output[OUTPUT_KEY][_REASON_KEY])
    if output and mode != _BYPASS_MODE:
        output[OUTPUT_KEY][_REASON_KEY] += _MODE_NOTE.format(mode=mode)
    if output and is_skill_command and output[OUTPUT_KEY][DECISION_KEY] == Decision.ASK.value:
        output[OUTPUT_KEY][_REASON_KEY] += _SKILL_COMMAND_NOTE
    return Judgment(output, _make_record(hook_input, output, named_checks, calls, targets))


def _clear_judgment_caches() -> None:
    """The answers one judgment shares, which hold only while nothing it reads changes: each judgment starts afresh."""
    for cached in _JUDGMENT_CACHES:
        cached.cache_clear()
    clear_resolved_stores()


def _make_secret_code_check() -> tuple[str, Check]:
    return (
        _SECRET_CODE_CHECK,
        Check(_list_secret_code_findings, Decision.DENY, _FAILURE_REASON),
    )


def _list_secret_code_findings() -> list[Finding]:
    return [Finding(Decision.DENY, _SECRET_CODE_REASON)]


def _refuse_secret_code(find: Callable[[], list[Finding]]) -> list[Finding]:
    """A check that reads a command again inside code, as the deletion check reads what a Python runner runs, can meet
    the parser's refusal of a line that runs a secret as code there; that line is refused as the same line typed as a
    command is, rather than counted as a failed check (review of the code, 2026-12-05)."""
    try:
        return find()
    except SecretCodeError:
        return _list_secret_code_findings()


def _mask_secret_values(text: str) -> str:
    """A reason names each of the session's secret-looking variables again instead of showing its value in the dialog
    and the transcript (review of the code, 2026-11-30), and masks every value the line itself types after a
    secret-looking name, whatever it looks like, since a reason may quote the line; the parser keeps such values out of
    the calls (plan-secret-mask-v2, 2026-12-01)."""
    secrets = sorted(
        (
            (name, value)
            for name, value in os.environ.items()
            if is_secret_variable_name(name) and len(value) >= _MIN_SECRET_VALUE_LENGTH
        ),
        key=lambda item: len(item[1]),
        reverse=True,
    )

    named = functools.reduce(lambda masked, item: masked.replace(item[1], f"${item[0]}"), secrets, text)

    return mask_command_text(named)


def _read_mode(text: str) -> str:
    try:
        hook_input = json.loads(text)
        mode = hook_input.get(_MODE_KEY) if isinstance(hook_input, dict) else None

        return mode if isinstance(mode, str) else _MISSING_MODE
    except ValueError:
        return _MISSING_MODE


def _list_targets(
    tool_name: str, tool_input: dict[str, Any], calls: Sequence[CommandCall], cwd: str | None
) -> _Targets:
    written = [
        *(path for path, _ in _list_file_tool_writes(tool_name, tool_input, cwd)),
        *(path for call in calls for path in _list_written_targets(call)),
    ]
    possible = [path for call in calls for path in _list_possible_targets(call)]

    return _Targets([_resolve(path) for path in written], [_resolve(path) for path in possible])


def _list_checks(
    hook_input: dict[str, Any],
    calls: Sequence[CommandCall],
    readings: Sequence[Sequence[CommandCall]],
    targets: _Targets,
) -> list[tuple[str, Check]]:
    """The named checks, each run once: the log asks each again which of them found something. `readings` holds
    the calls of the line as each shell snapshot's shell would run it, which only the count of installed runs needs
    apart; every other check judges `calls`, the readings joined."""
    tool_name = str(hook_input[TOOL_NAME_KEY])
    tool_input: dict[str, Any] = hook_input[TOOL_INPUT_KEY]
    session_id = str(hook_input.get(_SESSION_KEY, ""))
    cwd_value = hook_input.get(_CWD_KEY)
    cwd = cwd_value if isinstance(cwd_value, str) else None
    command = "" if tool_name == PATCH_TOOL else read_command(tool_input)
    findings = {
        "config": (
            functools.partial(_find_config_change, targets, calls, readings, command, cwd),
            Decision.DENY,
        ),
        "asked-path": (functools.partial(_find_asked_path, targets.written, targets.possible, calls), Decision.ASK),
        "settings-command": (functools.partial(_find_settings_command, calls), Decision.ASK),
        "orca": (functools.partial(_find_orca_change, calls), Decision.ASK),
        "project-settings": (
            functools.partial(_find_project_settings, tool_name, tool_input, cwd),
            Decision.DENY,
        ),
        "deletion": (functools.partial(_find_deletion, tool_name, tool_input, calls, session_id, cwd), Decision.ASK),
        "process": (functools.partial(_find_process_stop, calls), Decision.ASK),
        "program": (functools.partial(_find_unreadable_program, calls), Decision.ASK),
        "install": (functools.partial(_find_install_or_merge, calls), Decision.ASK),
        "git": (functools.partial(_find_git_risk, calls), Decision.ASK),
        "gh": (functools.partial(_find_gh_write, command, calls), Decision.ASK),
        "agent": (functools.partial(_find_agent_launch, calls), Decision.ASK),
        "tool": (functools.partial(_find_tool_risk, tool_name, tool_input), Decision.ASK),
        "secret": (
            functools.partial(_find_secret_use, tool_name, tool_input, calls, command, cwd),
            Decision.ASK,
        ),
        "send": (functools.partial(_find_outward_send, calls, command), Decision.ASK),
        "nesting": (functools.partial(_find_unread_inner, calls, command), Decision.ASK),
        "deploy": (functools.partial(_find_deploy, calls), Decision.ASK),
        "external-code": (functools.partial(_find_external_code, calls, command), Decision.ASK),
        "inline-code": (functools.partial(_find_inline_send, calls), Decision.ASK),
        "disk": (functools.partial(_find_disk_erase, calls), Decision.ASK),
        "windows": (functools.partial(_find_windows_risk, calls), Decision.ASK),
        "app-control": (functools.partial(_find_app_control, calls), Decision.ASK),
        "security-settings": (functools.partial(_find_security_change, calls), Decision.ASK),
        "browser-site": (
            functools.partial(_find_sensitive_browsing, tool_name, tool_input, calls, command),
            Decision.ASK,
        ),
    }

    return [
        (
            name,
            Check(
                functools.cache(functools.partial(_refuse_secret_code, find)),
                on_error,
                _FAILURE_REASON if on_error == Decision.DENY else _CHECK_ERROR_REASON,
            ),
        )
        for name, (find, on_error) in findings.items()
    ]


def _list_file_tool_writes(tool_name: str, tool_input: dict[str, Any], cwd: str | None) -> list[tuple[str, str]]:
    """Each file a file tool writes, resolved, with the text it puts there: a patch's files with their added lines. A
    patch's text is not a command line, so the checks that read one get none."""
    if tool_name in _FILE_WRITE_TOOLS:
        content = " ".join(str(tool_input.get(key, "")) for key in _CONTENT_KEYS)

        return [(_resolve(str(tool_input[key])), content) for key in _PATH_KEYS if isinstance(tool_input.get(key), str)]
    elif tool_name == PATCH_TOOL:
        return [
            (_resolve(join_folder(cwd, path)), " ".join(patch_file.added_lines))
            for patch_file in _list_tool_patch_files(tool_name, tool_input)
            for path in patch_file.list_paths()
        ]
    else:
        return []


def _list_tool_patch_files(tool_name: str, tool_input: dict[str, Any]) -> tuple[PatchFile, ...]:
    return _read_patch_text(read_command(tool_input)) if tool_name == PATCH_TOOL else ()


@functools.lru_cache(maxsize=1)
def _read_patch_text(text: str) -> tuple[PatchFile, ...]:
    """The written files, the deletions, and the secret files all come from one patch, so it is read once."""
    return tuple(read_patch(text))


def _find_config_change(
    targets: _Targets,
    calls: Sequence[CommandCall],
    readings: Sequence[Sequence[CommandCall]],
    command: str,
    cwd: str | None,
) -> list[Finding]:
    """A write into installed settings, or deleting or moving a folder that holds them, is refused; a program that may
    write there, a change to a folder that holds them, a link to them, a word the guard cannot read that names them,
    and inline code that names them or Homebrew's folders and may change files are asked about, so reading them with
    any tool still works after approval. The parser leaves only the rest of a redirection's target after a command
    substitution, so with one in the command a written file named like an installed part is asked about too (seen
    2026-11-29); so is a call that writes where only the run decides, in a command that names installed settings
    anywhere else than as the installed script that call runs, as when `read` takes the path from text it is fed, and
    a program the guard cannot read naming an installed part in such a folder (review of the code, 2026-11-30)."""
    is_substituted = bool(_SUBSTITUTION_PATTERN.search(command))
    names_settings = _names_settings_beyond_programs(command, readings, cwd)
    roots = _list_protected_roots()
    denied = [
        Finding(Decision.DENY, _CONFIG_REASON.format(target=target))
        for target in targets.written
        if _is_under_any(target, roots)
    ]
    removed = [
        Finding(Decision.DENY, _CONTAINING_DENY_REASON.format(target=target))
        for target in _list_moved_targets(calls)
        if _contains_any(target, roots)
    ]
    contained = [
        Finding(Decision.ASK, _CONTAINING_REASON.format(target=target))
        for target in targets.written
        if _contains_any(target, roots)
    ]
    linked = [
        Finding(Decision.ASK, _LINK_REASON.format(target=target))
        for target in _list_link_sources(calls)
        if _is_under_any(target, roots) or _contains_any(target, roots)
    ]
    patterned = [
        Finding(Decision.ASK, _PATTERN_REASON.format(target=target))
        for target in targets.written
        if _is_under_pattern_folder(target, roots)
    ]
    asked = [
        Finding(Decision.ASK, _POSSIBLE_CONFIG_REASON.format(target=target))
        for target in targets.possible
        if _is_under_any(target, roots)
    ]
    unplaced = [
        Finding(Decision.ASK, _POSSIBLE_CONFIG_REASON.format(target=target))
        for target in _list_unplaced_paths(targets.possible)
        if _names_protected_part(target)
    ]
    hidden = [
        Finding(Decision.ASK, _HIDDEN_CONFIG_REASON.format(command=show_call_words(call)))
        for call in calls
        if any(map(_names_protected_part, _list_hidden_targets(call)))
        or (is_substituted and any(map(_names_protected_part, call.list_written_files())))
        or (bool(_list_hidden_targets(call)) and names_settings)
    ]
    writing_code = [
        (call, code) for call in calls for code in [_read_given_code(call)] if _INLINE_WRITE_PATTERN.search(code)
    ]
    program_folders = [*_list_program_folders(), *_list_program_roots()] if writing_code else []
    inline = [
        Finding(Decision.ASK, _INLINE_CONFIG_REASON.format(command=show_call_words(call)))
        for call, code in writing_code
        if _names_installed_settings(code) or _names_program_folder(code, program_folders)
    ]

    return denied + removed + contained + linked + patterned + asked + unplaced + hidden + inline


def _names_installed_settings(text: str) -> bool:
    """Whether a text may name installed settings: a settings folder itself or a part of it the install writes, so
    transcripts (`.claude/projects`) and a project's task folders (`.claude/worktrees`) do not count (replay of 7
    days of commands, 2026-11-30)."""
    return bool(_NAMED_SETTINGS_PATTERN.search(text)) or bool(_list_settings_mentions(text))


def _is_settings_mention(match: re.Match[str]) -> bool:
    """A path into a settings folder counts unless its leading parts, past any `.` or doubled `/`, plainly leave
    every part the install writes, one of which (the weekly check's instructions) lies two folders deep; a part known
    only when the line runs, a pattern, and a step up count (reviews of the code, 2026-11-30 and 2026-12-17)."""
    joined = _JOINED_PATH_PATTERN.sub(os.sep, match.group(2) or "").split(os.sep)
    parts = [part.casefold() for part in joined if part not in _EMPTY_PATH_PARTS]
    installed = [part.casefold().split(_PATH_SEPARATOR) for part in _SETTINGS_FOLDER_PARTS[match.group(1).lower()]]

    return not parts or _PARENT_FOLDER in parts or any(_is_path_toward_part(parts, part) for part in installed)


def _is_path_toward_part(parts: Sequence[str], installed: Sequence[str]) -> bool:
    """True when the written parts lead into or toward an installed part: each pair matches until either runs out,
    and a part only the run decides may match anything."""
    pairs = zip(parts, installed)

    return all(
        written == expected or any(character in _UNREAD_PATH_CHARACTERS for character in written)
        for written, expected in pairs
    )


def _list_settings_mentions(text: str) -> list[re.Match[str]]:
    """The paths into a settings folder that count, every one in a text that steps up anywhere, since code can build
    a path from one and leave it (`.parent`, `os.path.dirname`, `".."` joined on), which the pattern cannot
    follow; the text is searched for a step up once (review of the code, 2026-11-30)."""
    steps_up = _UPWARD_PATH_PATTERN.search(text) is not None

    return [match for match in _SETTINGS_MENTION_PATTERN.finditer(text) if steps_up or _is_settings_mention(match)]


def _names_settings_beyond_programs(command: str, readings: Sequence[Sequence[CommandCall]], cwd: str | None) -> bool:
    """Whether a command names installed settings other than as the path of an installed script one of its calls
    runs, which names what runs rather than where it writes, as the commit wrapper given its message through
    `$(cat <<EOF)` and the report check given a file known only at run time showed (replay of 7 days of commands,
    2026-11-30). Each run accounts for one mention of its path, and not one a variable, a loop, or a here-string
    keeps, since another call can take that value as where it writes (review of the code, 2026-11-30). The runs are
    counted in the calls each shell snapshot's shell would make on its own, since the line runs in one of them and the
    calls of all of them together hold a run for each different definition a name has (review of
    plan-shell-snapshot-choice v1, 2026-12-31)."""
    mentions = _list_settings_mentions(command)

    return bool(_NAMED_SETTINGS_PATTERN.search(command)) or any(
        _has_unexplained_mention(command, mentions, calls, cwd) for calls in readings
    )


def _has_unexplained_mention(
    command: str,
    mentions: Sequence[re.Match[str]],
    calls: Sequence[CommandCall],
    cwd: str | None,
) -> bool:
    """Whether a mention is left once each run has accounted for one mention of its path; a run read again, as a
    loop's later round or a function's second call, is the same mention."""
    first_readings = [call for call in calls if not call.rereads_text]
    remaining = Counter(filter(None, map(_find_installed_program, first_readings)))
    unexplained = 0

    for match in mentions:
        path = _read_mentioned_path(command, match, cwd)

        if remaining[path] > 0 and not _is_stored_value(command, match):
            remaining[path] -= 1
        else:
            unexplained += 1
    return unexplained > 0


def _find_installed_program(call: CommandCall) -> str:
    """The resolved path of the installed script or program a call runs, or "" for any other; a path that came
    through `$1` or `"$@"` was written at a call of a function or script, where one word may reach several runs,
    so its run accounts for no mention (review of the code, 2026-11-30)."""
    is_path = bool(call.argv) and _PATH_SEPARATOR in call.argv[0]
    program = _find_interpreted_script(call) or (call.argv[0] if is_path else "")
    forwarded = any(call.argv[index] == program for index in call.forwarded_words)
    path = _resolve(join_cwd(call, program)) if program and not is_hidden(program) and not forwarded else ""

    return path if path and _is_under_any(path, _list_protected_roots()) else ""


def _read_mentioned_path(command: str, match: re.Match[str], cwd: str | None) -> str:
    """The resolved path of the word a settings mention sits in, its quotes taken out as the shell does, so
    `"$HOME"/.claude/...` is one word; a leading `$HOME` reads as the home folder and a relative path from the folder
    the command starts in (review of the code, 2026-11-30)."""
    word = _JOINED_PATH_PATTERN.sub(os.sep, command[_find_word_start(command, match) : match.end()])
    path = os.path.expanduser(_HOME_VARIABLE_PATTERN.sub(_HOME_MARK, word.translate(_QUOTE_REMOVAL)))

    return _resolve(os.path.join(cwd, path) if cwd else path)


def _find_word_start(command: str, match: re.Match[str]) -> int:
    return max(map(command[: match.start()].rfind, _WORD_DELIMITERS)) + 1


def _is_stored_value(command: str, match: re.Match[str]) -> bool:
    """Whether a mention sits in a value the line keeps for later: an assignment, an array, a loop's words, or a
    here-string."""
    before = command[: _find_word_start(command, match)].rstrip(_QUOTE_CHARACTERS)

    return _STORED_VALUE_PATTERN.search(before) is not None


def _is_under_pattern_folder(target: str, roots: Sequence[str]) -> bool:
    """Whether a target holding a file name pattern, which the shell expands, lies in or above installed settings by
    the folder before the pattern starts."""
    start = _FILE_PATTERN_START.search(target)
    folder = os.path.dirname(target[: start.start()]) if start else ""

    return bool(folder) and (_is_under_any(folder, roots) or _contains_any(folder, roots))


def _list_moved_targets(calls: Sequence[CommandCall]) -> list[str]:
    """What a call deletes or moves away: every operand, but for `mv` every one before its destination."""
    moved = []

    for call in calls:
        program = read_program(call)
        operands = _list_visible_operands(call)

        if program in _MOVING_PROGRAMS:
            moved += operands[:-1] if program == _MOVE_PROGRAM else operands
    return [_resolve(path) for path in moved]


def _list_link_sources(calls: Sequence[CommandCall]) -> list[str]:
    """What `ln` links to: each operand before the link's name, or the only one, linked into the call's folder."""
    sources = []

    for call in calls:
        operands = _list_visible_operands(call)

        if read_program(call) == _LINK_PROGRAM:
            sources += operands[:-1] if len(operands) > 1 else operands
    return [_resolve(path) for path in sources]


def _list_protected_roots() -> list[str]:
    config_directory = _resolve(str(_read_config_directory()))
    codex_directory = _resolve(_CODEX_DIRECTORY)
    claude_parts = (*_CLAUDE_INSTALLED_PARTS, *_CLAUDE_TOOL_PARTS)

    return (
        [os.path.join(config_directory, part) for part in claude_parts]
        + [os.path.join(codex_directory, part) for part in _CODEX_INSTALLED_PARTS]
        + [_resolve(path) for path in _OTHER_PROTECTED_PATHS]
    )


def _read_config_directory() -> Path:
    return Path(os.path.expanduser(os.environ.get(_CONFIG_DIRECTORY_VARIABLE) or _DEFAULT_CONFIG_DIRECTORY))


def _list_written_targets(call: CommandCall) -> list[str]:
    """The visible paths a call surely changes: its redirections and in-place edits, every operand of a program that
    deletes or changes files, what a move takes away, and where a copy, link, or move lands."""
    written = [join_cwd(call, path) for path in call.list_written_files() if not _is_hidden_text(call, path)]
    operands = _list_visible_operands(call)
    program = read_program(call)

    if program == _MOVE_PROGRAM:
        return written + operands[:-1] + _list_destinations(program, operands)
    elif program in _WRITING_PROGRAMS:
        return written + operands
    elif program in _DESTINATION_ONLY_PROGRAMS:
        return written + _list_destinations(program, operands)
    else:
        return written


def _list_destinations(program: str, operands: list[str]) -> list[str]:
    """Where a copy, link, or move lands: the folder it names and, inside an existing folder or one only the run
    decides, each source by its name, unless the contents of a source are copied (a trailing slash, or `ditto`), so
    `cp /tmp/.bashrc .` after `cd "$X"` lands on `.bashrc` (checklist review, 2026-11-30)."""
    destination = operands[-1:]
    sources = operands[:-1]

    if destination and sources and (os.path.isdir(destination[0]) or is_unplaced_path(destination[0])):
        return destination + [
            os.path.join(destination[0], os.path.basename(source.rstrip(os.sep)))
            for source in sources
            if program != _CONTENTS_COPY_PROGRAM and not source.endswith(_CONTENTS_SUFFIXES)
        ]
    else:
        return destination


def _list_possible_targets(call: CommandCall) -> list[str]:
    """The visible paths a program the guard cannot tell reads or writes names; a script an interpreter runs is only
    read, the host and command ssh sends are no paths here, since the other machine's calls are read on their own
    (observe log of 2026-11-30), and a plain Orca message only reads its body file, while its text named settings
    paths to the check before (laptop log, 2026-12-06)."""
    program = read_program(call)

    if (
        is_reading_call(call)
        or program in _WRITING_PROGRAMS
        or program in _DESTINATION_ONLY_PROGRAMS
        or _read_orca_message(call) is not None
    ):
        return []
    elif read_interpreter(call) in _INTERPRETERS:
        return _list_visible_operands(call)[1:]
    else:
        return _list_visible_operands(call, _list_local_word_indexes(call))


def _list_visible_operands(call: CommandCall, indexes: Iterable[int] | None = None) -> list[str]:
    """The operands at `indexes`, every word after the program by default, that the parser read in full, by the same
    record the hidden words use, so a path holding a quoted `$` counts as the path it names (review of the code,
    2026-11-30)."""
    return [
        join_cwd(call, call.argv[index])
        for index in (range(1, len(call.argv)) if indexes is None else indexes)
        if not call.argv[index].startswith(_OPTION_PREFIX) and not _is_hidden_word(call, index)
    ]


def _list_local_word_indexes(call: CommandCall) -> list[int]:
    """The positions of the words that may name this computer's files: all but ssh's host and the command it sends,
    which runs on the other machine, whose calls are read on their own (observe log and review of the code,
    2026-11-30), so options OpenSSH reads after the host, such as `-E` and `-F`, stay this computer's (ssh.c, read
    2026-12-16; review of the code, 2026-12-16)."""
    command = split_ssh_command(call.argv[1:])
    remote_start = len(call.argv) - len(command.command_words)
    host = None if command.destination_index is None else command.destination_index + 1

    if read_program(call) == _SSH_PROGRAM:
        return [index for index in range(1, remote_start) if index != host]
    else:
        return list(range(1, len(call.argv)))


def _list_hidden_targets(call: CommandCall) -> list[str]:
    """Words only known when the call runs that may name where it writes: its other words on this computer unless it
    only reads, and those `_list_hidden_writes` gives (review of plan v3, 2026-11-29; a copy's or move's destination
    by the frozen replay, ssh's command by review of the code, 2026-11-30)."""
    return [*_list_hidden_operands(call), *_list_hidden_writes(call)]


def _list_hidden_operands(call: CommandCall) -> list[str]:
    """A call's words on this computer known only when it runs, unless it only reads, which it may or may not write."""
    if is_reading_call(call):
        return []
    else:
        return [call.argv[index] for index in _list_local_word_indexes(call) if _is_hidden_word(call, index)]


def _list_hidden_writes(call: CommandCall) -> list[str]:
    """The paths a call surely writes that are known only when it runs: its written files and operands, and, as
    written, each path it surely changes in a folder only the run decides."""
    files = [path for path in call.list_written_files() if _is_hidden_text(call, path)]
    operands = [call.argv[index] for index in _list_written_operand_indexes(call) if _is_hidden_word(call, index)]

    return [*files, *operands, *_list_unplaced_paths(_list_written_targets(call))]


def _list_written_operand_indexes(call: CommandCall) -> list[int]:
    """The positions of the operands a call surely changes, as `_list_written_targets` reads them: every operand of a
    program that deletes, changes, or moves files, and the last of a copy or link."""
    program = read_program(call)
    indexes = [index for index in range(1, len(call.argv)) if not call.argv[index].startswith(_OPTION_PREFIX)]

    if program == _MOVE_PROGRAM or program in _WRITING_PROGRAMS:
        return indexes
    elif program in _DESTINATION_ONLY_PROGRAMS:
        return indexes[-1:]
    else:
        return []


def _list_unplaced_paths(paths: Iterable[str]) -> list[str]:
    """The relative paths, as written, of the targets that lie inside a folder only the run decides."""
    return [path.removeprefix(RUN_TIME_PREFIX) for path in paths if path.startswith(RUN_TIME_PREFIX)]


def _is_hidden_word(call: CommandCall, index: int) -> bool:
    """A word of the call known only when it runs, by the parser's own record, so a quoted `$` as in awk's
    `{print $5}` is not one (replay of 7 days of commands, 2026-11-30); a call read again from a runner's or ssh's
    words may have lost that record, as quoting a runner's words again does, so there any `$` counts."""
    word = call.argv[index]
    is_marked = index in call.dynamic_words and not _is_placed_pattern(word)

    return is_marked or (_count_inner_levels(call) > 0 and is_hidden(word))


def _is_hidden_text(call: CommandCall, text: str) -> bool:
    """The same test for a written file, which the parser records by its text."""
    is_marked = call.is_dynamic_text(text) and not _is_placed_pattern(text)

    return is_marked or (_count_inner_levels(call) > 0 and is_hidden(text))


def _is_placed_pattern(text: str) -> bool:
    """A word the parser marks only for its glob, whose matches stay inside the folder its fixed part names, so it is
    judged by its text as a pattern, as a copy from installed scripts to a temporary folder and a search of a
    project's files showed (replay of 7 days of commands by the shell function arguments task, handed over
    2026-12-01); a brace expansion may name any word it lists and a hidden part any place, so those stay hidden."""
    has_braces = _BRACE_OPEN in text and _BRACE_CLOSE in text

    return GLOB_PATTERN.search(text) is not None and not has_braces and not is_hidden(text)


def _names_protected_part(word: str) -> bool:
    tails = (path.removeprefix(_HOME_PREFIX).lstrip(os.sep) for path in _OTHER_PROTECTED_PATHS)
    parts = (*_CLAUDE_INSTALLED_PARTS, *_CLAUDE_TOOL_PARTS, *_CODEX_INSTALLED_PARTS, *tails)

    return any(re.search(rf"(^|/){re.escape(part)}(/|$)", word, re.IGNORECASE) for part in parts)


def _find_asked_path(
    written_targets: Sequence[str], possible_targets: Sequence[str], calls: Sequence[CommandCall]
) -> list[Finding]:
    """Settings outside the installed folder that change what runs; Git is asked where its hooks folder is only for
    surely written paths, since that costs a Git call each. A path surely written in a folder only the run decides is
    always asked, since that folder may be one of them, as `authorized_keys` in `~/.ssh` is; another path whose
    folder or start only the run decides is asked when what can be read of its end may land in one (frozen replay and
    review of the code, 2026-11-30). A folder surely written that holds one of them, as `mv ~/.local` moves
    `~/.local/bin`, is asked too (review of the code, 2026-12-17). Homebrew's folders count only for paths surely
    written, since every project names its programs there as arguments (review of the plan, 2026-12-28), and are
    resolved only when something is written (2026-12-29)."""
    config_directory = _resolve(str(_read_config_directory()))
    roots = _list_asked_roots()
    hidden_writes = [word for call in calls for word in _list_hidden_writes(call)]
    written_roots = [*roots, *(_list_program_roots() if written_targets or hidden_writes else ())]
    placed = [target for target in [*written_targets, *possible_targets] if not is_unplaced_path(target)]
    named = [
        target
        for target in placed
        if _is_under_any(target, roots)
        or (
            target in written_targets and (_is_under_any(target, written_roots) or _contains_any(target, written_roots))
        )
        or _is_project_config(target, config_directory)
        or _is_git_internal(target)
    ]
    hooks = [
        target for target in written_targets if target not in named and target in placed and _is_in_hooks_folder(target)
    ]
    hidden_operands = [word for call in calls for word in _list_hidden_operands(call)]
    unplaced_written = _list_unplaced_paths(written_targets)
    ends = _list_path_ends(roots)
    written_ends = _list_path_ends(written_roots)
    unplaced = [
        word
        for words, word_ends in (
            (hidden_writes, written_ends),
            ([*hidden_operands, *_list_unplaced_paths(possible_targets)], ends),
        )
        for word in words
        if word not in unplaced_written and _may_reach_asked_place(_read_visible_end(word), word_ends, config_directory)
    ]
    asked = [Finding(Decision.ASK, _ASKED_PATH_REASON.format(target=target)) for target in [*named, *hooks, *unplaced]]

    return asked + [Finding(Decision.ASK, _UNPLACED_WRITE_REASON.format(target=target)) for target in unplaced_written]


def _read_visible_end(word: str) -> list[str]:
    """The parts after the last part known only when the line runs or that steps up out of what is written, since a
    step up from an unknown folder leads somewhere unknown again; all parts when there is none. A step up after a
    written part cancels it, as `.config/git/../git/config` names `.config/git/config` (review of the code,
    2026-11-30), but not one after an unknown part, which may stand for several (checklist review, 2026-11-30)."""
    parts = Path(os.path.expanduser(word)).parts
    hidden = [index for index, part in enumerate(parts) if is_hidden(part)]
    written = parts[hidden[-1] + 1 :] if hidden else parts
    normal = Path(os.path.normpath(os.path.join(*written))).parts if written else ()
    steps = [index for index, part in enumerate(normal) if part == _PARENT_FOLDER]

    return list(normal[steps[-1] + 1 :] if steps else normal)


def _list_path_ends(roots: Sequence[str]) -> list[list[str]]:
    """The last parts of each asked place's path that tell it apart, without case."""
    ends = []

    for root in roots:
        parts = [part.casefold() for part in Path(root).parts]

        ends += [parts[index:] for index in range(1, len(parts)) if is_distinctive_end(parts, index)]
    return ends


def _may_reach_asked_place(parts: Sequence[str], ends: Sequence[list[str]], config_directory: str) -> bool:
    """Whether a path end in an unknown folder may name an asked place: a project's settings or Git folder, or a path
    that starts as one of the asked places' path ends does."""
    folded = [part.casefold() for part in parts]

    return bool(folded) and (
        _is_git_internal(os.path.join(*parts))
        or _is_project_config(os.path.join(*parts), config_directory)
        or any(folded[: len(end)] == end for end in ends)
    )


def _list_asked_roots() -> list[str]:
    config_directory = _resolve(str(_read_config_directory()))
    roots = [os.path.join(config_directory, part) for part in _ASKED_CONFIG_PARTS]
    roots += [_resolve(path) for path in _ASKED_HOME_PATHS]
    roots += [
        _resolve(os.path.join(base, folder))
        for variable, folders in _XDG_ASKED_FOLDERS.items()
        for base in [os.environ.get(variable)]
        if base
        for folder in folders
    ]

    return roots


def _list_program_roots() -> tuple[str, ...]:
    """Homebrew's folders, asked about only where the guard sees a write, since every project names their programs as
    arguments to programs the guard cannot tell read or write, as `uv --python /opt/homebrew/bin/python3` (review of the
    plan, 2026-12-28)."""
    return _resolve_folders(tuple(map(os.path.expanduser, _list_program_folders())))


@functools.cache
def _resolve_folders(folders: tuple[str, ...]) -> tuple[str, ...]:
    """The folders resolved, kept for the rest of the judgment for the same folders: on a Mac, resolving
    `/home/linuxbrew/.linuxbrew` asks the automounter that serves /home and took 18 ms each time, and a judgment read
    Homebrew's folders two or three times (2026-12-29)."""
    return tuple(map(_resolve, folders))


def _list_program_folders() -> list[str]:
    """Homebrew's folders as written, which this account can write and from which every project runs gh, node, and
    their libraries and settings (/usr/local is Homebrew's on an Intel Mac and only the administrator's elsewhere;
    follow-up of 2026-12-17), with `HOMEBREW_PREFIX` when it names a folder other than the root, since a relative one
    would be read where the guard runs."""
    prefix = os.environ.get(_HOMEBREW_PREFIX_VARIABLE, "").rstrip(os.sep)

    return [*HOMEBREW_FOLDERS, *([prefix] if os.path.isabs(prefix) else [])]


def _names_program_folder(code: str, folders: Sequence[str]) -> bool:
    """Whether inline code names one of `folders` up to the end of a path part, in any letter case, since this Mac's
    file system ignores case, and also where the code joins the rest on, as `Path('/opt/homebrew') / 'bin'` and
    `os.path.join('/opt/homebrew', 'bin')` do (review of the code, 2026-12-28)."""
    names = [re.escape(name) for name in dict.fromkeys(folder.rstrip(os.sep) for folder in folders) if name]
    pattern = rf"(?:{'|'.join(names)})(?![\w.-])"

    return bool(names) and re.search(pattern, code, re.IGNORECASE) is not None


def _find_settings_command(calls: Sequence[CommandCall]) -> list[Finding]:
    """Commands that change settings without naming a settings file: a crontab, the agents' own settings, tool
    servers, and plugins, and the app's stored preferences."""
    return [
        Finding(Decision.ASK, _SETTINGS_COMMAND_REASON.format(command=show_call_words(call)))
        for call in calls
        if _is_settings_command(call)
    ]


def _is_settings_command(call: CommandCall) -> bool:
    """Only a bare `crontab -l` reads; `defaults` counts by the app's domain, given as a name or a preferences file;
    the service managers' environment and unit actions, and bus calls to their environment methods, change the variables
    every later scheduled job or service gets, which can make it load other code, or what starts (follow-up of
    2026-12-08)."""
    program = read_program(call)
    words = list_operands(call)

    if program == _CRONTAB_PROGRAM:
        return call.argv[1:] != [_CRONTAB_LIST_OPTION]
    elif program in _AGENT_PROGRAMS:
        return _is_agent_setting_change(words) and not _asks_for_help(call.argv[1:])
    elif program == _DEFAULTS_PROGRAM:
        return words[:1] != [] and words[0] in _DEFAULTS_WRITES and _APP_DOMAIN_MARK in "".join(words[1:2])
    elif program in _SERVICE_ENVIRONMENT_ACTIONS:
        return _read_service_action(call) in _SERVICE_ENVIRONMENT_ACTIONS[program] and not _asks_service_for_help(call)
    elif program == _ACTIVATION_ENVIRONMENT_PROGRAM:
        return _ACTIVATION_READ_OPTIONS.isdisjoint(_list_leading_options(call.argv[1:]))
    elif program in _BUS_CALL_PROGRAMS:
        return any(method in word.casefold() for word in call.argv[1:] for method in _BUS_CHANGE_METHODS)
    else:
        return False


def _find_orca_change(calls: Sequence[CommandCall]) -> list[Finding]:
    """Orca commands other than the reads `orca --help` lists (read 2026-11-29) and plain messages to a Claude Code
    terminal on this computer, with a reason by their group, and requests that carry Orca's hook headers, which speak
    for its hooks. A command that sets a variable keeps every message asking, since Orca picks its server and sender
    from variables while the guard looks up recipients with its own (second review of the Orca message rule,
    2026-12-06)."""
    findings = []
    keeps_environment = not any(list_assigned_names(call) for call in calls)

    for call in calls:
        words = _read_orca_words(call)

        if (
            words is not None
            and not _is_orca_read(words)
            and not (keeps_environment and _is_guarded_orca_message(call))
        ):
            findings.append(Finding(Decision.ASK, _choose_orca_reason(words).format(command=show_call_words(call))))
        elif any(header in argument.casefold() for argument in call.argv for header in _ORCA_HOOK_HEADERS):
            findings.append(Finding(Decision.ASK, _ORCA_HOOK_REASON.format(command=show_call_words(call))))
    return findings


def _read_orca_words(call: CommandCall) -> list[str] | None:
    start = _find_orca_start(call)

    return None if start is None else call.argv[start:]


def _find_orca_start(call: CommandCall) -> int | None:
    """Where the words given to Orca's command line start, whether it runs under a name its install gives it (`orca`,
    `orca-ide`, `orca-dev`, as `is_orca_call` reads them) or through the app's own script entry; `orca-ide terminal
    close` once passed where `orca terminal close` asked (follow-up of 2026-12-12)."""
    entries = [
        index for index, word in enumerate(call.argv) if _ORCA_APP_MARK in word and word.endswith(_ORCA_CLI_ENTRY)
    ]

    if is_orca_call(call):
        return 1
    elif entries:
        return entries[0] + 1
    elif call.argv and _ORCA_APP_MARK in call.argv[0]:
        return 1
    else:
        return None


def _is_orca_read(words: list[str]) -> bool:
    """A read path given first and in order, before any option, so an option's value never reads as an action; or
    help for at most a group and an action."""
    leading = list(itertools.takewhile(lambda word: not word.startswith(_OPTION_PREFIX), words))
    is_help = (
        bool(words)
        and words[-1] in _ORCA_HELP_WORDS
        and len(words) - 1 <= _ORCA_HELP_DEPTH
        and not any(word.startswith(_OPTION_PREFIX) for word in words[:-1])
    )

    return not words or is_help or any(tuple(leading[: len(path)]) == path for path in _ORCA_READ_PATHS)


def _is_guarded_orca_message(call: CommandCall) -> bool:
    """A plain message whose recipient Orca lists as a Claude Code terminal on this computer, which judges its own calls
    with this guard or Claude Code's own questions. A Codex session only records its calls, and this computer cannot
    look up a session on another one, so mail to them keeps asking (review of the Orca message rule, 2026-12-06)."""
    message = _read_orca_message(call)
    recipient = None if message is None else _find_orca_recipient(message)

    return recipient is not None and _is_claude_orca_terminal(recipient)


class _OrcaMessage(NamedTuple):
    """A send or reply that only addresses and words one message, with its options by name."""

    action: str
    options: dict[str, str | None]


def _read_orca_message(call: CommandCall) -> _OrcaMessage | None:
    """An `orca orchestration send` to one terminal or a `reply`, with only the listed options, a type that informs or
    asks, and this terminal as the sender if one is named, run here by a session whose terminal Orca named; None for
    anything else, for any word known only at run time, since an unquoted one may split into options the hook cannot
    see, and for a call on another computer or through a runner, whose Orca the guard does not ask (plan, Orca message
    rule, and its second review, 2026-12-06)."""
    start = _find_orca_start(call)
    words = _read_orca_words(call) or []
    action = words[1] if len(words) > 1 and words[0] == _ORCA_MESSAGE_GROUP else ""

    if (
        start is None
        or action not in _ORCA_MESSAGE_VALUE_OPTIONS
        or call.dynamic_name
        or call.unknown_arguments
        or call.dynamic_words
        or call.assignments
        or _count_inner_levels(call) > 0
        or _read_own_orca_terminal() is None
    ):
        return None
    else:
        options = _read_orca_options(call, start + 2)
        values = {} if options is None else {option.name: option.value for option in options}
        is_plain = (
            options is not None
            and len(values) == len(options)
            and _ORCA_REQUIRED_OPTIONS[action] in values
            and all(_is_plain_orca_option(action, option) for option in options)
        )

        return _OrcaMessage(action, values) if is_plain else None


class _OrcaOption(NamedTuple):
    name: str
    value: str | None


def _read_orca_options(call: CommandCall, start: int) -> list[_OrcaOption] | None:
    """The options from `start` on, read as Orca reads them: `--name=value`, an output switch alone, or the next word
    as the value unless it starts with `--`; None when a word is no option, which Orca would read otherwise."""
    options = []
    index = start

    while index < len(call.argv):
        word = call.argv[index]
        name, separator, value = word.removeprefix(_ORCA_LONG_OPTION_PREFIX).partition(_VALUE_SEPARATOR)
        following = call.argv[index + 1] if index + 1 < len(call.argv) else _ORCA_LONG_OPTION_PREFIX

        if not word.startswith(_ORCA_LONG_OPTION_PREFIX):
            return None
        elif separator:
            options.append(_OrcaOption(name, value))
            index += 1
        elif name in _ORCA_OUTPUT_SWITCHES or following.startswith(_ORCA_LONG_OPTION_PREFIX):
            options.append(_OrcaOption(name, None))
            index += 1
        else:
            options.append(_OrcaOption(name, following))
            index += 2
    return options


def _is_plain_orca_option(action: str, option: _OrcaOption) -> bool:
    """A listed option with its value: one terminal as the target, a type that informs or asks, and only this terminal
    as the sender, since Orca lets an agent name another session's id there (review, 2026-12-06)."""
    if option.name in _ORCA_OUTPUT_SWITCHES:
        return option.value is None
    elif option.name not in _ORCA_MESSAGE_VALUE_OPTIONS[action] or option.value is None:
        return False
    elif option.name == _ORCA_TARGET_OPTION:
        return bool(_ORCA_TERMINAL_HANDLE_PATTERN.fullmatch(option.value))
    elif option.name == _ORCA_TYPE_OPTION:
        return option.value in _ORCA_MESSAGE_TYPES
    elif option.name == _ORCA_SENDER_OPTION:
        return option.value == _read_own_orca_terminal()
    else:
        return True


def _read_own_orca_terminal() -> str | None:
    """This session's terminal handle as Orca gave it at launch, which the session's commands cannot change for the
    hook; None when Orca named none."""
    handle = os.environ.get(_ORCA_TERMINAL_VARIABLE, "")

    return handle if _ORCA_TERMINAL_HANDLE_PATTERN.fullmatch(handle) else None


def _find_orca_recipient(message: _OrcaMessage) -> str | None:
    """The terminal a send names, or the terminal on this computer that sent the mail a reply answers, since Orca
    returns a reply there; a sender on another server reads `term_… on <server>` and names no terminal here."""
    if message.action == _ORCA_SEND_ACTION:
        return message.options.get(_ORCA_TARGET_OPTION)
    else:
        message_id = message.options.get(_ORCA_MESSAGE_ID_OPTION)
        sender = None if message_id is None else _find_orca_mail_sender(message_id)

        return sender if sender is not None and _ORCA_TERMINAL_HANDLE_PATTERN.fullmatch(sender) else None


def _find_orca_mail_sender(message_id: str) -> str | None:
    """Who sent this terminal the mail `message_id`, when Orca lists exactly one such mail addressed here, or None."""
    terminal = _read_own_orca_terminal()
    answer = None if terminal is None else _run_orca((*_ORCA_MAIL_ARGUMENTS, terminal))
    messages = [
        message
        for message in _read_orca_rows(answer, _ORCA_MESSAGES_KEY) or []
        if message.get(_ORCA_MESSAGE_ID_KEY) == message_id
    ]
    sender = messages[0].get(_ORCA_SENDER_KEY) if len(messages) == 1 else None

    return sender if isinstance(sender, str) and messages[0].get(_ORCA_RECIPIENT_KEY) == terminal else None


def _is_claude_orca_terminal(handle: str) -> bool:
    """Whether Orca lists `handle` once, as a live terminal on this computer that runs Claude Code."""
    terminals = [
        terminal
        for terminal in _read_orca_rows(_run_orca(_ORCA_TERMINAL_LIST_ARGUMENTS), _ORCA_TERMINALS_KEY) or []
        if terminal.get(_ORCA_HANDLE_KEY) == handle
    ]

    return (
        len(terminals) == 1
        and terminals[0].get(_ORCA_AGENT_KEY) == _ORCA_CLAUDE_AGENT
        and terminals[0].get(_ORCA_HOST_KEY) == _ORCA_LOCAL_HOST
    )


def _read_orca_rows(answer: Any, key: str) -> list[dict[str, Any]] | None:
    """The rows under `result.<key>` of an answer Orca marks as succeeded, or None for any other shape, a row that is
    no record included, so that a changed or partial answer asks rather than passing on what the guard could read."""
    result = (
        answer.get(_ORCA_RESULT_KEY) if isinstance(answer, dict) and answer.get(_ORCA_ANSWER_OK_KEY) is True else None
    )
    rows = result.get(key) if isinstance(result, dict) else None

    return rows if isinstance(rows, list) and all(isinstance(row, dict) for row in rows) else None


@functools.cache
def _run_orca(arguments: tuple[str, ...]) -> Any:
    """Orca's JSON answer to a read, from the command line Orca named when it started this session, rather than a
    program on the search path or one the command names, which the session can place or has not been approved yet
    (second review of the Orca message rule, 2026-12-06); None when it is missing or cannot answer in time. Kept for
    the hook's run, so a command with several messages reads each list once."""
    directory = os.environ.get(_ORCA_PROGRAM_DIRECTORY_VARIABLE)
    program = None if directory is None else Path(directory) / _ORCA_PROGRAM

    if program is None or not program.is_file():
        return None
    else:
        try:
            result = subprocess.run(
                [str(program), *arguments],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=_ORCA_TIMEOUT_SECONDS,
                check=False,
            )

            return json.loads(result.stdout) if result.returncode == _EXIT_SUCCESS else None
        except (OSError, subprocess.TimeoutExpired, ValueError, RecursionError):
            return None


def _choose_orca_reason(words: list[str]) -> str:
    group = words[0] if words else ""

    if group in _ORCA_SESSION_GROUPS:
        return _ORCA_SESSION_REASON
    elif group in _ORCA_OUTWARD_GROUPS:
        return _ORCA_OUTWARD_REASON
    else:
        return _ORCA_SETTINGS_REASON


def _is_agent_setting_change(words: list[str]) -> bool:
    """`claude mcp add`, `codex mcp remove`, `claude plugin install` and the like. The group word is searched for
    rather than read first, since an option's value such as a model name comes before it. `claude plugin --help`
    lists `details` and `validate` as reads (read 2026-11-30)."""
    groups = [index for index, word in enumerate(words) if word in _AGENT_SETTING_GROUPS]
    action = words[groups[0] + 1] if groups and groups[0] + 1 < len(words) else ""

    return bool(groups) and action not in _SETTING_READ_ACTIONS


def _asks_for_help(arguments: Sequence[str]) -> bool:
    """`--help` or `-h` before `--` prints the command's help and changes nothing, as `claude plugin install <name>
    --help` showed, leaving the plugin list unchanged (2026-11-30); after `--`, or after the program `mcp add`
    registers starts, it belongs to that program, which Codex 0.163.0 reads as every word after the server's name
    (review of the code, 2026-11-30); Claude's own help puts `--` before a server's options, and how it reads them
    without one was not checked, so it is asked the same way (checklist review, 2026-11-30)."""
    before_end = arguments[: arguments.index(_OPTION_END)] if _OPTION_END in arguments else arguments
    own_words = before_end[: _find_added_command(before_end)]

    return any(word in _HELP_OPTIONS for word in own_words)


def _find_added_command(arguments: Sequence[str]) -> int:
    """Where the program `mcp add` registers starts: the second word after `add` that is no option, counting an
    option's value as such a word so it errs early; the end when there is none."""
    positions = [index for index, word in enumerate(arguments) if not word.startswith(_OPTION_PREFIX)]
    words = [arguments[index] for index in positions]
    starts = [
        positions[offset + _ADDED_COMMAND_OFFSET]
        for offset in range(len(positions) - _ADDED_COMMAND_OFFSET)
        if tuple(words[offset : offset + len(_MCP_ADD_WORDS)]) == _MCP_ADD_WORDS
    ]

    return starts[0] if starts else len(arguments)


def _is_project_config(path: str, config_directory: str) -> bool:
    """A project's own `.claude` folder or `.mcp.json`; a task worktree under `.claude/worktrees` is a checkout, and
    the installed settings folder itself is checked apart."""
    parts = [part.casefold() for part in Path(path).parts]
    folders = [
        index
        for index, part in enumerate(parts)
        if part == _PROJECT_CONFIG_NAME and parts[index + 1 : index + 2] != [_WORKTREES_FOLDER]
    ]
    is_project_folder = bool(folders) and str(Path(*parts[: folders[-1] + 1])) != config_directory.casefold()

    return is_project_folder or os.path.basename(path).casefold() == _PROJECT_MCP_FILE


def _is_git_internal(path: str) -> bool:
    return _GIT_FOLDER in [part.casefold() for part in Path(path).parts]


def _is_in_hooks_folder(path: str) -> bool:
    """Whether a path lies in the hooks folder Git really uses for its repository, which settings may move, or in the
    worktree's .githooks folder that install.py's link there runs."""
    folder = _find_existing_folder(path)
    hooks = _run_git(folder, list(_GIT_HOOKS_PATH_ARGUMENTS), {})

    if hooks is None:
        return False
    elif _is_under_any(path, [_resolve(hooks)]):
        return True
    else:
        return _is_commit_hook_linked(hooks) and _is_in_linked_hooks_folder(path, folder)


def _is_commit_hook_linked(hooks: str) -> bool:
    """Read no further than a hook's start and never from a pipe or folder; a hook there, or a hooks folder, that
    cannot be read may hold the link, so it counts as one and the write is asked about. Only a missing hook is no
    link: os.path.isfile took an unreadable hooks folder for that (Carbon review of #227, 2026-12-27)."""
    hook = os.path.join(hooks, _LINKED_HOOK_NAME)

    try:
        is_file = stat.S_ISREG(os.stat(hook).st_mode)
        start = read_file_head(hook) if is_file else None

        return start is not None and _COMMIT_HOOK_MARK in start.decode(_ENCODING, errors="replace")
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def _is_in_linked_hooks_folder(path: str, folder: str) -> bool:
    top = _run_git(folder, list(_GIT_TOP_FOLDER_ARGUMENTS), {})

    return top is not None and _is_under_any(path, [_resolve(os.path.join(top, _LINKED_HOOKS_FOLDER))])


def _find_existing_folder(path: str) -> str:
    folder = os.path.dirname(path)

    while folder != os.path.dirname(folder) and not os.path.isdir(folder):
        folder = os.path.dirname(folder)
    return folder


def _find_project_settings(tool_name: str, tool_input: dict[str, Any], cwd: str | None) -> list[Finding]:
    targets = [
        path
        for path, content in _list_file_tool_writes(tool_name, tool_input, cwd)
        if _PROJECT_SETTINGS_PATTERN.search(path) and any(word in content for word in _HOOK_DISABLING_WORDS)
    ]

    return [Finding(Decision.DENY, _PROJECT_SETTINGS_REASON.format(target=target)) for target in targets]


def _find_deletion(
    tool_name: str,
    tool_input: dict[str, Any],
    calls: Sequence[CommandCall],
    session_id: str,
    cwd: str | None,
) -> list[Finding]:
    """Deleting commands, and the files a patch deletes, from the patch tool or an `apply_patch` program."""
    exempt_roots = _list_exempt_roots(session_id)
    patch_deletions = _list_patch_deletions(tool_name, tool_input, calls, cwd)

    return [
        *(
            Finding(Decision.ASK, _DELETION_REASON.format(command=show_call_words(call)))
            for call in calls
            if _is_deletion(call) and not _deletes_only_under(call, exempt_roots)
        ),
        *(
            Finding(Decision.ASK, _DELETION_REASON.format(command=f"{PATCH_TOOL} {path}"))
            for path in patch_deletions
            if not _is_inside_any(path, exempt_roots)
        ),
    ]


def _list_patch_deletions(
    tool_name: str, tool_input: dict[str, Any], calls: Sequence[CommandCall], cwd: str | None
) -> list[str]:
    tool_deletions = [
        _resolve(join_folder(cwd, path))
        for patch_file in _list_tool_patch_files(tool_name, tool_input)
        if patch_file.kind == PatchFileKind.DELETE
        for path in patch_file.list_paths()
    ]
    call_deletions = [
        _resolve(join_cwd(call, path))
        for call in calls
        for patch_file in call.read_patch_files()
        if patch_file.kind == PatchFileKind.DELETE
        for path in patch_file.list_paths()
    ]

    return [*tool_deletions, *call_deletions]


def _is_deletion(call: CommandCall) -> bool:
    """Inline code counts by the calls that delete files, read as `_deletes_in_code` describes; `find` and
    Claude Code's `bfs` stand-in by their delete actions (`bfs --help`, read 2026-11-30)."""
    program = read_program(call)
    tool = (read_embedded_tool(call.argv[0], call.assignments) if call.argv else "") or program
    arguments = call.argv[1:]

    if call.dynamic_name or is_hidden(call.argv[0] if call.argv else ""):
        return True
    elif program == _TRUNCATE_PROGRAM:
        return not _read_truncate_size(arguments).startswith(_GROWING_SIZE_PREFIX)
    elif tool == FIND_PROGRAM:
        return any(argument in FIND_REMOVING_ACTIONS for argument in arguments)
    elif program == "rsync":
        return any(argument.startswith(_RSYNC_DELETE_PREFIXES) for argument in arguments)
    elif read_interpreter(call) in CODE_INTERPRETERS:
        return _deletes_in_code(read_interpreter(call), _read_given_code(call))
    else:
        return program in _DELETE_PROGRAMS


def _deletes_in_code(interpreter: str, code: str) -> bool:
    """Python counts by what its syntax refers to, with the names its imports give, so a list's `remove` and a
    string's `removeprefix` do not count, as 164 of 172 asks on the word showed (replay of 7 days of commands,
    2026-11-30), while `os.remove` under any name, called, stored, or handed on, does; other languages, and Python
    that does not parse or looks names up itself, count by the names their delete calls have, whatever spacing or
    object comes before them (review of the code, 2026-11-30)."""
    found = _finds_python_deletion(code) if interpreter in _PYTHON_PROGRAMS else None

    return found if found is not None else bool(_INLINE_DELETE_PATTERN.search(code))


def _finds_python_deletion(code: str) -> bool | None:
    """Whether Python code refers to a delete function or runs a command that deletes, or None when it does not parse
    or looks names up in ways only the text can show (`exec`, `__import__`, `__dict__`, `getattr` of a computed
    name)."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return None
    else:
        nodes = list(ast.walk(tree))
        imports = _read_python_imports(nodes)
        calls = {id(node.func): node for node in nodes if isinstance(node, ast.Call)}
        names = _PythonNames(imports, _hands_modules_on(nodes, imports), calls)
        looks_up = any(_looks_up_names(node, names) for node in nodes)

        return None if looks_up else any(_is_python_deletion(node, names) for node in nodes)


def _read_python_imports(nodes: Sequence[ast.AST]) -> dict[str, str]:
    """What each imported name stands for (`o` for `os`, `remove` for `os.remove`), a star import keyed by
    `*` and its module."""
    names: dict[str, str] = {}

    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                module = alias.name.partition(_PYTHON_MODULE_SEPARATOR)[0]
                names[alias.asname or module] = module
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""

            for alias in node.names:
                key = _STAR_IMPORT + module if alias.name == _STAR_IMPORT else alias.asname or alias.name
                names[key] = f"{module}{_PYTHON_MODULE_SEPARATOR}{alias.name}"
    return names


def _hands_modules_on(nodes: Sequence[ast.AST], imports: dict[str, str]) -> bool:
    """Whether the code uses a delete or command module other than to reach one of its names, as a value it can keep
    under another name or pass on (`o = os`, `f(os)`)."""
    roots = {id(node.value) for node in nodes if isinstance(node, ast.Attribute)}
    modules = _PYTHON_DELETE_MODULES | _PYTHON_SHELL_MODULES

    return any(
        isinstance(node, ast.Name) and id(node) not in roots and imports.get(node.id) in modules for node in nodes
    )


def _looks_up_names(node: ast.AST, names: _PythonNames) -> bool:
    """Whether code reaches a name in a way only the text shows: running code it builds, importing by a computed name,
    reading a namespace, or `getattr` with a name it computes or handed on; `re.compile` and other methods of the
    same name do not count, as 8 asks on regular expressions showed (replay of 7 days of commands, 2026-11-30)."""
    if isinstance(node, ast.Name):
        return node.id in _PYTHON_DYNAMIC_BUILTINS or (
            node.id == _GETATTR_NAME and _read_getattr_name(node, names) is None
        )
    elif isinstance(node, ast.Attribute):
        return node.attr in _PYTHON_DYNAMIC_ATTRIBUTES
    elif isinstance(node, (ast.Import, ast.ImportFrom)):
        modules = [node.module] if isinstance(node, ast.ImportFrom) else [alias.name for alias in node.names]

        return _PYTHON_BUILTINS_MODULE in modules
    else:
        return False


def _read_getattr_name(function: ast.expr, names: _PythonNames) -> str | None:
    """The name a `getattr` call fetches when the code gives it as text, or None when it computes it or hands
    `getattr` on uncalled."""
    call = names.calls.get(id(function))
    name = call.args[_GETATTR_NAME_POSITION] if call and len(call.args) > _GETATTR_NAME_POSITION else None

    return _read_python_text(name) if name else None


def _is_python_deletion(node: ast.AST, names: _PythonNames) -> bool:
    """A delete function by its imported name or fetched by `getattr`, a delete method of a path, a delete function
    of a delete module rather than of a value the code made (a list's `remove`, `sys.path.remove`), or a command
    runner of a command module that runs a command that deletes; a runner `getattr` fetches counts, since the
    command it is given is not read."""
    if isinstance(node, ast.Name):
        origins = _list_name_origins(node.id, names.imports)
        fetched = _read_getattr_name(node, names) if node.id == _GETATTR_NAME else None

        return (
            any(map(_is_delete_function, origins))
            or (any(map(_is_command_runner, origins)) and _runs_deleting_command(node, names))
            or (fetched is not None and (fetched in _PYTHON_DELETE_FUNCTIONS or _is_command_runner_name(fetched)))
        )
    elif isinstance(node, ast.Attribute):
        return (
            node.attr in _PYTHON_PATH_DELETE_METHODS
            or (node.attr in _PYTHON_DELETE_FUNCTIONS and _reaches_module(node.value, _PYTHON_DELETE_MODULES, names))
            or (
                _is_command_runner_name(node.attr)
                and _reaches_module(node.value, _PYTHON_SHELL_MODULES, names)
                and _runs_deleting_command(node, names)
            )
        )
    else:
        return False


def _list_name_origins(name: str, imports: dict[str, str]) -> list[str]:
    """What a bare name may stand for: what its import gives, or the same name in each module imported with `*`."""
    if name in imports:
        return [imports[name]]
    else:
        modules = [key[len(_STAR_IMPORT) :] for key in imports if key.startswith(_STAR_IMPORT)]

        return [f"{module}{_PYTHON_MODULE_SEPARATOR}{name}" for module in modules]


def _is_delete_function(origin: str) -> bool:
    module, _, name = origin.rpartition(_PYTHON_MODULE_SEPARATOR)

    return module.partition(_PYTHON_MODULE_SEPARATOR)[0] in _PYTHON_DELETE_MODULES and name in _PYTHON_DELETE_FUNCTIONS


def _is_command_runner(origin: str) -> bool:
    module, _, name = origin.rpartition(_PYTHON_MODULE_SEPARATOR)

    return module.partition(_PYTHON_MODULE_SEPARATOR)[0] in _PYTHON_SHELL_MODULES and _is_command_runner_name(name)


def _is_command_runner_name(name: str) -> bool:
    return name in _PYTHON_SHELL_RUNNERS or name.startswith(_PYTHON_PROGRAM_RUNNER_PREFIXES)


def _reaches_module(value: ast.expr, modules: frozenset[str], names: _PythonNames) -> bool:
    """Whether a method's object is one of the modules under any name it was imported as, or may be one because the
    code hands such a module on; a value the code made, such as a list, is not, nor is another module (`sys`)."""
    root: ast.expr = value

    while isinstance(root, (ast.Attribute, ast.Subscript, ast.Call)):
        root = root.func if isinstance(root, ast.Call) else root.value
    if isinstance(root, ast.Name) and root.id in names.imports:
        return names.imports[root.id].partition(_PYTHON_MODULE_SEPARATOR)[0] in modules
    else:
        return names.hands_modules_on


def _runs_deleting_command(function: ast.expr, names: _PythonNames) -> bool:
    """Whether a command runner deletes: called with a command that deletes, read by the rules for a command line, or
    with one the code builds, or handed on uncalled, which only the run shows (review of the code, 2026-11-30)."""
    call = names.calls.get(id(function))
    command = _read_python_command(call) if call else None

    return command is None or any(map(_is_deletion, expand_command(command, None)))


def _read_python_command(call: ast.Call) -> str | None:
    """The command a runner call gives as one line: its first list of words, or else its first text; None when the
    code builds it."""
    arguments = [*call.args, *(keyword.value for keyword in call.keywords if keyword.arg == _PYTHON_COMMAND_KEYWORD)]
    words = next((argument for argument in arguments if isinstance(argument, (ast.List, ast.Tuple))), None)

    if words is not None:
        texts = [text for text in map(_read_python_text, words.elts) if text is not None]

        return shlex.join(texts) if len(texts) == len(words.elts) else None
    elif arguments:
        return _read_python_text(arguments[0])
    else:
        return None


def _read_python_text(node: ast.expr) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _read_truncate_size(arguments: Sequence[str]) -> str:
    """The size truncate sets, from `-s SIZE`, `-sSIZE`, or `--size=SIZE`; "" when it takes another file's size."""
    attached = [
        argument.removeprefix(_TRUNCATE_SIZE_OPTION)
        for argument in arguments
        if argument.startswith(_TRUNCATE_SIZE_OPTION) and argument != _TRUNCATE_SIZE_OPTION
    ]

    return (
        _find_option_value(arguments, _TRUNCATE_SIZE_OPTION)
        or _find_option_value(arguments, _TRUNCATE_LONG_SIZE_OPTION)
        or next(iter(attached), "")
    )


def _deletes_only_under(call: CommandCall, roots: Sequence[str]) -> bool:
    operands = list_operands(call)
    is_readable = not is_remote(call) and not call.unknown_arguments and not any(map(is_hidden, call.argv))
    resolved = [_resolve(join_cwd(call, operand)) for operand in operands]

    return (
        is_readable
        and bool(resolved)
        and all(_is_inside_any(path, roots) for path in resolved)
    )


def _list_exempt_roots(session_id: str) -> list[str]:
    """This session's own temporary folders and the inside of the user's temporary folder, never their roots."""
    scratch_root = Path(SCRATCH_ROOT.format(uid=os.getuid()))
    scratch_folders = list(scratch_root.glob(f"*/{session_id}")) if session_id and scratch_root.is_dir() else []
    temp_directory = os.environ.get(TEMP_DIRECTORY_VARIABLE)

    return [_resolve(str(folder)) for folder in scratch_folders] + (
        [_resolve(temp_directory)] if temp_directory else []
    )


def _find_install_or_merge(calls: Sequence[CommandCall]) -> list[Finding]:
    findings = []

    for call in calls:
        install_index = find_script_index(call.argv, _INSTALL_SCRIPT)
        auto_install_index = find_script_index(call.argv, _AUTO_INSTALL_SCRIPT)
        merge_index = find_script_index(call.argv, _MERGE_SCRIPT)

        is_asked_install = install_index >= 0 and (
            _has_hidden_script_arguments(call, install_index)
            or _is_asked_install(join_cwd(call, call.argv[install_index]), call.argv)
        )
        is_asked_auto_install = auto_install_index >= 0 and (
            _has_hidden_script_arguments(call, auto_install_index)
            or _is_asked_auto_install(call.argv[auto_install_index + 1 :])
        )

        if is_asked_install or is_asked_auto_install:
            findings.append(Finding(Decision.ASK, _INSTALL_REASON.format(command=show_call_words(call))))
        elif (
            merge_index >= 0
            and not _asks_for_help_only(call.argv[merge_index + 1 :])
            and not _is_other_repository(call.cwd)
            and _changes_safety_files(call, merge_index)
        ):
            findings.append(Finding(Decision.ASK, _MERGE_REASON.format(command=show_call_words(call))))
    return findings


def _asks_for_help_only(arguments: Sequence[str]) -> bool:
    """`--help` or `-h` alone, which argparse answers before the script does anything else, as pr-merge.py reads its
    options first (Mac record of `pr-merge.py --help`, 2026-12-06)."""
    return len(arguments) == 1 and arguments[0] in _HELP_OPTIONS


def _is_asked_install(script: str, argv: Sequence[str]) -> bool:
    """A writing install goes ahead only from the reviewed upstream script: --apply also needs --from-upstream, and the
    session-start catch-up, which fast-forwards the checkout, needs the script alone (review of the code, 2026-12-06)."""
    options = _expand_argparse_options(argv, _INSTALL_OPTIONS)
    is_local_apply = _INSTALL_WRITE_OPTION in options and _INSTALL_UPSTREAM_OPTION not in options

    if not options & _INSTALL_WRITE_OPTIONS:
        return False
    elif is_local_apply or options & _INSTALL_ASKED_OPTIONS:
        return True
    else:
        return not _is_upstream_install_script(script)


def _has_hidden_script_arguments(call: CommandCall, script_index: int) -> bool:
    """An argument only the run decides, such as a loop variable or a command substitution, can be any option or
    command, so an install or the scheduled install's tool given one is asked (review of the code, 2026-12-17)."""
    return call.unknown_arguments or any(index > script_index for index in call.dynamic_words)


def _is_asked_auto_install(arguments: Sequence[str]) -> bool:
    """The scheduled install's tool installs unattended from the repository its recorded environment names, so every
    command but reading is asked wherever the tool lies: run, enable, and disable change what the schedule does,
    wrapping the LaunchAgents and launchctl writes this guard asks about, and launchd runs the schedule without this
    guard (review of the revival plan and code, 2026-12-17); approve records the person's acceptance of a line only
    this computer has. Only status and help pass. --remote names the repository every later run installs from, so it
    is asked wherever it stands, since argparse also reads `--remote status enable` as enable with the remote
    "status"; a line that sets a folder enable keeps for every later run is asked with it (review of the code r2 and r3,
    2026-12-07)."""
    options = _expand_argparse_options(arguments, _AUTO_INSTALL_OPTIONS)
    command = next((word for word in arguments if not word.startswith("-")), "")
    is_reading = _LONG_HELP_OPTION in options or "-h" in arguments or command in _AUTO_INSTALL_READ_COMMANDS

    return _AUTO_INSTALL_REMOTE_OPTION in options or not is_reading


def _expand_argparse_options(argv: Sequence[str], known: Sequence[str]) -> set[str]:
    """Option names as argparse reads them, where an unambiguous prefix stands for the whole option."""
    names = set()

    for word in argv:
        stem = word.split(_VALUE_SEPARATOR, 1)[0]
        matches = (
            [option for option in known if option.startswith(stem)] if stem.startswith(_LONG_OPTION_PREFIX) else []
        )

        if stem in known:
            names.add(stem)
        elif len(matches) == 1:
            names.add(matches[0])
    return names


def _is_upstream_install_script(script: str) -> bool:
    """Whether the install script that runs belongs to the recorded checkout, or a worktree of it, and matches its
    origin's default branch byte for byte; a clone elsewhere, whose origin may be an unmerged checkout, is asked about
    (review of plan v3, 2026-11-29)."""
    repository = os.path.dirname(os.path.dirname(script))
    recorded = _read_recorded_checkout()
    common = _read_git_common_folder(repository)
    local = _run_git(repository, ["hash-object", "--no-filters", script], {})
    upstream = _run_git(recorded, ["rev-parse", "--verify", "--quiet", _UPSTREAM_INSTALL_PATH], {})

    return (
        common is not None and common == _read_git_common_folder(recorded) and local is not None and local == upstream
    )


def _read_recorded_checkout() -> str | None:
    record = _read_config_directory() / _INSTALL_STATE_DIRECTORY / _CHECKOUT_RECORD_FILE
    text = record.read_text(encoding=_ENCODING).strip() if record.is_file() else ""

    return text or None


def _read_git_common_folder(folder: str | None) -> str | None:
    common = _run_git(folder, ["rev-parse", "--path-format=absolute", "--git-common-dir"], {})

    return _resolve(common) if common else None


def _is_other_repository(cwd: str | None) -> bool:
    """Whether a folder belongs to a repository other than the shared configuration; a folder outside any repository
    counts as no, and Git not answering in time raises, so the check that asks fails and its own decision applies."""
    root = _run_git(cwd, list(_GIT_TOP_FOLDER_ARGUMENTS), {}) if cwd else None

    return root is not None and not all(
        os.path.exists(os.path.join(root, marker)) for marker in _SHARED_REPOSITORY_MARKERS
    )


def _find_git_risk(calls: Sequence[CommandCall]) -> list[Finding]:
    findings = []

    for call in calls:
        git_command = parse_git_command(call.argv, call.cwd)

        is_risky = git_command is not None and (
            _is_risky_git(git_command, call) or _has_risky_git_settings(git_command, call)
        )

        if is_risky or may_move_git_subcommand(call):
            findings.append(Finding(Decision.ASK, _GIT_REASON.format(command=show_call_words(call))))
    return findings


def _is_risky_git(git_command: GitCommand, call: CommandCall) -> bool:
    subcommand = git_command.subcommand
    arguments = git_command.arguments
    options = _expand_git_options(subcommand, arguments)
    operands = _list_git_operands(subcommand, arguments)
    action = operands[0] if operands else ""

    if is_hidden(subcommand) or git_command.subcommand_index in call.dynamic_words or subcommand in _GIT_ALWAYS_ASKED:
        return True
    elif subcommand == _GIT_CONFIG_SUBCOMMAND:
        return not is_reading_git_config(arguments)
    elif subcommand == "clean":
        return not is_git_clean_dry_run(arguments)
    elif subcommand == "restore":
        return not (options & _GIT_RESTORE_STAGED) or bool(options & _GIT_RESTORE_WORKTREE)
    elif subcommand == "checkout":
        return bool(options & _GIT_ASKED_OPTIONS[subcommand]) or _discards_files(arguments, operands, git_command)
    elif subcommand == "symbolic-ref":
        return bool(options & _GIT_SYMBOLIC_REF_DELETE) or len(operands) >= 2
    elif subcommand == "replay":
        return _GIT_REPLAY_PRINT not in arguments
    elif subcommand == "rebase":
        return _is_risky_rebase(options, operands, git_command, call)
    elif subcommand == "pull":
        return _is_risky_pull(options, operands, arguments, git_command, call)
    elif subcommand == "fetch":
        return bool(options & _GIT_ASKED_OPTIONS[subcommand]) or _overwrites_local_refs(operands)
    elif subcommand in _GIT_ASKED_ACTIONS and action in _GIT_ASKED_ACTIONS[subcommand]:
        return True
    elif (subcommand, action) in _GIT_ASKED_ACTION_OPTIONS:
        return bool(options & _GIT_ASKED_ACTION_OPTIONS[(subcommand, action)])
    else:
        return bool(options & _GIT_ASKED_OPTIONS.get(subcommand, frozenset()))


def _expand_git_options(subcommand: str, arguments: Sequence[str]) -> set[str]:
    """Option names as Git reads them: bundled short options split, letters after a value option dropped, an exact
    name kept, and a long option's prefix of two or more letters counted as each asked option it begins."""
    action_asked = [options for (name, _), options in _GIT_ASKED_ACTION_OPTIONS.items() if name == subcommand]
    asked = _GIT_ASKED_OPTIONS.get(subcommand, frozenset()).union(*action_asked)
    exact = _GIT_EXACT_SAFE_OPTIONS.get(subcommand, frozenset()) | _GIT_REBASE_RESUME_OPTIONS | _GIT_CLEAN_DRY_RUN
    exact |= _GIT_RESTORE_STAGED | _GIT_RESTORE_WORKTREE | _GIT_CLEAN_INTERACTIVE | _GIT_SYMBOLIC_REF_DELETE
    exact |= _GIT_PULL_REBASE_OPTIONS
    names: set[str] = set()

    for argument in _list_git_options(subcommand, arguments):
        stem = argument.split(_VALUE_SEPARATOR, 1)[0]

        if stem in asked or stem in exact:
            names.add(stem)
        elif stem.startswith(_LONG_OPTION_PREFIX) and len(stem) >= _SHORTEST_LONG_PREFIX:
            names |= {option for option in asked | exact if option.startswith(stem)}
        elif not stem.startswith(_LONG_OPTION_PREFIX):
            names |= _expand_short_options(stem[1:], _GIT_VALUE_LETTERS.get(subcommand, ""))
    return names


def _expand_short_options(letters: str, value_letters: str) -> set[str]:
    names = set()

    for letter in letters:
        names.add(_OPTION_PREFIX + letter)

        if letter in value_letters:
            break
    return names


def _list_git_options(subcommand: str, arguments: Sequence[str]) -> list[str]:
    return [argument for argument in _split_git_arguments(subcommand, arguments)[0] if argument != _OPTION_END]


def _list_git_operands(subcommand: str, arguments: Sequence[str]) -> list[str]:
    return _split_git_arguments(subcommand, arguments)[1]


def _split_git_arguments(subcommand: str, arguments: Sequence[str]) -> tuple[list[str], list[str]]:
    """Options and operands, skipping the value an option takes and reading everything after `--` as operands."""
    options: list[str] = []
    operands: list[str] = []
    value_letters = _GIT_VALUE_LETTERS.get(subcommand, "")
    index = 0

    while index < len(arguments):
        argument = arguments[index]
        takes_value = argument in _GIT_VALUE_OPTIONS or (
            len(argument) >= 2 and not argument.startswith(_LONG_OPTION_PREFIX) and argument[-1] in value_letters
        )

        if argument == _OPTION_END:
            options.append(argument)
            operands.extend(arguments[index + 1 :])
            index = len(arguments)
        elif argument.startswith(_OPTION_PREFIX) and len(argument) > 1:
            options.append(argument)
            index += 2 if takes_value and _VALUE_SEPARATOR not in argument else 1
        else:
            operands.append(argument)
            index += 1
    return options, operands


def _discards_files(arguments: Sequence[str], operands: Sequence[str], git_command: GitCommand) -> bool:
    """`git checkout -- <path>`, `git checkout .`, or a checkout naming a file that exists overwrites its changes."""
    work_dir = git_command.work_dir or RUN_TIME_FOLDER

    return (
        _OPTION_END in arguments
        or "." in operands
        or bool(operands and work_dir == RUN_TIME_FOLDER)
        or any(os.path.exists(os.path.join(work_dir, operand)) for operand in operands)
    )


def _is_risky_rebase(options: set[str], operands: Sequence[str], git_command: GitCommand, call: CommandCall) -> bool:
    if options & _GIT_REBASE_RESUME_OPTIONS:
        return "--skip" in options
    elif options & _GIT_ASKED_OPTIONS["rebase"]:
        return True
    else:
        return _rewrites_pushed_commits(operands, git_command, call)


def _is_risky_pull(
    options: set[str],
    operands: Sequence[str],
    arguments: Sequence[str],
    git_command: GitCommand,
    call: CommandCall,
) -> bool:
    rebase = _read_pull_rebase(arguments, git_command, call)

    if options & _GIT_ASKED_OPTIONS["pull"] or _overwrites_local_refs(operands) or rebase == _GIT_INTERACTIVE:
        return True
    elif rebase in _GIT_TRUE_VALUES:
        return _rewrites_pushed_commits([_GIT_UPSTREAM], git_command, call)
    else:
        return False


def _read_pull_rebase(arguments: Sequence[str], git_command: GitCommand, call: CommandCall) -> str:
    """How a pull integrates: from its last rebase option, else `branch.<name>.rebase`, else `pull.rebase`, else
    merge."""
    given = [
        argument
        for argument in arguments
        if argument.split(_VALUE_SEPARATOR, 1)[0] in _GIT_PULL_REBASE_OPTIONS or argument == _GIT_PULL_NO_REBASE
    ]

    if given:
        return _read_rebase_option(given[-1])
    else:
        return _read_configured_pull_rebase(git_command, call)


def _read_configured_pull_rebase(git_command: GitCommand, call: CommandCall) -> str:
    """Read only when the pull gives no rebase option, so a Git that does not answer in time stops only a pull Git's
    settings decide."""
    branch = _run_git_command(git_command, call, ["symbolic-ref", "--short", "-q", _GIT_HEAD])
    branch_setting = _read_git_setting(git_command, call, f"branch.{branch}.rebase") if branch else None

    if branch_setting:
        return branch_setting.lower()
    else:
        return (_read_git_setting(git_command, call, "pull.rebase") or _GIT_FALSE).lower()


def _read_rebase_option(option: str) -> str:
    if option == _GIT_PULL_NO_REBASE:
        return _GIT_FALSE
    elif _VALUE_SEPARATOR in option:
        return option.split(_VALUE_SEPARATOR, 1)[1]
    else:
        return _GIT_TRUE


def _read_git_setting(git_command: GitCommand, call: CommandCall, key: str) -> str | None:
    """A setting from the command's own `-c`, which outranks the settings files, else from Git."""
    given = _read_given_settings(git_command).get(key.lower())

    return given if given is not None else _run_git_command(git_command, call, [_GIT_CONFIG_SUBCOMMAND, "--get", key])


def _read_given_settings(git_command: GitCommand) -> dict[str, str]:
    """The settings a command gives with `-c key=value` and with the attached `-ckey=value`."""
    attached = [
        option[len(_GIT_CONFIG_OPTION) :].partition(_VALUE_SEPARATOR)
        for option in git_command.global_options
        if option.startswith(_GIT_CONFIG_OPTION) and len(option) > len(_GIT_CONFIG_OPTION)
    ]

    return {**git_command.config_values, **{key.lower(): value for key, _, value in attached}}


def _overwrites_local_refs(operands: Sequence[str]) -> bool:
    return any(operand.startswith(_GIT_REFSPEC_FORCE) or _GIT_REFSPEC_SEPARATOR in operand for operand in operands[1:])


def _rewrites_pushed_commits(operands: Sequence[str], git_command: GitCommand, call: CommandCall) -> bool:
    """Whether the commits a rebase rewrites include one a remote-tracking branch reaches; not knowing counts as yes."""
    base = operands[0] if operands else _GIT_UPSTREAM
    end = operands[1] if len(operands) > 1 else _GIT_HEAD
    commits = f"{base}..{end}"
    every_count = _run_git_command(git_command, call, ["rev-list", "--count", commits])
    local_count = _run_git_command(git_command, call, ["rev-list", "--count", commits, "--not", "--remotes"])

    return every_count is None or local_count is None or every_count != local_count


def _has_risky_git_settings(git_command: GitCommand, call: CommandCall) -> bool:
    """`-c` settings that run a program, move pushes, or pull in other settings, and any `--config-env` or Git
    setting given through the environment, whose keys the command line does not show."""
    keys = _read_given_settings(git_command)
    uses_config_env = any(option.startswith(_GIT_CONFIG_ENV_OPTION) for option in git_command.global_options)
    sets_environment = any(
        name.startswith(_GIT_CONFIG_VARIABLE_PREFIX) or name in _GIT_ALWAYS_ASKED_VARIABLES
        for name, _ in call.assignments
    )

    return any(_GIT_RISKY_CONFIG_KEY.match(key) for key in keys) or uses_config_env or sets_environment


def _run_git_command(git_command: GitCommand, call: CommandCall, arguments: list[str]) -> str | None:
    """Git run where the command points (its `-C`, `--git-dir`, `--work-tree`, and `GIT_DIR`/`GIT_WORK_TREE`)."""
    options = git_command.global_options
    location = [
        word
        for index, option in enumerate(options)
        if option.split(_VALUE_SEPARATOR, 1)[0] in _GIT_LOCATION_OPTIONS
        for word in (options[index : index + 1] if _VALUE_SEPARATOR in option else options[index : index + 2])
    ]
    environment = {name: value for name, value in call.assignments if name in _GIT_LOCATION_VARIABLES}

    return _run_git(git_command.work_dir, [*location, *arguments], environment)


def _run_git(folder: str | None, arguments: list[str], environment: dict[str, str]) -> str | None:
    """Git's answer with configured programs and hooks turned off, or None when Git answers no, as outside a
    repository or for a setting not set; raises _GitUnansweredError when Git cannot start or answer in time."""
    answer = _ask_git(folder, tuple(arguments), tuple(sorted(environment.items()))) if folder is not None else None

    if isinstance(answer, _GitSilence):
        raise _GitUnansweredError(answer.message)
    else:
        return answer


@functools.cache
def _ask_git(
    folder: str,
    arguments: tuple[str, ...],
    environment: tuple[tuple[str, str], ...],
) -> str | _GitSilence | None:
    """Git's answer, or its silence, kept for the rest of the judgment: a script writing 674 files asked Git
    the same question once for each, 7 of a 13-second judgment (2026-12-29), and a failed check runs again for the
    log line, so a question Git did not answer would wait its five seconds again for each check that asks it."""
    try:
        result = subprocess.run(
            ["git", "-C", folder, *_GIT_SAFE_OPTIONS, *arguments],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
            env={**os.environ, **dict(environment)},
        )
    except (OSError, subprocess.TimeoutExpired):
        return _GitSilence(_GIT_UNANSWERED_MESSAGE.format(seconds=_GIT_TIMEOUT_SECONDS, folder=folder))
    else:
        return result.stdout.strip() if result.returncode == 0 else None


def _find_gh_write(command: str, calls: Sequence[CommandCall]) -> list[Finding]:
    """A `gh skill` write to the user scope is refused; other gh calls ask as `_is_asked_gh` judges them, and so does a
    program that may start gh where no gh check reads it (follow-up of 2026-12-22)."""
    reruns = {id(item.call): item for item in judge_rerun_calls(command, calls, os.environ)}
    line = read_gh_line(calls)
    findings = []

    for call in calls:
        rerun = reruns.get(id(call))
        is_gh = read_program(call).casefold() in GH_EXECUTABLES
        words = _list_words(call.argv[1:], _GH_GLOBAL_VALUE_OPTIONS) if is_gh else []

        if (
            words[:1] == [_GH_SKILL]
            and words[1:2]
            and words[1] in _GH_SKILL_WRITES
            and _has_pair(call.argv, _GH_USER_SCOPE)
        ):
            findings.append(Finding(Decision.DENY, _GH_SKILL_REASON.format(command=show_call_words(call))))
        elif is_gh and _is_asked_gh(call, calls, words, rerun, line):
            findings.append(Finding(Decision.ASK, _describe_gh_ask(call, rerun)))
        elif hands_gh_over(call, calls):
            findings.append(Finding(Decision.ASK, _GH_HANDED_REASON.format(command=show_call_words(call))))
    return findings


def _is_asked_gh(
    call: CommandCall,
    calls: Sequence[CommandCall],
    words: list[str],
    rerun: RerunCallJudgment | None,
    line: GhLine,
) -> bool:
    """Help on this computer passes, as do listed commands, a re-run the workflow judge allows, since the user decided
    a re-run that cannot deploy needs no question (2026-12-01), listening to the user's own pull request where the line
    lets gh's settings be read first, and the pull-request writes both guards pass in the user's own repository
    (`is_own_pull_request_write`, decision 2026-12-22); a pull-request write that names another owner's repository
    asks (decision 2026-12-06: `남의 저장소는 그대로 묻음`), and so does one ssh runs on another machine, whose account
    and repository are unknown (plan-guard-misreads-3, 2026-12-21)."""
    trusts_line = may_trust_gh_help(call, calls)
    moves_target = line.moves_repository or is_remote(call)
    is_local_help = not is_remote(call) and is_gh_help_call(call, trusts_line)
    is_passed = (
        (trusts_line and listens_to_own_repository(call, os.environ))
        or is_own_pull_request_write(call, os.environ, moves_target, line.changes_gh(), line.trusts_literal_text)
        or (
            not call.unknown_arguments
            and _is_passed_gh(words, call.argv[1:])
            and all(map(_names_passed_gh_command, read_gh_commands(call)))
        )
        or (rerun is not None and rerun.judgment.allowed)
    )

    return not is_local_help and (writes_other_repository(call, os.environ, moves_target) or not is_passed)


def _names_passed_gh_command(command: tuple[str, ...]) -> bool:
    """Whether one way gh may read the command words names a command the shared table lets this guard run, so an
    option whose value gh may take or leave, as in `-c view delete`, or a command that hands its words on, such as
    `copilot` or an extension, does not pass as a read (review of the code, 2026-12-22, after `gh copilot view` and
    `gh codespace -c view delete` passed; one table for both guards, follow-up of 2026-12-27). The API and the version
    are judged by `_is_passed_gh`."""
    return not command or command[0] in (_GH_API, _GH_VERSION_COMMAND) or is_passed_gh_command(command, GhGuard.BYPASS)


def _describe_gh_ask(call: CommandCall, rerun: RerunCallJudgment | None) -> str:
    reason = _GH_REASON.format(command=show_call_words(call))

    if rerun is None:
        return reason
    else:
        return f"{reason}\n{describe_refusal(rerun.judgment)}"


def _list_words(arguments: Sequence[str], value_options: frozenset[str]) -> list[str]:
    """The words that are not options, skipping the value each of `value_options` takes."""
    words = []
    skip_next = False

    for argument in arguments:
        if skip_next:
            skip_next = False
        elif argument in value_options:
            skip_next = True
        elif not argument.startswith(_OPTION_PREFIX):
            words.append(argument)
    return words


def _is_passed_gh(words: Sequence[str], arguments: Sequence[str]) -> bool:
    if words[:1] == [GH_HELP_COMMAND] or _ends_options_before_command(words, arguments):
        return False
    elif words == [_GH_VERSION_COMMAND] or (not words and list(arguments) == [_GH_VERSION_OPTION]):
        return True
    elif words[:1] == [_GH_API]:
        return _is_reading_gh_api(words, arguments)
    else:
        return bool(words) and words[0] not in GH_COMMAND_ALIASES and words[0] != _GH_VERSION_COMMAND


def _ends_options_before_command(words: Sequence[str], arguments: Sequence[str]) -> bool:
    """`--` before the command word makes gh read no command, so the line's words are not read (review of the code,
    2026-12-27)."""
    options = arguments[: arguments.index(words[0])] if words else arguments

    return _OPTION_END in options


def _is_reading_gh_api(words: Sequence[str], arguments: Sequence[str]) -> bool:
    """`gh api` is GET unless `-X` names another method or a field or `--input` makes it POST; a GraphQL call reads
    unless its query is a mutation or comes from a file or stdin."""
    methods = [
        _read_option_value(arguments, index)
        for index, argument in enumerate(arguments)
        if argument.startswith(_GH_METHOD_OPTIONS)
    ]
    fields = [
        _read_option_value(arguments, index) or ""
        for index, argument in enumerate(arguments)
        if argument.startswith(_GH_FIELD_OPTIONS)
    ]
    has_input = any(argument.startswith(_GH_INPUT_OPTION) for argument in arguments)

    if _GH_GRAPHQL in words:
        return not has_input and not any(_GH_MUTATION in field or _GH_FILE_VALUE_PREFIX in field for field in fields)
    elif methods:
        return all(method is not None and method.upper() in _GH_READ_METHODS for method in methods)
    else:
        return not fields and not has_input


def _read_option_value(arguments: Sequence[str], index: int) -> str | None:
    argument = arguments[index]
    short = next((option for option in (*_GH_METHOD_OPTIONS, *_GH_FIELD_OPTIONS) if argument == option), None)

    if _VALUE_SEPARATOR in argument and argument.startswith(_LONG_OPTION_PREFIX):
        return argument.split(_VALUE_SEPARATOR, 1)[1]
    elif short is None and not argument.startswith(_LONG_OPTION_PREFIX):
        return argument[2:]
    else:
        return arguments[index + 1] if index + 1 < len(arguments) else None


def _find_agent_launch(calls: Sequence[CommandCall]) -> list[Finding]:
    return [
        Finding(Decision.ASK, _AGENT_REASON.format(command=show_call_words(call)))
        for call in calls
        if _is_risky_agent_launch(call) or bool(set(list_assigned_names(call)) & _AGENT_RISKY_VARIABLES)
    ]


def _is_risky_agent_launch(call: CommandCall) -> bool:
    """An agent started with other settings or without checks. The options only agents take count with any program
    that does more than read, as when a package runner or Node starts one; the others count only for an agent's own
    program, package, or installed copy (review of plan v3, 2026-11-29)."""
    arguments = call.argv[1:]
    names = [argument.split(_VALUE_SEPARATOR, 1)[0] for argument in arguments]
    is_agent = (
        read_program(call) in _AGENT_PROGRAMS
        or (bool(call.argv) and any(mark in call.argv[0] for mark in _AGENT_INSTALL_MARKS))
        or any(map(_names_agent_package, arguments))
    )

    return (
        (not is_reading_call(call) and any(name in _AGENT_UNIQUE_OPTIONS for name in names))
        or (is_agent and any(name in _AGENT_RISKY_OPTIONS for name in names))
        or (
            is_agent
            and any(argument in _AGENT_RISKY_WORDS or _AGENT_RISKY_VALUE.match(argument) for argument in arguments)
        )
    )


def _names_agent_package(word: str) -> bool:
    return any(
        word == package or word.startswith(package + _PACKAGE_VERSION_MARK) or f"/{package}/" in word
        for package in _AGENT_PACKAGES
    )


def _find_process_stop(calls: Sequence[CommandCall]) -> list[Finding]:
    stopped = [
        Finding(Decision.ASK, _PROCESS_REASON.format(command=show_call_words(call)))
        for call in calls
        if _stops_many_processes(call)
    ]
    services = [
        Finding(Decision.ASK, _SERVICE_REASON.format(command=show_call_words(call)))
        for call in calls
        if _stops_services(call)
    ]

    return stopped + services


def _stops_many_processes(call: CommandCall) -> bool:
    """`pkill` and `killall` match by name; `kill` given 0 or a negative number stops a process group or, with -1,
    every process this user may signal."""
    program = read_program(call)
    arguments = call.argv[1:]
    targets = [argument for argument in arguments[_count_signal_words(arguments) :] if argument != _OPTION_END]

    return program in _PATTERN_KILL_PROGRAMS or (
        program == _KILL_PROGRAM and any(map(_KILL_GROUP_TARGET.match, targets))
    )


def _count_signal_words(arguments: list[str]) -> int:
    """How many words name the signal at the start of `kill`'s arguments: `-s NAME`, `-n NUMBER`, `-9`, `-KILL`."""
    first = arguments[0] if arguments else ""

    if first in _KILL_VALUE_OPTIONS:
        return 2
    elif _KILL_SIGNAL.match(first):
        return 1
    else:
        return 0


def _find_unreadable_program(calls: Sequence[CommandCall]) -> list[Finding]:
    """Programs whose work this guard cannot read (review of plan v3, 2026-11-29); containment only, since a program
    that runs other code stays open until the operating system confines the session."""
    return [
        Finding(Decision.ASK, reason.format(command=show_call_words(call)))
        for call in calls
        for reason in _list_program_reasons(call)
    ]


def _list_program_reasons(call: CommandCall) -> list[str]:
    """A runner that starts another command apart or later, a script the guard cannot read first, and,
    on this computer only, since another machine runs its own programs, a Windows program started from Linux and a
    program name in capital letters whose lowercase namesake is on the search path, which a folder that ignores case
    runs (review of the code, 2026-11-30)."""
    program = read_program(call)
    first = call.argv[1] if len(call.argv) > 1 else ""
    is_local = not is_remote(call)
    reasons = [
        (_RUNNER_REASON, program in _RUNNER_READ_ACTIONS and first not in _RUNNER_READ_ACTIONS[program]),
        (_WINDOWS_PROGRAM_REASON, is_local and program.casefold().endswith(_WINDOWS_PROGRAM_SUFFIXES)),
        (_PROGRAM_CASE_REASON, is_local and program != program.lower() and shutil.which(program.lower()) is not None),
        (_MISSING_SCRIPT_REASON, _runs_missing_script(call)),
    ]

    return [reason for reason, applies in reasons if applies]


def _runs_missing_script(call: CommandCall) -> bool:
    """A program run by its path, or a script a shell, Python, or Node runs, that cannot be read when the command is
    checked: not there yet, as when the same command writes it, in a folder only the run decides, or on another
    machine, so the commands in it cannot be read first; a Python script the same command writes passed unread
    (frozen replay, 2026-11-30)."""
    script = _find_script_word(call)
    names_path = bool(call.argv) and _PATH_SEPARATOR in call.argv[0] and not is_hidden(call.argv[0])
    is_missing = names_path and (is_remote(call) or not os.path.exists(join_cwd(call, call.argv[0])))

    return is_missing or (bool(script) and not _can_read_script(call, script))


def _can_read_script(call: CommandCall, script: str) -> bool:
    """Whether a script is a file here, for a call on this computer, whose files another machine does not share
    (review of the code, 2026-11-30)."""
    return not is_remote(call) and os.path.isfile(join_cwd(call, script))


def _find_script_word(call: CommandCall) -> str:
    """The word naming the script file a shell, Python, or Node runs, read in order the way each reads its options:
    the first word after them, or the one after a word that ends them; "" when inline code, a module, its input,
    help, version, or a syntax check comes first. Every later word is the script's own, so a `-c` or an existing
    file after a missing script changes nothing (review of the code, 2026-11-30)."""
    grammar = _SCRIPT_GRAMMARS.get(read_interpreter(call))

    return _read_script_word(call.argv[1:], grammar) if grammar is not None else ""


def _read_script_word(arguments: Sequence[str], grammar: _ScriptGrammar) -> str:
    start = _find_script_start(arguments, grammar)

    if start is None or start >= len(arguments):
        return ""
    elif arguments[start] in grammar.ends:
        return arguments[start + 1] if start + 1 < len(arguments) else ""
    else:
        return arguments[start]


def _find_script_start(arguments: Sequence[str], grammar: _ScriptGrammar) -> int | None:
    """Where the words after a program's options start, or None when one of them means it runs no script file."""
    index = 0

    while (
        index < len(arguments)
        and arguments[index].startswith(grammar.prefixes)
        and arguments[index] not in grammar.ends
    ):
        width = _read_option_width(arguments[index], grammar)

        if width is None:
            return None
        else:
            index += width
    return index


def _read_option_width(word: str, grammar: _ScriptGrammar) -> int | None:
    """How many words an option takes, or None when the program then runs no script file; a long option gives its
    value after `=` or as the next word."""
    name = word.partition(_VALUE_SEPARATOR)[0]

    if name in grammar.stops:
        return None
    elif word.startswith(_LONG_OPTION_PREFIX):
        return _OPTION_VALUE_WORDS if name in grammar.values and _VALUE_SEPARATOR not in word else _SINGLE_OPTION_WORDS
    else:
        return _read_short_group_width(word, grammar)


def _read_short_group_width(word: str, grammar: _ScriptGrammar) -> int | None:
    """Letters grouped after one mark, as `-Bc` or `-eo pipefail`: the first that stops the script or takes a value
    decides, and a value is the rest of the group or else the next word."""
    options = [word[0] + letter for letter in word[1:]]
    decisive = grammar.stops | grammar.values
    first = next((index for index, option in enumerate(options) if option in decisive), None)

    if first is None:
        return _SINGLE_OPTION_WORDS
    elif options[first] in grammar.stops:
        return None
    elif options[first + 1 :]:
        return _SINGLE_OPTION_WORDS
    else:
        return _OPTION_VALUE_WORDS


def _gives_code_inline(call: CommandCall) -> bool:
    """Whether a shell or interpreter gets its code as an argument (`-c`, `-e`, `-m`, or a short option group
    holding `c`) rather than as a file."""
    return any(
        argument in _CODE_OPTIONS
        or (
            argument.startswith(_OPTION_PREFIX) and not argument.startswith(_LONG_OPTION_PREFIX) and "c" in argument[1:]
        )
        for argument in call.argv[1:]
    )


def _find_tool_risk(tool_name: str, tool_input: dict[str, Any]) -> list[Finding]:
    """App tools whose own approval card bypass mode skips (the tools' descriptions, read 2026-11-26), and tools
    this guard does not know; a session tool names this session only by "self", since the app's session ids differ
    from the hook's."""
    is_other_session = tool_input.get(_SESSION_ID_INPUT_KEY, _SELF_SESSION) != _SELF_SESSION
    is_switched_on = tool_input.get(_SWITCH_KEY) is not False

    if tool_name in _ASKED_APP_TOOLS or (tool_name in _OTHER_SESSION_APP_TOOLS and is_other_session):
        return [Finding(Decision.ASK, _APP_REASON.format(tool=tool_name))]
    elif tool_name in _SWITCHED_ON_APP_TOOLS:
        return [Finding(Decision.ASK, _APP_REASON.format(tool=tool_name))] if is_switched_on else []
    elif tool_name in _OTHER_SESSION_APP_TOOLS:
        return []
    elif tool_name == _ARTIFACT_TOOL:
        return (
            [Finding(Decision.ASK, _OUTWARD_REASON.format(tool=tool_name))]
            if _changes_shared_artifact(tool_input)
            else []
        )
    elif tool_name.startswith(_BROWSER_PREFIXES):
        return (
            [Finding(Decision.ASK, _OUTWARD_REASON.format(tool=tool_name))]
            if _is_asked_browser_action(tool_name, tool_input)
            else []
        )
    elif tool_name in _OUTWARD_TOOLS or (
        tool_name == _AGENT_TOOL and tool_input.get(_ISOLATION_KEY) == _REMOTE_ISOLATION
    ):
        return [Finding(Decision.ASK, _OUTWARD_REASON.format(tool=tool_name))]
    elif tool_name == _EXIT_WORKTREE_TOOL:
        return (
            [Finding(Decision.ASK, _APP_REASON.format(tool=tool_name))] if tool_input.get(_DISCARD_KEY) is True else []
        )
    elif tool_name in _PASSED_TOOLS or tool_name.startswith(_PASSED_TOOL_PREFIXES) or _is_design_tool(tool_name):
        return []
    elif tool_name.startswith(_OUTSIDE_TOOL_PREFIX + _TOOL_NAME_SEPARATOR):
        return (
            []
            if _is_reading_outside_tool(tool_name)
            else [Finding(Decision.ASK, _OUTWARD_REASON.format(tool=tool_name))]
        )
    else:
        return [Finding(Decision.ASK, _UNKNOWN_TOOL_REASON.format(tool=tool_name))]


def _changes_shared_artifact(tool_input: dict[str, Any]) -> bool:
    action = tool_input.get(_ACTION_KEY, _PUBLISH_ACTION)

    return action == _DELETE_ACTION or (action == _PUBLISH_ACTION and bool(tool_input.get(_URL_KEY)))


def _is_asked_browser_action(tool_name: str, tool_input: dict[str, Any]) -> bool:
    action = tool_name.rsplit(_TOOL_NAME_SEPARATOR, 1)[-1]
    batch = tool_input.get(_BATCH_ACTIONS_KEY) if tool_name.endswith(_BROWSER_BATCH_SUFFIX) else None
    inner = (
        [str(item.get(_BATCH_NAME_KEY, "")) for item in batch if isinstance(item, dict)]
        if isinstance(batch, list)
        else []
    )

    return action in _ASKED_BROWSER_ACTIONS or any(name in _ASKED_BROWSER_ACTIONS for name in inner)


def _is_reading_outside_tool(tool_name: str) -> bool:
    """A tool whose action starts with a read verb and names no change after it, so `find_and_replace` is asked
    about (review of plan v3, 2026-11-29)."""
    parts = tool_name.split(_TOOL_NAME_SEPARATOR)
    words = parts[-1].casefold().split(_ACTION_WORD_SEPARATOR)

    return len(parts) == _TOOL_NAME_PARTS and words[0] in _READ_VERBS and not _CHANGING_WORDS.intersection(words[1:])


def _make_record(
    hook_input: dict[str, Any],
    output: dict[str, Any] | None,
    named_checks: Sequence[tuple[str, Check]],
    calls: Sequence[CommandCall],
    targets: _Targets,
) -> dict[str, Any] | None:
    """The log line for the decision: the checks that found something and those that failed, the programs called, and
    the kind of place each target is, never the command text or paths, so the log holds no secrets. None when the line
    cannot be made."""
    try:
        decision = output[OUTPUT_KEY][DECISION_KEY] if output else _PASS_DECISION
        results = {name: _read_check_result(check) for name, check in named_checks}
        place_roots = _PlaceRoots(
            installed=_list_protected_roots(),
            asked=[*_list_asked_roots(), *(_list_program_roots() if targets.written or targets.possible else ())],
            scratch=_list_exempt_roots(str(hook_input.get(_SESSION_KEY, ""))),
            home=[_resolve(_HOME_PREFIX)],
        )
        record = {
            **_read_call_context(hook_input),
            _RECORD_DECISION_KEY: decision,
            "checks": [name for name, result in results.items() if result],
            "errors": [name for name, result in results.items() if result is None],
            "programs": [_describe_program(call) for call in calls if call.argv],
            "written": [_classify_target(path, place_roots) for path in targets.written],
            "possible": [_classify_target(path, place_roots) for path in targets.possible],
            "hidden": sum(1 for call in calls if any(map(is_hidden, [*call.argv, *call.write_targets]))),
            "inner": _calls_inner_tools(hook_input),
        }
    except Exception as error:
        print(f"{_HOOK_NAME}: could not record the decision: {error}", file=sys.stderr)
        return None
    else:
        return record


def _read_call_context(hook_input: dict[str, Any]) -> dict[str, Any]:
    return {
        "mode": hook_input.get(_MODE_KEY, _MISSING_MODE),
        "event": hook_input.get(_EVENT_KEY),
        "session": hook_input.get(_SESSION_KEY),
        "agent": hook_input.get(_AGENT_ID_KEY),
        "tool_use": hook_input.get(_TOOL_USE_KEY),
        "tool": hook_input.get(TOOL_NAME_KEY),
        "client": os.environ.get(_ENTRYPOINT_VARIABLE),
    }


def _calls_inner_tools(hook_input: dict[str, Any]) -> bool | None:
    """Whether a code tool's script calls the tools the guard checks one by one, so the log can show that each such
    script was followed by its inner calls: the code tool itself passes, and an update that stopped hooking the calls
    inside would otherwise pass everything without a sign (review of plan v3, 2026-11-29)."""
    tool_input = hook_input.get(TOOL_INPUT_KEY)

    if hook_input.get(TOOL_NAME_KEY) == _CODE_TOOL and isinstance(tool_input, dict):
        return bool(_INNER_CALL_PATTERN.search(str(tool_input.get(_CODE_KEY, ""))))
    else:
        return None


def _read_check_result(check: Check) -> list[Finding] | None:
    """A check's findings, or None when it failed; `find` is cached, so only a failed check runs again."""
    try:
        return check.find()
    except Exception:
        return None


def _classify_target(path: str, roots: _PlaceRoots) -> str:
    """The kind of place a target is, so the log can show where the asks fall without naming any path."""
    if _is_under_any(path, roots.installed):
        return "installed"
    elif _contains_any(path, roots.installed):
        return "above-installed"
    elif _is_under_any(path, roots.asked):
        return "asked"
    elif _is_inside_any(path, roots.scratch):
        return "scratch"
    elif _is_under_any(path, roots.home):
        return "home"
    else:
        return "other"


def _describe_program(call: CommandCall) -> str:
    """A program's name, with the subcommand a program that has them takes first, or the file name of a script an
    interpreter runs when that file exists, so neither code given inline nor a prompt reaches the log (review of plan
    v3, 2026-11-29)."""
    program = read_program(call)
    git_command = parse_git_command(call.argv, call.cwd)
    subcommand = git_command.subcommand if git_command else (call.argv[1] if len(call.argv) > 1 else "")
    script = _find_script_word(call)
    is_script = bool(script) and _can_read_script(call, script)

    if read_interpreter(call) in _INTERPRETERS and is_script:
        return f"{program} {os.path.basename(script)}"
    elif program in _SUBCOMMAND_PROGRAMS and _SUBCOMMAND_PATTERN.fullmatch(subcommand):
        return f"{program} {subcommand}"
    else:
        return program


def _append_log(record: dict[str, Any]) -> None:
    try:
        path = _read_config_directory() / _LOG_DIRECTORY / _LOG_FILE
        line = json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **record})

        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding=_ENCODING) as log:
            log.write(line + _LINE_BREAK)
    except Exception as error:
        print(f"{_HOOK_NAME}: could not write the log: {error}", file=sys.stderr)


def _find_secret_use(
    tool_name: str,
    tool_input: dict[str, Any],
    calls: Sequence[CommandCall],
    command: str,
    cwd: str | None,
) -> list[Finding]:
    """Reading, writing, or moving a file the commit check counts as a credential, printing stored secrets, and
    naming a secret-looking variable; a command that sees only a file's name, such as `ls`, passes, and so does
    Glob, which lists names (plan v3)."""
    tool_paths = [
        *(str(tool_input[key]) for key in _SECRET_TOOL_KEYS.get(tool_name, ()) if isinstance(tool_input.get(key), str)),
        *(
            join_folder(cwd, path)
            for patch_file in _list_tool_patch_files(tool_name, tool_input)
            for path in patch_file.list_paths()
        ),
    ]
    texts = [
        *(f"{tool_name} {path}" for path in tool_paths if is_secret_file(path, cwd, True)),
        *(
            f"< {path}"
            for call in calls
            for path in call.input_files
            if is_secret_file(path, call.cwd, not is_remote(call))
        ),
        *(show_call_words(call) for call in calls if uses_secret(call)),
        *([command] if names_secret_variable(command) else []),
    ]

    return [Finding(Decision.ASK, _SECRET_REASON.format(command=text)) for text in texts]


def _find_outward_send(calls: Sequence[CommandCall], command: str) -> list[Finding]:
    """Sending data or files to another computer, publishing a package, and opening this computer to the internet;
    connecting to a machine the user's SSH settings name passes, and the command it runs there meets this guard's
    other checks (user decision, 2026-11-30). While those settings cannot be read, as when an Include names a file
    this account cannot read, every ssh, scp, sftp, and rsync call is asked, since any name, this computer's too, may
    lead elsewhere there (follow-up of 2026-12-17; review of the plan, 2026-12-28)."""
    connects = any(read_program(call) in _CONNECTING_PROGRAMS for call in calls)
    settings_hosts = _read_known_hosts() if connects else frozenset()
    known_hosts = LOCAL_HOSTS if settings_hosts is None else settings_hosts
    is_fed = bool(_PIPED_SSH_FAMILY_PATTERN.search(command)) or any(call.input_files for call in calls)

    return [
        Finding(Decision.ASK, _SEND_REASON.format(command=show_call_words(call)))
        for call in calls
        if _sends_outward(call, known_hosts, is_fed, settings_hosts is None)
    ]


def _sends_outward(call: CommandCall, known_hosts: frozenset[str], is_fed: bool, is_settings_unread: bool) -> bool:
    """A program another machine runs is read by its name without `.exe`, as Windows finds it."""
    program = read_windows_program(read_program(call)) if is_remote(call) else read_program(call)
    operands = list_operands(call)

    if program in _ALWAYS_SENDING_PROGRAMS or any(
        names_action(call, action) for action in (*_PUBLISHING_ACTIONS, *_TUNNEL_ACTIONS)
    ):
        return True
    elif program == _CURL_PROGRAM:
        return _sends_with_curl(call.argv[1:])
    elif program == _WGET_PROGRAM:
        return any(argument.startswith(_WGET_SENDING_OPTIONS) for argument in call.argv[1:])
    elif program in _HTTPIE_PROGRAMS:
        return _sends_with_httpie(operands)
    elif program == _RCLONE_PROGRAM:
        return bool(operands) and operands[0] not in _RCLONE_READ_ACTIONS
    elif is_settings_unread and program in _CONNECTING_PROGRAMS:
        return True
    elif program == _SSH_PROGRAM:
        return _is_risky_ssh(call, known_hosts, is_fed or bool(call.stdin_texts))
    elif program == _RSYNC_PROGRAM:
        return _is_risky_rsync(call, known_hosts)
    elif program in _SECURE_COPY_PROGRAMS:
        return _is_risky_secure_copy(call, known_hosts, is_fed or bool(call.stdin_texts))
    else:
        return _serves_beyond_this_computer(call)


def _sends_with_curl(arguments: Sequence[str]) -> bool:
    """curl carrying data or a writing method to a host other than this computer; a command with no address it can
    read counts as another host."""
    short_options = {
        name
        for argument in arguments
        if is_short_option(argument)
        for name in _expand_short_options(argument[1:], _CURL_VALUE_LETTERS)
    }
    carries_data = bool(short_options & _CURL_DATA_SHORT_OPTIONS) or any(
        argument.startswith(_CURL_DATA_OPTIONS) for argument in arguments
    )
    addresses = _list_words(arguments, _CURL_VALUE_OPTIONS)
    is_local = bool(addresses) and all(map(_is_local_address, addresses))

    return (carries_data or _read_curl_method(arguments).upper() in _WRITE_METHODS) and not is_local


def _read_curl_method(arguments: Sequence[str]) -> str:
    """The method given with -X or --request, also at the end of a group such as -sXPOST."""
    for index, argument in enumerate(arguments):
        following = arguments[index + 1] if index + 1 < len(arguments) else ""
        group = argument[1:] if is_short_option(argument) else ""

        if argument == _CURL_METHOD_OPTION:
            return following
        elif argument.startswith(_CURL_METHOD_OPTION + _VALUE_SEPARATOR):
            return argument.split(_VALUE_SEPARATOR, 1)[1]
        elif _CURL_METHOD_SHORT_OPTION in _expand_short_options(group, _CURL_VALUE_LETTERS):
            return group.split(_CURL_METHOD_LETTER, 1)[1] or following
    return ""


def _sends_with_httpie(operands: Sequence[str]) -> bool:
    """httpie and xh: a writing method, or data items after the address (name=value, name:=json, field@file)."""
    has_method = bool(operands) and operands[0].upper() in _WRITE_METHODS
    address = operands[1:2] if has_method else operands[:1]
    items = operands[2:] if has_method else operands[1:]
    is_local = bool(address) and _is_local_address(address[0])

    return (has_method or any(map(_HTTPIE_DATA_ITEM.match, items))) and not is_local


def _is_local_address(address: str) -> bool:
    """An address on this computer; httpie's ":3000" form means this computer too."""
    host = _read_address_host(address)

    return address.startswith(_LOCAL_PORT_PREFIX) or is_local_host_name(host)


def _read_address_host(address: str) -> str:
    """The host of an address with or without a scheme, without its user, port, and path."""
    rest = URL_SCHEME_PATTERN.sub("", address, count=1)
    authority = _ADDRESS_END_PATTERN.split(rest, 1)[0].rsplit(USER_SEPARATOR, 1)[-1]
    host = (
        authority[1:].split(IPV6_BRACKETS[1], 1)[0]
        if authority.startswith(IPV6_BRACKETS[0])
        else authority.split(PORT_SEPARATOR, 1)[0]
    )

    return host.casefold()


def _is_risky_ssh(call: CommandCall, known_hosts: frozenset[str], is_fed: bool) -> bool:
    """Opening this computer to the other side (-R), another settings file (-F), settings that run local commands
    or hide the remote command, and input fed to a machine the SSH settings do not name (user decision,
    2026-11-30); a call that only prints its settings sends its input nowhere. A word known only when the line runs
    that may be such an option where ssh reads one, after the machine's name too, is asked as well (follow-up of
    2026-12-17)."""
    command = split_ssh_command(call.argv[1:])
    host = read_ssh_host(command.destination) if command.destination else ""
    is_unknown = host not in known_hosts and not _prints_ssh_settings(call)
    is_fed_unknown = is_fed and is_unknown
    may_hide_options = call.may_hide_ssh_options() and not _prints_ssh_settings(call)

    return _has_risky_ssh_options(command.options, _SSH_ASKED_LETTERS) or is_fed_unknown or may_hide_options


def _prints_ssh_settings(call: CommandCall) -> bool:
    """`-G` only prints the settings ssh would use and connects nowhere (Mac record of `ssh -G "$j" </dev/null`,
    2026-12-06). It counts only as a word of its own read as an option, with every word up to it known before the
    line runs: in `"-${opt}G"` the G may be the value of `-e`, and an earlier hidden word may take `-G` as its own
    value (review of the code, 2026-12-06). A hidden word after it may still name another settings file whose `Match
    exec` runs a local command, as it could for an ssh call given no input before this pass; that risk is accepted
    for the Mac record form, whose host is known only when the line runs (checklist review, 2026-12-06)."""
    if _SSH_PRINT_SETTINGS_OPTION in call.argv and not (call.dynamic_name or call.unknown_arguments):
        settings_index = call.argv.index(_SSH_PRINT_SETTINGS_OPTION)
        options, _ = split_ssh_words(call.argv[1 : settings_index + 1], SSH_VALUE_LETTERS)
        knows_words_before = all(index > settings_index for index in call.dynamic_words)

        return knows_words_before and any(letter == _SSH_PRINT_SETTINGS_LETTER for letter, _ in options)
    else:
        return False


def _is_risky_rsync(call: CommandCall, known_hosts: frozenset[str]) -> bool:
    """rsync to a machine the SSH settings do not name, and a remote shell given settings that run local commands
    or another settings file, with options read in each way rsync may read them, so a remote shell inside a group of
    letters, a start of `--rsh`, or a destination before an option still counts (review of the plan, 2026-12-16), and
    with every operand taken for the destination when a word known only when the line runs may hold an option or a
    long option may stand for options read differently (review of the code, 2026-12-16)."""
    readings = call.list_rsync_readings()
    options = [option for reading in readings for option in reading.options]
    shell = " ".join(value for name, value in options if name in _RSYNC_SHELL_OPTIONS)
    is_read = all(reading.is_read for reading in readings) and not call.may_hide_options()
    destinations = [word for reading in readings for word in (reading.operands[-1:] if is_read else reading.operands)]
    hosts = [read_copy_host(word, RSYNC_SCHEME) for word in destinations]
    remote_programs = [value for name, value in options if name == _RSYNC_PATH_OPTION]

    return (
        call.may_hide_rsync_options()
        or _may_change_rsync_programs(call)
        or any(map(_is_risky_remote_shell, call.list_rsync_shell_splits()))
        or any(read_installed_program_name(value) != _RSYNC_PROGRAM for value in remote_programs)
        or any(setting in shell.casefold() for setting in _SSH_RISKY_SETTINGS)
        or _RSYNC_CONFIG_OPTION in shell.split()
        or any(host and host not in known_hosts for host in hosts)
    )


def _may_change_rsync_programs(call: CommandCall) -> bool:
    """Whether the programs rsync starts may be others than the call shows: a remote shell the line sets before it, a
    search path that may find another `ssh` first, or a program it runs to reach a daemon (rsync(1); follow-up of
    2026-12-17)."""
    return (
        call.may_set_rsync_shell()
        or call.may_change_search_path()
        or call.may_set_variable(_RSYNC_CONNECT_VARIABLE)
        or _RSYNC_CONNECT_VARIABLE in os.environ
    )


def _is_risky_remote_shell(words: Sequence[str] | None) -> bool:
    """An rsync remote shell, given with `-e` or `RSYNC_RSH` and split as rsync splits it, judged as a direct ssh
    call is: one either rsync cannot split, another program than an installed ssh, as scp's `-S` runs, text known
    only when the line runs, an ssh given a machine or command of its own, and an option that runs a program or opens
    the way back are asked (follow-up of 2026-12-17)."""
    if words:
        options, operands, pending = read_ssh_words(words[1:], SSH_VALUE_LETTERS)

        return (
            read_installed_program_name(words[0]) != _SSH_PROGRAM
            or bool(operands)
            or bool(pending)
            or any(map(is_hidden, words))
            or _has_risky_ssh_options(options, _SSH_ASKED_LETTERS)
        )
    else:
        return True


def _is_risky_secure_copy(call: CommandCall, known_hosts: frozenset[str], is_fed: bool) -> bool:
    """scp to a destination, and sftp to a machine, that the SSH settings do not name, and their options that pick
    another settings file or run a local program; sftp given its commands as input, whose `!` lines run here as a
    batch file's do (sftp(1); review of the plan, 2026-12-28)."""
    is_sftp = read_program(call) == _SFTP_PROGRAM
    value_letters = SFTP_VALUE_LETTERS if is_sftp else SECURE_COPY_VALUE_LETTERS
    options, operands = split_ssh_words(call.argv[1:], value_letters)
    destination = (operands[:1] if is_sftp else operands[-1:]) or [""]
    host = read_ssh_host(destination[0], SFTP_SCHEME) if is_sftp else read_copy_host(destination[0], SECURE_COPY_SCHEME)

    return (
        call.may_hide_ssh_options()
        or (is_sftp and is_fed)
        or _has_risky_ssh_options(options, _SFTP_ASKED_LETTERS if is_sftp else _SECURE_COPY_ASKED_LETTERS)
        or (bool(host) and host not in known_hosts)
    )


def _has_risky_ssh_options(options: Sequence[tuple[str, str]], asked_letters: frozenset[str]) -> bool:
    """An option that picks another settings file, machine on the way, or program, and an `-o` setting that runs a
    local command, read as ssh reads a settings line, so `"ProxyCommand" x` counts; an `-o` ssh would refuse counts
    too (readconf.c, read 2026-12-16; review of the code, 2026-12-16), and so does one whose name is known only when the
    line runs (follow-up of 2026-12-17)."""
    settings = [split_ssh_setting(value) for letter, value in options if letter == _SSH_SETTING_LETTER]
    names = {words[0] for words in settings if words}

    return (
        any(letter in asked_letters for letter, _ in options)
        or any(words is None for words in settings)
        or bool(names & _SSH_RISKY_SETTINGS)
        or any(map(is_hidden, names))
    )


def _read_known_hosts() -> frozenset[str] | None:
    """This computer, and the machine names and addresses the user's SSH settings name, patterns left out, through
    their Include lines; None when they cannot be read, as an included file only another account may read, which ssh
    refuses too ("Permission denied", exit 255, this Mac, 2026-12-28), so the caller asks rather than the check failing
    (follow-up of 2026-12-17)."""
    try:
        lines = list_ssh_setting_lines(SSH_CONFIG_FILE, SSH_CONFIG_FOLDER)
        hosts = {
            word.casefold()
            for words in lines
            if words[0] in _SSH_HOST_KEYS
            for word in words[1:]
            if not any(map(word.__contains__, _HOST_PATTERN_MARKS))
        }

        return frozenset({*LOCAL_HOSTS, *hosts})
    except OSError:
        return None


def _serves_beyond_this_computer(call: CommandCall) -> bool:
    """python -m http.server listens on every address unless bound to this computer."""
    bind = next(
        (
            value
            for option in _HTTP_SERVER_BIND_OPTIONS
            for value in [_find_option_value(call.argv[1:], option)]
            if value
        ),
        "",
    )

    return (
        read_program(call) in _PYTHON_PROGRAMS
        and _has_pair(call.argv, (MODULE_OPTION, _HTTP_SERVER_MODULE))
        and not (bind in LOCAL_HOSTS or bind.startswith(LOOPBACK_PREFIX))
    )


def _find_option_value(arguments: Sequence[str], option: str) -> str:
    """The value of an option given as its own next word or after "="; "" when it is absent."""
    for index, argument in enumerate(arguments):
        if argument == option and index + 1 < len(arguments):
            return arguments[index + 1]
        elif argument.startswith(option + _VALUE_SEPARATOR):
            return argument.split(_VALUE_SEPARATOR, 1)[1]
    return ""


def _runs_web_script(call: CommandCall) -> bool:
    """`uv run` given a web address downloads that script and runs it (`uv help run`, read 2026-11-30)."""
    words = read_runner_words(call)

    return words[:1] == [PYTHON_PROGRAM] and URL_PATTERN.match(words[1] if len(words) > 1 else "") is not None


def _count_inner_levels(call: CommandCall) -> int:
    return sum(
        part.startswith((REMOTE_ORIGIN_PREFIX, RUNNER_ORIGIN_PREFIX)) for part in call.origin.split(ORIGIN_SEPARATOR)
    )


def _find_unread_inner(calls: Sequence[CommandCall], command: str) -> list[Finding]:
    """What the guard cannot follow inside a command: a runner or ssh command nested deeper than it reads, and input
    ssh hands to a program on the other machine that runs it, when that input is known only when the line runs or
    comes from a file (review of the code, 2026-11-30)."""
    is_redirected = any(call.input_files for call in calls)
    nested = [
        _NESTED_REASON.format(command=show_call_words(call))
        for call in calls
        if _count_inner_levels(call) >= INNER_DEPTH and (read_runner_words(call) or list_remote_texts(call))
    ]
    unread = [
        _REMOTE_INPUT_REASON.format(command=show_call_words(call))
        for call in calls
        if read_program(call) == _SSH_PROGRAM
        and reads_remote_program_input(read_remote_command(call))
        and (call.hides_stdin or (is_redirected and not call.stdin_texts))
    ]

    return [Finding(Decision.ASK, reason) for reason in [*nested, *unread]]


def _find_deploy(calls: Sequence[CommandCall]) -> list[Finding]:
    return [
        Finding(Decision.ASK, _DEPLOY_REASON.format(command=show_call_words(call))) for call in calls if _deploys(call)
    ]


def _deploys(call: CommandCall) -> bool:
    program = read_program(call)
    operands = list_operands(call)

    if program in _ALWAYS_DEPLOYING_PROGRAMS or any(names_action(call, action) for action in _DEPLOY_ACTIONS):
        return True
    elif program == _VERCEL_PROGRAM:
        return not operands or operands[0] not in _VERCEL_READ_ACTIONS
    elif program == _WRANGLER_PROGRAM:
        return _WRANGLER_REMOTE_OPTION in call.argv
    elif program == _KUBECTL_PROGRAM:
        return _changes_cluster(_list_words(call.argv[1:], _KUBECTL_VALUE_OPTIONS))
    elif program in _CLOUD_PROGRAMS:
        return _changes_cloud(program, _list_words(call.argv[1:], _CLOUD_VALUE_OPTIONS))
    else:
        return _runs_deploy_target(program, operands)


def _changes_cluster(words: Sequence[str]) -> bool:
    first = words[0] if words else ""

    if first == _KUBECTL_CONFIG:
        return len(words) < 2 or words[1] not in _KUBECTL_CONFIG_READS
    else:
        return bool(first) and first not in _KUBECTL_READ_ACTIONS


def _changes_cloud(program: str, words: Sequence[str]) -> bool:
    """A cloud command other than a read: aws names its action second (aws SERVICE ACTION); for the others the first
    word that is a known read or change verb decides, so a resource named like a read verb after a change verb stays
    a change, and without one the path must end with a read verb or put one resource name after it (review of the
    code, 2026-11-30)."""
    path = list(itertools.takewhile(_CLOUD_COMMAND_WORD.match, words))
    verb = next((word for word in path if _is_cloud_read(word) or _is_cloud_change(word)), "")

    if program == _AWS_PROGRAM:
        return bool(path) and not any(map(_is_cloud_read, path[1:2] or path[:1]))
    elif verb:
        return not _is_cloud_read(verb)
    else:
        return bool(path) and not any(map(_is_cloud_read, path[-2:]))


def _is_cloud_read(word: str) -> bool:
    return word in _CLOUD_READ_WORDS or word.startswith(_CLOUD_READ_PREFIXES)


def _is_cloud_change(word: str) -> bool:
    return word in _CLOUD_CHANGE_WORDS or word.startswith(_CLOUD_CHANGE_PREFIXES)


def _runs_deploy_target(program: str, operands: Sequence[str]) -> bool:
    """A package script, or a make or just target, whose name says deploy, release, or publish."""
    if program in _SCRIPT_RUNNERS:
        return bool(_DEPLOY_TARGET_PATTERN.search(_read_script_target(program, operands)))
    elif program in _TARGET_RUNNERS:
        return any(_DEPLOY_TARGET_PATTERN.search(word) for word in operands if _VALUE_SEPARATOR not in word)
    else:
        return False


def _read_script_target(program: str, operands: Sequence[str]) -> str:
    """The package script a runner runs: the word after run, or for runners other than npm the first word, which
    they run as a script when it is not one of their own commands."""
    first = operands[0] if operands else ""

    if first in _RUN_WORDS:
        return operands[1] if len(operands) > 1 else ""
    elif program == _NPM_PROGRAM:
        return ""
    else:
        return first


def _find_external_code(calls: Sequence[CommandCall], command: str) -> list[Finding]:
    """Downloaded code handed to a shell or interpreter through a command or process substitution, installs for every
    project, and a shell or interpreter that runs another program's output, which the guard cannot read; one given
    its own script or code reads its input as data (review of the code, 2026-11-30)."""
    downloaded = [command] if _DOWNLOAD_SUBSTITUTION_PATTERN.search(command) else []
    installs = [show_call_words(call) for call in calls if _installs_globally(call) or _runs_web_script(call)]
    piped = [show_call_words(call) for call in calls if call.hides_stdin and reads_program_from_stdin(call)]

    return [
        *(Finding(Decision.ASK, _EXTERNAL_CODE_REASON.format(command=text)) for text in [*downloaded, *installs]),
        *(Finding(Decision.ASK, _PIPED_PROGRAM_REASON.format(command=text)) for text in piped),
    ]


def _has_global_option(arguments: Sequence[str]) -> bool:
    """npm and its kin install for every project with -g or a short option group holding it, --global unless set to
    false, and --location=global, as one word or two (review of the code, 2026-11-30)."""
    words = list(itertools.takewhile(_OPTION_END.__ne__, arguments))
    flags = [
        word in _GLOBAL_OPTIONS
        or (
            word.startswith(_GLOBAL_VALUE_PREFIX)
            and word.removeprefix(_GLOBAL_VALUE_PREFIX).lower() not in _FALSE_VALUES
        )
        or (is_short_option(word) and _GLOBAL_LETTER in word[1:])
        for word in words
    ]

    return any(flags) or _has_pair(words, (_LOCATION_OPTION, _GLOBAL_LOCATION))


def _installs_globally(call: CommandCall) -> bool:
    program = read_program(call)
    operands = list_operands(call)
    actions = _GLOBAL_OPTION_INSTALLS.get(program, frozenset())

    return (
        any(names_action(call, action) for action in _GLOBAL_INSTALL_ACTIONS)
        or (bool(operands) and operands[0] in actions and _has_global_option(call.argv[1:]))
        or (
            read_interpreter(call) in _PYTHON_PROGRAMS
            and _has_pair(call.argv, (MODULE_OPTION, _PIP_MODULE))
            and _INSTALL_ACTION in call.argv
        )
    )


def _find_inline_send(calls: Sequence[CommandCall]) -> list[Finding]:
    """Code given inline, or a script Git does not hold unchanged, that names secrets, reads the whole environment, or
    sends data out, and code that starts other programs, whose commands the guard cannot read; the config and deletion
    checks read the same code for their own words (review of the code, 2026-11-30)."""
    return [
        Finding(Decision.ASK, reason.format(command=show_call_words(call)))
        for call in calls
        for reason in _list_inline_reasons(call)
    ]


def _list_inline_reasons(call: CommandCall) -> list[str]:
    code = _read_given_code(call)
    language = _read_code_language(call)
    run_pattern = _INLINE_RUN_PATTERNS.get(language)
    environment_pattern = _INLINE_ENVIRONMENT_PATTERNS.get(language)
    reasons = [
        (
            _INLINE_SEND_REASON,
            _names_secret_or_sending(code) or bool(environment_pattern and environment_pattern.search(code)),
        ),
        (_INLINE_RUN_REASON, bool(run_pattern and run_pattern.search(code))),
    ]

    return [reason for reason, applies in reasons if code and applies]


def _read_code_language(call: CommandCall) -> str:
    """The interpreter that runs the call's code: the program itself, or the one a script run by its path names on
    its first line, which a call on another machine keeps out of reach (review of the code, 2026-11-30)."""
    program = read_interpreter(call)
    is_path = bool(call.argv) and _PATH_SEPARATOR in call.argv[0] and not is_hidden(call.argv[0])

    if program in CODE_INTERPRETERS:
        return program
    elif is_path and not is_remote(call):
        return _read_shebang_interpreter(join_cwd(call, call.argv[0]))
    else:
        return ""


def _names_secret_or_sending(code: str) -> bool:
    names = _UPPER_NAME_PATTERN.findall(code)

    return bool(_INLINE_SECRET_PATTERN.search(code) or _INLINE_SEND_PATTERN.search(code)) or any(
        map(is_secret_variable_name, names)
    )


def _read_given_code(call: CommandCall) -> str:
    """The code an interpreter other than a shell runs that Git does not hold unchanged: what it gets inline or on
    its input, and a script file it runs that is not committed as it is (plan v3). A script in the installed folders
    is taken as committed, as the installed review budget tool showed by being asked about (seen 2026-11-30): the guard
    trusts that only the install or an approved step changes them, since the settings refuse edits there and this
    guard asks about the other writes it can read. The app launchers it knows count the same way."""
    script = _find_interpreted_script(call)
    path = _resolve(join_cwd(call, script)) if script else ""
    is_installed = bool(path) and (_is_under_any(path, _list_protected_roots()) or is_known_app_launcher(path))
    script_codes = (
        [_read_uncommitted_text(module) for module in _list_script_modules(path, _read_code_language(call))]
        if path and not is_installed
        else []
    )

    return _LINE_BREAK.join(filter(None, [read_inline_code(call), *script_codes]))


def _list_script_modules(path: str, language: str) -> list[str]:
    """A Python script and the modules and packages beside it that it imports, directly or through one another: Python
    puts the script's folder first on its import path, so a committed script that imports a changed module beside it
    runs that module's code (review of the scheduled install's plan, 2026-12-17). Imports are read line by line rather
    than parsed, so code in a newer Python than the guard's, or a file cut at the read limit, still lists them, and a
    name that matches no file costs nothing; each module is listed by the file it leads to, and only modules inside the
    script's folder are followed further (review of the code, 2026-12-17). Other files list only themselves."""
    folder = os.path.dirname(path)
    modules = [path]
    pending = [path] if path.endswith(_PYTHON_SUFFIX) or language in _PYTHON_PROGRAMS else []

    while pending:
        current = pending.pop()

        found = [
            _resolve(candidate)
            for candidate in _list_imported_files(_read_text_start(current), folder, os.path.dirname(current))
        ]
        new = [module for module in dict.fromkeys(found) if module not in modules]

        modules += new
        pending += [module for module in new if _is_under_any(module, [folder])]
    return modules


def _list_imported_files(text: str, folder: str, module_folder: str) -> list[str]:
    candidates = []

    for match in _IMPORT_LINE_PATTERN.finditer(text):
        dots, source, names, imported = match.groups()
        base = _climb_folders(module_folder, len(dots) - 1) if dots else folder
        source_parts = source.split(".") if source else []
        name_parts = [[*source_parts, name] for name in _split_imported_names(names or "")]
        imported_parts = [name.split(".") for name in _split_imported_names(imported or "")]

        for parts in [source_parts, *name_parts, *imported_parts]:
            candidates += [
                candidate
                for end in range(1, len(parts) + 1)
                for candidate in _list_module_files(os.path.join(base, *parts[:end]))
            ]
    return [candidate for candidate in dict.fromkeys(candidates) if os.path.isfile(candidate)]


def _split_imported_names(text: str) -> list[str]:
    words = [part.strip().split()[0] for part in text.strip("()").split(",") if part.strip()]

    return [word for word in words if word != "*"]


def _climb_folders(folder: str, levels: int) -> str:
    for _ in range(levels):
        folder = os.path.dirname(folder)
    return folder


def _list_module_files(stem: str) -> list[str]:
    return [stem + _PYTHON_SUFFIX, os.path.join(stem, _PACKAGE_INIT)]


def _find_interpreted_script(call: CommandCall) -> str:
    """The script file an interpreter call runs: the word Python's or Node's options leave, the first operand that is a
    file for the other interpreters when no inline code or module is given, or the program itself when its first line
    names an interpreter; none for a call on another machine, whose files this computer does not hold (review of the
    code, 2026-11-30)."""
    program = read_interpreter(call)
    is_path = bool(call.argv) and _PATH_SEPARATOR in call.argv[0] and not is_hidden(call.argv[0])
    script = _find_script_word(call)

    if is_remote(call):
        return ""
    elif program in CODE_INTERPRETERS and program in _SCRIPT_GRAMMARS:
        return script if script and _can_read_script(call, script) else ""
    elif program in CODE_INTERPRETERS:
        files = [operand for operand in list_operands(call) if _can_read_script(call, operand)]

        return files[0] if files and not _gives_code_inline(call) else ""
    elif is_path and _names_interpreter(join_cwd(call, call.argv[0])):
        return call.argv[0]
    else:
        return ""


def _names_interpreter(path: str) -> bool:
    """Whether a file's first line runs it with an interpreter other than a shell."""
    return _read_shebang_interpreter(path) in CODE_INTERPRETERS


def _read_shebang_interpreter(path: str) -> str:
    """The interpreter a file's first line runs it with, without its version; "" for a file without one."""
    first_line = _read_text_start(path).split(_LINE_BREAK, 1)[0]
    words = [os.path.basename(word) for word in first_line[len(SHEBANG) :].split()]
    interpreter = words[1] if words[:1] == [ENV_NAME] and len(words) > 1 else (words[0] if words else "")

    return normalize_interpreter(interpreter) if first_line.startswith(SHEBANG) else ""


def _read_text_start(path: str) -> str:
    """The first 64 KB of a file as text, or "" when no file is there."""
    start = read_file_head(path) if os.path.isfile(path) else None

    return start.decode(_ENCODING, errors="replace") if start else ""


@functools.cache
def _read_uncommitted_text(path: str) -> str:
    """A script's text unless Git holds it unchanged: an untracked, ignored, or changed file, or one outside a
    repository, is read; the checks of one decision share each read, and each decision starts afresh. Git reads it
    with every filter program off, since the guard only judges, and a file whose filters Git cannot list is read
    (review of the code, 2026-12-02)."""
    folder = os.path.dirname(path)
    filters_off = _list_filter_off_options(folder)
    status = _read_file_status(folder, filters_off, os.path.basename(path)) if filters_off is not None else None

    return "" if status == "" else _read_text_start(path)


def _read_file_status(folder: str, filters_off: list[str], name: str) -> str | None:
    """Git's status line for a file, or None when Git cannot say, and the file is then read as one Git does not
    hold, as a file whose filters Git cannot list is: reading it judges it fully, where refusing would stop every
    script Git did not answer for in time (review of plan v1, 2026-12-29)."""
    try:
        return _run_git(folder, [*filters_off, "status", "--porcelain", "--ignored", "--", name], {})
    except _GitUnansweredError:
        return None


def _list_filter_off_options(folder: str) -> list[str] | None:
    try:
        return list_filter_off_options(["git", "-C", folder, *_GIT_SAFE_OPTIONS])
    except GitReadError:
        return None


def _find_disk_erase(calls: Sequence[CommandCall]) -> list[Finding]:
    return [
        Finding(Decision.ASK, _DISK_REASON.format(command=show_call_words(call)))
        for call in calls
        if _erases_disk(call)
    ]


def _erases_disk(call: CommandCall) -> bool:
    program = read_program(call)

    if program == _DD_PROGRAM:
        return any(argument.startswith(_DD_OUTPUT_PREFIX) for argument in call.argv[1:])
    elif program == _DISKUTIL_PROGRAM:
        return any(map(_is_erasing_disk_action, list_operands(call)))
    elif program.startswith(_FILE_SYSTEM_MAKERS):
        return True
    elif any(names_action(call, action) for action in _COMPOSE_DOWN_ACTIONS):
        return bool(_COMPOSE_VOLUME_OPTIONS.intersection(call.argv))
    else:
        return any(names_action(call, action) for action in _DOCKER_ERASING_ACTIONS)


def _is_erasing_disk_action(word: str) -> bool:
    action = word.casefold()

    return action.startswith(_DISKUTIL_ERASE_PREFIX) or action in _DISKUTIL_ERASING_ACTIONS


def _stops_services(call: CommandCall) -> bool:
    """systemctl stopping, disabling, or masking a service or the computer, and the commands that shut it down; the
    action is read past the values systemctl's options take, as in `systemctl -H host stop x` and `systemctl -qH host
    stop x`, and the first operand still counts too (reviews of the plan and the code, 2026-12-28)."""
    program = read_program(call)
    operands = list_operands(call)
    actions = {*operands[:1], _read_service_action(call)}

    return program in _SHUTDOWN_PROGRAMS or (
        program == _SERVICE_PROGRAM and not actions.isdisjoint(_SERVICE_STOPPING_ACTIONS)
    )


def _read_service_action(call: CommandCall) -> str:
    """The action a service manager is given: its first word that is no option, past the values systemctl's options
    take; "" when there is none."""
    operands = _read_service_words(call).operands

    return operands[0] if operands else ""


def _asks_service_for_help(call: CommandCall) -> bool:
    """systemctl given `-h` or `--help` as an option before its action, which prints its help and changes nothing;
    launchctl has no help option, since `launchctl help` is an action of its own (launchctl(1); review of the code,
    2026-12-28)."""
    return not _HELP_OPTIONS.isdisjoint(_read_service_words(call).leading_options)


def _read_service_words(call: CommandCall) -> _OptionWords:
    """A service manager's words: systemctl's as getopt_long(3) reads them with systemctl's options, and launchctl's
    words that are no option (systemctl(1), launchctl(1))."""
    if read_program(call) == _SERVICE_PROGRAM:
        return _read_getopt_words(call.argv[1:], _SYSTEMCTL_VALUE_LETTERS, _SYSTEMCTL_VALUE_OPTIONS)
    else:
        return _OptionWords((), tuple(_list_words(call.argv[1:], frozenset())))


def _read_getopt_words(arguments: Sequence[str], value_letters: str, value_options: frozenset[str]) -> _OptionWords:
    """Options and operands as getopt_long(3) reads them in GNU's order: options among the operands too, a group of
    letters up to the first that takes a value, which takes the rest of the word or the next word, a long option's value
    after `=` or as the next word, and `--` ending them; a long option takes the next word when a name that takes a
    value starts with it, since getopt_long takes the start of a name and refuses one that two names share. The options
    before the first operand stay apart, since with POSIXLY_CORRECT set the options end there."""
    leading: list[str] = []
    operands: list[str] = []
    remaining = iter(arguments)

    for word in remaining:
        if word == _OPTION_END:
            operands.extend(remaining)
        elif word.startswith(_OPTION_PREFIX) and word != _OPTION_PREFIX:
            names, takes_next = _read_getopt_option(word, value_letters, value_options)

            leading.extend([] if operands else names)
            if takes_next:
                next(remaining, None)
        else:
            operands.append(word)
    return _OptionWords(tuple(leading), tuple(operands))


def _read_getopt_option(word: str, value_letters: str, value_options: frozenset[str]) -> tuple[list[str], bool]:
    """The options one word gives, and whether the last of them takes the next word as its value."""
    if word.startswith(_LONG_OPTION_PREFIX):
        name, separator, _ = word.partition(_VALUE_SEPARATOR)
        takes_value = any(option.startswith(name) for option in value_options)

        return [name], takes_value and not separator
    else:
        letters = word[len(_OPTION_PREFIX) :]
        position = next((index for index, letter in enumerate(letters) if letter in value_letters), len(letters))

        return [_OPTION_PREFIX + letter for letter in letters[: position + 1]], position == len(letters) - 1


def _list_leading_options(arguments: Sequence[str]) -> list[str]:
    """The words before the first that is no option, or before `--`, which ends them: a program that reads its options
    only there, as the review of the code (2026-12-28) reports dbus-update-activation-environment does, takes a later
    `--help` as a variable's name and sets the variables before it, so only these count as asking it for help."""
    return list(itertools.takewhile(lambda word: word.startswith(_OPTION_PREFIX) and word != _OPTION_END, arguments))


def _find_sensitive_browsing(
    tool_name: str,
    tool_input: dict[str, Any],
    calls: Sequence[CommandCall],
    command: str,
) -> list[Finding]:
    """Browser calls that name a bank, payment, checkout, account, social, mail, or messaging site, upload a file
    through a browser program, or give a browser agent a paying or posting task; the guard cannot see the page a
    later click reaches, so a rule line asks first (user decision, 2026-11-30)."""
    addresses = _list_tool_addresses(tool_input, "") if tool_name.startswith(_BROWSER_PREFIXES) else []
    named = [tool_name] if any(map(_is_sensitive_address, addresses)) else []
    programs = [
        show_call_words(call)
        for call in calls
        if (read_program(call) in _BROWSER_PROGRAMS and _is_sensitive_browser_call(call, call.input_files))
        or (
            read_program(call) in _URL_OPENERS
            and any(map(_is_sensitive_address, URL_PATTERN.findall(" ".join(call.argv[1:]))))
        )
    ]

    return [Finding(Decision.ASK, _BROWSER_SITE_REASON.format(command=text)) for text in [*named, *programs]]


def _list_tool_addresses(value: Any, key: str) -> list[str]:
    """The addresses in a browser tool's input: each web address in its text, and a url field's value, which may
    come without a scheme."""
    if isinstance(value, dict):
        return [address for name, item in value.items() for address in _list_tool_addresses(item, str(name))]
    elif isinstance(value, list):
        return [address for item in value for address in _list_tool_addresses(item, key)]
    elif isinstance(value, str):
        return [*URL_PATTERN.findall(value), *([value] if key == _URL_KEY else [])]
    else:
        return []


def _is_sensitive_browser_call(call: CommandCall, input_files: Sequence[str]) -> bool:
    """Aside and ego-browser: the addresses and host names in their words, their input, and the script files they
    import or read, file uploads in that code, and Aside's own agent given a paying or posting task or every
    folder."""
    text = _LINE_BREAK.join([*call.argv[1:], *call.stdin_texts])
    files = [*_BROWSER_IMPORT_PATTERN.findall(text), *input_files]
    code = _LINE_BREAK.join([text, *(_read_text_start(_resolve(join_cwd(call, path))) for path in files)])
    addresses = [*URL_PATTERN.findall(code), *_BARE_HOST_PATTERN.findall(code)]

    return (
        any(map(_is_sensitive_address, addresses))
        or bool(_BROWSER_UPLOAD_PATTERN.search(code))
        or _gives_risky_agent_task(call, text)
    )


def _gives_risky_agent_task(call: CommandCall, text: str) -> bool:
    words = _list_words(call.argv[1:], _ASIDE_VALUE_OPTIONS)
    is_agent_task = read_program(call) == _ASIDE_PROGRAM and bool(words) and words[0] not in _ASIDE_TOOL_COMMANDS
    is_full_access = _find_option_value(call.argv[1:], _ASIDE_PERMISSION_OPTION) == _ASIDE_FULL_ACCESS

    return is_agent_task and (bool(_PAYING_OR_POSTING_PATTERN.search(text)) or is_full_access)


def _is_sensitive_address(address: str) -> bool:
    """A bank, card, securities, exchange, payment, tax, account, social, mail, or messaging site, or a checkout or
    payment page on any site."""
    host = _read_address_host(address)
    parts = _ADDRESS_PART_PATTERN.split(URL_SCHEME_PATTERN.sub("", address, count=1))[1:]
    is_sensitive_host = any(host == site or host.endswith(_DOMAIN_SEPARATOR + site) for site in _SENSITIVE_HOSTS)

    return is_sensitive_host or any(part.casefold() in _SENSITIVE_PATH_SEGMENTS for part in parts)


def _find_windows_risk(calls: Sequence[CommandCall]) -> list[Finding]:
    """Commands for a Windows shell, sent over SSH to a Windows machine or given to PowerShell or cmd here, which the
    POSIX reading cannot follow since it drops their backslashes: their command words are read from the raw text,
    so the commands sent to a known machine meet the same checks (user decision, 2026-11-30)."""
    reasons = [
        _WINDOWS_REASON.format(command=show_call_words(call))
        for call in calls
        if _is_risky_windows_text(_read_windows_text(call))
    ]

    return [Finding(Decision.ASK, reason) for reason in dict.fromkeys(reasons)]


def _read_windows_text(call: CommandCall) -> str:
    if read_program(call) == _SSH_PROGRAM:
        return read_remote_command(call)
    elif read_windows_program(read_program(call)) in _WINDOWS_SHELLS:
        return " ".join(call.argv)
    else:
        return ""


def _is_risky_windows_text(text: str) -> bool:
    segments = [segment.split() for segment in _WINDOWS_SEGMENT_PATTERN.split(text)]
    unix_text = text.replace(_WINDOWS_PATH_SEPARATOR, "/")

    return (
        any(_is_risky_windows_words(words) for words in segments if words)
        or bool(_WINDOWS_UPLOAD_PATTERN.search(text))
        or bool(_WINDOWS_PATH_SEPARATOR in text and _INLINE_SECRET_PATTERN.search(unix_text))
    )


def _is_risky_windows_words(words: list[str]) -> bool:
    """A segment's first word decides; for a shell any of its words does, since its options take values, and code
    given encoded or in a file cannot be read; a web request that sends, a mail, or an upload asks wherever it
    stands (review of the code, 2026-11-30)."""
    name = read_windows_program(words[0].strip(_WINDOWS_QUOTES).lower())
    rest = words[1:]

    if _sends_from_windows(words):
        return True
    elif name in _WINDOWS_SHELLS:
        return any(word.lower() in _WINDOWS_UNREADABLE_OPTIONS for word in rest) or any(
            read_windows_program(word.strip(_WINDOWS_QUOTES)) in _WINDOWS_RISKY_COMMANDS for word in rest
        )
    else:
        return name in _WINDOWS_RISKY_COMMANDS


def _sends_from_windows(words: Sequence[str]) -> bool:
    """A PowerShell web request with a body, a file, a form, or a method other than a read, a mail sent, and a
    BITS upload."""
    lowered = [word.strip(_WINDOWS_QUOTES).lower() for word in words]
    names = [read_windows_program(word) for word in lowered]
    method = _find_option_value(lowered, _WINDOWS_METHOD_OPTION)
    is_web = any(name in _WINDOWS_WEB_COMMANDS for name in names)
    sends_body = any(word.startswith(_WINDOWS_BODY_OPTIONS) for word in lowered)

    return (
        any(name in _WINDOWS_SENDING_COMMANDS for name in names)
        or (is_web and (sends_body or (bool(method) and method not in _WINDOWS_READ_METHODS)))
        or (_WINDOWS_TRANSFER_COMMAND in names and _WINDOWS_UPLOAD_WORD in lowered)
    )


def _find_app_control(calls: Sequence[CommandCall]) -> list[Finding]:
    return [
        Finding(Decision.ASK, _APP_CONTROL_REASON.format(command=show_call_words(call)))
        for call in calls
        if _controls_apps(call)
    ]


def _controls_apps(call: CommandCall) -> bool:
    """AppleScript can send messages and type keys in any app; osascript passes only when each line it is given is a
    whole notice, dialog, speech, or beep with plain text, while a script file or input, a Shortcuts run, and Automator
    ask (user decision and review of the code, 2026-11-30)."""
    program = read_program(call)
    arguments = call.argv[1:]

    if program == _OSASCRIPT_PROGRAM:
        statements = [
            arguments[index + 1] for index, word in enumerate(arguments[:-1]) if word == _OSASCRIPT_STATEMENT_OPTION
        ]
        lines = [line for statement in statements for line in statement.splitlines() if line.strip()]

        return not statements or not all(map(_HARMLESS_APPLESCRIPT_PATTERN.fullmatch, lines))
    elif program == _SHORTCUTS_PROGRAM:
        return _SHORTCUTS_RUN_ACTION in arguments
    else:
        return program == _AUTOMATOR_PROGRAM


def _find_security_change(calls: Sequence[CommandCall]) -> list[Finding]:
    return [
        Finding(Decision.ASK, _SECURITY_SETTING_REASON.format(command=show_call_words(call)))
        for call in calls
        if _changes_security_settings(call)
    ]


def _changes_security_settings(call: CommandCall) -> bool:
    """The macOS tools for app checks, disk encryption, the firewall, privacy grants, accounts, network and sharing
    settings, and kernel extensions pass only with a word that reads them in that tool and none that changes them,
    and the keychain tool asks when it trusts, adds, deletes, or unlocks (user decision and review of the code,
    2026-11-30)."""
    program = read_program(call)
    words = [argument.lower() for argument in call.argv[1:]]
    reads = _SECURITY_READS.get(program, frozenset())

    if program == _FIREWALL_PROGRAM:
        return _changes_firewall(call.argv[1:])
    elif program in _SECURITY_SETTING_PROGRAMS:
        is_read = any(
            word in reads or word in _SECURITY_HELP_WORDS or word.startswith(_SECURITY_READ_PREFIXES) for word in words
        )

        return not is_read or any(word.startswith(_SECURITY_CHANGE_PREFIXES) for word in words)
    elif program == KEYCHAIN_PROGRAM:
        return bool(words) and words[0] in _KEYCHAIN_CHANGING_ACTIONS
    else:
        return False


def _changes_firewall(arguments: Sequence[str]) -> bool:
    """pfctl reads with -s and with a table's show or test; every other action letter changes the firewall, and -a
    only picks the anchor the others act on (review of the code, 2026-11-30)."""
    options = split_ssh_words(arguments, _FIREWALL_VALUE_LETTERS)[0]
    table_reads = [letter == _FIREWALL_TABLE_LETTER and value in _FIREWALL_TABLE_READS for letter, value in options]
    changes = [
        letter in _FIREWALL_CHANGE_LETTERS and not (letter == _FIREWALL_TABLE_LETTER and value in _FIREWALL_TABLE_READS)
        for letter, value in options
    ]
    reads = [letter == _FIREWALL_READ_LETTER for letter, _ in options]

    return any(changes) or not (any(reads) or any(table_reads))


def _is_design_tool(tool_name: str) -> bool:
    """Figma's tools write only into the user's design files (user decision, 2026-11-30)."""
    parts = tool_name.split(_TOOL_NAME_SEPARATOR)

    return (
        len(parts) >= _TOOL_NAME_PARTS
        and parts[0] == _OUTSIDE_TOOL_PREFIX
        and _DESIGN_SERVER_WORD in parts[1].casefold()
    )


def _changes_safety_files(call: CommandCall, merge_index: int) -> bool:
    """Whether the pull request pr-merge.py would merge changes a check, the deny list, the settings, the install,
    or the commit and merge tools, as GitHub lists its files; not knowing counts as yes (user decision,
    2026-11-30)."""
    selection = _list_words(call.argv[merge_index + 1 :], _MERGE_VALUE_OPTIONS)
    files = _list_pull_request_files(call.cwd, selection[:1])

    return files is None or any(map(_is_safety_file, files))


def _list_pull_request_files(cwd: str | None, selection: list[str]) -> list[str] | None:
    """The files a pull request changes, as GitHub lists them, or None when gh cannot answer in time."""
    try:
        result = subprocess.run(
            [_GH_PROGRAM, *_PULL_REQUEST_FILES_ARGUMENTS, *selection],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_PULL_REQUEST_TIMEOUT_SECONDS,
            check=False,
        )

        return result.stdout.splitlines() if result.returncode == _EXIT_SUCCESS else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _is_safety_file(path: str) -> bool:
    name = path[len(_SCRIPTS_FOLDER) :] if path.startswith(_SCRIPTS_FOLDER) else ""

    return (
        path in _SAFETY_FILES
        or path.startswith(_SAFETY_FOLDERS)
        or (name.endswith(_PYTHON_SUFFIX) and name[: -len(_PYTHON_SUFFIX)] in _SAFETY_SCRIPTS)
    )


def _resolve(path: str) -> str:
    return os.path.realpath(os.path.expanduser(path))


def _has_pair(argv: Sequence[str], pair: tuple[str, str]) -> bool:
    return any(tuple(argv[index : index + 2]) == pair for index in range(len(argv))) or f"{pair[0]}={pair[1]}" in argv


def _is_inside_any(path: str, roots: Sequence[str]) -> bool:
    """Below one of the folders, never the folder itself."""
    return any(path.startswith(root + os.sep) for root in roots)


def _is_under_any(path: str, roots: Sequence[str]) -> bool:
    """Compared without case, since macOS and Windows folders ignore it; only stricter checks use this."""
    resolved = _resolve(path).casefold()

    return any(resolved == root.casefold() or resolved.startswith(root.casefold() + os.sep) for root in roots)


def _contains_any(path: str, roots: Sequence[str]) -> bool:
    """Whether a path is a folder above any of the roots, compared without case like `_is_under_any`."""
    folder = _resolve(path).casefold().rstrip(os.sep) + os.sep

    return any(root.casefold().startswith(folder) for root in roots)


# Kept here, after the functions it names, since each must be defined before it is listed; holding the functions
# themselves lets a judgment clear their caches even while a test has replaced a module name with a plain function
_JUDGMENT_CACHES = (_read_uncommitted_text, _ask_git, _run_orca, _resolve_folders)

if __name__ == "__main__":
    sys.exit(main())
