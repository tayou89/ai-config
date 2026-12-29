"""Record the file contents each Claude session writes, so a commit can keep only its own lines.

The hook (session-writes-hook.py) snapshots files before and after every tool
call that can write them and appends one event per changed file to the
session's record. Contents go into the repository's object store with
`git hash-object -w`, as `git stash` does, so the record holds only object
names; a command's snapshot only names files too large to track line by
line, and a repository in a trash folder gets no snapshot
(find_covered_root, _list_snapshot_blobs). Snapshots per command follow
Jujutsu, which snapshots the working copy at every command. The commit
wrapper reads a file's history back with load_file_history().

Sessions share one folder, and a snapshot cannot tell who wrote a change made
while a call ran. So a write counts as the session's only on positive
evidence: an Edit or Write whose own reported change turns its before snapshot
into its after snapshot exactly, or any other write that no other session's
write, unknown write, or call still running overlaps in time. Every other
write is contested, and the commit wrapper asks about its changes instead of
guessing. Evidence that cannot be read back stops the commit rather than being
skipped, since a missing record of another session would hand its change to
this one.

A snapshot that cannot be taken raises SessionWritesError instead of
returning an empty one: an empty snapshot would read as "nothing was dirty"
and hand another session's uncommitted lines to this session. The hook then
records what that snapshot would have covered as an UnknownWrite over the
call's time, so the call keeps contesting the writes that overlap it without
counting as running once it has ended. File contents are kept as bytes end to
end (decoded with surrogateescape), so line endings and undecodable bytes
survive the round trip.

A session can take over files another session handed it with their changes
uncommitted (`adopt`): that session's recorded writes to those files, up to
the takeover, then count as this session's own, and so, in turn, do the
writes it took over itself. Lines of any other session stay theirs, and so
do the handing session's writes after the takeover.

Usage (list what --own-lines would leave out, or take over another session's
recorded writes to files it handed over):
    session_writes.py report <file1> [<file2> ...]
    session_writes.py adopt --from <session> <file1> [<file2> ...]
"""

from __future__ import annotations

import bisect
import functools
import json
import math
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, BinaryIO

from command_reading import (
    CLEANUP_SCRIPT_NAME,
    JOBS_NAME,
    gives_only_display_settings,
    is_cleanup_preview,
    is_display_git_setting,
    is_jobs_listing,
)
from folder_owner import FROM_OPTION, TAKE_COMMAND, find_linked_worktree
from folder_owner import main as run_folder_owner
from orca_calls import is_orca_call, writes_no_folder
from own_lines import (
    CommitPoint,
    ContestedLine,
    FileHistory,
    RecordedWrite,
    build_own_content,
    list_foreign_lines,
    make_base_content,
)
from path_listing import list_matching_paths
from session_lineage import (
    CLI_SESSION_VARIABLE,
    CallReference,
    SessionIdError,
    complete_session_id,
    find_session_record,
    list_running_calls,
    read_cli_session_id,
)
from shell_command import (
    GH_CONFIG_VARIABLES,
    PYTHON_PATTERN,
    CommandCall,
    GitCommand,
    expand_shell_command,
    find_script_index,
    parse_git_command,
)
from workflow_policy import GitReadError, has_git_entry, has_git_location_variable, list_filter_drivers
from workflow_policy import find_repository_root as find_marked_repository

_CONFIG_DIRECTORY_VARIABLE = "CLAUDE_CONFIG_DIR"
_DEFAULT_CONFIG_DIRECTORY = "~/.claude"
_RECORD_DIRECTORY_NAME = "session-writes"
_RECORD_SUFFIX = ".jsonl"
_PENDING_SUFFIX = ".pending.json"
_STARTED_FILE = "started"
_PROJECTS_DIRECTORY_NAME = "projects"
_SUBAGENTS_DIRECTORY_NAME = "subagents"
_TRANSCRIPT_SUFFIX = ".jsonl"
_TOOL_USE_MARKER = '"tool_use"'
_TOOL_RESULT_MARKER = '"tool_result"'
_TOOL_USE_TYPE = "tool_use"
_TOOL_RESULT_TYPE = "tool_result"
_RECORDED_TOOLS = frozenset({"Edit", "Write", "NotebookEdit", "Bash", "Monitor", "mcp__terminal__run_in_terminal"})
_TIMESTAMP_KEY = "timestamp"
_UTC_SUFFIX = "Z"
_UTC_OFFSET = "+00:00"
_UNKNOWN_TIME = 0.0
_INCOMPLETE_RECORD_WARNING = (
    "Note: this session's write record started after its first tool call, so lines it wrote earlier count as "
    "not its own here; the commit wrapper skips its own-lines check for this session."
)
_RECORD_LIFETIME_SECONDS = 14 * 24 * 60 * 60
_PENDING_LIFETIME_SECONDS = 60 * 60
_OVERLAP_MARGIN_SECONDS = 2.0
RECORD_FORMAT = 2
_EARLIEST_RECORD_FORMAT = 1
_PENDING_TOOL = "pending"
_RECORD_LINE_END = "\n"
_RECORD_LINE_END_BYTES = b"\n"
_ROOT_FIELD = "root"
_BLOBS_FIELD = "blobs"
_TIME_FIELD = "time"
_APPROVALS_FILE = "approved-includes.jsonl"
_OFFERS_FILE = "offered-includes.jsonl"
_ADOPTIONS_FILE = "adopted.jsonl"
_PATH_FIELD = "path"
_SENDER_FIELD = "from"
_ADOPT_COMMAND = "adopt"
_FROM_OPTION = "--from"
_EXIT_ADOPT_FAILED = 1
INDEX_VARIABLE = "GIT_INDEX_FILE"
_LITERAL_PATHSPECS_VARIABLE = "GIT_LITERAL_PATHSPECS"
_INDEX_ENTRY_SEPARATOR = "\t"
_APPROVAL_LIFETIME_SECONDS = 30 * 60
_EDITING_TOOLS = frozenset({"Edit", "Write", "NotebookEdit"})
_KIND_FIELD = "kind"
_UNKNOWN_KIND = "unknown"
_MAX_TRACKED_BYTES = 1024 * 1024
_GIT_TIMEOUT_SECONDS = 10
_GIT_TRUE = "true"
_UNKNOWN_REVISION_EXIT_CODE = 1
_RENAME_OR_COPY_STATUSES = "RC"
_REPORT_COMMAND = "report"
_HEAD_REVISION = "HEAD"
_FILE_COMMIT_FORMAT = "--format=%H %ct %P"
_COMMIT_TIME_RESOLUTION_SECONDS = 1.0
_TEXT_ENCODING = "utf-8"
_LOSSLESS_ERRORS = "surrogateescape"
_EXIT_USAGE = 4
_SCRIPTS_DIRECTORY = Path(__file__).resolve().parent
_COMMIT_WRAPPER_NAME = "claude-commit.py"
_SESSION_WRITES_NAME = "session_writes.py"
_NEVER_RAN_RESULT_PATTERN = re.compile(
    r"PreToolUse:\S+ hook error|The user doesn't want to proceed with this tool use"
    r"|Tool permission request aborted|The server-side auto mode classifier gave no verdict"
)
_TREE_KEEPING_PROGRAMS = frozenset(
    {
        "[",
        "basename",
        "cat",
        "cd",
        "cmp",
        "cut",
        "diff",
        "dirname",
        "echo",
        "exit",
        "export",
        "false",
        "for",
        "grep",
        "head",
        "ls",
        "printf",
        "pwd",
        "stat",
        "tail",
        "test",
        "true",
        "unset",
        "wc",
    }
)
_TREE_KEEPING_GIT_SUBCOMMANDS = frozenset(
    {
        "add",
        "cat-file",
        "describe",
        "diff",
        "hash-object",
        "log",
        "ls-files",
        "ls-tree",
        "merge-base",
        "rev-list",
        "rev-parse",
        "show",
        "status",
        "update-index",
        "write-tree",
    }
)
_TREE_KEEPING_GIT_OPTIONS = {
    "read-tree": frozenset({"--empty"}),
    "reset": frozenset({"-q", "--quiet", "--mixed", "--soft"}),
}
_PATHSPEC_SEPARATOR = "--"
_PROGRAM_RUNNING_GIT_OPTIONS = ("--output", "--ext-diff", "--textconv")
_GIT_ENVIRONMENT_PREFIX = "GIT_"
_SAFE_GIT_VARIABLES = frozenset({"GIT_INDEX_FILE", "GIT_CONFIG_COUNT", "GIT_CONFIG_NOSYSTEM"})
_GIT_CONFIG_KEY_PATTERN = re.compile(r"GIT_CONFIG_KEY_\d+")
_GIT_CONFIG_VALUE_PATTERN = re.compile(r"GIT_CONFIG_VALUE_\d+")
_HOOKS_DIRECTORY_NAME = "hooks"
_COMMIT_HOOK_NAMES = ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit", "post-rewrite")
_PUSH_SUBCOMMAND = "push"
_PUSH_HOOK_NAMES = ("pre-push", "reference-transaction")
_TREE_KEEPING_PUSH_OPTIONS = frozenset(
    {
        "-q",
        "--quiet",
        "-v",
        "--verbose",
        "-u",
        "--set-upstream",
        "--porcelain",
        "--progress",
        "--no-progress",
        "-n",
        "--dry-run",
        "--no-verify",
        "-f",
        "--force",
        "--force-with-lease",
        "--force-if-includes",
        "--atomic",
        "-d",
        "--delete",
        "--tags",
        "--follow-tags",
        "-o",
        "--push-option",
    }
)
_PUSH_OPTIONS_WITH_ARGUMENT = frozenset({"-o", "--push-option"})
_NETWORK_URL_PATTERN = re.compile(r"(?:https?|ssh|git)://\S+|[\w.-]+@[\w.-]+:\S+")
_REMOTE_PREFIX = "remote."
_REMOTE_URL_SUFFIX = ".url"
_PROGRAM_RUNNING_PUSH_KEYS = frozenset({"core.sshcommand", "core.askpass", "core.gitproxy"})
_DEFAULT_REMOTE_KEY = re.compile(r"branch\..+\.(?:push)?remote|remote\.pushdefault")
_PROGRAM_RUNNING_REMOTE_SUFFIXES = (".receivepack", ".vcs")
_PUSH_SIGN_KEY = "push.gpgsign"
_FALSE_CONFIG_VALUES = frozenset({"false", "no", "off", "0", ""})
_SUBMODULE_PUSH_KEY = "push.recursesubmodules"
_SUBMODULE_PUSH_VALUES = frozenset({"on-demand", "only"})
_CREDENTIAL_HELPER_KEY = re.compile(r"credential\.(?:.+\.)?helper")
_KNOWN_CREDENTIAL_HELPERS = frozenset({"", "osxkeychain", "store", "cache", "manager", "manager-core", "libsecret"})
_GH_CREDENTIAL_HELPER_PATTERN = re.compile(r"!['\"]?(?:\S*/)?gh['\"]? auth git-credential")
_GH_PROGRAM = "gh"
_GH_AUTH_GROUP = "auth"
_TREE_KEEPING_GH_COMMANDS = {
    "pr": frozenset({"view", "list", "checks", "status", "diff"}),
    "run": frozenset({"view", "list", "watch"}),
}
_CONFIGURATION_LOCATION_VARIABLES = frozenset(GH_CONFIG_VARIABLES)
_MACOS_PLATFORM = "darwin"
# macOS volumes ignore case by default, so a path typed as ".trash" there names the Trash folder.
_TRASH_FOLDER_PATTERN = re.compile(r"\.Trash(es|-\d+)?", re.IGNORECASE if sys.platform == _MACOS_PLATFORM else 0)
_DATA_HOME_VARIABLE = "XDG_DATA_HOME"
_DEFAULT_DATA_HOME = "~/.local/share"
_HOME_TRASH_NAME = "Trash"
_HASH_STORE_ARGUMENTS = ("hash-object", "-w", "--stdin-paths")
_HASH_NAME_ARGUMENTS = ("hash-object", "--stdin-paths")
_ABSOLUTE_PATH_PATTERN = re.compile(r"""(?:^|(?<=[\s'"=(:]))((?:/|~/)[^\s'"<>|;&()`$]+)""")


