"""Expand a shell command line into the simple commands it would run.

PreToolUse hooks use this to see through quoting, chaining, command
substitution, here-documents, shell aliases and functions, wrappers
such as sudo or env, and commands handed to another shell (sh -c,
eval, source, shell scripts, git aliases). Expansion is conservative:
a construct that cannot be resolved still yields every command it
might run, and ExpansionLimitError is raised instead of giving up
silently when the expansion grows too deep.
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import itertools
import json
import os
import re
import shlex
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional


GitAliasReader = Callable[[Optional[str], str], Optional[str]]
GhAliasReader = Callable[[str], Optional[str]]
TextFileReader = Callable[[str], Optional[str]]

VARIABLE_MARK = "\x00"
UNKNOWN_MARK = "\x01"
TEMP_FILE_MARK = "\x02"
SPLIT_VARIABLE_MARK = "\x03"
FIELD_BREAK = "\x04"
DYNAMIC_PART_MARK = "\x05"
DYNAMIC_PLACEHOLDER = "${...}"
UNKNOWN_TEXT_START = "$"
HEREDOC_SUBSTITUTION_STARTS = ("$(", "`")
VARIABLE_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
LOOP_KEYWORDS = frozenset({"for", "select"})
CURRENT_SHELL_PIPE_SHELLS = frozenset({"zsh", "ksh"})
GETOPTS_NAME = "getopts"
PRINTF_NAME = "printf"
VARIABLE_NAME_OPTIONS = frozenset({"-v", "-a"})
READER_OPTIONS_WITH_VALUE = {
    "read": frozenset({"-a", "-d", "-i", "-n", "-N", "-p", "-t", "-u"}),
    "mapfile": frozenset({"-C", "-c", "-d", "-n", "-O", "-s", "-u"}),
    "readarray": frozenset({"-C", "-c", "-d", "-n", "-O", "-s", "-u"}),
}
MAX_EXPANSION_DEPTH = 12
MAX_EXPANDED_COMMANDS = 4000
MAX_SCRIPT_BYTES = 256 * 1024
GIT_TIMEOUT_SECONDS = 3
SNAPSHOT_DIRECTORY_NAME = "shell-snapshots"
SNAPSHOT_FILE_PATTERN = "snapshot-*.sh"
SNAPSHOT_LIMIT = 5
_SUBSHELL_NUMBERS = itertools.count(1)
WORD_BREAK_CHARACTERS = frozenset(" \t\n;&|()")
OPERATORS = (";;&", ";;", ";&", "&&", "||", "|&", "|", "&", ";")
PIPE_OPERATORS = frozenset({"|", "|&"})
REDIRECTION_PATTERN = re.compile(r"&>>|&>|\d*(?:<<<|<<-|<<|<>|<&|>&|>>|>\||<|>)")
HEREDOC_OPERATORS = frozenset({"<<", "<<-"})
FILE_WRITE_OPERATORS = frozenset({">", ">>", ">|", "&>", "&>>", "<>", ">&"})
FILE_READ_OPERATORS = frozenset({"<", "<>"})
DUPLICATION_OPERATOR = ">&"
DUPLICATION_TARGET_PATTERN = re.compile(r"\d+-?|-")
NULL_DEVICE_TARGETS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr"})
HERE_STRING_OPERATOR = "<<<"
NAME_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
SPECIAL_PARAMETER_CHARACTERS = frozenset("0123456789@*#?$!-")
ASSIGNMENT_PATTERN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\+?=")
MARKED_VARIABLE_PATTERN = re.compile(f"([{VARIABLE_MARK}{SPLIT_VARIABLE_MARK}])([A-Za-z_][A-Za-z0-9_]*)\\1")
FIELD_SEPARATOR_PATTERN = re.compile(r"[ \t\n]+")
ANSI_C_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "E": "\x1b",
    "f": "\f",
    "v": "\v",
    "\\": "\\",
    "'": "'",
    '"': '"',
    "?": "?",
}
ANSI_C_NUMERIC_ESCAPE_PATTERN = re.compile(r"x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{1,4})|U([0-9A-Fa-f]{1,8})|([0-7]{1,3})")
ALIAS_LINE_PATTERN = re.compile(r"^alias (?:-- )?([^=\s]+)=(.*)$")
FUNCTION_START_PATTERN = re.compile(
    r"^(?:function\s+([^\s()]+)\s*(?:\(\))?|([^\s()]+)\s*\(\))\s*(\{)?\s*$"
)
FUNCTION_END_PATTERN = re.compile(r"^\}\s*$")
SHELL_NAMES = frozenset({"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "fish"})
SHELL_OPTIONS_WITH_ARGUMENT = frozenset({"--rcfile", "--init-file"})
PYTHON_PATTERN = re.compile(r"^python(?:\d+(?:\.\d+)?)?(?:\.exe)?$")
_PYTHON_FLAG_PATTERN = re.compile(r"-[bBdEhiIOPqRsSuvVx]+")
GIT_EXECUTABLES = frozenset({"git", "git.exe", "hub"})
GIT_OPTIONS_WITH_ARGUMENT = frozenset({
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--config-env",
    "--super-prefix",
})
GIT_BUILTIN_COMMANDS = frozenset({
    "add", "am", "annotate", "apply", "archive", "bisect", "blame", "branch",
    "bugreport", "bundle", "cat-file", "check-attr", "check-ignore",
    "check-mailmap", "check-ref-format", "checkout", "checkout-index",
    "cherry", "cherry-pick", "citool", "clean", "clone", "column", "commit",
    "commit-graph", "commit-tree", "config", "count-objects", "credential",
    "describe", "diagnose", "diff", "diff-files", "diff-index", "diff-tree",
    "difftool", "fast-export", "fast-import", "fetch", "fetch-pack",
    "filter-branch", "fmt-merge-msg", "for-each-ref", "for-each-repo",
    "format-patch", "fsck", "gc", "get-tar-commit-id", "grep", "gui",
    "hash-object", "help", "hook", "index-pack", "init", "instaweb",
    "interpret-trailers", "log", "ls-files", "ls-remote", "ls-tree",
    "mailinfo", "mailsplit", "maintenance", "merge", "merge-base",
    "merge-file", "merge-index", "merge-tree", "mergetool", "mktag", "mktree",
    "multi-pack-index", "mv", "name-rev", "notes", "pack-objects",
    "pack-refs", "patch-id", "prune", "prune-packed", "pull", "push",
    "range-diff", "read-tree", "rebase", "receive-pack", "reflog", "remote",
    "repack", "replace", "replay", "request-pull", "rerere", "reset",
    "restore", "rev-list", "rev-parse", "revert", "rm", "send-email",
    "send-pack", "shortlog", "show", "show-branch", "show-index", "show-ref",
    "sparse-checkout", "stage", "stash", "status", "stripspace", "submodule",
    "switch", "symbolic-ref", "tag", "unpack-file", "unpack-objects",
    "update-index", "update-ref", "update-server-info", "upload-archive",
    "upload-pack", "var", "verify-commit", "verify-pack", "verify-tag",
    "version", "whatchanged", "worktree", "write-tree",
})
GIT_ALIAS_PREFIX = "git-alias:"
GIT_SUBMODULE_FOREACH_OPTIONS = frozenset({"--recursive", "-q", "--quiet"})
GIT_REBASE_EXEC_OPTIONS = frozenset({"-x", "--exec"})
RESERVED_LEADING_WORDS = frozenset({"if", "then", "elif", "else", "while", "until", "do", "!", "{", "coproc"})
RESERVED_CLOSING_WORDS = frozenset({"fi", "done", "esac", "}", "]]"})
FUNCTION_KEYWORDS = frozenset({"function"})
OPTION_END = "--"
SUDO_OPTIONS_WITH_ARGUMENT = frozenset({
    "-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U", "-r", "-t",
    "--user", "--group", "--host", "--prompt", "--close-from", "--chdir",
    "--chroot", "--role", "--type", "--other-user", "--command-timeout",
})
EXEC_NAME = "exec"
EXEC_PROGRAM_NAME_OPTION = "-a"
PROGRAM_NAME_VARIABLE = "ARGV0"
CLAUDE_CODE_LINK = "~/.local/bin/claude"
CLAUDE_CODE_VERSIONS = "~/.local/share/claude/versions"
EMBEDDED_TOOLS = {"bfs": "find", "ugrep": "ugrep"}
WRAPPER_OPTIONS_WITH_ARGUMENT = {
    "nohup": frozenset(),
    "builtin": frozenset(),
    "noglob": frozenset(),
    "nocorrect": frozenset(),
    "time": frozenset(),
    "unbuffer": frozenset(),
    "arch": frozenset(),
    "command": frozenset(),
    EXEC_NAME: frozenset({EXEC_PROGRAM_NAME_OPTION}),
    "nice": frozenset({"-n", "--adjustment"}),
    "caffeinate": frozenset({"-t", "-w"}),
    "stdbuf": frozenset({"-i", "-o", "-e"}),
    "ionice": frozenset({"-c", "-n", "-p"}),
    "xcrun": frozenset({"-sdk", "--sdk", "-toolchain", "--toolchain"}),
    "doas": frozenset({"-u", "-C"}),
    "sudo": SUDO_OPTIONS_WITH_ARGUMENT,
}
WRAPPER_DIRECTORY_OPTIONS = frozenset({"-D", "--chdir"})
COMMAND_LOOKUP_OPTIONS = frozenset({"-v", "-V"})
TIMEOUT_NAMES = frozenset({"timeout", "gtimeout"})
TIMEOUT_OPTIONS_WITH_ARGUMENT = frozenset({"-s", "--signal", "-k", "--kill-after"})
ENV_OPTIONS_WITH_ARGUMENT = frozenset({"-u", "--unset", "-P"})
ENV_DIRECTORY_OPTIONS = frozenset({"-C", "--chdir"})
ENV_SHORT_SPLIT_OPTION = "-S"
ENV_SPLIT_OPTIONS = frozenset({ENV_SHORT_SPLIT_OPTION, "--split-string"})
ENV_IGNORE_ENVIRONMENT = "-"
ENV_VARIABLE_START = "${"
ENV_ALL_OPTIONS_WITH_ARGUMENT = ENV_OPTIONS_WITH_ARGUMENT | ENV_DIRECTORY_OPTIONS | ENV_SPLIT_OPTIONS
XARGS_OPTIONS_WITH_ARGUMENT = frozenset({
    "-I", "-J", "-n", "-P", "-L", "-d", "-s", "-E", "-a", "-R", "-S",
    "--max-args", "--max-procs", "--max-lines", "--delimiter",
    "--max-chars", "--eof", "--arg-file", "--replace",
})
XARGS_DEFAULT_COMMAND = "echo"
WATCH_OPTIONS_WITH_ARGUMENT = frozenset({"-n", "--interval", "-q", "--equexit"})
WATCH_EXEC_OPTIONS = frozenset({"-x", "--exec"})
FIND_EXEC_ACTIONS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
FIND_EXEC_TERMINATORS = frozenset({";", "+"})
CD_NAMES = frozenset({"cd", "pushd"})
MKTEMP_PATTERN = re.compile(r"\s*mktemp(?:\s+(?:-[dqu]+|-[dqu]*t\s+[\w.-]+))*\s*")
TEMP_DIRECTORY_VARIABLE = "TMPDIR"
DEFAULT_TEMP_DIRECTORY = "/tmp"
CD_PREVIOUS_DIRECTORY = "-"
EVAL_NAME = "eval"
SOURCE_NAMES = frozenset({"source", "."})
ALIAS_BUILTIN = "alias"
PIPE_TEXT_COMMANDS = frozenset({"echo", "printf"})
PIPE_FILE_COMMANDS = frozenset({"cat"})
SHEBANG = "#!"
ENV_NAME = "env"
ORIGIN_SEPARATOR = " > "
SCRIPT_ORIGIN_PREFIX = "script "
TEE_PROGRAM = "tee"
IN_PLACE_EDITORS = frozenset({"sed", "gsed", "perl"})
_IN_PLACE_SHORT_OPTION = "i"
_MACOS_SED_IN_PLACE_SHORT_OPTION = "I"
_GNU_SED_OPTIONS_WITH_VALUE = frozenset({"l"})
_SED_IN_PLACE_OPTION = "--in-place"
_SED_SCRIPT_OPTIONS = frozenset({"e", "f"})
_SED_LONG_SCRIPT_OPTIONS = frozenset({"--expression", "--file"})
_SED_LONG_OPTIONS = (
    "--debug",
    "--expression",
    "--file",
    "--follow-symlinks",
    "--help",
    _SED_IN_PLACE_OPTION,
    "--line-length",
    "--null-data",
    "--posix",
    "--quiet",
    "--regexp-extended",
    "--sandbox",
    "--separate",
    "--silent",
    "--unbuffered",
    "--version",
    "--zero-terminated",
)
LONG_OPTION_PREFIX = "--"
_SED_BACKUP_SUFFIX_PREFIX = "."
_PERL_PROGRAM = "perl"
_PERL_PROGRAM_OPTIONS = frozenset({"e", "E"})
_PERL_OPTIONS_WITH_ARGUMENT = _PERL_PROGRAM_OPTIONS | frozenset({"I", "M", "m"})
_OPTION_VALUE_SEPARATOR = "="
OPTION_PREFIX = "-"
PWD_VARIABLE = "PWD"
OLDPWD_VARIABLE = "OLDPWD"
SHELL_ALIAS_MARK = "!"
GIT_CONFIG_SUBCOMMAND = "config"
GIT_ALIAS_SECTION = "alias."
_GIT_CONFIG_OPTIONS_WITH_VALUE = frozenset({"-f", "--file", "--blob", "--type", "--default", "--comment", "--value"})
_GIT_CONFIG_SUBCOMMANDS = frozenset({"get", "list", "set", "unset", "edit", "rename-section", "remove-section"})
_GIT_CONFIG_READING_ACTIONS = frozenset({
    "get",
    "list",
    "--get",
    "--get-all",
    "--get-regexp",
    "--get-urlmatch",
    "--get-color",
    "--get-colorbool",
    "--list",
    "-l",
})
_GIT_CONFIG_EDIT_ACTIONS = frozenset({"edit", "--edit", "-e"})
_GIT_CONFIG_SECTION_ACTIONS = frozenset({"rename-section", "remove-section", "--rename-section", "--remove-section"})
_GIT_CONFIG_UNSET_ACTIONS = frozenset({"unset", "--unset", "--unset-all"})
_GIT_CONFIG_ACTIONS = (
    _GIT_CONFIG_READING_ACTIONS | _GIT_CONFIG_EDIT_ACTIONS | _GIT_CONFIG_SECTION_ACTIONS | _GIT_CONFIG_UNSET_ACTIONS
)
GH_EXECUTABLES = frozenset({"gh", "gh.exe"})
GH_ALIAS_PREFIX = "gh-alias:"
GH_ALIAS_COMMAND = "alias"
GH_ALIAS_SET = "set"
GH_ALIAS_SHELL_OPTIONS = frozenset({"-s", "--shell"})
GH_STANDARD_INPUT = "-"
GH_REPOSITORY_OPTIONS = frozenset({"-R", "--repo"})
GH_OPTION_VALUE_SEPARATOR = "="
GH_HELP_COMMAND = "help"
GH_HELP_OPTION = "--help"
GH_HELP_VALUE_PREFIX = GH_HELP_OPTION + GH_OPTION_VALUE_SEPARATOR
GH_SWITCH_OPTIONS = frozenset({GH_HELP_OPTION})
GH_TOP_SWITCH_OPTIONS = frozenset({GH_HELP_OPTION, "--version"})
GH_HELP_TOPICS = frozenset({"environment", "exit-codes", "formatting", "mintty", "reference", "telemetry"})
GH_FORWARDING_COMMANDS = frozenset({("copilot",), ("extension", "exec")})
GH_COMMAND_PATH_LENGTH = 2
GH_SHORT_OPTION_LENGTH = 2
GH_OPTION_STEPS = (1, 2)
GH_LITERAL_BLOCK = "|"
GH_ALIAS_READ_FAILURE = "gh의 별칭 목록을 읽지 못해 이 gh 명령이 무엇을 하는지 알 수 없습니다."
GH_ALIAS_LIST_COMMAND = ["gh", "alias", "list"]
GH_CONFIG_VARIABLES = ("GH_CONFIG_DIR", "XDG_CONFIG_HOME", "HOME")
GH_TIMEOUT_SECONDS = 5
GH_ALIAS_LINE_PATTERN = re.compile(r"^([^\s:#][^:]*):(?:\s+(.*))?$")
GH_BLOCK_INDICATORS = ("|", ">")
GH_SINGLE_QUOTE = "'"
GH_DOUBLE_QUOTE = '"'
GH_BUILTIN_COMMANDS = frozenset({
    "agent-task",
    "alias",
    "api",
    "attestation",
    "auth",
    "browse",
    "cache",
    "codespace",
    "completion",
    "config",
    "copilot",
    "discussion",
    "extension",
    "gist",
    "gpg-key",
    "help",
    "issue",
    "label",
    "licenses",
    "org",
    "pr",
    "preview",
    "project",
    "release",
    "repo",
    "ruleset",
    "run",
    "search",
    "secret",
    "skill",
    "ssh-key",
    "status",
    "variable",
    "version",
    "workflow",
})
GH_COMMAND_ALIASES = {
    "agent": "agent-task",
    "agent-tasks": "agent-task",
    "agents": "agent-task",
    "at": "attestation",
    "cs": "codespace",
    "ext": "extension",
    "extensions": "extension",
    "rs": "ruleset",
    "skills": "skill",
}
GH_SUBCOMMANDS: dict[tuple[str, ...], frozenset[str]] = {
    ("agent-task",): frozenset({"create", "list", "view"}),
    ("alias",): frozenset({"delete", "import", "list", "ls", "set"}),
    ("attestation",): frozenset({"download", "trusted-root", "verify"}),
    ("auth",): frozenset({"login", "logout", "refresh", "setup-git", "status", "switch", "token"}),
    ("cache",): frozenset({"delete", "list", "ls"}),
    ("codespace",): frozenset(
        {
            "code",
            "cp",
            "create",
            "delete",
            "edit",
            "jupyter",
            "list",
            "logs",
            "ls",
            "ports",
            "rebuild",
            "ssh",
            "stop",
            "view",
        }
    ),
    ("codespace", "ports"): frozenset({"forward", "visibility"}),
    ("config",): frozenset({"clear-cache", "get", "list", "ls", "set"}),
    ("discussion",): frozenset({"comment", "create", "edit", "list", "ls", "view"}),
    ("extension",): frozenset(
        {"browse", "create", "exec", "install", "list", "ls", "remove", "search", "uninstall", "upgrade"}
    ),
    ("gist",): frozenset({"clone", "create", "delete", "edit", "list", "ls", "new", "rename", "view"}),
    ("gpg-key",): frozenset({"add", "delete", "list", "ls"}),
    ("issue",): frozenset(
        {
            "artifact",
            "close",
            "comment",
            "create",
            "delete",
            "develop",
            "edit",
            "list",
            "lock",
            "ls",
            "new",
            "pin",
            "reopen",
            "status",
            "transfer",
            "unlock",
            "unpin",
            "view",
        }
    ),
    ("issue", "artifact"): frozenset({"create", "delete", "download", "edit", "list", "ls", "new", "view"}),
    ("label",): frozenset({"clone", "create", "delete", "edit", "list", "ls"}),
    ("org",): frozenset({"list", "ls"}),
    ("pr",): frozenset(
        {
            "checkout",
            "checks",
            "close",
            "co",
            "comment",
            "create",
            "diff",
            "edit",
            "list",
            "lock",
            "ls",
            "merge",
            "new",
            "ready",
            "reopen",
            "revert",
            "review",
            "status",
            "unlock",
            "update-branch",
            "view",
        }
    ),
    ("preview",): frozenset({"prompter"}),
    ("project",): frozenset(
        {
            "close",
            "copy",
            "create",
            "delete",
            "edit",
            "field-create",
            "field-delete",
            "field-list",
            "item-add",
            "item-archive",
            "item-create",
            "item-delete",
            "item-edit",
            "item-list",
            "link",
            "list",
            "ls",
            "mark-template",
            "unlink",
            "view",
        }
    ),
    ("release",): frozenset(
        {
            "create",
            "delete",
            "delete-asset",
            "download",
            "edit",
            "list",
            "ls",
            "new",
            "upload",
            "verify",
            "verify-asset",
            "view",
        }
    ),
    ("repo",): frozenset(
        {
            "archive",
            "autolink",
            "clone",
            "create",
            "delete",
            "deploy-key",
            "edit",
            "fork",
            "gitignore",
            "license",
            "list",
            "ls",
            "new",
            "read-dir",
            "read-file",
            "rename",
            "set-default",
            "sync",
            "unarchive",
            "view",
        }
    ),
    ("repo", "autolink"): frozenset({"create", "delete", "list", "ls", "new", "view"}),
    ("repo", "deploy-key"): frozenset({"add", "delete", "list", "ls"}),
    ("repo", "gitignore"): frozenset({"list", "ls", "view"}),
    ("repo", "license"): frozenset({"list", "ls", "view"}),
    ("ruleset",): frozenset({"check", "list", "ls", "view"}),
    ("run",): frozenset({"cancel", "delete", "download", "list", "ls", "rerun", "view", "watch"}),
    ("search",): frozenset({"code", "commits", "issues", "prs", "repos"}),
    ("secret",): frozenset({"delete", "list", "ls", "remove", "set"}),
    ("skill",): frozenset({"add", "install", "list", "ls", "preview", "publish", "search", "show", "update"}),
    ("ssh-key",): frozenset({"add", "delete", "list", "ls"}),
    ("variable",): frozenset({"delete", "get", "list", "ls", "remove", "set"}),
    ("workflow",): frozenset({"disable", "enable", "list", "ls", "run", "view"}),
}


class ExpansionLimitError(Exception):
    """Raised when a command expands deeper or wider than the hook can follow."""


class GhAliasReadError(Exception):
    """Raised when gh's alias list cannot be read, so a gh call is not taken as running no alias."""


