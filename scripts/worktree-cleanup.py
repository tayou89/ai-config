#!/usr/bin/env python3
"""worktree-cleanup.py — remove a task's worktree and branch only after its work is preserved.

Usage:
    worktree-cleanup.py <worktree> [--abandoned | --check]

Cleanup is its own step after the merge, so a cleanup that fails never
repeats a merge, and it removes nothing it cannot show is kept elsewhere
(user decision, 2026-11-13). It refuses while the worktree holds
uncommitted or untracked files, ignored files that .agent-workflow.json's
cleanupIgnored does not list as regenerable, no cache directory tag marks
as a cache (an ignored CACHEDIR.TAG that is an ordinary file starting with
the Cache Directory Tagging Specification's signature, as ruff, mypy, and
pytest write; bford.info/cachedir, read 2026-11-30), the original
checkout's .worktreeinclude does not name as a copy still equal to the
original's file at the same path, and no program that made them listed as
disposable and still unchanged (disposable-files.sha256 below), plan files
in claude-plans/ that the original checkout cannot keep at the same place
(below), a folder holding its own Git repository, whose commits may exist nowhere else, or a
process whose working
folder is inside it other than the calling session and what that session
started, and in the Orca terminal whose ORCA_WORKTREE_ID names it, since
that session would lose its folder mid-task; the session that started it
removes it from outside once it has closed that one. It also refuses until
the branch's last commit is integrated, read by the repository's recorded
workflow:

  pull-request       origin's base, as last fetched, already holds the
                     branch's last commit, as for a branch that made no
                     commits, or a pull request merged into the base holds
                     that commit as its head or among the commits GitHub
                     lists for it. The commit sits among them when the
                     merge went on past it, as GitHub's update-branch does
                     when the merge runs from another folder or computer,
                     which leaves this branch behind the merged head
                     (2026-12-14). GitHub lists a pull request's first 100
                     commits only, so a last commit past them is not
                     found. A squash merge leaves the branch's commits out
                     of the base's history, so ancestry alone cannot show
                     it; equal files are no proof either, since the
                     branch's own commits may exist nowhere else (decision
                     2026-12-05). Origin's base must still be where the
                     last fetch left it, or the tool asks for a fetch
                     first.
  local-integration  the branch's last commit is an ancestor of the base,
                     which local-integrate.py's merge commits make it.
  direct             the same: the branch's last commit is an ancestor of
                     the base in the original checkout, where this workflow
                     commits, as a tool that makes its own worktree there
                     brings it in (vault-weekly.py, 2026-12-26).

A team workflow follows rules of its own that this tool cannot read, so it
removes none of its worktrees.

A worktree with no branch checked out (a detached HEAD) has no branch to
delete and no pull request to find, so ancestry alone proves it: it is
removed only when every commit it holds or held is already in the base the
workflow reads (origin's base in a pull-request repository, the local base
otherwise): its checked-out commit, both commits of each line of its HEAD
log (read from the file, which must exist and read whole), its ORIG_HEAD,
and what its own refs name (refs/worktree/, refs/bisect/, refs/rewritten/),
all of which go with the folder. Git must be in the middle of no rebase,
merge, bisect, cherry-pick, or revert there, and no session may own it that
may still run (claude-owner.json, read through folder_owner.py), other than
the calling one; a folder nobody claimed yet waits an hour after its HEAD
last moved, since a tool or a session before its first write leaves no
owner. A squash-merged commit, which the base's history lacks, keeps it,
and so does --abandoned, since no branch would keep its commits (master's
decision, 2026-12-27, before the user confirmed it, on the user's answer of
2026-12-06 that harmless, reversible cleanup is not asked). Its restore
list line names the command that makes the folder again at that commit.
A locked worktree (git worktree lock), with or without a branch, is kept
before anything changes.

Ignored files under the worktree's top claude-plans/ folder, where code-plan
keeps plans and a session in a worktree sometimes writes them, are copied to
the same place in the original checkout before the removal, so a plan
outlives the worktree as code-plan requires (2026-12-22: two subagents'
plans stopped the cleanup until they were moved by hand). A plan whose place
there already holds an equal file is a copy and is not copied again. One
whose place holds another file, Git there does not ignore it (so the copy
could be committed), or a link lies on the way keeps the worktree, and so
does a plan that is itself a link. A copy never replaces a file: a place
that fills between the check and the copy stops the removal unless it holds
equal bytes. --check prints the plans it would copy.

Notes in ~/Documents/session-notes link the files a task changes inside its
worktree, and those links would open nothing once it goes (2026-12-30: 593 in
ai-config's reports, plans, and review packets). So once the work is proved
integrated, after the plans are copied and right before the removal, links in
notes into this worktree are pointed at the same file in the original checkout
wherever the base that proved the merge holds it or the original checkout has
it on disk; worktree_links.py says which notes and links count, leaves review
records alone, and changes a note only while it still holds what it read. A
link whose file is in neither place is left and listed, a note another writer
keeps changing is named, and a failure here only warns, since the removal no
longer depends on it; worktree_links.py --apply points such links later for a worktree under .claude/worktrees/. With
--abandoned nothing is integrated, so the links are left and counted. --check
prints what it would point and leave.

It never removes the base branch itself. Before removing anything it writes
the branches and the commands that bring them back to the restore list in
the repository's Git folder (see branch_sweep.py), fetching a squash-merged
commit from its pull request's head. Then it removes the worktree without
--force, and deletes the local branch only while it still points at that commit.
It never deletes the remote branch itself, since deleting a branch on the
remote is asked about first when run by hand (the user's decision of
2026-12-06 keeps deletions asking; master's request, 2026-12-27): it prints
the command that deletes it with a lease on the same commit, for the
session to run where that question reaches the user. It offers that command
only while the remote branch points at that commit and, where the proof
read the local base (local-integration and direct), once origin's base
holds that commit too, since until the base is pushed the remote branch may
be the only copy of its commits off this computer, and otherwise says why
it leaves it. With --check
it runs every check, prints what keeps the worktree or that it is ready, and
changes nothing: Git reads the status without refreshing the index or
running a file monitor or filter. With --abandoned, for a task the user gave up, it
skips the integration proof and keeps both branches, so the work stays
recoverable. Closing a pull request is not abandoning it. A program that
only holds files open in the worktree, without working in it, is not seen.

cleanupIgnored holds positive Git path patterns read from the repository
root, which Git itself matches with letter case kept: `build` is only the
top entry of that name, `app/build/` that folder, `**/node_modules` the name
at any depth. They reach Git's command line, not a .gitignore file, so a
leading `!` or `#`, an unescaped trailing space or tab, a lone trailing
backslash, a null character, and patterns that name no file (only
wildcards, character ranges, and slashes) are refused.

A program that makes an ignored file in a worktree which it cannot make
again byte for byte, but whose loss costs nothing once the worktree goes
(an app's .env with this worktree's own ports and fresh passwords), lists
it as disposable: it appends `<sha256>  <path from the worktree's top>`,
sha256sum's line in lowercase with no escapes, to disposable-files.sha256 in
the worktree's own Git folder (the one `git rev-parse --absolute-git-dir`
names), which Git removes with the worktree, hashing the bytes it wrote
rather than reading the file back. The file then
counts as disposable while it is an ordinary file reached without a symbolic
link whose bytes still hash to a value listed for its path, so content a
person changed keeps the worktree, unless it equals content the program
once listed. The hash is no backup and proves only that the bytes are the
program's own. The record has to be an ordinary file with one name, opened
without following a link, and cleanup refuses to run while GIT_DIR,
GIT_WORK_TREE, GIT_COMMON_DIR, or GIT_INDEX_FILE would point Git at another
repository or index. A write after the comparison is not seen.

Exit codes:
    0  removed, or with --check ready to remove
    2  not removed: something in it is not preserved; the reasons are printed
    3  the repository records no workflow this tool cleans up (none, or team),
       its file is wrong, or the branch checked out in the original checkout
       holds another file than the base
    4  a git, gh, or lsof command failed
"""

from __future__ import annotations

import argparse
import filecmp
import functools
import hashlib
import itertools
import os
import re
import shlex
import shutil
import stat
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path
from typing import Any, BinaryIO

