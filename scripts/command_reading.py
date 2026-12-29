"""How the guards read a parsed command call: whether it only reads, whether a call that may write hides its target,
its program and operands, and where the paths it names lie.

Moved from worktree-guard-hook.py so the bypass guard and the worktree guard share one reader test, and the call
helpers from bypass-guard-hook.py so the secret read guard reads calls the same way.
"""

from __future__ import annotations

import dataclasses
import os
import re
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from orca_calls import ORCA_ROUTING_VARIABLES, is_orca_call, is_routing_assigned, writes_no_folder
from plain_files import is_single_plain_file
from remote_hosts import SSH_PROGRAM
from shell_command import (
    ANY_SHELL_BUILTIN_NAMES,
    DESTINATION_WRITERS,
    DYNAMIC_PLACEHOLDER,
    EVERY_OPERAND_WRITERS,
    FIND_PROGRAM,
    FIND_PROGRAMS,
    FIND_REMOVING_ACTIONS,
    FOLDER_MAKER_PROGRAM,
    GH_ACCOUNT_VARIABLES,
    GH_EXECUTABLES,
    GH_HOST_VARIABLE,
    GH_READ_COMMANDS,
    GH_REPOSITORY_VARIABLE,
    GIT_EXECUTABLES,
    HASHED_PROGRAM_PREFIX,
    IN_PLACE_EDITORS,
    LAST_ARGUMENT_NAME,
    LITERAL_TEXT_PROGRAM,
    MOVE_PROGRAM,
    NAME_REFERENCE_KEY,
    OPTION_END,
    OPTION_PREFIX,
    ORIGIN_SEPARATOR,
    READING_PROGRAMS,
    RG_PROGRAM,
    SEARCH_PATH_ARRAY,
    SECURE_COPY_PROGRAM,
    SET_NAME,
    SET_OPTION_NAME_LETTER,
    SORT_PROGRAM,
    SYSTEM_PROGRAM_FOLDERS,
    TEE_PROGRAM,
    CommandCall,
    ExpansionLimitError,
    GitCommand,
    changes_gh_default_repository,
    expand_bare_command,
    find_script_index,
    is_gh_help_call,
    is_gh_settings_file,
    is_relative_path,
    list_array_value_texts,
    list_gh_command_readings,
    list_git_config_changes,
    parse_git_command,
    read_embedded_tool,
    read_find_words,
    read_gh_commands,
    read_installed_program_name,
    read_set_options,
    split_ssh_command,
    writes_through_option,
)

_READING_GIT_SUBCOMMANDS = frozenset(
    {
        "blame",
        "cat-file",
        "cherry",
        "describe",
        "diff",
        "fetch",
        "for-each-ref",
        "grep",
        "log",
        "ls-files",
        "ls-tree",
        "merge-base",
        "name-rev",
        "rev-list",
        "rev-parse",
        "shortlog",
        "show",
        "show-ref",
        "status",
    },
)
# Reading subcommands that reach a remote, which runs a program on this computer: the upload program for a local or SSH
# remote, and `git-remote-<name>` from the program path for a `<name>::` address (review of the code, 2026-12-30).
REMOTE_READING_GIT_SUBCOMMANDS = frozenset({"fetch"})
# Long git options that run a program on this computer, `git fetch --upload-pack` included for a local or SSH remote,
# and the short one, `git grep -O`; Git also takes any start of a long option no other option shares, as `--upl`,
# and short options bundled, as `-nO` (reviews of the code, 2026-12-30).
_PROGRAM_RUNNING_GIT_OPTION_NAMES = ("output", "ext-diff", "textconv", "open-files-in-pager", "upload-pack")
_PROGRAM_RUNNING_GIT_LETTER = "O"
# Whole option names that are also the start of one above, which Git reads as themselves, as `git diff --text`.
_WHOLE_GIT_OPTION_STARTS = frozenset({"text"})
_CACHE_NAMES = frozenset({"__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache", ".DS_Store"})
_CACHE_TRASHING_PROGRAMS = frozenset({"trash", "trash-put"})
_TRASH_OPTIONS = frozenset({"-d", "--directory", "-f", "--force", "-r", "-R", "--recursive", "-v", "--verbose"})
_GIO_PROGRAM = "gio"
_GIO_TRASH_ACTION = "trash"
_GIO_TRASH_OPTIONS = frozenset({"-f", "--force"})
_DISPLAY_GIT_SETTING_PATTERN = re.compile(r"core\.quotepath|color(?:\.[a-z0-9-]+)+", re.IGNORECASE)
_DISPLAY_GIT_VALUE_PATTERN = re.compile(r"[\w #.,-]*")
_GIT_CONFIG_OPTION = "-c"
_GIT_LOCATION_VARIABLES = frozenset({"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"})
_GIT_CONFIG_VARIABLE_PREFIX = "GIT_CONFIG"
_GIT_CONFIG_VALUE_PREFIX = "GIT_CONFIG_VALUE_"
_PROGRAM_RUNNING_VARIABLES = frozenset(
    {
        "BROWSER",
        "EDITOR",
        "GH_BROWSER",
        "GH_EDITOR",
        "GH_PAGER",
        "GIT_ASKPASS",
        "GIT_EDITOR",
        "GIT_EXTERNAL_DIFF",
        "GIT_PAGER",
        "GIT_SSH",
        "GIT_SSH_COMMAND",
        "LESSCLOSE",
        "LESSOPEN",
        "PAGER",
        "PYTHONHOME",
        "PYTHONPATH",
        "PYTHONUSERBASE",
        "SSH_ASKPASS",
        "TAR_OPTIONS",
        "VISUAL",
    },
)
_WORKTREE_LIST_ACTION = "list"
_BRANCH_SUBCOMMAND = "branch"
_CONFIG_SUBCOMMAND = "config"
_CONFIG_READ_SUBCOMMANDS = frozenset({"get", "list"})
_CONFIG_READ_ACTIONS = frozenset(
    {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color", "--get-colorbool", "--list", "-l"},
)
_CONFIG_MODIFIERS = frozenset(
    {
        "--global",
        "--system",
        "--local",
        "--worktree",
        "--includes",
        "--no-includes",
        "--show-origin",
        "--show-scope",
        "--name-only",
        "-z",
        "--null",
        "--bool",
        "--int",
        "--bool-or-int",
        "--bool-or-str",
        "--path",
        "--expiry-date",
        "--fixed-value",
        "--no-type",
    },
)
_CONFIG_VALUE_OPTIONS = frozenset(
    {"-f", "--file", "--blob", "--default", "-t", "--type", "--comment", "--value", "--url"},
)
_CONFIG_KEY_SEPARATOR = "."
_OPTIONS_END = "--"
_STASH_SUBCOMMAND = "stash"
_STASH_READ_ACTIONS = frozenset({"list", "show"})
_REFLOG_SUBCOMMAND = "reflog"
_REFLOG_READ_ACTIONS = frozenset({"show", "list", "exists"})
_GIT_CONFIG_ENV_PREFIX = "--config-env"
# Variables that change only how a program prints or whom a commit names, never which program runs, what it starts, or
# where it writes: the commit author and committer, the language, and the time zone (reviews of the code, 2026-12-30).
PLAIN_CALL_VARIABLES = frozenset(
    {
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_AUTHOR_DATE",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "GIT_COMMITTER_DATE",
        "LANG",
        "LC_ALL",
        "TZ",
    },
)
_GIT_PROGRAM_PLACE_OPTIONS = (_GIT_CONFIG_ENV_PREFIX, "--exec-path")
_CLEAN_SUBCOMMAND = "clean"
_CLEAN_DRY_RUN_LETTER = "n"
_CLEAN_INTERACTIVE_LETTER = "i"
_CLEAN_LONG_LETTERS = {"--dry-run": _CLEAN_DRY_RUN_LETTER, "--interactive": _CLEAN_INTERACTIVE_LETTER}
_CLEAN_EXCLUDE_LETTER = "e"
_CLEAN_EXCLUDE_OPTION = "--exclude"
_APPLY_SUBCOMMAND = "apply"
_APPLY_SUMMARY_OPTIONS = frozenset({"--stat", "--numstat", "--summary", "--check"})
_APPLY_WRITING_OPTIONS = ("--apply", "--build-fake-ancestor")
_LISTING_BRANCH_OPTIONS = frozenset({"--show-current", "--list", "-l", "-a", "--all", "-r", "--remotes", "-v", "-vv"})
WORKTREE_SUBCOMMAND = "worktree"
SESSION_WRITES_NAME = "session_writes.py"
CLEANUP_SCRIPT_NAME = "worktree-cleanup.py"
_CLEANUP_CHECK_OPTION = "--check"
_CLEANUP_PREVIEW_WORD_LIMIT = 2
JOBS_NAME = "jobs"
_JOBS_LISTING_LETTERS = frozenset("lnprs")
_REPORT_COMMAND = "report"
_SHOWN_SHELL_CHANGES = "(changes {names} in the shell)"
_SHOWN_ANY_NAME = "a variable named only when the line runs"
_FIND_WRITING_ACTIONS = FIND_REMOVING_ACTIONS | frozenset({"-fprint", "-fprint0", "-fprintf", "-fls"})
# The programs whose writes the original checkout's guard reads from their words, so words `xargs` adds may name a
# file they change, or be an option that makes them write, as `sed -i` and `ssh -E` are; Git's are its own below.
_WORD_JUDGED_WRITERS = EVERY_OPERAND_WRITERS | DESTINATION_WRITERS | IN_PLACE_EDITORS | {TEE_PROGRAM, SSH_PROGRAM}
_ADDED_WORDS = ("added-word", "second-added-word")
_SED_PROGRAMS = frozenset({"sed", "gsed"})
_SED_READING_OPTIONS = frozenset({"-n", "-E", "-r", "--quiet", "--silent"})
_SED_ADDRESS = r"(?:\d+|\$|/(?:[^/\\\n]|\\.)*/)"
_SED_PRINT_SCRIPT = re.compile(rf"{_SED_ADDRESS}(?:,{_SED_ADDRESS})?p")
_SED_SUBSTITUTE_COMMAND = "s"
_SED_FORBIDDEN_DELIMITERS = frozenset({"\\", "\n"})
# The flags of sed's s command that only choose matches and print; w writes a file and e runs the result as a command.
_SED_PLAIN_FLAGS = "[gpiImM0-9]*"
_SET_READING_LETTERS = frozenset("eufC")
_SET_READING_OPTION_NAMES = frozenset({"errexit", "nounset", "pipefail", "noclobber", "noglob"})
_UGREP_PROGRAM = "ugrep"
_UGREP_PROGRAM_OPTION_PARTS = ("-filter", "-pager", "-view", "-format-open", "-config")
_UGREP_CONFIG_PREFIX = "---"
_SUBSCRIPT_BUILTINS = frozenset(
    {
        "[",
        "[[",
        "break",
        "continue",
        "declare",
        "export",
        "for",
        "getopts",
        "local",
        "mapfile",
        "printf",
        "read",
        "readarray",
        "readonly",
        "return",
        "select",
        "shift",
        "test",
        "typeset",
        "unset",
    }
)
_SUBSTITUTION_MARKS = ("$(", "`")
_CALLBACK_READERS = frozenset({"mapfile", "readarray"})
_CALLBACK_OPTION_LETTER = "C"
_LONG_OPTION_PREFIX = "--"
_SINGLE_SWITCH_LENGTH = 2
_GH_PROGRAM = "gh"
_GH_VERSION_CALLS = (("--version",), ("version",))
_GH_SEARCH_GROUP = "search"
_GH_WEB_LETTER = "w"
_GH_WEB_OPTION = "--web"
_READING_GH_COMMANDS = {
    "pr": frozenset({"view", "list", "checks", "status", "diff"}),
    "run": frozenset({"view", "list", "watch"}),
    "repo": frozenset({"view"}),
    "release": frozenset({"view", "list"}),
}
_CODEX_PROGRAM = "codex"
_CODEX_EXEC_COMMANDS = frozenset({"exec", "e"})
_CODEX_SANDBOX_OPTIONS = frozenset({"-s", "--sandbox"})
_CODEX_READ_ONLY = "read-only"
_CODEX_WRITING_OPTIONS = frozenset(
    {
        "--full-auto",
        "--dangerously-bypass-approvals-and-sandbox",
        "--yolo",
        "-o",
        "--output-last-message",
    },
)
_CODEX_CONFIG_OPTIONS = frozenset({"-c", "--config"})
_CODEX_SANDBOX_CONFIG_KEYS = ("sandbox", "approval")
_CODEX_PROGRAM_NAMES = frozenset({_CODEX_PROGRAM, "codex.exe"})
_CODEX_PACKAGE = "@openai/codex"
_PACKAGE_VERSION_MARK = "@"
# Programs that remove a file or change its mode, owner, times, or attributes and never put it under another name, so
# Codex's name among their words starts nothing (plan-guard-misreads-3, 2026-12-21).
_NAME_KEEPING_PROGRAMS = frozenset({"rm", "mkdir", "rmdir", "chmod", "chown", "touch", "xattr", "codesign"})
# The switches with which cp, mv, ln, and ditto only change how they copy, move, or link one file; a backup under
# another name (`-b`, `-S`, `--suffix`), a target folder (`-t`), and cp's copies of folders and of links as links
# (`-R`, `-r`, `-a`, `-P`, `-H`, `-L`) are left out, since Codex is one plain file (macOS and GNU manuals, read
# 2026-12-21; second review of the code, 2026-12-22).
_NAME_COPYING_SWITCHES = {
    "mv": frozenset("finv"),
    "cp": frozenset("finvpXc"),
    "ln": frozenset("sfFhinv"),
    "ditto": frozenset("vV"),
}
_COPY_PROGRAM = "cp"
_LINK_PROGRAM = "ln"
_SYMBOLIC_LINK_LETTER = "s"
# Programs that read the variables that make a program run another, such as GH_PAGER, when the line exports them.
_VARIABLE_READING_PROGRAMS = frozenset({_GH_PROGRAM, "git"})
# Programs that change only the folder or read another program's output, which may share a line with a literal
# `$(cat <<'EOF' … EOF)` (30-day replay, 2026-12-23).
_GH_OUTPUT_READERS = frozenset({"head", "tail"})
_FOLDER_CHANGE_PROGRAM = "cd"
# A remote's address set through `git config` or `git -c`, which changes the repository gh picks as `set-url` does.
_REMOTE_ADDRESS_SETTING = re.compile(r"remote\.[^=]+\.(?:push)?url(?:=|$)", re.IGNORECASE)
_GH_REPOSITORY_GROUP = "repo"
_GH_REPOSITORY_MAKERS = frozenset({"clone", "fork", "create"})
_GIT_REPOSITORY_MAKERS = frozenset({"clone", "init"})
_GIT_REMOTE_SUBCOMMAND = "remote"
_GIT_REMOTE_CHANGES = frozenset({"add", "set-url", "rename", "remove", "rm"})
_GIT_REPOSITORY_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_CONFIG",
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
    "GIT_CEILING_DIRECTORIES",
    "HOME",
    "XDG_CONFIG_HOME",
)
_GIT_SUBMODULE_SUBCOMMAND = "submodule"
_GIT_SUBMODULE_DEFAULT_ACTION = "status"
_GIT_SUBMODULE_READINGS = frozenset({_GIT_SUBMODULE_DEFAULT_ACTION, "summary"})
_GIT_FOLDER_NAME = ".git"
_REPOSITORY_SETTING = re.compile(r"(?:remote|url|include|includeif)(?:\..+)?", re.IGNORECASE)
_UNPLACED_WRITERS = frozenset({"tar", "bsdtar", "gtar", "unzip", "ditto", "cpio", "pax", "7z", "7za", "7zz"})
LISTED_WRITERS = EVERY_OPERAND_WRITERS | DESTINATION_WRITERS
_GIT_PATCH_APPLIERS = frozenset({_APPLY_SUBCOMMAND, "am"})
# Shell commands that run no other code and write no file, which `is_reading_call` does not list; the others, such as
# `jobs -x`, `let`, `set -x`, `trap`, and `fc`, may run code (review of the code, 2026-12-27).
_SILENT_SHELL_BUILTINS = frozenset(
    {
        ":",
        "alias",
        "bg",
        "dirs",
        "disown",
        "exit",
        "fg",
        "hash",
        "kill",
        "return",
        "setopt",
        "shift",
        "shopt",
        "times",
        "type",
        "ulimit",
        "umask",
        "unalias",
        "unsetopt",
        "wait",
        "whence",
        "where",
    },
)
# `env` with no word only prints the environment, as in `-c "$(env)"`.
_ENVIRONMENT_PRINTER = "env"
_FOLDER_MERGING_PROGRAM = "ditto"
# Of the file commands the parser lists, those known to make no link whatever their options, written out so a command
# added to the parser's lists counts as making links until judged; `cp` and `mv` are judged by their words, and every
# other one, as `ln`, `install -l`, `rsync`, or `scp`, may make or copy one (reviews of the code, 2026-12-30).
LINKLESS_WRITERS = frozenset({"rm", "rmdir", "unlink", "touch", FOLDER_MAKER_PROGRAM, "truncate"})
# Git subcommands that keep the working tree as it is, writing only into the Git folder or where their words name;
# others, as `checkout` and `apply`, write content that may hold links (review of the code, 2026-12-30).
PLACED_WRITE_GIT_SUBCOMMANDS = frozenset(
    {"add", "stage", "commit", "config", "tag", "branch"},
)
_TAR_PROGRAM = "tar"
_PROGRAM_SEARCH_VARIABLE = "PATH"
_SEARCH_PATH_NAMES = frozenset({_PROGRAM_SEARCH_VARIABLE, SEARCH_PATH_ARRAY})
_GH_PROGRAM_VARIABLES = frozenset(
    {
        *_SEARCH_PATH_NAMES,
        "GH_PATH",
        "GIT_EXEC_PATH",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_LIBRARY_PATH",
        "DYLD_FALLBACK_LIBRARY_PATH",
        "DYLD_FRAMEWORK_PATH",
        NAME_REFERENCE_KEY,
    },
)
_TAR_SWITCHES = frozenset("xctzjJvp")
_TAR_VALUE_LETTERS = frozenset("fC")
_TAR_STRIP_OPTION = "--strip-components="
CODEX_VALUE_OPTIONS = frozenset(
    {
        "-m",
        "--model",
        "-c",
        "--config",
        "-s",
        "--sandbox",
        "-C",
        "--cd",
        "-o",
        "--output-last-message",
        "-p",
        "--profile",
        "-a",
        "--ask-for-approval",
        "--color",
        "--output-schema",
        "--add-dir",
        "--enable",
        "--disable",
        "--local-provider",
        "--remote",
        "--remote-auth-token-env",
    },
)
# An option that takes one or more values up to the next option, such as several image files.
CODEX_LIST_OPTIONS = frozenset({"-i", "--image"})
_CODEX_FLAG_OPTIONS = frozenset(
    {
        "--strict-config",
        "--oss",
        "--approve-for-me",
        "--full-auto",
        "--dangerously-bypass-approvals-and-sandbox",
        "--yolo",
        "--dangerously-bypass-hook-trust",
        "--worktree",
        "--search",
        "--no-alt-screen",
        "--no-daemon",
    },
)
_CODEX_HELP_OPTIONS = frozenset({"-h", "--help", "-V", "--version"})
# Subcommands of codex-cli 0.172.0 that manage Codex and start no model run (`codex --help`, read 2026-12-06).
_CODEX_PLAIN_SUBCOMMANDS = frozenset(
    {
        "login",
        "logout",
        "mcp",
        "plugin",
        "completion",
        "update",
        "doctor",
        "apply",
        "a",
        "archive",
        "delete",
        "unarchive",
        "migrate-rollouts",
        "migrate-nfs-db",
        "features",
        "help",
    },
)
_CODEX_DEBUG = "debug"
_CODEX_PLAIN_DEBUG_COMMANDS = frozenset({"models", "prompt-input", "help"})
_CODEX_SANDBOX = "sandbox"
_EXPORT_PROGRAMS = frozenset({"export", "declare", "typeset", "readonly", "local", "read", "unset", "setenv"})
# Builtins that bind a name among their words to a value, or, with `-n`, to another variable.
_PRINT_PROGRAMS = frozenset({"printf", "print"})
# Builtins that read each value as math, which may assign any name in it, as `declare -i` does too.
_MATH_BINDERS = frozenset({"let", "integer", "float"})
_ZSH_NAME_BINDERS = frozenset({"private", "vared", "getln"})
_NAME_BINDERS = frozenset(
    {*_EXPORT_PROGRAMS, *_PRINT_PROGRAMS, *_MATH_BINDERS, *_ZSH_NAME_BINDERS, "getopts", "mapfile", "readarray"}
)
_INTEGER_LETTER = "i"
_COMPOUND_VALUE_START = "("
_SUBSCRIPT_START = "["
_LOOP_PROGRAMS = frozenset({"for", "select"})
_REFERENCE_PROGRAMS = frozenset({"declare", "typeset", "local"})
_INTEGER_ATTRIBUTE_PROGRAMS = frozenset({*_REFERENCE_PROGRAMS, "private"})
_SHOW_PROGRAMS = frozenset({"declare", "typeset"})
_SHOW_OPTION = "-p"
_PRINT_TO_VARIABLE_LETTER = "v"
_REFERENCE_LETTER = "n"
_COMMAND_SEPARATORS = re.compile(r"[;&|()\n]+")
_CODE_STRING_PATTERN = re.compile(r"""(['"])([^'"\n]{1,4096})\1""")
_MAX_CODEX_READING_DEPTH = 8
# Programs that run the command their words or a text they get name, whose commands the parser does not read as calls
# of their own: as another user, in a container, a terminal session, a new session or under a lock, for each input
# item, at a later time, or through AppleScript (their manual pages, read 2026-12-27).
_GH_STARTERS = frozenset(
    {
        "at",
        "awk",
        "batch",
        "caffeinate",
        "chroot",
        "docker",
        "expect",
        "flock",
        "gawk",
        "ionice",
        "launchctl",
        "mawk",
        "nawk",
        "nice",
        "osascript",
        "parallel",
        "podman",
        "runuser",
        "sandbox-exec",
        "screen",
        "script",
        "setsid",
        "stdbuf",
        "su",
        "tmux",
        "unbuffer",
    },
)
# Starters that read the commands they run from their input (at(1)).
_INPUT_COMMAND_READERS = frozenset({"at", "batch"})
_ASSIGNMENT_OPERATORS = frozenset({"=", "+=", ":="})
_OPENING_BRACKETS = "[({"
_ASSIGNMENT_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
_APPEND_MARK = "+"
VALUE_SEPARATOR = "="
_SHELL_EXPANSION_START = "$"
RUN_TIME_FOLDER = os.path.join(os.sep, "folder-known-only-at-run-time")
RUN_TIME_PREFIX = RUN_TIME_FOLDER + os.sep
_HIDDEN_NAME_PREFIX = "."
QUOTES = "'\""
URL_SCHEME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_SFTP_PROGRAM = "sftp"
SSH_FAMILY = frozenset({SSH_PROGRAM, SECURE_COPY_PROGRAM, _SFTP_PROGRAM})
REMOTE_ORIGIN_PREFIX = "remote command on "
_PARENT_FOLDER = ".."
CODE_INTERPRETERS = frozenset({"python", "python3", "node", "perl", "ruby", "php", "deno", "bun", "osascript"})
_VERSIONED_INTERPRETER_PATTERN = re.compile(r"(python|pypy|node|nodejs|perl|ruby|php)[\d.]*")
_INTERPRETER_ALIASES = {"pypy": "python", "nodejs": "node"}
INLINE_CODE_LETTERS: dict[str, frozenset[str]] = {
    "python": frozenset("c"),
    "python3": frozenset("c"),
    "node": frozenset("ep"),
    "bun": frozenset("ep"),
    "perl": frozenset("eE"),
    "ruby": frozenset("e"),
    "php": frozenset("rBRE"),
    "osascript": frozenset("e"),
}
INLINE_CODE_LONG_OPTIONS = frozenset({"--eval", "--print"})
_DENO_PROGRAM = "deno"
_DENO_EVAL_ACTION = "eval"
LINE_BREAK = "\n"