@dataclass
class Word:
    text: str
    quoted: bool
    unquoted_prefix: str


@dataclass
class SimpleCommand:
    """One command of a line; `subshells` names the subshells it runs in, outermost first, so the expander can undo
    a `cd` made inside one when the line leaves it, as the shell does."""

    words: list[Word] = field(default_factory=list)
    heredocs: list[Word] = field(default_factory=list)
    here_strings: list[Word] = field(default_factory=list)
    piped_from: SimpleCommand | None = None
    redirections: list[_FileRedirection] = field(default_factory=list)
    subshells: tuple[int, ...] = ()


@dataclass
class CommandCall:
    """One simple command a line may run, with the files its redirections write and the text fed to its input.

    `stdin_texts` holds the here-documents, here-strings, and text piped
    from echo, printf, or cat that reach the program itself through any
    wrappers, with an empty text for any other program's output; a
    redirection target is "" when the line gives none, and `hides_stdin`
    says part of that text is known only when the line runs.
    `input_files` holds the files its `<` redirections feed to its input.
    `dynamic_words` and `dynamic_write_targets` hold the positions in
    `argv` and `write_targets` of words known only when the line runs
    (a command substitution, a variable the line or the environment does
    not set), whose text holds `${...}` or the variable's name.
    """

    argv: list[str]
    assignments: list[tuple[str, str]]
    cwd: str | None
    dynamic_name: bool
    unknown_arguments: bool
    origin: str
    write_targets: list[str] = field(default_factory=list)
    input_files: list[str] = field(default_factory=list)
    stdin_texts: list[str] = field(default_factory=list)
    hides_stdin: bool = False
    dynamic_words: frozenset[int] = frozenset()
    dynamic_write_targets: frozenset[int] = frozenset()

    @property
    def writes_file(self) -> bool:
        return bool(self.write_targets)

    @property
    def hides_words(self) -> bool:
        """Whether the program, one of its words, or a file it redirects to is known only when it runs."""
        return self.dynamic_name or bool(self.dynamic_words) or bool(self.dynamic_write_targets)

    @property
    def is_from_script_file(self) -> bool:
        """Whether the call comes from a script file on disk that the line runs or sources, not from the line itself."""
        return any(part.startswith(SCRIPT_ORIGIN_PREFIX) for part in self.origin.split(ORIGIN_SEPARATOR))

    def list_written_files(self) -> list[str]:
        """The files the call writes: its redirections, the operands of `tee`, and the files in-place editors edit."""
        return [*self.write_targets, *(self.argv[index] for index in self._list_written_word_indices())]

    def is_dynamic_word(self, index: int) -> bool:
        return index in self.dynamic_words

    def is_dynamic_text(self, text: str) -> bool:
        """Whether a word or redirection target with this text is known only when the call runs, for checks that hold
        the text a reader returned rather than its position."""
        dynamic_words = (self.argv[index] for index in self.dynamic_words)
        dynamic_targets = (self.write_targets[index] for index in self.dynamic_write_targets)

        return text in {*dynamic_words, *dynamic_targets}

    def _list_written_word_indices(self) -> list[int]:
        """The positions in `argv` of the files the program writes: `tee` operands and the files edited in place."""
        program = os.path.basename(self.argv[0]) if self.argv else ""
        arguments = self.argv[1:]

        if program == TEE_PROGRAM:
            return [index + 1 for index, argument in enumerate(arguments) if not argument.startswith(OPTION_PREFIX)]
        elif program == _PERL_PROGRAM:
            return [index + 1 for index in _list_perl_file_indices(arguments)]
        elif program in IN_PLACE_EDITORS:
            return [index + 1 for index in _list_either_sed_file_indices(arguments)]
        else:
            return []


