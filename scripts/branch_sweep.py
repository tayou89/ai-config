#!/usr/bin/env python3
"""Delete branches no session uses once their work is merged, after each guarded merge or on request.

pr-merge.py runs it with --after-merge after every merge; by hand it deletes only what a saved preview listed, so the
user sees each branch before it goes:

    python3 ~/.claude/scripts/branch_sweep.py --save-preview <file>   # deletes no branch; refreshes the remote-tracking
                                                                      # copies and the list of when it saw each branch
    python3 ~/.claude/scripts/branch_sweep.py --apply --from-preview <file> [--remote]

A branch is kept when it is the base, a worktree has it checked out or is rebasing or bisecting it, a detached worktree
whose owner session is open or unknown sits on its tip, an open pull request has it as its head or base, or a desktop
app session that is not archived names it. Of the rest, it deletes a branch whose own commits all sit in the heads of
pull requests merged into the base, which finds squash-merged branches and those GitHub's update-branch moved past,
and a branch with no commits of its own once the sweep has seen it at the same tip for an hour, since the app makes a
branch and its worktree together while other tools make the branch first. A merged branch whose name no merged pull
request used waits the same hour, since a session may have just made it at a merged head. It deletes with
`git branch -D` (integration_commands.delete_local_branch). Before deleting it writes each name, tip, and restore
command to branch-sweep/ in the repository's Git folder; the desktop app opens a session whose branch is gone in the
original checkout, so restore a branch before reopening its session.

After a merge, pr-merge.py names the pull request it merged, and the sweep deletes that pull request's head branch on
GitHub, as GitHub's own automatic deletion does, whatever that repository setting says (user decision, 2026-12-06). It
keeps a branch from another repository, one that moved after the merge, and one an open pull request uses, and lists
it for restoring first. --remote also deletes the other merged branches on GitHub, each with a lease on its tip, only
when the user asks.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from folder_owner import LinkedWorktree, OwnerFileError, OwnerState, find_linked_worktree, read_owner, read_owner_state
from integration_commands import (
    BRANCH_REF_PREFIX,
    EXIT_COMMAND_FAILED,
    EXIT_DONE,
    EXIT_LOCK_TIMEOUT,
    EXIT_NO_POLICY,
    PULL_HEAD_REF,
    REMOTE,
    REMOTE_REF_PREFIX,
    CommandError,
    announce_wait,
    delete_local_branch,
    git,
    is_ancestor,
    read_json,
    run_command,
)
from integration_lock import DEFAULT_WAIT_SECONDS, LockTimeoutError, hold_integration_lock
from session_lineage import SessionRecordError, list_open_session_branches
from workflow_policy import (
    RESTORE_FOLDER,
    PolicyError,
    RestoreSide,
    WorkflowMode,
    format_restore_line,
    read_committed_policy,
    read_common_git_directory,
    read_original_checkout,
    read_original_policy,
    write_restore_list,
)

_IDLE_SECONDS = 3600.0
_SEEN_FILE = "seen.json"
_IN_USE_FILES = ("rebase-merge/head-name", "rebase-apply/head-name", "BISECT_START")
_UPDATE_REFS_FILE = "rebase-merge/update-refs"
_SEARCH_LIMIT = 1000
_FULL_LIST_LIMIT = 100000
_SEARCH_MARGIN_SECONDS = 86400.0
_RECORD_RETRY_SECONDS = 1.0
_SEARCH_DAY_FORMAT = "%Y-%m-%d"
_PULL_FIELDS = "number,headRefName,headRefOid"
_OPEN_FIELDS = "headRefName,baseRefName"
_MERGED_HEAD_FIELDS = "number,state,baseRefName,headRefName,headRefOid,isCrossRepository"
_FIELD_SEPARATOR = ","
_FIELD_TYPES: dict[str, type] = {
    "number": int,
    "state": str,
    "baseRefName": str,
    "headRefName": str,
    "headRefOid": str,
    "isCrossRepository": bool,
}
_MERGED_STATE = "MERGED"
_WORKTREE_PREFIX = "worktree "
_HEAD_PREFIX = "HEAD "
_BRANCH_PREFIX = "branch "
_REMOTE_HEAD = "HEAD"
_REF_FORMAT = "%(refname:lstrip={depth}) %(objectname)"
_LOCAL_DEPTH = 2
_REMOTE_DEPTH = 3
_REFLOG_TIME_START = "@{"
_REFLOG_TIME_END = "}"
_PREVIEW_FORMAT = 1
_FORMAT_KEY = "format"
_BRANCHES_KEY = "branches"
_PREVIEW_ROW_KEYS = ("side", "name", "tip", "kind")
_REF_FIELD_SEPARATOR = " "
_FETCH_PRUNE = ("fetch", "--quiet", "--prune", REMOTE)
_SEEN_FORMAT = 1
_ENCODING = "utf-8"
_REJECTED_MARK = "!"
_MERGED_REASON = "its commits are in merged pull requests"
_UNMERGED_REASON = "has commits no merged pull request holds"
_UNTIMED_EMPTY_REASON = "has no commits of its own, and the sweep cannot tell when a GitHub branch last moved"
_IDLE_EMPTY_REASON = "has no commits of its own and has sat at this tip for an hour"
_RECENT_EMPTY_REASON = "has no commits of its own but has sat at this tip for less than an hour"
_RECENT_MERGED_REASON = "its commits are merged under another branch's name, and it sat at this tip under an hour"
_OPEN_BASE_REASON = "an open pull request's base"
_OPEN_HEAD_REASON = "an open pull request's head"
_MERGED_HEAD_REASON = "the head of the pull request the merge tool just merged"


class _BranchKind(str, Enum):
    KEPT = "kept"
    EMPTY = "empty"
    MERGED = "merged"


@dataclass(frozen=True)
class _MergedPull:
    number: int
    head_branch: str
    head_commit: str


@dataclass(frozen=True)
class _WorktreeEntry:
    path: Path
    head: str
    branch: str | None


@dataclass(frozen=True)
class _BranchVerdict:
    side: RestoreSide
    name: str
    tip: str
    kind: _BranchKind
    reason: str
    pull_number: int | None


@dataclass(frozen=True)
class _SweepInputs:
    side: RestoreSide
    tips: dict[str, str]
    kept: dict[str, str]
    own_commits: dict[str, tuple[str, ...]]
    merged_commits: frozenset[str]
    pulls: tuple[_MergedPull, ...]
    idle_seconds: dict[str, float]


@dataclass(frozen=True)
class _SideBranches:
    side: RestoreSide
    tips: dict[str, str]
    own_commits: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class _SweepOptions:
    root: Path
    apply: bool
    remote: bool
    save_preview: Path | None
    from_preview: Path | None
    lock_wait: float
    merged_pull: int | None


def main(arguments: Sequence[str]) -> int:
    options = _parse_options(arguments)

    try:
        if options.apply:
            with hold_integration_lock(read_common_git_directory(options.root), options.lock_wait, announce_wait):
                _sweep(options)
        else:
            _sweep(options)
        return EXIT_DONE
    except PolicyError as error:
        print(f"Not swept: {error}", file=sys.stderr)
        return EXIT_NO_POLICY
    except SessionRecordError as error:
        print(f"Not swept: {error}; until it reads, the sweep cannot tell which branch it names", file=sys.stderr)
        return EXIT_COMMAND_FAILED
    except (CommandError, OwnerFileError, OSError, ValueError, KeyError) as error:
        print(f"Stopped before deleting anything more: {error}", file=sys.stderr)
        return EXIT_COMMAND_FAILED
    except LockTimeoutError as error:
        print(f"Not swept: {error}", file=sys.stderr)
        return EXIT_LOCK_TIMEOUT


def _parse_options(arguments: Sequence[str]) -> _SweepOptions:
    parser = argparse.ArgumentParser(description="Delete merged and idle empty branches that no session uses.")

    parser.add_argument("--apply", action="store_true", help="delete what a saved preview listed")
    parser.add_argument("--remote", action="store_true", help="also merged branches on GitHub, each with a lease")
    parser.add_argument("--save-preview", type=Path, help="write the preview's list to this file")
    parser.add_argument("--from-preview", type=Path, help="with --apply, the preview --save-preview wrote")
    parser.add_argument("--after-merge", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--lock-wait", type=float, help=argparse.SUPPRESS)
    parser.add_argument("--merged-pull", type=int, help=argparse.SUPPRESS)
    parsed = parser.parse_args(arguments)

    _check_options(parser, parsed)
    return _SweepOptions(
        root=Path.cwd().resolve(),
        apply=parsed.apply or parsed.after_merge,
        remote=parsed.remote,
        save_preview=parsed.save_preview,
        from_preview=parsed.from_preview,
        lock_wait=parsed.lock_wait if parsed.lock_wait is not None else DEFAULT_WAIT_SECONDS,
        merged_pull=parsed.merged_pull,
    )


def _check_options(parser: argparse.ArgumentParser, parsed: argparse.Namespace) -> None:
    """--after-merge is pr-merge.py's own run, passing its lock wait and the pull request it merged; every other
    deletion needs a saved preview."""
    if parsed.apply and parsed.from_preview is None:
        parser.error("--apply deletes only a saved preview's list: run --save-preview <file> first and show it")
    elif parsed.from_preview is not None and not parsed.apply:
        parser.error("--from-preview needs --apply")
    elif parsed.after_merge and (parsed.apply or parsed.remote or parsed.save_preview is not None):
        parser.error("--after-merge is the merge tool's own run and takes only --lock-wait and --merged-pull")
    elif parsed.after_merge and parsed.lock_wait is None:
        parser.error("--after-merge needs --lock-wait")
    elif parsed.merged_pull is not None and not parsed.after_merge:
        parser.error("--merged-pull is the merge tool's own run and comes with --after-merge")


def _sweep(options: _SweepOptions) -> None:
    root = options.root
    base = _read_base(root)
    base_ref = REMOTE_REF_PREFIX + base
    sides = [RestoreSide.LOCAL, RestoreSide.REMOTE] if options.remote else [RestoreSide.LOCAL]

    git(root, *_FETCH_PRUNE)
    worktrees = _list_worktrees(root)
    open_uses = _list_open_pull_uses(root)
    kept = _list_kept_branches(root, base, worktrees, open_uses)
    branches = [_read_side_branches(root, side, base_ref) for side in sides]
    pulls = _list_merged_pulls(root, base, _list_candidate_commits(branches, kept))
    merged_commits = _list_merged_commits(root, pulls, base_ref)
    idle_seconds = _update_seen(root, branches[0], kept)
    inputs = [_collect_inputs(side_branches, kept, merged_commits, pulls, idle_seconds) for side_branches in branches]
    verdicts = [verdict for side_inputs in inputs for verdict in _classify_branches(root, side_inputs)]
    allowed = _read_preview(options.from_preview) if options.from_preview is not None else None
    deleting = [verdict for verdict in verdicts if verdict.kind != _BranchKind.KEPT and _is_allowed(verdict, allowed)]

    _print_verdicts(root, base, verdicts, deleting)
    _print_merged_folders(root, merged_commits, worktrees, base_ref)
    if options.save_preview is not None:
        _write_preview(options.save_preview, deleting)
    if options.apply and deleting:
        _print_restore_list(root, deleting)
        _delete_branches(root, deleting)
    if options.merged_pull is not None:
        _delete_merged_head(root, base, options.merged_pull)


def _read_base(root: Path) -> str:
    original = read_original_checkout(root)
    policy = read_original_policy(original) if original is not None else None

    if policy is None:
        raise PolicyError(f"{root} records no guarded pull-request workflow, so the sweep has no base to compare with")
    elif policy.mode != WorkflowMode.PULL_REQUEST:
        raise PolicyError(f"{root} records the {policy.mode.value} workflow; the sweep runs only with pull requests")
    else:
        return policy.base


def _list_merged_pulls(root: Path, base: str, commits: Sequence[str]) -> tuple[_MergedPull, ...]:
    """Pull requests merged into the base since the oldest commit the sweep could find merged, a day early for clock
    skew, newest first, with their heads fetched where this computer lacks them. GitHub's search returns at most 1,000
    results, so a search that fills it gives way to a listing of every merged pull request."""
    if commits:
        oldest = min(int(moment) for moment in git(root, "show", "--no-patch", "--format=%ct", *commits).split())
        since = time.strftime(_SEARCH_DAY_FORMAT, time.gmtime(oldest - _SEARCH_MARGIN_SECONDS))
        searched = _read_merged_records(root, base, ["--search", f"merged:>={since}", "--limit", str(_SEARCH_LIMIT)])
        records = searched if len(searched) < _SEARCH_LIMIT else _read_merged_records(root, base, [])
        pulls = [_MergedPull(record["number"], record["headRefName"], record["headRefOid"]) for record in records]
        lacking = [pull for pull in pulls if not _has_commit(root, pull.head_commit)]
        missing = [PULL_HEAD_REF.format(number=pull.number) for pull in lacking]

        if missing:
            git(root, "fetch", "--quiet", REMOTE, *missing)
        return tuple(sorted(pulls, key=lambda pull: pull.number, reverse=True))
    else:
        return ()


def _read_merged_records(root: Path, base: str, narrowing: Sequence[str]) -> list[dict[str, Any]]:
    limit = [] if narrowing else ["--limit", str(_FULL_LIST_LIMIT)]
    arguments = ["--state", "merged", "--base", base, *limit, *narrowing]
    records = _read_pull_records(root, arguments, _PULL_FIELDS)

    _check_listing_complete(records, narrowing)
    return records


def _read_pull_records(root: Path, arguments: Sequence[str], fields: str) -> list[dict[str, Any]]:
    """GitHub's listing of pull requests; an answer of any other shape is a failure, never fewer pull requests, since a
    missing open pull request would let the sweep delete a branch it uses."""
    records = read_json(["gh", "pr", "list", *arguments, "--json", fields], root)

    if isinstance(records, list) and all(_is_pull_record(record, fields) for record in records):
        return records
    else:
        raise CommandError(f"GitHub listed pull requests in a shape the sweep cannot read: {records!r:.200}")


def _list_candidate_commits(branches: Sequence[_SideBranches], kept: dict[str, str]) -> list[str]:
    """The oldest own commit of each branch the sweep may delete as merged, which bounds the pull request search; one
    per branch keeps the command line short however long a branch's history is."""
    owned = [own for side in branches for name, own in side.own_commits.items() if name not in kept and own]

    return sorted({own[-1] for own in owned})