def is_reading_call(call: CommandCall) -> bool:
    """Whether a call's program only reads: known readers, read-only Git, gh, and Codex, and print-only sed, with no
    option or variable that makes it run another program. The commands find's `-exec` runs are listed as calls of
    their own, so find counts by its own actions."""
    program = _read_reading_name(call)
    git_command = parse_git_command(call.argv, call.cwd)
    writes_index = find_script_index(call.argv, SESSION_WRITES_NAME)
    arguments = call.argv[1:]
    runs_program = any(_is_program_running_variable(name) for name, _ in call.assignments)

    if not call.argv:
        return True
    elif runs_program or call.dynamic_name:
        return False
    elif writes_index >= 0:
        return call.argv[writes_index + 1 : writes_index + 2] == [_REPORT_COMMAND]
    elif git_command is not None:
        return _is_reading_git(git_command, call)
    elif program == FIND_PROGRAM:
        return not any(argument in _FIND_WRITING_ACTIONS for argument in arguments)
    elif program in (SORT_PROGRAM, RG_PROGRAM):
        return not writes_through_option(program, arguments)
    elif program == _UGREP_PROGRAM:
        return not any(map(_is_ugrep_program_option, arguments))
    elif program in _SED_PROGRAMS:
        return _is_print_only_sed(call)
    elif program == _GH_PROGRAM:
        return _is_reading_gh(call, arguments)
    elif program == _CODEX_PROGRAM:
        return _is_read_only_codex(arguments)
    elif program in _SUBSCRIPT_BUILTINS:
        return not _runs_given_code(call, program)
    elif program == SET_NAME:
        return _is_reading_set(call)
    elif program == JOBS_NAME:
        return is_jobs_listing(call)
    else:
        return program in READING_PROGRAMS


def is_cleanup_preview(call: CommandCall) -> bool:
    """Whether a call of the cleanup tool only asks what it would remove: `--check` exits before removing anything
    (worktree-cleanup.py, read 2026-12-11), while `--` would make `--check` a folder to remove, any other option may
    remove, and a word known only when the line runs or a variable that runs another program may do either (reviews,
    2026-12-11 and 2026-12-12)."""
    index = find_script_index(call.argv, CLEANUP_SCRIPT_NAME)
    arguments = call.argv[index + 1 :]
    options = [argument for argument in arguments if argument.startswith(OPTION_PREFIX)]
    runs_program = any(_is_program_running_variable(name) for name, _ in call.assignments)
    is_known = not call.dynamic_words and not call.unknown_arguments and not runs_program

    return (
        index >= 0 and is_known and options == [_CLEANUP_CHECK_OPTION] and len(arguments) <= _CLEANUP_PREVIEW_WORD_LIMIT
    )


