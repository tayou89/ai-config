"""The Git workflow a repository records in .agent-workflow.json.

Repositories that give every writing task its own worktree name their mode
there, with the base branch and the checks that guard it. The merge and
integration tools read the file from the base branch as fetched, so a task
branch cannot loosen its own gate; the hooks read the original checkout's
copy, which needs no Git command.

A repository that commits straight to its base branch records the direct
mode, and a team's repository records the team mode in a copy Git does not
track; neither uses worktrees, so the hooks leave them alone and the shell
guard asks before a merge there. A repository without the file records no
workflow at all: the commit wrapper commits nothing there until one is
recorded (user decision, 2026-11-17).
"""

from __future__ import annotations

import errno
import json
import os
import re
import shlex
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from integration_commands import BRANCH_REF_PREFIX, PULL_HEAD_REF, REMOTE, CommandError

POLICY_FILE = ".agent-workflow.json"
GIT_DIRECTORY_NAME = ".git"
GIT_LOCATION_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE")
RESTORE_FOLDER = "branch-sweep"
NO_ORIGINAL_CHECKOUT_MESSAGE = (
    "{folder} has no original checkout: its repository keeps its Git folder elsewhere, as a submodule does"
)
_MODE_KEY = "mode"
_BASE_KEY = "base"
_REQUIRED_CHECKS_KEY = "requiredChecks"
_CHECK_COMMANDS_KEY = "checkCommands"
_CLEANUP_IGNORED_KEY = "cleanupIgnored"
_ENCODING = "utf-8"
_GIT_TIMEOUT_SECONDS = 10
_RESTORE_TIME_FORMAT = "%Y%m%dT%H%M%SZ"
_NO_PULL_MARK = "-"
_CLEANUP_EXCEPTION_PREFIX = "!"
_CLEANUP_COMMENT_PREFIX = "#"
_NULL_CHARACTER = "\0"
_ESCAPE = "\\"
_TRAILING_BLANKS = " \t"
_PATTERN_SYNTAX = "*?/"
_ESCAPED_CHARACTER = re.compile(r"\\(.)", re.DOTALL)
_CHARACTER_RANGE = re.compile(r"\[!?\]?[^\]]*\]")
_LITERAL_STAND_IN = "x"
_FILTER_SECTION = "filter."
_FILTER_SETTING_PATTERN = r"^filter\..*\.(clean|process)$"
_FILTER_OFF_SETTINGS = ("clean=", "process=", "required=false")
_CONFIG_OPTION = "-c"
_CONFIG_VALUE_SEPARATOR = "="
_CONFIG_NOT_FOUND = 1
_KEY_SEPARATOR = "."
_KEY_END = "\n"
_LINE_END = "\n"
_NO_FILE_MONITOR_OPTIONS = (_CONFIG_OPTION, "core.fsmonitor=false")
_SUBMODULE_MODE = "160000"
_INDEX_FIELD_SEPARATOR = " "
_INDEX_PATH_SEPARATOR = "\t"
_WHOLE_FOLDER_PATHSPEC = "."
_SUBMODULE_CLEARED_VARIABLES = frozenset(
    {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_CONFIG",
        "GIT_DIR",
        "GIT_GRAFT_FILE",
        "GIT_IMPLICIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_NO_REPLACE_OBJECTS",
        "GIT_OBJECT_DIRECTORY",
        "GIT_PREFIX",
        "GIT_REPLACE_REF_BASE",
        "GIT_SHALLOW_FILE",
        "GIT_WORK_TREE",
    },
)


class WorkflowMode(str, Enum):
    PULL_REQUEST = "pull-request"
    LOCAL_INTEGRATION = "local-integration"
    DIRECT = "direct"
    TEAM = "team"

    @property
    def is_worktree_mode(self) -> bool:
        """Whether every writing task gets its own worktree and the original checkout stays read-only."""
        return self in (WorkflowMode.PULL_REQUEST, WorkflowMode.LOCAL_INTEGRATION)


class PolicyError(Exception):
    """The workflow file exists but does not say what the tools need."""


class GitReadError(CommandError):
    """Git, or a file Git keeps for a worktree, could not answer what a guard or tool needs.

    This is not the same as there being nothing to find, so a guard refuses the call instead of reading it as safe
    (user decision, 2026-11-24), and the tools, which already stop on a CommandError, stop as before.
    """