def _list_open_pull_uses(root: Path) -> dict[str, str]:
    """Each branch an open pull request uses, with the reason; deleting one on GitHub closes or retargets that pull
    request."""
    open_pulls = _read_pull_records(root, ["--state", "open", "--limit", str(_FULL_LIST_LIMIT)], _OPEN_FIELDS)
    uses = {record["baseRefName"]: _OPEN_BASE_REASON for record in open_pulls}

    _check_listing_complete(open_pulls, [])
    uses.update({record["headRefName"]: _OPEN_HEAD_REASON for record in open_pulls})
    return uses


def _list_kept_branches(
    root: Path,
    base: str,
    worktrees: Sequence[_WorktreeEntry],
    open_uses: dict[str, str],
) -> dict[str, str]:
    """Each branch a session may still use, with the reason; a --remote sweep keeps the same names on GitHub."""
    kept = {name: "a desktop app session that is not archived names it" for name in _list_app_branches()}

    kept.update(open_uses)
    for entry in worktrees:
        kept.update(_list_worktree_branches(root, entry))
    kept[base] = "the base branch"
    return kept


def _list_app_branches() -> Sequence[str]:
    """The app may be writing a record while the sweep reads it, so a damaged record gets a second read."""
    try:
        return list(list_open_session_branches())
    except SessionRecordError:
        time.sleep(_RECORD_RETRY_SECONDS)
        return list(list_open_session_branches())


