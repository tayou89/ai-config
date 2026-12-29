#!/usr/bin/env python3
"""Which session owns a task worktree: the one session that writes there.

Sessions that wrote in one worktree mixed each other's changes, and the
commit wrapper then guessed whose lines were whose from process lists and
write records, which kept asking the user (user decision, 2026-11-18). So
each linked worktree names its owner in its own Git folder
(`claude-owner.json`, which Git never tracks and `git worktree remove`
deletes with the folder), the folder guard (worktree-guard-hook.py) lets
only the owner write there, and the commit wrapper reads the record instead
of guessing. Codex runs, formatters, and a person's terminal in the folder
work for its owner.

A session is known by its desktop-app id first, which stays the same when
Claude Code restarts under it, and by its Claude Code id otherwise. An app
session has left when the app archived it; a terminal session has left when
its Claude Code process (its id and start time) no longer runs.

The first claim is atomic: the record is written to a temporary file and
hard-linked into place, which fails when another claim got there first. A
handover replaces the record under a lock that the operating system
releases when its holder exits, after checking that the owner is still the
one the caller read, as a compare-and-swap does. Gaps, the calls the guard
could not match to the owner record, are added and settled under the same
lock, so a gap added while a commit settles the ones it showed is kept for
the next one. Each gap names the claim of the folder its record found in
place when it was added under that lock; a gap counts as the owner's own
only when its session, its claim, and its time all say so, so a step of
the computer's clock alone can no longer make an earlier claim's gap the
owner's.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import functools
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, TypeVar

from integration_commands import is_process_id, is_process_running
from integration_lock import LockTimeoutError, hold_file_lock
from session_lineage import (
    APP_SESSION_PREFIX,
    CLI_SESSION_VARIABLE,
    HOST_SESSION_VARIABLE,
    CallReference,
    SessionIdError,
    complete_recorded_session_id,
    complete_session_id,
    find_session_record,
    is_archived,
    list_running_calls,
    read_app_session_id,
    read_cli_session_id,
    read_session_title,
    read_worktree_path,
)
from workflow_policy import (
    GIT_DIRECTORY_NAME,
    GitReadError,
    find_repository_root,
    list_filter_off_options,
)

OWNER_FILE_NAME = "claude-owner.json"
LOCK_FILE_NAME = "claude-owner.lock"
GAPS_FILE_NAME = "claude-owner-gaps.jsonl"
SHOW_COMMAND = "show"
CLAIM_COMMAND = "claim"
TAKE_COMMAND = "take"
HAND_OVER_COMMAND = "hand-over"
FROM_OPTION = "--from"
TO_OPTION = "--to"
UNKNOWN_NAME = "?"
_SETTLED_GAPS_FILE_NAME = "claude-owner-gaps-settled.jsonl"
_OFFERED_GAPS_FILE_NAME = "claude-owner-gaps-offered.jsonl"
_PROTECTED_PREFIX = "claude-owner"
_RECORD_FORMAT = 1
_FORMAT_KEY = "format"
_OWNER_KEY = "owner"
_TITLE_KEY = "title"
_CLAIMED_AT_KEY = "claimedAt"
_METHOD_KEY = "method"
_PREVIOUS_KEY = "previous"
_CLAIM_KEY = "claim"
_APP_SESSION_KEY = "appSession"
_CLI_SESSION_KEY = "cliSession"
_PROCESS_KEY = "process"
_PID_KEY = "pid"
_STARTED_KEY = "started"
_GAP_ID_KEY = "id"
_GAP_TIME_KEY = "time"
_GAP_SESSION_KEY = "session"
_GAP_WHAT_KEY = "what"
_GAP_CALL_KEY = "call"
_GAP_CLAIM_KEY = "claim"
_GAP_TRANSCRIPT_KEY = "transcript"
_GAP_MARK_KEY = "mark"
_GAP_SETTLED_KEY = "settledBecause"
_OFFER_GAP_KEY = "gap"
_STATUS_PATH_FIELDS = {"1": 8, "2": 9, "u": 10, "?": 1}
_RENAME_STATUS = "2"
_STATUS_SEPARATOR = "\0"
_FIELD_SEPARATOR = " "
_HASH_CHUNK_BYTES = 1 << 20
_GITDIR_PREFIX = "gitdir:"
COMMONDIR_FILE = "commondir"
_WORKTREE_LINK_FILE = "gitdir"
_REPOSITORY_VARIABLES = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_INDEX_FILE"}
)
_LOCK_WAIT_SECONDS = 2.0
_LOCK_POLL_SECONDS = 0.02
_SESSION_PROCESS_NAME = "claude"
_MAX_ANCESTORS = 12
_PS_FIELD_COUNT = 7
_PS_TIMEOUT_SECONDS = 3
_PS_ENVIRONMENT = {"TZ": "UTC", "LC_ALL": "C"}
_USES_PROC = sys.platform.startswith("linux")
_PROC_ROOT = Path("/proc")
_PROC_STAT_FILE_NAME = "stat"
_BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")
_BOOT_TICKS_SCHEME = "linux-boot-ticks"
_MARK_SEPARATOR = ":"
_BOOT_ID_PATTERN = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_BOOT_ID_FORM = re.compile(_BOOT_ID_PATTERN)
_DIGITS_PATTERN = "[0-9]+"
_DIGITS_FORM = re.compile(_DIGITS_PATTERN)
_BOOT_TICKS_FORM = re.compile(_MARK_SEPARATOR.join([_BOOT_TICKS_SCHEME, _BOOT_ID_PATTERN, _DIGITS_PATTERN]))
_PS_START_FORM = re.compile("[A-Z][a-z]{2} [A-Z][a-z]{2} +[0-9]{1,2} [0-9]{2}:[0-9]{2}:[0-9]{2} [0-9]{4}")
_DECODE_ERRORS = "replace"
_STAT_COMMAND_OPENING = "("
_STAT_COMMAND_CLOSING = ")"
_STAT_PARENT_INDEX = 1
_STAT_START_INDEX = 19
_GIT_TIMEOUT_SECONDS = 10
_MARK_FILE_LIMIT = 500
_MARK_BYTE_LIMIT = 64 << 20
_MARK_SECONDS_LIMIT = 2.0
_WITH_LAST_COMMIT_OPTION = "--with-tree=HEAD"
_ENCODING = "utf-8"
_EXIT_FAILED = 1
_Result = TypeVar("_Result")


class OwnerFileError(Exception):
    """The owner record exists but cannot be read, or changed while it was being claimed."""


class OwnerBusyError(Exception):
    """Another handover of the same folder held its lock for longer than this one waits."""


class _OwnerCommandError(Exception):
    """A command-line request that the folder's owner record does not allow."""


