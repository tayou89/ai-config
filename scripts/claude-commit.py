#!/usr/bin/env python3
"""claude-commit.py — wrapper enforcing git-commit skill checklist.

Usage:
    claude-commit.py [--amend] [--no-stage | --own-lines] [--expect-head <sha>] [--reviewed]
                     [--accept-gaps] [--include-unrecorded <file>]... "<message>" [<file1> ...]

Validates message format (subject prefix/length, body line length/count,
bullet count, no internal terms), runs amend check, stages exact files,
verifies no extras, refuses staged .env and credential files and added
lines that hold a live-looking token (see secret_files.py), refuses a
large code change without --reviewed, prints verification table, then
commits with
CLAUDE_SKILL_GIT_COMMIT=1 marker. Subprocess git commit does NOT trigger
Claude's PreToolUse hook (hooks fire at tool boundary only), so the
checklist becomes the single enforced path.

Use --no-stage when the index is already prepared by a prior git
operation (e.g. merge --no-commit, cherry-pick) and re-staging via
`git add` would fail (deleted/renamed paths) or override the prepared
state. With --no-stage, file args are not required; when given, the
staged paths are still checked against them.

An index records file contents, not the commit it was read from, so an
index built before another session's commit carries that commit's files
in their old state, and committing it reverts them. --expect-head names
the commit the index was built from; the wrapper refuses when HEAD is
another commit, like `git update-ref <ref> <new> <old>` and
`git push --force-with-lease=<ref>:<expect>`. A private index
(GIT_INDEX_FILE) requires it and the file list. After committing from
it, the wrapper points the shared index's entries for those files at the
new commit, as --private-index does. After committing, the wrapper checks that git commit replaced the expected HEAD and undoes the
commit with the same compare-and-swap when HEAD moved while it started.
Another session can commit the moment git commit returns, so reading HEAD
again could name that session's commit and undo it. So the wrapper marks
its git commit with GIT_REFLOG_ACTION, as git's own rebase and pull do,
reads the commit from the reflog entry that carries the mark and the
subject, and moves HEAD back only while HEAD is still that commit.

A pre-commit check can run for minutes, and git commit refuses to move
HEAD when another commit landed meanwhile, so the slower of two sessions
used to throw its check away. The wrapper therefore holds this
checkout's lock (integration_lock.py; in the original checkout it is the
lock the integration tools hold) from the HEAD check until its commit
has landed, as a commit queue does: a later commit waits instead of
checking a base about to be replaced. When the commits that landed
meanwhile sit on top of the expected HEAD on the same branch and leave
the listed files as they were, the wrapper rebuilds the private index on the new HEAD (a
hand-built one by git's own three-way index merge) and commits there,
so the check runs once, on the tree that is committed, as a merge queue
checks the combined result. Otherwise it refuses as before.

Commits need no user approval (user decision, 2026-11-09), so a large
change gets a checklist review instead: when the staged change touches
LARGE_COMMIT_LINES or more lines outside documents and lock files, the
wrapper requires --reviewed, which the session passes only after that
review has run.

Git cannot tell which session wrote a line, so a whole-file add or a
hand-built partial file can carry another session's uncommitted lines.
In a Claude session the wrapper refuses staged lines its write record
(session_writes.py) does not show as the session's own, also when that
record is missing or began late (user decision, 2026-11-24), and
--own-lines, which needs a record that covers the whole session, stages
each file as the base plus only those lines. It reads every listed file
before refusing,
so one refusal names them all and one rerun, with one dialog, settles
the commit.
--include-unrecorded <file> commits that file whole after the user has
seen its lines; the shell guard asks before such a call and keeps the
content its dialog showed. The wrapper commits exactly that content, so
a call still running over the file cannot slip a later change in, and
refuses a file that changed after the dialog, which the user has not seen.

A linked worktree has one owner session (folder_owner.py), which the
folder guard alone lets write there, so the wrapper reads that record
instead of the write record: the owner commits the listed files whole,
whoever wrote their lines (Codex, a formatter, a person at a terminal
there), and every other session is refused, as is a worktree with no
owner yet (user decision, 2026-11-18). --own-lines and
--include-unrecorded only print a note there. When the guard recorded
calls there it could not match to the owner record (a takeover it asked
about whose step after the call did not finish, or a write after another
session took the folder), the wrapper commits only with --accept-gaps,
before which the guard asks the user once, and then sets those gaps
aside; a gap record that cannot be read commits nothing. The original
checkout keeps the own-lines check.

Sessions that share a checkout commit as the same person, so --amend can
rewrite a commit another session landed a moment earlier: --expect-head
does not stop it, since one command can read that commit as its base. So
the wrapper adds each commit it makes to its session's list
(session_commits.py) and refuses --amend unless HEAD is on that list and
on no remote-tracking branch, as Perforce lets only a changelist's owner
change it and Mercurial refuses to amend a public changeset.

A repository must say how its work reaches its base branch before anything
is committed there, or sessions fall back to committing straight to it
unseen (user decision, 2026-11-17). So the wrapper commits nothing in a
checkout without a readable .agent-workflow.json (workflow_policy.py) and
tells the session to ask the user which mode the repository uses.

Exit codes:
    0  success (commit created)
    1  git error
    2  message validation failure
    3  staging mismatch
    4  usage error
    5  credential file or live-looking token staged
    6  HEAD moved since the index was built, and the commits since change
       a listed file or the index cannot be rebuilt on them (nothing
       committed)
    7  large code change, or a merge Git cannot redo, without --reviewed
       (nothing committed)
    8  staged lines this session's write record does not show as its own,
       own lines that cannot be separated from them, an
       --include-unrecorded file that changed after the shell guard's
       dialog showed it, that no dialog showed, whose dialog record or
       approval cannot be read or kept, or that Git cannot place in a
       repository, or a write record that cannot be read (nothing
       committed)
    9  --amend of a commit this session did not make, or one already
       pushed (nothing committed)
   10  another commit or integration held this checkout's lock longer
       than the wrapper waits (nothing committed)
   11  the repository records no Git workflow, or its .agent-workflow.json
       cannot be read (nothing committed)
   12  a task worktree this session does not own, or one with no owner
       recorded or an unreadable record (nothing committed)
   13  the folder guard recorded calls in this task worktree it could not
       match to the owner record, and --accept-gaps was not given, or its
       gap record cannot be read (nothing committed)
"""

from __future__ import annotations

import contextlib
import functools
import os
import re
import secrets
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from commit_arguments import (
    ACCEPT_GAPS_OPTION,
    EXPECT_HEAD_OPTION,
    INCLUDE_UNRECORDED_OPTION,
    OWN_LINES_OPTION,
    PRIVATE_INDEX_OPTION,
    CommitArguments,
    CommitArgumentsError,
    parse_commit_arguments,
)
from folder_owner import (
    UNKNOWN_NAME,
    FolderOwner,
    GuardGap,
    LinkedWorktree,
    OwnerBusyError,
    OwnerFileError,
    SessionIdentity,
    find_linked_worktree,
    list_asked_gaps,
    list_unoffered_gaps,
    read_current_identity,
    read_gaps,
    read_owner,
    settle_gaps,
)
from harmless_calls import settle_old_gaps
from integration_commands import announce_wait, is_ancestor
from integration_lock import DEFAULT_WAIT_SECONDS, LockTimeoutError, hold_integration_lock
from own_lines import (
    ContestedLine,
    ForeignLine,
    OwnCommitContent,
    OwnLinesCostError,
    build_own_content,
    limit_judgment_time,
    list_foreign_lines,
    make_base_content,
    take_count,
)
from secret_files import STAGED_DIFF_ARGUMENTS, find_added_secret_tokens, get_credential_reason
from session_commits import add_session_commit, is_session_commit
from session_writes import (
    ContestCause,
    IncludeChangedError,
    IncludeRecordError,
    IncludeUnshownError,
    RecordMoment,
    SessionWritesError,
    SnapshotScope,
    add_commit_record,
    approve_include,
    decode_content,
    describe_contest_cause,
    find_contest_cause,
    find_repository_paths,
    finish_call_record,
    has_commit_hooks,
    has_record,
    is_line_tracked,
    is_record_complete,
    is_whole_file_own,
    load_file_history,
    read_index_blobs,
    read_session_id,
    start_call_record,
    store_text,
    take_record_moment,
)
from workflow_policy import (
    GIT_LOCATION_VARIABLES,
    POLICY_FILE,
    GitReadError,
    PolicyError,
    WorkflowMode,
    WorkflowPolicy,
    read_checkout_policy,
    read_original_checkout,
)