from cache_folders import CACHE_TAG_FILE, is_cache_tag
from folder_owner import (
    LinkedWorktree,
    OwnerFileError,
    OwnerState,
    SessionIdentity,
    find_linked_worktree,
    read_current_identity,
    read_owner,
    read_owner_state,
)
from integration_commands import (
    BRANCH_REF_PREFIX,
    ENCODING,
    EXIT_COMMAND_FAILED,
    EXIT_DONE,
    EXIT_NO_POLICY,
    EXIT_NOT_READY,
    REMOTE,
    REMOTE_REF_PREFIX,
    CommandError,
    NotReadyError,
    delete_local_branch,
    git,
    is_ancestor_checked,
    list_worktree_users,
    print_problems,
    read_current_branch,
    read_json,
    run_binary_command,
    run_command,
)
from workflow_policy import (
    GIT_LOCATION_VARIABLES,
    NO_ORIGINAL_CHECKOUT_MESSAGE,
    POLICY_FILE,
    PolicyError,
    RestoreSide,
    WorkflowMode,
    WorkflowPolicy,
    check_cleanup_patterns,
    find_repository_root,
    format_restore_line,
    is_original_checkout,
    list_filter_off_options,
    read_committed_policy,
    read_original_checkout,
    read_original_policy,
    write_restore_list,
)
from worktree_links import (
    NotesChange,
    count_worktree_links,
    describe_change,
    point_links_to_original,
    preview_links_to_original,
)

IGNORED_STATUS = b"!!"
STATUS_PATH_START = 3
ENTRY_SEPARATOR = b"\0"
FOLDER_ENTRY_SUFFIX = b"/"
RENAMED_STATUS_LETTERS = frozenset(b"RC")
REPOSITORY_ENTRY = b".git"
BARE_REPOSITORY_ENTRIES = frozenset((b"HEAD", b"objects", b"refs"))
ROOT_ANCHOR = "/"
DISPLAY_ERRORS = "backslashreplace"
STATUS_ARGUMENTS = ("status", "--porcelain", "--ignored", "--untracked-files=all", "-z")
MATCHED_STATUS_ARGUMENTS = ("status", "--porcelain", "--ignored=matching", "--untracked-files=normal", "-z")
VOUCHED_ARGUMENTS = ("-c", "core.ignorecase=false", "ls-files", "--others", "--ignored", "-z")
REPOSITORY_PROBLEM = "folders holding their own Git repository, whose commits may exist nowhere else"
KEPT_PROBLEM = "ignored files that nothing shows are made again or kept elsewhere"
KEPT_ADVICE = "Whether they may go is the project's call, not this tool's: list what its tools make again in cleanupIgnored in .agent-workflow.json through a pull request (patterns are read from the repository root; write **/<name> for any depth), or move what is worth keeping out of the worktree, then run this again. Without asking, this tool already removes caches a CACHEDIR.TAG marks, copies the original checkout's .worktreeinclude names that still equal its files, and files the program that made them listed, still unchanged, in disposable-files.sha256 in the worktree's Git folder"
MAX_SHOWN_PATHS = 5
CACHE_TAG_NAME = os.fsencode(CACHE_TAG_FILE)
WORKTREE_INCLUDE_FILE = ".worktreeinclude"
DISPOSABLE_RECORD_FILE = "disposable-files.sha256"
GIT_FOLDER_QUERY = ("rev-parse", "--absolute-git-dir")
DISPOSABLE_RECORD_LINE = re.compile(rb"([0-9a-f]{64}) [ *](.+)")
RECORD_OPEN_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
REPOSITORY_VARIABLES = (*GIT_LOCATION_VARIABLES, "GIT_COMMON_DIR", "GIT_INDEX_FILE")
LINE_END = b"\n"
RECORD_NAME = "the list of disposable files"
HASH_BLOCK_SIZE = 1 << 20
_NUMBER_FIELD = "number"
_HEAD_FIELD = "headRefOid"
_COMMITS_FIELD = "commits"
_OID_FIELD = "oid"
PULL_REQUEST_FIELDS = f"{_NUMBER_FIELD},{_HEAD_FIELD},{_COMMITS_FIELD}"
ORCA_WORKTREE_VARIABLE = "ORCA_WORKTREE_ID"
ORCA_FOLDER_SEPARATOR = "::"
_RESTORE_KIND = "worktree"
_CLEANED_MODES = frozenset({WorkflowMode.PULL_REQUEST, WorkflowMode.LOCAL_INTEGRATION, WorkflowMode.DIRECT})
_COMMIT_TYPE_SUFFIX = "^{commit}"
_RESTORE_COMMENT = "# "
PLANS_FOLDER_NAME = "claude-plans"
PLANS_FOLDER = os.fsencode(PLANS_FOLDER_NAME)
PLAN_STATUS_ARGUMENTS = (*STATUS_ARGUMENTS, "--", PLANS_FOLDER_NAME)
PLAN_CONFLICT_PROBLEM = "plan files the original checkout cannot keep at the same place, since another file is there, its Git does not ignore that place, or a link is on the way"
PLAN_CONFLICT_ADVICE = "Keep the version worth keeping at that place in the original checkout, or move the plan to the project's notes folder, then run this again"
PLAN_COPIES_NOTE = "Removing it first copies these plan files to the same place in {original}: {plans}."
PLAN_COPIED_NOTE = "Copied plan files to the same place in {original}: {plans}."
_NOTES_LINKS_WARNING = "Could not point notes links into the worktree at the original checkout ({error}); for a worktree under .claude/worktrees/, run python3 ~/.claude/scripts/worktree_links.py --apply once it is gone"
_ABANDONED_LINKS_NOTE = "{count} notes link(s) into this abandoned worktree open nothing once it goes, in {files}."
_ABANDONED_LINKS_WARNING = "Could not count the notes links into this abandoned worktree ({error})"
# What reading notes, Git's file list, or a path can raise; the removal goes on after any of them.
_NOTES_LINK_ERRORS = (OSError, ValueError, RuntimeError, CommandError)
_BASE_TREE_ARGUMENTS = ("ls-tree", "-r", "-z", "--name-only")
CHECK_IGNORE_ARGUMENTS = ("check-ignore", "--quiet", "--")
CHECK_IGNORE_IGNORED = 0
CHECK_IGNORE_NOT_IGNORED = 1
PLAN_COPY_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
PLAN_COPY_MODE = 0o666
REMOTE_DELETION_NOTE = (
    "Left {branch} on {remote}, since deleting a remote branch is asked about first; to delete it, run: {command}"
)
REMOTE_RESTORE_NOTE = "The line below brings {branch} back on {remote} if the session deletes it there with: {command}"
DETACHED_ABANDONED_PROBLEM = "the worktree has no branch checked out, so --abandoned, which keeps a task's branches, would keep none of its commits; check out a branch there first (git switch -c <name>)"
DETACHED_OUTSIDE_PROBLEM = "the worktree has no branch checked out, and {count} commit(s) it holds or once held, such as {commit}, are not in {base}; without a branch the folder goes only once every commit it held is there, and a squash merge does not count. Keep a commit worth keeping with git branch <name> <commit> and bring it into {base}, or leave the folder"
DETACHED_NO_REFLOG_PROBLEM = "the worktree has no branch checked out and no record of the commits its HEAD held, so nothing shows they are all in {base}"
DETACHED_RECENT_PROBLEM = "the worktree has no branch checked out, no session is recorded as its owner, and its HEAD last moved less than an hour ago, so a session or tool may have just made it"
LOCKED_PROBLEM = (
    "the worktree is locked (git worktree lock), so its owner asked Git to keep it; unlock it first if it may go"
)
DETACHED_OPERATION_PROBLEM = "Git is in the middle of a rebase, merge, bisect, cherry-pick, or revert there ({entries}), whose state would go with the folder"
DETACHED_OWNER_PROBLEM = "the session {owner} owns it and may still work there"
DETACHED_RESTORE_NOTE = "Worktree cleanup is about to remove {worktree}, which had no branch checked out; every commit it held is in {base}. To bring the folder back, run: {command}"
DETACHED_REMOVED_NOTE = "Deleted no branch: the worktree had none checked out, and every commit it held is in {base}."
_OPERATION_ENTRIES = (
    "rebase-merge",
    "rebase-apply",
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "sequencer",
    "BISECT_START",
)
_WORKTREE_REFS_ARGUMENTS = (
    "for-each-ref",
    "--format=%(objectname)",
    "refs/worktree/",
    "refs/bisect/",
    "refs/rewritten/",
)
_HEAD_REFLOG_PATH = Path("logs") / "HEAD"
_HEAD_LOG_NAME = "the worktree's HEAD log"
_ORIG_HEAD_FILE = "ORIG_HEAD"
_LOCKED_FILE = "locked"
_REFLOG_LINE = re.compile(
    rb"([0-9a-f]{40}|[0-9a-f]{64}) ([0-9a-f]{40}|[0-9a-f]{64}) [^\0\r\n\t<>]*<[^\0\r\n\t<>]*> (\d+) [+-]\d{4}(?:\t[^\0\r\n]*)?"
)
_COMMIT_LINE = re.compile(rb"([0-9a-f]{40}|[0-9a-f]{64})\s*")
_ZERO_COMMIT = re.compile(r"0+")
_UNOWNED_QUIET_SECONDS = 3600