class _ProcessLookupError(Exception):
    """`ps` could not say whether a process runs: it failed, timed out, or printed what this does not read."""


class ClaimMethod(str, Enum):
    CREATED = "created"
    APP_WORKTREE = "app-worktree"
    FIRST_WRITE = "first-write"
    HANDED_OVER = "handed-over"
    TAKEN_OVER = "taken-over"


class OwnerState(Enum):
    ACTIVE = "active"
    GONE = "gone"
    UNKNOWN = "unknown"


class AccessKind(Enum):
    """What a session may do in a task worktree before it writes there."""

    OWN = "own"
    CLAIM = "claim"
    CLAIM_ASKING = "claim-asking"
    TAKE = "take"
    TAKE_ASKING = "take-asking"
    OTHERS = "others"

    @property
    def is_asking(self) -> bool:
        return self in (AccessKind.CLAIM_ASKING, AccessKind.TAKE_ASKING)

    @property
    def is_taking(self) -> bool:
        return self in (AccessKind.CLAIM, AccessKind.CLAIM_ASKING, AccessKind.TAKE, AccessKind.TAKE_ASKING)


@dataclass(frozen=True)
class ProcessMark:
    """A process and its start, which tells it apart from a later process given the same id: the start time `ps`
    shows on macOS, and on Linux the boot id and the clock ticks from boot to the start
    (`linux-boot-ticks:<boot id>:<ticks>`).
    """

    pid: int
    started: str


@dataclass(frozen=True)
class SessionIdentity:
    app_session: str | None
    cli_session: str | None
    process: ProcessMark | None

    @property
    def name(self) -> str:
        return self.app_session or self.cli_session or UNKNOWN_NAME

    def is_same(self, other: SessionIdentity) -> bool:
        """The app id decides when both have one, since Claude Code's id changes when the app restarts it."""
        if self.app_session and other.app_session:
            return self.app_session == other.app_session
        else:
            return bool(self.cli_session) and self.cli_session == other.cli_session

    def _is_named(self, name: str | None) -> bool:
        """Whether a recorded session name, which is the app id or else the Claude Code id, names this session."""
        return name is not None and name in (self.app_session, self.cli_session)


@dataclass(frozen=True)
class FolderOwner:
    """A folder's owner. `claim` names this claim of the folder, which a handover or a new claim replaces and a
    refresh of the owner's process keeps; a record written before claims were named has None."""

    owner: SessionIdentity
    title: str
    claimed_at: float
    method: ClaimMethod
    previous: SessionIdentity | None
    claim: str | None = None

    def describe(self) -> str:
        return f"{self.title} ({self.owner.name})" if self.title else self.owner.name


@dataclass(frozen=True)
class LinkedWorktree:
    """A worktree `git worktree add` made, and its own Git folder inside the repository's common one."""

    root: Path
    git_directory: Path

    @property
    def owner_file(self) -> Path:
        return self.git_directory / OWNER_FILE_NAME

    @property
    def lock_file(self) -> Path:
        return self.git_directory / LOCK_FILE_NAME

    @property
    def gaps_file(self) -> Path:
        return self.git_directory / GAPS_FILE_NAME

    @property
    def settled_gaps_file(self) -> Path:
        return self.git_directory / _SETTLED_GAPS_FILE_NAME

    @property
    def offered_gaps_file(self) -> Path:
        return self.git_directory / _OFFERED_GAPS_FILE_NAME


@dataclass(frozen=True)
class FolderAccess:
    worktree: LinkedWorktree
    kind: AccessKind
    owner: FolderOwner | None
    method: ClaimMethod | None


@dataclass(frozen=True)
class GuardGap:
    """A call the folder guard could not match to the owner record, so another session's write may have run there:
    a take the user was asked about whose step after the call did not finish, or a write approved after another
    session took the folder.

    `line` is the record's line as read, which settling matches, so a gap added after it was read stays;
    `call_id` is the tool call's id, None for a record written before ids were kept; `transcript` is the transcript of
    the session that noted a pending gap, which tells whether its call ran; `mark` is what a commit in the folder could
    take in before the call, as `read_content_mark` writes it, for a call that may write there without taking it;
    `claim` names the claim of the folder in place when the gap was added, None when there was none or the record
    cannot tell.
    """

    time: float
    session: str | None
    what: str
    line: str
    call_id: str | None = None
    transcript: str | None = None
    mark: str | None = None
    claim: str | None = None


@dataclass(frozen=True)
class _GapOffer:
    """One line of the record of gaps a dialog listed: `line` as read, which settling keeps or drops, `gap_line` the
    line of the gap it listed, which settling matches, and `call` the call that dialog asked about, None for a line
    written before the record kept the call, which counts as no dialog shown."""

    line: str
    gap_line: str
    call: CallReference | None


class _MarkForm(Enum):
    """How a process start was written: by `ps` (macOS, and older Linux marks), as Linux boot ticks, or broken."""

    PS_START = "ps start"
    BOOT_TICKS = "boot ticks"
    BROKEN = "broken"


@dataclass(frozen=True)
class _ProcessRow:
    parent: int
    started: str
    command: str


def find_linked_worktree(path: Path) -> LinkedWorktree | None:
    """The linked worktree holding a path, or None in an original checkout, a submodule, or outside Git.

    It reads the worktree's `.git` file and runs Git only when the folder
    that file names holds no worktree record, so the guard can ask it of
    every path a command names, mostly without running Git. Raises GitReadError
    when a `.git` entry other than a folder cannot be read, names no Git
    folder, or names one that is gone or holds neither a worktree record nor
    a repository of its own, such as an empty folder or a worktree record
    that lost its link to the shared Git folder, since Git could not use the
    folder then; a submodule's Git folder is a repository of its own.
    """
    root = find_repository_root(path)

    if root is None or (root / GIT_DIRECTORY_NAME).is_dir():
        return None
    else:
        return _read_linked_worktree(root, root / GIT_DIRECTORY_NAME)


def _read_linked_worktree(root: Path, git_file: Path) -> LinkedWorktree | None:
    git_directory = _read_git_file(git_file)

    if (git_directory / COMMONDIR_FILE).is_file():
        return LinkedWorktree(root.resolve(), git_directory)
    elif _is_separate_repository(git_directory):
        return None
    elif git_directory.is_dir():
        raise GitReadError(f"{git_file} names {git_directory}, which holds neither a worktree record nor a repository")
    else:
        raise GitReadError(f"{git_file} names {git_directory}, which is gone")