PRIVATE_INDEX_VARIABLE = "GIT_INDEX_FILE"
REDIRECTING_GIT_VARIABLES = (*GIT_LOCATION_VARIABLES, "GIT_COMMON_DIR", "GIT_CONFIG")
HOOKS_PATH_KEY = "core.hooksPath"
OUTSIDE_HOOKS_SCOPES = frozenset({"command", "global", "system"})
CONFIG_UNSET_EXIT = 1
SCOPED_ENTRY_FIELD_COUNT = 3
REDIRECTED_GIT_MESSAGE = "FAIL: {names} would point Git at another working tree, Git folder, or settings file, so another folder's commit check, or none, would run; nothing was committed.\nResolve: unset them and commit from the worktree itself."
HIDDEN_HOOKS_MESSAGE = "FAIL: Git takes {key} from outside the repository's own settings ({scope}, {origin}), which would hide the commit check, so nothing was committed.\nResolve: unset the variables that give it for this run; a setting in the user's or the computer's Git settings is theirs, so ask the user before changing it (a repository that needs its own hooks folder sets it with git config --local)."
UNREAD_HOOKS_MESSAGE = "FAIL: Git could not read its {key} settings, so whether the commit check would run is not known and nothing was committed.\n{error}"
PRIVATE_INDEX_PREFIX = "claude-commit-index-"
HEAD_REVISION = "HEAD"
UNDO_REFLOG_MESSAGE = "claude-commit: undo a commit built on a moved HEAD"
REFLOG_ACTION_VARIABLE = "GIT_REFLOG_ACTION"
COMMIT_REFLOG_ACTION = "commit"
AMEND_REFLOG_ACTION = "commit (amend)"
REFLOG_MARK_BYTES = 8
COMMIT_HOOK_TOOL = "commit hook"
COMMIT_HOOK_CALL_PREFIX = "commit-hooks-"
COMMIT_HOOK_RECORD_NOTE = "Note: the commit hooks' writes could not be recorded ({error})."
COMMIT_MOMENT_NOTE = "Note: {commit} could not be kept in this session's write record ({error}), so a later --own-lines commit does not use it as a point among this session's writes, and asks about the lines only it could place."
STAGED_DIFF_FAILURE = "FAIL: git diff --cached failed"
GIT_READ_MESSAGE = "FAIL: Git could not answer what this commit needs ({error}), so nothing was committed."
UNKEPT_APPROVAL_MESSAGE = "FAIL: the approval of the lines the shell guard's dialog showed could not be kept ({error}), so nothing was committed: without it this commit could take lines the dialog did not show.\nResolve: run the same command again; the dialog asks once more."
UNSHOWN_INCLUDE_MESSAGE = "FAIL: no dialog of the shell guard showed the lines of {files}, so nothing was committed.\nResolve: run the commit wrapper with --include-unrecorded as a command of its own, where the shell guard sees it and shows the lines."
STAGED_CONTENT_FAILURE = "FAIL: git could not read the staged content of {path}, so nothing was committed"
INCLUDE_SCOPE_FAILURE = "FAIL: git could not place {files} in a repository, so the shell guard's dialog for them cannot be found and nothing was committed"
INDEX_LIST_FAILURE = "FAIL: git could not tell whether the index holds {path}, so nothing was committed"
HEAD_TREE_FAILURE = "FAIL: git could not tell whether HEAD holds {path}, so nothing was committed"
BRANCH_FAILURE = "FAIL: git could not read which branch HEAD is on, so nothing was committed"
MERGE_STATE_FAILURE = "FAIL: git could not show whether a merge is in progress ({error}), so nothing was committed"
MERGE_REDO_FAILURE = "FAIL: git could not redo this merge to count the lines it changes beyond what the merged branch brings, so the review size is not known and nothing was committed.\nResolve: run a checklist review of the staged diff against the code and commit rules (git-commit skill), fix what it finds, then pass --reviewed."
OWN_LINES_RECORD_FAILURE = "FAIL: {own_lines} needs a write record that covers this whole session, and this session's record is missing or began late, as when the record hook failed or the session started before it was installed.\nResolve: commit the files with {include} <file>, whose dialog shows their lines to the user; for a file that also holds another session's uncommitted edits, build its content from `git show <base>:<path>` plus only your change, stage it with `git hash-object -w` and `git update-index --cacheinfo`, and run with --no-stage."
UNREADABLE_DIALOG_MESSAGE = "FAIL: the shell guard's dialog record cannot be read where the newest dialog for these files should be ({error}), so the lines the user approved are not known and nothing was committed.\nResolve: run the same command again; the dialog asks once more."
RECORD_READ_MESSAGE = "FAIL: the session's write record could not be read ({error}), so nothing was committed."
UNREADABLE_GAPS_MESSAGE = "FAIL: the folder guard's gap record cannot be read ({error}), so the calls it recorded cannot be shown and nothing was committed."
NOT_SYMBOLIC_EXIT_CODE = 1
UNMATCHED_PATH_EXIT_CODE = 1
TOP_LITERAL_PATHSPEC = ":(top,literal)"
SUBMODULE_MODE = "160000"
BLOB_TYPE = "blob"
ENTRY_NAME_SEPARATOR = "\t"
REVISION_FAILURE = "FAIL: git could not read {revision}, so nothing was committed"
BASE_CONTENT_FAILURE = "FAIL: git could not read {path} as it is in {base}, so nothing was committed"
INDEX_UPDATE_FAILURE = "FAIL: git update-index failed for {path}, so nothing was committed"
INDEX_MODE_FAILURE = "FAIL: git could not read the index entry of {path}, so nothing was committed"
UNKNOWN_REVISION_EXIT_CODE = 1
REFLOG_ENTRY_FORMAT = "--format=%H %gs"
REFLOG_ENTRY_RE = re.compile(r"([0-9a-f]{40,64}) (.*)")
REFLOG_SPACE_RE = re.compile(r"[\t\n\r ]+")
SHORT_SHA_LENGTH = 7
OBJECT_NAME_RE = re.compile(r"[0-9a-f]{7,64}")
VALID_PREFIXES = ("Feat", "Fix", "Refactor", "Chore", "Merge")
INTERNAL_TERM_RE = re.compile(r"\b(step|phase|pattern)\s+[0-9]+\b", re.IGNORECASE)
DOCUMENT_SECTION_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Z][A-Z_]{2,}(?:\.md)?\s+[0-9]{1,2}(?:-[0-9]{1,3})+(?![0-9])")
MAX_SUBJECT_LENGTH = 72
MAX_BODY_LINE_LENGTH = 72
MAX_BODY_NONBLANK_LINES = 8
MIN_BULLETS = 3
MAX_BULLETS = 5
LARGE_COMMIT_LINES = 200
UNCOUNTED_SUFFIXES = (".md", ".txt", ".lock")
UNCOUNTED_NAMES = frozenset({"package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "go.sum"})
BINARY_NUMSTAT = "-"
PATH_LIST_SEPARATOR = "\0"
NUMSTAT_SEPARATOR = PATH_LIST_SEPARATOR
READABLE_PATHS_OPTIONS = ("-c", "core.quotepath=false")
NUMSTAT_COLUMN_SEPARATOR = "\t"

EXIT_GIT_ERROR = 1
EXIT_VALIDATION = 2
EXIT_STAGING_MISMATCH = 3
EXIT_USAGE = 4
EXIT_CREDENTIAL_FILE = 5
EXIT_HEAD_MOVED = 6
EXIT_REVIEW_MISSING = 7
EXIT_FOREIGN_LINES = 8
EXIT_AMEND_TARGET = 9
EXIT_LOCK_TIMEOUT = 10
EXIT_NO_WORKFLOW = 11
EXIT_NOT_OWNER = 12
EXIT_GUARD_GAPS = 13
FOLDER_OWNER_COMMAND = "python3 ~/.claude/scripts/folder_owner.py"
NOT_OWNER_MESSAGE = "FAIL: {root} is the task worktree of {owner}, not of this session ({me}), so nothing was committed. Ask that session to commit its work there. If it handed this task to you or has ended, take the folder over with `{command} take --from {owner_id}` in it (the user is asked while that session is open or its state is unknown), then commit again."
NO_OWNER_MESSAGE = "FAIL: {root} is a task worktree with no owner recorded, as worktrees made before owners were recorded are, so nothing was committed. Claim it with `{command} claim` in it, which asks the user once when it holds uncommitted changes, then commit again."
SETTLE_GAPS_NOTE = "Note: the commit is made, but the gaps it took in could not be set aside ({error}); the next commit asks about them again."
UNREADABLE_OWNER_MESSAGE = "FAIL: {error}, so who owns this task worktree is not known and nothing was committed. Tell the user."
GUARD_GAPS_MESSAGE = "FAIL: the folder guard recorded {count} calls in {root} it could not match to the folder's owner record (one may not have run), and the user has not seen them, so another session may have written there and nothing was committed:\n{gaps}\nResolve: rerun with {option} as a command of its own, without asking in chat first: the folder guard shows the user these calls and asks once. If the user declines, do not commit."
TASK_WORKTREE_NOTE = "this session's task worktree: its owner commits every change there"
NO_WORKFLOW_MESSAGE = "{root} records no Git workflow in {file}, so nothing was committed. Ask the user which workflow this repository uses and record it there as the git-commit skill's 'Repository Workflow' describes: {modes}."
UNREADABLE_WORKFLOW_MESSAGE = "{error}; nothing was committed. Fix {path}, then commit again."
NOT_REPOSITORY_MESSAGE = "FAIL: this folder is not inside a Git repository, so nothing was committed"
MOVED_BASE_NOTE = "HEAD moved from {old} to {new}; the commits since leave your files as they were, so the index is rebuilt on {new} and checked there"
REMOTE_BRANCH_FORMAT = "--format=%(if)%(symref)%(then)%(else)%(refname:short)%(end)"
NO_SESSION_REASON = "cannot be shown to be this session's: only a Claude session lists the commits it makes"
OTHER_COMMIT_REASON = "this session did not make through this wrapper (another session's or a person's commit, or one made before the wrapper listed commits)"
MERGE_HEAD = "MERGE_HEAD"
SEQUENCER_STATE_FILES = (MERGE_HEAD, "CHERRY_PICK_HEAD", "REVERT_HEAD")
MERGE_TREE_CONFLICTED = 1
GIT_STATE_ENCODING = "utf-8"
REGULAR_FILE_MODE = "100644"
EXECUTABLE_FILE_MODE = "100755"
MAX_SHOWN_FOREIGN_LINES = 12
# Telling one file's lines apart and listing them in the wrapper, which no hook limit binds: only a pathological diff
# (22 seconds near 1 MiB for one reading, follow-up of 2026-12-23) reaches it, while the slowest of 17,356 judgments
# of this Mac's records took 8.6 seconds with six replays running at once (2026-12-30); past it the file is asked about.
JUDGMENT_SECONDS = 60.0


@dataclass(frozen=True)
class ReflogEntry:
    commit: str
    message: str


@dataclass(frozen=True)
class ApprovedContent:
    """An --include-unrecorded file's content as the shell guard's dialog showed it, and its path in the repository,
    which `git update-index --cacheinfo` takes from the repository's top folder whatever the current folder is."""

    repository_path: str
    blob: str | None


@dataclass(frozen=True)
class IncludeApproval:
    """What the user approved in the shell guard's dialog: the contents staged as it showed them, by the path given on
    the command line, and the paths from the repository's top the approval covers, the same paths the own-lines check
    reads, so it leaves out exactly the files whose approval was kept."""

    contents: dict[str, ApprovedContent]
    paths: tuple[str, ...]


NO_APPROVAL = IncludeApproval({}, ())


@dataclass(frozen=True)
class OwnLinesReading:
    """One file's own content, or why the write record cannot separate it."""

    path: str
    content: OwnCommitContent | None
    problem: str | None


@dataclass(frozen=True)
class MovedBase:
    """The HEAD the index was built from, and the newer HEAD the wrapper commits on instead."""

    old: str
    new: str


@dataclass(frozen=True)
class MadeCommit:
    """The commit git commit made, and the HEAD the reflog entry just before it names, which an amend replaced."""

    commit: str
    previous_head: str | None


def fail(message: str, code: int) -> NoReturn:
    print(message, file=sys.stderr)
    sys.exit(code)


def run_git(
    args: Sequence[str],
    capture_output: bool = False,
    environment: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], check=False, text=True, capture_output=capture_output, env=environment)


def contains_internal_term(text: str) -> bool:
    return bool(INTERNAL_TERM_RE.search(text) or DOCUMENT_SECTION_RE.search(text))


def validate_message(message: str) -> tuple[int, int, int, int]:
    lines = message.split("\n")
    if not lines or not lines[0]:
        fail("FAIL: empty subject", EXIT_VALIDATION)
    subject = lines[0]
    subject_length = len(subject)
    if subject_length > MAX_SUBJECT_LENGTH:
        fail(
            f"FAIL: subject {subject_length} chars > {MAX_SUBJECT_LENGTH}\n  subject: {subject}",
            EXIT_VALIDATION,
        )
    if not any(subject.startswith(f"{prefix}: ") for prefix in VALID_PREFIXES):
        prefixes = "|".join(f"{prefix}:" for prefix in VALID_PREFIXES)
        fail(
            f"FAIL: subject must start with {prefixes}\n  got: {subject}",
            EXIT_VALIDATION,
        )
    if len(lines) >= 2 and lines[1]:
        fail("FAIL: line 2 must be blank", EXIT_VALIDATION)
    body_lines = lines[2:] if len(lines) > 2 else []
    body_max_length = max((len(line) for line in body_lines), default=0)
    if body_max_length > MAX_BODY_LINE_LENGTH:
        offenders = [
            f"{i + 3}: {len(line)} chars: {line}"
            for i, line in enumerate(body_lines)
            if len(line) > MAX_BODY_LINE_LENGTH
        ]
        fail(
            f"FAIL: body line max {body_max_length} chars > {MAX_BODY_LINE_LENGTH}\n"
            + "\n".join(offenders),
            EXIT_VALIDATION,
        )
    body_nonblank_count = sum(1 for line in body_lines if line.strip())
    if body_nonblank_count < 1:
        fail("FAIL: empty body", EXIT_VALIDATION)
    if body_nonblank_count > MAX_BODY_NONBLANK_LINES:
        fail(
            f"FAIL: body has {body_nonblank_count} non-blank lines, max {MAX_BODY_NONBLANK_LINES}",
            EXIT_VALIDATION,
        )
    bullet_count = sum(1 for line in body_lines if line.startswith("- "))
    if bullet_count < MIN_BULLETS:
        fail(
            f"FAIL: only {bullet_count} bullets, need {MIN_BULLETS}-{MAX_BULLETS}",
            EXIT_VALIDATION,
        )
    if bullet_count > MAX_BULLETS:
        fail(f"FAIL: {bullet_count} bullets, max {MAX_BULLETS}", EXIT_VALIDATION)
    if contains_internal_term(message):
        offenders = [
            f"{i + 1}: {line}"
            for i, line in enumerate(lines)
            if contains_internal_term(line)
        ]
        fail(
            "FAIL: internal terms (Step N / Phase N / Pattern N, or a document section number such as HANDOFF 0-16) detected\n"
            + "\n".join(offenders),
            EXIT_VALIDATION,
        )
    return subject_length, body_max_length, body_nonblank_count, bullet_count


def print_header() -> None:
    print("====================")
    print(" claude-commit.py")
    print("====================")


def stage_files(files: Sequence[str], approved: dict[str, ApprovedContent]) -> None:
    root = read_repository_root()

    print("=== Staging files ===")
    for path in files:
        stage_listed_file(root, path, approved, {})


def stage_file(path: str) -> None:
    """Stage a listed file as it is now. A path HEAD holds that is gone from both the working tree and the index,
    such as the old name of a `git mv` or a folder `git rm -r` removed, already has its removal staged, which
    `git add` refuses to name."""
    if is_removal_staged(path):
        print(f"  - {path} (removal already staged)")
    else:
        stage_added_file(path)


def stage_added_file(path: str) -> None:
    result = run_git(["add", "-A", "--", path])

    if result.returncode != 0:
        fail(f"FAIL: git add failed for {path}", EXIT_GIT_ERROR)
    else:
        print(f"  + {path}")


def is_removal_staged(path: str) -> bool:
    return not os.path.lexists(path) and not is_in_index(path) and is_in_head(path)


def is_in_index(path: str) -> bool:
    """Whether the index holds a path given from the current folder, as the command line names it; an index Git
    cannot read stops the commit, since a listed file would read as removed and be left out."""
    result = run_git(["ls-files", "--error-unmatch", "--", path], capture_output=True)

    if result.returncode == 0:
        return True
    elif result.returncode == UNMATCHED_PATH_EXIT_CODE:
        return False
    else:
        fail(INDEX_LIST_FAILURE.format(path=path), EXIT_GIT_ERROR)


def read_staged_mode(path: str) -> str | None:
    """The mode of a path's index entry by its path from the repository's top, as Git's own listings name it, whichever
    folder the wrapper runs in; None when the index holds nothing there. An index Git cannot list stops the commit."""
    listing = ["ls-files", "--stage", "--full-name", "-z", "--", f"{TOP_LITERAL_PATHSPEC}{path}"]
    result = run_git(listing, capture_output=True)
    details = find_entry_details(result.stdout, path)

    if result.returncode == 0 and details is not None:
        return details[0]
    elif result.returncode == 0:
        return None
    else:
        fail(INDEX_LIST_FAILURE.format(path=path), EXIT_GIT_ERROR)


def is_in_head(path: str) -> bool:
    """Whether HEAD has an entry at the path, a folder included; false before the first commit, and a HEAD Git cannot
    read stops the commit."""
    head = read_revision(HEAD_REVISION)
    result = run_git(["ls-tree", HEAD_REVISION, "--", path], capture_output=True) if head is not None else None

    if result is None:
        return False
    elif result.returncode == 0:
        return bool(result.stdout.strip())
    else:
        fail(HEAD_TREE_FAILURE.format(path=path), EXIT_GIT_ERROR)


def read_staged_paths(*options: str) -> list[str]:
    """The paths the index changes from HEAD, by their path from the repository's top; a listing Git cannot give stops
    the commit, since every check of what is staged reads it."""
    staged_proc = run_git(["diff", "--cached", "--name-only", "-z", *options], capture_output=True)

    if staged_proc.returncode == 0:
        return split_path_list(staged_proc.stdout)
    else:
        fail(STAGED_DIFF_FAILURE, EXIT_GIT_ERROR)


def find_entry_details(listing: str, path: str) -> list[str] | None:
    """The fields before the name of the entry named exactly by a path in a `-z` listing of `ls-files --stage` or
    `ls-tree`, so a folder's name never picks a file inside it."""
    entries = [entry.split(ENTRY_NAME_SEPARATOR, 1) for entry in split_path_list(listing)]
    found = [details.split() for details, *name in entries if name == [path]]

    return found[0] if found else None


def split_path_list(output: str) -> list[str]:
    """Paths from a `-z` listing, which names each path as it is instead of quoting non-ASCII bytes in octal."""
    return [path for path in output.split(PATH_LIST_SEPARATOR) if path]


def verify_staging(expected_files: Sequence[str]) -> None:
    expected = set(expected_files)
    actual = set(read_staged_paths())
    extra = actual - expected

    if extra:
        sys.stderr.write("FAIL: files staged but not in argv:\n")
        for path in sorted(extra):
            sys.stderr.write(f"{path}\n")
        sys.stderr.write("\nResolve: git restore --staged <unwanted-files>\n")
        sys.exit(EXIT_STAGING_MISMATCH)


def read_revision(revision: str) -> str | None:
    """The object a revision names, None when Git knows no such name; any other failure stops the commit, since a base
    or HEAD read as missing would change what the checks compare."""
    revision_proc = run_git(["rev-parse", "--verify", "--quiet", revision], capture_output=True)

    if revision_proc.returncode == 0:
        return revision_proc.stdout.strip()
    elif revision_proc.returncode == UNKNOWN_REVISION_EXIT_CODE:
        return None
    else:
        fail(REVISION_FAILURE.format(revision=revision), EXIT_GIT_ERROR)


def resolve_expected_head(expected_head_argument: str | None) -> str | None:
    if expected_head_argument is None:
        return read_revision(HEAD_REVISION)
    else:
        check_object_name(expected_head_argument)
        expected_head = read_revision(f"{expected_head_argument}^{{commit}}")

        if expected_head is not None:
            return expected_head
        else:
            fail(f"FAIL: {EXPECT_HEAD_OPTION} {expected_head_argument} is not a commit in this repository", EXIT_USAGE)


def shorten(commit: str | None) -> str:
    if commit is not None:
        return commit[:SHORT_SHA_LENGTH]
    else:
        return "(no commit)"


def make_commit_range(expected_head: str | None, moved_head: str) -> str:
    if expected_head is not None:
        return f"{expected_head}..{moved_head}"
    else:
        return moved_head


def list_changed_files(commit_range: str, files: Sequence[str]) -> list[str]:
    if files:
        log_arguments = ["log", "-z", "--format=", "--name-only", commit_range, "--", *files]
        changed_proc = run_git(log_arguments, capture_output=True)

        return sorted(set(split_path_list(changed_proc.stdout)))
    else:
        return []


def make_moved_head_message(
    summary_lines: list[str], expected_head: str | None, moved_head: str, files: Sequence[str]
) -> str:
    commit_range = make_commit_range(expected_head, moved_head)
    commits = run_git(["log", "--oneline", commit_range], capture_output=True).stdout.splitlines()
    overlapping_files = list_changed_files(commit_range, files)
    message_lines = [
        *summary_lines,
        "Commits that landed after the index was built (committing it would revert them):",
        *(f"  {commit}" for commit in commits),
        f"Files they changed that you also commit: {', '.join(overlapping_files) or 'none'}",
        f"Resolve: rebuild the index from {moved_head} (`git read-tree {moved_head}` for a private index), recreate partial-file blobs from `git show {moved_head}:<path>`, and rerun with {EXPECT_HEAD_OPTION} {moved_head}",
    ]

    return "\n".join(message_lines)


def make_undo_message(
    expected_head: str | None,
    replaced_head: str | None,
    new_head: str,
    files: Sequence[str],
    undone: bool,
) -> str:
    moved_summary = (
        f"FAIL: HEAD moved from {shorten(expected_head)} to {shorten(replaced_head)} while git commit started"
    )

    if replaced_head is None:
        return f"FAIL: could not read which commit {shorten(new_head)} replaced (it has no parent, or for --amend no HEAD reflog entry before it), so it is not known to be built on {shorten(expected_head)}. Check `git log` before pushing."
    elif undone:
        undone_lines = [
            f"{moved_summary}.",
            f"Its commit {shorten(new_head)} was undone; HEAD is back at {shorten(replaced_head)}.",
        ]

        return make_moved_head_message(undone_lines, expected_head, replaced_head, files)
    else:
        kept_lines = [
            f"{moved_summary}, and another commit already sits on {shorten(new_head)}, so it was not undone.",
            "Do not push; tell the user.",
        ]

        return make_moved_head_message(kept_lines, expected_head, replaced_head, files)


def undo_commit(new_head: str, replaced_head: str) -> bool:
    undo_args = ["update-ref", "-m", UNDO_REFLOG_MESSAGE, HEAD_REVISION, replaced_head, new_head]

    return run_git(undo_args, capture_output=True).returncode == 0


def check_object_name(expected_head_argument: str) -> None:
    if not OBJECT_NAME_RE.fullmatch(expected_head_argument):
        fail(
            f"FAIL: {EXPECT_HEAD_OPTION} takes the sha `git rev-parse HEAD` printed when the index was built, not {expected_head_argument}",
            EXIT_USAGE,
        )


def check_git_location_variables() -> None:
    names = [name for name in REDIRECTING_GIT_VARIABLES if name in os.environ]

    if names:
        fail(REDIRECTED_GIT_MESSAGE.format(names=", ".join(names)), EXIT_USAGE)


def check_hooks_path_scopes() -> None:
    """Judge the value Git uses, the last one it reads, by scope rather than by which variable swapped a settings file
    in, since tests isolate Git with such files and HOME or XDG_CONFIG_HOME swap them too; a core.hooksPath in the
    repository's own settings is the install's to judge, and settings Git cannot read count as hiding the check
    (Carbon reviews, 2026-12-27)."""
    lookup = ["config", "-z", "--show-scope", "--show-origin", "--get-all", HOOKS_PATH_KEY]
    result = run_git(lookup, capture_output=True)
    fields = result.stdout.split(PATH_LIST_SEPARATOR)[:-1]
    is_unset = result.returncode == CONFIG_UNSET_EXIT and not result.stdout
    is_whole = result.stdout.endswith(PATH_LIST_SEPARATOR) and len(fields) % SCOPED_ENTRY_FIELD_COUNT == 0
    is_readable = is_unset or (result.returncode == 0 and is_whole)
    winning = fields[-SCOPED_ENTRY_FIELD_COUNT:]

    if not is_readable:
        fail(UNREAD_HOOKS_MESSAGE.format(key=HOOKS_PATH_KEY, error=result.stderr.strip()), EXIT_GIT_ERROR)
    elif winning and winning[0] in OUTSIDE_HOOKS_SCOPES:
        fail(HIDDEN_HOOKS_MESSAGE.format(key=HOOKS_PATH_KEY, scope=winning[0], origin=winning[1]), EXIT_USAGE)


def check_git_environment() -> None:
    """Git runs the commit hook from the top of the working tree it is given and looks for it in the Git folder it is
    given, GIT_CONFIG blinds git config alone to the settings git commit reads, and a core.hooksPath from outside the
    repository hides the hook, so each would run another folder's commit check or none (Carbon reviews of #227,
    2026-12-27)."""
    check_git_location_variables()
    check_hooks_path_scopes()


def check_private_index_arguments(expected_head_argument: str | None, files: Sequence[str]) -> None:
    usage_lines = [
        f"FAIL: a private index ({PRIVATE_INDEX_VARIABLE}) needs {EXPECT_HEAD_OPTION} <sha> and the file list.",
        "Record the base with `git rev-parse HEAD`, build the index with `git read-tree <base>`,",
        f"and pass {EXPECT_HEAD_OPTION} <base> with your files, so a commit landing meanwhile is not reverted.",
    ]

    if PRIVATE_INDEX_VARIABLE in os.environ and (expected_head_argument is None or not files):
        fail("\n".join(usage_lines), EXIT_USAGE)


def read_approved_files(arguments: CommitArguments) -> IncludeApproval:
    """In a task worktree the owner commits whole files, so --include-unrecorded has nothing to approve there."""
    if arguments.included_paths and find_task_worktree() is not None:
        print(f"=== {TASK_WORKTREE_NOTE}: {INCLUDE_UNRECORDED_OPTION} is not needed ===")
        return NO_APPROVAL
    else:
        return approve_included_files(arguments)


def approve_included_files(arguments: CommitArguments) -> IncludeApproval:
    """The contents of the --include-unrecorded files the user approved, by the path given on the command line.

    The shell guard asks before every such call, so this run is the user's
    approval of what its dialog showed, and the wrapper commits those
    contents rather than the files as they are when staged. With --no-stage
    the prepared index is committed as it is, so the dialog showed the
    index's contents and the approval covers them; nothing is staged from
    it. A call no dialog showed, such as one run where the shell guard
    could not see it, commits nothing, and so does one whose files Git
    cannot place in a repository, since their dialog cannot be found then.
    It is empty outside a session, and the files are then staged as they
    are; when the approval cannot be kept, nothing is committed, since the
    files may hold lines the dialog did not show. Only regular files and
    removed ones are staged from a content: a folder, a link, or a
    submodule is staged by `git add` as before.
    """
    session_id = read_session_id()
    included = list(arguments.included_paths)
    scope = find_repository_paths(os.getcwd(), included) if session_id and included else None

    if session_id and included and scope is None:
        fail(INCLUDE_SCOPE_FAILURE.format(files=", ".join(included)), EXIT_FOREIGN_LINES)
    elif session_id and scope is not None and arguments.no_stage:
        approve_dialog_contents(session_id, *scope, from_index=True)
        return IncludeApproval({}, tuple(scope[1]))
    elif session_id and scope is not None:
        root, repository_paths = scope
        blobs = approve_dialog_contents(session_id, root, repository_paths, from_index=False)
        pairs = zip(included, repository_paths)
        contents = {
            argument: ApprovedContent(path, blobs[path])
            for argument, path in pairs
            if path in blobs and is_content_stageable(root, path)
        }

        return IncludeApproval(contents, tuple(repository_paths))
    else:
        return NO_APPROVAL


def is_content_stageable(root: str, path: str) -> bool:
    """Whether a file is staged right from its content: a regular file, or one that is gone."""
    file = os.path.join(root, path)

    return not os.path.lexists(file) or (os.path.isfile(file) and not os.path.islink(file))


def approve_dialog_contents(
    session_id: str,
    root: str,
    paths: Sequence[str],
    from_index: bool,
) -> dict[str, str | None]:
    """Approve what the dialog showed: the files, or with `from_index` the prepared index this commit takes. An
    approval that cannot be kept commits nothing, since the files as they are now may hold lines it did not show.

    A relative index path counts from this folder, as the shell guard reads it from the command's folder.
    """
    try:
        index_file = os.environ.get(PRIVATE_INDEX_VARIABLE)
        index_path = os.path.abspath(index_file) if index_file else None
        index_blobs = read_index_blobs(root, paths, index_path) if from_index else None

        return approve_include(session_id, root, paths, index_blobs)
    except IncludeChangedError as error:
        fail(make_changed_include_message(error.paths), EXIT_FOREIGN_LINES)
    except IncludeUnshownError as error:
        fail(UNSHOWN_INCLUDE_MESSAGE.format(files=error), EXIT_FOREIGN_LINES)
    except IncludeRecordError as error:
        fail(UNREADABLE_DIALOG_MESSAGE.format(error=error), EXIT_FOREIGN_LINES)
    except (SessionWritesError, OSError) as error:
        fail(UNKEPT_APPROVAL_MESSAGE.format(error=error), EXIT_FOREIGN_LINES)


def make_changed_include_message(paths: Sequence[str]) -> str:
    lines = [
        f"FAIL: {', '.join(paths)} changed after the shell guard's dialog showed them, so the user has not seen what would be committed. Nothing was committed.",
        "Resolve: rerun the same command without asking in chat first: the shell guard shows the files as they are now and asks there.",
    ]

    return "\n".join(lines)


def check_private_index_environment(private_index: bool) -> None:
    if private_index and PRIVATE_INDEX_VARIABLE in os.environ:
        fail(
            f"FAIL: {PRIVATE_INDEX_OPTION} makes an index of its own, so run it without {PRIVATE_INDEX_VARIABLE}",
            EXIT_USAGE,
        )


@contextlib.contextmanager
def use_private_index(base: str | None, files: Sequence[str]) -> Iterator[None]:
    """Stage in an index of the wrapper's own, read from base, then remove it and refresh the shared index.

    It does what the shared-checkout recipe did by hand with mktemp,
    read-tree, rm and `git reset`, so a commit is one wrapper call that
    leaves working trees alone, which the write record then does not
    snapshot. The shared index is refreshed on every exit, as the recipe
    did: a commit may exist even when a later check fails.
    """
    descriptor, path = tempfile.mkstemp(prefix=PRIVATE_INDEX_PREFIX)

    os.close(descriptor)
    os.environ[PRIVATE_INDEX_VARIABLE] = path
    try:
        read_index_base(base)
        yield
    finally:
        del os.environ[PRIVATE_INDEX_VARIABLE]
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        refresh_shared_index(files)


@contextlib.contextmanager
def use_caller_index(files: Sequence[str]) -> Iterator[None]:
    """Commit from the index the caller built, then refresh the shared index as use_private_index does.

    Git updates only the index a commit is made from, so without this the
    shared index keeps the committed files' old contents and `git status`
    shows them as changed both staged and unstaged until someone resets them.
    """
    try:
        yield
    finally:
        refresh_shared_index(files)


def use_commit_index(
    arguments: CommitArguments,
    expected_head: str | None,
) -> contextlib.AbstractContextManager[None]:
    if arguments.private_index:
        return use_private_index(expected_head, arguments.files)
    elif PRIVATE_INDEX_VARIABLE in os.environ:
        return use_caller_index(arguments.files)
    else:
        return contextlib.nullcontext()


def read_index_base(base: str | None) -> None:
    read_tree_proc = run_git(["read-tree", base] if base else ["read-tree", "--empty"], capture_output=True)

    if read_tree_proc.returncode != 0:
        fail(f"FAIL: git read-tree could not build the private index from {shorten(base)}", EXIT_GIT_ERROR)


def refresh_shared_index(files: Sequence[str]) -> None:
    """A shared index left at the old commit makes the next commit from it revert these files."""
    shared_environment = {name: value for name, value in os.environ.items() if name != PRIVATE_INDEX_VARIABLE}
    reset_proc = run_git(["reset", "-q", "--", *files], capture_output=True, environment=shared_environment)

    if reset_proc.returncode != 0:
        print(
            f"Warning: the shared index could not be refreshed; run `git reset -q -- {' '.join(files)}`.",
            file=sys.stderr,
        )


@contextlib.contextmanager
def hold_commit_lock() -> Iterator[None]:
    """Hold this checkout's lock from the HEAD check until the commit has landed, as a commit queue does.

    A commit that waits here runs its check once, on the HEAD it then commits on, instead of on a base another commit
    is about to replace. Each checkout has its own Git folder, so worktrees on other branches never wait for each other.
    """
    try:
        with hold_integration_lock(read_git_directory(), DEFAULT_WAIT_SECONDS, announce_wait):
            yield
    except LockTimeoutError as error:
        fail(f"FAIL: {error}. Nothing was committed.", EXIT_LOCK_TIMEOUT)


def read_git_directory() -> Path:
    git_directory_proc = run_git(["rev-parse", "--absolute-git-dir"], capture_output=True)

    if git_directory_proc.returncode == 0:
        return Path(git_directory_proc.stdout.strip())
    else:
        fail("FAIL: git could not find this checkout's Git folder, so nothing was committed", EXIT_GIT_ERROR)


def read_head_branch() -> str | None:
    """The branch HEAD is on, None when it is on none; a branch Git cannot read stops the commit, since two failed
    reads would match and let a moved branch pass."""
    branch_proc = run_git(["symbolic-ref", "--quiet", HEAD_REVISION], capture_output=True)

    if branch_proc.returncode == 0:
        return branch_proc.stdout.strip()
    elif branch_proc.returncode == NOT_SYMBOLIC_EXIT_CODE:
        return None
    else:
        fail(BRANCH_FAILURE, EXIT_GIT_ERROR)


def find_commit_base(arguments: CommitArguments, expected_head: str | None, starting_branch: str | None) -> str | None:
    """The HEAD to commit on: the expected one, or a newer one on the same branch that leaves the listed files alone."""
    moved_base = find_moved_base(arguments, expected_head, starting_branch)

    if moved_base is not None:
        move_index_base(arguments, moved_base)
        print(f"=== {MOVED_BASE_NOTE.format(old=shorten(moved_base.old), new=shorten(moved_base.new))} ===")
        return moved_base.new
    else:
        check_head_unchanged(expected_head, arguments.files)
        return expected_head


def find_moved_base(
    arguments: CommitArguments,
    expected_head: str | None,
    starting_branch: str | None,
) -> MovedBase | None:
    current_head = read_revision(HEAD_REVISION)

    if (
        expected_head is not None
        and current_head is not None
        and read_head_branch() == starting_branch
        and is_index_movable(arguments, expected_head, current_head)
    ):
        return MovedBase(expected_head, current_head)
    else:
        return None


def move_index_base(arguments: CommitArguments, moved_base: MovedBase) -> None:
    """The wrapper reads its own index from the new base later; a caller-built index is moved here."""
    if not arguments.private_index:
        move_caller_index(moved_base, arguments.files)


def move_caller_index(moved_base: MovedBase, files: Sequence[str]) -> None:
    tree_proc = run_git(["write-tree"], capture_output=True)
    caller_tree = tree_proc.stdout.strip()

    if tree_proc.returncode != 0:
        fail_head_moved(moved_base.old, moved_base.new, files)
    elif not merge_index_onto(moved_base, caller_tree):
        run_git(["read-tree", caller_tree], capture_output=True)
        fail_head_moved(moved_base.old, moved_base.new, files)


def merge_index_onto(moved_base: MovedBase, tree: str) -> bool:
    """Git's three-way index merge takes each path from the side that changed it, leaving one both changed unmerged.

    It needs the index to match the new base first, and -i keeps it from looking at the working tree, which holds
    other sessions' edits.
    """
    reset_proc = run_git(["read-tree", moved_base.new], capture_output=True)
    merge_arguments = ["read-tree", "-m", "-i", "--aggressive", moved_base.old, moved_base.new, tree]
    merge_proc = run_git(merge_arguments, capture_output=True) if reset_proc.returncode == 0 else reset_proc
    unmerged_proc = run_git(["ls-files", "--unmerged"], capture_output=True)

    return merge_proc.returncode == 0 and unmerged_proc.returncode == 0 and not unmerged_proc.stdout


def check_head_unchanged(expected_head: str | None, files: Sequence[str]) -> None:
    current_head = read_revision(HEAD_REVISION)

    if current_head is not None and current_head != expected_head:
        fail_head_moved(expected_head, current_head, files)
    elif current_head is None and expected_head is not None:
        fail(f"FAIL: HEAD no longer points to a commit (expected {shorten(expected_head)})", EXIT_HEAD_MOVED)


def fail_head_moved(expected_head: str | None, current_head: str, files: Sequence[str]) -> NoReturn:
    moved_summary = (
        f"FAIL: HEAD moved from {shorten(expected_head)} to {shorten(current_head)} after the index was built"
    )

    fail(make_moved_head_message([moved_summary], expected_head, current_head, files), EXIT_HEAD_MOVED)


def list_net_changed_files(old: str, new: str, files: Sequence[str]) -> list[str]:
    """The listed files the newer commit holds differently, merges included, which a log of each commit can miss."""
    diff_proc = run_git(["diff", "--name-only", "-z", old, new, "--", *files], capture_output=True)

    if diff_proc.returncode == 0:
        return split_path_list(diff_proc.stdout)
    else:
        return list(files)


def is_index_movable(arguments: CommitArguments, expected_head: str, current_head: str) -> bool:
    """Only a new commit on commits that leave the listed files as they were, from an index of this commit alone.

    An amend replaces the expected HEAD itself, and the shared index may hold what a merge or cherry-pick prepared.
    """
    return (
        current_head != expected_head
        and not arguments.amend
        and bool(arguments.files)
        and (arguments.private_index or PRIVATE_INDEX_VARIABLE in os.environ)
        and is_ancestor(Path(read_repository_root()), expected_head, current_head)
        and not list_net_changed_files(expected_head, current_head, arguments.files)
    )


def check_commit_base(made: MadeCommit, expected_head: str | None, amend: bool, files: Sequence[str]) -> None:
    replaced_head = made.previous_head if amend else read_revision(f"{made.commit}^1")

    if replaced_head != expected_head:
        undone = replaced_head is not None and undo_commit(made.commit, replaced_head)

        fail(make_undo_message(expected_head, replaced_head, made.commit, files, undone), EXIT_HEAD_MOVED)


def check_amend_target(amend: bool, expected_head: str | None) -> None:
    if amend and expected_head is not None:
        check_session_commit(expected_head)
        check_commit_unpushed(expected_head)
    elif amend:
        fail("FAIL: --amend needs a commit to rewrite, and HEAD has none", EXIT_AMEND_TARGET)


def check_session_commit(head: str) -> None:
    session_id = read_session_id()

    if session_id is None:
        fail(make_amend_refusal(head, NO_SESSION_REASON), EXIT_AMEND_TARGET)
    elif not is_session_commit(session_id, read_repository_root(), head):
        fail(make_amend_refusal(head, OTHER_COMMIT_REASON), EXIT_AMEND_TARGET)


def check_commit_unpushed(head: str) -> None:
    remote_branches = list_remote_branches(head)

    if remote_branches:
        pushed_reason = f"is already on {', '.join(remote_branches)}, so rewriting it would need a force push"

        fail(make_amend_refusal(head, pushed_reason), EXIT_AMEND_TARGET)


def list_remote_branches(commit: str) -> list[str]:
    """Remote-tracking branches that hold the commit, leaving out symbolic ones such as origin/HEAD.

    A failed lookup stops the amend, since an empty answer would read as unpushed.
    """
    branches_proc = run_git(["branch", "--remotes", "--contains", commit, REMOTE_BRANCH_FORMAT], capture_output=True)

    if branches_proc.returncode == 0:
        return branches_proc.stdout.split()
    else:
        fail(f"FAIL: git could not list the branches that hold {shorten(commit)}, so --amend stopped", EXIT_GIT_ERROR)


def make_amend_refusal(head: str, reason: str) -> str:
    subject = run_git(["log", "-1", "--format=%s", head], capture_output=True).stdout.strip()
    lines = [
        f'FAIL: --amend would rewrite {shorten(head)} "{subject}", which {reason}.',
        "Resolve: commit your change as a new commit on top of it, taking HEAD as the base with `git rev-parse HEAD` in a command of its own.",
    ]

    return "\n".join(lines)


def record_session_commit(commit: str) -> None:
    session_id = read_session_id()

    if session_id is not None and not add_session_commit(session_id, read_repository_root(), commit):
        print(
            f"Note: {shorten(commit)} could not be added to this session's commit list, so --amend will refuse it.",
            file=sys.stderr,
        )


def take_commit_moment() -> RecordMoment | None:
    """The moment before this commit reads the session's writes, or None when the session keeps no write record."""
    session_id = read_session_id()

    return take_record_moment() if session_id is not None and has_record(session_id) else None


def record_commit_moment(commit: str, moment: RecordMoment | None) -> None:
    """Keep where the commit falls among the session's writes; the commit is already made, so a failure leaves only
    a note."""
    session_id = read_session_id()

    try:
        if session_id is not None and moment is not None:
            add_commit_record(session_id, read_repository_root(), commit, moment, take_record_moment())
    except SessionWritesError as error:
        print(COMMIT_MOMENT_NOTE.format(commit=shorten(commit), error=error), file=sys.stderr)


def read_staged_content(path: str) -> bytes | None:
    """A staged file's content by its path from the repository's top, None where the index holds no file: a staged
    removal, or a submodule, whose entry names a commit of another repository. Content Git cannot show stops the
    commit, since a check would otherwise read another file in its place."""
    mode = read_staged_mode(path)

    if mode is not None and mode != SUBMODULE_MODE:
        return read_required_staged_content(path)
    else:
        return None


def read_required_staged_content(path: str) -> bytes:
    """A staged file's content for a check that must see it; one Git cannot show stops the commit."""
    blob_proc = subprocess.run(
        ["git", "cat-file", "blob", f":{path}"],
        capture_output=True,
        check=False,
    )

    if blob_proc.returncode == 0:
        return blob_proc.stdout
    else:
        fail(STAGED_CONTENT_FAILURE.format(path=path), EXIT_GIT_ERROR)


def check_credential_files() -> None:
    offenders = []

    for path in read_staged_paths("--diff-filter=d"):
        reason = get_credential_reason(path, functools.partial(read_staged_content, path))
        if reason:
            offenders.append(f"  {path} ({reason})")
    if offenders:
        fail(
            "FAIL: credential files staged:\n"
            + "\n".join(offenders)
            + "\n\nResolve: git restore --staged <file>, add it to .gitignore, "
            "and commit a redacted copy such as .env.example instead",
            EXIT_CREDENTIAL_FILE,
        )


def check_secret_tokens() -> None:
    diff_proc = run_git(STAGED_DIFF_ARGUMENTS, capture_output=True)
    if diff_proc.returncode != 0:
        fail(STAGED_DIFF_FAILURE, EXIT_GIT_ERROR)
    offenders = find_added_secret_tokens(diff_proc.stdout)
    if offenders:
        fail(
            "FAIL: staged lines hold what looks like a live secret:\n"
            + "\n".join(f"  {offender}" for offender in offenders)
            + "\n\nResolve: remove the value, load it from an environment variable "
            "or an ignored .env file, and stage the file again",
            EXIT_CREDENTIAL_FILE,
        )


def check_large_commit_reviewed(changed_lines: int, reviewed: bool) -> None:
    if changed_lines >= LARGE_COMMIT_LINES and not reviewed:
        message = (
            f"FAIL: {changed_lines} changed lines outside documents (limit {LARGE_COMMIT_LINES}) "
            "need a checklist review first\n"
            "Resolve: run a checklist review of the staged diff against the code and commit rules "
            "(git-commit skill), fix what it finds, then pass --reviewed"
        )
        fail(message, EXIT_REVIEW_MISSING)


def count_code_lines(reviewed: bool) -> int:
    numstat_proc = run_git(["diff", "--cached", "--numstat", "-z", *read_count_base(reviewed)], capture_output=True)
    if numstat_proc.returncode != 0:
        fail("FAIL: git diff --cached --numstat failed", EXIT_GIT_ERROR)
    return sum(count_numstat_lines(*entry) for entry in parse_numstat(numstat_proc.stdout))


def read_count_base(reviewed: bool) -> list[str]:
    """What the staged change is counted against: HEAD, or for a merge Git's own automatic merge of both sides.

    The lines a merged branch brings in passed review and checks on that branch,
    so a merge counts only what differs from Git's automatic merge, the same
    comparison `git show --remerge-diff` makes: conflict resolutions and hand
    edits. A merge of several branches counts against HEAD. A merge Git cannot
    redo is refused without --reviewed whatever its size and counted against
    HEAD with it, since a resolution that undoes many merged lines would look
    small against HEAD.
    """
    merge_heads = read_merge_heads()

    if len(merge_heads) == 1:
        return read_automatic_merge(merge_heads[0], reviewed)
    else:
        return []


def read_merge_heads() -> list[str]:
    """The commits a merge in progress brings in, none outside a merge; a merge state Git cannot show stops the
    commit, since its lines would be counted against the wrong base."""
    path_proc = run_git(["rev-parse", "--git-path", MERGE_HEAD], capture_output=True)

    if path_proc.returncode == 0:
        return read_merge_head_file(path_proc.stdout.strip())
    else:
        fail(MERGE_STATE_FAILURE.format(error=path_proc.stderr.strip()), EXIT_GIT_ERROR)


def read_merge_head_file(path: str) -> list[str]:
    try:
        with open(path, encoding=GIT_STATE_ENCODING) as handle:
            return handle.read().split()
    except FileNotFoundError:
        return []
    except OSError as error:
        fail(MERGE_STATE_FAILURE.format(error=error), EXIT_GIT_ERROR)


def read_automatic_merge(merge_head: str, reviewed: bool) -> list[str]:
    """Git's own merge of HEAD and the merged commit. A merge in progress of unrelated histories was allowed when it
    began, so redoing it allows them too, and any other failure of Git to redo it is an error."""
    merge = ["merge-tree", "--write-tree", "--no-messages", "--allow-unrelated-histories", "HEAD", merge_head]
    merge_proc = run_git(merge, capture_output=True)
    tree = merge_proc.stdout.split("\n", 1)[0].strip()

    if merge_proc.returncode in (0, MERGE_TREE_CONFLICTED) and tree:
        return [tree]
    elif reviewed:
        print("Note: Git could not redo this merge, so its lines are counted against HEAD in this reviewed commit.")
        return []
    else:
        fail(MERGE_REDO_FAILURE, EXIT_REVIEW_MISSING)


def parse_numstat(output: str) -> list[tuple[str, str, str]]:
    """Read `git diff --numstat -z`: a rename leaves the path empty and gives the old and new paths next."""
    fields = output.split(NUMSTAT_SEPARATOR)
    entries: list[tuple[str, str, str]] = []
    index = 0

    while index < len(fields) and fields[index]:
        added, deleted, path = fields[index].split(NUMSTAT_COLUMN_SEPARATOR, 2)
        is_rename = not path

        entries.append((added, deleted, fields[index + 2] if is_rename else path))
        index += 3 if is_rename else 1
    return entries


def count_numstat_lines(added: str, deleted: str, path: str) -> int:
    is_counted = BINARY_NUMSTAT not in (added, deleted) and not is_uncounted_path(path)

    return int(added) + int(deleted) if is_counted else 0


def is_uncounted_path(path: str) -> bool:
    name = os.path.basename(path)

    return name in UNCOUNTED_NAMES or name.lower().endswith(UNCOUNTED_SUFFIXES)


def read_repository_root() -> str:
    """The checkout's top folder; Git that cannot tell, outside a repository or not, stops the commit, so no check
    reads an empty folder name as somewhere to look."""
    result = run_git(["rev-parse", "--show-toplevel"], capture_output=True)
    root = result.stdout.strip()

    if result.returncode == 0 and root:
        return root
    else:
        fail(NOT_REPOSITORY_MESSAGE, EXIT_GIT_ERROR)


def check_workflow_recorded() -> None:
    check_workflow_file(Path(read_repository_root()))


def check_workflow_file(root: Path) -> None:
    """The checkout's own copy counts, so the commit that first records a workflow, or a team's untracked one, passes."""
    modes = ", ".join(mode.value for mode in WorkflowMode)

    try:
        policy = read_recorded_policy(root)
    except PolicyError as error:
        fail(UNREADABLE_WORKFLOW_MESSAGE.format(error=error, path=root / POLICY_FILE), EXIT_NO_WORKFLOW)
    else:
        if policy is None:
            fail(NO_WORKFLOW_MESSAGE.format(root=root, file=POLICY_FILE, modes=modes), EXIT_NO_WORKFLOW)


def read_recorded_policy(root: Path) -> WorkflowPolicy | None:
    """A worktree of a team's repository has no copy of the untracked file, so the original checkout's copy counts too."""
    policy = read_checkout_policy(root)
    original = read_original_checkout(root)

    if policy is None and original is not None:
        return read_checkout_policy(original)
    else:
        return policy


def read_base_text(expected_head: str | None, path: str) -> str:
    """Base content as text that keeps its line endings and bytes, matching session_writes: empty where the base holds
    no file (no such path, a folder, a submodule), and a base Git cannot read stops the commit, since reading it as
    empty would hide another session's lines."""
    blob = read_tree_file_blob(expected_head, path) if expected_head else None
    base_proc = subprocess.run(["git", "cat-file", "blob", blob], capture_output=True, check=False) if blob else None

    if base_proc is None:
        return ""
    elif base_proc.returncode == 0:
        return decode_content(base_proc.stdout)
    else:
        fail(BASE_CONTENT_FAILURE.format(path=path, base=shorten(expected_head)), EXIT_GIT_ERROR)


def read_base_blob(expected_head: str | None, path: str) -> str | None:
    """The object a path names in the base, whatever its kind, as the write record names the base it starts from."""
    return read_revision(f"{expected_head}:{path}") if expected_head else None


def read_tree_file_blob(revision: str, path: str) -> str | None:
    """The blob of the file a path names in a commit, None where it holds no file: no such path, a folder, or a
    submodule. A commit Git cannot list stops the commit."""
    listing = run_git(["ls-tree", "--full-tree", "-z", revision, "--", path], capture_output=True)
    details = find_entry_details(listing.stdout, path)

    if listing.returncode == 0 and details is not None and details[1] == BLOB_TYPE:
        return details[2]
    elif listing.returncode == 0:
        return None
    else:
        fail(BASE_CONTENT_FAILURE.format(path=path, base=shorten(revision)), EXIT_GIT_ERROR)


def read_own_content(session_id: str, root: str, path: str, base: str) -> OwnCommitContent | None:
    """Raises SessionWritesError when the record cannot be read back, and OwnLinesCostError when telling the lines
    apart runs past its time limit."""
    history = load_file_history(session_id, root, path)

    if history is not None:
        return build_own_content(base, history)
    else:
        return None


def read_own_lines(session_id: str, root: str, path: str, expected_head: str | None) -> OwnLinesReading:
    """One file's own content, or the problem that keeps it out, so every file is read before any is refused."""
    try:
        with limit_judgment_time(JUDGMENT_SECONDS):
            own = read_own_content(session_id, root, path, read_base_text(expected_head, path))
        problem = describe_own_content_problem(session_id, root, path, own)
    except SessionWritesError as error:
        return OwnLinesReading(path, None, make_unreadable_record_message(path, error))
    except OwnLinesCostError as error:
        return OwnLinesReading(path, None, make_costly_judgment_message(path, error))
    else:
        return OwnLinesReading(path, own, problem)


def describe_own_content_problem(
    session_id: str, root: str, path: str, own: OwnCommitContent | None
) -> str | None:
    if own is None:
        return make_unrecorded_message(path)
    elif own.entangled:
        return make_entangled_message(path, own.entangled)
    elif own.contested:
        return make_contested_message(path, own.contested, find_contest_cause(session_id, root, path))
    else:
        return None


def make_unreadable_record_message(path: str, error: SessionWritesError) -> str:
    return f"FAIL: the write record for {path} cannot be read back ({error}), so its lines cannot be told apart."


def make_costly_judgment_message(path: str, error: OwnLinesCostError) -> str:
    return f"FAIL: in {path}, {error}, so none of its changes are known to be yours."


def make_foreign_lines_report(problems: Sequence[str], paths: Sequence[str], suggest_own_lines: bool) -> str:
    """Every file's problem, then one way to resolve them all, so the user sees one dialog for the commit."""
    flags = " ".join(f"{INCLUDE_UNRECORDED_OPTION} {path}" for path in paths)
    own_lines = f"rerun with {OWN_LINES_OPTION} to stage only your lines, or " if suggest_own_lines else ""
    resolve = f"Resolve: {own_lines}rerun once with {flags} without asking in chat first: the shell guard shows the user every listed file's lines in one dialog and asks there. If another session wrote tangled lines and can commit first, message it and wait. If the user declines, leave those files out."

    return "\n".join([*problems, resolve])


def read_index_mode(root: str, path: str) -> str:
    """The mode of a path in the repository, read from the index or, for a new file, from the file; an index Git cannot
    read stops the commit, since the mode goes into what is staged."""
    result = run_git(["-C", root, "ls-files", "-s", "--", path], capture_output=True)
    entry = result.stdout.split()

    if result.returncode != 0:
        fail(INDEX_MODE_FAILURE.format(path=path), EXIT_GIT_ERROR)
    elif entry:
        return entry[0]
    else:
        return EXECUTABLE_FILE_MODE if os.access(os.path.join(root, path), os.X_OK) else REGULAR_FILE_MODE


def stage_changes(arguments: CommitArguments, expected_head: str | None, approved: dict[str, ApprovedContent]) -> None:
    session_id = read_session_id()

    if arguments.no_stage:
        print("=== Staging skipped (--no-stage) ===")
    elif arguments.own_lines and find_task_worktree() is not None:
        print(f"=== {TASK_WORKTREE_NOTE}: {OWN_LINES_OPTION} stages whole files ===")
        stage_files(arguments.files, approved)
    elif arguments.own_lines and session_id is not None and is_record_complete(session_id):
        stage_own_lines(session_id, arguments.files, arguments.included_paths, approved, expected_head)
    elif arguments.own_lines:
        fail(OWN_LINES_RECORD_FAILURE.format(own_lines=OWN_LINES_OPTION, include=INCLUDE_UNRECORDED_OPTION), EXIT_USAGE)
    else:
        stage_files(arguments.files, approved)
    print("=== Staged changes ===")
    run_git([*READABLE_PATHS_OPTIONS, "diff", "--cached", "--stat"])


def stage_own_lines(
    session_id: str,
    files: Sequence[str],
    included: Sequence[str],
    approved: dict[str, ApprovedContent],
    expected_head: str | None,
) -> None:
    """Read every file's own lines first and refuse them all at once, so one rerun and one dialog settle the commit."""
    root = read_repository_root()
    separated = [path for path in files if path not in included and is_line_tracked(root, path)]
    readings = [read_own_lines(session_id, root, path, expected_head) for path in separated]
    problems = [reading.problem for reading in readings if reading.problem]
    unproven_paths = [reading.path for reading in readings if reading.problem]
    own_contents = {reading.path: reading.content for reading in readings if reading.content is not None}

    if problems:
        fail(make_foreign_lines_report(problems, unproven_paths, suggest_own_lines=False), EXIT_FOREIGN_LINES)
    else:
        print("=== Staging own lines ===")
        for path in files:
            stage_listed_file(root, path, approved, own_contents)


def stage_listed_file(
    root: str, path: str, approved: dict[str, ApprovedContent], own_contents: dict[str, OwnCommitContent]
) -> None:
    """Stage one listed file: as the dialog showed it, as its own lines, or whole as it is now."""
    if path in approved:
        stage_content(root, approved[path].repository_path, approved[path].blob, "as the dialog showed")
    elif path in own_contents:
        stage_own_text(root, path, own_contents[path].text)
    else:
        stage_file(path)


def stage_own_text(root: str, path: str, text: str) -> None:
    is_removed = text == "" and not os.path.exists(os.path.join(root, path))

    stage_content(root, path, None if is_removed else store_text(root, text), "own lines")


def stage_content(root: str, path: str, blob: str | None, note: str) -> None:
    """Put a stored content in the index at a path in the repository, or remove the path for None."""
    if blob is None:
        remove_index_entry(root, path, note)
    else:
        stage_blob(root, path, blob, note)


def remove_index_entry(root: str, path: str, note: str) -> None:
    result = run_git(["-C", root, "update-index", "--force-remove", "--", path])

    if result.returncode == 0:
        print(f"  - {path} (removed, {note})")
    else:
        fail(INDEX_UPDATE_FAILURE.format(path=path), EXIT_GIT_ERROR)


def stage_blob(root: str, path: str, blob: str, note: str) -> None:
    cacheinfo = f"{read_index_mode(root, path)},{blob},{path}"
    result = run_git(["-C", root, "update-index", "--add", "--cacheinfo", cacheinfo])

    if result.returncode == 0:
        print(f"  + {path} ({note})")
    else:
        fail(f"FAIL: git update-index failed for {path}", EXIT_GIT_ERROR)


def find_own_lines_skip_reason() -> str | None:
    """Why the own-lines check does not apply to this commit, or None when it does. A Claude session whose write
    record is missing or began late is checked too, so its lines it cannot show as its own are asked about: a record
    hook that failed must not read as a session that needs no check (user decision, 2026-11-24)."""
    session_id = read_session_id()
    git_directory = read_git_directory()

    if session_id is None:
        return "not checked (not a Claude session)"
    elif find_task_worktree() is not None:
        return f"not checked ({TASK_WORKTREE_NOTE})"
    elif any((git_directory / name).exists() for name in SEQUENCER_STATE_FILES):
        return "not checked (merge in progress)"
    else:
        return None


@functools.cache
def read_commit_identity() -> SessionIdentity | None:
    """This session's identity, read once, since a terminal session's takes several `ps` runs to find."""
    return read_current_identity()


@functools.cache
def find_task_worktree() -> LinkedWorktree | None:
    """The linked worktree a Claude session commits in, whose owner record decides the commit, else None.

    The original checkout, and a commit outside a Claude session, keep the
    own-lines check as before.
    """
    if read_commit_identity() is not None:
        return find_linked_worktree(Path(read_repository_root()))
    else:
        return None


@functools.cache
def read_task_gaps() -> tuple[GuardGap, ...]:
    """The gaps this commit checks and then settles, read once; a gap added while it runs stays for the next one."""
    worktree = find_task_worktree()

    try:
        return tuple(read_gaps(worktree)) if worktree is not None else ()
    except OwnerFileError as error:
        fail(UNREADABLE_GAPS_MESSAGE.format(error=error), EXIT_GUARD_GAPS)


def check_folder_owner(accept_gaps: bool) -> None:
    """In a task worktree only its owner commits, and only once the user saw the calls the folder guard could not
    match to the owner record. The gaps whose calls never ran or changed nothing kept are first moved out of that
    record, since the commit has no hook time limit for reading their transcripts (review, 2026-12-07), and only once
    the owner is known, since moving them rewrites the owner's record (review, 2026-12-08)."""
    worktree = find_task_worktree()

    check_task_owner()
    if worktree is not None:
        settle_old_gaps(worktree)
        check_gaps_accepted(worktree, accept_gaps)


def check_task_owner() -> None:
    """Checked again under the commit lock, since a handover may change the owner meanwhile."""
    worktree = find_task_worktree()
    identity = read_commit_identity()

    if worktree is not None and identity is not None:
        check_owner(worktree, read_folder_owner(worktree), identity)


def read_folder_owner(worktree: LinkedWorktree) -> FolderOwner | None:
    try:
        return read_owner(worktree)
    except OwnerFileError as error:
        fail(UNREADABLE_OWNER_MESSAGE.format(error=error), EXIT_NOT_OWNER)


def check_owner(worktree: LinkedWorktree, owner: FolderOwner | None, identity: SessionIdentity) -> None:
    if owner is None:
        fail(NO_OWNER_MESSAGE.format(root=worktree.root, command=FOLDER_OWNER_COMMAND), EXIT_NOT_OWNER)
    elif not owner.owner.is_same(identity):
        message = NOT_OWNER_MESSAGE.format(
            root=worktree.root,
            owner=owner.describe(),
            me=identity.name,
            owner_id=owner.owner.name,
            command=FOLDER_OWNER_COMMAND,
        )

        fail(message, EXIT_NOT_OWNER)


def check_gaps_accepted(worktree: LinkedWorktree, accept_gaps: bool) -> None:
    """With --accept-gaps, every gap must be one the folder guard's dialog showed, so a call that runs the wrapper
    out of the guard's sight, or a gap added after the dialog, is refused again."""
    asked = list_asked_gaps(worktree, read_task_gaps())
    unseen = list_unoffered_gaps(worktree, asked) if accept_gaps else asked

    if unseen:
        listing = "\n".join(f"  - {gap.session or UNKNOWN_NAME}: {gap.what}" for gap in unseen)
        message = GUARD_GAPS_MESSAGE.format(count=len(unseen), root=worktree.root, gaps=listing, option=ACCEPT_GAPS_OPTION)

        fail(message, EXIT_GUARD_GAPS)


def settle_seen_gaps() -> None:
    """Settle the gaps as soon as the folder check passed: each asked gap was in the folder guard's dialog and the
    rest are the owner's own, so a retry after any later failure, such as a refused message or staging, is not
    asked again. A failure here leaves them for the next commit to ask about."""
    worktree = find_task_worktree()
    gaps = read_task_gaps()

    if worktree is not None and gaps:
        try:
            settle_gaps(worktree, gaps)
        except (OwnerBusyError, OSError) as error:
            print(SETTLE_GAPS_NOTE.format(error=error), file=sys.stderr)


def check_staged_lines(included: Sequence[str], expected_head: str | None) -> None:
    session_id = read_session_id() or ""
    root = read_repository_root()
    checked = [path for path in read_staged_paths("--no-renames") if path not in included]
    problems = {path: describe_staged_problem(session_id, root, path, expected_head) for path in checked}
    shown = {path: problem for path, problem in problems.items() if problem}

    if shown:
        fail(make_foreign_lines_report(list(shown.values()), list(shown), suggest_own_lines=True), EXIT_FOREIGN_LINES)


def describe_staged_problem(session_id: str, root: str, path: str, expected_head: str | None) -> str | None:
    try:
        return describe_foreign_lines(session_id, root, path, expected_head)
    except SessionWritesError as error:
        return make_unreadable_record_message(path, error)
    except OwnLinesCostError as error:
        return make_costly_judgment_message(path, error)


def describe_foreign_lines(session_id: str, root: str, path: str, expected_head: str | None) -> str | None:
    """Raises SessionWritesError when the record cannot be read back, and OwnLinesCostError when telling the lines
    apart and listing them runs past its time limit."""
    staged = read_staged_content(path)

    if staged is None or not is_line_tracked(root, path) or not is_utf8(staged):
        return describe_whole_file(session_id, root, path, expected_head)
    else:
        base = read_base_text(expected_head, path)

        with limit_judgment_time(JUDGMENT_SECONDS):
            own = read_own_content(session_id, root, path, base)
            listed = list_foreign_lines(
                base, decode_content(staged), own if own is not None else make_base_content(base)
            )
        contested = own.contested if own is not None else ()
        foreign = remove_contested_lines(listed, contested)
        entangled = own.entangled if own is not None else ()
        shown = [f"  {line.kind.value} {line.line_number}: {line.text}" for line in foreign[:MAX_SHOWN_FOREIGN_LINES]]
        more = [f"  ... and {len(foreign) - MAX_SHOWN_FOREIGN_LINES} more"] if len(foreign) > MAX_SHOWN_FOREIGN_LINES else []
        header = f"FAIL: {path} has {len(foreign)} staged lines this session's write record does not show as its own (another session's, a person's, or a command the record did not see):"
        foreign_message = "\n".join([header, *shown, *more]) if foreign else None

        if entangled:
            return make_entangled_message(path, entangled)
        elif contested:
            contested_message = make_contested_message(path, contested, find_contest_cause(session_id, root, path))

            return "\n".join(message for message in (foreign_message, contested_message) if message)
        else:
            return foreign_message


def remove_contested_lines(foreign: list[ForeignLine], contested: Sequence[ContestedLine]) -> list[ForeignLine]:
    """The listed lines beyond the contested changes, which their own message lists with their cause. Lines match by
    text alone, since a contested change may carry the kind another reading of the record gives it, the opposite of
    the change the commit makes (review of the plan, 2026-12-30)."""
    left = Counter(line.text.rstrip("\n") for line in contested)
    kept = []

    for line in foreign:
        if not take_count(left, line.text):
            kept.append(line)
    return kept


def describe_whole_file(session_id: str, root: str, path: str, expected_head: str | None) -> str | None:
    if is_whole_file_own(session_id, root, path, read_base_blob(expected_head, path)):
        return None
    else:
        return f"FAIL: {path} is binary, large, or removed, so it is committed whole, and its changes are not all this session's recorded writes."


def make_unrecorded_message(path: str) -> str:
    return f"FAIL: this session has no recorded writes to {path} that tell its lines apart, so none of its changes are known to be yours."


def make_entangled_message(path: str, entangled: Sequence[str]) -> str:
    shown = [f"  ! {line.rstrip()}" for line in entangled[:MAX_SHOWN_FOREIGN_LINES]]
    header = f"FAIL: in {path}, {len(entangled)} of your changes are tangled with uncommitted lines this session's write record does not show as its own (another session's, a person's, or a command the record did not see): your line changes or splits them, they changed your replacement, or a write moved or removed one of the same text so the record cannot tell which is yours, so they cannot be committed apart:"

    return "\n".join([header, *shown])


def make_contested_message(path: str, contested: Sequence[ContestedLine], cause: ContestCause) -> str:
    """Say what overlapped the unproven writes: another session's edit, only its command, or neither."""
    shown = [f"  ? {line.kind.value} {line.text.rstrip()}" for line in contested[:MAX_SHOWN_FOREIGN_LINES]]
    hidden = len(contested) - MAX_SHOWN_FOREIGN_LINES
    more = [f"  ... and {hidden} more"] if hidden > 0 else []
    header = f"FAIL: in {path}, the record could not prove {len(contested)} changes are yours: {describe_contest_cause(cause)}:"

    return "\n".join([header, *shown, *more])


def is_utf8(content: bytes) -> bool:
    try:
        content.decode("utf-8")
    except UnicodeDecodeError:
        return False
    else:
        return True


def print_verification(
    subject_length: int,
    body_max_length: int,
    body_nonblank_count: int,
    bullet_count: int,
    expected_head: str | None,
    code_lines: int,
    own_lines_status: str,
    amend: bool,
) -> None:
    print("=== Verification ===")
    print(f"| {'Item':<30} | Status")
    print(f"| {'-' * 30} | --------")
    print(f"| {'Type prefix':<30} | OK")
    print(f"| {'Subject <=72 chars':<30} | OK ({subject_length})")
    print(f"| {'Body line max <=72':<30} | OK ({body_max_length})")
    print(f"| {'Body lines 1-8':<30} | OK ({body_nonblank_count})")
    print(f"| {'Bullets 3-5':<30} | OK ({bullet_count})")
    print(f"| {'No internal terms':<30} | OK")
    print(f"| {'Stage matches argv':<30} | OK")
    print(f"| {'No credential files':<30} | OK")
    print(f"| {'No live-looking tokens':<30} | OK")
    print(f"| {'Large change reviewed':<30} | OK ({code_lines} code lines)")
    print(f"| {'HEAD is the index base':<30} | OK ({shorten(expected_head)})")
    print(f"| {'Only own lines staged':<30} | {own_lines_status}")
    print(f"| {'Amends own unpushed commit':<30} | {'OK' if amend else 'n/a (new commit)'}")


def do_commit(message: str, amend: bool, expected_head: str | None, files: Sequence[str]) -> MadeCommit:
    """Git commit itself refuses to move HEAD when another commit landed while the pre-commit check ran."""
    reflog_action = make_reflog_action(amend)
    env = os.environ.copy()
    env["CLAUDE_SKILL_GIT_COMMIT"] = "1"
    env[REFLOG_ACTION_VARIABLE] = reflog_action
    git_args = ["commit"]
    if amend:
        git_args.append("--amend")
    with record_commit_hooks():
        commit_proc = subprocess.run(
            ["git", *git_args, "-F", "-"],
            input=message,
            text=True,
            env=env,
            check=False,
        )
    if commit_proc.returncode != 0:
        check_head_unchanged(expected_head, files)
        sys.exit(EXIT_GIT_ERROR)
    return find_made_commit(make_commit_reflog_message(reflog_action, message))


@contextlib.contextmanager
def record_commit_hooks() -> Iterator[None]:
    """Record what the repository's commit hooks write while git commit runs, as this session's command write.

    The record hook takes no snapshot for the wrapper's own call, so a commit
    that waits for the shell guard's dialog holds up no other session; only
    the hooks' run counts as running for them. Recording only helps: a
    failure leaves the hooks' writes unrecorded, which a later commit asks
    about, so it never stops this commit.
    """
    record = start_commit_hook_record()

    try:
        yield
    finally:
        finish_commit_hook_record(record)


def start_commit_hook_record() -> tuple[str, str] | None:
    """The session and call id of a record started around git commit, or None when there is nothing to record."""
    session_id = read_session_id()
    call_id = f"{COMMIT_HOOK_CALL_PREFIX}{secrets.token_hex(REFLOG_MARK_BYTES)}"

    try:
        root = read_repository_root()

        if session_id is not None and has_record(session_id) and has_commit_hooks(root):
            start_call_record(session_id, call_id, [SnapshotScope(root, None)])
            return session_id, call_id
        else:
            return None
    except Exception as error:
        print(COMMIT_HOOK_RECORD_NOTE.format(error=error), file=sys.stderr)
        return None


def finish_commit_hook_record(record: tuple[str, str] | None) -> None:
    """Any failure here only leaves the hooks' writes unrecorded, after the commit is already made."""
    if record is not None:
        try:
            finish_call_record(*record, COMMIT_HOOK_TOOL)
        except Exception as error:
            print(COMMIT_HOOK_RECORD_NOTE.format(error=error), file=sys.stderr)


def make_reflog_action(amend: bool) -> str:
    action = AMEND_REFLOG_ACTION if amend else COMMIT_REFLOG_ACTION

    return f"{action} via claude-commit {secrets.token_hex(REFLOG_MARK_BYTES)}"


def make_commit_reflog_message(reflog_action: str, message: str) -> str:
    """The HEAD reflog message git commit writes: the action and the subject, whitespace runs collapsed as git does."""
    subject = message.split("\n", 1)[0]

    return REFLOG_SPACE_RE.sub(" ", f"{reflog_action}: {subject}").strip(" ")


def find_made_commit(reflog_message: str) -> MadeCommit:
    """Read the commit from the reflog entry git commit wrote, in one pass that later entries cannot shift.

    Commands a hook runs inherit the mark, so the entry must carry the subject too, which a hook's `git reset`
    ("<mark>: updating HEAD") does not. A post-commit hook committing the same subject writes after it, so the oldest
    matching entry is the one git commit wrote.
    """
    entries = read_head_reflog()
    matching = [position for position, entry in enumerate(entries) if entry.message == reflog_message]

    if matching:
        position = matching[-1]
        previous_head = entries[position + 1].commit if position + 1 < len(entries) else None

        return MadeCommit(entries[position].commit, previous_head)
    else:
        fail(
            f"FAIL: git commit finished, but no HEAD reflog entry carries its mark and subject ({reflog_message}), so which commit it made is not known and nothing was checked. Check `git log` before pushing, and tell the user.",
            EXIT_GIT_ERROR,
        )


def read_head_reflog() -> list[ReflogEntry]:
    """HEAD's reflog, newest first; a HEAD without one reads as empty."""
    reflog_proc = run_git(["log", "--walk-reflogs", REFLOG_ENTRY_FORMAT, HEAD_REVISION], capture_output=True)
    matches = (REFLOG_ENTRY_RE.fullmatch(line) for line in reflog_proc.stdout.splitlines())

    return [ReflogEntry(match[1], match[2]) for match in matches if match]


def read_commit_arguments(argv: list[str]) -> CommitArguments:
    try:
        return parse_commit_arguments(argv)
    except CommitArgumentsError as error:
        fail(str(error), EXIT_USAGE)


def main(argv: list[str]) -> None:
    """A Git answer or a write record the wrapper needs and cannot read, such as a worktree's unreadable `.git` file,
    stops the commit."""
    try:
        run_commit(argv)
    except GitReadError as error:
        fail(GIT_READ_MESSAGE.format(error=error), EXIT_GIT_ERROR)
    except SessionWritesError as error:
        fail(RECORD_READ_MESSAGE.format(error=error), EXIT_FOREIGN_LINES)


def run_commit(argv: list[str]) -> None:
    arguments = read_commit_arguments(argv)
    files = arguments.files

    print_header()
    check_git_environment()
    check_workflow_recorded()
    check_folder_owner(arguments.accept_gaps)
    settle_seen_gaps()
    approved = read_approved_files(arguments)
    metrics = validate_message(arguments.message)
    check_private_index_environment(arguments.private_index)
    check_private_index_arguments(arguments.expected_head, files)
    requested_head = resolve_expected_head(arguments.expected_head)
    starting_branch = read_head_branch()
    with hold_commit_lock():
        check_task_owner()
        expected_head = requested_head if arguments.expected_head is not None else read_revision(HEAD_REVISION)
        base = find_commit_base(arguments, expected_head, starting_branch)
        check_amend_target(arguments.amend, base)
        print("=== Recent commits ===")
        run_git(["log", "--oneline", "-3"])
        with use_commit_index(arguments, base):
            made = stage_and_commit(arguments, base, approved, metrics)
    print("=== Done ===")
    run_git(["log", "--oneline", "-1", made.commit])


def stage_and_commit(
    arguments: CommitArguments,
    expected_head: str | None,
    approved: IncludeApproval,
    metrics: tuple[int, int, int, int],
) -> MadeCommit:
    moment = take_commit_moment()
    stage_changes(arguments, expected_head, approved.contents)
    if arguments.files:
        verify_staging(arguments.files)
    check_credential_files()
    check_secret_tokens()
    own_lines_skip_reason = find_own_lines_skip_reason()
    if own_lines_skip_reason is None:
        check_staged_lines(approved.paths, expected_head)
    code_lines = count_code_lines(arguments.reviewed)
    check_large_commit_reviewed(code_lines, arguments.reviewed)
    print_verification(*metrics, expected_head, code_lines, own_lines_skip_reason or "OK", arguments.amend)
    print("=== Committing ===")
    made = do_commit(arguments.message, arguments.amend, expected_head, arguments.files)
    check_commit_base(made, expected_head, arguments.amend, arguments.files)
    record_session_commit(made.commit)
    record_commit_moment(made.commit, moment)
    return made


if __name__ == "__main__":
    main(sys.argv[1:])