def is_jobs_listing(call: CommandCall) -> bool:
    """Whether a `jobs` call only lists the shell's jobs: `-x` runs the command after it (Bash manual), so only the
    listing switches count, and a word known only when the line runs may be `-x` (review, 2026-12-11)."""
    options = [argument for argument in call.argv[1:] if argument.startswith(OPTION_PREFIX)]
    lists_only = all(len(option) > 1 and set(option[1:]) <= _JOBS_LISTING_LETTERS for option in options)

    return lists_only and not call.dynamic_words and not call.unknown_arguments


def _runs_given_code(call: CommandCall, program: str) -> bool:
    """Whether a shell builtin may run code its words hold: bash works out an array subscript in a name or an
    arithmetic word, running a command substitution in it even from quoted text (`read 'a[$(cmd)]'`), and
    mapfile runs the command its `-C` names (`help mapfile`, bash 5; review of the code, 2026-11-30)."""
    words = [word for index, word in enumerate(call.argv[1:], start=1) if index not in call.dynamic_words]
    has_callback = program in _CALLBACK_READERS and any(
        word.startswith(OPTION_PREFIX) and not word.startswith(_LONG_OPTION_PREFIX) and _CALLBACK_OPTION_LETTER in word
        for word in call.argv[1:]
    )

    return has_callback or any(mark in word for word in words for mark in _SUBSTITUTION_MARKS)


def _is_reading_set(call: CommandCall) -> bool:
    """Whether `set` only lists, sets the positional words, or turns on options that run nothing and change no
    reading of the line: `-x` and `-o xtrace` expand `PS4` before each later command, running a substitution in
    it, zsh's `-A` works out a subscript in the array name it gets, and other options change how later text is
    read or which variables reach the programs it runs (bash 5 and zsh 5 manuals; review of the code, 2026-12-01).
    A word known only when the line runs among the options, or as the first word after them, may be any option."""
    words = call.argv[1:]
    options = read_set_options(words)
    hides_option = any(place + 1 in call.dynamic_words for place in range(min(options.operand_start + 1, len(words))))

    return (
        not hides_option
        and options.array_place is None
        and set(options.letters) - {SET_OPTION_NAME_LETTER} <= _SET_READING_LETTERS
        and all(_normalize_set_option_name(words[place]) in _SET_READING_OPTION_NAMES for place in options.name_places)
    )


def _normalize_set_option_name(name: str) -> str:
    """zsh reads an option name in any case and with any underscores, so `ERR_EXIT` names `errexit`."""
    return name.lower().replace("_", "")


def _read_reading_name(call: CommandCall) -> str:
    """The program a call runs, for the reader test, reading Claude Code's own program under a tool's name as that
    tool, as `read_embedded_tool` describes."""
    if call.argv:
        return read_embedded_tool(call.argv[0], call.assignments) or call.read_installed_name()
    else:
        return ""


def _is_ugrep_program_option(argument: str) -> bool:
    """The ugrep options that run another program or read settings that may name one, which the `grep` stand-in
    leaves to the system's grep for the same reason."""
    return argument.startswith(_UGREP_CONFIG_PREFIX) or (
        argument.startswith(OPTION_PREFIX) and any(part in argument for part in _UGREP_PROGRAM_OPTION_PARTS)
    )


def _is_reading_gh(call: CommandCall, arguments: list[str]) -> bool:
    """A listed reading subcommand, gh's version, or help gh prints for its own commands; an unknown word's help
    counts only where `may_trust_gh_help` reads the whole line, so `gh --version | head -1; gh event --help` reads.
    The subcommand is read in every way gh may find it, past `-R`/`--repo` and its value, so `gh -R o/r pr view 1`
    reads too (plan-guard-misreads-3, 2026-12-21, after `gh release view --repo openai/codex` was refused)."""
    readings = list_gh_command_readings(call.argv)
    is_listed = bool(readings) and all(_names_reading_gh_command(call, reading) for reading in readings)

    return is_listed or tuple(arguments) in _GH_VERSION_CALLS or is_gh_help_call(call)


def _names_reading_gh_command(call: CommandCall, reading: list[int]) -> bool:
    words = [call.argv[index] for index in reading]
    is_known = not any(call.is_dynamic_word(index) for index in reading)

    return is_known and len(words) == 2 and words[1] in _READING_GH_COMMANDS.get(words[0], frozenset())


def _is_reading_git(git_command: GitCommand, call: CommandCall) -> bool:
    """Read-only subcommands without options that run a program, and Git options without configuration, which may
    name a program (a pager, a diff driver); a configuration Git reads from the environment makes the call writing."""
    subcommand, arguments = git_command.subcommand, git_command.arguments
    has_configuration = not gives_only_display_settings(git_command)
    places_program = any(option.startswith(_GIT_PROGRAM_PLACE_OPTIONS) for option in git_command.global_options)
    runs_program = places_program or any(map(is_program_running_git_option, arguments))

    if has_configuration or runs_program:
        return False
    elif subcommand == WORKTREE_SUBCOMMAND:
        return arguments[:1] == [_WORKTREE_LIST_ACTION]
    elif subcommand == _BRANCH_SUBCOMMAND:
        return all(argument in _LISTING_BRANCH_OPTIONS for argument in arguments)
    elif subcommand == _CONFIG_SUBCOMMAND:
        return is_reading_git_config(arguments)
    elif subcommand == _STASH_SUBCOMMAND:
        return bool(arguments[:1]) and arguments[0] in _STASH_READ_ACTIONS
    elif subcommand == _REFLOG_SUBCOMMAND:
        return is_plain_git_call(call, git_command) and _is_reflog_listing(arguments)
    elif subcommand == _CLEAN_SUBCOMMAND:
        return is_git_clean_dry_run(arguments)
    elif subcommand == _APPLY_SUBCOMMAND:
        return _is_apply_summary(arguments)
    else:
        return subcommand in _READING_GIT_SUBCOMMANDS


def is_program_running_git_option(argument: str) -> bool:
    """Whether a git argument is or may be read as an option that runs a program: a long option whose written name
    starts a program-running one, unless it is a whole option of its own, or a bundle of short options holding that
    letter, a value bundled in, as `-eOops`, counting too."""
    if argument.startswith(_LONG_OPTION_PREFIX):
        name = argument[len(_LONG_OPTION_PREFIX) :].split(VALUE_SEPARATOR, 1)[0]
        is_start = any(option.startswith(name) for option in _PROGRAM_RUNNING_GIT_OPTION_NAMES)

        return bool(name) and is_start and name not in _WHOLE_GIT_OPTION_STARTS
    else:
        return argument.startswith(OPTION_PREFIX) and _PROGRAM_RUNNING_GIT_LETTER in argument[1:]


def gives_only_display_settings(git_command: GitCommand) -> bool:
    """Whether every `-c` setting a git call gives only changes how Git prints, which runs no program and lasts only
    for that call, with a key and value written out in plain words, since `color.$X` or `color.ui=$X` may bring
    another `-c` when the line runs (review of the plan, 2026-12-28); a setting `--config-env` gives from a
    variable is not written out (review of the code, 2026-12-30)."""
    global_options = git_command.global_options
    settings = (_read_git_config_setting(global_options, index) for index in range(len(global_options)))
    gives_environment = any(option.startswith(_GIT_CONFIG_ENV_PREFIX) for option in global_options)

    return not gives_environment and all(
        is_display_git_setting(key) and _DISPLAY_GIT_VALUE_PATTERN.fullmatch(value) is not None
        for key, value in (setting for setting in settings if setting is not None)
    )


def is_display_git_setting(key: str) -> bool:
    """`core.quotepath` or a key of the `color` section, the settings that only change how Git prints."""
    return _DISPLAY_GIT_SETTING_PATTERN.fullmatch(key) is not None


def is_plain_git_call(call: CommandCall, git_command: GitCommand, allowed_names: frozenset[str] = frozenset()) -> bool:
    """Whether the installed git runs with every word known before the line runs and nothing on the call or the line
    that may pick another git or a program it runs: no variable set there, as `GIT_EXEC_PATH`, a loader's, or a
    hashed path, and no `--config-env` or `--exec-path`, since `xargs git reflog` or `git reflog $X` may get
    `expire` and a git from elsewhere may do anything (reviews of the plan and the code, 2026-12-28). Only a reflog
    reads so for now; the other reading subcommands keep their wider reading until a change of their own. A caller
    may allow names that only label what Git writes, such as the author ones a practice commit may set."""
    program = call.read_installed_name()
    places_program = any(option.startswith(_GIT_PROGRAM_PLACE_OPTIONS) for option in git_command.global_options)
    is_plain = call.knows_every_word() and not sets_variables(call, allowed_names) and not places_program

    return program in GIT_EXECUTABLES and is_plain


def sets_variables(call: CommandCall, allowed_names: frozenset[str] = frozenset()) -> bool:
    """Whether the call or the line before it sets a variable outside `allowed_names`, which may change the program
    a name runs (`PATH`) or a program it starts (`EDITOR`), apart from the shell's own last-word variable."""
    return bool(call.list_set_variables() - {LAST_ARGUMENT_NAME, *allowed_names})


def _is_reflog_listing(arguments: Sequence[str]) -> bool:
    """`git reflog` with a reading action (`show`, `list`, `exists`), or with no words or only options and the
    numbers they take, as in `git reflog -n 5` or `git reflog -12 --date=iso`, which run `show`; any other first
    word may be an action that rewrites the reflog, such as `expire`, `delete`, `drop`, or `write` (`git reflog
    -h`, Git 2.54, read 2026-12-28; follow-up of 2026-12-06, after `git -C <folder> reflog -12 --date=iso` was read
    as a write)."""
    is_reading_action = bool(arguments[:1]) and arguments[0] in _REFLOG_READ_ACTIONS
    is_options_only = all(argument.startswith(OPTION_PREFIX) or argument.isdigit() for argument in arguments)

    return is_reading_action or is_options_only


def is_reading_git_config(arguments: Sequence[str]) -> bool:
    """`git config get` or `list`, an old-style reading action (`--get*`, `--list`), or a single dotted key, with no
    option outside the known reading ones. The old syntax takes every word after the first plain one as a value, so
    `git config core.pager -R` writes, and `--file` and the other value options take the next word whatever it looks
    like (Git 2.54 builtin/config.c, read 2026-12-05). A reading call counted as a write once took over a folder whose
    owner had gone, and the earlier word count read four writes as reads (both 2026-12-05)."""
    options, operands = _split_config_arguments(arguments)
    is_known = all(option in _CONFIG_READ_ACTIONS | _CONFIG_MODIFIERS | _CONFIG_VALUE_OPTIONS for option in options)
    has_read_action = any(option in _CONFIG_READ_ACTIONS for option in options)
    is_single_key = len(operands) == 1 and _CONFIG_KEY_SEPARATOR in operands[0]
    is_reading_subcommand = bool(operands) and operands[0] in _CONFIG_READ_SUBCOMMANDS

    return is_known and (is_reading_subcommand or has_read_action or is_single_key)


def _split_config_arguments(arguments: Sequence[str]) -> tuple[list[str], list[str]]:
    """The option names before the first plain word, and the words from there on, skipping each value option's value."""
    options: list[str] = []
    index = 0

    while index < len(arguments):
        argument = arguments[index]
        name = argument.split(VALUE_SEPARATOR, 1)[0] if argument.startswith(_LONG_OPTION_PREFIX) else argument

        if argument == _OPTIONS_END:
            return options, list(arguments[index + 1 :])
        elif argument.startswith(OPTION_PREFIX) and len(argument) > 1:
            options.append(name)
            index += 2 if name in _CONFIG_VALUE_OPTIONS and name == argument else 1
        else:
            return options, list(arguments[index:])
    return options, []


def is_git_clean_dry_run(arguments: Sequence[str]) -> bool:
    """`git clean -n` only lists what it would delete; `-i` asks and deletes, and `-e` takes a pattern, attached or
    next."""
    letters: set[str] = set()
    index = 0

    while index < len(arguments) and arguments[index] != _OPTIONS_END:
        argument = arguments[index]
        head, has_exclude, attached = argument[1:].partition(_CLEAN_EXCLUDE_LETTER)

        if argument.startswith(_LONG_OPTION_PREFIX):
            letters.add(_CLEAN_LONG_LETTERS.get(argument, ""))
            index += 2 if argument == _CLEAN_EXCLUDE_OPTION else 1
        elif argument.startswith(OPTION_PREFIX):
            letters |= set(head)
            index += 2 if has_exclude and not attached else 1
        else:
            index += 1
    return _CLEAN_DRY_RUN_LETTER in letters and _CLEAN_INTERACTIVE_LETTER not in letters


def _is_apply_summary(arguments: Sequence[str]) -> bool:
    """`--stat`, `--numstat`, `--summary`, and `--check` turn applying off unless `--apply` turns it back on, and
    `--build-fake-ancestor` writes an index file (git apply documentation, Git 2.54); after `--` every word is a patch
    file, as `git apply -- --check` names one (review of the code, 2026-12-27)."""
    options = list(arguments[: arguments.index(OPTION_END)] if OPTION_END in arguments else arguments)

    return any(option in _APPLY_SUMMARY_OPTIONS for option in options) and not any(
        option.startswith(_APPLY_WRITING_OPTIONS) for option in options
    )