class SessionWritesError(RuntimeError):
    pass


class IncludeChangedError(SessionWritesError):
    """Files changed after the shell guard's dialog showed them, so the user's approval does not cover them."""

    def __init__(self, paths: Sequence[str]) -> None:
        super().__init__(", ".join(paths))
        self.paths = list(paths)


class IncludeUnshownError(SessionWritesError):
    """No dialog the shell guard showed holds these files, so the user has seen none of their lines."""


class IncludeRecordError(SessionWritesError):
    """A line of the dialog record newer than the last dialog for these files cannot be read, so the dialog the user
    answered may be that line and an older one must not stand in for it."""


class ContestCause(str, Enum):
    """What overlapped the session's unproven writes to a file."""

    OTHER_EDIT = "other-edit"
    OTHER_COMMAND = "other-command"
    UNRECORDED = "unrecorded"


_CONTEST_CAUSE_TEXTS = {
    ContestCause.OTHER_EDIT: "another session edited this file while you wrote it, so they may be its",
    ContestCause.OTHER_COMMAND: (
        "another session's command was running in this repository while you wrote, "
        "so the record cannot tell whose these lines are"
    ),
    ContestCause.UNRECORDED: (
        "no other session's call overlapped your writes, so a person, an editor, a project hook, "
        "or a command the record did not see changed the file around them"
    ),
}


@dataclass(frozen=True)
class WriteEvent:
    """One file one tool call changed.

    `exact` is True when the call was an Edit or Write whose own reported
    change turns `before` into `after` exactly, False when such a call's
    snapshots hold anything else, and None for other tools. From
    `record_format` 2 on, `start` and `end` enclose both snapshots; earlier
    records have neither, and their times sit just inside their snapshots.
    `stored` is False when a command's snapshot only named one of the two
    contents, a file too large to track line by line, so it cannot be read back.
    """

    root: str
    path: str
    before: str | None
    after: str | None
    start: float
    end: float
    tool: str
    exact: bool | None = None
    record_format: int = _EARLIEST_RECORD_FORMAT
    stored: bool = True

    def is_covering(self, root: str, path: str) -> bool:
        return self.root == root and self.path == path


@dataclass(frozen=True)
class SnapshotScope:
    """The files one snapshot covers: one file, or every file in the repository when `path` is None."""

    root: str
    path: str | None

    def is_covering(self, root: str, path: str) -> bool:
        return self.root == root and (self.path is None or self.path == path)


@dataclass(frozen=True)
class UnknownWrite:
    """Files one tool call may have changed in a way no snapshot shows, since one of its snapshots could not be taken.

    It covers its scope (`path` None for every file in the repository) from
    `start` to `end`. Other sessions' writes that overlap it are contested,
    and it never counts toward this session's own lines, so its change is
    left out of them. A running call reads as one that has not ended.
    """

    root: str
    path: str | None
    start: float
    end: float
    tool: str
    record_format: int = RECORD_FORMAT

    def is_covering(self, root: str, path: str) -> bool:
        return SnapshotScope(self.root, self.path).is_covering(root, path)


@dataclass(frozen=True)
class RepositorySnapshot:
    """`named` lists the files whose objects were only named, not stored (_list_snapshot_blobs)."""

    root: str
    head: str | None
    blobs: dict[str, str | None]
    covers_repository: bool
    named: list[str] = field(default_factory=list)

    def get_scope(self) -> SnapshotScope:
        """A file snapshot holds exactly its one file."""
        return SnapshotScope(self.root, None if self.covers_repository else next(iter(self.blobs)))


@dataclass(frozen=True)
class PendingCall:
    """A running call's start, its before snapshots, and the scopes whose before snapshot could not be taken."""

    start: float
    snapshots: list[RepositorySnapshot]
    unknown: list[SnapshotScope]

    def is_covering(self, root: str, path: str) -> bool:
        scopes = [*(snapshot.get_scope() for snapshot in self.snapshots), *self.unknown]

        return any(scope.is_covering(root, path) for scope in scopes)


@dataclass(frozen=True)
class _IncludeApproval:
    """Files with their unrecorded lines, each with its content: as the shell guard's dialog showed it, or as the
    user approved it. `call` is the call a dialog asked about, or for an approval the call of the dialog it was taken
    from; None for entries kept before they kept their call, and such a dialog counts as no dialog shown."""

    root: str
    blobs: dict[str, str | None]
    time: float
    call: CallReference | None = None


@dataclass(frozen=True)
class _Adoption:
    """A file whose writes `sender` recorded up to `time` this session took over."""

    root: str
    path: str
    sender: str
    time: float


@dataclass(frozen=True)
class _FileCommit:
    """A commit that changed the file: its name, its committer time, and its first parent (None for a root commit)."""

    commit: str
    time: float
    parent: str | None


_EVENT_FIELDS = frozenset(event_field.name for event_field in fields(WriteEvent))
_UNKNOWN_FIELDS = frozenset(unknown_field.name for unknown_field in fields(UnknownWrite))
_SNAPSHOT_FIELDS = frozenset(snapshot_field.name for snapshot_field in fields(RepositorySnapshot))
_SCOPE_FIELDS = frozenset(scope_field.name for scope_field in fields(SnapshotScope))
_SNAPSHOTS_FIELD = "snapshots"
_UNKNOWN_SCOPES_FIELD = "unknown"
_NAMED_FIELD = "named"


def read_session_id() -> str | None:
    return os.environ.get(CLI_SESSION_VARIABLE) or None


def has_record(session_id: str) -> bool:
    """Whether the record hook has run in this session; sessions started before it was installed have none."""
    return (get_record_directory() / session_id).is_dir()


def is_record_complete(session_id: str) -> bool:
    """Whether the record began before this session's first recorded tool call ended, so it holds every write.

    A session that was already running when the hook was installed starts its
    record mid-session: its earlier writes are missing and would read as
    another session's lines, so such a record is not complete.
    """
    started = _read_record_start(session_id)
    transcript = _find_transcript(session_id)
    first_result = _read_first_recorded_result_time(transcript) if transcript is not None else None

    return started is not None and (first_result is None or started <= first_result)


def get_record_directory() -> Path:
    return _get_config_directory() / _RECORD_DIRECTORY_NAME


def find_repository_root(path: str) -> str | None:
    """The repository holding a path, judged from its nearest existing folder so new folders count too. A folder that
    a `.git` entry or the Git location variables place in a repository raises SessionWritesError when Git cannot name
    its top, since a write there would go unrecorded and an approval unmatched (user decision, 2026-11-24). A folder
    inside a Git folder, such as `.git/info`, is in no working tree, so it holds nothing to record."""
    directory = _find_existing_directory(path)
    output = _try_git(directory, "rev-parse", "--show-toplevel")

    if output is not None:
        return decode_content(output).strip() or None
    elif _is_placed_in_repository(directory) and not _is_inside_git_directory(directory):
        raise SessionWritesError(f"git could not name the repository that holds {directory}")
    else:
        return None


def find_covered_root(path: str) -> str | None:
    """The repository the record covers for a path: the one holding it, unless either is in a trash folder, where
    nothing is committed and Git is not even asked, since a worktree moved there keeps a Git link that leads nowhere.

    A Git folder moved into the Trash makes the whole Trash a working tree, and a recorded root stays covered on every
    later command, so snapshots of it kept storing large deleted files until Git's time limit cut them short.
    """
    if _is_inside_trash(path):
        return None
    else:
        root = find_repository_root(path)

        return root if root and not _is_inside_trash(root) else None


def _is_inside_trash(path: str) -> bool:
    """macOS keeps deleted items in `~/.Trash` and a volume's `.Trashes`; the freedesktop.org Trash specification in
    `$XDG_DATA_HOME/Trash` and a mount's `.Trash/<uid>` or `.Trash-<uid>`. The names count at any depth, wider than
    the specifications' top folders, as a mount or a synced drive's trash is not always found by its mount point. Both
    the path as given and its real path count, so a link in a trashed folder that leads out of it, or nowhere, still
    keeps Git out of that folder."""
    home_trash = os.path.join(_read_data_home(), _HOME_TRASH_NAME)
    folders = {Path(os.path.abspath(path)), Path(os.path.realpath(path))}
    home_trashes = {Path(os.path.abspath(home_trash)), Path(os.path.realpath(home_trash))}

    return any(_is_trash_folder(folder, home_trashes) for folder in folders)


def _is_trash_folder(folder: Path, home_trashes: set[Path]) -> bool:
    return any(map(folder.is_relative_to, home_trashes)) or any(map(_is_trash_folder_name, folder.parts))


def _read_data_home() -> str:
    """A relative `XDG_DATA_HOME` is ignored, as the XDG Base Directory Specification asks."""
    configured = os.environ.get(_DATA_HOME_VARIABLE, "")

    if os.path.isabs(configured):
        return configured
    else:
        return os.path.expanduser(_DEFAULT_DATA_HOME)


def _is_trash_folder_name(name: str) -> bool:
    return _TRASH_FOLDER_PATTERN.fullmatch(name) is not None


def _is_inside_git_directory(directory: str) -> bool:
    """Asked of Git, so a Git folder kept apart from its working tree counts too; a Git that cannot answer is not."""
    output = _try_git(directory, "rev-parse", "--is-inside-git-dir")

    return output is not None and decode_content(output).strip() == _GIT_TRUE


def _is_placed_in_repository(directory: str) -> bool:
    try:
        return find_marked_repository(Path(directory)) is not None or has_git_location_variable()
    except GitReadError as error:
        raise SessionWritesError(str(error)) from error


def find_command_roots(session_id: str, command: str, cwd: str | None) -> list[str]:
    """Repositories a command may write.

    A command made only of calls that leave working trees as they were, such
    as reading files, the commit wrapper, a push that can run no program
    here, and GitHub CLI sign-in and viewing commands, writes none of them.
    Like Jujutsu's --ignore-working-copy, such a command takes no snapshot,
    so another session's write while it ran is not read as its own, and it
    does not count as running for other sessions, even while it waits for
    the shell guard's dialog. Commit hooks the wrapper runs may change files,
    so the wrapper records their run itself (start_call_record).
    """
    calls = _expand_known_command(command, cwd)

    if calls is not None and all(map(_is_tree_keeping, calls)):
        return []
    else:
        return _find_possible_roots(session_id, command, cwd)


def has_commit_hooks(root: str) -> bool:
    """Whether git commit may run a hook in the repository that changes files."""
    return _has_hooks(root, _COMMIT_HOOK_NAMES)


def take_snapshots(scopes: Sequence[SnapshotScope]) -> tuple[list[RepositorySnapshot], list[SnapshotScope]]:
    """The snapshots that could be taken, and the scopes of those that could not."""
    taken = [(scope, _try_snapshot(scope)) for scope in scopes]
    snapshots = [snapshot for _, snapshot in taken if snapshot is not None]
    unknown = [scope for scope, snapshot in taken if snapshot is None]

    return snapshots, unknown


def start_call_record(session_id: str, call_id: str, scopes: Sequence[SnapshotScope]) -> None:
    """Snapshot what a call may write and keep it pending, so other sessions count the call as running until it ends."""
    start = time.time()
    snapshots, unknown = take_snapshots(scopes)

    save_pending(session_id, call_id, PendingCall(start, snapshots, unknown))


def finish_call_record(
    session_id: str,
    call_id: str,
    tool_name: str,
    judge: Callable[[str, str | None, str | None], bool | None] | None = None,
) -> None:
    """Record what changed since a call's pending snapshots and drop its pending file, so the call is never in neither.

    `judge` tells, from the root and a file's before and after contents,
    whether the change is exactly the tool's own reported one; without it
    the change is recorded as a command's. A snapshot that cannot be taken
    turns what it covers into an unknown write over the call's time.
    """
    pending = read_pending(session_id, call_id)

    if pending:
        pairs = [(before, _try_snapshot(before.get_scope())) for before in pending.snapshots]
        end = time.time()
        changes = [
            (before.root, (path, old, new), _is_change_stored(before, after, path))
            for before, after in pairs
            if after is not None
            for path, old, new in list_changes(before, after)
        ]
        events = [
            WriteEvent(
                root,
                path,
                old,
                new,
                pending.start,
                end,
                tool_name,
                judge(root, old, new) if judge is not None else None,
                RECORD_FORMAT,
                stored,
            )
            for root, (path, old, new), stored in changes
        ]
        unknown = [*pending.unknown, *(before.get_scope() for before, after in pairs if after is None)]
        unknown_writes = [UnknownWrite(scope.root, scope.path, pending.start, end, tool_name) for scope in unknown]

        append_events(session_id, [*events, *unknown_writes])
        remove_pending(session_id, call_id)


