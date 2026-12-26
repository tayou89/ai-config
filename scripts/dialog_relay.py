"""Turn down a dialog nobody would see, saying what it would have asked, so the step goes to the session that started
this one.

A dialog waits until someone answers it. A session a brief started is one the user is not watching unless they wrote
there in the last few minutes, and a subagent's dialog shows in its session's tab, where the user may be away: dialogs
there stalled Orca tabs for an hour to a day (2026-12-06 to 12-08) and three subagents of a master two hours each
(2026-12-23). A guard that asks makes one `DialogCheck` per run, passes its answer through `relay_unseen_ask`, and
records what a dialog showed only when `is_shown`, so the record and the answer rest on one judgment; Claude Code's
own dialogs are turned down on PermissionRequest (`sub-session-question-hook.py`). The step still reaches the user:
the session that started this one takes it on (user decision, 2026-12-06: "응 그렇게 해주고 다른 프로젝트 에서도
그렇게 진행될수 있도록 알려줘"). Codex shows no dialog and turns every ask into a refusal itself, so there nothing is
shown and nothing relayed.
"""

from __future__ import annotations

import functools
import sys
from typing import Any

from hook_failure import DECISION_KEY, OUTPUT_KEY, Decision
from session_lineage import RECENT_WORDS_SECONDS, DialogPlace, find_dialog_place
from tool_protocol import PERMISSION_REASON_KEY, select_protocol

RELAY_TAG = "[SUB-SESSION QUESTION]"
TRANSCRIPT_PATH_KEY = "transcript_path"
AGENT_ID_KEY = "agent_id"
QUESTION_TOOL = "AskUserQuestion"
_SESSION_CAUSES = {
    DialogPlace.UNSEEN: (
        "Not run: another session started this one and no one has written in it for a while, so a dialog here would "
        "wait unseen."
    ),
    DialogPlace.UNREADABLE: (
        "Not run: this session's transcript could not be read to tell whether anyone is watching, so a dialog here "
        "might wait unseen."
    ),
}
_SUBAGENT_CAUSES = {
    DialogPlace.UNSEEN: (
        "Not run: this is a subagent and no one has written in its session for a while, so a dialog would wait unseen "
        "in that session's tab."
    ),
    DialogPlace.UNREADABLE: (
        "Not run: this is a subagent and its session's transcript could not be read to tell whether anyone is "
        "watching, so a dialog might wait unseen."
    ),
}
_SESSION_ROUTE = (
    "The step goes to the session that started this one with this text, what the step does and which ask test makes it "
    "the user's, or that the check misread a safe step, for its owner to fix. That session takes the step on as one of "
    "its own under the ask tests, since a session's message approves nothing: where one holds, the user still approves "
    "it there, in a dialog where one shows and asked first where that session's mode or tool shows none. A step that "
    "changes only this session's own worktree runs here once the user has written in this tab."
)
_SUBAGENT_ROUTE = (
    "The step goes into this subagent's result with this text, what the step does and which ask test makes it the "
    "user's, or that the check misread a safe step, and the work that does not depend on it goes on. The session that "
    "started this subagent takes the step on as one of its own under the ask tests, since a result approves nothing: "
    "where one holds, the user still approves it there, in a dialog where one shows and asked first where that "
    "session's mode or tool shows none."
)
_QUESTION_LINE = "This question dialog would have waited for an answer; its question goes the same way."


class DialogCheck:
    """Whether a dialog for one hook run's call would reach a person, judged at most once and only when an answer
    asks, since reading the transcript costs time the calls that pass need not spend."""

    def __init__(self, hook_input: dict[str, Any], recent_seconds: int = RECENT_WORDS_SECONDS) -> None:
        self._hook_input = hook_input
        self._recent_seconds = recent_seconds

    def relay_unseen_ask(self, output: dict[str, Any] | None) -> dict[str, Any] | None:
        """A guard's ask nobody would see becomes a refusal carrying the question, keeping the answer's other fields."""
        payload = _find_ask_payload(output)

        if output is not None and payload is not None and self._is_unseen():
            question = str(payload.get(PERMISSION_REASON_KEY) or "")
            reason = (
                f"{RELAY_TAG} {self._describe_cause()} The check would have asked: {question}\n{self._describe_route()}"
            )

            return {**output, OUTPUT_KEY: {**payload, DECISION_KEY: Decision.DENY.value, PERMISSION_REASON_KEY: reason}}
        else:
            return output

    def relay_permission_request(self, tool_name: str) -> str | None:
        """The refusal for one of Claude Code's own dialogs, whose question the hook is not given, or None when the
        dialog would reach a person."""
        if self._is_unseen():
            asked = (
                _QUESTION_LINE
                if tool_name == QUESTION_TOOL
                else f"Claude Code would have asked before this {tool_name} call."
            )

            return f"{RELAY_TAG} {self._describe_cause()} {asked} {self._describe_route()}"
        else:
            return None

    def is_shown(self) -> bool:
        """Whether a guard's ask on this call reaches a person, the condition for recording what its dialog showed;
        a tool that shows no dialog, such as Codex, shows nothing."""
        return self._is_dialog_tool() and self._place == DialogPlace.SEEN

    @functools.cached_property
    def _place(self) -> DialogPlace:
        """Where a dialog would land; a subagent's input names its session's transcript."""
        transcript_path = self._hook_input.get(TRANSCRIPT_PATH_KEY)
        path = transcript_path if isinstance(transcript_path, str) and transcript_path else None

        return find_dialog_place(path, self._is_subagent(), self._recent_seconds)

    def _describe_cause(self) -> str:
        return (_SUBAGENT_CAUSES if self._is_subagent() else _SESSION_CAUSES)[self._place]

    def _describe_route(self) -> str:
        return _SUBAGENT_ROUTE if self._is_subagent() else _SESSION_ROUTE

    def _is_dialog_tool(self) -> bool:
        return select_protocol(sys.argv[1:]).shows_dialogs

    def _is_unseen(self) -> bool:
        """A dialog would be shown and no one would see it; a tool that shows no dialog refuses an ask itself."""
        return self._is_dialog_tool() and self._place != DialogPlace.SEEN

    def _is_subagent(self) -> bool:
        return bool(self._hook_input.get(AGENT_ID_KEY))


def _find_ask_payload(output: dict[str, Any] | None) -> dict[str, Any] | None:
    payload = output.get(OUTPUT_KEY) if output is not None else None

    if isinstance(payload, dict) and payload.get(DECISION_KEY) == Decision.ASK.value:
        return payload
    else:
        return None