def _read_git_config_setting(global_options: list[str], index: int) -> tuple[str, str] | None:
    """The key and value a `-c key=value` or `-ckey=value` global option sets at this position, or None for another
    option; every option counts, so a key given twice is read twice, as Git reads the last value while the line may
    give an earlier one other words (review of the code, 2026-12-28)."""
    option = global_options[index]

    if option == _GIT_CONFIG_OPTION and index + 1 < len(global_options):
        setting = global_options[index + 1]
    elif option.startswith(_GIT_CONFIG_OPTION) and len(option) > len(_GIT_CONFIG_OPTION):
        setting = option[len(_GIT_CONFIG_OPTION) :]
    else:
        return None
    key, _, value = setting.partition(VALUE_SEPARATOR)

    return key.lower(), value


def _is_print_only_sed(call: CommandCall) -> bool:
    """`sed -n 1,20p <file>`, `sed -n '/^## 1/,/^## 2/p' <file>`, `sed 's#/home/ai/##'`, and the like; any other
    script may write a file with its `w` command or run one with `e`, and so may a script or option known only when
    the line runs, as in `sed "s/a/$X/"` (review of the code, 2026-12-06)."""
    arguments = call.argv[1:]
    options = [argument for argument in arguments if argument.startswith(OPTION_PREFIX)]
    operands = [argument for argument in arguments if not argument.startswith(OPTION_PREFIX)]
    script_index = call.argv.index(operands[0]) if operands else 0

    return (
        not call.unknown_arguments
        and all(option in _SED_READING_OPTIONS for option in options)
        and bool(operands)
        and not call.is_dynamic_word(script_index)
        and (_SED_PRINT_SCRIPT.fullmatch(operands[0]) is not None or _is_plain_substitution(operands[0]))
    )


def _is_plain_substitution(script: str) -> bool:
    """One s command on one line, with its own delimiter and flags that only choose matches and print (Mac record of
    `sed "s#/home/ai/.claude/projects/##"`, 2026-12-06); a line break would start another command, which may write a
    file (review of the code, 2026-12-06)."""
    delimiter = script[1:2]

    if script[:1] == _SED_SUBSTITUTE_COMMAND and delimiter and delimiter not in _SED_FORBIDDEN_DELIMITERS:
        separator = re.escape(delimiter)
        part = rf"(?:[^\\{separator}\n]|\\.)*"
        pattern = rf"{_SED_SUBSTITUTE_COMMAND}{separator}{part}{separator}{part}{separator}{_SED_PLAIN_FLAGS}"

        return re.fullmatch(pattern, script) is not None
    else:
        return False


def _is_read_only_codex(arguments: list[str]) -> bool:
    """`codex exec` whose sandbox is named read-only on the command line, with no option that widens it or writes a
    file of its own (`-o` saves the last message)."""
    named_read_only = any(
        (argument in _CODEX_SANDBOX_OPTIONS and arguments[index + 1 : index + 2] == [_CODEX_READ_ONLY])
        or argument == f"--sandbox={_CODEX_READ_ONLY}"
        for index, argument in enumerate(arguments)
    )
    widened = any(argument.split(VALUE_SEPARATOR, 1)[0] in _CODEX_WRITING_OPTIONS for argument in arguments)
    configured = [
        arguments[index + 1] if index + 1 < len(arguments) else ""
        for index, argument in enumerate(arguments)
        if argument in _CODEX_CONFIG_OPTIONS
    ]
    widens_configuration = any(value.startswith(_CODEX_SANDBOX_CONFIG_KEYS) for value in configured)

    return (
        arguments[:1] != []
        and arguments[0] in _CODEX_EXEC_COMMANDS
        and named_read_only
        and not widened
        and not widens_configuration
    )


def is_codex_run_start(call: CommandCall) -> bool:
    """Whether a call may start a Codex model run. Only the forms read here to start none pass, and only when every
    word is known before the line runs, since a new or unknown subcommand or option, or a word only the run knows, may
    start one (review of plan v1, 2026-12-06)."""
    if _is_codex_call(call):
        return call.unknown_arguments or bool(call.dynamic_words) or not _is_plain_codex(call.argv[1:])
    else:
        return False


def hands_codex_over(call: CommandCall, line: Sequence[CommandCall]) -> bool:
    """Whether a call that is not Codex itself may start it: a program that is not a known reader given Codex's name
    as a word, an option's value, or the first word of a command in a text it may hand a shell, as `setsid codex`,
    `npm exec --call='codex exec'`, and `tmux new 'codex exec'` do; the guard cannot list every program that runs
    another (review of the code, 2026-12-06). `line` holds every call of the line, which a copy that keeps Codex's
    name needs, since another call there may make the place it writes a link (review of the code, 2026-12-21). A
    program named only when the line runs counts as Codex when another call of the line gives Codex's name, as
    `$(echo codex) exec x` does (follow-up of 2026-12-17)."""
    return _hands_over(call, 0, line, _CODEX_START) or _may_be_named_by_line(call, line, _CODEX_START)


def may_hand_gh_over(call: CommandCall, line: Sequence[CommandCall]) -> bool:
    """Whether a call that is not gh itself may start gh where no gh check reads it, read as `hands_codex_over` reads
    Codex's start but only where a program is known to run what it gets (follow-up of 2026-12-22): a program of
    `_GH_STARTERS` given gh's name as a word or in a command text, as `script -q /dev/null gh …`, `runuser -u other
    -- gh …`, `docker exec c gh …`, and `tmux new 'gh …'` do, on this computer or one ssh reaches; the code an
    interpreter runs, as `python3 -c 'os.system("gh …")'` and `subprocess.run(["gh", …])`; a variable that makes a
    program run another set to a gh command; and a program named only when the line runs where another call gives
    gh's name, as `"$(which gh)" …` and `read x <<< gh; $x …` do, each read whatever else the call does. Any other
    program's words are left to the gh checks, since a word `gh` or a note naming a gh command is common there
    (30-day replay, 2026-12-27). gh itself counts only for a command a variable makes it run, as
    `GH_BROWSER='gh repo delete x --yes' gh pr view 5 --web` gives; ssh and package runners hand their commands on as
    calls of their own (`command_calls.hands_gh_over`)."""
    program = read_program(call).casefold()
    commands = [value for name, value in call.assignments if _is_program_running_variable(name)]
    code_strings = [text.casefold() for text in list_code_strings(call)]
    runs_code = any(_is_gh_word(text) for text in code_strings) or any(
        _names_program(text, 0, _GH_START) for text in code_strings if _may_hold_command(text)
    )
    runs_bound = _binds_program_running_variable(call) and any(
        _names_program(text, 0, _GH_START) for text in _list_bound_command_texts(call)
    )
    runs_started = program in _GH_STARTERS and (
        _hands_over(call, 0, line, _GH_START)
        or (program in _INPUT_COMMAND_READERS and any(_names_program(text, 0, _GH_START) for text in call.stdin_texts))
    )

    if _is_gh_program_call(call):
        return any(_names_program(value, 0, _GH_START) for value in commands)
    else:
        return runs_code or runs_bound or runs_started or _may_be_named_by_line(call, line, _GH_START)


def _list_bound_command_texts(call: CommandCall) -> list[str]:
    """The texts a call may bind to a variable that makes a program run another: the values of such variables set on it
    or by `export NAME=value`, and any word or input holding a command text, which `printf -v` or `read` may bind;
    other assignments' values, such as `GH_CONFIG_DIR=…/gh` or Git's `GIT_CONFIG_GLOBAL` file, name no command (30-day
    replay, 2026-12-27), while a `GIT_CONFIG_VALUE_<n>` may set `core.editor` (review of the code, 2026-12-27)."""
    assigned = [value for name, value in call.assignments if _binds_command_text(name)]
    exports = [word.partition(VALUE_SEPARATOR) for word in call.argv[1:] if _ASSIGNMENT_WORD.match(word)]
    exported = [value for name, _, value in exports if _binds_command_text(name.rstrip(_APPEND_MARK))]
    texts = [word for word in call.argv[1:] if not _ASSIGNMENT_WORD.match(word) and _may_hold_command(word)]

    return [*assigned, *exported, *texts, *call.stdin_texts]


def _binds_command_text(name: str) -> bool:
    return name in _PROGRAM_RUNNING_VARIABLES or name.startswith(_GIT_CONFIG_VALUE_PREFIX)


def _may_be_named_by_line(call: CommandCall, line: Sequence[CommandCall], program: _StartedProgram) -> bool:
    """Whether a program named only when the line runs may be the given one: another call of the line has its name as
    a word or in its input, which a command substitution may print or `read` may bind (`echo codex`, `which gh`,
    `read x <<< gh`). Only such a call reads the line, since comparing every call with every other took 1.5 seconds
    of an 814-call line's judgment (2026-12-29)."""
    if call.dynamic_name:
        return any(
            other is not call
            and (
                any(map(program.is_word, other.argv[1:]))
                or any(program.is_word(word) for text in other.stdin_texts for word in text.split())
            )
            for other in line
        )
    else:
        return False


def is_variable_change(call: CommandCall, name: str) -> bool:
    """Whether a call may set, clear, or bind the variable: an assignment to it, a builtin that binds it by name or
    through a reference (`declare -n`) whose target the line does not show, or a program that is not a known reader
    given its name, which may set it for the programs it starts. Showing it (`declare -p`, `printf` without
    `-v`) or searching for it does not (review of the code, 2026-12-06), nor a value a builtin gives another name, as
    in `export BODY='use $ORCA_TERMINAL_HANDLE'` (2026-12-14). Math, a `${name:=value}`, or a zsh builtin that
    sets it in the shell changes it too, while one that sets a name known only when the line runs counts only where a
    builtin binding such a name does, as for Orca's routing (plan-command-reading-tighten, 2026-12-27)."""
    program = read_program(call)
    words = call.argv[1:]
    mentions = any(name in word for word in words)

    if any(assigned == name for assigned, _ in call.assignments) or name in call.shell_changes:
        return True
    elif program in _LOOP_PROGRAMS:
        return any(name in word for word in words[:1])
    elif program in _NAME_BINDERS:
        return _binds_unknown_reference(call, program) or _binds_name(program, words, name)
    else:
        return mentions and not is_reading_call(call)


def show_call_words(call: CommandCall) -> str:
    """The call's words as the user reads them; a call with no words that stands for variables the command before it
    changes in its shell through math, a `${name:=value}`, or a zsh builtin shows them by name, and one that only
    sets variables or redirects stays empty, as before (review of the code, 2026-12-27)."""
    changed = [_SHOWN_ANY_NAME if name == NAME_REFERENCE_KEY else name for name in sorted(call.shell_changes)]

    if call.argv or not changed:
        return " ".join(call.argv)
    else:
        return _SHOWN_SHELL_CHANGES.format(names=", ".join(changed))


def is_orca_rerouted(calls: Sequence[CommandCall]) -> bool:
    """Whether a line runs Orca and also changes, in the shell that runs the line, a variable Orca reads to choose the
    computer or workspace, so where the Orca call acts is unknown. The shell starts any other program with a copy of
    its variables, which that program cannot change, so words handed to it, as a quoted `$ORCA_TERMINAL_HANDLE` in a
    commit message, change nothing (2026-12-14, after such a line asked on 2026-12-12). A change made inside another
    process, such as the script that Orca's own command is on the Mac, reaches only the Orca calls that process
    runs (2026-12-14, after the Mac's script asked on every such line)."""
    changers = [call for call in calls if not is_orca_call(call) and _may_change_routing(call)]
    orca_calls = [call for call in calls if is_orca_call(call)]

    return any(_runs_within(orca, changer) for changer in changers for orca in orca_calls)


def _runs_within(call: CommandCall, changer: CommandCall) -> bool:
    lineage = changer.process_lineage

    return call.process_lineage[: len(lineage)] == lineage


def _may_change_routing(call: CommandCall) -> bool:
    """An assignment to a routing variable on any call, which a function's body or a builtin keeps, or a call the
    shell runs itself that binds one by name, binds a name known only when the line runs, or runs eval or source code
    the hook could not read."""
    binds_routing = any(is_variable_change(call, name) for name in ORCA_ROUTING_VARIABLES)
    binds_unknown = _binds_unknown_name(call) or NAME_REFERENCE_KEY in call.shell_changes
    changes_in_shell = binds_routing or binds_unknown or call.runs_unread_code

    return is_routing_assigned(call) or (_is_shell_own_call(call) and changes_in_shell)


def _is_shell_own_call(call: CommandCall) -> bool:
    """A bare assignment, a builtin of bash or zsh written without a folder, or a program named only when the line
    runs, which may be one."""
    return not call.argv or call.dynamic_name or call.argv[0] in ANY_SHELL_BUILTIN_NAMES


def _binds_unknown_name(call: CommandCall) -> bool:
    """A builtin that binds names among its words given a name known only when the line runs, as in `unset "$V"`; a
    value known only then, as in `export PATH="$HOME/bin:$PATH"`, binds no other name."""
    program = read_program(call)
    words = call.argv[1:]
    is_binding = program in _NAME_BINDERS and not _only_shows(program, words)

    return is_binding and any(_SHELL_EXPANSION_START in word for word in _list_bound_words(program, words))


def _is_codex_call(call: CommandCall) -> bool:
    """Whether a call runs Codex: its program is named so, or is a link that leads to Codex's program, as one an
    earlier line made with `ln -s …/codex /tmp/runner` is (review of plan v2, 2026-12-17)."""
    program = call.argv[0] if call.argv else ""

    return bool(program) and (
        _is_codex_program(program.casefold()) or _is_codex_program(_resolve_program(call, program).casefold())
    )


def _resolve_program(call: CommandCall, program: str) -> str:
    """The file a program word runs, its links followed: a path from the call's folder, a bare name from PATH."""
    found = join_cwd(call, program) if os.sep in program else shutil.which(program)

    return os.path.realpath(found) if found else program