class _PlanPlace(Enum):
    """Where a plan in the worktree stands against the same place in the original checkout."""

    COPY = auto()
    EQUAL = auto()
    CONFLICT = auto()


@dataclass(frozen=True)
class Integration:
    """Why the branch is not shown integrated, if it is not, and the merged pull request that proved it when the base's
    history did not, whose head ref the restore list fetches."""

    problems: list[str]
    pull_number: int | None = None


NO_INTEGRATION = Integration([])


@dataclass(frozen=True)
class _HeadMove:
    """One line of a worktree's HEAD log: the commits HEAD moved from and to, and when (seconds since the epoch)."""

    commits: list[str]
    moved_at: int


def main(arguments: Sequence[str]) -> int:
    options = parse_options(arguments)

    try:
        check_repository_environment()
        worktree = Path(options.worktree).resolve()
        original = find_original_checkout(worktree)
        policy = read_cleanup_policy(original)
        branch = read_current_branch(worktree)
        tip = git(worktree, "rev-parse", "HEAD")
        # The file check runs last, so its comparison of copies with the original checkout sits just before removal.
        problems = [
            *list_branch_problems(worktree, branch, policy.base, options.abandoned),
            *list_lock_problems(worktree),
            *list_process_problems(worktree),
            *list_orca_problems(worktree),
        ]
        integration = NO_INTEGRATION if options.abandoned else read_integration(worktree, original, policy, branch, tip)
        problems += [*integration.problems, *list_file_problems(worktree, original, policy.cleanup_ignored)]

        if problems:
            raise NotReadyError(problems)
        elif options.check:
            copies = _list_plan_copies(worktree, original)

            print(f"Ready to remove {worktree}; nothing was changed.")
            _print_plan_note(PLAN_COPIES_NOTE, original, copies)
            _preview_notes_links(worktree, original, policy, copies)
            return EXIT_DONE
        else:
            remove(worktree, original, policy, branch, tip, options.abandoned, integration.pull_number)
            return EXIT_DONE
    except NotReadyError as error:
        print_problems("Not removed", error.problems)
        return EXIT_NOT_READY
    except PolicyError as error:
        print(f"Not removed: {error}", file=sys.stderr)
        return EXIT_NO_POLICY
    except CommandError as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return EXIT_COMMAND_FAILED


def parse_options(arguments: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Remove a task's worktree and branch only after its work is preserved."
    )

    choice = parser.add_mutually_exclusive_group()

    parser.add_argument("worktree", help="the task's worktree folder")
    choice.add_argument("--abandoned", action="store_true", help="the user gave the task up: keep its branches")
    choice.add_argument("--check", action="store_true", help="show what keeps the worktree, removing nothing")
    return parser.parse_args(arguments)


def find_original_checkout(worktree: Path) -> Path:
    """The original checkout of a linked worktree; the original checkout itself is never removed."""
    check_linked_worktree(worktree)
    original = read_original_checkout(worktree)

    if original is None:
        raise CommandError(NO_ORIGINAL_CHECKOUT_MESSAGE.format(folder=worktree))
    else:
        return original


def read_cleanup_policy(original: Path) -> WorkflowPolicy:
    """The file committed on the branch checked out in the original checkout names the base, and the base branch must
    hold the same file, since a direct workflow leaves that checkout writable and a branch checked out there could
    otherwise widen what the tool lets go (review, 2026-12-26). A branch that also names itself as the base is not
    caught: no other local record says which branch is the base."""
    policy = read_original_policy(original)

    if policy is None:
        raise PolicyError(
            f"{original} records no worktree workflow, so this tool cannot tell how its work is integrated"
        )
    elif policy.mode not in _CLEANED_MODES:
        raise PolicyError(
            f"{original} records the {policy.mode.value} workflow, which follows rules of its own that this tool cannot read, so it removes none of its worktrees"
        )
    elif read_committed_policy(original, BRANCH_REF_PREFIX + policy.base) != policy:
        raise PolicyError(
            f"the {POLICY_FILE} checked out in {original} is not the one its base branch {policy.base} holds, so this tool cannot tell which rules hold there"
        )
    else:
        check_cleanup_patterns(policy.cleanup_ignored, f"{POLICY_FILE} in {original}")
        return policy


def list_branch_problems(worktree: Path, branch: str, base: str, abandoned: bool) -> list[str]:
    """The base branch is never removed, even when its last commit is its own ancestor (review, 2026-12-05). A worktree
    without a branch is judged further here, since nothing else marks it as in use: a rebase or bisect shows as one."""
    if branch == base:
        return [f"the worktree has the base branch {base} checked out, which this tool never removes"]
    elif branch:
        return []
    elif abandoned:
        return [DETACHED_ABANDONED_PROBLEM]
    else:
        return _list_detached_use_problems(worktree)


def list_lock_problems(worktree: Path) -> list[str]:
    """Git refuses to remove a locked worktree only after the restore list and plan copies are written, so the lock is
    a reason to keep, found before anything changes (review, 2026-12-27)."""
    if _has_git_entry(_read_linked(worktree).git_directory / _LOCKED_FILE):
        return [LOCKED_PROBLEM]
    else:
        return []


def list_file_problems(worktree: Path, original: Path, patterns: Sequence[str]) -> list[str]:
    entries = parse_status_entries(_read_status_output(worktree, STATUS_ARGUMENTS))
    ignored = _select_ignored(entries)
    unsaved = [path for status, path in entries if status != IGNORED_STATUS]
    repositories = _list_nested_repositories(worktree)
    plans = _judge_plans(worktree, original, ignored)
    conflicts = [path for path, place in plans.items() if place == _PlanPlace.CONFLICT]
    vouched = (
        _list_vouched_paths(worktree, patterns)
        | _list_included_copies(worktree, original, ignored)
        | _list_disposable_files(worktree, ignored)
        | {path for path, place in plans.items() if place != _PlanPlace.CONFLICT}
    )
    skipped_folders = [*repositories, *_list_tagged_caches(worktree, ignored)]
    unproven = [
        path for path in ignored if not _is_vouched(path, vouched) and not _is_inside_any(path, skipped_folders)
    ]
    kept = [path for path in unproven if path not in conflicts]
    problems = []

    if unsaved:
        problems.append(f"uncommitted or untracked files: {show_paths(unsaved)}")
    if repositories:
        problems.append(f"{REPOSITORY_PROBLEM}: {show_paths(repositories)}")
    if kept:
        problems.append(f"{KEPT_PROBLEM}: {_show_kept_files(worktree, kept)}. {KEPT_ADVICE}")
    if conflicts:
        problems.append(_describe_plan_conflicts(conflicts))
    return problems


def list_process_problems(worktree: Path) -> list[str]:
    """Another session's processes working in the worktree mean it is still in use; a failed lookup raises CommandError,
    which stops the tool with its own exit code rather than reading as a reason to keep (review, 2026-12-05)."""
    users = list_worktree_users(worktree)

    if users:
        return [f"processes still work in it: {', '.join(str(pid) for pid in users)}"]
    else:
        return []