def _is_change_stored(before: RepositorySnapshot, after: RepositorySnapshot, path: str) -> bool:
    return path not in before.named and path not in after.named


def _find_possible_roots(session_id: str, command: str, cwd: str | None) -> list[str]:
    """Repositories any command may write: its folder, folders it names, and ones this session wrote before, apart
    from those the record does not cover (find_covered_root) and those that are no repository any more
    (_is_recorded_root_covered).

    A repository this session wrote whose folder is gone is left out: there is
    nothing in it to snapshot, and a call that brings it back creates it as far
    as snapshots go, like any repository a call creates.
    """
    named = [os.path.expanduser(match) for match in _ABSOLUTE_PATH_PATTERN.findall(command)]
    candidates = [*([cwd] if cwd else []), *named]
    roots = {root for root in map(find_covered_root, candidates) if root}
    recorded = {root for root in _read_recorded_roots(session_id) if _is_recorded_root_covered(root)}

    return sorted(roots | recorded)


def _is_recorded_root_covered(root: str) -> bool:
    """A repository this session wrote stays covered while its folder holds its own Git entry outside a trash folder;
    a folder whose Git folder alone was removed is no repository any more (_is_repository_top)."""
    return os.path.isdir(root) and not _is_inside_trash(root) and _is_repository_top(root)


def _is_repository_top(root: str) -> bool:
    """Git runs a working tree at a folder only through the folder's own `.git` entry or the location variables.
    Without them a snapshot of the folder failed on every later command, adding an unknown write each time, or, inside
    another repository, copied that one under this folder's name (2026-12-23). An entry that cannot be examined keeps
    the folder, so a damaged repository still records its calls as unknown writes (b69b1f5, 2026-11-12)."""
    try:
        return has_git_location_variable() or has_git_entry(Path(root))
    except GitReadError:
        return True


def take_snapshot(scope: SnapshotScope) -> RepositorySnapshot:
    _check_repository_top(scope.root)
    if scope.path is None:
        return _take_repository_snapshot(scope.root)
    else:
        return _take_file_snapshot(scope.root, scope.path)


def _try_snapshot(scope: SnapshotScope) -> RepositorySnapshot | None:
    try:
        snapshot = take_snapshot(scope)
    except SessionWritesError:
        return None
    else:
        return snapshot


def _check_repository_top(root: str) -> None:
    """A command that removes a nested repository's Git folder must not have its after snapshot taken of the
    repository around it, which Git would find from there; the call is then an unknown write (_try_snapshot)."""
    if not _is_repository_top(root):
        raise SessionWritesError(f"{root} no longer holds its own Git entry")


def store_text(root: str, text: str) -> str:
    return decode_content(_run_git(root, "hash-object", "-w", "--stdin", input_bytes=encode_content(text))).strip()


def read_blob_text(root: str, blob: str | None) -> str | None:
    """A stored content as text, or None for a file that did not exist."""
    if blob:
        return _read_blob(root, blob)
    else:
        return None


def list_changes(before: RepositorySnapshot, after: RepositorySnapshot) -> list[tuple[str, str | None, str | None]]:
    """Files whose content differs between two snapshots; a file missing from one was clean there."""
    paths = sorted(set(before.blobs) | set(after.blobs))
    changes = [(path, _read_snapshot_blob(before, path), _read_snapshot_blob(after, path)) for path in paths]

    return [change for change in changes if change[1] != change[2]]


def append_events(session_id: str, events: Iterable[WriteEvent | UnknownWrite]) -> None:
    lines = [json.dumps(_serialize_event(event), ensure_ascii=False) + "\n" for event in events]
    record = get_record_directory() / f"{session_id}{_RECORD_SUFFIX}"

    if lines:
        record.parent.mkdir(parents=True, exist_ok=True)
        with record.open("a", encoding=_TEXT_ENCODING) as file:
            file.write("".join(lines))


def save_pending(session_id: str, tool_use_id: str, call: PendingCall) -> None:
    """Keep a call's before snapshots until it ends; its start is taken before the first snapshot."""
    pending = _open_record_directory(session_id, call.start) / f"{tool_use_id}{_PENDING_SUFFIX}"
    payload = {**asdict(call), _SNAPSHOTS_FIELD: list(map(_dump_snapshot, call.snapshots))}

    pending.write_text(json.dumps(payload, ensure_ascii=False), encoding=_TEXT_ENCODING)


def _dump_snapshot(snapshot: RepositorySnapshot) -> dict[str, Any]:
    """A snapshot's fields without an empty `named`, so a record hook from before `named` existed still reads the
    pending file, as after a rollback while a call runs."""
    dumped = asdict(snapshot)

    return dumped if snapshot.named else {key: value for key, value in dumped.items() if key != _NAMED_FIELD}


def _open_record_directory(session_id: str, start: float) -> Path:
    """The session's record folder, made with its start time when nothing made it yet."""
    directory = get_record_directory() / session_id

    if not directory.is_dir():
        directory.mkdir(parents=True, exist_ok=True)
        (directory / _STARTED_FILE).write_text(str(start), encoding=_TEXT_ENCODING)
    return directory


def read_pending(session_id: str, tool_use_id: str) -> PendingCall | None:
    """A call's pending file, which stays until remove_pending(), after its events are kept."""
    pending = get_record_directory() / session_id / f"{tool_use_id}{_PENDING_SUFFIX}"

    if pending.exists():
        return _parse_pending_call(pending.read_text(encoding=_TEXT_ENCODING))
    else:
        return None


def is_pending(session_id: str, tool_use_id: str) -> bool:
    """Whether a call's pending file is still there, so its events may not be in the record yet."""
    return (get_record_directory() / session_id / f"{tool_use_id}{_PENDING_SUFFIX}").exists()


def remove_pending(session_id: str, tool_use_id: str) -> None:
    """Drop a call's pending file once its events are in the record, so it is never in neither."""
    pending = get_record_directory() / session_id / f"{tool_use_id}{_PENDING_SUFFIX}"

    pending.unlink(missing_ok=True)


def remove_expired_records() -> None:
    """Drop records older than git's default prune age, after which their objects may be gone."""
    directory = get_record_directory()
    limit = time.time() - _RECORD_LIFETIME_SECONDS
    entries = list(directory.rglob("*")) if directory.exists() else []

    for entry in entries:
        if entry.is_file() and entry.stat().st_mtime < limit:
            entry.unlink()


def load_file_history(
    session_id: str,
    root: str,
    path: str,
    working_text: str | None = None,
) -> FileHistory | None:
    """The chain of this session's writes to one file, or None when it recorded none or the file's record cannot
    tell its lines apart, as when any session's write to it only named a content too large to keep.

    `working_text` stands for the file's current content when the caller has
    already read it, so the history and what the caller shows agree.
    Raises SessionWritesError when a record, or contents it names, cannot be
    read back.
    """
    events = _read_file_events(root, path)
    owners = _find_owners(session_id, root, path)
    own = _list_own_writes(owners, events)
    current_text = working_text if working_text is not None else _read_working_text(root, path)

    if own and _are_contents_stored(events):
        foreign = _list_foreign_writes(session_id, owners, root, path, events)
        own_writes = tuple(_make_recorded_write(event, foreign) for event in own)
        edges = _list_foreign_edges(root, own, foreign)
        unexplained = _list_unexplained_steps(root, own, edges, current_text)
        points = _find_commit_points(root, path, own, [*own, *foreign], edges, current_text)

        return FileHistory(_read_blob(root, own[0].before), own_writes, current_text, unexplained, points)
    else:
        return None


def _are_contents_stored(events: Sequence[tuple[str, WriteEvent | UnknownWrite]]) -> bool:
    return all(event.stored for _, event in events if isinstance(event, WriteEvent))


def find_contest_cause(session_id: str, root: str, path: str) -> ContestCause:
    """What overlapped this session's writes to the file that the record cannot prove.

    Another session's Edit or Write among the overlapping writes may have
    written the lines; a command of another session, which snapshots the
    whole repository, only ran meanwhile, so the record cannot tell whose
    they are. With neither, something the record does not see changed the
    file. Raises SessionWritesError when a record cannot be read back.
    """
    events = _read_file_events(root, path)
    owners = _find_owners(session_id, root, path)
    unproven = [event for event in _list_own_writes(owners, events) if event.exact is not True]
    foreign = _list_foreign_writes(session_id, owners, root, path, events)
    overlapping = [other for other in foreign if any(_is_overlapping(event, other) for event in unproven)]

    if any(_is_editing_write(other) for other in overlapping):
        return ContestCause.OTHER_EDIT
    elif overlapping:
        return ContestCause.OTHER_COMMAND
    else:
        return ContestCause.UNRECORDED


def describe_contest_cause(cause: ContestCause) -> str:
    return _CONTEST_CAUSE_TEXTS[cause]


def is_whole_file_own(session_id: str, root: str, path: str, base_blob: str | None) -> bool:
    """Whether every change from base to the working tree came from this session's uncontested writes.

    Records that cannot be read back count as not all its own.
    """
    try:
        events = _read_file_events(root, path)
        owners = _find_owners(session_id, root, path)
        own = _list_own_writes(owners, events)
        foreign = _list_foreign_writes(session_id, owners, root, path, events)
        chain = [base_blob, *(blob for event in own for blob in (event.before, event.after))]
        working_tree = _name_files(root, [path])[path]
        is_unbroken = all(chain[index] == chain[index + 1] for index in range(0, len(chain) - 1, 2))
        is_uncontested = not any(_is_contested(event, foreign) for event in own)

        return bool(own) and is_unbroken and chain[-1] == working_tree and is_uncontested
    except SessionWritesError:
        return False


def is_line_tracked(root: str, path: str) -> bool:
    """Whether the file is a regular text file small enough to separate line by line."""
    file = Path(root, path)

    if file.is_symlink():
        return False
    elif file.exists():
        return file.stat().st_size <= _MAX_TRACKED_BYTES and _is_text(file.read_bytes())
    else:
        return True


def list_unproven_lines(session_id: str, root: str, path: str, working_text: str) -> list[str]:
    """The changes in a content of the file that this session's record does not show as its own.

    They come as `+ text` and `- text`, and are what --include-unrecorded
    commits beyond the session's own lines; every change counts when the
    session recorded no write to the file. `working_text` is the content the
    shell guard's dialog shows, empty for a file that is gone. Raises
    SessionWritesError when the record cannot be read back.
    """
    base = _read_blob(root, _read_committed_blob(root, _HEAD_REVISION, path))
    history = load_file_history(session_id, root, path, working_text)
    own = build_own_content(base, history) if history is not None else make_base_content(base)
    foreign = list_foreign_lines(base, working_text, own)

    return [f"{line.kind.value} {line.text}" for line in foreign]


def find_repository_paths(cwd: str, paths: Sequence[str]) -> tuple[str, list[str]] | None:
    """The repository holding paths given relative to cwd, as the commit wrapper takes them, and the paths in it."""
    root = find_repository_root(cwd)
    real_root = os.path.realpath(root) if root else ""

    if root:
        return root, [os.path.relpath(os.path.realpath(os.path.join(cwd, path)), real_root) for path in paths]
    else:
        return None