def _list_worktrees(root: Path) -> list[_WorktreeEntry]:
    entries = []
    path = None
    head = ""
    branch = None

    for line in [*git(root, "worktree", "list", "--porcelain").splitlines(), ""]:
        if line.startswith(_WORKTREE_PREFIX):
            path = Path(line[len(_WORKTREE_PREFIX) :])
        elif line.startswith(_HEAD_PREFIX):
            head = line[len(_HEAD_PREFIX) :]
        elif line.startswith(_BRANCH_PREFIX):
            branch = line[len(_BRANCH_PREFIX) :].removeprefix(BRANCH_REF_PREFIX)
        elif not line and path is not None:
            entries.append(_WorktreeEntry(path, head, branch))
            path, head, branch = None, "", None
    return entries


def _list_worktree_branches(root: Path, entry: _WorktreeEntry) -> dict[str, str]:
    """The branches a worktree uses: the one checked out, one a rebase or bisect there returns to, and for a detached
    worktree whose owner may still work there, every branch at its commit."""
    linked = find_linked_worktree(entry.path)
    git_directory = linked.git_directory if linked is not None else read_common_git_directory(root)
    names = {name: f"{entry.path} is rebasing or bisecting it" for name in _read_in_use_names(git_directory)}

    if entry.branch is not None:
        names[entry.branch] = f"checked out in {entry.path}"
    elif entry.head and _is_owner_possibly_working(linked):
        reason = f"the detached folder {entry.path} sits on it and its owner may still work there"

        names.update({name: reason for name in _list_commit_branches(root, entry.head)})
    return names