def list_orca_problems(worktree: Path) -> list[str]:
    """Orca names the worktree each terminal works in as `<id>::<folder>`; a session removing its own folder was
    closed partway through (2026-11-26)."""
    _, separator, folder = os.environ.get(ORCA_WORKTREE_VARIABLE, "").rpartition(ORCA_FOLDER_SEPARATOR)

    if separator and folder and Path(folder).resolve() == worktree:
        return ["this Orca terminal works in it; the session that started this one removes it after closing it"]
    else:
        return []


def read_integration(
    worktree: Path,
    original: Path,
    policy: WorkflowPolicy,
    branch: str,
    tip: str,
) -> Integration:
    stale = _list_stale_base_problems(original, policy)

    if stale:
        return Integration(stale)
    elif not branch:
        return Integration(_list_detached_commit_problems(worktree, original, policy, tip))
    elif is_ancestor_checked(original, tip, _read_integrated_ref(policy)):
        return NO_INTEGRATION
    elif policy.mode == WorkflowMode.PULL_REQUEST:
        number = _find_merged_pull_number(worktree, policy.base, branch, tip)

        if number is not None:
            return Integration([], number)
        else:
            return Integration(
                [
                    f"no merged pull request into {policy.base} holds {branch}'s last commit {tip[:12]}, as its head or among its commits, and {REMOTE}/{policy.base} does not hold it; merge it first, or pass --abandoned"
                ],
            )
    else:
        return Integration(
            [f"{branch}'s last commit {tip[:12]} is not in {policy.base}; integrate it first, or pass --abandoned"],
        )


def _list_stale_base_problems(original: Path, policy: WorkflowPolicy) -> list[str]:
    """In a pull-request repository the proof reads origin's base as last fetched, so it must still be where origin
    has it: a base origin rewrote, or a tracking ref moved by hand, would otherwise prove a commit origin no longer
    holds."""
    if policy.mode == WorkflowMode.PULL_REQUEST:
        remote_tip = _read_remote_tip(original, BRANCH_REF_PREFIX + policy.base)
        tracking = run_command(
            ["git", "-C", str(original), "rev-parse", "--verify", "--quiet", REMOTE_REF_PREFIX + policy.base],
        )
        fetched = tracking.stdout.strip()

        if not remote_tip:
            return [f"{policy.base} is not on {REMOTE}, so nothing shows where integrated work is kept"]
        elif remote_tip != fetched:
            return [
                f"{REMOTE}/{policy.base} here is at {fetched[:12] or 'nothing'}, but {REMOTE} has {remote_tip[:12]}; run `git fetch {REMOTE} {policy.base}` first"
            ]
        else:
            return []
    else:
        return []


def _find_merged_pull_number(worktree: Path, base: str, branch: str, tip: str) -> int | None:
    """The pull request merged into the base that holds the branch's last commit. A squash merge leaves the branch's
    commits out of the base's history, so this record is the proof, and its head ref keeps the commits to restore."""
    pull_list = [
        "gh",
        "pr",
        "list",
        "--head",
        branch,
        "--base",
        base,
        "--state",
        "merged",
        "--json",
        PULL_REQUEST_FIELDS,
    ]
    merged = read_json(pull_list, worktree)

    _check_pull_listing(merged)
    return next((int(entry[_NUMBER_FIELD]) for entry in merged if _is_pull_commit(entry, tip)), None)


def _check_pull_listing(listing: Any) -> None:
    """A listing gh answered in another shape is a failed lookup (exit 4), not proof the branch was never merged."""
    if not _is_pull_listing(listing):
        raise CommandError("gh pr list answered pull requests in a shape this tool cannot read; nothing was removed")


def _is_pull_commit(pull_request: dict[str, Any], commit: str) -> bool:
    """GitHub lists a pull request's first 100 commits only, so its head is compared on its own as well."""
    listed = [item[_OID_FIELD] for item in pull_request[_COMMITS_FIELD]]

    return pull_request[_HEAD_FIELD] == commit or commit in listed


def _is_pull_listing(listing: Any) -> bool:
    return isinstance(listing, list) and all(_is_pull_record(entry) for entry in listing)


def _is_pull_record(entry: Any) -> bool:
    """True counts as an int to isinstance, so the number's type is compared exactly."""
    return (
        isinstance(entry, dict)
        and type(entry.get(_NUMBER_FIELD)) is int
        and isinstance(entry.get(_HEAD_FIELD), str)
        and isinstance(entry.get(_COMMITS_FIELD), list)
        and all(isinstance(item, dict) and isinstance(item.get(_OID_FIELD), str) for item in entry[_COMMITS_FIELD])
    )


def _read_integrated_ref(policy: WorkflowPolicy) -> str:
    """Pull requests land on GitHub, so origin's base, checked against origin just before, holds integrated work; local
    integration moves the local base."""
    if policy.mode == WorkflowMode.PULL_REQUEST:
        return REMOTE_REF_PREFIX + policy.base
    else:
        return BRANCH_REF_PREFIX + policy.base


def _list_detached_commit_problems(worktree: Path, original: Path, policy: WorkflowPolicy, tip: str) -> list[str]:
    """Ancestry is the only proof without a branch: no branch names a pull request, and a commit the HEAD moved away
    from, which only that HEAD's log or ORIG_HEAD still names, or one only a ref of this worktree's own names
    (refs/worktree/, refs/bisect/, refs/rewritten/), would go with the folder (master's decision, 2026-12-27)."""
    linked = _read_linked(worktree)
    moves = _read_head_moves(linked.git_directory)

    if any(move.commits for move in moves):
        held = _list_held_commits(worktree, linked.git_directory, moves, tip)
        outside = git(original, "rev-list", *held, "--not", _read_integrated_ref(policy)).split()

        return _describe_outside_commits(outside, policy)
    else:
        return [DETACHED_NO_REFLOG_PROBLEM.format(base=_label_base(policy))]


def _list_held_commits(worktree: Path, git_directory: Path, moves: Sequence[_HeadMove], tip: str) -> list[str]:
    logged = [commit for move in moves for commit in move.commits]
    own_refs = git(worktree, *_WORKTREE_REFS_ARGUMENTS).split()

    return list(dict.fromkeys([tip, *logged, *_read_orig_head(git_directory), *own_refs]))


def _describe_outside_commits(outside: Sequence[str], policy: WorkflowPolicy) -> list[str]:
    if outside:
        return [DETACHED_OUTSIDE_PROBLEM.format(count=len(outside), commit=outside[0][:12], base=_label_base(policy))]
    else:
        return []


def _read_head_moves(git_directory: Path) -> list[_HeadMove]:
    """The worktree's HEAD log read as Git writes it, both commits of each line, empty when there is none. Git's own
    reader may take an unreadable log or a damaged line as no entries, and its %H leaves out the commit HEAD moved from
    (review, 2026-12-27), so the file is read here and a line in another shape stops the tool."""
    path = git_directory / _HEAD_REFLOG_PATH
    text = _read_record(path, _HEAD_LOG_NAME)
    lines = text.removesuffix(LINE_END).split(LINE_END) if text else []

    return [_parse_head_move(line, path) for line in lines]


def _parse_head_move(line: bytes, path: Path) -> _HeadMove:
    match = _REFLOG_LINE.fullmatch(line)

    if match is None:
        raise CommandError(f"{_HEAD_LOG_NAME} {path} holds a line this tool cannot read, so nothing was removed")
    else:
        commits = [commit.decode(ENCODING) for commit in (match[1], match[2])]

        return _HeadMove([commit for commit in commits if not _ZERO_COMMIT.fullmatch(commit)], int(match[3]))


def _read_orig_head(git_directory: Path) -> list[str]:
    path = git_directory / _ORIG_HEAD_FILE
    text = _read_record(path, _ORIG_HEAD_FILE)
    match = _COMMIT_LINE.fullmatch(text)

    if not text:
        return []
    elif match is None:
        raise CommandError(f"{_ORIG_HEAD_FILE} {path} does not hold a commit, so nothing was removed")
    else:
        return [match[1].decode(ENCODING)]


def _label_base(policy: WorkflowPolicy) -> str:
    if policy.mode == WorkflowMode.PULL_REQUEST:
        return f"{REMOTE}/{policy.base}"
    else:
        return policy.base