def add_include_offer(
    session_id: str,
    root: str,
    paths: Sequence[str],
    call: CallReference,
    blobs: dict[str, str | None] | None = None,
) -> dict[str, str | None]:
    """Keep the files' contents as the shell guard's dialog is about to show them, with the call it asks about, and
    return them.

    The guard counts the lines it lists from these contents, and the commit
    wrapper commits exactly them, so what the user approves is what lands.
    The dialog may never reach the user, as when another hook refuses the
    call, and the user may decline it, so the wrapper counts the dialog only
    while the call's transcript holds no result for it: the wrapper runs
    inside the call it asked about.
    They are the working tree's, or `blobs` when the call commits a prepared
    index (--no-stage), whose contents it commits instead. They are kept in
    a session without a record too, whose folder this makes, since such a
    session's lines are what the dialog asks about (user decision,
    2026-11-24). Raises SessionWritesError when a file cannot be stored.
    """
    offered = blobs if blobs is not None else _store_files(root, paths)

    _append_include_entry(session_id, _OFFERS_FILE, root, offered, call)
    return offered


def read_include_contents(root: str, paths: Sequence[str]) -> dict[str, bytes | None]:
    """The files' contents as the shell guard's dialog shows them, None for a file that is gone, read without writing
    anything; a file that cannot be read raises SessionWritesError (decision 2026-12-01)."""
    try:
        return {path: Path(root, path).read_bytes() if Path(root, path).is_file() else None for path in paths}
    except OSError as error:
        raise SessionWritesError(f"cannot read {error.filename} in {root}: {error.strerror}") from error


def name_include_contents(root: str, contents: Mapping[str, bytes | None]) -> dict[str, str | None]:
    """The Git objects these contents make, as the commit wrapper stores the same files, worked out without storing
    them. A file whose attributes name a filter raises SessionWritesError, since its program, such as Git LFS's, may
    write while the guard only judges (review of the plan, 2026-12-01)."""
    _check_no_filter_programs(root, [path for path, content in contents.items() if content is not None])
    return {path: _name_content(root, path, content) for path, content in contents.items()}


def store_include_contents(root: str, contents: Mapping[str, bytes | None]) -> dict[str, str | None]:
    """Keep these contents as Git objects, None for a file that is gone, so the shell guard's dialog and the commit
    wrapper read the very contents the guard judged, not the files read again; raises SessionWritesError when one
    cannot be stored."""
    return {path: _store_content(root, path, content) for path, content in contents.items()}


def read_content_text(content: bytes | None) -> str:
    """A content the shell guard read, as text, empty for a file that is gone."""
    return decode_content(content) if content is not None else ""


def approve_include(
    session_id: str,
    root: str,
    paths: Sequence[str],
    blobs: dict[str, str | None] | None = None,
) -> dict[str, str | None]:
    """Keep that the user let this session commit these files' unrecorded lines, and return the contents approved.

    The commit wrapper calls it as it starts with --include-unrecorded: the
    shell guard asks before every such call it has no approval for, and a
    call the user declines never runs, so the wrapper running inside the
    call the newest dialog for these files asked about is the approval of
    what that dialog showed. The contents it commits are the working
    tree's, or `blobs` from a prepared index. One that differs from the
    dialog raises IncludeChangedError, since the user has not seen it. The
    dialog counts once, while its call runs (follow-up of 2026-12-11): a
    call another hook refused or the user declined has ended, and the
    approval the wrapper keeps as it takes the dialog names the dialog's
    call, so no later run takes it again. A retry passes within half an
    hour of an approval of exactly these files and contents, as the guard
    lets it through without a dialog; that approval keeps its time, so a
    chain of retries does not stretch it. Anything else raises
    IncludeUnshownError, as when the wrapper runs where the shell guard
    could not see it. Each pass is one the check before this change passed
    too. The files are only named: contents that match the dialog's were
    stored when it was shown.
    """
    committed = blobs if blobs is not None else _name_files(root, paths)
    offer = _find_latest_include_offer(session_id, root, paths)
    changed = [path for path in paths if offer is not None and offer.blobs[path] != committed[path]]
    approvals = _read_include_entries(session_id, _APPROVALS_FILE) if offer is not None and not changed else []
    limit = time.time() - _APPROVAL_LIFETIME_SECONDS
    is_retry = any(approval.time >= limit and _is_same_include(approval, root, committed) for approval in approvals)

    if offer is None:
        raise IncludeUnshownError(", ".join(paths))
    elif changed:
        raise IncludeChangedError(changed)
    elif is_retry:
        return committed
    elif _is_offer_open(offer, approvals):
        _append_include_entry(session_id, _APPROVALS_FILE, root, committed, offer.call)
        return committed
    else:
        raise IncludeUnshownError(", ".join(paths))


def read_index_blobs(root: str, paths: Sequence[str], index_file: str | None) -> dict[str, str | None]:
    """The contents an index holds for the files, None for a file it does not hold, as a --no-stage commit takes them.

    `index_file` is the index the commit uses (GIT_INDEX_FILE), None for the
    repository's own. Raises SessionWritesError when git cannot read it.
    """
    environment = {**os.environ, _LITERAL_PATHSPECS_VARIABLE: "1"}

    if index_file is not None:
        environment[INDEX_VARIABLE] = index_file
    else:
        environment.pop(INDEX_VARIABLE, None)
    output = _run_git(root, "ls-files", "-s", "-z", "--", *paths, environment=environment)
    entries = dict(_parse_index_entry(entry) for entry in decode_content(output).split("\0") if entry)

    return {path: entries.get(path) for path in paths}


def add_adoptions(session_id: str, root: str, paths: Sequence[str], sender: str) -> dict[str, int]:
    """Keep that this session takes over the sender's recorded writes to the files up to now, and return their counts.

    It takes all of them or none: every file is checked before any is kept.
    Raises SessionWritesError when this session has no record folder, the
    sender is this session, the sender recorded no write to a file, or the
    takeover cannot be kept.
    """
    events = _read_events(sender)
    counts = {path: _count_writes(events, root, path) for path in paths}
    directory = get_record_directory() / session_id
    now = time.time()
    entries = [{_ROOT_FIELD: root, _PATH_FIELD: path, _SENDER_FIELD: sender, _TIME_FIELD: now} for path in paths]

    for path, count in counts.items():
        _check_adoption(session_id, sender, path, count > 0, directory)
    _append_adoptions(directory, entries)
    return counts


def resolve_session_id(session: str) -> str:
    """The Claude Code session id the write records go by, for an app session id (`local_…`), that id itself, or
    enough of it to name one session here. Raises SessionIdError for a text that names no session here or several,
    or any other text, such as a title or a made-up name, which would record a sender no session is."""
    whole = complete_session_id(session)
    record = find_session_record(whole)
    cli_session_id = read_cli_session_id(record) if record is not None else None

    return cli_session_id or whole


def is_include_approved(session_id: str, root: str, blobs: dict[str, str | None]) -> bool:
    """Whether the user let this session commit these contents of the files in the last half hour.

    Like sudo's timestamp, an approval covers a retry of the same commit,
    such as one after HEAD moved. The wrapper commits the contents the dialog
    showed, so a call still running over a file cannot slip a later change
    in, and only a file whose content differs from the approval is asked
    again, whoever changed it.
    """
    return _find_include_approval(session_id, root, blobs) is not None


def decode_content(content: bytes) -> str:
    """Decode file content so that encode_content() gives back the same bytes."""
    return content.decode(_TEXT_ENCODING, _LOSSLESS_ERRORS)


def encode_content(text: str) -> bytes:
    return text.encode(_TEXT_ENCODING, _LOSSLESS_ERRORS)


def _print_report(paths: Sequence[str]) -> int:
    session_id = read_session_id()

    if session_id:
        if not is_record_complete(session_id):
            print(_INCOMPLETE_RECORD_WARNING)
        for path in paths:
            print(_describe_file(session_id, os.path.realpath(path)))
        return 0
    else:
        message = f"No {CLI_SESSION_VARIABLE}: this shell is not a Claude session, so there is no write record."

        print(message, file=sys.stderr)
        return 1


def _adopt_files(sender_text: str, paths: Sequence[str]) -> int:
    """Take over the files another session handed this one, each with that session's recorded writes up to now.

    In a task worktree the commit wrapper reads the folder's owner instead
    of the write record, so taking over there takes the whole folder.
    """
    worktree = find_linked_worktree(Path(os.getcwd()).resolve())

    if worktree is not None:
        print(f"{worktree.root} is a task worktree, so its owner is what counts: taking the folder over.")
        return run_folder_owner([TAKE_COMMAND, FROM_OPTION, sender_text, str(worktree.root)])
    else:
        return _adopt_recorded_files(sender_text, paths)


def _adopt_recorded_files(sender_text: str, paths: Sequence[str]) -> int:
    session_id = read_session_id()
    scope = find_repository_paths(os.getcwd(), paths) if session_id else None

    if session_id and scope is not None:
        return _keep_adoptions(session_id, sender_text, *scope)
    else:
        print(f"FAIL: run this in a Claude session, in the repository of {' '.join(paths)}.", file=sys.stderr)
        return _EXIT_ADOPT_FAILED


def _keep_adoptions(session_id: str, sender_text: str, root: str, paths: Sequence[str]) -> int:
    try:
        sender = resolve_session_id(sender_text)
        counts = add_adoptions(session_id, root, paths, sender)
    except (SessionIdError, SessionWritesError) as error:
        print(f"FAIL: {error}. Nothing was taken over.", file=sys.stderr)
        return _EXIT_ADOPT_FAILED
    else:
        for path, count in counts.items():
            print(f"{path}: took over {count} recorded writes of session {sender}; their lines now count as yours")
        return 0


def _describe_file(session_id: str, absolute_path: str) -> str:
    root = find_repository_root(absolute_path) or ""
    path = os.path.relpath(absolute_path, root) if root else absolute_path
    history = load_file_history(session_id, root, path) if root else None
    base = _read_blob(root, _read_committed_blob(root, _HEAD_REVISION, path)) if root else ""

    if history is None:
        return f"{path}: no writes recorded for this session that tell its lines apart; committing it needs --include-unrecorded {path}, unless it is too large to separate line by line and only this session's writes changed it"
    else:
        own = build_own_content(base, history)
        foreign = list_foreign_lines(base, history.working_tree, own)
        shown = "".join(f"\n  {line.kind.value} {line.line_number}: {line.text}" for line in foreign)
        tangled = "".join(f"\n  ! {line.rstrip()}" for line in own.entangled)
        summary = f"{path}: {len(foreign)} changed lines are not this session's and would be left out{shown}"
        entangled = f"\n{len(own.entangled)} own lines cannot be separated from them:{tangled}" if own.entangled else ""
        contested = _describe_contested_lines(session_id, root, path, own.contested) if own.contested else ""

        return summary + entangled + contested


def _describe_contested_lines(session_id: str, root: str, path: str, contested: Sequence[ContestedLine]) -> str:
    """Name another session only for what overlapped the session's unproven writes."""
    unsure = "".join(f"\n  ? {line.kind.value} {line.text.rstrip()}" for line in contested)
    reason = describe_contest_cause(find_contest_cause(session_id, root, path))

    return f"\n{len(contested)} changes the record cannot prove: {reason}; they may be this session's:{unsure}"


def _read_working_text(root: str, path: str) -> str:
    working_tree = Path(root, path)

    return decode_content(working_tree.read_bytes()) if working_tree.is_file() else ""


def _is_editing_write(event: WriteEvent | UnknownWrite) -> bool:
    """Whether a write came from a tool that changes the one file it names, unlike a command's repository snapshot."""
    return isinstance(event, WriteEvent) and event.tool in _EDITING_TOOLS


def _append_include_entry(
    session_id: str,
    name: str,
    root: str,
    blobs: dict[str, str | None],
    call: CallReference | None = None,
) -> None:
    """Add a dialog's or an approval's contents to the session's folder, made now when the record hook never made it,
    so its record counts as begun now and covers no earlier write. An entry always starts a line of its own, so a
    write cut off before its line end leaves only that line unreadable and the next dialog reads."""
    now = time.time()
    directory = _open_record_directory(session_id, now)
    entry = {_ROOT_FIELD: root, _BLOBS_FIELD: blobs, _TIME_FIELD: now, **(call.to_fields() if call is not None else {})}
    line = json.dumps(entry, ensure_ascii=False).encode(_TEXT_ENCODING) + _RECORD_LINE_END_BYTES

    with (directory / name).open("a+b") as file:
        file.write(_read_line_start(file) + line)