def _read_in_use_names(git_directory: Path) -> list[str]:
    """Branches a rebase or bisect in this Git folder returns to; Git shows such a worktree as detached."""
    paths = [git_directory / name for name in _IN_USE_FILES]
    texts = [path.read_text(encoding=_ENCODING).strip() for path in paths if path.is_file()]
    update_refs = git_directory / _UPDATE_REFS_FILE
    stacked = update_refs.read_text(encoding=_ENCODING).splitlines() if update_refs.is_file() else []
    names = texts + [line for line in stacked if line.startswith(BRANCH_REF_PREFIX)]

    return [name.removeprefix(BRANCH_REF_PREFIX) for name in names]


def _is_owner_possibly_working(linked: LinkedWorktree | None) -> bool:
    owner = read_owner(linked) if linked is not None else None

    return owner is None or read_owner_state(owner) != OwnerState.GONE


def _list_commit_branches(root: Path, commit: str) -> list[str]:
    ref_format = _REF_FORMAT.format(depth=_LOCAL_DEPTH)
    output = git(root, "for-each-ref", "--points-at", commit, f"--format={ref_format}", BRANCH_REF_PREFIX)

    return [line.rsplit(_REF_FIELD_SEPARATOR, 1)[0] for line in output.splitlines()]


def _read_side_branches(root: Path, side: RestoreSide, base_ref: str) -> _SideBranches:
    tips = _read_tips(root, side)
    own_commits = {name: _list_own_commits(root, tip, base_ref) for name, tip in tips.items()}

    return _SideBranches(side, tips, own_commits)