def _read_remote_tip(original: Path, ref: str) -> str:
    """The commit origin has at `ref`, or "" when origin has no such ref; raises CommandError when origin cannot be
    read."""
    listed = git(original, "ls-remote", REMOTE, ref)

    return next((line.split()[0] for line in listed.splitlines() if line.split()[-1] == ref), "")


def remove(
    worktree: Path,
    original: Path,
    policy: WorkflowPolicy,
    branch: str,
    tip: str,
    abandoned: bool,
    pull_number: int | None,
) -> None:
    if abandoned:
        _copy_plans(worktree, original)
        _count_abandoned_links(worktree, original)
        _remove_worktree(worktree, original)
        print(f"Kept the branch {branch} at {tip[:12]}, since the task was abandoned.")
    elif branch:
        remote_problem = _find_remote_branch_problem(original, policy, branch, tip)
        lines = _list_restore_lines(worktree, original, branch, tip, pull_number, remote_problem)
        restore = write_restore_list(original, lines)

        print(f"Restore list: {restore}")
        _copy_plans(worktree, original)
        _apply_notes_links(worktree, original, policy)
        _remove_worktree(worktree, original)
        delete_local_branch(original, branch, tip)
        print(f"Deleted the local branch {branch}, whose last commit {tip[:12]} is integrated.")
        _offer_remote_branch_deletion(original, branch, tip, remote_problem)
    else:
        _remove_detached_worktree(worktree, original, policy, tip)


def _remove_detached_worktree(worktree: Path, original: Path, policy: WorkflowPolicy, tip: str) -> None:
    """Only the folder goes: its commits are in the base, and the restore list names the command that makes it again."""
    base = _label_base(policy)
    command = shlex.join(["git", "-C", str(original), "worktree", "add", "--detach", str(worktree), tip])
    note = DETACHED_RESTORE_NOTE.format(worktree=worktree, base=base, command=command)
    restore = write_restore_list(original, [_RESTORE_COMMENT + note])

    print(f"Restore list: {restore}")
    _copy_plans(worktree, original)
    _apply_notes_links(worktree, original, policy)
    _remove_worktree(worktree, original)
    print(DETACHED_REMOVED_NOTE.format(base=base))


def _copy_plans(worktree: Path, original: Path) -> None:
    """Plans are read and judged again right before the worktree is removed, after any remote lookup."""
    copies = _list_plan_copies(worktree, original)
    copied = [path for path in copies if _copy_plan(worktree, original, path)]

    _print_plan_note(PLAN_COPIED_NOTE, original, copied)


def _list_plan_copies(worktree: Path, original: Path) -> list[bytes]:
    """The plans the original checkout lacks; one it can no longer keep stops the removal before anything is removed.
    Git lists only the plans folder, and nothing when the worktree has none."""
    if _has_path_entry(worktree / PLANS_FOLDER_NAME):
        ignored = _select_ignored(parse_status_entries(_read_status_output(worktree, PLAN_STATUS_ARGUMENTS)))
        plans = _judge_plans(worktree, original, ignored)
        conflicts = [path for path, place in plans.items() if place == _PlanPlace.CONFLICT]

        if conflicts:
            raise NotReadyError([_describe_plan_conflicts(conflicts)])
        else:
            return [path for path, place in plans.items() if place == _PlanPlace.COPY]
    else:
        return []


def _copy_plan(worktree: Path, original: Path, path: bytes) -> bool:
    """True when it wrote a new copy, False when an equal file filled the place meanwhile."""
    try:
        return _write_plan_copy(worktree, original, os.fsdecode(path))
    except (OSError, RuntimeError) as error:
        detail = getattr(error, "strerror", None) or type(error).__name__

        raise CommandError(
            f"could not copy the plan file {_quote_path(path)} into {original} ({detail}), so nothing was removed"
        ) from error


def _write_plan_copy(worktree: Path, original: Path, name: str) -> bool:
    """The plan is opened without following a link and checked again, and each folder on the way is made and checked
    one at a time from the top, since either may have changed since the check: a folder made past a link put there
    meanwhile would land outside the original checkout."""
    source = worktree / name
    target = original / name

    with open(source, "rb", opener=_open_record) as opened:
        _check_plan_source(opened.fileno(), worktree, name)
        _make_plan_folders(original, worktree, name)
        if _write_new_copy(opened, target):
            shutil.copystat(source, target, follow_symlinks=False)
            return True
        else:
            _check_equal_copy(worktree, original, name)
            return False


def _write_new_copy(opened: BinaryIO, target: Path) -> bool:
    """False when the place filled after the check: O_EXCL never replaces a file there, and O_NOFOLLOW never writes
    through a link put there."""
    try:
        descriptor = os.open(target, PLAN_COPY_FLAGS, PLAN_COPY_MODE)
    except FileExistsError:
        return False
    else:
        _fill_new_copy(descriptor, opened, target)
        return True


def _fill_new_copy(descriptor: int, opened: BinaryIO, target: Path) -> None:
    """A copy cut short, by an error or an interrupt, is removed, so it never reads as the plan's version later."""
    try:
        with open(descriptor, "wb") as copy:
            shutil.copyfileobj(opened, copy)
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def _print_plan_note(note: str, original: Path, plans: Sequence[bytes]) -> None:
    if plans:
        print(note.format(original=original, plans=show_paths(plans)))


def _describe_plan_conflicts(conflicts: Sequence[bytes]) -> str:
    return f"{PLAN_CONFLICT_PROBLEM}: {show_paths(conflicts)}. {PLAN_CONFLICT_ADVICE}"


def _make_plan_conflict(path: bytes) -> NotReadyError:
    return NotReadyError([_describe_plan_conflicts([path])])


def _preview_notes_links(worktree: Path, original: Path, policy: WorkflowPolicy, copies: Sequence[bytes]) -> None:
    """Auxiliary, like _apply_notes_links; the plans it is about to copy count as held, as they will be."""
    try:
        held = _list_base_paths(original, policy) | _list_copied_paths(copies)
        is_held = functools.partial(_is_held_path, original, worktree, held)
        change = preview_links_to_original(worktree, original, is_held)
    except _NOTES_LINK_ERRORS as error:
        print(_NOTES_LINKS_WARNING.format(error=error))
    else:
        _print_notes_preview(change)


def _apply_notes_links(worktree: Path, original: Path, policy: WorkflowPolicy) -> None:
    """Auxiliary: the merge is proved, so a failure here only warns, and the links can be pointed later by hand."""
    try:
        held = _list_base_paths(original, policy)
        is_held = functools.partial(_is_held_path, original, worktree, held)
        change = point_links_to_original(worktree, original, is_held)
    except _NOTES_LINK_ERRORS as error:
        print(_NOTES_LINKS_WARNING.format(error=error))
    else:
        _print_notes_applied(change)


def _print_notes_preview(change: NotesChange) -> None:
    if change.files or change.failed:
        print(describe_change(change, False))


def _print_notes_applied(change: NotesChange) -> None:
    if change.files or change.failed:
        print(describe_change(change, True))


def _count_abandoned_links(worktree: Path, original: Path) -> None:
    """Auxiliary, like _apply_notes_links: nothing of an abandoned task is integrated, so every link stays, and the
    hand tool, which cannot tell an abandoned worktree from a merged one, is not offered."""
    try:
        change = count_worktree_links(worktree, original)
    except _NOTES_LINK_ERRORS as error:
        print(_ABANDONED_LINKS_WARNING.format(error=error))
    else:
        if change.files:
            files = show_paths([os.fsencode(item.path) for item in change.files])

            print(_ABANDONED_LINKS_NOTE.format(count=change.count_left(), files=files))
        if change.failed:
            failed = show_paths([os.fsencode(path) for path in change.failed])

            print(_ABANDONED_LINKS_WARNING.format(error=f"could not read {failed}"))


def _list_base_paths(original: Path, policy: WorkflowPolicy) -> frozenset[str]:
    """Every file and folder the base that proved the merge holds, as paths from the repository's top."""
    output = _read_git_output(original, *_BASE_TREE_ARGUMENTS, _read_integrated_ref(policy))
    files = [os.fsdecode(name) for name in output.split(ENTRY_SEPARATOR) if name]
    folders = {parent.as_posix() for name in files for parent in Path(name).parents if parent.parts}

    return frozenset([*files, *folders])