def _is_codex_program(word: str) -> bool:
    """Codex's own program, installed or as its npm package, which a package runner starts (`npx @openai/codex`)."""
    return (
        os.path.basename(word) in _CODEX_PROGRAM_NAMES
        or word == _CODEX_PACKAGE
        or word.startswith(_CODEX_PACKAGE + _PACKAGE_VERSION_MARK)
    )


def _hands_over(call: CommandCall, depth: int, line: Sequence[CommandCall] | None, program: _StartedProgram) -> bool:
    """Whether a call hands a program's name to a program that may run it, written for Codex, the first program read so.
    At the top level every word naming the program is read again, since a program the guard does not know may hand
    any of them to a shell (`mywrapper 'a;codex'`); in a text read again, a word that was not quoted there is a word of that text, as the prose a message, a commit message,
    or a pull request holds is (`Fix: stop Codex misreads`), so only a word that may hold a command text is (2026-12-17,
    after such texts were refused). The strings in the code an interpreter gets are read apart from the shell's
    grammar, which takes Python's `1 << 2` for a here-document and JavaScript's `#field` for a comment and so hid the
    lines after them, and in lower case, since this Mac's disk finds `CODEX` as `codex` (third review of the code,
    2026-12-17). A call that sets a variable making a program run another, as `export GH_EDITOR='codex exec'` does
    for the gh after it, is read whatever its program (review of the code, 2026-12-21). `line` is None for a call
    read out of a word, whose line the guard does not have."""
    binds_runner = _binds_program_running_variable(call)
    line_runs_program = read_program(call) in _VARIABLE_READING_PROGRAMS and any(
        map(_is_program_running_variable, call.line_variables)
    )
    is_other = (bool(call.argv) and not program.is_call(call)) or binds_runner
    words = _list_top_words(call) if depth == 0 else [word for word in call.argv[1:] if _may_hold_command(word)]
    bound_texts = call.stdin_texts if binds_runner else []
    code_texts = [text.casefold() for text in [*list_code_strings(call), *bound_texts] if _may_hold_command(text)]
    keeps_name = program is _CODEX_START and _keeps_codex_name_unrun(call, line)
    is_searching = program is _CODEX_START and depth == 0 and _is_plain_gh_search(call, line)
    is_passed = not binds_runner and not line_runs_program and (is_reading_call(call) or keeps_name or is_searching)

    return is_other and not is_passed and any(_names_program(word, depth, program) for word in [*words, *code_texts])


def _keeps_codex_name_unrun(call: CommandCall, line: Sequence[CommandCall] | None) -> bool:
    """Whether a call leaves Codex's name where the start check still finds it: a program that never puts a file under
    another name, or a copy, move, link, or archive that keeps the name, so a later run under it meets that check,
    while `cp …/codex /tmp/runner` gives it another (plan-guard-misreads-3, 2026-12-21, after `mv`, `xattr`, and
    `codesign` on Codex's own file were refused on 2026-12-17). The program counts only bare or in the system's own
    folders, since `/tmp/mv` may be anything, and only when every word is known before the line runs and no variable
    makes it run another program, set on it or earlier in the line, `PATH` included, which picks the program a bare
    name runs. A copy read out of a word, whose line is unknown, never counts (checklist review, 2026-12-21)."""
    program = call.read_installed_name()
    set_names = call.list_set_variables()
    runs_program = bool(set_names & _SEARCH_PATH_NAMES) or any(map(_is_program_running_variable, set_names))
    hides_words = call.dynamic_name or bool(call.dynamic_words) or call.unknown_arguments or call.runs_unread_code
    moves_names = program in _NAME_COPYING_SWITCHES or program == _TAR_PROGRAM
    is_alone = not moves_names or (
        line is not None and all(other is call or _leaves_files_named(other) for other in line)
    )

    return not hides_words and not runs_program and is_alone and _keeps_name(call, program, call.argv[1:])


def _is_plain_gh_search(call: CommandCall, line: Sequence[CommandCall] | None) -> bool:
    """Whether a call is the installed gh searching GitHub, as `gh search code 'claude|codex'`, which sends its words
    to GitHub as a query and starts no program they name: no extension can take a built-in command's name (`gh help
    extension`, gh 2.107.0, read 2026-12-28), every way gh may read the words is a search the shared gh table lets
    through, no word known only when the line runs may hold an option, no `--web` opens a browser, and it runs on the
    line itself, not on another computer or as another user or through a wrapper, with no variable, hashed path, or
    settings file on the line that picks another gh or a program gh runs, as `sets_gh_program` and
    `moves_gh_account` read them for the gh writes (follow-up of 2026-12-17, after that search was refused as a Codex
    start; reviews of the plan and the code, 2026-12-28). Only a call of the line itself is read so, since a text
    read again has no line to check (`_hands_over`)."""
    program = call.read_installed_name()
    commands = read_gh_commands(call) if program in GH_EXECUTABLES else []
    is_search = bool(commands) and all(
        command[:1] == (_GH_SEARCH_GROUP,) and command in GH_READ_COMMANDS for command in commands
    )

    return (
        is_search
        and not call.origin
        and not call.may_hide_options()
        and not any(map(_opens_gh_browser, call.argv[1:]))
        and not _changes_gh_lookup(call, line)
    )


def _changes_gh_lookup(call: CommandCall, line: Sequence[CommandCall] | None) -> bool:
    """Whether the line may make a gh call run another gh or program, or read other settings, read only for a gh
    search, since the settings check reads every call's written files (30-day replay, 2026-12-28, after an `ln` to
    `apply_patch` beside it was refused)."""
    set_names = call.list_set_variables()
    hashes_program = any(name.startswith(HASHED_PROGRAM_PREFIX) for name in set_names)

    return sets_gh_program(call) or hashes_program or moves_gh_account(line if line is not None else [call])


def _opens_gh_browser(word: str) -> bool:
    """`--web`, or a short bundle holding `w`, read the strict way, since a value letter before it would take it."""
    is_short_bundle = word.startswith(OPTION_PREFIX) and not word.startswith(_LONG_OPTION_PREFIX)

    return word.startswith(_GH_WEB_OPTION) or (is_short_bundle and _GH_WEB_LETTER in word)


def _leaves_files_named(call: CommandCall) -> bool:
    """A call that cannot make a file or a link, so it cannot make the place a copy writes lead elsewhere; a reader
    that writes a redirection's file can (second review of the code, 2026-12-22)."""
    program = call.read_installed_name()
    writes = call.writes_file or bool(call.dynamic_write_targets)

    return not writes and (is_reading_call(call) or (program in _NAME_KEEPING_PROGRAMS and not call.dynamic_name))


def _binds_program_running_variable(call: CommandCall) -> bool:
    """Whether a call sets a variable that makes a program run another: on itself, by a bare assignment, or through a
    builtin such as `export`, `declare`, `local`, `read`, or `printf -v`, in any of the forms that bind a name
    (second review of the code, 2026-12-22, after `printf -v GH_EDITOR 'codex exec'` passed)."""
    assigning = [word for word in call.argv[1:] if _ASSIGNMENT_WORD.match(word)]
    bound = [word.partition(VALUE_SEPARATOR)[0].rstrip(_APPEND_MARK) for word in assigning]
    names = [name for name, _ in call.assignments] + (bound if read_program(call) in _NAME_BINDERS else [])
    binds_listed = read_program(call) in _NAME_BINDERS and any(
        is_variable_change(call, name) for name in _PROGRAM_RUNNING_VARIABLES
    )

    return binds_listed or any(map(_is_program_running_variable, names))


def _keeps_name(call: CommandCall, program: str, arguments: list[str]) -> bool:
    if program in _NAME_KEEPING_PROGRAMS:
        return True
    elif program in _NAME_COPYING_SWITCHES:
        return _copies_to_codex_name(call, program, arguments)
    elif program == _TAR_PROGRAM:
        return _is_plain_tar(arguments) and any(map(_is_codex_name, _list_tar_members(arguments)))
    else:
        return False


def _copies_to_codex_name(call: CommandCall, program: str, arguments: list[str]) -> bool:
    """A copy, move, or link on this computer with only switches that leave the name as it is, whose every new file
    is named Codex and is either not there yet or a plain file with no other name, so writing through it reaches no
    file of another name; a source must be a plain file and no link, unless cp copies the file a link leads to, and a
    symbolic link must lead to a file named Codex, since `ln -s /tmp/runner /tmp/codex` and a copy onto it then put
    Codex at `/tmp/runner` (reviews of the code, 2026-12-21 and 2026-12-22)."""
    end = arguments.index(OPTION_END) if OPTION_END in arguments else len(arguments)
    options = [word for word in arguments[:end] if word.startswith(OPTION_PREFIX)]
    operands = [word for word in arguments[:end] if not word.startswith(OPTION_PREFIX)] + arguments[end + 1 :]
    switches = _NAME_COPYING_SWITCHES[program]
    letters = {letter for option in options for letter in option[1:]}
    is_plain = all(is_short_option(option) for option in options) and letters <= switches
    places = [join_cwd(call, operand) for operand in operands]
    is_placed = len(operands) >= 2 and not is_remote(call) and not any(map(is_unplaced_path, places))
    follows_links = program == _COPY_PROGRAM
    new_files = _list_new_files(program, operands, places[-1]) if is_placed else None

    if not is_plain or new_files is None:
        return False
    elif program == _LINK_PROGRAM and _SYMBOLIC_LINK_LETTER in letters:
        return all(map(_is_codex_name, operands[:-1])) and all(map(_is_codex_place, new_files))
    else:
        sources_stay = all(_is_copy_source(source, follows_links) for source in places[:-1])

        return sources_stay and all(map(_is_codex_place, new_files))


def _list_new_files(program: str, operands: list[str], destination: str) -> list[str] | None:
    """The files a copy, move, or link makes: one per source inside a folder that is there and no link, where each
    keeps its own name, or the one destination of a single source; ditto merges a folder's content, so it gets only
    the second form. None for a form whose new names cannot be told."""
    is_folder = os.path.isdir(destination) and not os.path.islink(destination)

    if is_folder and program != _FOLDER_MERGING_PROGRAM:
        return [os.path.join(destination, os.path.basename(source.rstrip(os.sep))) for source in operands[:-1]]
    elif len(operands) == 2 and not is_folder and not operands[-1].endswith(os.sep):
        return [destination]
    else:
        return None


def _is_codex_name(path: str) -> bool:
    return os.path.basename(path).casefold() in _CODEX_PROGRAM_NAMES


def _is_codex_place(path: str) -> bool:
    """A new file named Codex that is not there yet, or a plain file with no other name, since writing into a file
    another hard link shares changes that other name too (second review of the code, 2026-12-22)."""
    return _is_codex_name(path) and (not os.path.lexists(path) or is_single_plain_file(path))


def _is_copy_source(path: str, follows_links: bool) -> bool:
    """A plain file, not a folder, whose link a move or a hard link would take as it is unless cp copies the file it
    leads to (second review of the code, 2026-12-22, after `cp -RL` copied a folder's links as files)."""
    return os.path.isfile(path) and (follows_links or not os.path.islink(path))


def _is_plain_tar(arguments: list[str]) -> bool:
    """tar with only the switches that list, make, or take out an archive, `-f` and `-C` with the next word as their
    value, the same letters bundled, also as a first word without a dash, and `--strip-components=N`; any other option
    may run a program (`-I`, `-F`, `--use-compress-program`, `--to-command`, `--checkpoint-action`,
    `--info-script`) or rename what it takes out (`-s`, `--transform`) (review of plan v2, 2026-12-17)."""
    index = 0
    is_plain = True

    while is_plain and index < len(arguments):
        step = _read_tar_word_size(arguments, index)
        is_plain = step is not None and index + step <= len(arguments)
        index += step or 0
    return is_plain


def _read_tar_word_size(arguments: list[str], index: int) -> int | None:
    """How many words the tar word at `index` takes with its values, or None for an option outside the plain ones. A
    first word without a dash takes one following word for each `f` or `C` in it; in a word with a dash, as getopt
    reads it, the first `f` or `C` takes the rest of the word as its value, or the next word when it ends the word
    (review of the code, 2026-12-21, after `tar -fvx --to-command='codex exec'` was read as `-f vx` and a skipped
    word)."""
    word = arguments[index]
    is_old_bundle = index == 0 and not word.startswith(OPTION_PREFIX)
    bundle_size = _read_tar_bundle_size(word[1:]) if is_short_option(word) else None
    old_letters = set(word) if is_old_bundle else set()

    if bundle_size is not None:
        return bundle_size
    elif old_letters and old_letters <= _TAR_SWITCHES | _TAR_VALUE_LETTERS:
        return 1 + sum(letter in _TAR_VALUE_LETTERS for letter in word)
    elif word.startswith(_TAR_STRIP_OPTION) and word[len(_TAR_STRIP_OPTION) :].isdigit():
        return 1
    elif word.startswith(OPTION_PREFIX) or is_old_bundle:
        return None
    else:
        return 1


def _list_tar_members(arguments: list[str]) -> list[str]:
    """The members a plain tar call names: its words that are no option and no option's value, so an archive file
    named Codex counts as none (second review of the code, 2026-12-22, after `tar -cf /tmp/codex runner` passed)."""
    members: list[str] = []
    index = 0

    while index < len(arguments):
        word = arguments[index]
        step = _read_tar_word_size(arguments, index) or 1
        is_old_bundle = index == 0 and set(word) <= _TAR_SWITCHES | _TAR_VALUE_LETTERS

        if not word.startswith(OPTION_PREFIX) and not is_old_bundle:
            members.append(word)
        index += step
    return members