@dataclass
class GitCommand:
    subcommand: str
    arguments: list[str]
    global_options: list[str]
    config_values: dict[str, str]
    work_dir: str | None
    subcommand_index: int


@dataclass
class ShellDefinitions:
    aliases: dict[str, str]
    functions: dict[str, str]


@dataclass
class GitConfigChange:
    """A setting a `git config` call writes or removes: `name` is its key, or a section for a section rename or
    removal, and None when the call opens an editor and may change any setting; `value` is set only for a write."""

    name: str | None
    value: str | None


@dataclass
class _FileRedirection:
    operator: str
    target: Word


@dataclass
class _SubshellEntry:
    """The folder and variables a subshell started with, which the line gets back when the subshell ends."""

    cwd: str | None
    variables: dict[str, _Argument]


@dataclass
class _PendingHeredoc:
    delimiter: str
    strip_tabs: bool
    expands: bool
    owner: SimpleCommand


@dataclass
class _Argument:
    text: str
    quoted: bool
    dynamic: bool
    unquoted_prefix: str


@dataclass
class _ExpansionState:
    cwd: str | None
    variables: dict[str, _Argument]
    aliases: dict[str, str]
    active_names: frozenset[str]
    depth: int
    origin: str
    unknown_arguments: bool
    environment: Mapping[str, str]
    command_variables: dict[str, _Argument] = field(default_factory=dict)

    def enter(self, origin: str, name: str) -> _ExpansionState:
        if self.depth >= MAX_EXPANSION_DEPTH:
            raise ExpansionLimitError(f"expansion deeper than {MAX_EXPANSION_DEPTH} levels at {origin}")
        else:
            combined_origin = f"{self.origin}{ORIGIN_SEPARATOR}{origin}" if self.origin else origin
            return dataclasses.replace(
                self,
                active_names=self.active_names | {name},
                depth=self.depth + 1,
                origin=combined_origin,
            )

    def enter_process(self, origin: str, name: str) -> _ExpansionState:
        """Enter a program another process runs, such as `sh -c`, whose variables and aliases do not come back."""
        child = self.enter(origin, name)
        variables = {**self.variables, **self.command_variables}

        return dataclasses.replace(child, variables=variables, aliases=dict(self.aliases), command_variables={})


class _Lexer:
    def __init__(self, text: str, last_part_in_subshell: bool = False) -> None:
        """`last_part_in_subshell`: the shell runs a pipe's last part in a subshell too, as bash and sh do; zsh, the
        tool shell, runs it in the current shell."""
        self._text = text
        self._last_part_in_subshell = last_part_in_subshell
        self._index = 0
        self._commands: list[SimpleCommand] = []
        self._pending_heredocs: list[_PendingHeredoc] = []
        self._subshells: list[int] = []

    def parse(self) -> list[SimpleCommand]:
        self._parse_sequence("")
        return self._commands

    def read_single_word(self) -> str:
        while self._index < len(self._text) and self._text[self._index] in " \t":
            self._index += 1
        return restore_marks(self._read_word().text)

    def scan_substitutions(self) -> list[SimpleCommand]:
        self._read_double_quoted("")
        return self._commands

    def _parse_sequence(self, terminator: str) -> None:
        current = SimpleCommand()

        while self._index < len(self._text) and not self._is_at_terminator(terminator):
            current = self._parse_next(current)
        if self._is_at_terminator(terminator):
            self._index += len(terminator)
        self._finish(current)

    def _parse_next(self, current: SimpleCommand) -> SimpleCommand:
        character = self._text[self._index]

        if character in " \t":
            self._index += 1
            return current
        elif self._text.startswith("\\\n", self._index):
            self._index += 2
            return current
        elif character == "\n":
            self._index += 1
            self._finish(current)
            self._read_heredoc_bodies()
            return SimpleCommand()
        elif character == "#":
            self._skip_comment()
            return current
        elif self._text.startswith("((", self._index) and not current.words:
            self._skip_balanced_parentheses()
            return current
        elif character == "(":
            self._index += 1
            self._finish(current)
            self._parse_subshell()
            return SimpleCommand()
        elif character == ")":
            self._index += 1
            self._finish(current)
            return SimpleCommand()
        elif self._is_process_substitution():
            current.words.append(self._read_word())
            return current
        elif REDIRECTION_PATTERN.match(self._text, self._index):
            self._read_redirection(current)
            return current
        elif character in ";&|":
            return self._read_operator(current)
        else:
            current.words.append(self._read_word())
            return current

    def _finish(self, command: SimpleCommand) -> None:
        if command.words or command.heredocs or command.here_strings or command.redirections:
            ends_pipe = self._last_part_in_subshell and command.piped_from is not None
            pipe_subshell = (self._take_subshell_number(),) if ends_pipe else ()

            command.subshells = (*self._subshells, *pipe_subshell)
            self._commands.append(command)

    def _parse_subshell(self) -> None:
        self._subshells.append(self._take_subshell_number())
        self._parse_sequence(")")
        self._subshells.pop()

    def _add_subshell_commands(self, commands: list[SimpleCommand]) -> None:
        """Commands a substitution runs, each in a subshell of its own inside the current ones."""
        number = self._take_subshell_number()

        for command in commands:
            command.subshells = (*self._subshells, number, *command.subshells)
        self._commands.extend(commands)

    def _take_subshell_number(self) -> int:
        """A number no other subshell in this process has, so subshells read by nested lexers never share one."""
        return next(_SUBSHELL_NUMBERS)

    def _read_operator(self, current: SimpleCommand) -> SimpleCommand:
        operator = next(item for item in OPERATORS if self._text.startswith(item, self._index))
        following = SimpleCommand()

        self._index += len(operator)
        self._finish(current)
        if operator in PIPE_OPERATORS and current.words:
            following.piped_from = current
            current.subshells = (*current.subshells, self._take_subshell_number())
        return following

    def _read_redirection(self, current: SimpleCommand) -> None:
        match = REDIRECTION_PATTERN.match(self._text, self._index)
        operator = match.group().lstrip("0123456789")

        self._index = match.end()
        while self._index < len(self._text) and self._text[self._index] in " \t":
            self._index += 1
        has_target = self._index < len(self._text) and not self._is_word_break()
        target = self._read_word() if has_target else Word("", False, "")
        if operator in HEREDOC_OPERATORS:
            pending = _PendingHeredoc(restore_marks(target.text), operator == "<<-", not target.quoted, current)
            self._pending_heredocs.append(pending)
        elif operator == HERE_STRING_OPERATOR:
            current.here_strings.append(target)
        elif operator in FILE_WRITE_OPERATORS or operator in FILE_READ_OPERATORS:
            current.redirections.append(_FileRedirection(operator, target))

    def _read_heredoc_bodies(self) -> None:
        for pending in self._pending_heredocs:
            body = self._read_heredoc_body(pending)

            pending.owner.heredocs.append(Word(body, not pending.expands, ""))
            if pending.expands:
                self._add_subshell_commands(_Lexer(body).scan_substitutions())
        self._pending_heredocs = []

    def _read_heredoc_body(self, pending: _PendingHeredoc) -> str:
        lines: list[str] = []

        while self._index < len(self._text):
            end = self._text.find("\n", self._index)
            line_end = end if end >= 0 else len(self._text)
            line = self._text[self._index:line_end]
            compared = line.lstrip("\t") if pending.strip_tabs else line

            self._index = line_end + 1
            if compared == pending.delimiter:
                break
            else:
                lines.append(line)
        return "\n".join(lines)

    def _read_word(self) -> Word:
        parts: list[str] = []
        prefix: list[str] = []
        start = self._index
        quoted = False
        literal = True

        while self._index < len(self._text) and not self._is_word_break():
            character = self._text[self._index]

            if self._text.startswith("\\\n", self._index):
                self._index += 2
            elif character == "\\":
                parts.append(self._text[self._index + 1:self._index + 2])
                self._index += 2
                quoted = True
                literal = False
            elif character == "'":
                parts.append(self._read_single_quoted())
                quoted = True
                literal = False
            elif character == '"':
                self._index += 1
                parts.append(self._read_double_quoted('"'))
                quoted = True
                literal = False
            elif character == "`":
                parts.append(self._read_backtick())
                literal = False
            elif character == "$":
                text, is_quoted = self._read_dollar(False)

                parts.append(text)
                quoted = quoted or is_quoted
                literal = False
            elif character in "<>":
                parts.append(self._read_process_substitution())
                literal = False
            else:
                parts.append(character)
                self._index += 1
                if literal:
                    prefix.append(character)
        if self._index == start:
            self._index += 1
        return Word("".join(parts), quoted, "".join(prefix))

    def _read_single_quoted(self) -> str:
        end = self._text.find("'", self._index + 1)
        closing = end if end >= 0 else len(self._text)
        content = self._text[self._index + 1:closing]

        self._index = closing + 1
        return content

    def _read_double_quoted(self, closing: str) -> str:
        parts: list[str] = []

        while self._index < len(self._text) and not (closing and self._text[self._index] == closing):
            character = self._text[self._index]
            following = self._text[self._index + 1:self._index + 2]

            if character == "\\" and following == "\n":
                self._index += 2
            elif character == "\\" and following in ('$', '`', '"', "\\"):
                parts.append(following)
                self._index += 2
            elif character == "$":
                parts.append(self._read_dollar(True)[0])
            elif character == "`":
                parts.append(self._read_backtick())
            else:
                parts.append(character)
                self._index += 1
        if closing and self._index < len(self._text):
            self._index += 1
        return "".join(parts)

    def _read_dollar(self, inside_double_quotes: bool) -> tuple[str, bool]:
        following = self._text[self._index + 1:self._index + 2]

        if following == "'" and not inside_double_quotes:
            return self._read_ansi_c_quoted(), True
        elif following == '"' and not inside_double_quotes:
            self._index += 2
            return self._read_double_quoted('"'), True
        elif self._text.startswith("$((", self._index):
            self._index += 1
            self._skip_balanced_parentheses()
            return UNKNOWN_MARK, False
        elif following == "(":
            body_start = self._index + 2

            self._index = body_start
            self._parse_subshell()
            return _mark_command_substitution(self._text[body_start : self._index - 1]), False
        elif following == "{":
            return self._read_braced_parameter(inside_double_quotes), False
        elif NAME_PATTERN.match(self._text, self._index + 1):
            match = NAME_PATTERN.match(self._text, self._index + 1)

            self._index = match.end()
            return _mark_variable(match.group(), inside_double_quotes), False
        elif following and following in SPECIAL_PARAMETER_CHARACTERS:
            self._index += 2
            return UNKNOWN_MARK, False
        else:
            self._index += 1
            return "$", False

    def _read_ansi_c_quoted(self) -> str:
        parts: list[str] = []

        self._index += 2
        while self._index < len(self._text) and self._text[self._index] != "'":
            character = self._text[self._index]

            if character == "\\" and self._index + 1 < len(self._text):
                parts.append(self._read_ansi_c_escape())
            else:
                parts.append(character)
                self._index += 1
        self._index += 1
        return "".join(parts)

    def _read_ansi_c_escape(self) -> str:
        following = self._text[self._index + 1]
        hex_match = ANSI_C_NUMERIC_ESCAPE_PATTERN.match(self._text, self._index + 1)

        if following in ANSI_C_ESCAPES:
            self._index += 2
            return ANSI_C_ESCAPES[following]
        elif hex_match:
            digits = next(group for group in hex_match.groups() if group)
            base = 8 if hex_match.group(4) else 16

            self._index = hex_match.end()
            return chr(int(digits, base))
        else:
            self._index += 2
            return following

    def _read_braced_parameter(self, inside_double_quotes: bool) -> str:
        depth = 0
        end = self._index + 1

        while end < len(self._text):
            character = self._text[end]

            if character == "{":
                depth += 1
            elif character == "}":
                depth -= 1
                if depth == 0:
                    break
            end += 1
        inner = self._text[self._index + 2:end]
        self._index = end + 1
        if NAME_PATTERN.fullmatch(inner):
            return _mark_variable(inner, inside_double_quotes)
        else:
            self._add_subshell_commands(_Lexer(inner).scan_substitutions())
            return UNKNOWN_MARK

    def _read_backtick(self) -> str:
        end = self._index + 1

        while end < len(self._text) and self._text[end] != "`":
            end += 2 if self._text[end] == "\\" else 1
        inner = re.sub(r"\\([`\\$])", r"\1", self._text[self._index + 1:end])
        self._index = end + 1
        self._add_subshell_commands(_Lexer(inner).parse())
        return UNKNOWN_MARK

    def _read_process_substitution(self) -> str:
        self._index += 2
        self._parse_subshell()
        return UNKNOWN_MARK

    def _skip_balanced_parentheses(self) -> None:
        depth = 0

        while self._index < len(self._text):
            character = self._text[self._index]

            self._index += 1
            if character == "(":
                depth += 1
            elif character == ")":
                depth -= 1
                if depth == 0:
                    break

    def _skip_comment(self) -> None:
        end = self._text.find("\n", self._index)

        self._index = end if end >= 0 else len(self._text)

    def _is_at_terminator(self, terminator: str) -> bool:
        return bool(terminator) and self._text.startswith(terminator, self._index)

    def _is_process_substitution(self) -> bool:
        return self._text[self._index] in "<>" and self._text[self._index + 1:self._index + 2] == "("

    def _is_word_break(self) -> bool:
        character = self._text[self._index]

        if character in WORD_BREAK_CHARACTERS:
            return True
        elif character in "<>":
            return not self._is_process_substitution()
        else:
            return False