def _is_held_path(original: Path, worktree: Path, held: frozenset[str], inner_path: str) -> bool:
    """A file on disk counts only when neither the way to it nor its target runs through the worktree, which is about
    to go."""
    path = original / inner_path
    resolved_worktree = worktree.resolve()

    return inner_path in held or (
        path.exists()
        and _is_outside_folder(path, original, resolved_worktree)
        and not path.resolve().is_relative_to(resolved_worktree)
    )


def _list_copied_paths(copies: Sequence[bytes]) -> frozenset[str]:
    names = [os.fsdecode(path).rstrip(ROOT_ANCHOR) for path in copies]

    return frozenset([*names, *(parent.as_posix() for name in names for parent in Path(name).parents if parent.parts)])


def _remove_worktree(worktree: Path, original: Path) -> None:
    git(original, "worktree", "remove", str(worktree))
    print(f"Removed the worktree {worktree}.")


def _list_restore_lines(
    worktree: Path,
    original: Path,
    branch: str,
    tip: str,
    pull_number: int | None,
    remote_problem: str | None,
) -> list[str]:
    """The line form branch_sweep.py writes, so one restore list serves both; the remote line, after a comment naming
    the deletion command this tool leaves to the session, is written only for a remote branch that command may delete,
    and otherwise why it stays. Ignored files the checks let go are not kept, since they are made again, listed as
    disposable, or copied to the original checkout as plans."""
    git_command = ["git", "-C", str(original)]
    add_worktree = [[*git_command, "worktree", "add", str(worktree), branch]]
    local = format_restore_line(RestoreSide.LOCAL, branch, tip, _RESTORE_KIND, pull_number, git_command, add_worktree)
    remote = format_restore_line(RestoreSide.REMOTE, branch, tip, _RESTORE_KIND, pull_number, git_command)
    lines = [f"{_RESTORE_COMMENT}Worktree cleanup is about to remove {worktree} and its branch {branch} in {original}.", local]

    if remote_problem is None:
        command = _format_remote_deletion(original, branch, tip)
        note = REMOTE_RESTORE_NOTE.format(branch=branch, remote=REMOTE, command=command)

        return [*lines, _RESTORE_COMMENT + note, remote]
    else:
        return [*lines, _RESTORE_COMMENT + remote_problem]


def _find_remote_branch_problem(original: Path, policy: WorkflowPolicy, branch: str, tip: str) -> str | None:
    """Why no command to delete the remote branch is offered, or None when one is: it must still point at the
    integrated commit, and where the proof read the local base, origin's base must hold that commit too, since a base
    not yet pushed leaves the remote branch the only copy of its commits off this computer (review, 2026-12-08).
    Decided once before the restore list is written, so the list and the command offered agree."""
    try:
        remote_tip = _read_remote_tip(original, BRANCH_REF_PREFIX + branch)

        if remote_tip == tip:
            return _find_unpushed_base_problem(original, policy, branch, tip)
        elif remote_tip:
            return f"Kept {branch} on {REMOTE}: it points at {remote_tip[:12]}, not the integrated commit."
        else:
            return f"{branch} is not on {REMOTE}."
    except CommandError as error:
        detail = " ".join(str(error).split())

        return f"{branch} on {REMOTE} could not be checked ({detail}), so it is left as it is."


def _find_unpushed_base_problem(original: Path, policy: WorkflowPolicy, branch: str, tip: str) -> str | None:
    """A pull-request repository's proof already read origin's base, checked against origin just before."""
    if policy.mode == WorkflowMode.PULL_REQUEST or _is_on_remote_base(original, policy.base, tip):
        return None
    else:
        return f"Kept {branch} on {REMOTE}: {REMOTE}'s {policy.base} does not hold {tip[:12]} yet, so that branch may be the only copy of its commits off this computer."


def _is_on_remote_base(original: Path, base: str, tip: str) -> bool:
    """Origin's base as origin has it now; a commit this computer lacks cannot be shown to hold the tip."""
    base_tip = _read_remote_tip(original, BRANCH_REF_PREFIX + base)

    return bool(base_tip) and _has_commit(original, base_tip) and is_ancestor_checked(original, tip, base_tip)


def _has_commit(original: Path, commit: str) -> bool:
    return run_command(["git", "-C", str(original), "cat-file", "-e", commit + _COMMIT_TYPE_SUFFIX]).returncode == 0


def _offer_remote_branch_deletion(original: Path, branch: str, tip: str, problem: str | None) -> None:
    """The remote branch stays: deleting a branch on the remote is asked about when run by hand, so this tool only
    names the command, whose lease deletes it only while it still points at the integrated commit (master's request,
    2026-12-27, after the user's 2026-12-06 decision that deletions keep asking)."""
    if problem is None:
        command = _format_remote_deletion(original, branch, tip)

        print(REMOTE_DELETION_NOTE.format(branch=branch, remote=REMOTE, command=command))
    else:
        print(problem)


def _format_remote_deletion(original: Path, branch: str, tip: str) -> str:
    ref = BRANCH_REF_PREFIX + branch

    return shlex.join(["git", "-C", str(original), "push", f"--force-with-lease={ref}:{tip}", REMOTE, f":{ref}"])


def _list_detached_use_problems(worktree: Path) -> list[str]:
    linked = _read_linked(worktree)

    return [*_list_operation_problems(linked.git_directory), *_list_owner_problems(linked)]


def _read_linked(worktree: Path) -> LinkedWorktree:
    """The worktree's own Git folder; the original checkout was refused before, so a worktree is always found."""
    linked = find_linked_worktree(worktree)

    if linked is None:
        raise CommandError(f"{worktree} is not a linked worktree, so nothing was removed")
    else:
        return linked


def _list_operation_problems(git_directory: Path) -> list[str]:
    found = [name for name in _OPERATION_ENTRIES if _has_git_entry(git_directory / name)]

    if found:
        return [DETACHED_OPERATION_PROBLEM.format(entries=", ".join(found))]
    else:
        return []


def _list_owner_problems(linked: LinkedWorktree) -> list[str]:
    """The owner keeps the folder while it may still run, as the worktree guard keeps an open session's folder; the
    calling session may remove its own. A folder nobody claimed yet, as a tool or a session before its first write
    leaves it, waits an hour after its HEAD last moved, as branch_sweep.py waits an hour on a branch without commits of
    its own. A record that cannot be read is a failed lookup (exit 4), as elsewhere in this tool."""
    try:
        owner = read_owner(linked)

        if owner is None:
            return _list_recent_move_problems(linked.git_directory)
        elif _is_calling_session(owner.owner) or read_owner_state(owner) == OwnerState.GONE:
            return []
        else:
            return [DETACHED_OWNER_PROBLEM.format(owner=owner.describe())]
    except OwnerFileError as error:
        raise CommandError(f"could not read who owns {linked.root} ({error}), so nothing was removed") from error


def _list_recent_move_problems(git_directory: Path) -> list[str]:
    moves = _read_head_moves(git_directory)

    if moves and time.time() - max(move.moved_at for move in moves) < _UNOWNED_QUIET_SECONDS:
        return [DETACHED_RECENT_PROBLEM]
    else:
        return []


def _is_calling_session(owner: SessionIdentity) -> bool:
    identity = read_current_identity()

    return identity is not None and owner.is_same(identity)


def _check_plan_source(descriptor: int, worktree: Path, name: str) -> None:
    if not (stat.S_ISREG(os.fstat(descriptor).st_mode) and _is_unlinked_file(worktree, name)):
        raise _make_plan_conflict(os.fsencode(name))


def _make_plan_folders(original: Path, worktree: Path, name: str) -> None:
    for folder in _list_plan_folders(original, name):
        _make_folder_if_missing(folder)
        _check_real_plan_folder(folder, worktree, name)


def _make_folder_if_missing(folder: Path) -> None:
    """One folder at a time: mkdir never follows a link at the folder's own place, which then counts as existing."""
    try:
        folder.mkdir()
    except FileExistsError:
        pass


def _check_real_plan_folder(folder: Path, worktree: Path, name: str) -> None:
    if not _is_real_folder(folder, worktree):
        raise _make_plan_conflict(os.fsencode(name))