def _read_line_start(file: BinaryIO) -> bytes:
    """What an appended line needs first: nothing at the start of a line, a line end after a line cut off before it."""
    size = file.seek(0, os.SEEK_END)

    if size:
        file.seek(size - 1)
        return b"" if file.read(1) == _RECORD_LINE_END_BYTES else _RECORD_LINE_END_BYTES
    else:
        return b""


def _find_latest_include_offer(session_id: str, root: str, paths: Sequence[str]) -> _IncludeApproval | None:
    """The newest dialog the shell guard showed for exactly these files, which is the one the user just answered.

    A line newer than it that cannot be read may be the dialog the user answered, so it raises IncludeRecordError
    rather than let an older dialog stand in; the next dialog for these files is written after it, so a retry passes
    (user decision, 2026-11-24).
    """
    record = get_record_directory() / session_id / _OFFERS_FILE
    entries = _read_include_lines(record)
    matching = [
        (index, offer) for index, offer in enumerate(entries) if offer is not None and _is_offer_for(offer, root, paths)
    ]
    newest_index = matching[-1][0] if matching else -1

    if any(entry is None for entry in entries[newest_index + 1 :]):
        raise IncludeRecordError(
            f"{record.name} holds a line that cannot be read after the last dialog for {', '.join(paths)}"
        )
    elif matching:
        return matching[-1][1]
    else:
        return None


def _is_offer_for(offer: _IncludeApproval, root: str, paths: Sequence[str]) -> bool:
    return offer.root == root and set(offer.blobs) == set(paths)


def _find_include_approval(session_id: str, root: str, blobs: dict[str, str | None]) -> _IncludeApproval | None:
    """The session's approval in the last half hour that holds every one of these files with this content."""
    limit = time.time() - _APPROVAL_LIFETIME_SECONDS
    approvals = _read_include_entries(session_id, _APPROVALS_FILE)
    covering = [
        approval
        for approval in approvals
        if approval.root == root
        and approval.time >= limit
        and all(path in approval.blobs and approval.blobs[path] == blob for path, blob in blobs.items())
    ]

    return covering[0] if covering else None


def _is_same_include(approval: _IncludeApproval, root: str, blobs: dict[str, str | None]) -> bool:
    return approval.root == root and approval.blobs == blobs


def _is_offer_open(offer: _IncludeApproval, approvals: list[_IncludeApproval]) -> bool:
    """Whether the wrapper may take this dialog: it names its call, no approval of its files and contents was made
    from it, which keeps that call however old, and the call is still running. One call may commit several sets of
    files, each with a dialog of its own."""
    call = offer.call

    if call is not None:
        is_used = any(
            approval.call == call and _is_same_include(approval, offer.root, offer.blobs) for approval in approvals
        )

        return not is_used and call in list_running_calls([call])
    else:
        return False


def _read_include_entries(session_id: str, name: str) -> list[_IncludeApproval]:
    """A session's approval entries, oldest first, without lines that do not read as one: an approval left out only
    asks the user again."""
    entries = _read_include_lines(get_record_directory() / session_id / name)

    return [entry for entry in entries if entry is not None]


def _read_include_lines(record: Path) -> list[_IncludeApproval | None]:
    """Each non-empty line of a dialog or approval record, None for one that does not read as an entry."""
    lines = _read_record_bytes(record).split(_RECORD_LINE_END_BYTES)

    return [_parse_approval(line) for line in lines if line.strip()]


def _parse_approval(line: bytes) -> _IncludeApproval | None:
    """A kept dialog or approval entry, or None for a line that does not read as one: bytes that are not text, or a
    field of the wrong type. A damaged root or path read leniently would name another dialog and let an older one
    stand in for the one the user answered."""
    try:
        entry = json.loads(line.decode(_TEXT_ENCODING))
    except ValueError:
        return None
    else:
        return _make_approval(entry) if _is_approval_entry(entry) else None


def _make_approval(entry: dict[str, Any]) -> _IncludeApproval:
    call = CallReference.read_fields(entry)

    return _IncludeApproval(entry[_ROOT_FIELD], dict(entry[_BLOBS_FIELD]), float(entry[_TIME_FIELD]), call)


def _is_approval_entry(entry: Any) -> bool:
    moment = entry.get(_TIME_FIELD) if isinstance(entry, dict) else None

    return (
        isinstance(entry, dict)
        and isinstance(entry.get(_ROOT_FIELD), str)
        and _is_blob_map(entry.get(_BLOBS_FIELD))
        and isinstance(moment, (int, float))
        and not isinstance(moment, bool)
        and not CallReference.has_damaged_fields(entry)
    )


def _is_blob_map(blobs: Any) -> bool:
    return isinstance(blobs, dict) and all(
        isinstance(path, str) and (blob is None or isinstance(blob, str)) for path, blob in blobs.items()
    )


def _get_config_directory() -> Path:
    return Path(os.path.expanduser(os.environ.get(_CONFIG_DIRECTORY_VARIABLE) or _DEFAULT_CONFIG_DIRECTORY))


def _read_record_start(session_id: str) -> float | None:
    """When the record began: the marker the hook writes, or the folder's creation time for older records."""
    directory = get_record_directory() / session_id
    marker = directory / _STARTED_FILE

    if marker.is_file():
        return _parse_float(marker.read_text(encoding=_TEXT_ENCODING))
    elif directory.is_dir():
        return getattr(directory.stat(), "st_birthtime", None)
    else:
        return None


def _find_transcript(session_id: str) -> Path | None:
    """The session's transcript; a projects folder that cannot be listed raises SessionWritesError, since a transcript
    left out unseen would make a record that began late read as complete."""
    pattern = f"*/{session_id}{_TRANSCRIPT_SUFFIX}"

    try:
        matches = list_matching_paths(_get_config_directory() / _PROJECTS_DIRECTORY_NAME, pattern)
    except OSError as error:
        raise SessionWritesError(f"the session transcripts cannot be listed ({error})") from error
    else:
        return matches[0] if matches else None


def _read_first_recorded_result_time(transcript: Path) -> float | None:
    """When the session's first call of a tool the hook records ended; an unreadable time counts as earliest, and a
    transcript that cannot be read raises SessionWritesError."""
    try:
        with transcript.open(encoding=_TEXT_ENCODING, errors="replace") as file:
            return _find_first_recorded_result_time(file)
    except OSError as error:
        raise SessionWritesError(f"{transcript.name} cannot be read ({error})") from error


def _find_first_recorded_result_time(lines: Iterable[str]) -> float | None:
    recorded_ids: set[str] = set()

    for line in lines:
        result_time = _read_recorded_result_time(line, recorded_ids)

        if result_time is not None:
            return result_time
    return None


def _read_recorded_result_time(line: str, recorded_ids: set[str]) -> float | None:
    """Collect recorded tool calls from one transcript line, and return its time if it holds one's result."""
    blocks = _read_content_blocks(line) if _TOOL_USE_MARKER in line or _TOOL_RESULT_MARKER in line else []
    is_result = False

    for block in blocks:
        if block.get("type") == _TOOL_USE_TYPE and block.get("name") in _RECORDED_TOOLS:
            recorded_ids.add(str(block.get("id")))
        elif block.get("type") == _TOOL_RESULT_TYPE and block.get("tool_use_id") in recorded_ids:
            is_result = True
    return _parse_entry_time(line) if is_result else None


def _read_content_blocks(line: str) -> list[dict[str, object]]:
    try:
        content = json.loads(line).get("message", {}).get("content")
    except (ValueError, AttributeError):
        return []
    else:
        return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []


def _parse_entry_time(line: str) -> float:
    try:
        stamp = str(json.loads(line)[_TIMESTAMP_KEY]).replace(_UTC_SUFFIX, _UTC_OFFSET)
        entry_time = datetime.fromisoformat(stamp).timestamp()
    except (ValueError, KeyError, TypeError):
        return _UNKNOWN_TIME
    else:
        return entry_time