@dataclass(frozen=True)
class WorkflowPolicy:
    mode: WorkflowMode
    base: str
    required_checks: tuple[str, ...]
    check_commands: tuple[tuple[str, ...], ...]
    cleanup_ignored: tuple[str, ...]


def parse_policy(text: str, source: str) -> WorkflowPolicy:
    """Read the file's JSON; a pull-request policy without required checks is an error, since no check is no gate."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise PolicyError(f"{source} is not valid JSON: {error}") from error
    else:
        policy = WorkflowPolicy(
            mode=_read_mode(data, source),
            base=_read_text(data, _BASE_KEY, source),
            required_checks=_read_texts(data, _REQUIRED_CHECKS_KEY, source),
            check_commands=_read_commands(data, source),
            cleanup_ignored=_read_texts(data, _CLEANUP_IGNORED_KEY, source),
        )

        _check_mode_fields(policy, source)
        return policy


def read_checkout_policy(root: Path) -> WorkflowPolicy | None:
    """The policy in a checkout's working tree, or None when the repository records none; something other than a
    file in its place raises PolicyError, since the repository may record one there that cannot be read."""
    path = root / POLICY_FILE

    if path.is_file():
        return parse_policy(_read_policy_text(path), str(path))
    elif os.path.lexists(path):
        raise PolicyError(f"{path} is not a file")
    else:
        return None


def read_committed_policy(root: Path, ref: str) -> WorkflowPolicy | None:
    """The policy as committed at a ref such as refs/remotes/origin/main, or None when that commit has no file."""
    result = _run_git(root, ["show", f"{ref}:{POLICY_FILE}"])

    if result is not None and result.returncode == 0:
        return parse_policy(result.stdout, f"{POLICY_FILE} at {ref}")
    else:
        return None


def find_repository_root(path: Path) -> Path | None:
    """The nearest folder at or above a path holding `.git`: a folder in an original checkout, a file in a worktree.

    Callers pass any word of a command that may be a path, so a name no file can have, such as one longer than the
    system allows, counts as missing (os.path.exists) instead of raising as pathlib does. The `.git` entry of an
    existing folder is read strictly: one that is there but cannot be examined, such as a link that loops, counts as
    there, and one the system cannot examine at all raises GitReadError, so a damaged repository never reads as a
    folder outside any repository (user decision, 2026-11-24).
    """
    existing = next((folder for folder in [path, *path.parents] if os.path.exists(folder)), None)
    folders = [existing, *existing.parents] if existing else []

    return next((folder for folder in folders if has_git_entry(folder)), None)


def has_git_location_variable() -> bool:
    """Whether the environment names a repository for Git through its location variables, as Git reads them."""
    return any(name in os.environ for name in GIT_LOCATION_VARIABLES)


def has_git_entry(folder: Path) -> bool:
    """Whether the folder itself holds a `.git` entry, read without following it, so a broken link counts; an entry
    the system cannot examine raises GitReadError."""
    try:
        os.lstat(folder / GIT_DIRECTORY_NAME)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as error:
        if error.errno == errno.ENAMETOOLONG:
            return False
        else:
            raise GitReadError(f"{folder / GIT_DIRECTORY_NAME} cannot be examined: {error}") from error
    else:
        return True


def read_common_git_directory(root: Path) -> Path:
    """The Git folder a checkout shares with its worktrees. Raises GitReadError when Git cannot tell."""
    result = _run_git(root, ["rev-parse", "--path-format=absolute", "--git-common-dir"])

    if result is not None and result.returncode == 0:
        return Path(result.stdout.strip())
    else:
        raise GitReadError(f"Git could not find the repository folder of {root}: {_describe_git_failure(result)}")


class RestoreSide(str, Enum):
    LOCAL = "local"
    REMOTE = "remote"


def format_restore_line(
    side: RestoreSide,
    name: str,
    tip: str,
    kind: str,
    pull_number: int | None,
    git_command: Sequence[str],
    follow_up: Sequence[Sequence[str]] = (),
) -> str:
    """One restore-list line: what is deleted and the commands that bring it back, run as `git_command` (`git`, or
    `git -C <checkout>`). A tip a squash merge left out of the base lives on only in its pull request's head ref once
    Git prunes it, so the line fetches that ref first; `follow_up` runs after the branch is back."""
    fetch = [[*git_command, "fetch", REMOTE, PULL_HEAD_REF.format(number=pull_number)]] if pull_number else []
    restore = (
        [[*git_command, "branch", name, tip]]
        if side == RestoreSide.LOCAL
        else [[*git_command, "push", REMOTE, f"{tip}:{BRANCH_REF_PREFIX}{name}"]]
    )
    pull = f"#{pull_number}" if pull_number else _NO_PULL_MARK

    steps = [*fetch, *restore, *follow_up]

    return f"{side.value} {name} {tip} {kind} {pull}: {' && '.join(shlex.join(step) for step in steps)}"


def write_restore_list(root: Path, lines: Sequence[str]) -> Path:
    """Append what a tool is about to delete, each with the command that brings it back, to a dated file in the Git
    folder the checkout shares with its worktrees, which removing a worktree leaves in place; write it before
    deleting."""
    folder = read_common_git_directory(root) / RESTORE_FOLDER
    path = folder / f"{time.strftime(_RESTORE_TIME_FORMAT, time.gmtime())}.txt"

    folder.mkdir(exist_ok=True)
    with path.open("a", encoding=_ENCODING) as restore:
        restore.write("\n".join(lines) + "\n")
    return path


def read_original_checkout(root: Path) -> Path | None:
    """The original checkout that a worktree, or the original checkout itself, belongs to; None for a repository whose
    Git folder lies elsewhere, such as a submodule's. Raises GitReadError when Git cannot tell."""
    common = read_common_git_directory(root)

    if is_original_checkout(common.parent):
        return common.parent
    else:
        return None