def _is_separate_repository(git_directory: Path) -> bool:
    """A Git folder that holds a repository of its own, such as a submodule's or one `git clone --separate-git-dir`
    made, as Git itself confirms with the location variables it would inherit left out; a worktree's record, which
    names a checkout of its own, is none. Raises GitReadError when Git cannot run, since the folder could not be told
    apart then."""
    environment = {name: value for name, value in os.environ.items() if name not in _REPOSITORY_VARIABLES}
    command = ["git", "--git-dir", str(git_directory), "rev-parse", "--git-dir"]

    if os.path.lexists(git_directory / _WORKTREE_LINK_FILE):
        return False
    else:
        try:
            result = subprocess.run(
                command,
                env=environment,
                capture_output=True,
                text=True,
                encoding=_ENCODING,
                timeout=_GIT_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise GitReadError(f"git could not check {git_directory}: {error}") from error
        else:
            return result.returncode == 0


def read_current_identity(cli_session: str | None = None) -> SessionIdentity | None:
    """This session's identity from the app's variable and Claude Code's id, or None outside a Claude session.

    A hook passes the id its input names, since Claude Code may not export it to hooks.
    """
    app_session = os.environ.get(HOST_SESSION_VARIABLE) or None
    cli = cli_session or os.environ.get(CLI_SESSION_VARIABLE) or None

    if app_session or cli:
        return SessionIdentity(app_session, cli, None if app_session else _find_session_process())
    else:
        return None


def read_identity_title(identity: SessionIdentity) -> str:
    record = find_session_record(identity.app_session) if identity.app_session else None

    return read_session_title(record) if record is not None else ""


def read_owner(worktree: LinkedWorktree) -> FolderOwner | None:
    """The folder's owner, or None when nobody claimed it. Raises OwnerFileError when the record is unreadable."""
    try:
        text = worktree.owner_file.read_text(encoding=_ENCODING)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as error:
        raise OwnerFileError(f"{worktree.owner_file} cannot be read: {error}") from error
    else:
        return _parse_owner(text, worktree.owner_file)


def read_owner_state(owner: FolderOwner) -> OwnerState:
    """Whether the owner session still runs; one the app has no record of, or with no process known, is unknown."""
    identity = owner.owner
    record = find_session_record(identity.app_session) if identity.app_session else None

    if identity.app_session and record is None:
        return OwnerState.UNKNOWN
    elif identity.app_session:
        return OwnerState.GONE if is_archived(record) else OwnerState.ACTIVE
    elif identity.process is not None:
        return _read_process_state(identity.process)
    else:
        return OwnerState.UNKNOWN


def judge_access(worktree: LinkedWorktree, identity: SessionIdentity) -> FolderAccess:
    """What this session may do in the folder: write as its owner, claim or take it (asking or not), or only read.

    Raises OwnerFileError when the owner record is unreadable.
    """
    owner = read_owner(worktree)

    if owner is not None and owner.owner.is_same(identity):
        return FolderAccess(worktree, AccessKind.OWN, owner, None)
    elif owner is not None and read_owner_state(owner) != OwnerState.GONE:
        return FolderAccess(worktree, AccessKind.OTHERS, owner, None)
    elif owner is not None:
        kind = AccessKind.TAKE_ASKING if has_uncommitted_changes(worktree) else AccessKind.TAKE

        return FolderAccess(worktree, kind, owner, ClaimMethod.TAKEN_OVER)
    elif is_app_worktree(worktree, identity):
        return FolderAccess(worktree, AccessKind.CLAIM, None, ClaimMethod.APP_WORKTREE)
    else:
        kind = AccessKind.CLAIM_ASKING if has_uncommitted_changes(worktree) else AccessKind.CLAIM

        return FolderAccess(worktree, kind, None, ClaimMethod.FIRST_WRITE)


def take_folder(access: FolderAccess, identity: SessionIdentity) -> FolderOwner:
    """Claim or take the folder as `access` judged it; the result names whoever owns it afterwards."""
    title = read_identity_title(identity)
    method = access.method or ClaimMethod.FIRST_WRITE

    if access.owner is None:
        return claim_folder(access.worktree, identity, title, method)
    else:
        return transfer_folder(access.worktree, access.owner, identity, title, method)


def claim_folder(worktree: LinkedWorktree, identity: SessionIdentity, title: str, method: ClaimMethod) -> FolderOwner:
    """Record the first owner of a folder; when another claim came first, return that one unchanged."""
    owner = FolderOwner(identity, title, time.time(), method, None, uuid.uuid4().hex)

    with _write_temporary_record(worktree, owner) as temporary:
        try:
            os.link(temporary, worktree.owner_file)
        except FileExistsError:
            existing = read_owner(worktree)

            if existing is not None:
                return existing
            else:
                raise OwnerFileError(f"{worktree.owner_file} changed while it was being claimed") from None
        else:
            return owner


def transfer_folder(
    worktree: LinkedWorktree,
    expected: FolderOwner,
    identity: SessionIdentity,
    title: str,
    method: ClaimMethod,
) -> FolderOwner:
    """Replace the owner only while it is still `expected`, and return whoever owns the folder afterwards.

    Raises OwnerBusyError when another handover holds the lock too long.
    """
    return _run_locked(worktree, lambda: _replace_owner(worktree, expected, identity, title, method))


def is_app_worktree(worktree: LinkedWorktree, identity: SessionIdentity) -> bool:
    """Whether the desktop app made this worktree for this session, as its record of the session names it."""
    record = find_session_record(identity.app_session) if identity.app_session else None
    named = read_worktree_path(record) if record is not None else None

    return named is not None and Path(named).resolve() == worktree.root


def has_uncommitted_changes(worktree: LinkedWorktree) -> bool:
    """Tracked changes or untracked files not ignored. Raises GitReadError when Git cannot tell, so taking the folder is
    refused rather than asked about without knowing what it holds (user decision, 2026-11-24). The guards ask it while
    they judge, so it neither refreshes the index, as a plain `git status` does, nor starts a file monitor or a filter
    program (reviews of the plan and the code, 2026-12-01 and 2026-12-02)."""
    return bool(_run_status(worktree, ["--porcelain"]).strip())


def read_content_mark(worktree: LinkedWorktree) -> str | None:
    """A digest of what a commit in the folder could take in: the branch's commit, each changed or new file's state
    and staged object, and that file's content now, so a call that changed none of it leaves the same digest. Files
    Git ignores are left out, since no commit takes them in, and so is the worktree's Git folder (its config, hooks,
    and exclude list), which no commit takes in either, though a change there can change how a later commit runs.
    None when more than _MARK_FILE_LIMIT files or _MARK_BYTE_LIMIT bytes changed, or reading takes over
    _MARK_SECONDS_LIMIT seconds, so a busy computer never holds the call up and the step after it records the call as
    before (review, 2026-12-07). It reads the folder as has_uncommitted_changes does and raises GitReadError when Git
    cannot tell, and OSError when a listed file cannot be read."""
    started = time.monotonic()
    status = _run_status(worktree, ["--porcelain=v2", "-z", "--branch", "--untracked-files=all"])
    paths = [worktree.root / path for path in _list_status_paths(status)]
    is_small = len(paths) <= _MARK_FILE_LIMIT and sum(map(_measure_file, paths)) <= _MARK_BYTE_LIMIT
    contents = _hash_contents(paths, started) if is_small else None

    return hashlib.sha256(b"\0".join([status, *contents])).hexdigest() if contents is not None else None


def _measure_file(path: Path) -> int:
    try:
        return path.lstat().st_size if path.is_file() and not path.is_symlink() else 0
    except FileNotFoundError:
        return 0


def _hash_contents(paths: list[Path], started: float) -> list[bytes] | None:
    contents: list[bytes] = []

    for path in paths:
        if time.monotonic() - started > _MARK_SECONDS_LIMIT:
            return None
        else:
            contents.append(_hash_content(path))
    return contents


def _run_status(worktree: LinkedWorktree, options: list[str]) -> bytes:
    location = ["git", "-C", str(worktree.root)]
    command = [
        *location,
        "-c",
        "core.fsmonitor=false",
        "--no-optional-locks",
        *list_filter_off_options(location),
        "status",
        *options,
    ]

    try:
        result = subprocess.run(command, capture_output=True, timeout=_GIT_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GitReadError(f"git status did not run in {worktree.root}: {error}") from error
    else:
        return _read_status_output(worktree, result)


def _read_status_output(worktree: LinkedWorktree, result: subprocess.CompletedProcess[bytes]) -> bytes:
    if result.returncode == 0:
        return result.stdout
    else:
        message = result.stderr.decode(_ENCODING, "replace").strip() or result.returncode

        raise GitReadError(f"git status failed in {worktree.root}: {message}")


def _list_status_paths(status: bytes) -> list[str]:
    """The changed and new files a `git status --porcelain=v2 -z` listing names; a rename's record is followed by one
    holding the file's old path, which is skipped."""
    records = os.fsdecode(status).split(_STATUS_SEPARATOR)
    paths: list[str] = []
    index = 0

    while index < len(records):
        kind = records[index][:1]
        fields = _STATUS_PATH_FIELDS.get(kind)

        if fields is not None:
            paths.append(records[index].split(_FIELD_SEPARATOR, fields)[-1])
        index += 2 if kind == _RENAME_STATUS else 1
    return paths


def _hash_content(path: Path) -> bytes:
    """A file's content digest, a link's target, or nothing for a path that is gone or a folder."""
    if path.is_symlink():
        return os.fsencode(os.readlink(path))
    elif path.is_file():
        return _hash_file(path)
    else:
        return b""


def _hash_file(path: Path) -> bytes:
    digest = hashlib.sha256()

    with path.open("rb") as stream:
        for chunk in iter(functools.partial(stream.read, _HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.digest()


def add_gap(
    worktree: LinkedWorktree,
    identity: SessionIdentity | None,
    what: str,
    call_id: str | None,
    transcript: str | None = None,
    mark: str | None = None,
) -> None:
    """Note one call the guard could not match to the owner record. Its runs before and after the call note the same
    call once, by `call_id`. Raises OwnerBusyError when a handover or a commit holds the folder's lock too long.
    """
    gap = {
        _GAP_ID_KEY: uuid.uuid4().hex,
        _GAP_CALL_KEY: call_id,
        _GAP_TIME_KEY: time.time(),
        _GAP_SESSION_KEY: identity.name if identity else None,
        _GAP_WHAT_KEY: what,
        _GAP_TRANSCRIPT_KEY: transcript,
        _GAP_MARK_KEY: mark,
    }

    _run_locked(worktree, lambda: _append_new_gap(worktree, gap))


def read_gaps(worktree: LinkedWorktree) -> list[GuardGap]:
    """The gaps not settled yet. A line that cannot be parsed still counts, so a damaged line never hides a gap, and
    a record that cannot be read raises OwnerFileError, since a dialog could not show what it holds and an approval
    of it would cover writes no one saw (user decision, 2026-11-24)."""
    try:
        lines = worktree.gaps_file.read_text(encoding=_ENCODING).splitlines()
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as error:
        raise OwnerFileError(f"the gap record {worktree.gaps_file} cannot be read: {error}") from error
    else:
        return [_parse_gap(line) for line in lines if line.strip()]


def list_asked_gaps(worktree: LinkedWorktree, gaps: Sequence[GuardGap]) -> list[GuardGap]:
    """The gaps the owner's commit asks about. The guard lets the owner write in its own folder anyway, so a gap its
    own call left after it took the folder cannot hide another session's write; a gap of no known session, one from
    before the owner took the folder, or any gap when the owner record cannot be read still asks. Gaps whose calls
    never ran or changed nothing are moved out first by the commit (harmless_calls.settle_old_gaps)."""
    owner = _try_read_owner(worktree)

    return [gap for gap in gaps if not _is_owner_gap(gap, owner)]


def holds_tracked_files(path: Path) -> bool:
    """Whether Git tracks a file at or under the path, read both as written and as the folder its links lead to, and
    in the last commit as well as the staging area, since a link to a tracked folder or a deletion staged before the
    call hid one (review, 2026-12-11); a path in no repository holds none, and Git failing to answer, as in a
    repository with no commit yet, counts as holding some."""
    return any(_holds_tracked_files(place) for place in dict.fromkeys([path, Path(os.path.realpath(path))]))


def _holds_tracked_files(path: Path) -> bool:
    try:
        root = find_repository_root(path)
        arguments = ["git", "-C", str(root), "ls-files", "-z", _WITH_LAST_COMMIT_OPTION, "--", str(path)]
        result = _run_ls_files(arguments) if root is not None else None
    except (GitReadError, OSError, subprocess.TimeoutExpired):
        return True
    else:
        return result is not None and (result.returncode != 0 or bool(result.stdout))


def settle_gaps(worktree: LinkedWorktree, shown: Sequence[GuardGap]) -> None:
    """Move the gaps a commit showed the user to the settled record; gaps added since stay for the next commit.

    Raises OwnerBusyError when the lock is held too long, and OSError when the records cannot be rewritten.
    """
    _run_locked(worktree, lambda: _move_settled_gaps(worktree, {gap.line for gap in shown}))


def settle_gaps_with_reasons(worktree: LinkedWorktree, reasons: dict[str, str]) -> None:
    """Move the gaps on these lines to the settled record, each with why it needs no question, so a transcript removed
    later cannot make it ask again; a line another reader moved meanwhile is left as it is. Raises as settle_gaps
    does."""
    _run_locked(worktree, lambda: _move_settled_gaps(worktree, set(reasons), reasons))


def settle_call_gaps(worktree: LinkedWorktree, call_id: str) -> None:
    """Settle the pending gap the guard noted for a call before it ran, once the call's own step after it took the
    folder or recorded that another session took it first. Raises as settle_gaps does."""
    pending = [gap for gap in read_gaps(worktree) if gap.call_id == call_id]

    if pending:
        settle_gaps(worktree, pending)


def is_protected_file(path: Path) -> bool:
    """Whether a path is an owner record, its lock, or a gap record, which only this module writes."""
    return path.name.startswith(_PROTECTED_PREFIX) and GIT_DIRECTORY_NAME in path.parts


def read_process_mark(pid: int) -> ProcessMark | None:
    """The process's mark, or None when it does not run or its start cannot be read."""
    try:
        row = _read_process_row(pid)
    except _ProcessLookupError:
        return None
    else:
        return ProcessMark(pid, row.started) if row is not None else None


def refresh_owner_process(worktree: LinkedWorktree, owner: FolderOwner, identity: SessionIdentity) -> None:
    """Record the owner's own Claude Code process once it acts, for a terminal session handed a folder by id alone,
    whose end could not be told otherwise, or whose own process was recorded in a form this computer no longer reads;
    only the owner's own call can name its process."""
    if owner.owner.is_same(identity) and _is_process_mark_due(owner.owner.process, identity.process):
        _run_locked(worktree, lambda: _store_if_unchanged(worktree, owner, dataclasses.replace(owner, owner=identity)))


def offer_gaps(worktree: LinkedWorktree, gaps: Sequence[GuardGap], call: CallReference) -> None:
    """Keep the gaps a dialog is about to show with the call it asks about, so the commit takes in only gaps the user
    saw: the dialog may never reach the user, as when another hook refuses the call, and the user may decline it, so
    list_unoffered_gaps counts it only while the call's transcript holds no result for it: the commit runs inside the
    call it asked about (follow-up of 2026-12-11)."""
    if gaps:
        _run_locked(worktree, lambda: _append_new_gap_offers(worktree, gaps, call))


def list_unoffered_gaps(worktree: LinkedWorktree, gaps: Sequence[GuardGap]) -> list[GuardGap]:
    """The gaps no dialog showed: none listed them, or every dialog that did asked about a call that is no longer
    running, which another hook's refusal or the user's no also ends, or was kept without its call. Only the dialogs
    that listed one of these gaps are read against their transcripts."""
    wanted = {gap.line for gap in gaps}
    relevant = [offer for offer in _read_gap_offers(worktree) if offer.gap_line in wanted]
    running = list_running_calls([offer.call for offer in relevant if offer.call is not None])
    seen = {offer.gap_line for offer in relevant if offer.call is not None and offer.call in running}

    return [gap for gap in gaps if gap.line not in seen]


def parse_owner_command(arguments: Sequence[str]) -> argparse.Namespace | None:
    """This script's command line as it reads it, or None for one it would refuse, so the folder guard judges the
    same command and folder the script acts on."""
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return _parse_command_line(arguments, exit_on_error=False)
    except (argparse.ArgumentError, SystemExit):
        return None


def _run_locked(worktree: LinkedWorktree, action: Callable[[], _Result]) -> _Result:
    try:
        with hold_file_lock(worktree.lock_file, _LOCK_WAIT_SECONDS, _LOCK_POLL_SECONDS):
            return action()
    except LockTimeoutError as error:
        raise OwnerBusyError(f"another session is changing who owns {worktree.root}; try again") from error


def _store_if_unchanged(worktree: LinkedWorktree, expected: FolderOwner, owner: FolderOwner) -> None:
    if read_owner(worktree) == expected:
        with _write_temporary_record(worktree, owner) as temporary:
            os.replace(temporary, worktree.owner_file)


def _replace_owner(
    worktree: LinkedWorktree,
    expected: FolderOwner,
    identity: SessionIdentity,
    title: str,
    method: ClaimMethod,
) -> FolderOwner:
    current = read_owner(worktree)

    if current == expected:
        owner = FolderOwner(identity, title, time.time(), method, expected.owner, uuid.uuid4().hex)

        _store_if_unchanged(worktree, expected, owner)
        return owner
    elif current is not None:
        return current
    else:
        return claim_folder(worktree, identity, title, method)


@contextlib.contextmanager
def _write_temporary_record(worktree: LinkedWorktree, owner: FolderOwner) -> Iterator[Path]:
    """A complete record in a temporary file beside the real one, removed afterwards if it was not moved there."""
    descriptor, name = tempfile.mkstemp(prefix=f"{OWNER_FILE_NAME}.", suffix=".tmp", dir=worktree.git_directory)
    temporary = Path(name)

    try:
        with os.fdopen(descriptor, "w", encoding=_ENCODING) as file:
            json.dump(_dump_owner(owner), file, ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def _move_settled_gaps(
    worktree: LinkedWorktree,
    settled_lines: set[str],
    reasons: dict[str, str] | None = None,
) -> None:
    gaps = read_gaps(worktree)
    kept = [gap.line for gap in gaps if gap.line not in settled_lines]
    moved = [_add_settle_reason(gap.line, (reasons or {}).get(gap.line)) for gap in gaps if gap.line in settled_lines]
    offered = [offer.line for offer in _read_gap_offers(worktree) if offer.gap_line not in settled_lines]

    _append_lines(worktree.settled_gaps_file, moved)
    _replace_lines(worktree.gaps_file, kept)
    _replace_lines(worktree.offered_gaps_file, offered)


def _add_settle_reason(line: str, reason: str | None) -> str:
    try:
        gap = json.loads(line) if reason is not None else None
    except ValueError:
        gap = None

    return json.dumps({**gap, _GAP_SETTLED_KEY: reason}, ensure_ascii=False) if isinstance(gap, dict) else line


def _append_new_gap(worktree: LinkedWorktree, gap: dict[str, Any]) -> None:
    """Append a gap naming the claim in place now, read under the folder's lock, which every handover holds too.

    An owner record written before claims were named gets a name first, so
    its later gaps can be told from those of an earlier claim; its earlier
    gaps name none and ask.
    """
    call_id = gap[_GAP_CALL_KEY]
    is_noted = call_id is not None and any(known.call_id == call_id for known in read_gaps(worktree))

    if not is_noted:
        owner = _name_claim(worktree, _try_read_owner(worktree))
        claimed = {**gap, _GAP_CLAIM_KEY: owner.claim if owner is not None else None}

        _append_line(worktree.gaps_file, json.dumps(claimed, ensure_ascii=False))


def _name_claim(worktree: LinkedWorktree, owner: FolderOwner | None) -> FolderOwner | None:
    """The owner with its claim named, storing a new name for a record written before names; the caller holds the
    folder's lock."""
    if owner is not None and owner.claim is None:
        named = dataclasses.replace(owner, claim=uuid.uuid4().hex)

        _store_if_unchanged(worktree, owner, named)
        return _try_read_owner(worktree)
    else:
        return owner


def _run_ls_files(arguments: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(arguments, capture_output=True, timeout=_GIT_TIMEOUT_SECONDS, check=False)


def _is_owner_gap(gap: GuardGap, owner: FolderOwner | None) -> bool:
    """Whether the owner's own call left the gap while its claim was in place: the session, the claim, and the time
    must all say so, so a gap added before claims were named, or under an earlier claim whose time a clock step set
    after the owner's, still asks."""
    if owner is not None:
        is_same_claim = gap.claim is not None and gap.claim == owner.claim

        return is_same_claim and owner.owner._is_named(gap.session) and gap.time >= owner.claimed_at
    else:
        return False


def _try_read_owner(worktree: LinkedWorktree) -> FolderOwner | None:
    try:
        return read_owner(worktree)
    except OwnerFileError:
        return None


def _read_gap_offers(worktree: LinkedWorktree) -> list[_GapOffer]:
    try:
        lines = worktree.offered_gaps_file.read_text(encoding=_ENCODING).splitlines()
    except FileNotFoundError:
        return []
    else:
        return [_parse_gap_offer(line) for line in lines if line.strip()]


def _parse_gap_offer(line: str) -> _GapOffer:
    """A line written before the record kept the call is the gap's own line, which still settles with it; so is a
    damaged line, which counts as no dialog shown."""
    try:
        data = json.loads(line)
    except (ValueError, RecursionError):
        return _GapOffer(line, line, None)
    else:
        gap_line = data.get(_OFFER_GAP_KEY) if isinstance(data, dict) else None

        if isinstance(gap_line, str) and gap_line:
            return _GapOffer(line, gap_line, CallReference.read_fields(data))
        else:
            return _GapOffer(line, line, None)


def _append_new_gap_offers(worktree: LinkedWorktree, gaps: Sequence[GuardGap], call: CallReference) -> None:
    """Run under the folder's lock, so a dialog that lists a gap twice keeps one line."""
    offered = {offer.gap_line for offer in _read_gap_offers(worktree) if offer.call == call}
    lines = [_make_offer_line(line, call) for line in dict.fromkeys(gap.line for gap in gaps) if line not in offered]

    if lines:
        _append_lines(worktree.offered_gaps_file, lines)


def _make_offer_line(gap_line: str, call: CallReference) -> str:
    return json.dumps({_OFFER_GAP_KEY: gap_line, **call.to_fields()}, ensure_ascii=False)


def _read_process_state(mark: ProcessMark) -> OwnerState:
    """Whether the marked process still runs; a mark this computer does not read the same way, broken or written in
    the other form, or whose number names no single process, is unknown whether or not its process id runs, since
    comparing it could take a running owner for an ended one."""
    if _read_mark_form(mark.started) == _get_reading_form() and is_process_id(mark.pid):
        return _compare_process_start(mark)
    else:
        return OwnerState.UNKNOWN


def _compare_process_start(mark: ProcessMark) -> OwnerState:
    try:
        row = _read_process_row(mark.pid)
    except _ProcessLookupError:
        return OwnerState.UNKNOWN
    else:
        return OwnerState.ACTIVE if row is not None and row.started == mark.started else OwnerState.GONE


def _read_mark_form(started: str) -> _MarkForm:
    if _BOOT_TICKS_FORM.fullmatch(started):
        return _MarkForm.BOOT_TICKS
    elif _PS_START_FORM.fullmatch(started):
        return _MarkForm.PS_START
    else:
        return _MarkForm.BROKEN


def _get_reading_form() -> _MarkForm:
    if _USES_PROC:
        return _MarkForm.BOOT_TICKS
    else:
        return _MarkForm.PS_START


def _append_line(path: Path, line: str) -> None:
    _append_lines(path, [line])


def _append_lines(path: Path, lines: Sequence[str]) -> None:
    with path.open("a", encoding=_ENCODING) as file:
        file.write("".join(f"{line}\n" for line in lines))


def _replace_lines(path: Path, lines: list[str]) -> None:
    if lines:
        descriptor, name = tempfile.mkstemp(prefix=f"{path.name}.", suffix=".tmp", dir=path.parent)

        with os.fdopen(descriptor, "w", encoding=_ENCODING) as file:
            file.write("".join(f"{line}\n" for line in lines))
        os.replace(name, path)
    else:
        path.unlink(missing_ok=True)


def _dump_owner(owner: FolderOwner) -> dict[str, Any]:
    return {
        _FORMAT_KEY: _RECORD_FORMAT,
        _OWNER_KEY: _dump_identity(owner.owner),
        _TITLE_KEY: owner.title,
        _CLAIMED_AT_KEY: owner.claimed_at,
        _METHOD_KEY: owner.method.value,
        _PREVIOUS_KEY: _dump_identity(owner.previous) if owner.previous is not None else None,
        _CLAIM_KEY: owner.claim,
    }


def _dump_identity(identity: SessionIdentity) -> dict[str, Any]:
    process = identity.process

    return {
        _APP_SESSION_KEY: identity.app_session,
        _CLI_SESSION_KEY: identity.cli_session,
        _PROCESS_KEY: {_PID_KEY: process.pid, _STARTED_KEY: process.started} if process is not None else None,
    }


def _parse_owner(text: str, path: Path) -> FolderOwner:
    try:
        data = json.loads(text)
        previous = data.get(_PREVIOUS_KEY)

        return FolderOwner(
            owner=_parse_identity(data[_OWNER_KEY]),
            title=str(data.get(_TITLE_KEY) or ""),
            claimed_at=float(data[_CLAIMED_AT_KEY]),
            method=ClaimMethod(data[_METHOD_KEY]),
            previous=_parse_identity(previous) if previous is not None else None,
            claim=_read_text_field(data, _CLAIM_KEY),
        )
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise OwnerFileError(f"{path} is not an owner record: {error}") from error


def _parse_identity(data: dict[str, Any]) -> SessionIdentity:
    process = data.get(_PROCESS_KEY)
    mark = ProcessMark(int(process[_PID_KEY]), str(process[_STARTED_KEY])) if process is not None else None
    cli_session_id = data.get(_CLI_SESSION_KEY) or None
    completed = complete_recorded_session_id(cli_session_id) if cli_session_id else None

    return SessionIdentity(data.get(_APP_SESSION_KEY) or None, completed, mark)


def _parse_gap(line: str) -> GuardGap:
    try:
        data = json.loads(line)

        return GuardGap(
            float(data[_GAP_TIME_KEY]),
            _read_text_field(data, _GAP_SESSION_KEY),
            str(data[_GAP_WHAT_KEY]),
            line,
            _read_text_field(data, _GAP_CALL_KEY),
            _read_text_field(data, _GAP_TRANSCRIPT_KEY),
            _read_text_field(data, _GAP_MARK_KEY),
            _read_text_field(data, _GAP_CLAIM_KEY),
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        return GuardGap(0.0, None, line.strip(), line)


def _read_text_field(data: dict[str, Any], key: str) -> str | None:
    """A field of another type, as in a damaged line, reads as missing, so the line still counts and the readers of
    its call never trip on it (review, 2026-12-07)."""
    value = data.get(key)

    return value if isinstance(value, str) else None


def _read_git_file(git_file: Path) -> Path:
    """The Git folder a `.git` file points to (`gitdir: <path>`). Raises GitReadError when the file cannot be read or
    names none, since Git could not use the folder either."""
    try:
        text = git_file.read_text(encoding=_ENCODING).strip()
    except (OSError, UnicodeDecodeError) as error:
        raise GitReadError(f"{git_file} cannot be read: {error}") from error
    else:
        location = text[len(_GITDIR_PREFIX) :].strip() if text.startswith(_GITDIR_PREFIX) else ""

        if location:
            return Path(os.path.realpath(git_file.parent / location))
        else:
            raise GitReadError(f"{git_file} names no Git folder")


def _find_session_process() -> ProcessMark | None:
    """The Claude Code process this call runs under, found among its ancestors by the program's name."""
    pid = os.getppid()

    for _ in range(_MAX_ANCESTORS):
        row = _read_process_row_or_none(pid)

        if row is None:
            return None
        elif os.path.basename(row.command) == _SESSION_PROCESS_NAME:
            return ProcessMark(pid, row.started)
        elif row.parent <= 1:
            return None
        else:
            pid = row.parent
    return None


def _read_process_row_or_none(pid: int) -> _ProcessRow | None:
    try:
        return _read_process_row(pid)
    except _ProcessLookupError:
        return None


def _is_process_mark_due(stored: ProcessMark | None, current: ProcessMark | None) -> bool:
    """Whether the owner's own call records its process: none is recorded yet, or the same process is recorded in a
    form this computer does not read, such as an older Linux mark written by `ps`, or a broken one."""
    if current is None:
        return False
    elif stored is None:
        return True
    else:
        return stored.pid == current.pid and _read_mark_form(stored.started) != _read_mark_form(current.started)


def _read_process_row(pid: int) -> _ProcessRow | None:
    if _USES_PROC:
        return _read_proc_row(pid)
    else:
        return _read_ps_row(pid)


def _read_proc_row(pid: int) -> _ProcessRow | None:
    """A process's parent, start, and program from `/proc/<pid>/stat` (proc(5)), or None when it does not run.

    The start is field 22, the clock ticks from boot to the start, which stays the same while the process lives;
    `ps lstart` adds the boot time, which Linux recomputes from the clock, so a running owner read as ended once the
    clock was adjusted (seen on WSL2). Raises _ProcessLookupError when the line or the boot id cannot be read, or the
    process runs while `/proc` hides it: a `/proc` mounted with `hidepid=2` shows another user's running process as a
    missing file rather than a refusal, so a missing file is checked by signal before it reads as an ended owner.
    """
    boot_id = _read_boot_id()

    try:
        text = (_PROC_ROOT / str(pid) / _PROC_STAT_FILE_NAME).read_text(encoding=_ENCODING, errors=_DECODE_ERRORS)
    except (FileNotFoundError, ProcessLookupError) as error:
        if is_process_running(pid):
            raise _ProcessLookupError(f"process {pid} runs but /proc does not show it") from error
        else:
            return None
    except OSError as error:
        raise _ProcessLookupError(str(error)) from error
    else:
        return _parse_proc_stat(pid, text, boot_id)


def _parse_proc_stat(pid: int, text: str, boot_id: str) -> _ProcessRow:
    """The program name sits in parentheses and may hold spaces or parentheses itself, so the fields after it are
    counted from the last closing one."""
    head, closing, rest = text.rpartition(_STAT_COMMAND_CLOSING)
    _, opening, command = head.partition(_STAT_COMMAND_OPENING)
    fields = rest.split()

    if closing and opening and _is_stat_fields(fields):
        started = _MARK_SEPARATOR.join([_BOOT_TICKS_SCHEME, boot_id, fields[_STAT_START_INDEX]])

        return _ProcessRow(int(fields[_STAT_PARENT_INDEX]), started, command)
    else:
        raise _ProcessLookupError(f"process {pid}: its stat line has no parent or start where proc(5) puts them")


@functools.cache
def _read_boot_id() -> str:
    """This boot's id (random(4)), which keeps a start counted from boot from matching a process of an earlier boot
    with the same id and ticks; raises _ProcessLookupError when it cannot be read or is not in the kernel's form."""
    try:
        boot_id = _BOOT_ID_PATH.read_text(encoding=_ENCODING).strip()
    except (OSError, UnicodeDecodeError) as error:
        raise _ProcessLookupError(f"{_BOOT_ID_PATH}: {error}") from error
    else:
        if _BOOT_ID_FORM.fullmatch(boot_id):
            return boot_id
        else:
            raise _ProcessLookupError(f"{_BOOT_ID_PATH} holds no boot id")


def _is_stat_fields(fields: Sequence[str]) -> bool:
    return (
        len(fields) > _STAT_START_INDEX
        and _DIGITS_FORM.fullmatch(fields[_STAT_PARENT_INDEX]) is not None
        and _DIGITS_FORM.fullmatch(fields[_STAT_START_INDEX]) is not None
    )


def _read_ps_row(pid: int) -> _ProcessRow | None:
    """A process's parent, start time, and program from `ps`, or None when it does not run.

    The start time is read in one fixed time zone and language, since processes that compare marks may run with
    different ones. Raises _ProcessLookupError when `ps` cannot tell, which must not read as an ended process.
    """
    try:
        result = subprocess.run(
            ["ps", "-o", "ppid=", "-o", "lstart=", "-o", "comm=", "-p", str(pid)],
            capture_output=True,
            text=True,
            encoding=_ENCODING,
            errors=_DECODE_ERRORS,
            env={**os.environ, **_PS_ENVIRONMENT},
            timeout=_PS_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise _ProcessLookupError(str(error)) from error
    else:
        return _parse_process_row(result)


def _parse_process_row(result: subprocess.CompletedProcess[str]) -> _ProcessRow | None:
    """`ps -p` exits 1 with no output when no such process runs; anything else it prints must be a full row."""
    fields = result.stdout.strip().split(None, _PS_FIELD_COUNT - 1)

    if result.returncode == 0 and len(fields) == _PS_FIELD_COUNT and fields[0].isdigit():
        return _ProcessRow(int(fields[0]), " ".join(fields[1:6]), fields[6])
    elif result.returncode == 1 and not result.stdout.strip():
        return None
    else:
        raise _ProcessLookupError(f"ps exited {result.returncode} with {result.stdout.strip()!r}")


def _resolve_session(text: str) -> SessionIdentity:
    """A session named by its app id (`local_…`), its Claude Code id, or enough of that id to name one session here,
    with the other id from the app's record, so the record keeps a whole id rather than its start. Raises
    SessionIdError for a text that names no session here or several, or has a shape no session id takes."""
    whole = complete_session_id(text)
    record = find_session_record(whole)

    if whole.startswith(APP_SESSION_PREFIX):
        return SessionIdentity(whole, read_cli_session_id(record) if record else None, None)
    else:
        return SessionIdentity(read_app_session_id(record) if record else None, whole, None)


def _parse_command_line(arguments: Sequence[str], exit_on_error: bool = True) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="folder_owner.py",
        description="Show or change who owns a task worktree.",
        exit_on_error=exit_on_error,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    take = commands.add_parser(TAKE_COMMAND, help="take the folder over from its owner (the guard may ask the user)")
    hand_over = commands.add_parser(HAND_OVER_COMMAND, help="hand the folder you own to another session")

    commands.add_parser(SHOW_COMMAND, help="name the folder's owner").add_argument("folder", nargs="?")
    commands.add_parser(CLAIM_COMMAND, help="claim a folder with no owner or one whose owner left").add_argument(
        "folder", nargs="?"
    )
    take.add_argument(FROM_OPTION, dest="session", required=True)
    take.add_argument("folder", nargs="?")
    hand_over.add_argument(TO_OPTION, dest="session", required=True)
    hand_over.add_argument("folder", nargs="?")
    return parser.parse_args(arguments)


def _run_command(arguments: argparse.Namespace) -> int:
    folder = arguments.folder or os.getcwd()
    worktree = find_linked_worktree(Path(folder).resolve())
    identity = read_current_identity()

    if worktree is None:
        raise _OwnerCommandError(f"{folder} is not inside a task worktree (a worktree `git worktree add` made)")
    elif arguments.command == SHOW_COMMAND:
        print(_describe_folder(worktree))
        return 0
    elif identity is None:
        raise _OwnerCommandError("run this in a Claude session: only a session can own a task worktree")
    elif arguments.command == CLAIM_COMMAND:
        return _claim_from_command(worktree, identity)
    elif arguments.command == TAKE_COMMAND:
        return _take_from_command(worktree, identity, _resolve_session(arguments.session))
    else:
        return _hand_over_from_command(worktree, identity, _resolve_session(arguments.session))


def _describe_folder(worktree: LinkedWorktree) -> str:
    owner = read_owner(worktree)

    if owner is not None:
        state = read_owner_state(owner).value

        return f"{worktree.root}: owned by {owner.describe()}, {state}, {owner.method.value}"
    else:
        return f"{worktree.root}: no owner recorded"


def _claim_from_command(worktree: LinkedWorktree, identity: SessionIdentity) -> int:
    access = judge_access(worktree, identity)

    if access.kind == AccessKind.OTHERS and access.owner is not None:
        raise _OwnerCommandError(
            f"{worktree.root} belongs to {access.owner.describe()}, which is still open or whose state is unknown; "
            f"take it with `folder_owner.py {TAKE_COMMAND} {FROM_OPTION} {access.owner.owner.name}` (the user is asked first), or ask that session to hand it over"
        )
    elif access.kind == AccessKind.OWN:
        print(f"{worktree.root} is already this session's")
        return 0
    else:
        return _report_result(worktree, take_folder(access, identity), identity)


def _take_from_command(worktree: LinkedWorktree, identity: SessionIdentity, sender: SessionIdentity) -> int:
    owner = read_owner(worktree)

    if owner is None:
        raise _OwnerCommandError(f"{worktree.root} has no owner; claim it with `folder_owner.py {CLAIM_COMMAND}`")
    elif owner.owner.is_same(sender):
        title = read_identity_title(identity)
        result = transfer_folder(worktree, owner, identity, title, ClaimMethod.TAKEN_OVER)

        return _report_result(worktree, result, identity)
    else:
        raise _OwnerCommandError(f"{worktree.root} belongs to {owner.describe()}, not {sender.name}")


def _hand_over_from_command(worktree: LinkedWorktree, identity: SessionIdentity, receiver: SessionIdentity) -> int:
    owner = read_owner(worktree)

    if owner is not None and owner.owner.is_same(identity):
        title = read_identity_title(receiver)
        result = transfer_folder(worktree, owner, receiver, title, ClaimMethod.HANDED_OVER)

        return _report_result(worktree, result, receiver)
    else:
        shown = owner.describe() if owner is not None else "nobody"

        raise _OwnerCommandError(f"only the owner hands {worktree.root} over, and it belongs to {shown}")


def _report_result(worktree: LinkedWorktree, owner: FolderOwner, wanted: SessionIdentity) -> int:
    if owner.owner.is_same(wanted):
        print(f"{worktree.root} now belongs to {owner.describe()}")
        return 0
    else:
        print(f"FAIL: {worktree.root} went to {owner.describe()} meanwhile", file=sys.stderr)
        return _EXIT_FAILED


def main(arguments: Sequence[str]) -> int:
    """Run one command; argparse itself exits with status 2 on a command line it does not take."""
    try:
        return _run_command(_parse_command_line(arguments))
    except (_OwnerCommandError, OwnerFileError, OwnerBusyError, GitReadError, SessionIdError, OSError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return _EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