def _collect_inputs(
    side_branches: _SideBranches,
    kept: dict[str, str],
    merged_commits: frozenset[str],
    pulls: tuple[_MergedPull, ...],
    idle_seconds: dict[str, float],
) -> _SweepInputs:
    """Only this computer's branches are timed; a GitHub branch of the same name may sit at another tip."""
    is_local = side_branches.side == RestoreSide.LOCAL
    side_idle = idle_seconds if is_local else {}

    return _SweepInputs(
        side_branches.side,
        side_branches.tips,
        kept,
        side_branches.own_commits,
        merged_commits,
        pulls,
        side_idle,
    )


def _update_seen(root: Path, local: _SideBranches, kept: dict[str, str]) -> dict[str, float]:
    """Seconds each local branch the sweep may delete has sat at its tip: since the sweep first saw it there, or less
    when its reflog or loose ref file shows a later move; the record lives in the Git folder, and a missing or damaged
    one only delays deletions."""
    path = read_common_git_directory(root) / RESTORE_FOLDER / _SEEN_FILE
    common = read_common_git_directory(root)
    earlier = _read_seen(path)
    now = time.time()
    watched = {name: tip for name, tip in local.tips.items() if name not in kept}
    seen = {name: earlier[name][1] if earlier.get(name, ("", 0.0))[0] == tip else now for name, tip in watched.items()}
    moved = {name: _read_moved_seconds(root, common, name) for name in watched}

    _write_seen(path, {name: (watched[name], moment) for name, moment in seen.items()})
    return {name: _pick_shorter(now - seen[name], moved[name]) for name in watched}


def _pick_shorter(seen_seconds: float, moved_seconds: float | None) -> float:
    return min(seen_seconds, moved_seconds) if moved_seconds is not None else seen_seconds


def _read_seen(path: Path) -> dict[str, tuple[str, float]]:
    try:
        record = json.loads(path.read_text(encoding=_ENCODING))
        rows = record[_BRANCHES_KEY] if record.get(_FORMAT_KEY) == _SEEN_FORMAT else {}
        return {str(name): (str(row[0]), float(row[1])) for name, row in rows.items()}
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return {}


def _write_seen(path: Path, seen: dict[str, tuple[str, float]]) -> None:
    """Written whole under a name of its own and moved into place, since a preview may run beside an applying sweep."""
    rows = {name: [tip, moment] for name, (tip, moment) in sorted(seen.items())}
    temporary = path.with_name(f".{path.name}.{os.getpid()}")

    path.parent.mkdir(exist_ok=True)
    _write_rows(temporary, _SEEN_FORMAT, rows)
    temporary.replace(path)


def _read_tips(root: Path, side: RestoreSide) -> dict[str, str]:
    is_local = side == RestoreSide.LOCAL
    namespace = BRANCH_REF_PREFIX if is_local else REMOTE_REF_PREFIX
    ref_format = _REF_FORMAT.format(depth=_LOCAL_DEPTH if is_local else _REMOTE_DEPTH)
    output = git(root, "for-each-ref", f"--format={ref_format}", namespace)
    pairs = [line.rsplit(_REF_FIELD_SEPARATOR, 1) for line in output.splitlines()]

    return {name: tip for name, tip in pairs if name != _REMOTE_HEAD}


def _list_own_commits(root: Path, tip: str, base_ref: str) -> tuple[str, ...]:
    return tuple(git(root, "rev-list", tip, "--not", base_ref).split())


def _list_merged_commits(root: Path, pulls: tuple[_MergedPull, ...], base_ref: str) -> frozenset[str]:
    heads = sorted({pull.head_commit for pull in pulls})

    return frozenset(git(root, "rev-list", *heads, "--not", base_ref).split()) if heads else frozenset()