def read_original_policy(original: Path) -> WorkflowPolicy | None:
    """The policy committed on the original checkout's branch, which no task branch can change."""
    if is_original_checkout(original):
        return read_committed_policy(original, "HEAD")
    else:
        return None


def is_original_checkout(root: Path) -> bool:
    """Whether a repository root is the checkout the repository was cloned into, not a linked worktree."""
    return (root / GIT_DIRECTORY_NAME).is_dir()


def check_cleanup_patterns(patterns: Sequence[str], source: str) -> None:
    """Git takes these patterns on its command line, which skips the .gitignore file grammar, so the parts of it a
    reader expects are refused rather than read as names. Only the cleanup tool calls this: the hooks read the same
    file and refuse the calls they cannot judge when reading it fails.
    """
    findings = [(pattern, _find_cleanup_pattern_problem(pattern)) for pattern in patterns]
    refused = [f"{pattern!r} {problem}" for pattern, problem in findings if problem]

    if refused:
        raise PolicyError(
            f"{source} lists {_CLEANUP_IGNORED_KEY!r} patterns this tool cannot use: {'; '.join(refused)}"
        )


def list_filter_drivers(git_command: Sequence[str], environment: Mapping[str, str] | None = None) -> frozenset[str]:
    """The filters the settings give a program that runs on a working-tree file, which `git status`, `git add`, and
    `git hash-object --path` start for a file the attributes name, listed without running any; `git_command` starts
    Git as the caller does, such as `git -C <folder>` with a line's global options, in `environment`, the
    caller's own when None. Raises GitReadError when Git cannot answer."""
    result = _run_git_command([*git_command, "config", "-z", "--get-regexp", _FILTER_SETTING_PATTERN], environment)

    if result is not None and result.returncode in (0, _CONFIG_NOT_FOUND):
        keys = [entry.split(_KEY_END, 1)[0] for entry in result.stdout.split(_NULL_CHARACTER) if entry]
        return frozenset(key[len(_FILTER_SECTION) : key.rindex(_KEY_SEPARATOR)] for key in keys)
    else:
        raise GitReadError(f"git could not list the filter programs: {_describe_git_failure(result)}")