def _check_equal_copy(worktree: Path, original: Path, name: str) -> None:
    """A place that filled after the check passes only when it holds the plan's bytes, unlinked, outside the
    worktree."""
    path = os.fsencode(name)

    if not _is_original_copy(worktree, original, path):
        raise _make_plan_conflict(path)


def check_repository_environment() -> None:
    """Git reads these before `-C`, so its answers about the worktree would come from another repository or index.

    Two more than has_git_location_variable names, since another index or common folder changes the status and
    branches this tool judges.
    """
    names = [name for name in REPOSITORY_VARIABLES if name in os.environ]

    if names:
        raise NotReadyError([f"the environment points Git at another repository or index ({', '.join(names)})"])


def check_linked_worktree(worktree: Path) -> None:
    if find_repository_root(worktree) != worktree:
        raise NotReadyError([f"{worktree} is not the top folder of a Git worktree"])
    elif is_original_checkout(worktree):
        raise NotReadyError([f"{worktree} is the original checkout, not a task's worktree"])


def parse_status_entries(output: bytes) -> list[tuple[bytes, bytes]]:
    """Status and path pairs from `git status --porcelain -z`, skipping the source path a rename or copy adds."""
    fields = output.split(ENTRY_SEPARATOR)
    entries = []
    index = 0

    while index < len(fields):
        field = fields[index]
        status = field[: STATUS_PATH_START - 1]

        if field:
            entries.append((status, field[STATUS_PATH_START:]))
        index += 2 if RENAMED_STATUS_LETTERS & set(status) else 1
    return entries


def show_paths(paths: Sequence[bytes]) -> str:
    """Each name quoted with its escapes, so a backslash, a line break, and an unreadable byte stay distinguishable."""
    return _join_shown([_quote_path(path) for path in paths])


def _show_kept_files(worktree: Path, kept: Sequence[bytes]) -> str:
    """Kept files under the paths Git's ignore rules matched, which is what a cleanupIgnored line or a move names, so
    a folder of test results shows once with its count rather than as five of its file names. Only the message
    depends on it, so a listing that fails shows every name instead of stopping the cleanup."""
    try:
        return _show_grouped(_list_matched_paths(worktree), kept)
    except CommandError:
        return show_paths(kept)


def _list_matched_paths(worktree: Path) -> list[bytes]:
    """Git shows a folder an ignore rule matches without its contents, and every other ignored file by itself."""
    return _select_ignored(parse_status_entries(_read_status_output(worktree, MATCHED_STATUS_ARGUMENTS)))


def _show_grouped(matched: Sequence[bytes], kept: Sequence[bytes]) -> str:
    """A name the listing missed, such as one made between the two listings, still shows by itself."""
    groups = [[name for name in kept if _is_within(name, path)] for path in matched]
    grouped = {name for group in groups for name in group}
    labels = [
        *(_label_group(path, group) for path, group in zip(matched, groups) if group),
        *(_quote_path(name) for name in kept if name not in grouped),
    ]

    return _join_shown(labels)


def _label_group(matched: bytes, group: Sequence[bytes]) -> str:
    """A single kept file shows by its own name; a folder counts only the files in it that keep the worktree."""
    if len(group) == 1:
        return _quote_path(group[0])
    else:
        return f"{_quote_path(matched)} ({len(group)} files)"


def _join_shown(labels: Sequence[str]) -> str:
    shown = ", ".join(labels[:MAX_SHOWN_PATHS])

    return f"{shown} and {len(labels) - MAX_SHOWN_PATHS} more" if len(labels) > MAX_SHOWN_PATHS else shown


def _quote_path(path: bytes) -> str:
    return repr(os.fsdecode(path))


def _select_ignored(entries: Sequence[tuple[bytes, bytes]]) -> list[bytes]:
    return [path for status, path in entries if status == IGNORED_STATUS]


def _read_status_output(worktree: Path, arguments: Sequence[str]) -> bytes:
    """`git status` as folder_owner.has_uncommitted_changes runs it: a plain one may rewrite the index and start a file
    monitor or filter program, and --check promises to change nothing (review, 2026-12-05)."""
    location = ["git", "-C", str(worktree)]
    quiet = ["-c", "core.fsmonitor=false", "--no-optional-locks", *list_filter_off_options(location)]

    return _read_git_output(worktree, *quiet, *arguments)


def _read_git_output(worktree: Path, *arguments: str) -> bytes:
    """Raw bytes, so a file name reaches the comparison unchanged and a first entry keeps its leading space."""
    result = run_binary_command(["git", "-C", str(worktree), *arguments])

    if result.returncode == 0:
        return result.stdout
    else:
        error = result.stderr.decode(ENCODING, DISPLAY_ERRORS).strip()

        raise CommandError(f"`git {' '.join(arguments)}` failed in {worktree}: {error}")


def _list_vouched_paths(worktree: Path, patterns: Sequence[str]) -> set[bytes]:
    """The untracked paths Git matches to cleanupIgnored; without a pattern Git would refuse to list any."""
    if patterns:
        excludes = [f"--exclude={_anchor_pattern(pattern)}" for pattern in patterns]
        output = _read_git_output(worktree, *VOUCHED_ARGUMENTS, *excludes)

        return set(output.split(ENTRY_SEPARATOR)) - {b""}
    else:
        return set()


def _list_included_copies(worktree: Path, original: Path, ignored: Sequence[bytes]) -> set[bytes]:
    """Ignored files the original checkout's .worktreeinclude names that still equal its file at the same path.

    Claude Code and Orca copy the ignored files it names from the original checkout into each new worktree
    (code.claude.com/docs/en/worktrees and Orca's worktree creation, read 2026-12-02), so an unchanged copy holds
    nothing the original lacks. Git matches the patterns with the .gitignore grammar; whatever it matches still has
    to equal the original's file, so a copy that changed, or whose original is gone, keeps the worktree. A write
    after the comparison, which runs just before the removal, is not seen.
    """
    include_file = original / WORKTREE_INCLUDE_FILE

    if include_file.is_file():
        output = _read_git_output(worktree, *VOUCHED_ARGUMENTS, f"--exclude-from={include_file}")
        included = set(output.split(ENTRY_SEPARATOR)) & set(ignored)

        return {path for path in included if _is_original_copy(worktree, original, path)}
    else:
        return set()


def _is_original_copy(worktree: Path, original: Path, path: bytes) -> bool:
    """Both are ordinary files reached without a link and equal byte for byte, and the original's lies outside the
    worktree, which Claude Code nests in the original checkout: otherwise the file compared against could be one
    the removal deletes too."""
    name = os.fsdecode(path)
    source = original / name

    try:
        return (
            _is_unlinked_file(worktree, name)
            and _is_unlinked_file(original, name)
            and _is_outside_folder(source, original, worktree)
            and filecmp.cmp(worktree / name, source, shallow=False)
        )
    except (OSError, RuntimeError):
        return False


def _judge_plans(worktree: Path, original: Path, ignored: Sequence[bytes]) -> dict[bytes, _PlanPlace]:
    """Plans are the ignored files under the worktree's top claude-plans folder, each of which Git lists by itself
    here; a folder entry is one Git did not look inside, so it is no plan and keeps the worktree."""
    plans = [path for path in ignored if _is_plan_path(path)]

    return {path: _judge_plan(worktree, original, path) for path in plans}


def _judge_plan(worktree: Path, original: Path, path: bytes) -> _PlanPlace:
    """Git is asked only about a place reached without a link, since it refuses a path beyond one; a place that
    cannot be read counts as one the plan cannot go to."""
    name = os.fsdecode(path)

    try:
        if _is_plan_place(worktree, original, name) and _is_ignored_place(original, name):
            return _compare_plan_place(worktree, original, name)
        else:
            return _PlanPlace.CONFLICT
    except (OSError, RuntimeError):
        return _PlanPlace.CONFLICT


def _compare_plan_place(worktree: Path, original: Path, name: str) -> _PlanPlace:
    target = original / name

    if _has_path_entry(target):
        return _PlanPlace.EQUAL if _is_original_copy(worktree, original, os.fsencode(name)) else _PlanPlace.CONFLICT
    else:
        return _PlanPlace.COPY


