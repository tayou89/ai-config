#!/usr/bin/env python3
"""Tests for scripts/harmless_calls.py: the commit settles the folder guard's old gaps whose calls, as their session's
transcript records them, never ran or changed nothing kept, and keeps the rest for the user."""

from __future__ import annotations

import io
import json
import os
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from typing import Any
from unittest.mock import patch

from owner_world import OTHER, TERMINAL, OwnerWorld, Session
from workflow_world import ENCODING, load_script

folder_owner = load_script("folder_owner")
harmless_calls = load_script("harmless_calls")
tool_calls = load_script("tool_calls")
REJECTIONS = [
    {"decision": "reject", "source": "user_reject", "reasonCode": "user_reject"},
    {"decision": "reject", "source": "user_abort", "reasonCode": "user_abort"},
    {"decision": "reject", "source": "hook", "reasonCode": "hook"},
    {"decision": "reject", "source": "config", "reasonCode": "rule"},
]
ACCEPT = {"decision": "accept", "source": "user_temporary", "reasonCode": "user_temporary"}
CONFIG_VARIABLE = "CLAUDE_CONFIG_DIR"
NEVER_RUN_NOTE = "turned down before it ran"
HARMLESS_NOTE = "only reads, writes no folder"


def result_line(call_id: str, decision: dict[str, str]) -> dict[str, Any]:
    """The transcript line Claude Code writes for a call's result, with how its permission step ended."""
    part = {"type": "tool_result", "tool_use_id": call_id, "content": ""}

    return {"type": "user", "message": {"content": [part]}, "permissionDecision": decision}


def use_line(
    call_id: str,
    command: str,
    tool: str = "Bash",
    session_folder: str = "/",
    **tool_input: str,
) -> dict[str, Any]:
    part = {"type": "tool_use", "id": call_id, "name": tool, "input": {"command": command, **tool_input}}

    return {"type": "assistant", "cwd": session_folder, "message": {"role": "assistant", "content": [part]}}


def identity(session: Session) -> Any:
    return folder_owner.SessionIdentity(session.app, session.cli, None)


class SettleOldGapsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = OwnerWorld()
        self.addCleanup(self.world.close)
        self.worktree_path = self.world.add_worktree("task-a")
        self.worktree = folder_owner.find_linked_worktree(self.worktree_path)
        self.transcript = self.world.root / "other.jsonl"
        values = {"HOME": str(self.world.home), CONFIG_VARIABLE: str(self.world.config_directory)}
        variables = patch.dict(os.environ, values)

        variables.start()
        self.addCleanup(variables.stop)

    def write_transcript(self, *entries: dict[str, Any], path: Path | None = None) -> None:
        target = path or self.transcript

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding=ENCODING)

    def add(self, what: str, call_id: str | None, transcript: Path | None = None) -> None:
        path = str(transcript or self.transcript)

        folder_owner.add_gap(self.worktree, identity(OTHER), what, call_id, path)

    def remaining(self) -> list[str]:
        return [gap.what for gap in folder_owner.read_gaps(self.worktree)]

    def settled(self) -> str:
        path = self.worktree.settled_gaps_file

        return path.read_text(encoding=ENCODING) if path.exists() else ""

    def test_gaps_of_calls_turned_down_before_they_ran_are_settled_with_the_reason(self) -> None:
        """The user's no, a dialog closed unanswered, a hook's refusal, and a setting's refusal leave no step after the
        call to settle its gap (Claude Code 2.1.337, read 2026-12-06 and 2026-12-07)."""
        lines = [result_line(f"toolu_no_{index}", rejection) for index, rejection in enumerate(REJECTIONS)]

        self.write_transcript(*lines, use_line("toolu_yes", "rm -rf src"), result_line("toolu_yes", ACCEPT))
        for index in range(len(REJECTIONS)):
            self.add(f"Bash: no {index}", f"toolu_no_{index}")
        self.add("Bash: yes", "toolu_yes")
        self.add("Bash: unread", "toolu_x", self.world.root / "gone.jsonl")
        harmless_calls.settle_old_gaps(self.worktree)

        self.assertEqual(self.remaining(), ["Bash: yes", "Bash: unread"])
        self.assertEqual(self.settled().count(NEVER_RUN_NOTE), len(REJECTIONS))

    def test_gaps_of_calls_that_change_nothing_kept_are_settled(self) -> None:
        """Calls asked about before today's readers existed, such as an Orca message, one whose body is read from a file
        when the line runs (2026-12-11), or moving caches to the Trash (request of 2026-12-06)."""
        root = self.worktree_path
        harmless = {
            "toolu_read": "git status",
            "toolu_message": f"orca orchestration send --to term_x --subject s --body '{root} 폴더를 봐 주세요'",
            "toolu_message_file": f"orca orchestration send --to term_x --subject '{root}/a.md' --body \"$(cat b.md)\"",
            "toolu_trash": f"trash-put {root}/pkg/__pycache__",
        }
        writing = {
            "toolu_write": f"echo x > {root}/a.txt",
            "toolu_delete": f"rm -rf {root}/pkg/__pycache__",
        }

        self.write_transcript(*(use_line(call_id, command) for call_id, command in {**harmless, **writing}.items()))
        for call_id in [*harmless, *writing]:
            self.add(f"Bash: {call_id}", call_id)
        harmless_calls.settle_old_gaps(self.worktree)

        self.assertEqual(self.remaining(), [f"Bash: {call_id}" for call_id in writing])
        self.assertEqual(self.settled().count(HARMLESS_NOTE), len(harmless))

    def test_a_harmless_call_of_any_shell_tool_is_settled(self) -> None:
        """Monitor and the terminal tool run a shell command as Bash does (review, 2026-12-08); a tool that runs no
        shell is not read as one, whatever its input holds."""
        tools = [*sorted(harmless_calls.SHELL_TOOLS), "Agent"]
        calls = {f"toolu_{index}": tool for index, tool in enumerate(tools)}

        self.write_transcript(*(use_line(call_id, "git status", tool) for call_id, tool in calls.items()))
        for call_id, tool in calls.items():
            self.add(f"{tool}: git status", call_id)
        harmless_calls.settle_old_gaps(self.worktree)

        self.assertEqual(self.remaining(), ["Agent: git status"])
        self.assertEqual(self.settled().count(HARMLESS_NOTE), len(harmless_calls.SHELL_TOOLS))

    def test_a_terminal_call_is_read_in_its_tab_folder(self) -> None:
        """A new terminal tab runs in its `cwd` from the session's folder, and an existing tab's folder is unknown,
        since it may have moved, so a relative cache there is not read as the session folder's (review, 2026-12-11)."""
        session = str(self.world.root)
        tab = os.path.relpath(self.worktree_path, session)
        terminal = tool_calls.TERMINAL_TOOL
        entries = [
            use_line("toolu_new_tab", "trash-put pkg/__pycache__", terminal, session, cwd=tab),
            use_line("toolu_old_tab", "trash-put pkg/__pycache__", terminal, session, tab_id="1"),
        ]

        self.write_transcript(*entries)
        self.add("terminal: new tab", "toolu_new_tab")
        self.add("terminal: old tab", "toolu_old_tab")
        harmless_calls.settle_old_gaps(self.worktree)

        self.assertEqual(self.remaining(), ["terminal: old tab"])

    def test_a_call_is_read_again_without_this_computers_variables(self) -> None:
        """Today's values may not be the ones the call ran with."""
        self.write_transcript(use_line("toolu_var", 'trash-put "$TARGET"'))
        self.add("Bash: variable", "toolu_var")
        with patch.dict(os.environ, {"TARGET": f"{self.worktree_path}/__pycache__"}):
            harmless_calls.settle_old_gaps(self.worktree)

        self.assertEqual(self.remaining(), ["Bash: variable"])

    def test_a_transcript_is_found_by_its_session_when_the_gap_names_none(self) -> None:
        """A terminal session's gap names its Claude Code id, whose transcript the config folder holds; an app
        session's names the app's id, which names no transcript, so its gap stays."""
        found = self.world.config_directory / "projects" / "world" / f"{TERMINAL.cli}.jsonl"

        self.write_transcript(result_line("toolu_no", REJECTIONS[0]), path=found)
        folder_owner.add_gap(self.worktree, identity(TERMINAL), "Bash: no", "toolu_no")
        harmless_calls.settle_old_gaps(self.worktree)

        self.assertEqual(self.remaining(), [])

    def test_a_gap_with_no_call_stays(self) -> None:
        """The guard writes one after a call that changed the folder or lost it to another session, recording what
        happened rather than what was asked."""
        self.write_transcript(result_line("toolu_no", REJECTIONS[0]))
        self.add("Bash: changed the folder", None)
        harmless_calls.settle_old_gaps(self.worktree)

        self.assertEqual(self.remaining(), ["Bash: changed the folder"])

    def test_a_busy_record_leaves_the_gaps_for_the_next_commit(self) -> None:
        busy = folder_owner.OwnerBusyError("another session is changing who owns the folder")
        stderr = io.StringIO()

        self.write_transcript(result_line("toolu_no", REJECTIONS[0]))
        self.add("Bash: no", "toolu_no")
        with patch.object(harmless_calls, "settle_gaps_with_reasons", side_effect=busy), redirect_stderr(stderr):
            harmless_calls.settle_old_gaps(self.worktree)

        self.assertEqual(self.remaining(), ["Bash: no"])
        self.assertIn("for later", stderr.getvalue())
        harmless_calls.settle_old_gaps(self.worktree)
        self.assertEqual(self.remaining(), [])

    def test_an_unreadable_gap_record_is_left_to_the_commit(self) -> None:
        self.worktree.gaps_file.write_bytes(b"\xff\xfe not text")

        harmless_calls.settle_old_gaps(self.worktree)
        with self.assertRaises(folder_owner.OwnerFileError):
            folder_owner.read_gaps(self.worktree)


if __name__ == "__main__":
    unittest.main()