def list_filter_off_options(git_command: Sequence[str]) -> list[str]:
    """Options that give every filter the settings name an empty command, for a guard that only judges, since
    `git status` runs a filter on a file whose saved timestamps no longer match and neither `core.fsmonitor=false`
    nor `--no-optional-locks` stops it (checked with Git 2.54, 2026-12-02). The filters each checked-out submodule's
    settings name, nested ones included, are turned off too: `git status` runs them in the submodule's own Git, which
    takes the `-c` settings of the Git that started it (checked with Git 2.54, 2026-12-02). Raises GitReadError when
    Git cannot list the filters or the submodules, or when a filter's name holds `=` and so cannot be named in an
    option."""
    drivers = sorted(_list_nested_filter_drivers(git_command, set(), None))

    _check_settable_filter_names(drivers)
    return [
        option
        for driver in drivers
        for setting in _FILTER_OFF_SETTINGS
        for option in (_CONFIG_OPTION, f"{_FILTER_SECTION}{driver}.{setting}")
    ]


def _list_nested_filter_drivers(
    git_command: Sequence[str],
    visited: set[str],
    environment: Mapping[str, str] | None,
) -> set[str]:
    """The filters of the repository `git_command` reads and of each checked-out submodule below it. A submodule is
    read with the caller's options and its own Git folder, as the Git that `git status` starts there reads it, which
    drops the variables that name the caller's repository, such as `GIT_INDEX_FILE`, and keeps the settings the
    caller passes on (`sanitize_repo_env` in Git 2.54's run-command.c, read in the review of the code, 2026-12-02)."""
    drivers = set(list_filter_drivers(git_command, environment))
    submodule_environment = {
        name: value for name, value in os.environ.items() if name not in _SUBMODULE_CLEARED_VARIABLES
    }

    for folder in _list_checked_out_submodules(git_command, environment):
        if os.path.realpath(folder) not in visited:
            visited.add(os.path.realpath(folder))
            submodule_command = [
                *git_command,
                "-C",
                folder,
                f"--git-dir={os.path.join(folder, GIT_DIRECTORY_NAME)}",
                f"--work-tree={folder}",
            ]

            drivers.update(_list_nested_filter_drivers(submodule_command, visited, submodule_environment))
    return drivers


def _list_checked_out_submodules(git_command: Sequence[str], environment: Mapping[str, str] | None) -> list[str]:
    """The folders of the submodules the index names whose folder holds a Git folder or link, the ones `git status`
    looks into. The index is read with the file monitor off, which reading it may otherwise start, and through a
    plain path rather than `:/`, which a line's `--literal-pathspecs` would turn into a file name."""
    location = _run_git_command([*git_command, "rev-parse", "--show-toplevel", "--show-cdup"], environment)
    lines = location.stdout.split(_LINE_END) if location is not None and location.returncode == 0 else []

    if len(lines) >= 2:
        top, up = lines[0], lines[1] or _WHOLE_FOLDER_PATHSPEC
        index = _run_git_command(
            [*git_command, *_NO_FILE_MONITOR_OPTIONS, "ls-files", "--stage", "-z", "--full-name", "--", up],
            environment,
        )

        if index is not None and index.returncode == 0:
            paths = {
                entry.split(_INDEX_PATH_SEPARATOR, 1)[1]
                for entry in index.stdout.split(_NULL_CHARACTER)
                if entry.split(_INDEX_FIELD_SEPARATOR, 1)[0] == _SUBMODULE_MODE
            }
            folders = [os.path.join(top, path) for path in sorted(paths)]

            return [folder for folder in folders if os.path.lexists(os.path.join(folder, GIT_DIRECTORY_NAME))]
        else:
            raise GitReadError(f"git could not list the submodules: {_describe_git_failure(index)}")
    else:
        raise GitReadError(f"git could not find the top of the working tree: {_describe_git_failure(location)}")


def _check_settable_filter_names(drivers: Sequence[str]) -> None:
    unsettable = [driver for driver in drivers if _CONFIG_VALUE_SEPARATOR in driver]

    if unsettable:
        raise GitReadError(f"a filter named {', '.join(unsettable)} cannot be turned off for a read")


def _run_git(root: Path, arguments: list[str]) -> subprocess.CompletedProcess[str] | None:
    return _run_git_command(["git", "-C", str(root), *arguments])