def _read_tar_bundle_size(letters: str) -> int | None:
    """The words a dashed tar bundle takes: switches up to the first value letter, which takes the rest of the word or,
    when it ends the word, the next one."""
    value_index = next((index for index, letter in enumerate(letters) if letter in _TAR_VALUE_LETTERS), len(letters))
    is_known = bool(letters) and set(letters[:value_index]) <= _TAR_SWITCHES

    if not is_known:
        return None
    elif value_index == len(letters) - 1:
        return 2
    else:
        return 1


def _list_top_words(call: CommandCall) -> list[str]:
    """The words read at the top level: the call's own words, the value after `NAME=` in one, which a program may read
    as a setting holding a command, as ssh's `-o ProxyCommand='codex exec'` does, and the commands a variable that
    makes the program run another gives, as `GH_EDITOR='codex exec' gh pr edit 1` does (plan-guard-misreads-3,
    2026-12-21). A text whose name part holds a blank, as a message does, is read whole only, so `Fix: set
    reviewer=codex for runs` starts nothing."""
    words = _list_local_words(call)
    settings = [word.partition(VALUE_SEPARATOR)[2] for word in words if _ASSIGNMENT_WORD.match(word)]
    commands = [value for name, value in call.assignments if _is_program_running_variable(name)]

    return [*words, *settings, *commands]


def _list_local_words(call: CommandCall) -> list[str]:
    """A call's words but the command ssh runs on the other machine, which is read as that machine's calls, each
    meeting these checks itself; read again here, a pattern it sets would read as a command line
    (`PATTERN="claude|codex"`, 2026-12-17)."""
    remote = split_ssh_command(call.argv[1:]).command_words if read_program(call) == SSH_PROGRAM else ()

    return call.argv[1 : len(call.argv) - len(remote)]


def _names_program(word: str, depth: int, program: _StartedProgram) -> bool:
    """Whether a word, or an option's value, may start the program as a command text a program hands a shell: read by
    the shell's grammar, it runs the program or hands its name to another program, so a quoted pattern such as
    `grep -vE '^(claude|codex)$'` starts nothing (2026-12-17, after a listing over ssh was refused for it) while
    `"$(codex exec x)"` does."""
    value = word.partition(VALUE_SEPARATOR)[2] if word.startswith(OPTION_PREFIX) else word

    return program.is_named(value) and _runs_program(value, depth + 1, program)


def _runs_program(text: str, depth: int, program: _StartedProgram) -> bool:
    """Whether a command text starts the program. A text read again more than `_MAX_CODEX_READING_DEPTH` times, as
    one a line's `printf -v` builds from itself can be, counts as starting it when it names it, so the reading always
    ends and lets no deeper text through (review of the code, 2026-12-17)."""
    if depth > _MAX_CODEX_READING_DEPTH:
        return program.is_named(text)
    else:
        return _reads_program_start(text, depth, program)


def _reads_program_start(text: str, depth: int, program: _StartedProgram) -> bool:
    """A text past the parser's limits is split at the shell's separators instead. The values a text gives an array,
    as `cmd=("codex exec x")` in Python reads to the shell, are read again as `_starts_program_call` reads a value an
    assignment gives (review of the code, 2026-12-17)."""
    try:
        calls = expand_bare_command(text)
    except ExpansionLimitError:
        return any(program.starts(part) for part in _COMMAND_SEPARATORS.split(text))
    else:
        values = [value for value in list_array_value_texts(text) if program.is_named(value)]

        return any(_starts_program_call(call, depth, program) for call in calls) or _runs_command_value(
            values, depth, program
        )


def _starts_program_call(call: CommandCall, depth: int, program: _StartedProgram) -> bool:
    """Whether a call read from a command text starts the program. A program word holding a blank came from quotes, as
    the command text another language hands a shell does (`os.system("codex exec x")` in `python3 -c`), and so did a
    value naming it that an assignment gives with a blank, as `cmd="cd /tmp && codex exec x"` before
    `os.system(cmd)` does, also written `cmd = "..."` or `cmd = ["..."]` as other languages assign, so each is read
    again as one, its opening brackets left out (review of plan v1 and of the code, 2026-12-17). The program's name
    counts as written, as before 2026-12-17, so a text that starts with the capitalized name, as a message's subject
    may, starts nothing (2026-12-17, after such a message was refused)."""
    word = call.argv[0] if call.argv else ""
    given = call.argv[2:] if call.argv[1:2] and call.argv[1] in _ASSIGNMENT_OPERATORS else []
    assigned = [value for _, value in call.assignments]
    values = [value for value in [*assigned, *given] if program.is_named(value)]

    return (
        program.is_word(word)
        or _runs_command_value([word, *values], depth, program)
        or _hands_over(call, depth, None, program)
    )


def _runs_command_value(words: list[str], depth: int, program: _StartedProgram) -> bool:
    return any(
        _runs_program(word.lstrip(_OPENING_BRACKETS), depth + 1, program) for word in words if _may_hold_command(word)
    )


def _may_hold_command(word: str) -> bool:
    """Whether a word of a text read again may hold a command text: one holding a blank, as a quoted text does (`"cd
    /tmp && codex exec x"`), or a shell separator (`os.system("a;codex")`), which the shell that text hands it to
    reads as a command line (2026-12-17, after a quoted `a;codex` passed)."""
    return any(map(str.isspace, word)) or _COMMAND_SEPARATORS.search(word) is not None


def _starts_with_program(command: str, is_word: Callable[[str], bool]) -> bool:
    words = [word.strip(QUOTES) for word in command.split()]
    first = next((word for word in words if not _ASSIGNMENT_WORD.match(word)), "")

    return is_word(first)


def _is_gh_word(word: str) -> bool:
    """A word that runs gh when a shell reads it as a program: gh by its bare name or a path to it."""
    return os.path.basename(word) in GH_EXECUTABLES


def _is_gh_program_call(call: CommandCall) -> bool:
    return bool(call.argv) and read_program(call).casefold() in GH_EXECUTABLES


@dataclass(frozen=True)
class _StartedProgram:
    """A program whose start the guards look for in the words and texts other programs get: `name_pattern` finds its
    name in a lower-case text, `is_call` tells a call that runs it, and `is_word` a word that names it as a program."""

    name_pattern: re.Pattern[str]
    is_call: Callable[[CommandCall], bool]
    is_word: Callable[[str], bool]

    def is_named(self, text: str) -> bool:
        return self.name_pattern.search(text.casefold()) is not None

    def starts(self, command: str) -> bool:
        return _starts_with_program(command, self.is_word)


_CODEX_START = _StartedProgram(re.compile(re.escape(_CODEX_PROGRAM)), _is_codex_call, _is_codex_program)
# gh's name as a word of its own, so a word such as `github` is not read again (follow-up of 2026-12-22).
_GH_START = _StartedProgram(re.compile(r"(?<![a-z0-9_.-])gh(?![a-z0-9_-])"), _is_gh_program_call, _is_gh_word)


def _binds_unknown_reference(call: CommandCall, program: str) -> bool:
    return _is_reference(program, call.argv[1:]) and bool(call.dynamic_words)


def _binds_name(program: str, words: list[str], name: str) -> bool:
    return any(name in word for word in _list_bound_words(program, words)) and not _only_shows(program, words)


def _list_bound_words(program: str, words: list[str]) -> list[str]:
    """The part of each word a binder reads as a name or as math: `let`, zsh's `integer` and `float`, and
    `declare -i` read each value as math, which may assign any name in it (review, 2026-12-14), a reference
    (`declare -n ref=NAME`) binds the name its value gives, an array value `=(...)` reads its subscripts as math,
    and `printf -v` or zsh's `print -v` binds only the name after `-v`; other binders bind the part before `=`."""
    if program in _PRINT_PROGRAMS:
        return _list_print_targets(words)
    elif _reads_values_as_math(program, words) or _is_reference(program, words):
        return words
    else:
        return [_read_bound_part(word) for word in words]


def _reads_values_as_math(program: str, words: list[str]) -> bool:
    is_integer = program in _INTEGER_ATTRIBUTE_PROGRAMS and any(
        _is_short_option_with(word, _INTEGER_LETTER) for word in words
    )

    return program in _MATH_BINDERS or is_integer


def _read_bound_part(word: str) -> str:
    """The name a builtin binds, or the whole word when the shell reads more of it as math, as it does an array
    subscript and the subscripts in a compound value."""
    name, separator, value = word.partition(VALUE_SEPARATOR)
    is_read_as_math = _SUBSCRIPT_START in name or (bool(separator) and value.startswith(_COMPOUND_VALUE_START))

    return word if is_read_as_math else name


def _list_print_targets(words: list[str]) -> list[str]:
    """The name after each `-v`, attached or as the next word, or "" when none follows."""
    targets = []

    for index, word in enumerate(words):
        if _is_short_option_with(word, _PRINT_TO_VARIABLE_LETTER):
            attached = word[1:].partition(_PRINT_TO_VARIABLE_LETTER)[2]
            following = words[index + 1] if index + 1 < len(words) else ""
            targets.append(attached or following)
    return targets


def _is_reference(program: str, words: list[str]) -> bool:
    return program in _REFERENCE_PROGRAMS and any(_is_short_option_with(word, _REFERENCE_LETTER) for word in words)


def _only_shows(program: str, words: list[str]) -> bool:
    options = [word for word in words if word.startswith(OPTION_PREFIX)]

    if program in _PRINT_PROGRAMS:
        return not any(_is_short_option_with(option, _PRINT_TO_VARIABLE_LETTER) for option in options)
    elif program in _SHOW_PROGRAMS:
        return options != [] and all(option == _SHOW_OPTION for option in options)
    else:
        return False


def _is_short_option_with(word: str, letter: str) -> bool:
    return word.startswith(OPTION_PREFIX) and not word.startswith(_LONG_OPTION_PREFIX) and letter in word[1:]


def _is_plain_codex(arguments: list[str]) -> bool:
    position = _find_codex_subcommand(arguments)

    if position is None:
        return False
    else:
        return _is_plain_codex_command(arguments[:position], arguments[position:])


def _find_codex_subcommand(arguments: list[str]) -> int | None:
    """Where the first word after Codex's own options sits, or None at an option this reading does not know or one
    that takes several values, since its values cannot then be told from a subcommand."""
    position = 0

    while position < len(arguments) and _is_codex_option(arguments[position]):
        word = arguments[position]
        name, separator, _ = word.partition(VALUE_SEPARATOR)

        if name in CODEX_VALUE_OPTIONS:
            position += 1 if separator else 2
        elif _is_attached_short_value(word) or name in _CODEX_FLAG_OPTIONS or name in _CODEX_HELP_OPTIONS:
            position += 1
        else:
            return None
    return min(position, len(arguments))


def _is_attached_short_value(word: str) -> bool:
    """A short option with its value joined to it, as clap reads `-ca=b` as `-c a=b`."""
    return not word.startswith(_LONG_OPTION_PREFIX) and len(word) > 2 and word[:2] in CODEX_VALUE_OPTIONS


def _is_codex_option(word: str) -> bool:
    return word.startswith(OPTION_PREFIX) and word not in (OPTION_PREFIX, OPTION_END)


def _is_plain_codex_command(options: list[str], command: list[str]) -> bool:
    """Help or version alone, a subcommand that manages Codex, `debug` showing its catalog or prompt, or help for any
    other subcommand but `sandbox`, whose later words are a command it runs, so their help is that command's."""
    subcommand = command[0] if command else ""
    rest = command[1:]
    shown = rest[: rest.index(OPTION_END)] if OPTION_END in rest else rest
    asks_help = any(word in _CODEX_HELP_OPTIONS for word in options)

    if asks_help or subcommand in _CODEX_PLAIN_SUBCOMMANDS:
        return True
    elif subcommand == _CODEX_DEBUG:
        return (rest[:1] != [] and rest[0] in _CODEX_PLAIN_DEBUG_COMMANDS) or any(
            word in _CODEX_HELP_OPTIONS for word in shown
        )
    elif subcommand == _CODEX_SANDBOX:
        return rest != [] and all(word in _CODEX_HELP_OPTIONS for word in rest)
    elif subcommand and subcommand != OPTION_END:
        return any(word in _CODEX_HELP_OPTIONS for word in shown)
    else:
        return False


def list_assigned_names(call: CommandCall) -> list[str]:
    """The variables a call sets, before its program, through `export` and its kin, or in the shell through math,
    a `${name:=value}`, or a zsh builtin (plan-command-reading-tighten, 2026-12-27)."""
    exported = (
        [word.split(VALUE_SEPARATOR, 1)[0] for word in list_operands(call)]
        if read_program(call) in _EXPORT_PROGRAMS
        else []
    )

    return [*(name for name, _ in call.assignments), *exported, *sorted(call.shell_changes)]


def is_uncertain_call(call: CommandCall) -> bool:
    """Whether a call that may write hides where: a word only known when it runs, or a folder the hook cannot see. An
    Orca call that writes no folder hides at most a value Orca passes on, such as a message body read from a file
    with `$(cat …)`, so the paths elsewhere in its line are no use of their folders (2026-12-11)."""
    may_write = bool(call.write_targets) or not (is_reading_call(call) or writes_no_folder(call))
    moves_git = any(name in _GIT_LOCATION_VARIABLES for name, _ in call.assignments)

    hides_place = call.hides_words or call.unknown_arguments or call.runs_unread_code or call.cwd is None

    return may_write and (hides_place or moves_git)