class CommandExpander:
    """Turn a command line into CommandCall entries, one per simple command it may run."""

    def __init__(
        self,
        definitions: ShellDefinitions,
        read_git_alias: GitAliasReader,
        read_gh_alias: GhAliasReader,
        read_text_file: TextFileReader,
    ) -> None:
        self._definitions = definitions
        self._read_git_alias = read_git_alias
        self._read_gh_alias = read_gh_alias
        self._read_text_file = read_text_file
        self._git_aliases: dict[str, _Argument] = {}
        self._gh_aliases: dict[str, _Argument] = {}
        self._expanded_count = 0
        self._handlers = {
            "for": self._expand_variable_reader,
            "select": self._expand_variable_reader,
            "read": self._expand_variable_reader,
            "mapfile": self._expand_variable_reader,
            "readarray": self._expand_variable_reader,
            "getopts": self._expand_variable_reader,
            "printf": self._expand_variable_reader,
            ENV_NAME: self._expand_env,
            "xargs": self._expand_xargs,
            "find": self._expand_find,
            "watch": self._expand_watch,
            EVAL_NAME: self._expand_eval,
            ALIAS_BUILTIN: self._expand_alias_definition,
        }
        self._handlers.update({name: self._expand_wrapper for name in WRAPPER_OPTIONS_WITH_ARGUMENT})
        self._handlers.update({name: self._expand_timeout for name in TIMEOUT_NAMES})
        self._handlers.update({name: self._expand_shell for name in SHELL_NAMES})
        self._handlers.update({name: self._expand_source for name in SOURCE_NAMES})
        self._handlers.update({name: self._expand_cd for name in CD_NAMES})
        self._handlers.update({name: self._expand_git for name in GIT_EXECUTABLES})
        self._handlers.update({name: self._expand_gh for name in GH_EXECUTABLES})

    def expand(self, text: str, cwd: str | None, environment: Mapping[str, str] | None = None) -> list[CommandCall]:
        """The calls a line may run, reading variables the line does not set from `environment`, the process's own
        when none is given, so a caller can leave out values it must not show."""
        state = _ExpansionState(
            cwd=cwd,
            variables={},
            aliases=dict(self._definitions.aliases),
            active_names=frozenset(),
            depth=0,
            origin="",
            unknown_arguments=False,
            environment=os.environ if environment is None else environment,
        )

        return self._expand_text(text, state)

    def _expand_text(self, text: str, state: _ExpansionState, last_part_in_subshell: bool = False) -> list[CommandCall]:
        """Expand each command in order; leaving a subshell restores the folder and variables its commands started
        with."""
        calls: list[CommandCall] = []
        entered: dict[int, _SubshellEntry] = {}
        current: tuple[int, ...] = ()

        for command in _Lexer(text, last_part_in_subshell).parse():
            self._leave_subshells(current, command.subshells, entered, state)
            entered.update(
                {
                    number: _SubshellEntry(state.cwd, dict(state.variables))
                    for number in command.subshells
                    if number not in entered
                },
            )
            current = command.subshells

            calls.extend(self._expand_command(command, state))
        self._leave_subshells(current, (), entered, state)
        return calls

    def _leave_subshells(
        self,
        current: tuple[int, ...],
        following: tuple[int, ...],
        entered: dict[int, _SubshellEntry],
        state: _ExpansionState,
    ) -> None:
        """Restore the variables in place, since the states of the same shell share them."""
        for number in reversed([number for number in current if number not in following]):
            entry = entered.pop(number)

            state.cwd = entry.cwd
            state.variables.clear()
            state.variables.update(entry.variables)

    def _expand_command(self, command: SimpleCommand, state: _ExpansionState) -> list[CommandCall]:
        """Resolve the redirection targets before the command runs, as the shell does, so a `cd` or an assignment in
        the command does not reach them."""
        arguments = [argument for word in command.words for argument in self._resolve_fields(word, state)]
        stdin_texts = self._collect_stdin_texts(command, state)
        targets = self._resolve_write_targets(command, state)
        sources = self._resolve_input_files(command, state)
        cwd = state.cwd
        calls = [_add_input_files(call, sources, cwd) for call in self._expand_arguments(arguments, [], stdin_texts, state)]

        if targets:
            return [_add_write_targets(call, targets, cwd) for call in calls or [self._make_call([], [], state)]]
        else:
            return calls

    def _resolve_write_targets(self, command: SimpleCommand, state: _ExpansionState) -> list[_Argument]:
        resolved = [
            (redirection.operator, self._resolve_word(redirection.target, state))
            for redirection in command.redirections
        ]

        return [target for operator, target in resolved if _is_file_write(operator, target.text)]

    def _resolve_input_files(self, command: SimpleCommand, state: _ExpansionState) -> list[_Argument]:
        return [
            self._resolve_word(redirection.target, state)
            for redirection in command.redirections
            if redirection.operator in FILE_READ_OPERATORS
        ]

    def _expand_arguments(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        count = _count_leading_assignments([argument.unquoted_prefix for argument in arguments])
        all_assignments = assignments + [_split_assignment(argument.text) for argument in arguments[:count]]
        assigned = [_split_assigned_argument(argument) for argument in arguments[:count]]
        remaining = arguments[count:]

        self._expanded_count += 1
        self._check_expansion_budget()
        if remaining:
            return self._expand_with_command_variables(remaining, all_assignments, stdin_texts, state, dict(assigned))
        elif all_assignments:
            state.variables.update({name: _make_literal_argument(value) for name, value in assignments})
            state.variables.update(assigned)
            return [self._make_call([], all_assignments, state)]
        else:
            return []

    def _expand_with_command_variables(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
        variables: dict[str, _Argument],
    ) -> list[CommandCall]:
        """Assignments before a command reach only the process it starts, such as `C=commit sh -c 'git $C'`."""
        previous = state.command_variables

        state.command_variables = {**previous, **variables}
        try:
            return self._expand_named(arguments, assignments, stdin_texts, state)
        finally:
            state.command_variables = previous

    def _expand_named(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        name = arguments[0]
        base = read_embedded_tool(name.text, assignments) or os.path.basename(name.text)
        handler = self._handlers.get(base)

        if self._is_reserved(name, RESERVED_LEADING_WORDS) or self._is_reserved(name, RESERVED_CLOSING_WORDS):
            return self._expand_arguments(arguments[1:], assignments, stdin_texts, state)
        elif self._is_reserved(name, FUNCTION_KEYWORDS):
            return self._expand_arguments(arguments[2:], assignments, stdin_texts, state)
        elif self._is_expandable_name(name, state.aliases, state):
            return self._expand_alias(arguments, assignments, stdin_texts, state)
        elif self._is_expandable_name(name, self._definitions.functions, state):
            return self._expand_function(arguments, assignments, stdin_texts, state)
        elif handler and not name.dynamic:
            return handler(arguments, assignments, stdin_texts, state)
        elif "/" in name.text and not name.dynamic:
            script_calls = self._expand_script_file(name.text, state.enter_process(name.text, f"run:{name.text}"), True)

            return [*script_calls, self._make_call(arguments, assignments, state, stdin_texts)]
        else:
            return [self._make_call(arguments, assignments, state, stdin_texts)]

    def _expand_alias(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        name = arguments[0].text
        child = state.enter(f"alias {name}", name)
        commands = _Lexer(state.aliases[name]).parse() or [SimpleCommand()]
        calls: list[CommandCall] = []
        last = commands[-1]

        for command in commands[:-1]:
            calls.extend(self._expand_command(command, child))
        last_words = [argument for word in last.words for argument in self._resolve_fields(word, child)]
        last_stdin = self._collect_stdin_texts(last, child) + stdin_texts

        calls.extend(self._expand_arguments([*last_words, *arguments[1:]], assignments, last_stdin, child))
        return calls

    def _expand_function(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        name = arguments[0].text
        child = state.enter(f"function {name}", name)
        same_name_command = dataclasses.replace(state, active_names=state.active_names | {name})
        body_calls = self._expand_text(self._definitions.functions[name], child)

        return body_calls + self._expand_named(arguments, assignments, stdin_texts, same_name_command)

    def _expand_wrapper(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        name = os.path.basename(arguments[0].text)
        options_with_argument = WRAPPER_OPTIONS_WITH_ARGUMENT[name]
        end = _find_options_end(arguments, options_with_argument)
        work_dir = state.cwd
        lookup_only = False
        program_names: list[tuple[str, str]] = []

        for index in range(1, end):
            option, _, inline_value = arguments[index].text.partition("=")

            lookup_only = lookup_only or (name == "command" and option in COMMAND_LOOKUP_OPTIONS)
            if option in WRAPPER_DIRECTORY_OPTIONS and name == "sudo":
                work_dir = _option_directory(arguments, index, inline_value, work_dir)
            if name == EXEC_NAME and option == EXEC_PROGRAM_NAME_OPTION and index + 1 < end:
                program_names = [(PROGRAM_NAME_VARIABLE, arguments[index + 1].text)]
        rest = arguments[_skip_option_end(arguments, end):]
        if lookup_only or not rest:
            return []
        else:
            child = dataclasses.replace(state, cwd=work_dir)

            return self._expand_arguments(rest, [*assignments, *program_names], stdin_texts, child)

    def _expand_timeout(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        end = _find_options_end(arguments, TIMEOUT_OPTIONS_WITH_ARGUMENT)
        duration_index = _skip_option_end(arguments, end)

        return self._expand_arguments(arguments[duration_index + 1:], assignments, stdin_texts, state)

    def _expand_env(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        end = _find_options_end(arguments, ENV_ALL_OPTIONS_WITH_ARGUMENT, ENV_IGNORE_ENVIRONMENT)
        work_dir = state.cwd
        split_text = ""
        split_dynamic = False

        for index in range(1, end):
            text = arguments[index].text
            option, _, inline_value = text.partition("=")

            if option in ENV_DIRECTORY_OPTIONS:
                work_dir = _option_directory(arguments, index, inline_value, work_dir)
            elif option in ENV_SPLIT_OPTIONS:
                source = index if inline_value else index + 1
                split_text = inline_value or _text_at(arguments, index + 1)
                split_dynamic = source < len(arguments) and arguments[source].dynamic
            elif text.startswith(ENV_SHORT_SPLIT_OPTION) and len(text) > len(ENV_SHORT_SPLIT_OPTION):
                split_text = text[len(ENV_SHORT_SPLIT_OPTION) :]
                split_dynamic = arguments[index].dynamic
        rest = arguments[_skip_option_end(arguments, end):]
        words = [*_make_env_split_arguments(split_text, split_dynamic), *rest]
        count = _count_leading_assignments([word.text for word in words])
        given = [*assignments, *(_split_assignment(word.text) for word in words[:count])]
        variables = {**state.variables, **state.command_variables, **dict(map(_split_assigned_argument, words[:count]))}
        child = dataclasses.replace(state, cwd=work_dir, variables=variables, command_variables={})

        if words[count:]:
            return self._expand_arguments(words[count:], given, stdin_texts, child)
        else:
            return [self._make_call(arguments, assignments, state, stdin_texts)]

    def _expand_variable_reader(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """A loop or a reading builtin sets variables to values known only when the line runs, so a value an earlier
        assignment gave them no longer holds: `C=status; for C in commit; do git $C; done` commits."""
        call = self._make_call(arguments, assignments, state, stdin_texts)

        for name in _list_read_variables([argument.text for argument in arguments]):
            state.variables[name] = _make_hidden_argument()
        return [call]

    def _expand_xargs(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        end = _find_options_end(arguments, XARGS_OPTIONS_WITH_ARGUMENT)
        child = dataclasses.replace(state, unknown_arguments=True)
        default_command = [_Argument(XARGS_DEFAULT_COMMAND, False, False, XARGS_DEFAULT_COMMAND)]
        rest = arguments[_skip_option_end(arguments, end):] or default_command

        return self._expand_arguments(rest, assignments, [], child)

    def _expand_find(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        calls = [self._make_call(arguments, assignments, state)]
        child = dataclasses.replace(state, unknown_arguments=True)
        index = 1

        while index < len(arguments):
            if arguments[index].text in FIND_EXEC_ACTIONS:
                terminators = [
                    position
                    for position in range(index + 1, len(arguments))
                    if arguments[position].text in FIND_EXEC_TERMINATORS
                ]
                end = terminators[0] if terminators else len(arguments)

                calls.extend(self._expand_arguments(arguments[index + 1:end], [], [], child))
                index = end
            index += 1
        return calls

    def _expand_watch(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        end = _find_options_end(arguments, WATCH_OPTIONS_WITH_ARGUMENT)
        exec_mode = any(argument.text in WATCH_EXEC_OPTIONS for argument in arguments[1:end])
        rest = arguments[_skip_option_end(arguments, end):]

        if exec_mode:
            return self._expand_arguments(rest, assignments, [], state)
        else:
            text = " ".join(argument.text for argument in rest)

            return self._expand_text(text, state.enter_process("watch", "watch"))

    def _expand_shell(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        name = os.path.basename(arguments[0].text)
        child = state.enter_process(f"{name} -c", f"shell:{state.depth}")
        index = 1
        command_mode = False
        stdin_mode = False
        calls = [self._make_call(arguments, assignments, state, stdin_texts)]

        while index < len(arguments) and _is_shell_option(arguments[index].text):
            option = arguments[index].text
            letters = option[1:] if not option.startswith(OPTION_END) else ""

            command_mode = command_mode or "c" in letters
            stdin_mode = stdin_mode or "s" in letters
            index += 2 if option in SHELL_OPTIONS_WITH_ARGUMENT or "o" in letters or "O" in letters else 1
            if option == OPTION_END:
                break
        positional = arguments[index:]
        last_part_in_subshell = name not in CURRENT_SHELL_PIPE_SHELLS

        if command_mode and positional:
            calls.extend(self._expand_text(positional[0].text, child, last_part_in_subshell))
        elif positional and not stdin_mode:
            calls.extend(self._expand_script_file(positional[0].text, child, False, last_part_in_subshell))
        else:
            for text in stdin_texts:
                calls.extend(self._expand_text(text.text, child, last_part_in_subshell))
        return calls

    def _expand_eval(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        text = " ".join(argument.text for argument in arguments[1:])

        return self._expand_text(text, state.enter(EVAL_NAME, f"eval:{state.depth}"))

    def _expand_source(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        calls = [self._make_call(arguments, assignments, state)]

        if len(arguments) > 1:
            calls.extend(self._expand_script_file(arguments[1].text, state, False))
        return calls

    def _expand_alias_definition(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        calls = [self._make_call(arguments, assignments, state)]

        for argument in arguments[1:]:
            name, separator, value = argument.text.partition("=")

            if separator and not _is_option(argument.text):
                state.aliases[name] = value
                calls.extend(self._expand_text(value, state.enter(f"alias {name}", f"alias-definition:{name}")))
        return calls

    def _expand_cd(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        targets = [
            argument
            for argument in arguments[1:]
            if not _is_option(argument.text) or argument.text == CD_PREVIOUS_DIRECTORY
        ]
        call = self._make_call(arguments, assignments, state)

        if not targets:
            state.cwd = str(Path.home())
        elif targets[0].dynamic or targets[0].text == CD_PREVIOUS_DIRECTORY:
            state.cwd = None
        else:
            state.cwd = join_directory(state.cwd, targets[0].text)
        return [call]

    def _expand_git(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        call = self._make_call(arguments, assignments, state)
        git_command = parse_git_command(call.argv, state.cwd)
        alias_value = self._find_git_alias(arguments, git_command, state) if git_command else None

        if not git_command:
            return [call]
        elif alias_value is not None:
            return self._expand_git_alias(arguments, git_command, alias_value, assignments, stdin_texts, state) + [call]
        else:
            self._record_git_aliases(arguments, git_command)
            return [call] + self._expand_git_nested(git_command, state)

    def _record_git_aliases(self, arguments: list[_Argument], git_command: GitCommand) -> None:
        """Keep the Git aliases a `git config` call in the line defines, which the configuration does not hold yet."""
        is_config = git_command.subcommand == GIT_CONFIG_SUBCOMMAND
        changes = list_git_config_changes(git_command.arguments) if is_config else []
        hides_value = any(argument.dynamic for argument in arguments[git_command.subcommand_index + 1 :])

        for change in changes:
            if change.name and change.value is not None and change.name.lower().startswith(GIT_ALIAS_SECTION):
                self._git_aliases[change.name[len(GIT_ALIAS_SECTION) :].lower()] = _Argument(
                    change.value,
                    False,
                    hides_value,
                    change.value,
                )

    def _expand_gh(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """gh expands an alias in its command word, as Git does in its subcommand."""
        call = self._make_call(arguments, assignments, state, stdin_texts)
        texts = [argument.text for argument in arguments]
        position = _find_gh_command_position(texts)
        candidates = sorted({reading[0] for reading in list_gh_command_readings(texts) if reading})
        found = [(index, self._find_gh_alias(arguments[index], state)) for index in candidates]
        aliases = [(index, value) for index, value in found if value is not None]

        if aliases:
            expanded = [
                expanded_call
                for index, value in aliases
                for expanded_call in self._expand_gh_alias(arguments, index, value, assignments, stdin_texts, state)
            ]

            return [*expanded, call]
        else:
            self._record_gh_alias(arguments[position:], stdin_texts)
            return [call]

    def _expand_gh_alias(
        self,
        arguments: list[_Argument],
        position: int,
        value: _Argument,
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        """A shell alias runs its text with `sh -c`, which gets the call's words as `$1`, `$2`, unknown here; any
        other alias fills them into its text the way gh does."""
        name = arguments[position].text
        origin = f"gh alias {name}"
        active_name = f"{GH_ALIAS_PREFIX}{name}"

        if value.text.startswith(SHELL_ALIAS_MARK):
            return self._expand_text(value.text[1:], state.enter_process(origin, active_name))
        else:
            replaced = [*arguments[:position], *_fill_gh_alias(value, arguments[position + 1 :])]

            return self._expand_arguments(replaced, assignments, stdin_texts, state.enter(origin, active_name))

    def _find_gh_alias(self, name: _Argument, state: _ExpansionState) -> _Argument | None:
        """gh refuses an alias named like one of its commands, so a command's name needs no lookup."""
        is_candidate = (
            not name.dynamic
            and not _is_option(name.text)
            and name.text not in GH_BUILTIN_COMMANDS
            and f"{GH_ALIAS_PREFIX}{name.text}" not in state.active_names
        )

        if not is_candidate:
            return None
        elif name.text in self._gh_aliases:
            return self._gh_aliases[name.text]
        else:
            return _make_configured_argument(self._read_gh_alias(name.text))

    def _record_gh_alias(self, command_words: list[_Argument], stdin_texts: list[_Argument]) -> None:
        """Keep an alias `gh alias set` defines in the line; one whose text is known only when it runs expands to
        words known only then."""
        words = command_words[2:]
        positionals = [word for word in words if not _is_option(word.text)]
        is_definition = [word.text for word in command_words[:2]] == [GH_ALIAS_COMMAND, GH_ALIAS_SET]

        if is_definition and len(positionals) >= 2 and not positionals[0].dynamic:
            is_shell = any(word.text in GH_ALIAS_SHELL_OPTIONS for word in words)

            self._gh_aliases[positionals[0].text] = _read_gh_alias_definition(positionals[1], stdin_texts, is_shell)

    def _expand_git_alias(
        self,
        arguments: list[_Argument],
        git_command: GitCommand,
        value: _Argument,
        assignments: list[tuple[str, str]],
        stdin_texts: list[_Argument],
        state: _ExpansionState,
    ) -> list[CommandCall]:
        name = git_command.subcommand
        origin = f"git alias {name}"
        active_name = f"{GIT_ALIAS_PREFIX}{name}"

        if value.text.startswith(SHELL_ALIAS_MARK):
            text = " ".join([value.text[1:], *[shlex.quote(argument) for argument in git_command.arguments]])

            return self._expand_text(text, state.enter_process(origin, active_name))
        else:
            index = git_command.subcommand_index
            replaced = [*arguments[:index], *_make_split_arguments(value.text, value.dynamic), *arguments[index + 1 :]]

            return self._expand_arguments(replaced, assignments, stdin_texts, state.enter(origin, active_name))

    def _expand_git_nested(self, git_command: GitCommand, state: _ExpansionState) -> list[CommandCall]:
        arguments = git_command.arguments
        child = dataclasses.replace(state, cwd=git_command.work_dir)

        if git_command.subcommand == "submodule" and "foreach" in arguments:
            command_words = arguments[arguments.index("foreach") + 1:]
            rest = [argument for argument in command_words if argument not in GIT_SUBMODULE_FOREACH_OPTIONS]
            return self._expand_text(" ".join(rest), child.enter("git submodule foreach", f"git-nested:{state.depth}"))
        elif git_command.subcommand == "rebase":
            texts = _find_option_values(arguments, GIT_REBASE_EXEC_OPTIONS)
            nested = child.enter("git rebase --exec", f"git-nested:{state.depth}")
            return [call for text in texts for call in self._expand_text(text, nested)]
        elif git_command.subcommand == "bisect" and arguments[:1] == ["run"]:
            nested_arguments = [_Argument(argument, False, False, argument) for argument in arguments[1:]]
            nested = child.enter("git bisect run", f"git-nested:{state.depth}")
            return self._expand_arguments(nested_arguments, [], [], nested)
        else:
            return []

    def _expand_script_file(
        self,
        path: str,
        state: _ExpansionState,
        executed_directly: bool,
        last_part_in_subshell: bool = False,
    ) -> list[CommandCall]:
        full_path = join_directory(state.cwd, path)
        content = self._read_text_file(full_path) if full_path else None
        is_text = bool(content) and "\x00" not in content

        if is_text and (not executed_directly or not content.startswith(SHEBANG) or _has_shell_shebang(content)):
            script_state = state.enter(f"{SCRIPT_ORIGIN_PREFIX}{path}", f"script:{full_path}")

            return self._expand_text(content, script_state, last_part_in_subshell)
        else:
            return []

    def _collect_stdin_texts(self, command: SimpleCommand, state: _ExpansionState) -> list[_Argument]:
        texts = self._list_input_texts(command, state)
        source = command.piped_from

        if source:
            texts.extend(self._list_input_texts(source, state))
            texts.extend(self._read_piped_output(source, state))
        return texts

    def _list_input_texts(self, command: SimpleCommand, state: _ExpansionState) -> list[_Argument]:
        """Here-documents and here-strings as the shell expands them, keeping whether a part is known only when the
        line runs."""
        heredocs = [self._resolve_heredoc(word, state) for word in command.heredocs]

        return [*heredocs, *(self._resolve_word(word, state) for word in command.here_strings)]

    def _resolve_heredoc(self, word: Word, state: _ExpansionState) -> _Argument:
        """A here-document whose delimiter is quoted stays as written; any other expands variables and commands."""
        if word.quoted:
            return _Argument(word.text, True, False, "")
        else:
            resolved = _make_resolved_argument(self._substitute_variables(word.text, state, False), True, "")
            substitutes = any(start in word.text for start in HEREDOC_SUBSTITUTION_STARTS)

            return dataclasses.replace(resolved, dynamic=resolved.dynamic or substitutes)

    def _read_piped_output(self, source: SimpleCommand, state: _ExpansionState) -> list[_Argument]:
        """What echo, printf, or cat sends down the pipe; a file that cannot be read, and any other program's output,
        count as text known only when the line runs."""
        arguments = [self._resolve_word(word, state) for word in source.words]
        name = os.path.basename(arguments[0].text) if arguments else ""
        operands = [argument for argument in arguments[1:] if not _is_option(argument.text)]

        if name in PIPE_TEXT_COMMANDS:
            text = " ".join(operand.text for operand in operands)

            return [_Argument(text, False, any(operand.dynamic for operand in operands), "")]
        elif name in PIPE_FILE_COMMANDS:
            return [self._read_piped_file(operand, state) for operand in operands]
        else:
            return [_Argument("", False, True, "")]

    def _read_piped_file(self, operand: _Argument, state: _ExpansionState) -> _Argument:
        """A relative file in a folder only the run decides stays unread rather than read from the checking process's
        own folder (review of the code, 2026-11-30)."""
        path = join_directory(state.cwd, operand.text)
        content = None if operand.dynamic or path is None else self._read_text_file(path)

        return _Argument(content or "", False, not content, "")

    def _find_git_alias(
        self,
        arguments: list[_Argument],
        git_command: GitCommand,
        state: _ExpansionState,
    ) -> _Argument | None:
        """An alias `-c` sets is known only when it runs if any word before the subcommand is, and so is any alias
        when such a word may name the repository or a setting, as `git -C "$REPO" zz` or `git -c "$(...)" zz`, or when
        the line runs it in a folder only the run decides, whose repository may set its own, rather than read from the
        checking process's own folder (review of the code, 2026-11-30)."""
        name = git_command.subcommand
        configured = git_command.config_values.get(f"{GIT_ALIAS_SECTION}{name.lower()}")
        is_candidate = name not in GIT_BUILTIN_COMMANDS and f"{GIT_ALIAS_PREFIX}{name}" not in state.active_names
        hides_options = any(argument.dynamic for argument in arguments[: git_command.subcommand_index])

        if not is_candidate:
            return None
        elif configured is not None:
            return _Argument(configured, False, hides_options, configured)
        elif hides_options:
            return _make_hidden_argument()
        elif name.lower() in self._git_aliases:
            return self._git_aliases[name.lower()]
        elif git_command.work_dir is None:
            return _make_hidden_argument()
        else:
            return _make_configured_argument(self._read_git_alias(git_command.work_dir, name))

    def _resolve_word(self, word: Word, state: _ExpansionState) -> _Argument:
        text = self._substitute_variables(word.text, state, False)

        return _make_resolved_argument(text, word.quoted, word.unquoted_prefix)

    def _resolve_fields(self, word: Word, state: _ExpansionState) -> list[_Argument]:
        """The words a command word becomes: bash and sh split an unquoted variable's value at blanks and drop an
        unquoted word that comes out empty, but leave an assignment whole. zsh splits neither, so the hook reads the
        split, which only adds words a zsh line would fail on."""
        if ASSIGNMENT_PATTERN.match(word.unquoted_prefix):
            return [self._resolve_word(word, state)]
        else:
            parts = self._substitute_variables(word.text, state, True).split(FIELD_BREAK)
            fields = [part for part in parts if part.replace(DYNAMIC_PART_MARK, "")]
            arguments = [
                _make_resolved_argument(part, word.quoted, word.unquoted_prefix if index == 0 else "")
                for index, part in enumerate(fields)
            ]

            return arguments or ([_make_resolved_argument("", True, "")] if word.quoted else [])

    def _substitute_variables(self, text: str, state: _ExpansionState, splits: bool) -> str:
        """The text with each variable's value in place and its parts known only when the line runs marked; with
        `splits`, the blanks in an unquoted variable's value become field breaks."""

        def substitute(match: re.Match[str]) -> str:
            value = _read_variable(match.group(2), state)
            mark = DYNAMIC_PART_MARK if value is None or value.dynamic else ""

            if value is None:
                return f"{mark}${match.group(2)}"
            elif splits and match.group(1) == SPLIT_VARIABLE_MARK:
                fields = FIELD_SEPARATOR_PATTERN.split(value.text)

                return FIELD_BREAK.join(_mark_hidden_field(field) if mark else field for field in fields)
            else:
                return mark + value.text

        return MARKED_VARIABLE_PATTERN.sub(substitute, text).replace(TEMP_FILE_MARK, _describe_temp_file(state))

    def _make_call(
        self,
        arguments: list[_Argument],
        assignments: list[tuple[str, str]],
        state: _ExpansionState,
        stdin_texts: Sequence[_Argument] = (),
    ) -> CommandCall:
        return CommandCall(
            argv=[argument.text for argument in arguments],
            assignments=list(assignments),
            cwd=state.cwd,
            dynamic_name=bool(arguments) and arguments[0].dynamic,
            unknown_arguments=state.unknown_arguments,
            origin=state.origin,
            stdin_texts=[text.text for text in stdin_texts],
            hides_stdin=any(text.dynamic for text in stdin_texts),
            dynamic_words=frozenset(index for index, argument in enumerate(arguments) if argument.dynamic),
        )

    def _check_expansion_budget(self) -> None:
        if self._expanded_count > MAX_EXPANDED_COMMANDS:
            raise ExpansionLimitError(f"more than {MAX_EXPANDED_COMMANDS} commands to follow")

    def _is_reserved(self, name: _Argument, words: frozenset[str]) -> bool:
        return not name.quoted and name.text in words

    def _is_expandable_name(self, name: _Argument, definitions: dict[str, str], state: _ExpansionState) -> bool:
        return not name.quoted and not name.dynamic and name.text in definitions and name.text not in state.active_names



def read_embedded_tool(program: str, assignments: Sequence[tuple[str, str]]) -> str:
    """The tool Claude Code's own program runs as when started under a tool's name, as the shell functions it puts in
    place of `find` and `grep` start it with `ARGV0=bfs` or `ARGV0=ugrep` (shell snapshot, read 2026-11-30), or ""
    for any other call."""
    tool = dict(assignments).get(PROGRAM_NAME_VARIABLE, "")

    return EMBEDDED_TOOLS.get(tool, "") if _is_claude_code_program(program) else ""


def _is_claude_code_program(word: str) -> bool:
    path = os.path.expanduser(word)

    return path == os.path.expanduser(CLAUDE_CODE_LINK) or os.path.dirname(path) == os.path.expanduser(
        CLAUDE_CODE_VERSIONS,
    )


def find_script_index(argv: list[str], script_name: str) -> int:
    """Where a call names a script, run directly or by a Python interpreter with only flags before it, or -1; an
    option that takes code, a module, or a value, such as `-c'...'`, means the script is only a word of that code
    (review of the code, 2026-12-01)."""
    names = [os.path.basename(argument) for argument in argv]

    if names[:1] == [script_name]:
        return 0
    elif names and PYTHON_PATTERN.match(names[0]) and script_name in names[1:]:
        position = names.index(script_name, 1)
        return position if all(_PYTHON_FLAG_PATTERN.fullmatch(argument) for argument in argv[1:position]) else -1
    else:
        return -1


def parse_git_command(argv: list[str], cwd: str | None) -> GitCommand | None:
    if not argv or os.path.basename(argv[0]) not in GIT_EXECUTABLES:
        return None
    else:
        return _parse_git_options(argv, cwd)


def _parse_git_options(argv: list[str], cwd: str | None) -> GitCommand | None:
    """An empty `-C` keeps the folder Git runs in, as git(1) documents (Git-side review, 2026-12-01)."""
    index = 1
    work_dir = cwd
    global_options: list[str] = []
    config_values: dict[str, str] = {}

    while index < len(argv) and argv[index].startswith("-"):
        option = argv[index]
        value = _text_value_at(argv, index + 1)

        if option == "-C":
            work_dir = join_directory(work_dir, value) if value else work_dir
            index += 2
        elif option == "-c":
            key, _, config_value = value.partition("=")
            config_values[key.lower()] = config_value
            global_options.extend([option, value])
            index += 2
        elif option in GIT_OPTIONS_WITH_ARGUMENT:
            global_options.extend([option, value])
            index += 2
        else:
            global_options.append(option)
            index += 1
    if index < len(argv):
        return GitCommand(argv[index], argv[index + 1:], global_options, config_values, work_dir, index)
    else:
        return None


def expand_shell_command(
    command: str,
    cwd: str | None,
    config_directory: Path,
    environment: Mapping[str, str] | None = None,
    read_file: Callable[[str], str | None] | None = None,
) -> list[CommandCall]:
    """The calls a command line may run, with the user's shell aliases and functions and git aliases followed, reading
    each script it runs with `read_file` (`read_text_file` when none is given)."""
    definitions = load_shell_definitions(config_directory)
    expander = CommandExpander(definitions, read_git_alias, read_gh_alias, read_file or read_text_file)

    return expander.expand(command, cwd, environment)


def _list_either_sed_file_indices(arguments: list[str]) -> list[int]:
    """Union both sed readings in argument order because the executable's flavor is unknown, a file named twice
    counting once."""
    file_indices: set[int] = set()
    first_indices: dict[str, int] = {}

    for macos_options in (True, False):
        file_indices.update(_list_sed_file_indices(arguments, macos_options))
    for index in sorted(file_indices):
        first_indices.setdefault(arguments[index], index)
    return list(first_indices.values())


def _list_sed_file_indices(arguments: list[str], macos_options: bool) -> list[int]:
    """The positions of the files one sed reading edits in place, none when that reading is not in place.

    macOS sed takes the argument after a bare `-i` as the backup suffix and stops reading
    options at its first operand; GNU sed takes only an attached suffix and reads options
    anywhere before `--`. An empty or dot-led argument after `-i` is a suffix in both, since
    GNU sed fails on such a script and edits nothing. macOS sed also edits in place with `-I`,
    which GNU sed lacks, and GNU sed's `-l` takes a value where macOS sed's takes none.
    """
    operand_indices: list[int] = []
    has_script = False
    has_in_place_option = False
    options_ended = False
    index = 0

    while index < len(arguments):
        argument = arguments[index]

        if options_ended:
            operand_indices.append(index)
        elif argument == OPTION_END:
            options_ended = True
        elif argument.startswith(LONG_OPTION_PREFIX):
            name, separator, _ = argument.partition(_OPTION_VALUE_SEPARATOR)
            option = _resolve_sed_long_option(name)

            if option in _SED_LONG_SCRIPT_OPTIONS:
                has_script = True
                if not separator:
                    index += 1
            elif option == _SED_IN_PLACE_OPTION:
                has_in_place_option = True
        elif argument.startswith(OPTION_PREFIX) and argument != OPTION_PREFIX:
            position = 1

            while position < len(argument):
                option = argument[position]

                if option in _SED_SCRIPT_OPTIONS:
                    has_script = True
                    if position == len(argument) - 1:
                        index += 1
                    break
                elif option in _GNU_SED_OPTIONS_WITH_VALUE and not macos_options:
                    if position == len(argument) - 1:
                        index += 1
                    break
                elif option == _IN_PLACE_SHORT_OPTION or (macos_options and option == _MACOS_SED_IN_PLACE_SHORT_OPTION):
                    has_in_place_option = True
                    if position == len(argument) - 1 and index + 1 < len(arguments):
                        suffix = arguments[index + 1]

                        if macos_options or not suffix or suffix.startswith(_SED_BACKUP_SUFFIX_PREFIX):
                            index += 1
                    break
                else:
                    position += 1
        else:
            operand_indices.append(index)
            options_ended = macos_options
        index += 1
    if has_in_place_option:
        file_indices = operand_indices if has_script else operand_indices[1:]

        return [file_index for file_index in file_indices if arguments[file_index]]
    else:
        return []


def _resolve_sed_long_option(name: str) -> str:
    """GNU sed accepts any unambiguous abbreviation of a long option, such as `--in` for `--in-place`."""
    matches = [option for option in _SED_LONG_OPTIONS if option.startswith(name)]

    if name in matches:
        return name
    elif len(matches) == 1:
        return matches[0]
    else:
        return name


def _list_perl_file_indices(arguments: list[str]) -> list[int]:
    """The positions of the files perl edits in place, none without an in-place option.

    perl stops reading options at its first operand, which is the program file when no
    `-e` or `-E` gave the program.
    """
    has_program = False
    has_in_place_option = False
    index = 0

    while index < len(arguments):
        argument = arguments[index]

        if argument == OPTION_END:
            index += 1
            break
        elif argument.startswith(OPTION_PREFIX) and argument != OPTION_PREFIX:
            position = 1

            while position < len(argument):
                option = argument[position]

                if option == _IN_PLACE_SHORT_OPTION:
                    has_in_place_option = True
                    break
                elif option in _PERL_OPTIONS_WITH_ARGUMENT:
                    has_program = has_program or option in _PERL_PROGRAM_OPTIONS
                    if position == len(argument) - 1:
                        index += 1
                    break
                else:
                    position += 1
        else:
            break
        index += 1
    if has_in_place_option:
        start = index if has_program else index + 1

        return [position for position in range(start, len(arguments)) if arguments[position]]
    else:
        return []


def _is_file_write(operator: str, target: str) -> bool:
    """Whether a redirection can create or change a file: an output to a target other than a null device or descriptor."""
    is_duplication = operator == DUPLICATION_OPERATOR and DUPLICATION_TARGET_PATTERN.fullmatch(target) is not None

    return operator in FILE_WRITE_OPERATORS and target not in NULL_DEVICE_TARGETS and not is_duplication


def load_shell_definitions(config_directory: Path) -> ShellDefinitions:
    snapshot_directory = config_directory / SNAPSHOT_DIRECTORY_NAME
    definitions = ShellDefinitions({}, {})
    seen_digests: set[str] = set()

    for content in _read_snapshots(snapshot_directory):
        digest = hashlib.sha1(content).hexdigest()

        if digest not in seen_digests:
            seen_digests.add(digest)
            _read_snapshot(content.decode("utf-8", errors="replace").splitlines(), definitions)
    return definitions


def _read_snapshots(snapshot_directory: Path) -> list[bytes]:
    try:
        snapshots = sorted(snapshot_directory.glob(SNAPSHOT_FILE_PATTERN), key=lambda path: path.stat().st_mtime)
        return [snapshot.read_bytes() for snapshot in snapshots[-SNAPSHOT_LIMIT:]]
    except OSError:
        return []


def _read_snapshot(lines: list[str], definitions: ShellDefinitions) -> None:
    index = 0

    while index < len(lines):
        index = _read_snapshot_entry(lines, index, definitions)


def _read_snapshot_entry(lines: list[str], index: int, definitions: ShellDefinitions) -> int:
    line = lines[index]
    alias_match = ALIAS_LINE_PATTERN.match(line)
    function_match = FUNCTION_START_PATTERN.match(line)

    if alias_match:
        definitions.aliases[alias_match.group(1)] = decode_shell_word(alias_match.group(2))
        return index + 1
    elif function_match:
        name = function_match.group(1) or function_match.group(2)
        has_brace = bool(function_match.group(3))
        body_start = index + 1 if has_brace or lines[index + 1:index + 2] != ["{"] else index + 2
        body_end = next(
            (position for position in range(body_start, len(lines)) if FUNCTION_END_PATTERN.match(lines[position])),
            len(lines),
        )

        definitions.functions[name] = "\n".join(lines[body_start:body_end])
        return body_end + 1
    else:
        return index + 1


def decode_shell_word(raw: str) -> str:
    return _Lexer(raw).read_single_word()


def restore_marks(text: str) -> str:
    restored = MARKED_VARIABLE_PATTERN.sub(r"$\2", text)

    return restored.replace(UNKNOWN_MARK, DYNAMIC_PLACEHOLDER).replace(TEMP_FILE_MARK, DYNAMIC_PLACEHOLDER)


def list_gh_command_readings(argv: list[str]) -> list[list[int]]:
    """The positions of the first two command words gh may run, in each way gh may find them (see
    `_list_gh_word_readings`)."""
    readings = _list_gh_word_readings(argv, _is_short_gh_path)

    return sorted(list(words) for words in {words for words, _ in readings})


def is_gh_help_call(call: CommandCall) -> bool:
    """A gh call that only prints help, read as gh 2.103.3 finds its command (cobra 1.10.2, read 2026-11-30): in
    every way gh may read it, each word of the command path names one of gh's own commands, and the words left for
    that command turn its help flag on, which gh checks before the command runs. A word known only when the line runs
    may be `--help=false` or `--`, so a call holding one never counts."""
    is_gh = bool(call.argv) and os.path.basename(call.argv[0]) in GH_EXECUTABLES
    knows_every_word = not (call.dynamic_name or call.dynamic_words or call.unknown_arguments)
    readings = _list_gh_word_readings(call.argv, _names_gh_command) if is_gh and knows_every_word else set()

    return bool(readings) and all(_reads_gh_help(call.argv, words, stop) for words, stop in readings)


def _list_gh_word_readings(
    argv: list[str],
    takes_word: Callable[[list[str]], bool],
) -> set[tuple[tuple[int, ...], int]]:
    """Each way gh may find its command words, as cobra does: at each level it removes the words taken so far, reads
    the rest again from the start with that level's options, and takes the first other word while `takes_word`
    accepts the words taken so far with it. An option gh may not define at a level may take the next word as its
    value or not, so both readings count. Each reading holds the positions of the words taken and the position where
    finding stopped."""
    readings: set[tuple[tuple[int, ...], int]] = set()
    pending: list[tuple[int, tuple[int, ...]]] = [(1, ())]
    seen: set[tuple[int, tuple[int, ...]]] = set()

    while pending:
        current = pending.pop()
        index, words = current
        is_done = index >= len(argv) or argv[index] == OPTION_END

        seen.add(current)
        if is_done:
            readings.add((words, index))
        elif _is_option(argv[index]):
            steps = _list_gh_option_steps(argv[index], not words)
            following = [(_move_gh_position(index, step, words), words) for step in steps]

            pending.extend(state for state in following if state not in seen)
        elif takes_word([*(argv[position] for position in words), argv[index]]):
            taken = (*words, index)

            pending.append((_move_gh_position(0, 1, taken), taken))
        else:
            readings.add((words, index))
    return readings


def _move_gh_position(index: int, step: int, words: tuple[int, ...]) -> int:
    """The position `step` words after `index`, counting only words not taken as command words, since gh removes
    each command word before it reads the rest again."""
    position = index

    for _ in range(step):
        position += 1
        while position in words:
            position += 1
    return position


def _is_short_gh_path(words: list[str]) -> bool:
    return len(words) <= GH_COMMAND_PATH_LENGTH


def _names_gh_command(words: list[str]) -> bool:
    """Whether the words name one of gh's own commands: a top-level name, or a subcommand of the group before it."""
    *group, last = words

    if group:
        return last in GH_SUBCOMMANDS.get(_name_gh_command(group), frozenset())
    else:
        return last in GH_BUILTIN_COMMANDS or last in GH_COMMAND_ALIASES


def _name_gh_command(words: list[str]) -> tuple[str, ...]:
    """The command path with a top-level alias such as `cs` replaced by its command; only top-level groups have one."""
    if words:
        return (GH_COMMAND_ALIASES.get(words[0], words[0]), *words[1:])
    else:
        return ()


def _reads_gh_help(argv: list[str], words: tuple[int, ...], stop: int) -> bool:
    """`gh help` about what `_names_gh_help_subject` accepts, since gh runs an extension it is asked about with
    `--help` added; or one of gh's own commands, other than those that read their words themselves, with `--help`
    as a flag in the words left for it."""
    command = _name_gh_command([argv[index] for index in words])
    arguments = [argv[index] for index in range(1, len(argv)) if index not in words]

    if command == (GH_HELP_COMMAND,):
        return _names_gh_help_subject([*argv[:1], *arguments])
    else:
        return (
            _finds_gh_command(argv, words, stop)
            and command not in GH_FORWARDING_COMMANDS
            and _has_gh_help_flag(arguments)
        )


def _names_gh_help_subject(line: list[str]) -> bool:
    """What `gh help` is asked about, read as a command line of its own: gh itself, a help topic, or one of gh's own
    commands. An option may change what it reads, so a line with one never counts."""
    arguments = line[1:]
    readings = _list_gh_word_readings(line, _names_gh_command)
    is_topic = len(arguments) == 1 and arguments[0] in GH_HELP_TOPICS
    has_option = any(_is_option(argument) for argument in arguments)

    return not has_option and (is_topic or all(_finds_gh_command(line, words, stop) for words, stop in readings))


def _finds_gh_command(argv: list[str], words: tuple[int, ...], stop: int) -> bool:
    """Whether finding ended on one of gh's own commands: on the last word, or on a command that takes no
    subcommand, so the next word is its argument. A word after gh itself or a command group may name an alias, an
    extension, or a subcommand newer than the list."""
    command = _name_gh_command([argv[index] for index in words])
    stops_on_word = stop < len(argv) and argv[stop] != OPTION_END
    is_group = not command or command in GH_SUBCOMMANDS

    return not stops_on_word or not is_group


def _has_gh_help_flag(arguments: list[str]) -> bool:
    """Whether `--help` stands as a flag in a command's words, before `--`. The flag parser gives an option that
    takes a value the next word whatever it looks like, and a short group such as `-ch` may end in one, so only the
    first word, a word that is not an option, or a long option with its value attached before `--help` keeps it a
    flag. `--help=<value>` anywhere may turn it off, since an option before `--` may take `--` as its value and
    leave the words after it to the flag parser."""
    end = arguments.index(OPTION_END) if OPTION_END in arguments else len(arguments)
    flags = [index for index in range(end) if arguments[index] == GH_HELP_OPTION]
    sets_help_value = any(argument.startswith(GH_HELP_VALUE_PREFIX) for argument in arguments)

    return not sets_help_value and any(index == 0 or not _may_take_gh_value(arguments[index - 1]) for index in flags)


def _may_take_gh_value(word: str) -> bool:
    has_attached_value = word.startswith(LONG_OPTION_PREFIX) and GH_OPTION_VALUE_SEPARATOR in word

    return _is_option(word) and word != GH_HELP_OPTION and not has_attached_value


def _list_gh_option_steps(option: str, is_top_level: bool) -> tuple[int, ...]:
    """An option that may take the next word as its value may be read both ways, as cobra reads an option it does
    not know; a repository option always takes it. Where gh finds commands it defines `--help` as a switch at every
    level and `--version` at the top level only, and `-h` nowhere, so `-h` may take a word too."""
    switches = GH_TOP_SWITCH_OPTIONS if is_top_level else GH_SWITCH_OPTIONS
    is_bare = option.startswith(LONG_OPTION_PREFIX) or len(option) == GH_SHORT_OPTION_LENGTH
    may_take_value = is_bare and GH_OPTION_VALUE_SEPARATOR not in option and option not in switches

    if may_take_value:
        return GH_OPTION_STEPS[1:] if option in GH_REPOSITORY_OPTIONS else GH_OPTION_STEPS
    else:
        return GH_OPTION_STEPS[:1]


def _find_gh_command_position(argv: list[str]) -> int:
    """The position of gh's command word, after the repository options gh accepts before it."""
    index = 1

    while index < len(argv) and _is_option(argv[index]):
        index += 2 if argv[index] in GH_REPOSITORY_OPTIONS else 1
    return index


def list_git_config_changes(arguments: list[str]) -> list[GitConfigChange]:
    """The settings a `git config` call writes or removes, from the words after `config`; none when it only reads.

    Both the action options (`--unset`) and the subcommands of Git 2.46 (`unset`) are read, and a call
    with no action sets its second word as the value of its first.
    """
    actions: list[str] = []
    positionals: list[str] = []
    index = 0

    while index < len(arguments):
        argument = arguments[index]
        is_subcommand = not (actions or positionals) and argument in _GIT_CONFIG_SUBCOMMANDS

        if argument == OPTION_END:
            positionals.extend(arguments[index + 1 :])
            break
        elif argument in _GIT_CONFIG_ACTIONS or is_subcommand:
            actions.append(argument)
        elif argument in _GIT_CONFIG_OPTIONS_WITH_VALUE:
            index += 1
        elif not _is_option(argument):
            positionals.append(argument)
        index += 1
    return _read_git_config_changes(actions[0] if actions else "", positionals)


def _read_git_config_changes(action: str, positionals: list[str]) -> list[GitConfigChange]:
    if action in _GIT_CONFIG_READING_ACTIONS or (not action and len(positionals) < 2):
        return []
    elif action in _GIT_CONFIG_EDIT_ACTIONS:
        return [GitConfigChange(None, None)]
    elif action in _GIT_CONFIG_SECTION_ACTIONS:
        return [GitConfigChange(name, None) for name in positionals[:2]]
    elif action in _GIT_CONFIG_UNSET_ACTIONS:
        return [GitConfigChange(name, None) for name in positionals[:1]]
    elif len(positionals) >= 2:
        return [GitConfigChange(positionals[0], positionals[1])]
    else:
        return []


def read_gh_alias(name: str) -> str | None:
    """The alias gh defines under a name, read once for each gh configuration with `gh alias list`."""
    configuration = tuple(os.environ.get(variable) for variable in GH_CONFIG_VARIABLES)

    return _read_gh_aliases(configuration).get(name)


@functools.cache
def _read_gh_aliases(configuration: tuple[str | None, ...]) -> dict[str, str]:
    """`configuration` keys the cache only. A missing gh means no aliases; any other failure raises, since an alias
    the list hides could run a merge."""
    try:
        result = subprocess.run(
            GH_ALIAS_LIST_COMMAND,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        return {}
    except (OSError, subprocess.SubprocessError) as error:
        raise GhAliasReadError(GH_ALIAS_READ_FAILURE) from error
    if result.returncode == 0:
        return _parse_gh_alias_list(result.stdout)
    else:
        raise GhAliasReadError(GH_ALIAS_READ_FAILURE)


def _parse_gh_alias_list(text: str) -> dict[str, str]:
    """Read the YAML map `gh alias list` prints: plain, quoted, and block values."""
    aliases: dict[str, str] = {}
    lines = text.splitlines()
    index = 0

    while index < len(lines):
        match = GH_ALIAS_LINE_PATTERN.match(lines[index])
        block: list[str] = []

        index += 1
        if match is None:
            raise GhAliasReadError(GH_ALIAS_READ_FAILURE)
        else:
            while index < len(lines) and lines[index][:1].isspace():
                block.append(lines[index].strip())
                index += 1
            aliases[match.group(1)] = _read_gh_alias_value(match.group(2) or "", block)
    return aliases


def _read_gh_alias_value(value: str, block: list[str]) -> str:
    if value.startswith(GH_BLOCK_INDICATORS):
        return ("\n" if value.startswith(GH_LITERAL_BLOCK) else " ").join(block)
    elif value.startswith(GH_SINGLE_QUOTE) and value.endswith(GH_SINGLE_QUOTE) and len(value) > 1:
        return value[1:-1].replace(GH_SINGLE_QUOTE * 2, GH_SINGLE_QUOTE)
    elif value.startswith(GH_DOUBLE_QUOTE):
        return _read_gh_double_quoted(value)
    else:
        return value


def _read_gh_double_quoted(value: str) -> str:
    try:
        decoded = json.loads(value)
    except ValueError as error:
        raise GhAliasReadError(GH_ALIAS_READ_FAILURE) from error
    if isinstance(decoded, str):
        return decoded
    else:
        raise GhAliasReadError(GH_ALIAS_READ_FAILURE)


def _fill_gh_alias(value: _Argument, rest: list[_Argument]) -> list[_Argument]:
    """The words gh runs for an alias: with a `$` in its text the call's words fill `$1`, `$2` and are used up,
    otherwise they follow the text. A word known only when it runs makes every word so, as it may split."""
    has_placeholders = "$" in value.text
    text = value.text
    dynamic = value.dynamic or any(argument.dynamic for argument in rest)

    for number, argument in enumerate(rest, start=1):
        text = text.replace(f"${number}", argument.text) if has_placeholders else text
    words = _make_split_arguments(text, dynamic)

    return words if has_placeholders else [*words, *rest]


def _read_gh_alias_definition(expansion: _Argument, stdin_texts: list[_Argument], is_shell: bool) -> _Argument:
    """The text `gh alias set` stores: `-` reads it from standard input, and `--shell` marks a shell alias."""
    reads_input = expansion.text == GH_STANDARD_INPUT
    hides_input = not stdin_texts or any(text.dynamic for text in stdin_texts)
    is_unknown = expansion.dynamic or (reads_input and hides_input)
    text = "".join(text.text for text in stdin_texts).strip() if reads_input else expansion.text
    marked = f"{SHELL_ALIAS_MARK}{text}" if is_shell and not text.startswith(SHELL_ALIAS_MARK) else text

    return _Argument(marked, False, is_unknown, marked)


def _make_configured_argument(text: str | None) -> _Argument | None:
    """A value read from the configuration or the environment, which the line itself does not hide."""
    return _make_literal_argument(text) if text is not None else None


def _make_literal_argument(text: str) -> _Argument:
    return _Argument(text, False, False, text)


def _make_hidden_argument() -> _Argument:
    return _Argument(DYNAMIC_PLACEHOLDER, False, True, DYNAMIC_PLACEHOLDER)


def _make_split_arguments(text: str, dynamic: bool) -> list[_Argument]:
    """The words an unquoted text splits into, each known only when it runs when the text is."""
    return [_Argument(word, False, dynamic, word) for word in _split_words(text)]


def _make_env_split_arguments(text: str, dynamic: bool) -> list[_Argument]:
    """The words `env -S` splits its text into, also given attached as `-S'...'`: env fills in `${NAME}` itself
    when it runs, so a word holding one is known only then (`man env`, macOS, read 2026-11-30; review of the code,
    2026-11-30)."""
    arguments = _make_split_arguments(text, dynamic)

    return [
        dataclasses.replace(argument, dynamic=argument.dynamic or ENV_VARIABLE_START in argument.text)
        for argument in arguments
    ]


def _split_assigned_argument(argument: _Argument) -> tuple[str, _Argument]:
    name, value = _split_assignment(argument.text)

    return name, dataclasses.replace(argument, text=value, unquoted_prefix=value)


def _add_write_targets(call: CommandCall, targets: list[_Argument], cwd: str | None) -> CommandCall:
    """Add a command's redirection targets to a call it runs, keeping which of them are known only when it runs. The
    shell opens them before the command runs, so a call in another folder, as after a `cd` inside `bash -c`, gets
    the relative ones joined to the folder the command started in."""
    start = len(call.write_targets)
    dynamic = {start + offset for offset, target in enumerate(targets) if target.dynamic}
    texts = [_join_write_target(cwd, target.text) if call.cwd != cwd else target.text for target in targets]

    return dataclasses.replace(
        call,
        write_targets=[*call.write_targets, *texts],
        dynamic_write_targets=call.dynamic_write_targets | dynamic,
    )


def _add_input_files(call: CommandCall, sources: list[_Argument], cwd: str | None) -> CommandCall:
    """Add the files a command's `<` redirections feed to a call it runs, opened like its write targets before the
    command runs."""
    texts = [_join_write_target(cwd, source.text) if call.cwd != cwd else source.text for source in sources]

    return dataclasses.replace(call, input_files=[*call.input_files, *texts]) if texts else call


def _join_write_target(cwd: str | None, target: str) -> str:
    return os.path.join(cwd, target) if cwd is not None and is_relative_path(target) else target


def is_relative_path(path: str) -> bool:
    """Whether a path is taken from the folder a command runs in, `~` counting as absolute."""
    return not os.path.isabs(os.path.expanduser(path))


def _mark_command_substitution(body: str) -> str:
    """`mktemp` without a template of its own makes its file in the temporary folder, so that part of a word is known;
    any other substitution's output is known only when it runs."""
    return TEMP_FILE_MARK if MKTEMP_PATTERN.fullmatch(body) else UNKNOWN_MARK


def _describe_temp_file(state: _ExpansionState) -> str:
    """The text a `$(mktemp)` stands for: the temporary folder the line or the environment sets, or `/tmp` without
    one, with a name known only when it runs."""
    folder = _read_variable(TEMP_DIRECTORY_VARIABLE, state)

    if folder is None:
        return f"{DEFAULT_TEMP_DIRECTORY}/{UNKNOWN_MARK}"
    elif folder.dynamic or not os.path.isabs(folder.text):
        return UNKNOWN_MARK
    else:
        return f"{folder.text.rstrip('/')}/{UNKNOWN_MARK}"


def _read_variable(name: str, state: _ExpansionState) -> _Argument | None:
    """A variable as the line sets it, keeping whether its value is known only when the line runs, else as the
    environment does; the shell keeps `PWD` at the folder it is in, and `OLDPWD` is known only when it runs."""
    if name in state.variables:
        return state.variables[name]
    elif name == PWD_VARIABLE:
        return _make_configured_argument(state.cwd)
    elif name == OLDPWD_VARIABLE:
        return None
    else:
        return _make_configured_argument(state.environment.get(name))


def join_directory(base: str | None, path: str) -> str | None:
    expanded = os.path.expanduser(path)

    if not path or "$" in path:
        return None
    elif os.path.isabs(expanded):
        return os.path.normpath(expanded)
    elif base:
        return os.path.normpath(os.path.join(base, expanded))
    else:
        return None


def read_git_alias(work_dir: str | None, name: str) -> str | None:
    location = ["-C", work_dir] if work_dir else []
    command = ["git", *location, "config", "--get", f"alias.{name}"]

    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def read_text_file(path: str) -> str | None:
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_SCRIPT_BYTES)
    except OSError:
        return None
    return data.decode("utf-8", errors="replace")


def _count_leading_assignments(texts: list[str]) -> int:
    count = 0

    while count < len(texts) and ASSIGNMENT_PATTERN.match(texts[count]):
        count += 1
    return count


def _mark_variable(name: str, inside_double_quotes: bool) -> str:
    """Mark a variable reference, telling an unquoted one, whose value the shell splits at blanks, from a quoted one."""
    mark = VARIABLE_MARK if inside_double_quotes else SPLIT_VARIABLE_MARK

    return f"{mark}{name}{mark}"


def _mark_hidden_field(field: str) -> str:
    """Mark a word split from a value known only in part, when the word holds an unknown part, written `${...}` or
    as the variable's name."""
    return f"{DYNAMIC_PART_MARK}{field}" if UNKNOWN_TEXT_START in field else field


def _make_resolved_argument(text: str, quoted: bool, unquoted_prefix: str) -> _Argument:
    dynamic = DYNAMIC_PART_MARK in text or UNKNOWN_MARK in text
    shown = text.replace(DYNAMIC_PART_MARK, "").replace(UNKNOWN_MARK, DYNAMIC_PLACEHOLDER)

    return _Argument(shown, quoted, dynamic, unquoted_prefix)


def _list_read_variables(words: list[str]) -> list[str]:
    """The variables a loop sets (its first word), `getopts` sets (its second operand), `read` and `mapfile` set
    (their operands), and `-v` or `-a` names."""
    name = os.path.basename(words[0]) if words else ""
    named = _find_option_values(words[1:], VARIABLE_NAME_OPTIONS)
    operands = _list_reader_operands(words[1:], READER_OPTIONS_WITH_VALUE.get(name, VARIABLE_NAME_OPTIONS))

    if name in LOOP_KEYWORDS:
        candidates = words[1:2]
    elif name == GETOPTS_NAME:
        candidates = operands[1:2]
    elif name == PRINTF_NAME:
        candidates = named
    else:
        candidates = [*named, *operands]
    return [candidate for candidate in candidates if VARIABLE_NAME_PATTERN.match(candidate)]


def _list_reader_operands(words: list[str], options_with_value: frozenset[str]) -> list[str]:
    operands: list[str] = []
    index = 0

    while index < len(words):
        if words[index] in options_with_value:
            index += 2
        elif _is_option(words[index]):
            index += 1
        else:
            operands.append(words[index])
            index += 1
    return operands


def _split_assignment(text: str) -> tuple[str, str]:
    name, _, value = text.partition("=")

    return name.rstrip("+"), value


def _split_words(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def _find_option_values(arguments: list[str], options: frozenset[str]) -> list[str]:
    values: list[str] = []

    for index, argument in enumerate(arguments):
        option, separator, inline_value = argument.partition("=")

        if option in options and separator:
            values.append(inline_value)
        elif argument in options and index + 1 < len(arguments):
            values.append(arguments[index + 1])
    return values


def _find_options_end(arguments: list[_Argument], options_with_argument: frozenset[str], bare_option: str = "") -> int:
    index = 1

    while index < len(arguments) and _is_wrapper_option(arguments[index].text, bare_option):
        index += 2 if arguments[index].text in options_with_argument else 1
    return min(index, len(arguments))


def _skip_option_end(arguments: list[_Argument], end: int) -> int:
    return end + 1 if end < len(arguments) and arguments[end].text == OPTION_END else end


def _option_directory(arguments: list[_Argument], index: int, inline_value: str, base: str | None) -> str | None:
    value_argument = arguments[index + 1] if index + 1 < len(arguments) else None

    if inline_value:
        return join_directory(base, inline_value)
    elif value_argument and not value_argument.dynamic:
        return join_directory(base, value_argument.text)
    else:
        return None


def _text_at(arguments: list[_Argument], index: int) -> str:
    return arguments[index].text if index < len(arguments) else ""


def _text_value_at(values: list[str], index: int) -> str:
    return values[index] if index < len(values) else ""


def _is_option(text: str) -> bool:
    return text.startswith("-") and len(text) > 1


def _is_wrapper_option(text: str, bare_option: str) -> bool:
    return text != OPTION_END and (_is_option(text) or bool(bare_option) and text == bare_option)


def _is_shell_option(text: str) -> bool:
    return (text.startswith("-") or text.startswith("+")) and len(text) > 1


def _has_shell_shebang(content: str) -> bool:
    first_line = content.split("\n", 1)[0]
    words = first_line[len(SHEBANG):].split() if first_line.startswith(SHEBANG) else []
    interpreter = os.path.basename(words[0]) if words else ""
    arguments = [word for word in words[1:] if not word.startswith("-")]

    if interpreter == ENV_NAME:
        return bool(arguments) and os.path.basename(arguments[0]) in SHELL_NAMES
    else:
        return interpreter in SHELL_NAMES