def _run_git_command(
    command: list[str],
    environment: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding=_ENCODING,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
            env=None if environment is None else dict(environment),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _describe_git_failure(result: subprocess.CompletedProcess[str] | None) -> str:
    if result is None:
        return "git did not run or did not finish in time"
    else:
        return result.stderr.strip() or f"exit code {result.returncode}"


def _read_mode(data: Any, source: str) -> WorkflowMode:
    text = _read_text(data, _MODE_KEY, source)

    try:
        return WorkflowMode(text)
    except ValueError as error:
        modes = ", ".join(mode.value for mode in WorkflowMode)
        raise PolicyError(f"{source} names the mode {text!r}; use one of {modes}") from error


def _read_text(data: Any, key: str, source: str) -> str:
    value = data.get(key) if isinstance(data, dict) else None

    if isinstance(value, str) and value:
        return value
    else:
        raise PolicyError(f"{source} needs a text value for {key!r}")


def _read_texts(data: Any, key: str, source: str) -> tuple[str, ...]:
    value = data.get(key, []) if isinstance(data, dict) else []

    if isinstance(value, list) and all(isinstance(item, str) and item for item in value):
        return tuple(value)
    else:
        raise PolicyError(f"{source} needs a list of names for {key!r}")


def _read_commands(data: Any, source: str) -> tuple[tuple[str, ...], ...]:
    value = data.get(_CHECK_COMMANDS_KEY, []) if isinstance(data, dict) else []

    if isinstance(value, list) and all(_is_command(command) for command in value):
        return tuple(tuple(command) for command in value)
    else:
        raise PolicyError(f"{source} needs {_CHECK_COMMANDS_KEY!r} as a list of commands, each a list of words")


def _check_mode_fields(policy: WorkflowPolicy, source: str) -> None:
    if policy.mode == WorkflowMode.PULL_REQUEST and not policy.required_checks:
        raise PolicyError(f"{source} lists no {_REQUIRED_CHECKS_KEY!r}, so no merge could be checked")
    elif policy.mode == WorkflowMode.LOCAL_INTEGRATION and not policy.check_commands:
        raise PolicyError(f"{source} lists no {_CHECK_COMMANDS_KEY!r}, so no integration could be checked")


def _read_policy_text(path: Path) -> str:
    """A file that cannot be read records no usable workflow, which the callers report like a malformed one."""
    try:
        return path.read_text(encoding=_ENCODING)
    except (OSError, UnicodeDecodeError) as error:
        raise PolicyError(f"{path} cannot be read: {error}") from error


def _find_cleanup_pattern_problem(pattern: str) -> str | None:
    if pattern.startswith(_CLEANUP_EXCEPTION_PREFIX):
        return f"starts with {_CLEANUP_EXCEPTION_PREFIX!r}, an exception the list does not support"
    elif pattern.startswith(_CLEANUP_COMMENT_PREFIX):
        return f"starts with {_CLEANUP_COMMENT_PREFIX!r}, a comment in .gitignore; escape it with a backslash"
    elif _NULL_CHARACTER in pattern:
        return "holds a null character"
    elif _has_unescaped_trailing_blank(pattern):
        return "ends in an unescaped space or tab, which this list refuses; escape a kept space with a backslash"
    elif _has_lone_trailing_escape(pattern):
        return "ends in a backslash that escapes nothing, so it matches no file"
    elif _is_wildcard_only(pattern):
        return "names no file or folder, only wildcards, character ranges, or slashes"
    else:
        return None


def _count_trailing_escapes(text: str) -> int:
    return len(text) - len(text.rstrip(_ESCAPE))


def _has_unescaped_trailing_blank(pattern: str) -> bool:
    """A single trailing blank is escaped by an odd run of backslashes before it; any other trailing blank is not."""
    kept = pattern.rstrip(_TRAILING_BLANKS)
    blanks = len(pattern) - len(kept)
    is_escaped = blanks == 1 and _count_trailing_escapes(kept) % 2 == 1

    return blanks > 0 and not is_escaped


def _has_lone_trailing_escape(pattern: str) -> bool:
    return _count_trailing_escapes(pattern) % 2 == 1


def _is_wildcard_only(pattern: str) -> bool:
    """An escaped character is part of a name, and a character range such as `[a-z]` stands for any letter in it."""
    literal = _ESCAPED_CHARACTER.sub(_LITERAL_STAND_IN, pattern)
    unranged = _CHARACTER_RANGE.sub("", literal)

    return all(character in _PATTERN_SYNTAX for character in unranged)


def _is_command(command: Any) -> bool:
    return isinstance(command, list) and bool(command) and all(isinstance(word, str) and word for word in command)