def _is_ignored_place(original: Path, name: str) -> bool:
    """Git in the original checkout ignores the place and does not track it, so a copy there is never committed."""
    result = run_binary_command(["git", "-C", str(original), *CHECK_IGNORE_ARGUMENTS, name])

    if result.returncode in (CHECK_IGNORE_IGNORED, CHECK_IGNORE_NOT_IGNORED):
        return result.returncode == CHECK_IGNORE_IGNORED
    else:
        error = result.stderr.decode(ENCODING, DISPLAY_ERRORS).strip()

        raise CommandError(f"Git could not tell whether it ignores {name!r} in {original}: {error}")


def _is_plan_place(worktree: Path, original: Path, name: str) -> bool:
    """The plan is a readable ordinary file reached without a link, and the folders on the way to its place in the
    original checkout are real folders other than the worktree, which Claude Code nests in the original checkout."""
    return (
        _is_unlinked_file(worktree, name)
        and _is_readable_file(worktree / name)
        and _are_real_plan_folders(original, worktree, name)
    )


def _is_readable_file(path: Path) -> bool:
    with open(path, "rb", opener=_open_record) as opened:
        return stat.S_ISREG(os.fstat(opened.fileno()).st_mode)


def _are_real_plan_folders(original: Path, worktree: Path, name: str) -> bool:
    """Folders not made yet are made by the copy, so only those that exist are judged."""
    existing = itertools.takewhile(_has_path_entry, _list_plan_folders(original, name))

    return all(_is_real_folder(folder, worktree) for folder in existing)


def _list_plan_folders(original: Path, name: str) -> list[Path]:
    """The folders on the way to the plan's place in the original checkout, from the top."""
    return [original / parent for parent in reversed(list(Path(name).parents)[:-1])]


def _has_git_entry(path: Path) -> bool:
    """An entry in a worktree's Git folder that cannot be checked is a failed lookup (exit 4), not an absent one."""
    try:
        return _has_path_entry(path)
    except OSError as error:
        raise CommandError(f"could not check {path} ({error.strerror}), so nothing was removed") from error


def _has_path_entry(path: Path) -> bool:
    """Only a missing entry means the place is free; os.path.lexists would also read a folder it may not search, or a
    failing disk, as nothing there."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    else:
        return True


def _is_real_folder(folder: Path, worktree: Path) -> bool:
    return stat.S_ISDIR(folder.lstat().st_mode) and not folder.samefile(worktree)


def _is_plan_path(path: bytes) -> bool:
    return path.startswith(PLANS_FOLDER + FOLDER_ENTRY_SUFFIX) and not path.endswith(FOLDER_ENTRY_SUFFIX)


def _list_disposable_files(worktree: Path, ignored: Sequence[bytes]) -> set[bytes]:
    """Ignored files whose bytes still hash to a value the program that made them listed for their path.

    The list's path is joined here rather than asked of `git rev-parse --git-path`, whose absolute form follows a link
    in the list's place to wherever it points.
    """
    git_folder = Path(os.fsdecode(_read_git_output(worktree, *GIT_FOLDER_QUERY).rstrip(LINE_END)))
    record = git_folder / DISPOSABLE_RECORD_FILE
    fingerprints = _read_fingerprints(record)

    return {path for path in ignored if _is_unchanged_output(worktree, path, fingerprints.get(path, set()))}


def _read_fingerprints(record: Path) -> dict[bytes, set[str]]:
    """Listed hashes by path; a line in another shape, such as one sha256sum escapes, vouches for nothing."""
    lines = _read_record(record, RECORD_NAME).split(LINE_END)
    fingerprints: dict[bytes, set[str]] = {}

    for match in filter(None, map(DISPOSABLE_RECORD_LINE.fullmatch, lines)):
        fingerprints.setdefault(match[2], set()).add(match[1].decode(ENCODING))
    return fingerprints


def _read_record(record: Path, name: str) -> bytes:
    """Opened without following a link and without waiting on a pipe, and read only as an ordinary file with one
    name, so a record shared with another Git folder vouches for nothing here; a missing record reads as empty."""
    try:
        with open(record, "rb", opener=_open_record) as opened:
            _check_single_name_file(opened.fileno(), record, name)
            return opened.read()
    except FileNotFoundError:
        return b""
    except OSError as error:
        raise CommandError(f"could not read {name} {record}: {error}") from error


def _check_single_name_file(descriptor: int, record: Path, name: str) -> None:
    details = os.fstat(descriptor)

    if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
        raise CommandError(f"{name} {record} is not an ordinary file with one name")


def _open_record(path: str, flags: int) -> int:
    return os.open(path, flags | RECORD_OPEN_FLAGS)


def _is_unchanged_output(worktree: Path, path: bytes, fingerprints: set[str]) -> bool:
    name = os.fsdecode(path)

    try:
        return bool(fingerprints) and _is_unlinked_file(worktree, name) and _hash_file(worktree / name) in fingerprints
    except (OSError, RuntimeError):
        return False


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()

    with path.open("rb") as opened:
        for block in iter(functools.partial(opened.read, HASH_BLOCK_SIZE), b""):
            digest.update(block)
    return digest.hexdigest()


def _is_outside_folder(path: Path, root: Path, folder: Path) -> bool:
    """Folders are compared as files, not as text: a case-insensitive file system reaches the worktree through a
    path whose letter case differs from its name."""
    parents = itertools.takewhile(lambda parent: parent != root, path.parents)

    return not any(parent.samefile(folder) for parent in parents)


def _is_unlinked_file(root: Path, name: str) -> bool:
    """Path.resolve raises RuntimeError on a link loop before Python 3.13."""
    path = root / name

    return path.resolve(strict=True) == root.resolve() / name and stat.S_ISREG(path.lstat().st_mode)


def _list_tagged_caches(worktree: Path, ignored: Sequence[bytes]) -> list[bytes]:
    """The specification marks a folder's whole tree as rebuildable; only an ignored tag counts, so one Git tracks
    cannot vouch for files beside it."""
    tags = [path for path in ignored if os.path.basename(path) == CACHE_TAG_NAME]

    return [os.path.dirname(tag) for tag in tags if is_cache_tag(worktree / os.fsdecode(tag))]


def _list_nested_repositories(worktree: Path) -> list[bytes]:
    """Folders below the top holding a `.git` folder, file, or link, or entries named like a bare repository's.

    Git lists a bare repository as plain files and skips a `.git` inside a folder it tracks, so its status cannot
    show them all. The names alone decide, so a folder that only looks like a repository also keeps the worktree.
    Links are not followed, since removing a link leaves its target. Every error stops the search: os.walk would
    treat a folder whose kind cannot be read as a file and skip what is inside it.
    """
    root = os.fsencode(worktree)
    repositories = []
    pending = [root]

    try:
        while pending:
            folder = pending.pop()
            entries = _list_folder_entries(folder)
            names = {entry.name for entry in entries}

            if folder != root and (REPOSITORY_ENTRY in names or names.issuperset(BARE_REPOSITORY_ENTRIES)):
                repositories.append(os.path.relpath(folder, root))
            else:
                pending.extend(entry.path for entry in entries if entry.is_dir(follow_symlinks=False))
    except OSError as error:
        raise CommandError(f"could not look through {worktree} for repositories inside it: {error}") from error
    else:
        return repositories


def _list_folder_entries(folder: bytes) -> list[os.DirEntry[bytes]]:
    with os.scandir(folder) as entries:
        return list(entries)


def _anchor_pattern(pattern: str) -> str:
    """Git matches a pattern whose only slash is a trailing one at any depth; this list reads each from the root."""
    return pattern if pattern.startswith(ROOT_ANCHOR) else ROOT_ANCHOR + pattern


def _is_vouched(path: bytes, vouched: set[bytes]) -> bool:
    """A folder entry is one Git did not look inside, so no pattern vouches for it."""
    return not path.endswith(FOLDER_ENTRY_SUFFIX) and path in vouched


def _is_inside_any(path: bytes, folders: Sequence[bytes]) -> bool:
    return any(path.startswith(folder + FOLDER_ENTRY_SUFFIX) for folder in folders)


def _is_within(path: bytes, matched: bytes) -> bool:
    """Git ends a folder entry with a slash, so a file whose name only starts like a matched file stays apart."""
    return path == matched or (matched.endswith(FOLDER_ENTRY_SUFFIX) and path.startswith(matched))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