def _parse_float(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    else:
        return value


def _read_events(session_id: str) -> list[WriteEvent | UnknownWrite]:
    """The session's events, skipping fields a newer hook added.

    Raises SessionWritesError on a line that does not parse, such as one
    another hook is still appending.
    """
    record = get_record_directory() / f"{session_id}{_RECORD_SUFFIX}"
    lines = _read_record_text(record).split(_RECORD_LINE_END)

    return [_parse_event(record, number, line) for number, line in enumerate(lines, start=1) if line.strip()]


def _read_record_text(record: Path) -> str:
    """A record's text, empty when it does not exist (none yet, or expired); raises SessionWritesError otherwise."""
    return _read_record_bytes(record).decode(_TEXT_ENCODING, errors="replace")


def _read_record_bytes(record: Path) -> bytes:
    try:
        return record.read_bytes()
    except FileNotFoundError:
        return b""
    except OSError as error:
        raise SessionWritesError(f"{record.name} cannot be read ({error})") from error


def _serialize_event(event: WriteEvent | UnknownWrite) -> dict[str, object]:
    """A record line's fields; only an unknown write names its kind, so records from before it read unchanged."""
    if isinstance(event, UnknownWrite):
        return {_KIND_FIELD: _UNKNOWN_KIND, **asdict(event)}
    else:
        return asdict(event)


def _parse_event(record: Path, number: int, line: str) -> WriteEvent | UnknownWrite:
    try:
        entry = json.loads(line)
        is_unknown = entry.get(_KIND_FIELD) == _UNKNOWN_KIND
        known = _select_fields(entry, _UNKNOWN_FIELDS if is_unknown else _EVENT_FIELDS)
        event: WriteEvent | UnknownWrite = UnknownWrite(**known) if is_unknown else WriteEvent(**known)
    except (ValueError, TypeError, AttributeError) as error:
        raise SessionWritesError(f"{record.name} line {number} cannot be read ({error})") from error
    else:
        return event


def _select_fields(entry: Mapping[str, Any], names: frozenset[str]) -> dict[str, Any]:
    """The fields this code knows, so a record or pending file from a newer hook still reads."""
    return {key: value for key, value in entry.items() if key in names}


def _read_recorded_roots(session_id: str) -> set[str]:
    """Repositories the session's record names; a line that cannot be read loses only its own roots, and a record that
    cannot be read raises SessionWritesError, so the hook shows an error instead of skipping a repository's
    snapshot unseen (user decision, 2026-11-24)."""
    record = get_record_directory() / f"{session_id}{_RECORD_SUFFIX}"
    lines = _read_record_text(record).split(_RECORD_LINE_END)

    return {root for root in map(_parse_root, lines) if root}


def _parse_root(line: str) -> str | None:
    try:
        entry = json.loads(line)
    except ValueError:
        return None
    else:
        root = entry.get(_ROOT_FIELD) if isinstance(entry, dict) else None

        return root if isinstance(root, str) else None


def _read_file_events(root: str, path: str) -> list[tuple[str, WriteEvent | UnknownWrite]]:
    """Every session's events covering one file, each with the session that recorded it."""
    sessions = [record.stem for record in _list_record_paths(f"*{_RECORD_SUFFIX}")]

    return [
        (session, event) for session in sessions for event in _read_events(session) if event.is_covering(root, path)
    ]


def _list_own_writes(
    owners: dict[str, float],
    events: Sequence[tuple[str, WriteEvent | UnknownWrite]],
) -> list[WriteEvent]:
    """This session's writes to the file, with those it took over, aligned.

    An unknown write has no content to chain, so the chain shows a gap there.
    """
    return _align_parallel_writes(
        event for session, event in events if isinstance(event, WriteEvent) and _is_owned(owners, session, event)
    )


def _list_foreign_writes(
    session_id: str,
    owners: dict[str, float],
    root: str,
    path: str,
    events: Sequence[tuple[str, WriteEvent | UnknownWrite]],
) -> list[WriteEvent | UnknownWrite]:
    """Other sessions' writes to the file, including their unknown writes and calls still running over it.

    A session this one took the file over from is another session again for
    what it wrote after the takeover, and for its calls still running.
    """
    recorded = [event for session, event in events if not _is_owned(owners, session, event)]

    return [*recorded, *_read_running_calls(session_id, root, path)]


def _find_owners(session_id: str, root: str, path: str) -> dict[str, float]:
    """The sessions whose writes to the file count as this session's, each with the time its writes count until.

    This session counts without end. A session it took the file over from
    counts up to the takeover, and so, in turn, does each session that one
    took the file over from, up to the earlier of the two takeovers. Raises
    SessionWritesError when an adoption record cannot be read.
    """
    owners = {session_id: math.inf}
    frontier = [(session_id, math.inf)]

    while frontier:
        session, limit = frontier.pop()

        for adoption in _read_adoptions(session):
            cutoff = min(limit, adoption.time)
            is_later_takeover = owners.get(adoption.sender, -math.inf) < cutoff

            if adoption.root == root and adoption.path == path and is_later_takeover:
                owners[adoption.sender] = cutoff
                frontier.append((adoption.sender, cutoff))
    return owners


def _is_owned(owners: dict[str, float], session: str, event: WriteEvent | UnknownWrite) -> bool:
    """Whether an event is this session's or one it took over: one an owner recorded that ended by its cutoff."""
    return session in owners and event.end <= owners[session]


def _read_adoptions(session_id: str) -> list[_Adoption]:
    """The files the session took over, oldest first, without lines that do not read as one."""
    record = get_record_directory() / session_id / _ADOPTIONS_FILE
    entries = [_parse_adoption(line) for line in _read_record_text(record).split(_RECORD_LINE_END) if line.strip()]

    return [entry for entry in entries if entry is not None]


def _parse_adoption(line: str) -> _Adoption | None:
    try:
        entry = json.loads(line)
        adoption = _Adoption(
            str(entry[_ROOT_FIELD]),
            str(entry[_PATH_FIELD]),
            str(entry[_SENDER_FIELD]),
            float(entry[_TIME_FIELD]),
        )
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    else:
        return adoption


def _check_adoption(session_id: str, sender: str, path: str, has_writes: bool, directory: Path) -> None:
    """Refuse a takeover that would change nothing or could not be kept."""
    if sender == session_id:
        raise SessionWritesError(f"{sender} is this session, so there is nothing to take over")
    elif not has_writes:
        raise SessionWritesError(f"session {sender} recorded no write to {path}, so there is nothing to take over")
    elif not directory.is_dir():
        raise SessionWritesError("this session has no write record, so a takeover cannot be kept")


def _count_writes(events: Sequence[WriteEvent | UnknownWrite], root: str, path: str) -> int:
    return sum(1 for event in events if isinstance(event, WriteEvent) and event.is_covering(root, path))


def _append_adoptions(directory: Path, entries: Sequence[dict[str, object]]) -> None:
    """Append every takeover in one write; raises SessionWritesError when the file cannot be written."""
    text = "".join(json.dumps(entry, ensure_ascii=False) + _RECORD_LINE_END for entry in entries)

    try:
        with (directory / _ADOPTIONS_FILE).open("a", encoding=_TEXT_ENCODING) as file:
            file.write(text)
    except OSError as error:
        raise SessionWritesError(f"{_ADOPTIONS_FILE} cannot be written ({error})") from error


def _parse_index_entry(entry: str) -> tuple[str, str]:
    """A path and its content from one `git ls-files -s -z` entry: `<mode> <blob> <stage>\\t<path>`."""
    fields_text, _, path = entry.partition(_INDEX_ENTRY_SEPARATOR)

    return path, fields_text.split()[1]


def _read_running_calls(session_id: str, root: str, path: str) -> list[UnknownWrite]:
    """Other sessions' calls still running whose snapshots cover the file, as unknown writes that have not ended.

    A pending file that does not parse counts as covering it from when it was
    written.
    """
    calls = [_read_running_call(pending, root, path) for pending in _list_other_pendings(session_id)]

    return [call for call in calls if call is not None]


def _list_other_pendings(session_id: str) -> list[Path]:
    """Other sessions' pending files; calls pending longer than the pending lifetime are taken as left by a session
    that ended."""
    limit = time.time() - _PENDING_LIFETIME_SECONDS

    return [
        pending
        for pending in _list_record_paths(f"*/*{_PENDING_SUFFIX}")
        if pending.parent.name != session_id and (_read_modified_time(pending) or 0.0) >= limit
    ]


def _list_record_paths(pattern: str) -> list[Path]:
    """The records matching a pattern; one that cannot be listed raises SessionWritesError, so no other session's write
    is left out unseen."""
    try:
        return list_matching_paths(get_record_directory(), pattern)
    except OSError as error:
        raise SessionWritesError(f"the write records cannot be listed ({error})") from error


def _read_running_call(pending: Path, root: str, path: str) -> UnknownWrite | None:
    """A pending call covering the file, as an unknown write that has not ended, or ended when the call never ran.

    A call a hook denied, or one the user declined or stopped at its
    permission prompt, gets no end hook, so its pending file stays; its
    result in the transcript says it never ran. Any other result keeps it
    covering, since a call that ran may have left processes still writing.
    """
    start = _read_pending_start(pending, root, path)

    if start is not None:
        never_ran_at = _find_never_ran_time(pending.parent.name, pending.name[: -len(_PENDING_SUFFIX)])
        end = math.inf if never_ran_at is None else max(start, never_ran_at)

        return UnknownWrite(root, path, start, end, _PENDING_TOOL, _EARLIEST_RECORD_FORMAT)
    else:
        return None


@functools.cache
def _find_never_ran_time(session_id: str, tool_use_id: str) -> float | None:
    """When a result saying the call never ran reached its session's transcript or a subagent's, or None.

    A result whose time cannot be read, or whose text is not one of the
    known refusals, counts as none, so the call keeps covering.
    """
    projects = _get_config_directory() / _PROJECTS_DIRECTORY_NAME
    transcripts = [
        *projects.glob(f"*/{session_id}{_TRANSCRIPT_SUFFIX}"),
        *projects.glob(f"*/{session_id}/{_SUBAGENTS_DIRECTORY_NAME}/*{_TRANSCRIPT_SUFFIX}"),
    ]
    result_times = [_read_never_ran_time(transcript, tool_use_id) for transcript in transcripts]
    known = [result_time for result_time in result_times if result_time is not None]

    return min(known) if known else None


def _read_never_ran_time(transcript: Path, tool_use_id: str) -> float | None:
    try:
        content = transcript.read_bytes()
    except OSError:
        return None
    else:
        return _find_never_ran_line_time(content, tool_use_id)


def _find_never_ran_line_time(content: bytes, tool_use_id: str) -> float | None:
    marker = tool_use_id.encode(_TEXT_ENCODING)
    lines = [line.decode(_TEXT_ENCODING, errors="replace") for line in content.splitlines() if marker in line]
    times = [_parse_entry_time(line) for line in lines if _is_never_ran_line(line, tool_use_id)]
    known = [entry_time for entry_time in times if entry_time != _UNKNOWN_TIME]

    return min(known) if known else None


def _is_never_ran_line(line: str, tool_use_id: str) -> bool:
    blocks = _read_content_blocks(line) if _TOOL_RESULT_MARKER in line else []

    return any(_is_never_ran_result(block, tool_use_id) for block in blocks)


def _is_never_ran_result(block: dict[str, object], tool_use_id: str) -> bool:
    is_error_result = (
        block.get("type") == _TOOL_RESULT_TYPE
        and block.get("tool_use_id") == tool_use_id
        and block.get("is_error") is True
    )

    return is_error_result and _NEVER_RAN_RESULT_PATTERN.match(_read_block_text(block).lstrip()) is not None


def _read_block_text(block: dict[str, object]) -> str:
    content = block.get("content")

    if isinstance(content, str):
        return content
    elif isinstance(content, list):
        return "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    else:
        return ""


def _read_pending_start(pending: Path, root: str, path: str) -> float | None:
    """When a running call began, if its snapshots cover the file, or None when they do not.

    A pending file removed meanwhile belongs to a call whose events are
    already in its record, so it is skipped.
    """
    try:
        call = _parse_pending_call(pending.read_text(encoding=_TEXT_ENCODING))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return _read_modified_time(pending)
    else:
        return call.start if call.is_covering(root, path) else None


def _parse_pending_call(text: str) -> PendingCall:
    """A pending file's call; files written before unknown scopes were kept have none, and fields a newer hook added
    are skipped, as in records."""
    payload = json.loads(text)
    snapshots = [
        RepositorySnapshot(**_select_fields(snapshot, _SNAPSHOT_FIELDS)) for snapshot in payload[_SNAPSHOTS_FIELD]
    ]
    unknown = [
        SnapshotScope(**_select_fields(scope, _SCOPE_FIELDS)) for scope in payload.get(_UNKNOWN_SCOPES_FIELD, [])
    ]

    return PendingCall(float(payload["start"]), snapshots, unknown)


def _read_modified_time(path: Path) -> float | None:
    """A file's modification time, or None when it was removed meanwhile, as hooks remove pending files."""
    try:
        modified = path.stat().st_mtime
    except FileNotFoundError:
        return None
    else:
        return modified


def _align_parallel_writes(own: Iterable[WriteEvent]) -> list[WriteEvent]:
    """This session's writes in the order they ended, each starting where its parallel own writes left the file.

    One session can run calls side by side, and a call takes its before
    snapshot as it starts, so a call that ends later also shows what an
    earlier-ending call wrote meanwhile. Read as they are, the chain would
    show someone else undoing that write and the later call redoing it,
    which tangles the session's own lines with lines of no one.
    """
    aligned: list[WriteEvent] = []

    for event in sorted(own, key=_get_event_end):
        is_parallel = (
            bool(aligned) and aligned[-1].after != event.before and _is_taken_before_own_writes(aligned, event)
        )

        aligned.append(replace(event, before=aligned[-1].after) if is_parallel else event)
    return aligned


def _is_taken_before_own_writes(aligned: Sequence[WriteEvent], event: WriteEvent) -> bool:
    """Whether nothing but own writes that ran during the event changed the file after its before snapshot.

    That holds when the latest own writes, followed back as an unbroken chain
    while each overlaps the event, reach one that started from the event's
    before snapshot. Overlap here takes no margin: a margin would widen what
    counts as the session's own, while a missed overlap only leaves the chain
    as recorded, so the commit asks.
    """
    chain_after = aligned[-1].after

    for previous in reversed(aligned):
        if previous.after != chain_after or not _is_overlapping_within(previous, event, 0.0):
            return False
        elif previous.before == event.before:
            return True
        else:
            chain_after = previous.before
    return False


def _list_foreign_edges(
    root: str,
    own: Sequence[WriteEvent],
    foreign: Sequence[WriteEvent | UnknownWrite],
) -> list[tuple[str, str, float]]:
    """Other sessions' recorded writes as (before, after, end) texts, those that can bridge a gap in the own chain.

    Contents are compared as text, as the line weave compares them, so a
    file that is gone and an empty one are the same. Only another session's
    recorded contents explain a gap: a snapshot that failed or a call still
    running says nothing about what it wrote. Writes that ended before this
    session's first one cannot bridge a gap, so their contents are not read.
    """
    return [
        (_read_blob(root, event.before), _read_blob(root, event.after), event.end)
        for event in foreign
        if isinstance(event, WriteEvent) and event.end >= own[0].start
    ]


def _list_unexplained_steps(
    root: str,
    own: Sequence[WriteEvent],
    edges: Sequence[tuple[str, str, float]],
    working_text: str,
) -> frozenset[int]:
    """The gaps in this session's chain of writes that no chain of other sessions' writes bridges.

    A gap is what changed after one own write and before the next, or after
    the last one; its step is the number of the own write after it, or one
    past the last. A gap no edge bridges stays unexplained and the commit asks.
    """
    ends = [_read_blob(root, event.after) for event in own]
    starts = [*(_read_blob(root, event.before) for event in own[1:]), working_text]
    gaps = enumerate(zip(own, ends, starts), start=2)

    return frozenset(
        step
        for step, (previous, end, start) in gaps
        if end != start and not _is_bridged(end, start, previous.start, edges)
    )


def _find_commit_points(
    root: str,
    path: str,
    own: Sequence[WriteEvent],
    writes: Sequence[WriteEvent | UnknownWrite],
    edges: Sequence[tuple[str, str, float]],
    working_text: str,
) -> tuple[CommitPoint, ...]:
    """The commits of the file since this session's first write, each with the file as the records show it then.

    Git keeps whole seconds, so an own write that ended within the commit's
    second may have come before it or after: a point is made for each count
    of own writes it may have followed. The file then is what the last
    recorded write of anyone left that ended by the commit's second and
    before the next own write began. A count is left out when no own write
    precedes it, or when other sessions' writes do not lead from the own
    write before it through that content to the own write after it, since
    something the record does not see changed the file then. A point whose
    commit holds anything but its parent plus this session's lines of then
    adds nothing when the lines are built. Git history that cannot be read
    gives none, as the points only spare questions.
    """
    ends = [event.end for event in own]
    following = [*(_read_blob(root, event.before) for event in own[1:]), working_text]
    recorded = sorted((event for event in writes if isinstance(event, WriteEvent)), key=_get_event_end)
    points: list[CommitPoint] = []

    for file_commit in _list_file_commits(root, path, own[0].start):
        moment = file_commit.time + _COMMIT_TIME_RESOLUTION_SECONDS
        earliest = max(bisect.bisect_left(ends, file_commit.time), 1)

        for count in range(earliest, bisect.bisect_right(ends, moment) + 1):
            bound = min(moment, own[count].start) if count < len(own) else moment
            file_then = _find_file_then(root, recorded, bound)

            if file_then is not None and _is_on_chain(root, own[count - 1], file_then, following[count - 1], edges):
                points.append(_make_commit_point(root, path, file_commit, count, file_then))
    return tuple(points)


def _list_file_commits(root: str, path: str, since: float) -> list[_FileCommit]:
    """The commits in HEAD's history that changed the file from a time on, oldest first; none if git fails."""
    output = _try_git(
        root,
        "log",
        "--reverse",
        f"--since=@{math.floor(since)}",
        _FILE_COMMIT_FORMAT,
        _HEAD_REVISION,
        "--",
        path,
    )
    lines = decode_content(output).splitlines() if output is not None else []

    return [_parse_file_commit(line) for line in lines if line.strip()]


def _parse_file_commit(line: str) -> _FileCommit:
    """One `%H %ct %P` line: the commit, its committer time, and its parents, of which the first is kept."""
    commit, committed_time, *parents = line.split()

    return _FileCommit(commit, float(committed_time), parents[0] if parents else None)


def _find_file_then(root: str, recorded: Sequence[WriteEvent], moment: float) -> str | None:
    """The content the last recorded write that ended by a moment left, or None when none had ended."""
    ended = [event for event in recorded if event.end <= moment]

    if ended:
        return _read_blob(root, ended[-1].after)
    else:
        return None


def _is_on_chain(
    root: str,
    previous: WriteEvent,
    file_then: str,
    following: str,
    edges: Sequence[tuple[str, str, float]],
) -> bool:
    """Whether other sessions' writes lead from an own write through a content to what came after it."""
    previous_after = _read_blob(root, previous.after)

    return _is_bridged(previous_after, file_then, previous.start, edges) and _is_bridged(
        file_then, following, previous.start, edges
    )


def _make_commit_point(root: str, path: str, file_commit: _FileCommit, count: int, file_then: str) -> CommitPoint:
    parent_text = _read_blob(root, _read_committed_blob(root, file_commit.parent, path))
    committed_text = _read_blob(root, _read_committed_blob(root, file_commit.commit, path))

    return CommitPoint(count, file_then, parent_text, committed_text)


def _is_bridged(start: str, target: str, since: float, edges: Sequence[tuple[str, str, float]]) -> bool:
    """Whether other sessions' writes, as (before, after, end) texts, that ended after `since` lead from one content
    to another."""
    reached = {start}
    frontier = [start]

    while frontier:
        content = frontier.pop()
        following = [after for before, after, end in edges if before == content and end >= since]
        new = [after for after in following if after not in reached]

        reached.update(new)
        frontier.extend(new)
    return target in reached


def _make_recorded_write(event: WriteEvent, foreign: Sequence[WriteEvent | UnknownWrite]) -> RecordedWrite:
    before = _read_blob(event.root, event.before)
    after = _read_blob(event.root, event.after)

    return RecordedWrite(before, after, _is_contested(event, foreign))


def _is_contested(event: WriteEvent, foreign: Sequence[WriteEvent | UnknownWrite]) -> bool:
    """Whether another session may have written part of this write's change.

    An Edit or Write that its own reported change explains exactly is the
    session's whatever ran meanwhile, and one with anything else in its
    snapshots is not. Any other write is contested when another session's
    write, unknown write, or running call overlaps its time.
    """
    if event.exact is not None:
        return not event.exact
    else:
        return any(_is_overlapping(event, other) for other in foreign)


def _is_overlapping(event: WriteEvent, other: WriteEvent | UnknownWrite) -> bool:
    """Whether two writes' times overlap, widened by a margin when either is a record whose times do not enclose
    its snapshots (an earlier record format, or a running call's pending file)."""
    is_enclosed = min(event.record_format, other.record_format) >= RECORD_FORMAT
    margin = 0.0 if is_enclosed else _OVERLAP_MARGIN_SECONDS

    return _is_overlapping_within(event, other, margin)


def _is_overlapping_within(event: WriteEvent, other: WriteEvent | UnknownWrite, margin: float) -> bool:
    return other.start < event.end + margin and event.start < other.end + margin


def _get_event_end(event: WriteEvent) -> float:
    return event.end


def _read_snapshot_blob(snapshot: RepositorySnapshot, path: str) -> str | None:
    if path in snapshot.blobs:
        return snapshot.blobs[path]
    else:
        return _read_committed_blob(snapshot.root, snapshot.head, path)


def _expand_known_command(command: str, cwd: str | None) -> list[CommandCall] | None:
    """The calls a command line runs, or None when it cannot be followed, so it is taken as one that may write.

    Any failure of the expansion counts, since leaving a command unexpanded
    only keeps today's snapshots.
    """
    try:
        calls = expand_shell_command(command, cwd, _get_config_directory())
    except Exception:
        return None
    else:
        return calls


def _is_tree_keeping(call: CommandCall) -> bool:
    """Whether a call leaves every working tree as it was, judged only from programs whose effect is known.

    A call that sets or exports where git and gh read their configuration
    does not count, since a push or gh call it reaches may then run what
    that configuration names.
    """
    moves_configuration = any(name in _CONFIGURATION_LOCATION_VARIABLES for name, _ in _list_call_variables(call))

    if call.writes_file or call.dynamic_name or moves_configuration or not _is_git_environment_safe(call):
        return False
    elif call.argv:
        return _is_tree_keeping_program(call)
    else:
        return True


def _is_tree_keeping_program(call: CommandCall) -> bool:
    """A local script can carry a reading program's name, so a program counts by its bare name, and the
    commit wrapper and the report only as the installed scripts beside this module."""
    argv = call.argv
    cwd = call.cwd
    git_command = parse_git_command(argv, cwd)
    script, script_arguments = _read_installed_script(argv, cwd)

    if git_command is not None:
        return _is_tree_keeping_git(git_command) and os.sep not in argv[0]
    elif argv[0] == _GH_PROGRAM:
        return _is_tree_keeping_gh(call)
    elif is_orca_call(call) and os.sep not in argv[0]:
        return writes_no_folder(call)
    elif argv[0] == JOBS_NAME:
        return is_jobs_listing(call)
    elif script == _COMMIT_WRAPPER_NAME:
        return cwd is not None
    elif script == _SESSION_WRITES_NAME:
        return script_arguments[:1] in ([_REPORT_COMMAND], [_ADOPT_COMMAND])
    elif script == CLEANUP_SCRIPT_NAME:
        return is_cleanup_preview(call)
    else:
        return os.sep not in argv[0] and argv[0] in _TREE_KEEPING_PROGRAMS


def _is_tree_keeping_git(git_command: GitCommand) -> bool:
    """Read and index subcommands, with only options that cannot touch the working tree or run another program."""
    subcommand = git_command.subcommand
    arguments = git_command.arguments
    is_safe_config = gives_only_display_settings(git_command)
    runs_program = any(argument.startswith(_PROGRAM_RUNNING_GIT_OPTIONS) for argument in arguments)

    if subcommand in _TREE_KEEPING_GIT_OPTIONS:
        return is_safe_config and _has_only_options(arguments, _TREE_KEEPING_GIT_OPTIONS[subcommand])
    elif subcommand == _PUSH_SUBCOMMAND:
        return is_safe_config and _is_tree_keeping_push(git_command)
    else:
        return is_safe_config and not runs_program and subcommand in _TREE_KEEPING_GIT_SUBCOMMANDS


def _is_tree_keeping_push(git_command: GitCommand) -> bool:
    """Whether a push can run no program on this computer, so it changes only the remote and remote-tracking refs.

    git 2.54's githooks, git-push, and git-config pages name what a push may
    run here: the pre-push and reference-transaction hooks, the receiving
    side's hooks when the remote is a local folder, --receive-pack and
    --exec, a remote helper (`<transport>::`, remote.<name>.vcs), the ssh
    command, a password prompt program, signing, submodule pushes, and
    credential helpers. A push that may use any of them, or with options or
    a remote this does not know, keeps its snapshot.
    """
    root = find_covered_root(git_command.work_dir) if git_command.work_dir else None
    options, positionals = _split_push_arguments(git_command.arguments)
    has_only_config_options = len(git_command.global_options) == 2 * len(git_command.config_values)
    config = _read_git_config(root) if root else None

    if root and config is not None:
        remotes = _list_remote_names(config)
        defaults = [value for key, values in config.items() if _DEFAULT_REMOTE_KEY.fullmatch(key) for value in values]

        return (
            has_only_config_options
            and bool(remotes)
            and all(option.split("=", 1)[0] in _TREE_KEEPING_PUSH_OPTIONS for option in options)
            and (not positionals or positionals[0] in remotes)
            and all(default in remotes for default in defaults)
            and not _has_hooks(root, _PUSH_HOOK_NAMES)
            and all(_is_network_remote(root, remote) for remote in remotes)
            and not _has_program_running_push_config(config)
        )
    else:
        return False


def _split_push_arguments(arguments: list[str]) -> tuple[list[str], list[str]]:
    """A push's options and its repository and refspecs, skipping the values of options that take one."""
    options: list[str] = []
    positionals: list[str] = []
    index = 0

    while index < len(arguments):
        argument = arguments[index]

        if argument.startswith("-"):
            options.append(argument)
            index += 2 if argument in _PUSH_OPTIONS_WITH_ARGUMENT else 1
        else:
            positionals.append(argument)
            index += 1
    return options, positionals


def _read_git_config(root: str) -> dict[str, list[str]] | None:
    """Every value git reads in the repository, by key, or None when git cannot list them."""
    output = _try_git(root, "config", "-z", "--list")

    if output is not None:
        entries = [entry.partition("\n") for entry in decode_content(output).split("\0") if entry]
        config: dict[str, list[str]] = {}

        for key, _, value in entries:
            config.setdefault(key, []).append(value)
        return config
    else:
        return None


def _list_remote_names(config: dict[str, list[str]]) -> list[str]:
    return [
        key[len(_REMOTE_PREFIX) : -len(_REMOTE_URL_SUFFIX)]
        for key in config
        if key.startswith(_REMOTE_PREFIX) and key.endswith(_REMOTE_URL_SUFFIX)
    ]


def _is_network_remote(root: str, remote: str) -> bool:
    """Whether every push address of a remote, after git's rewriting, is a network one and not a remote helper."""
    output = _try_git(root, "remote", "get-url", "--push", "--all", remote)
    urls = decode_content(output).split() if output else []

    return bool(urls) and all(_NETWORK_URL_PATTERN.fullmatch(url) and "::" not in url for url in urls)


def _has_program_running_push_config(config: dict[str, list[str]]) -> bool:
    signing = config.get(_PUSH_SIGN_KEY, [])
    submodules = config.get(_SUBMODULE_PUSH_KEY, [])
    is_signing = any(value.lower() not in _FALSE_CONFIG_VALUES for value in signing)
    is_pushing_submodules = any(value.lower() in _SUBMODULE_PUSH_VALUES for value in submodules)
    has_program_key = any(
        key in _PROGRAM_RUNNING_PUSH_KEYS
        or (key.startswith(_REMOTE_PREFIX) and key.endswith(_PROGRAM_RUNNING_REMOTE_SUFFIXES))
        for key in config
    )
    helpers = [value for key, values in config.items() if _CREDENTIAL_HELPER_KEY.fullmatch(key) for value in values]

    return is_signing or is_pushing_submodules or has_program_key or not all(map(_is_known_credential_helper, helpers))


def _is_known_credential_helper(helper: str) -> bool:
    """The helpers git ships, an empty value that resets the list, and GitHub CLI's, which keep credentials only."""
    return helper in _KNOWN_CREDENTIAL_HELPERS or _GH_CREDENTIAL_HELPER_PATTERN.fullmatch(helper) is not None


def _is_tree_keeping_gh(call: CommandCall) -> bool:
    """GitHub CLI sign-in commands, and commands that only show pull requests and runs, which write only gh's own
    configuration and the keychain."""
    group = call.argv[1] if len(call.argv) > 1 else ""
    command = call.argv[2] if len(call.argv) > 2 else ""

    return group == _GH_AUTH_GROUP or command in _TREE_KEEPING_GH_COMMANDS.get(group, frozenset())


def _has_only_options(arguments: list[str], allowed: frozenset[str]) -> bool:
    """Whether every option before the pathspec separator is one of allowed; abbreviated and bundled options are not."""
    options = arguments[: arguments.index(_PATHSPEC_SEPARATOR)] if _PATHSPEC_SEPARATOR in arguments else arguments

    return all(option in allowed for option in options if option.startswith("-"))


def _list_call_variables(call: CommandCall) -> list[tuple[str, str]]:
    """The variables a call sets for itself or exports."""
    exported = [_split_variable(argument) for argument in call.argv[1:]] if call.argv[:1] == ["export"] else []

    return [*call.assignments, *exported]


def _is_git_environment_safe(call: CommandCall) -> bool:
    """Whether the git variables a call sets, or exports, only pick an index or a display setting."""
    variables = _list_call_variables(call)
    config_keys = [value for name, value in variables if _GIT_CONFIG_KEY_PATTERN.fullmatch(name)]
    unsafe = [
        name
        for name, _ in variables
        if name.startswith(_GIT_ENVIRONMENT_PREFIX)
        and name not in _SAFE_GIT_VARIABLES
        and not _GIT_CONFIG_KEY_PATTERN.fullmatch(name)
        and not _GIT_CONFIG_VALUE_PATTERN.fullmatch(name)
    ]

    return not unsafe and all(map(is_display_git_setting, config_keys))


def _split_variable(argument: str) -> tuple[str, str]:
    name, _, value = argument.partition("=")

    return name, value


def _find_script_position(argv: list[str]) -> int:
    """Where the script a call runs sits: the program itself, or the first word after a Python interpreter's flags,
    as `python3 -u <script>` or `/usr/bin/python3.12 <script>` (review, 2026-12-12)."""
    is_interpreted = bool(PYTHON_PATTERN.match(os.path.basename(argv[0])))
    positions = (
        index for index in range(1, len(argv)) if find_script_index(argv, os.path.basename(argv[index])) == index
    )

    return next(positions, 0) if is_interpreted else 0


def _read_installed_script(argv: list[str], cwd: str | None) -> tuple[str, list[str]]:
    """The installed script beside this module that a call runs, directly or as `python3 <script>`, and its arguments.

    Any other program, or a relative path from an unknown folder, gives an empty name.
    """
    position = _find_script_position(argv)
    script = os.path.expanduser(argv[position])
    arguments = argv[position + 1 :]
    is_located = os.sep in script and (os.path.isabs(script) or cwd is not None)
    location = Path(cwd or "", script).resolve().parent if is_located else None

    if location == _SCRIPTS_DIRECTORY:
        return os.path.basename(script), arguments
    else:
        return "", arguments


def _has_hooks(root: str, names: Sequence[str]) -> bool:
    """Whether git may run one of these hooks in the repository; a hooks folder git cannot name counts as having one."""
    output = _try_git(root, "rev-parse", "--git-path", _HOOKS_DIRECTORY_NAME)
    hooks = Path(root, decode_content(output).strip()) if output is not None else None

    return hooks is None or any(os.access(hooks / name, os.X_OK) for name in names)


def _find_existing_directory(path: str) -> str:
    directory = path if os.path.isdir(path) else os.path.dirname(path)

    while directory and not os.path.isdir(directory):
        directory = os.path.dirname(directory)
    return directory or os.sep


def _take_repository_snapshot(root: str) -> RepositorySnapshot:
    status = _run_git(root, "--no-optional-locks", "status", "--porcelain=v1", "-z", "--untracked-files=all")
    paths = _parse_status_paths(decode_content(status))
    blobs, named = _list_snapshot_blobs(root, paths)

    return RepositorySnapshot(root, _read_head(root), blobs, covers_repository=True, named=named)


def _take_file_snapshot(root: str, path: str) -> RepositorySnapshot:
    return RepositorySnapshot(root, _read_head(root), _store_files(root, [path]), covers_repository=False)


def _parse_status_paths(output: str) -> list[str]:
    entries = output.split("\0")
    paths: list[str] = []
    index = 0

    while index < len(entries):
        entry = entries[index]

        index += 2 if entry[:1] and entry[0] in _RENAME_OR_COPY_STATUSES else 1
        if len(entry) > 3:
            paths.append(entry[3:])
    return paths


def _name_content(root: str, path: str, content: bytes | None) -> str | None:
    return _run_hash_object(root, ["hash-object", "--stdin", f"--path={path}"], content)


def _store_content(root: str, path: str, content: bytes | None) -> str | None:
    return _run_hash_object(root, ["hash-object", "-w", "--stdin", f"--path={path}"], content)


def _run_hash_object(root: str, arguments: list[str], content: bytes | None) -> str | None:
    """The object Git makes of a content as it would make it of the file at the path, None for a file that is gone."""
    return decode_content(_run_git(root, *arguments, input_bytes=content)).strip() if content is not None else None


def _check_no_filter_programs(root: str, paths: Sequence[str]) -> None:
    """`git check-attr` and `git config` read the attributes and the settings without running anything. A file
    counts as filtered when its attribute names a filter the settings give a program, since `git check-attr` shows
    `set`, `unset`, and `unspecified` alike for a filter of that name and for no filter at all (review of the code,
    2026-12-02)."""
    output = decode_content(_run_git(root, "check-attr", "-z", "filter", "--", *paths)) if paths else ""
    fields = output.split("\0")
    drivers = _list_filter_drivers(root) if paths else frozenset()
    filtered = [fields[index] for index in range(0, len(fields) - 2, 3) if fields[index + 2] in drivers]

    if filtered:
        raise SessionWritesError(f"{', '.join(filtered)} in {root}: a filter program would run to read the contents")


def _list_filter_drivers(root: str) -> frozenset[str]:
    try:
        return list_filter_drivers(["git", "-C", root])
    except GitReadError as error:
        raise SessionWritesError(str(error)) from error


def _list_snapshot_blobs(root: str, paths: Sequence[str]) -> tuple[dict[str, str | None], list[str]]:
    """The objects a command's snapshot records, with the files whose objects are only named: those too large for
    line tracking (is_line_tracked), whose writes load_file_history then leaves unseparated, as it cannot read them.

    Storing a large file can outlast Git's time limit, and Git leaves the partly written file in the object store
    whether it is killed or stopped (Git 2.54, tested 2026-12-16), while naming writes nothing. An Edit or Write
    still stores its own file whole (_take_file_snapshot), since its exactness check reads it back.
    """
    large = frozenset(path for path in paths if _is_large_file(root, path))
    stored = _store_files(root, [path for path in paths if path not in large])
    named = _name_files(root, [path for path in paths if path in large])
    blobs = {**stored, **named}

    return {path: blobs[path] for path in paths}, [path for path, blob in named.items() if blob is not None]


def _is_large_file(root: str, path: str) -> bool:
    """A path that cannot be examined is not large: storing it then gives None for one that is gone, and fails the
    snapshot for one Git cannot read."""
    try:
        size = Path(root, path).stat().st_size
    except OSError:
        return False
    else:
        return size > _MAX_TRACKED_BYTES


def _store_files(root: str, paths: Sequence[str]) -> dict[str, str | None]:
    return _hash_files(root, paths, _HASH_STORE_ARGUMENTS)


def _name_files(root: str, paths: Sequence[str]) -> dict[str, str | None]:
    """The objects the files make, worked out without writing them into the repository."""
    return _hash_files(root, paths, _HASH_NAME_ARGUMENTS)


def _hash_files(root: str, paths: Sequence[str], arguments: Sequence[str]) -> dict[str, str | None]:
    """None for a path that is not a file; Git runs only when there is a file to hash."""
    present = [path for path in paths if Path(root, path).is_file()]
    listing = "".join(f"{path}\n" for path in present)
    names = decode_content(_run_git(root, *arguments, input_bytes=encode_content(listing))).split() if present else []

    return {**dict.fromkeys(paths), **dict(zip(present, names))}


def _read_head(root: str) -> str | None:
    return _read_revision_name(root, _HEAD_REVISION)


def _read_committed_blob(root: str, head: str | None, path: str) -> str | None:
    return _read_revision_name(root, f"{head}:{path}") if head else None


def _read_revision_name(root: str, revision: str) -> str | None:
    """The object a revision names, None when Git knows no such name, as for an unborn HEAD or a file a commit lacks.
    Any other failure raises SessionWritesError: a base read as empty would show lines no session wrote as nobody's
    change (user decision, 2026-11-24)."""
    command = ["git", "-C", root, "rev-parse", "--verify", "--quiet", revision]

    try:
        result = subprocess.run(command, capture_output=True, timeout=_GIT_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise SessionWritesError(f"git rev-parse {revision} failed in {root}: {error}") from error
    else:
        return _read_revision_result(root, revision, result)


def _read_revision_result(root: str, revision: str, result: subprocess.CompletedProcess[bytes]) -> str | None:
    if result.returncode == 0:
        return decode_content(result.stdout).strip() or None
    elif result.returncode == _UNKNOWN_REVISION_EXIT_CODE:
        return None
    else:
        raise SessionWritesError(f"git rev-parse {revision} failed in {root}")


@functools.cache
def _read_blob(root: str, blob: str | None) -> str:
    if blob:
        return decode_content(_run_git(root, "cat-file", "blob", blob))
    else:
        return ""


def _is_text(content: bytes) -> bool:
    try:
        content.decode(_TEXT_ENCODING)
    except UnicodeDecodeError:
        return False
    else:
        return b"\0" not in content


def _run_git(
    directory: str,
    *arguments: str,
    input_bytes: bytes | None = None,
    environment: dict[str, str] | None = None,
) -> bytes:
    """Run git and return its output, raising SessionWritesError when it fails or hangs."""
    output = _try_git(directory, *arguments, input_bytes=input_bytes, environment=environment)

    if output is not None:
        return output
    else:
        raise SessionWritesError(f"git {' '.join(arguments[:2])} failed in {directory}")


def _try_git(
    directory: str,
    *arguments: str,
    input_bytes: bytes | None = None,
    environment: dict[str, str] | None = None,
) -> bytes | None:
    """Run git and return its output, or None when it fails, for queries whose failure is an answer.

    `environment` replaces the inherited one when given, such as to pick an index.
    """
    command = ["git", "-C", directory, *arguments]

    try:
        result = subprocess.run(
            command,
            input=input_bytes,
            env=environment,
            capture_output=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    else:
        return result.stdout if result.returncode == 0 else None


if __name__ == "__main__":
    if sys.argv[1:2] == [_REPORT_COMMAND] and sys.argv[2:]:
        sys.exit(_print_report(sys.argv[2:]))
    elif sys.argv[1:3] == [_ADOPT_COMMAND, _FROM_OPTION] and sys.argv[4:]:
        sys.exit(_adopt_files(sys.argv[3], sys.argv[4:]))
    else:
        print(__doc__.split("Usage", 1)[1].strip(), file=sys.stderr)
        sys.exit(_EXIT_USAGE)
