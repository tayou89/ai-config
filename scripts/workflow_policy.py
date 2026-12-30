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
import hashlib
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
from plain_files import is_single_plain_file

POLICY_FILE = ".agent-workflow.json"
GIT_DIRECTORY_NAME = ".git"
COMMONDIR_FILE = "commondir"
GIT_SETTINGS_FILE_NAME = "config"
WORKTREE_SETTINGS_FILE_NAME = "config.worktree"
SCRATCH_ROOT = "/tmp/claude-{uid}"
SESSION_SCRATCHPAD_FOLDER = "s"
GIT_LOCATION_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE")
RESTORE_FOLDER = "branch-sweep"
NO_ORIGINAL_CHECKOUT_MESSAGE = (
    "{folder} has no original checkout: its repository keeps its Git folder elsewhere, as a submodule does"
)
_HOOKS_FOLDER_NAME = "hooks"
_SCRATCHPAD_NUMBER_DIGITS = 12
_SCRATCHPAD_HASH_LENGTH = 16
_HEXADECIMAL_BASE = 16
_SESSION_FOLDER_DEPTH = 2
_SAMPLE_HOOK_SUFFIX = ".sample"
# Git lists the files of a repository's index and work tree with no file monitor, which a global setting may name.
_LISTING_OPTIONS = ("-c", "core.fsmonitor=false", "ls-files", "-z")
_INDEX_LISTING_OPTIONS = (*_LISTING_OPTIONS, "--stage")
_UNTRACKED_LISTING_OPTIONS = (*_LISTING_OPTIONS, "--others")
_SUBMODULE_ENTRY_PREFIX = "160000 "
_FOLDER_ENTRY_SUFFIX = "/"
_LINK_CHECKED_FOLDERS = ("refs", "logs")
_FOLDER_LINK_CHECKED_FOLDERS = ("objects",)
_REPOSITORY_PLACE_QUERIES = ("--show-toplevel", "--git-dir", "--git-common-dir")
_ABSOLUTE_PATHS_OPTION = "--path-format=absolute"
_NAME_LIST_OPTIONS = ("--name-only", "--list", "-z")
_NAME_SEPARATOR = "\0"
_STANDARD_INPUT = "-"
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
_SESSION_REPOSITORY_VARIABLES = _SUBMODULE_CLEARED_VARIABLES | frozenset(
    {"GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_EXEC_PATH"},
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


def has_session_repository_variable() -> bool:
    """Whether the session's own environment gives Git a variable that moves its repository, objects, or index, adds
    settings, or picks another git: the repository variables Git clears for a submodule (`git rev-parse
    --local-env-vars`) and the settings and program ones, which a line cannot change; other variables, such as the
    editor one Claude Code sets, stay the session's own (review of the code, 2026-12-30)."""
    return any(name in os.environ for name in _SESSION_REPOSITORY_VARIABLES)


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


def is_scratch_path(path: str) -> bool:
    """Whether a path, links resolved, lies inside this account's Claude Code scratch root, where every session keeps
    its temporary folder, so a copy or repository there is a session's own rather than the user's (decision
    2026-12-27: `연습용 저장소는 예야`, and the approved row on a test clone there). The root must be a real folder, so
    a link put in its place cannot make the user's folders look temporary."""
    root = SCRATCH_ROOT.format(uid=os.getuid())
    scratch = os.path.realpath(root)

    return not os.path.islink(root) and os.path.realpath(path).startswith(f"{scratch}{os.sep}")


def is_session_scratch_path(path: str, session_id: str | None) -> bool:
    """Whether a path, links resolved, lies inside one of a session's own temporary folders in the scratch root:
    `<project>/<session id>` and `s/<number>` (`find_session_scratchpad_number`), which its subagents share, since
    they run under its session id. The user approved practice repositories only in a session's own temporary folder,
    so one in another session's stays asked (decision 2026-12-27: `연습용 저장소는 예야`; the master's reading,
    2026-12-30); a session id that is missing or no plain folder name matches no folder."""
    if session_id and _is_folder_name(session_id) and is_scratch_path(path):
        scratch = os.path.realpath(SCRATCH_ROOT.format(uid=os.getuid()))
        parts = Path(os.path.realpath(path)).relative_to(scratch).parts
        is_numbered = len(parts) >= _SESSION_FOLDER_DEPTH and parts[0] == SESSION_SCRATCHPAD_FOLDER
        own_name = find_session_scratchpad_number(session_id) if is_numbered else session_id

        return len(parts) >= _SESSION_FOLDER_DEPTH and parts[1] == own_name
    else:
        return False


def _is_folder_name(name: str) -> bool:
    return Path(name).name == name and name != os.pardir


def find_session_scratchpad_number(session_id: str) -> str:
    """The number of a session's scratchpad folder, `s/<number>/scratchpad` in the scratch root: the first 16
    hexadecimal digits of the SHA-256 of its session id, as a number, kept to its last 12 decimal digits. Claude Code
    does not document it; it matched all 14 such folders on this computer against the sessions that made them
    (Claude Code 2.1.357, observed 2026-12-30), and a folder it does not match counts as another session's."""
    digest = hashlib.sha256(session_id.encode()).hexdigest()[:_SCRATCHPAD_HASH_LENGTH]

    return str(int(digest, _HEXADECIMAL_BASE) % 10**_SCRATCHPAD_NUMBER_DIGITS).zfill(_SCRATCHPAD_NUMBER_DIGITS)


def is_scratch_repository(root: Path) -> bool:
    """A repository in the scratch root whose Git folder is its own (`has_own_git_folder`), so its commits and
    branches stay in that folder; a copy there whose `.git` leads to another repository is that repository."""
    return is_scratch_path(str(root)) and has_own_git_folder(root)


def is_session_scratch_repository(root: Path, session_id: str | None) -> bool:
    """A repository in one of a session's own temporary folders (`is_session_scratch_path`) whose Git folder is its
    own (`has_own_git_folder`)."""
    return is_session_scratch_path(str(root), session_id) and has_own_git_folder(root)


def has_own_git_folder(root: Path) -> bool:
    """Whether a repository keeps its Git folder as a real folder of its own: not a link, which may lead to another
    repository, not a worktree's Git folder, whose `commondir` file sends commits to another repository's objects
    (gitrepository-layout(5)), and with no link among its entries or under `refs` and `logs`, since a linked `refs`
    or `objects` folder moves another repository's branches when Git commits here (code review, 2026-12-29), nor a
    file shared with another place (`_holds_links`). A folder the system cannot examine counts as not its own."""
    git_folder = root / GIT_DIRECTORY_NAME

    try:
        is_own = is_original_checkout(root) and not git_folder.is_symlink()
        has_links = is_own and _holds_links(git_folder)
    except OSError:
        return False
    else:
        return is_own and not has_links and not os.path.lexists(git_folder / COMMONDIR_FILE)


def has_active_hooks(root: Path) -> bool:
    """Whether a repository's hooks folder holds a hook Git may run, any entry other than the samples `git init`
    copies, so a commit there runs code the command line does not show; a hooks entry the system cannot list, such
    as a file in the folder's place, counts as one."""
    hooks = root / GIT_DIRECTORY_NAME / _HOOKS_FOLDER_NAME

    try:
        return any(not entry.name.endswith(_SAMPLE_HOOK_SUFFIX) for entry in hooks.iterdir())
    except FileNotFoundError:
        return False
    except OSError:
        return True


def holds_nested_repositories(root: Path) -> bool:
    """Whether a repository's index holds a submodule or its work tree an untracked folder with a Git entry of its own,
    which `git ls-files --others` lists as a folder rather than its files: when Git reads such a repository's state
    while it reads, stages, or commits this one, it may run the programs that repository's own settings name, as its
    `core.fsmonitor`, which a `git status` here ran in a review of the code (2026-12-30). A listing Git cannot give
    raises GitReadError."""
    tracked = _list_entries(root, _INDEX_LISTING_OPTIONS)
    untracked = _list_entries(root, _UNTRACKED_LISTING_OPTIONS)
    submodules = [entry for entry in tracked if entry.startswith(_SUBMODULE_ENTRY_PREFIX)]
    folders = [entry for entry in untracked if entry.endswith(_FOLDER_ENTRY_SUFFIX)]

    return bool(submodules) or any(os.path.lexists(root / folder / GIT_DIRECTORY_NAME) for folder in folders)


def _list_entries(root: Path, options: tuple[str, ...]) -> list[str]:
    """The entries a `git ls-files -z` listing names; one Git cannot give raises GitReadError."""
    listing = _run_git(root, list(options))

    if listing is None or listing.returncode != 0:
        raise GitReadError(f"could not list the files of {root}: {_describe_git_failure(listing)}")
    else:
        return [entry for entry in listing.stdout.split(_NAME_SEPARATOR) if entry]


def _holds_links(git_folder: Path) -> bool:
    """Whether a link sits among a Git folder's entries, anywhere under `refs` and `logs`, or as a folder under
    `objects`, where Git writes new objects, or a file there has another name elsewhere (a hard link), so a commit
    here would change that other file too, as a hard-linked `COMMIT_EDITMSG` would, and a write to that other name
    would change this repository's settings (review of the code, 2026-12-30); `objects`, which `git clone --local`
    links, holds files Git never changes. A folder the walk cannot read raises (`_raise_walk_error`), so it never
    passes unseen."""
    entries = list(git_folder.iterdir())
    nested = [
        Path(folder) / name
        for top in _LINK_CHECKED_FOLDERS
        for folder, folders, files in os.walk(git_folder / top, onerror=_raise_walk_error)
        for name in [*folders, *files]
    ]
    object_folders = [
        Path(folder) / name
        for top in _FOLDER_LINK_CHECKED_FOLDERS
        for folder, folders, _ in os.walk(git_folder / top, onerror=_raise_walk_error)
        for name in folders
    ]
    regular_files = [path for path in [*entries, *nested] if path.is_file()]

    return any(entry.is_symlink() for entry in [*entries, *nested, *object_folders]) or not all(
        map(is_single_plain_file, regular_files)
    )


def _raise_walk_error(error: OSError) -> None:
    """Stop a walk at a folder it cannot read; a folder that is not there, as `logs` before the first commit, holds
    nothing to check."""
    if not isinstance(error, FileNotFoundError):
        raise error


def find_git_repository(folder: str) -> Path | None:
    """The repository Git itself finds for a folder, links resolved, when its Git folder and the common Git folder
    its commits and branches go to are both that repository's own `.git`; None when Git finds none or finds one
    elsewhere. Git, not a walk up the written path, decides, since a link inside a repository may lead Git to
    another one and a Git folder Git does not accept sends it to the repository above (review of the plan and code,
    2026-12-30)."""
    real_folder = os.path.realpath(folder)
    command = ["git", "-C", real_folder, "rev-parse", _ABSOLUTE_PATHS_OPTION, *_REPOSITORY_PLACE_QUERIES]
    result = _run_git_command(command)
    places = result.stdout.splitlines() if result is not None and result.returncode == 0 else []

    if len(places) == len(_REPOSITORY_PLACE_QUERIES):
        toplevel, git_folder, common_folder = places
        own_folder = os.path.realpath(Path(toplevel) / GIT_DIRECTORY_NAME)
        is_own = os.path.realpath(git_folder) == own_folder and os.path.realpath(common_folder) == own_folder

        return Path(toplevel) if is_own else None
    else:
        return None


def list_setting_names(config: Path) -> list[str]:
    """The setting names one Git settings file holds, read with `--file` alone, so no other file is read and no
    program the settings name runs; a file that cannot be read raises GitReadError, and a missing one holds none."""
    result = _run_git_command(["git", "config", "--file", str(config), *_NAME_LIST_OPTIONS])

    if result is not None and result.returncode == 0:
        return _split_setting_names(result.stdout)
    elif not os.path.lexists(config):
        return []
    else:
        raise GitReadError(f"git could not read the settings in {config}: {_describe_git_failure(result)}")


def list_text_setting_names(text: str) -> list[str]:
    """The setting names Git reads from settings text, given on its input, so a write can be judged by what the file
    will hold rather than by the words written; text Git cannot read raises GitReadError."""
    result = _run_git_command(["git", "config", "--file", _STANDARD_INPUT, *_NAME_LIST_OPTIONS], stdin_text=text)

    if result is not None and result.returncode == 0:
        return _split_setting_names(result.stdout)
    else:
        raise GitReadError(f"git could not read the settings text: {_describe_git_failure(result)}")


def _split_setting_names(output: str) -> list[str]:
    return [name for name in output.split(_NAME_SEPARATOR) if name]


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
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            command,
            input=stdin_text,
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