def list_unseen_write_places(call: CommandCall) -> list[str]:
    """Where a call may change files the line does not name, each as a path whose part known only when it runs is
    `DYNAMIC_PLACEHOLDER`: anywhere in its folder for a program that writes what its words name when `xargs` adds
    words after them, under each folder find starts from when it removes what it finds, and there too for a command
    `find -exec` runs that writes a file known only when it runs (follow-up of 2026-12-17: `echo README.md | xargs rm`
    and `find . -delete` passed in a read-only original checkout; review of the plan, 2026-12-28)."""
    program = read_embedded_tool(call.argv[0], call.assignments) if call.argv else ""
    program = program or call.read_program_name()
    writes_added = call.appends_words and _may_write_added_words(call, program)
    removes_found = program in FIND_PROGRAMS and _removes_found_files(call.argv[1:])
    added = [DYNAMIC_PLACEHOLDER] if writes_added else []
    found = call.list_found_places() if removes_found else []
    under = list(call.found_under) if _may_write_found_files(call, program, writes_added or removes_found) else []

    return [*added, *found, *under]


def _may_write_added_words(call: CommandCall, program: str) -> bool:
    """Whether words added after a call's own may make it write: as expressions to find, and to Git or a program that
    writes what its words name unless its last word `--` keeps them from being options, which a word before it that
    may be an option needing a value can take as that value instead (`git log -S --`, `perl -I --`), and two more
    words, such as a script and a file for `sed -i '' --`, write nothing (review of the code, 2026-12-28)."""
    added = [*call.argv, *_ADDED_WORDS]
    probe = dataclasses.replace(call, argv=added, appends_words=False, unknown_arguments=False)
    ends_options = len(call.argv) > 2 and call.argv[-1] == OPTION_END and not call.argv[-2].startswith(OPTION_PREFIX)

    if program in FIND_PROGRAMS:
        return True
    elif program in GIT_EXECUTABLES:
        return not (ends_options and is_reading_call(probe))
    elif program in _WORD_JUDGED_WRITERS:
        return not ends_options or any(word in probe.list_changed_files() for word in _ADDED_WORDS)
    else:
        return False


def _may_write_found_files(call: CommandCall, program: str, writes_unseen: bool) -> bool:
    """Whether a command `find` runs for the files it finds may write them, or files beside them when `-execdir` runs
    it in their folders: a name it writes with no folder of its own before its part known only when it runs, unlike
    `cp "$1" "/tmp/backup/$1"`, a Git call that is not only reading with such a word or there, or words or found files
    it writes unseen (review of the code, 2026-12-28)."""
    changed = [path for path in call.list_changed_files() if is_relative_path(path)]
    names_found = any(map(call.is_dynamic_text, changed)) or (call.runs_in_found_folders and bool(changed))
    uses_found = call.runs_in_found_folders or bool(call.dynamic_words)
    git_writes = program in GIT_EXECUTABLES and uses_found and not is_reading_call(call)

    return bool(call.found_under) and (writes_unseen or names_found or git_writes)


def _removes_found_files(words: Sequence[str]) -> bool:
    expression = words[read_find_words(words).expression_start :]

    return not FIND_REMOVING_ACTIONS.isdisjoint(expression)


def _is_program_running_variable(name: str) -> bool:
    return name in _PROGRAM_RUNNING_VARIABLES or name.startswith(_GIT_CONFIG_VARIABLE_PREFIX)


def list_trashed_caches(call: CommandCall) -> list[str] | None:
    """The paths a call moves to the Trash when each is a cache that tools make again on their own, a path with a part
    in _CACHE_NAMES once `..` and links are resolved, and the call writes nothing else; None for any other call, one
    whose words are known only when it runs, and one that deletes for good, such as `rm`, since the decision answered
    a dialog about the Trash and permanent deletion stays the user's (decision 2026-12-06: "그런건 알아서 하면되는거
    아닌가?"; review, 2026-12-07). Whether Git tracks a file there is the caller's check, since a repository may keep
    such a file."""
    operands = _list_trash_operands(call)
    paths = [join_cwd(call, operand) for operand in operands or []]
    writes_more = bool(call.write_targets or call.dynamic_write_targets or call.dynamic_words)
    is_cache_only = bool(paths) and not writes_more and not is_uncertain_call(call) and all(map(_is_cache_path, paths))

    return paths if is_cache_only else None


def _is_cache_path(path: str) -> bool:
    """Whether a path is or lies in a cache, judged as written and with its links resolved before any `..` after them,
    so a link named like a cache, or one inside a cache followed by `..`, cannot stand for another folder."""
    normal = os.path.normpath(path)
    forms = (normal, os.path.realpath(path))

    return not is_unplaced_path(normal) and all(_CACHE_NAMES & set(Path(form).parts) for form in forms)


def _list_trash_operands(call: CommandCall) -> list[str] | None:
    """The operands of `trash`, `trash-put`, and `gio trash`, every word after `--` included, when every option only
    changes how they move what they name; None for another program and for an option such as `--trash-dir`, which
    picks where the files go, `trash -e`, which empties the Trash, or `gio trash --empty`."""
    program = read_program(call)
    is_gio_trash = program == _GIO_PROGRAM and call.argv[1:2] == [_GIO_TRASH_ACTION]
    arguments = call.argv[2:] if is_gio_trash else call.argv[1:]
    end = arguments.index(OPTION_END) if OPTION_END in arguments else len(arguments)
    options = {option for word in arguments[:end] if word.startswith(OPTION_PREFIX) for option in _split_switches(word)}
    operands = [word for word in arguments[:end] if not word.startswith(OPTION_PREFIX)] + arguments[end + 1 :]
    allowed = _GIO_TRASH_OPTIONS if is_gio_trash else _TRASH_OPTIONS
    is_known = (is_gio_trash or program in _CACHE_TRASHING_PROGRAMS) and options <= allowed

    return operands if is_known else None


def _split_switches(word: str) -> list[str]:
    """A cluster of one-letter switches, such as `-rv`, as the switches it holds; a long option stays whole."""
    if word.startswith(_LONG_OPTION_PREFIX) or len(word) <= _SINGLE_SWITCH_LENGTH:
        return [word]
    else:
        return [f"{OPTION_PREFIX}{letter}" for letter in word[1:]]


def is_unplaced_path(path: str) -> bool:
    """Whether a joined path is a folder only the run decides or lies inside one."""
    return path == RUN_TIME_FOLDER or path.startswith(RUN_TIME_PREFIX)


def is_distinctive_end(parts: Sequence[str], index: int) -> bool:
    """Whether a path's parts from `index` on tell it apart: two at least, or one naming a dot file or folder, since a
    lone plain word such as `user`, `git`, or `config` is an ordinary argument too (frozen replay, 2026-11-30)."""
    return len(parts) - index > 1 or parts[index].startswith(_HIDDEN_NAME_PREFIX)


def names_action(call: CommandCall, action: tuple[str, ...]) -> bool:
    """Whether the call runs the action's program with the action's other words in a row among its operands, so
    options before them do not hide them."""
    operands = list_operands(call)
    size = len(action) - 1

    return read_program(call) == action[0] and any(
        tuple(operands[index : index + size]) == action[1:] for index in range(len(operands) - size + 1)
    )


def may_trust_gh_help(call: CommandCall, calls: Sequence[CommandCall]) -> bool:
    """Whether what gh finds under an unknown word, and the account and settings `gh event listen` would use, can be
    read before the line runs: the call starts the gh this computer installed, runs here, and no call of its line sets
    a variable in any way the parser records (`export`, `printf -v`, `for`, `${name:=…}`), writes a file, runs code
    the guard cannot read, or does more than read, since any of them may point gh at other settings or add the alias
    or extension the word names before gh looks (plan reviews 2026-12-17: `XDG_DATA_HOME=… gh x --help`,
    `printf -v HOME … && gh x --help`, `/tmp/gh x --help`, `cp … gh/extensions/gh-x … && gh x --help`,
    `ssh host 'gh x --help'`)."""
    others = [other for other in calls if other is not call]
    is_installed_gh = call.read_installed_name() in GH_EXECUTABLES

    return (
        is_installed_gh
        and not is_remote(call)
        and all(_leaves_line_unchanged(item) for item in calls)
        and all(is_reading_call(other) for other in others)
    )


@dataclass(frozen=True)
class GhLine:
    """What a line does to the gh calls in it, for both guards: may change the repository gh picks
    (`moves_gh_repository`), the account, token, or settings gh uses (`moves_gh_account`), or a program gh or the
    Git it starts may run (`sets_gh_program`), and whether every call leaves a quoted here-document's
    text a lone `cat` prints as the line's own (`trusts_literal_text`, `_keeps_literal_text`)."""

    moves_repository: bool
    moves_account: bool
    sets_program: bool
    trusts_literal_text: bool

    def changes_gh(self) -> bool:
        """Whether gh may run as another account or run another program, so an own-repository write asks."""
        return self.moves_account or self.sets_program


def read_gh_line(calls: Sequence[CommandCall]) -> GhLine:
    return GhLine(
        moves_gh_repository(calls),
        moves_gh_account(calls),
        any(map(sets_gh_program, calls)),
        all(map(_keeps_literal_text, calls)),
    )


def _keeps_literal_text(call: CommandCall) -> bool:
    """Whether a call leaves what a `$(cat <<'EOF' … EOF)` runs as the parser reads it: gh, a `cat` of the search
    path or a system folder with no other word, assignment, file redirection, hidden input, or code the parser cannot
    read, `head` or `tail` with words the line writes, which read gh's output, or `cd` to one folder that exists,
    written from `/`, as in `cd <folder> && gh pr comment 5 -b "$(cat <<'EOF' … EOF)" | tail -1`, the form of both
    comments that asked after #196 (30-day replay, 2026-12-23). The parser reads no other `cd` as the shell does
    (zsh's two words, `--`, `~-`, `CDPATH`), and a `cd` that fails leaves gh in the folder the line started in,
    so the own-repository check would read another folder (review of the code, 2026-12-23). Any other call may
    redefine `cat` or change where it is found before the substitution runs, in forms the parser does not read as
    such, as zsh's `path[1]=…`, so a quoted here-document's text counts as the line's own only on a line of these
    calls (review of the plan, 2026-12-23)."""
    program = read_program(call)
    is_plain = not (
        call.dynamic_name or call.assignments or call.write_targets or call.input_files or call.runs_unread_code
    )
    is_lone_cat = (
        call.argv == [program] or (len(call.argv) == 1 and os.path.dirname(call.argv[0]) in SYSTEM_PROGRAM_FOLDERS)
    ) and (program == LITERAL_TEXT_PROGRAM and not call.hides_stdin)
    is_written_plainly = call.argv[:1] == [program] and not call.dynamic_words
    is_reader = is_written_plainly and program in _GH_OUTPUT_READERS
    is_folder_change = (
        is_written_plainly and program == _FOLDER_CHANGE_PROGRAM and _names_existing_folder(call.argv[1:])
    )

    return is_plain and (program.casefold() in GH_EXECUTABLES or is_lone_cat or is_reader or is_folder_change)


def _names_existing_folder(operands: list[str]) -> bool:
    """One folder written from `/`, which `cd` takes as it stands, as no `CDPATH` or folder stack applies."""
    return len(operands) == 1 and os.path.isabs(operands[0]) and os.path.isdir(operands[0])


def sets_gh_program(call: CommandCall) -> bool:
    """Whether a call sets, on itself or earlier in the line, a variable that names a program gh may run (its editor,
    browser, or pager, gh 2.107.0 `gh help environment`) or that changes which program runs or what it loads: `PATH`,
    `GH_PATH`, Git's program variables for the Git gh starts, and the loader's library variables (check of the pull
    request, 2026-12-22, after `GH_EDITOR=… gh pr comment 5 -e` passed)."""
    set_names = call.list_set_variables()
    names_program = any(map(_is_program_running_variable, set_names))

    return names_program or not set_names.isdisjoint(_GH_PROGRAM_VARIABLES) or _binds_program_running_variable(call)


def moves_gh_account(calls: Sequence[CommandCall]) -> bool:
    """Whether a call of the line may change the account, token, or settings gh uses: `GH_CONFIG_DIR`,
    `XDG_CONFIG_HOME`, `HOME`, or a GitHub token variable set in any way the parser records, a package runner's
    outer assignment included, or a write, copy, or move of gh's `config.yml` or `hosts.yml`. The guards read the
    signed-in account from their own settings, so such a line's own-repository writes ask (review of the code,
    2026-12-22, after `GH_TOKEN=… uv run gh pr ready 5` passed)."""
    return any(
        any(is_variable_change(call, name) for name in GH_ACCOUNT_VARIABLES)
        or any(is_gh_settings_file(path) for path in call.list_changed_files())
        for call in calls
    )


def may_change_repositories(calls: Sequence[CommandCall], folders: Sequence[str | None]) -> bool:
    """Whether a call of the line may make, replace, or move the repository Git finds from these folders, or change its
    remotes or the settings Git reads them with: a repository maker, a remote or address change, a variable that
    points Git elsewhere, or a write, removal, or unpacker that reaches a folder, a folder above it, or a `.git`
    folder, or whose places the parser cannot list (review of the code, 2026-12-29, after a removal of `.git/HEAD`
    let Git find an outer repository)."""
    return any(_changes_repositories(call) or _may_fill_folders(call, list(folders)) for call in calls)