def _read_moved_seconds(root: Path, common: Path, name: str) -> float | None:
    """Seconds since the branch's newest reflog entry, else its loose ref file's change, else None: the desktop app runs
    Git with reflogs off, and packed refs keep no file time."""
    entry = git(root, "reflog", "show", "--date=unix", "--format=%gd", "-n", "1", BRANCH_REF_PREFIX + name)
    loose = common / BRANCH_REF_PREFIX / name

    if entry:
        return time.time() - float(entry.rpartition(_REFLOG_TIME_START)[2].rstrip(_REFLOG_TIME_END))
    elif loose.is_file():
        return time.time() - loose.stat().st_mtime
    else:
        return None


def _classify_branches(root: Path, inputs: _SweepInputs) -> list[_BranchVerdict]:
    return [_classify_branch(root, inputs, name) for name in sorted(inputs.tips)]


def _classify_branch(root: Path, inputs: _SweepInputs, name: str) -> _BranchVerdict:
    tip = inputs.tips[name]
    own = inputs.own_commits[name]
    pull = _find_pull_number(inputs.pulls, name, tip)

    if name in inputs.kept:
        return _BranchVerdict(inputs.side, name, tip, _BranchKind.KEPT, inputs.kept[name], pull)
    elif not own:
        return _judge_empty_branch(inputs, name, tip)
    elif inputs.merged_commits.issuperset(own):
        return _judge_merged_branch(root, inputs, name, tip)
    else:
        return _BranchVerdict(inputs.side, name, tip, _BranchKind.KEPT, _UNMERGED_REASON, pull)


def _judge_merged_branch(root: Path, inputs: _SweepInputs, name: str, tip: str) -> _BranchVerdict:
    """A merged branch under its pull request's own name goes at once; under another name, a session may have just made
    it at a merged head, so a local one waits an hour. Its restore line names the pull request that holds its tip."""
    pull = _find_pull_number(inputs.pulls, name, tip) or _find_holding_pull(root, inputs.pulls, tip)
    is_named = any(merged.head_branch == name for merged in inputs.pulls)
    idle = inputs.idle_seconds.get(name, 0.0)

    if is_named or inputs.side == RestoreSide.REMOTE or idle > _IDLE_SECONDS:
        return _BranchVerdict(inputs.side, name, tip, _BranchKind.MERGED, _MERGED_REASON, pull)
    else:
        return _BranchVerdict(inputs.side, name, tip, _BranchKind.KEPT, _RECENT_MERGED_REASON, pull)


def _judge_empty_branch(inputs: _SweepInputs, name: str, tip: str) -> _BranchVerdict:
    idle = inputs.idle_seconds.get(name)

    if idle is None:
        return _BranchVerdict(inputs.side, name, tip, _BranchKind.KEPT, _UNTIMED_EMPTY_REASON, None)
    elif idle > _IDLE_SECONDS:
        return _BranchVerdict(inputs.side, name, tip, _BranchKind.EMPTY, _IDLE_EMPTY_REASON, None)
    else:
        return _BranchVerdict(inputs.side, name, tip, _BranchKind.KEPT, _RECENT_EMPTY_REASON, None)


def _find_pull_number(pulls: tuple[_MergedPull, ...], name: str, tip: str) -> int | None:
    """The merged pull request whose head is this tip, else the newest one from a branch of this name."""
    by_tip = next((pull.number for pull in pulls if pull.head_commit == tip), None)

    return by_tip if by_tip is not None else next((pull.number for pull in pulls if pull.head_branch == name), None)


def _find_holding_pull(root: Path, pulls: tuple[_MergedPull, ...], tip: str) -> int | None:
    return next((pull.number for pull in pulls if is_ancestor(root, tip, pull.head_commit)), None)


def _has_commit(root: Path, commit: str) -> bool:
    return run_command(["git", "-C", str(root), "cat-file", "-e", f"{commit}^{{commit}}"]).returncode == 0


def _print_verdicts(
    root: Path,
    base: str,
    verdicts: Sequence[_BranchVerdict],
    deleting: Sequence[_BranchVerdict],
) -> None:
    print(f"Branch sweep of {root} against {base}: {len(deleting)} to delete, {len(verdicts) - len(deleting)} kept.")
    for verdict in verdicts:
        print(_describe_verdict(verdict, verdict in deleting))


def _describe_verdict(verdict: _BranchVerdict, is_deleting: bool) -> str:
    pull = f" #{verdict.pull_number}" if verdict.pull_number is not None else ""
    skipped = " (not in the saved preview)" if verdict.kind != _BranchKind.KEPT and not is_deleting else ""
    action = "delete" if is_deleting else "keep"

    return f"  {action:6} {verdict.side.value:6} {verdict.name} {verdict.tip[:12]}{pull}: {verdict.reason}{skipped}"


