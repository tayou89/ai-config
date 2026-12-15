"""Which shell calls change nothing a task worktree's commit takes in, and settling the folder guard's old gaps whose
calls were such calls or never ran.

The folder guard notes a gap when it cannot match a call in a task worktree to the owner record, and the owner's commit
asks the user about each one. Calls asked about before today's readers existed, such as an Orca message or moving
another session's caches to the Trash, and calls a permission step turned down before they ran, need no question
(request of 2026-12-06). Kept apart from folder_owner, which every hook imports, since reading command lines loads the
shell parsers (review, 2026-12-07: the records module took about four times as long to import with them).
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from command_reading import is_reading_call, is_uncertain_call, list_trashed_caches
from folder_owner import (
    GuardGap,
    LinkedWorktree,
    OwnerBusyError,
    OwnerFileError,
    holds_tracked_files,
    read_gaps,
    settle_gaps_with_reasons,
)
from orca_calls import try_expand_command, writes_no_folder
from session_lineage import CallOutcome, RecordedCall, find_session_transcript, read_call_outcomes
from shell_command import CommandCall
from tool_calls import COMMAND_KEY, SHELL_TOOLS, read_call_folder

_NEVER_RUN_REASON = "turned down before it ran"
_HARMLESS_CALL_REASON = "only reads, writes no folder, or moves caches Git does not track to the Trash"
_SETTLE_LATER_NOTE = "The folder guard keeps {count} gap(s) needing no question for later: {error}"
_NO_VARIABLES: dict[str, str] = {}


def is_cache_trashing(call: CommandCall) -> bool:
    """Whether the call only moves to the Trash caches that tools make again, none of which Git tracks, so it changes
    nothing a session keeps in any folder (decision 2026-12-06: "그런건 알아서 하면되는거 아닌가?")."""
    paths = list_trashed_caches(call)

    return paths is not None and not any(holds_tracked_files(Path(path)) for path in paths)


def settle_old_gaps(worktree: LinkedWorktree) -> None:
    """Move to the settled record each gap whose call, as its session's transcript records it, was turned down before
    it ran, since the hook has no step after such a call to settle it (Claude Code 2.1.337, read 2026-12-06), or, read
    again with today's readers and none of this computer's variables, only reads, writes no folder, or moves caches
    Git does not track to the Trash. Each transcript is read once. A gap with no call stays, since the guard writes one
    after a call that changed the folder or lost it to another session, recording what happened rather than what was
    asked; so does a gap whose transcript cannot be found or read, and every gap when the record cannot be read, which
    the commit then reports. The commit runs this, since it has no hook time limit (review, 2026-12-07)."""
    reasons = _find_settle_reasons(_read_called_gaps(worktree))

    if reasons:
        _settle(worktree, reasons)


def _read_called_gaps(worktree: LinkedWorktree) -> list[GuardGap]:
    try:
        return [gap for gap in read_gaps(worktree) if gap.call_id is not None]
    except OwnerFileError:
        return []


def _find_settle_reasons(gaps: Sequence[GuardGap]) -> dict[str, str]:
    groups: dict[str, list[GuardGap]] = {}

    for gap in gaps:
        transcript = gap.transcript or (find_session_transcript(gap.session) if gap.session else None)

        if transcript is not None:
            groups.setdefault(transcript, []).append(gap)
    return {line: reason for transcript, found in groups.items() for line, reason in _read_reasons(transcript, found)}


def _read_reasons(transcript: str, gaps: list[GuardGap]) -> list[tuple[str, str]]:
    """Each gap's line with why it needs no question, from one reading of the transcript; a transcript that cannot be
    read keeps them all, since their calls may have written."""
    try:
        outcomes = read_call_outcomes(transcript, [gap.call_id for gap in gaps if gap.call_id is not None])
    except OSError:
        return []
    else:
        reasons = [(gap.line, _find_reason(outcomes.get(gap.call_id) if gap.call_id else None)) for gap in gaps]

        return [(line, reason) for line, reason in reasons if reason is not None]


def _find_reason(outcome: CallOutcome | None) -> str | None:
    if outcome is not None and outcome.turned_down:
        return _NEVER_RUN_REASON
    elif outcome is not None and _is_harmless_call(outcome.recorded):
        return _HARMLESS_CALL_REASON
    else:
        return None


def _is_harmless_call(recorded: RecordedCall | None) -> bool:
    """A shell call whose command line, read with none of this computer's variables, since today's values may not be
    the ones it ran with, runs only calls that change nothing kept."""
    is_shell = recorded is not None and recorded.name in SHELL_TOOLS
    command = recorded.tool_input.get(COMMAND_KEY) if recorded is not None and is_shell else None
    cwd = read_call_folder(recorded.name, recorded.tool_input, recorded.cwd) if recorded is not None else None
    calls = try_expand_command(command, cwd, _NO_VARIABLES) if isinstance(command, str) else []

    return bool(calls) and all(_changes_nothing_kept(call) for call in calls)


def _changes_nothing_kept(call: CommandCall) -> bool:
    is_reading = is_reading_call(call) or writes_no_folder(call)
    writes = bool(call.list_changed_files()) or is_uncertain_call(call)

    return (is_reading and not writes) or is_cache_trashing(call)


def _settle(worktree: LinkedWorktree, reasons: dict[str, str]) -> None:
    """A record busy or unwritable now leaves the gaps for the next commit, which finds the same reasons."""
    try:
        settle_gaps_with_reasons(worktree, reasons)
    except (OwnerBusyError, OSError) as error:
        print(_SETTLE_LATER_NOTE.format(count=len(reasons), error=error), file=sys.stderr)