def moves_gh_repository(calls: Sequence[CommandCall]) -> bool:
    """Whether a call of the line may change which repository gh picks for another: `GH_REPO` or `GH_HOST` set in any
    way the parser records, or `gh repo set-default` (review of the code, 2026-12-17), or a call that may make a
    repository, change its remotes or the settings Git reads them with, or fill a gh call's folder, since the guard
    reads the remotes from the disk before the line runs, when `git clone … /tmp/r && cd /tmp/r` has not made them yet
    (second review of the code, 2026-12-22). Filling covers any write the parser places at a gh call's folder or a
    folder above it or inside a `.git` folder, and any unpacker or unread code, whose places it cannot list (check of
    the code, 2026-12-22, after `cp -R …/r /tmp/r && cd /tmp/r && gh pr comment …` passed)."""
    gh_folders = [call.cwd for call in calls if read_program(call).casefold() in GH_EXECUTABLES]

    return any(
        is_variable_change(call, GH_REPOSITORY_VARIABLE)
        or is_variable_change(call, GH_HOST_VARIABLE)
        or changes_gh_default_repository(call)
        for call in calls
    ) or may_change_repositories(calls, gh_folders)


def _may_write_unlisted(call: CommandCall) -> bool:
    """Whether a call may write files the parser does not list: any program but a known reader, a file command whose
    writes the parser lists, Git and gh, whose changes to repositories `_changes_repositories` reads, and the shell's
    commands that run nothing; `git apply` and `git am` write files a patch names, unless only checking it. A program
    counts by its name only as installed, since `./install` is a local script, and a call whose words are known only
    when it runs, as `xargs cp` gets them, may write anywhere (review of the code, 2026-12-27)."""
    written = call.argv[0] if call.argv else ""
    program = read_installed_program_name(written).casefold()
    git_command = parse_git_command(call.argv, call.cwd) if program else None
    is_git_patch = (
        git_command is not None
        and git_command.subcommand in _GIT_PATCH_APPLIERS
        and not (git_command.subcommand == _APPLY_SUBCOMMAND and _is_apply_summary(git_command.arguments))
    )
    hides_targets = call.dynamic_name or call.unknown_arguments or bool(call.uncounted_words)
    is_listed = not hides_targets and (
        program in LISTED_WRITERS
        or program in GH_EXECUTABLES
        or (git_command is not None and not is_git_patch)
        or written in _SILENT_SHELL_BUILTINS
        or call.argv == [_ENVIRONMENT_PRINTER]
    )

    return bool(call.argv) and not is_listed and not is_reading_call(call)


def _changes_repositories(call: CommandCall) -> bool:
    git_command = parse_git_command(call.argv, call.cwd)
    remote_words = git_command.arguments if git_command is not None else []
    action = [word for word in remote_words if not word.startswith(OPTION_PREFIX)][:1]
    submodule_action = action or [_GIT_SUBMODULE_DEFAULT_ACTION]
    is_gh = read_program(call).casefold() in GH_EXECUTABLES
    makes_with_gh = is_gh and any(
        word == _GH_REPOSITORY_GROUP and following in _GH_REPOSITORY_MAKERS
        for word, following in zip(call.argv[1:], call.argv[2:])
    )
    sets_remote_address = any(map(_REMOTE_ADDRESS_SETTING.match, call.argv[1:]))
    changes_with_git = git_command is not None and (
        git_command.subcommand in _GIT_REPOSITORY_MAKERS
        or (git_command.subcommand == _GIT_REMOTE_SUBCOMMAND and bool(set(action) & _GIT_REMOTE_CHANGES))
        or (git_command.subcommand == _GIT_SUBMODULE_SUBCOMMAND and not set(submodule_action) & _GIT_SUBMODULE_READINGS)
        or (git_command.subcommand == _CONFIG_SUBCOMMAND and _changes_repository_settings(git_command.arguments))
        or sets_remote_address
    )
    sets_folder = any(is_variable_change(call, name) for name in _GIT_REPOSITORY_VARIABLES)

    return makes_with_gh or changes_with_git or sets_folder


def _changes_repository_settings(arguments: list[str]) -> bool:
    """A `git config` write to a remote, a URL rewrite such as `url.<base>.insteadOf`, which Git applies to every
    remote address it reports, or an include, or an editor that may write any of them."""
    return any(
        change.name is None or _REPOSITORY_SETTING.fullmatch(change.name)
        for change in list_git_config_changes(arguments)
    )


def _may_fill_folders(call: CommandCall, folders: list[str | None]) -> bool:
    """Programs that may write where the parser lists no place, such as an archive's members, count in any use, since
    their places are unknown, and so does code the guard cannot read (checklist review, 2026-12-22), and every
    program whose writes the parser does not list, as `curl -o`, `git apply`, `npm install`, `make`, or a script
    do (follow-up of 2026-12-22, after `curl -o .git/config … && gh pr ready 5` passed the shell guard)."""
    if read_program(call).casefold() in _UNPLACED_WRITERS or call.runs_unread_code or _may_write_unlisted(call):
        return True
    else:
        places = [
            None if call.is_dynamic_text(place) else _join_place(call.cwd, place)
            for place in call.list_changed_files()
        ]

        return any(_reaches_folder(place, folder) for place in places for folder in folders)


def may_make_links(call: CommandCall) -> bool:
    """Whether a file command the parser lists may make or move a link, which may lead a later write on the line
    elsewhere before a hook can resolve it: a `cp` given any option, since `-R`, `-a`, `-P`, and `-l` copy or make
    links, an `mv` whose source is a folder or a link, or lies where the line alone knows, `ditto`, and every listed
    command but those known to make none (`LINKLESS_WRITERS`), so a command added to the list counts until judged
    (reviews of the code, 2026-12-30). Other programs are the caller's to judge, as readers and unlisted writers."""
    program = call.read_installed_name()
    arguments = call.argv[1:]
    words = [argument for argument in arguments if not argument.startswith(OPTION_PREFIX)]

    if program == _COPY_PROGRAM:
        return len(words) < len(arguments)
    elif program == MOVE_PROGRAM:
        return any(_may_hold_links(_join_place(call.cwd, word)) for word in words[:-1])
    else:
        return program == _FOLDER_MERGING_PROGRAM or (program in LISTED_WRITERS and program not in LINKLESS_WRITERS)


def _may_hold_links(place: str | None) -> bool:
    return place is None or os.path.islink(place) or os.path.isdir(place)


def _join_place(cwd: str | None, place: str) -> str | None:
    """A written place as an absolute path, `~` expanded as the shell does, so it matches a later `cd ~/r`; None when
    it is relative to a folder known only when the line runs. It keeps any `..` as written, since after a link it
    leads from the link's target, which only resolving the links first shows, as `r/../HEAD` with `r` a link to
    `.git/refs` (review of the code, 2026-12-30)."""
    expanded = os.path.expanduser(place)

    if cwd is None and not os.path.isabs(expanded):
        return None
    else:
        return os.path.join(cwd or os.sep, expanded)


def _reaches_folder(place: str | None, folder: str | None) -> bool:
    """Whether a written place may change the repository Git finds from a folder: an unknown one, or one that, as
    written or with links resolved, reaches it (`_is_place_over`), since a link made earlier may lead a write into a
    Git folder or above the folder under another name, and a `..` after a link leads from its target (reviews of the
    code, 2026-12-30)."""
    if place is None or folder is None:
        return True
    else:
        places = (os.path.normpath(place), os.path.realpath(place))
        folders = (os.path.normpath(folder), os.path.realpath(folder))

        return any(_is_place_over(place_path, folder_path) for place_path in places for folder_path in folders)


def _is_place_over(place: str, folder: str) -> bool:
    """Whether a place is inside a `.git` folder, or is the folder itself or one above it, which a copy, move, or link
    may replace whole. Both are compared without case, since this Mac's disks ignore it, and both are normalized, so
    only a root `/` ends with a separator."""
    folder_key = folder.casefold()
    place_key = place.casefold()

    return (
        _GIT_FOLDER_NAME in Path(place_key).parts
        or folder_key == place_key
        or folder_key.startswith(place_key.rstrip(os.sep) + os.sep)
    )


def _leaves_line_unchanged(call: CommandCall) -> bool:
    """No variable set, file written, or code run that the guard cannot read, and no word known only when the line
    runs, since an expansion such as zsh's `${HOME::=…}` sets a variable the parser does not record."""
    sets_variables = bool(list_assigned_names(call)) or bool(call.line_variables - {LAST_ARGUMENT_NAME})
    knows_every_word = call.knows_every_word()

    return knows_every_word and not sets_variables and not call.list_written_files() and not call.runs_unread_code


def may_move_git_subcommand(call: CommandCall) -> bool:
    """Whether a word before a git call's subcommand, such as the value of `-C`, `-c`, or `--work-tree`, may stand
    for several words or none, as zsh's `${(s: :)x}` or `$^x` and bash's unquoted `$r` may, so the subcommand
    stands where the guard cannot tell (check of the code, 2026-12-22, after `git -C "${(z)x}"` with
    `x='. commit -m m'` passed). The callers refuse it only when no subcommand is written, so a loop such as
    `for r in a b; do git -C $r push; done` or a glob in `git -c remote.origin.push=refs/heads/*:refs/heads/* push`
    asks rather than being refused; words after the subcommand do not count."""
    git_command = parse_git_command(call.argv, call.cwd)
    end = git_command.subcommand_index if git_command is not None else len(call.argv)
    is_git = bool(call.argv) and os.path.basename(call.argv[0]) in GIT_EXECUTABLES

    return is_git and any(0 < index < end for index in call.uncounted_words)


def is_remote(call: CommandCall) -> bool:
    return any(part.startswith(REMOTE_ORIGIN_PREFIX) for part in call.origin.split(ORIGIN_SEPARATOR))


def is_short_option(argument: str) -> bool:
    return len(argument) > 1 and argument.startswith(OPTION_PREFIX) and not argument.startswith(_LONG_OPTION_PREFIX)


def list_operands(call: CommandCall) -> list[str]:
    return [argument for argument in call.argv[1:] if not argument.startswith(OPTION_PREFIX)]


def read_program(call: CommandCall) -> str:
    return os.path.basename(call.argv[0]) if call.argv else ""


def join_cwd(call: CommandCall, path: str) -> str:
    return join_folder(call.cwd, path)


def join_folder(folder: str | None, path: str) -> str:
    """A relative path in a folder only the run decides, after `cd "$X"` or on another machine, lands in a folder that
    holds nothing, so no check reads or places it as a file of the hook's own folder, which once stood in and made the
    same command pass or ask by where the guard ran (frozen replay, 2026-11-30); a step up cancels the written part
    before it, and one out of that folder leads somewhere unknown again, so it stays inside (review of the code,
    2026-11-30)."""
    expanded = os.path.expanduser(path)

    if not folder and not os.path.isabs(expanded):
        parts = Path(os.path.normpath(expanded)).parts
        start = next((index for index, part in enumerate(parts) if part != _PARENT_FOLDER), len(parts))

        return os.path.join(RUN_TIME_FOLDER, *parts[start:])
    elif folder:
        return os.path.join(folder, expanded)
    else:
        return expanded


def is_hidden(word: str) -> bool:
    """A word only known when the command runs: the parser keeps a variable it cannot set as `$NAME` and a command
    it cannot follow as `${...}`."""
    return _SHELL_EXPANSION_START in word


def read_interpreter(call: CommandCall) -> str:
    """The program's name, an interpreter's without its version, as `python3.11` runs Python."""
    return normalize_interpreter(read_program(call))


def normalize_interpreter(name: str) -> str:
    match = _VERSIONED_INTERPRETER_PATTERN.fullmatch(name)
    base = match.group(1) if match else name

    return _INTERPRETER_ALIASES.get(base, base)


def list_code_strings(call: CommandCall) -> list[str]:
    """The string literals in the code an interpreter gets inline, which the secret guard reads as paths and the Codex
    check as command texts the code may hand a shell."""
    return [match.group(2) for match in _CODE_STRING_PATTERN.finditer(read_inline_code(call))]


def read_inline_code(call: CommandCall) -> str:
    """The code an interpreter other than a shell gets inline: the value of `-c`, `-e`, and their kin, attached or
    as the next word, `--eval=`, `deno eval`, and text fed to its input; the shell parser reads a shell's own
    (review of the code, 2026-11-30)."""
    program = read_interpreter(call)
    letters = INLINE_CODE_LETTERS.get(program, frozenset())
    arguments = call.argv[1:]
    values = [_read_code_value(arguments, index, letters) for index in range(len(arguments))]
    evaluated = arguments[1:2] if program == _DENO_PROGRAM and arguments[:1] == [_DENO_EVAL_ACTION] else []

    return (
        LINE_BREAK.join([*filter(None, values), *evaluated, *call.stdin_texts]) if program in CODE_INTERPRETERS else ""
    )


def _read_code_value(arguments: Sequence[str], index: int, letters: frozenset[str]) -> str:
    """The code the word at `index` gives: the rest of a short option group after a code letter unless only option
    letters follow, else the next word; the value after `--eval=`; "" for any other word."""
    word = arguments[index]
    following = arguments[index + 1] if index + 1 < len(arguments) else ""
    name, separator, value = word.partition(VALUE_SEPARATOR)
    group = word[1:] if is_short_option(word) else ""
    position = next((place for place, letter in enumerate(group) if letter in letters), len(group))
    rest = group[position + 1 :]

    if name in INLINE_CODE_LONG_OPTIONS:
        return value if separator else following
    elif position == len(group):
        return ""
    elif rest and not set(rest) <= letters:
        return rest
    else:
        return following