def _print_merged_folders(
    root: Path,
    merged_commits: frozenset[str],
    worktrees: Sequence[_WorktreeEntry],
    base_ref: str,
) -> None:
    """Merged worktrees, detached ones included, that the sweep may not touch, for the session that started their owner
    to remove from outside."""
    for entry in worktrees:
        own = _list_own_commits(root, entry.head, base_ref) if entry.head else ()
        label = entry.branch or f"detached at {entry.head[:12]}"

        if own and merged_commits.issuperset(own):
            print(f"  merged folder {entry.path} ({label}), owner {_describe_owner(entry.path)}")


def _describe_owner(path: Path) -> str:
    linked = find_linked_worktree(path)
    owner = read_owner(linked) if linked is not None else None

    return "none recorded" if owner is None else read_owner_state(owner).value


def _write_preview(path: Path, deleting: Sequence[_BranchVerdict]) -> None:
    rows = [dict(zip(_PREVIEW_ROW_KEYS, (row.side.value, row.name, row.tip, row.kind.value))) for row in deleting]

    _write_rows(path, _PREVIEW_FORMAT, rows)
    print(f"Saved the preview to {path}.")


def _write_rows(path: Path, format_number: int, rows: object) -> None:
    path.write_text(json.dumps({_FORMAT_KEY: format_number, _BRANCHES_KEY: rows}, indent=2) + "\n", encoding=_ENCODING)


def _read_preview(path: Path) -> set[tuple[str, str, str, str]]:
    preview = json.loads(path.read_text(encoding=_ENCODING))

    _check_preview_format(path, preview)
    return {_read_preview_row(row) for row in preview[_BRANCHES_KEY]}


def _read_preview_row(row: dict[str, str]) -> tuple[str, str, str, str]:
    side, name, tip, kind = (row[key] for key in _PREVIEW_ROW_KEYS)

    return side, name, tip, kind


def _is_allowed(verdict: _BranchVerdict, allowed: set[tuple[str, str, str, str]] | None) -> bool:
    return allowed is None or (verdict.side.value, verdict.name, verdict.tip, verdict.kind.value) in allowed


def _write_restore_list(root: Path, deleting: Sequence[_BranchVerdict]) -> Path:
    """Write every branch about to be deleted with the command that brings it back, before deleting any."""
    lines = [
        f"# Branches the sweep is about to delete in {root}, each with the command that brings it back.",
        "# Restore one before reopening a desktop app session that used it; upstream settings are not restored.",
        *(_describe_restore(verdict) for verdict in deleting),
    ]

    return write_restore_list(root, lines)


def _describe_restore(verdict: _BranchVerdict) -> str:
    return format_restore_line(
        verdict.side,
        verdict.name,
        verdict.tip,
        verdict.kind.value,
        verdict.pull_number,
        ["git"],
    )


def _delete_branches(root: Path, deleting: Sequence[_BranchVerdict]) -> None:
    local = [verdict for verdict in deleting if verdict.side == RestoreSide.LOCAL]
    remote = [verdict for verdict in deleting if verdict.side == RestoreSide.REMOTE]
    deleted = sum(1 for verdict in local if _delete_local_branch(root, verdict))

    print(f"Deleted {deleted} of {len(local)} local branches.")
    if remote:
        _delete_remote_branches(root, remote)


def _delete_local_branch(root: Path, verdict: _BranchVerdict) -> bool:
    try:
        delete_local_branch(root, verdict.name, verdict.tip)
    except CommandError as error:
        print(f"Kept {verdict.name}: {error}")
        return False
    else:
        print(f"Deleted {verdict.name} ({verdict.kind.value}) at {verdict.tip[:12]}.")
        return True


def _delete_merged_head(root: Path, base: str, number: int) -> None:
    """As GitHub's own automatic deletion does, so finished branches stop piling up where that setting is off (user
    decision, 2026-12-06). Only a branch of this repository goes, and only while the freshly fetched base still records
    pull requests, which a re-run after the repository changed its workflow would not otherwise check."""
    record = _read_merged_pull(root, base, number)
    head = _BranchVerdict(
        side=RestoreSide.REMOTE,
        name=record["headRefName"],
        tip=record["headRefOid"],
        kind=_BranchKind.MERGED,
        reason=_MERGED_HEAD_REASON,
        pull_number=number,
    )

    if record["isCrossRepository"]:
        _report_kept_head(head, f"it lives in the repository pull request #{number} came from")
    elif _is_guarded_base(root, base):
        _delete_unused_head(root, head)
    else:
        _report_kept_head(head, f"{base} no longer records the pull-request workflow")


def _delete_unused_head(root: Path, head: _BranchVerdict) -> None:
    """Open pull requests are read again right before GitHub's tip, so only one opened in the seconds before the push
    goes unseen; the restore list brings its branch back."""
    open_uses = _list_open_pull_uses(root)
    tip = _read_github_tips(root, [head.name]).get(head.name, "")

    if not tip:
        _print_restore_list(root, [head])
        print(f"{head.name} is already gone from GitHub.")
    elif tip != head.tip:
        _report_kept_head(head, f"it moved to {tip[:12]} after the merge")
    elif head.name in open_uses:
        _report_kept_head(head, open_uses[head.name])
    else:
        _print_restore_list(root, [head])
        _delete_remote_branches(root, [head])


def _report_kept_head(head: _BranchVerdict, reason: str) -> None:
    print(f"Kept {head.name} on GitHub: {reason}.")


def _print_restore_list(root: Path, verdicts: Sequence[_BranchVerdict]) -> None:
    print(f"Restore list: {_write_restore_list(root, verdicts)}")


def _read_merged_pull(root: Path, base: str, number: int) -> dict[str, Any]:
    """The pull request the merge tool names, only as a merge into this repository's base in the shape the sweep reads;
    anything else stops the sweep before it deletes on GitHub."""
    record: dict[str, Any] = read_json(["gh", "pr", "view", str(number), "--json", _MERGED_HEAD_FIELDS], root)

    if _is_merged_into(record, base):
        return record
    else:
        raise CommandError(
            f"pull request #{number} is not one merged into {base} that the sweep can read: {record!r:.200}"
        )


def _is_guarded_base(root: Path, base: str) -> bool:
    policy = read_committed_policy(root, REMOTE_REF_PREFIX + base)

    return policy is not None and policy.mode == WorkflowMode.PULL_REQUEST and policy.base == base


def _read_github_tips(root: Path, names: Sequence[str]) -> dict[str, str]:
    """Each named branch's tip on GitHub as of now; a branch that is gone has none."""
    listing = git(root, "ls-remote", REMOTE, *(BRANCH_REF_PREFIX + name for name in names))
    rows = [line.split() for line in listing.splitlines()]

    return {ref.removeprefix(BRANCH_REF_PREFIX): commit for commit, ref in rows}


def _delete_remote_branches(root: Path, verdicts: Sequence[_BranchVerdict]) -> None:
    """One push for all, each deletion leased on the tip the sweep saw, so a branch pushed meanwhile stays. GitHub is
    read again afterwards, since a lost answer says nothing about what it did."""
    leases = [f"--force-with-lease={BRANCH_REF_PREFIX}{verdict.name}:{verdict.tip}" for verdict in verdicts]
    refspecs = [f":{BRANCH_REF_PREFIX}{verdict.name}" for verdict in verdicts]
    result = run_command(["git", "-C", str(root), "push", "--porcelain", REMOTE, *leases, *refspecs])

    for line in result.stdout.splitlines():
        if line.startswith(_REJECTED_MARK):
            print(f"Kept on {REMOTE}: {line}")
    if result.returncode != 0:
        print(f"The push to {REMOTE} did not finish cleanly: {result.stderr.strip()}")
    _report_remote_deletions(root, verdicts)
    git(root, *_FETCH_PRUNE)


def _report_remote_deletions(root: Path, verdicts: Sequence[_BranchVerdict]) -> None:
    try:
        remaining = _read_github_tips(root, [verdict.name for verdict in verdicts])
    except CommandError as error:
        print(f"Could not read {REMOTE} again to see which branches are gone ({error}); the restore list has them all.")
    else:
        deleted = [verdict for verdict in verdicts if verdict.name not in remaining]

        print(f"Deleted {len(deleted)} of {len(verdicts)} branches on {REMOTE}.")


def _is_pull_record(record: Any, fields: str) -> bool:
    names = fields.split(_FIELD_SEPARATOR)

    return isinstance(record, dict) and all(isinstance(record.get(name), _FIELD_TYPES[name]) for name in names)


def _is_merged_into(record: Any, base: str) -> bool:
    return (
        _is_pull_record(record, _MERGED_HEAD_FIELDS)
        and record["state"] == _MERGED_STATE
        and record["baseRefName"] == base
    )


def _check_listing_complete(records: Sequence[Any], narrowing: Sequence[str]) -> None:
    if not narrowing and len(records) >= _FULL_LIST_LIMIT:
        raise CommandError(f"GitHub listed {len(records)} pull requests, the sweep's own limit, so some may be missing")


def _check_preview_format(path: Path, preview: object) -> None:
    if not isinstance(preview, dict) or preview.get(_FORMAT_KEY) != _PREVIEW_FORMAT:
        raise ValueError(f"{path} is not a preview this sweep saved")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
