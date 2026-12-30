#!/usr/bin/env python3
"""Tests for the readers in scripts/session_lineage.py that tell, from a transcript, whether a call never ran because
its permission step turned it down and what a recorded call ran, and, from the files Claude Code keeps while it runs,
whether a conversation runs now."""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import patch

from owner_world import BACKGROUND_START, RUNNING_SESSIONS_FOLDER, UNKNOWN_ID_START
from program_inputs import (
    APP_CONTEXT_WORDS,
    CROSS_SESSION_MESSAGES,
    ORCA_CHAT_MESSAGE,
    ORCA_NOTICE,
    SESSION_RENAME,
    SHELL_COMMAND_TEXT,
    SHELL_INPUT_TEXT,
    TEAMMATE_MESSAGE,
    TEAMMATE_MESSAGES,
    make_desktop_entry,
    make_queued_entry,
    make_skill_command_text,
    make_slash_command_text,
    make_teammate_entry,
    make_typed_entry,
)
from workflow_world import ENCODING, load_script

integration_commands = load_script("integration_commands")
session_lineage = load_script("session_lineage")
CALL_ID = "toolu_turned_down"
APPROVED_CALL_ID = "toolu_approved"
PLAIN_CALL_ID = "toolu_plain"
INNER_CALL_ID = "repl_inner_1"
SESSION_ID = "6b1d0c2e-1f3a-4c5d-8e9f-0a1b2c3d4e5f"
# The conversation programs here are started to name, this process's own, since every test process on this computer
# shares the process table they are found in (as the sessions in owner_world are named).
HELD_SESSION_ID = str(uuid.uuid4())
PROCESS_ID = 4242
NO_PROCESS_IDS = [0, -1, True, 2**31, 2**70]
SIGNAL_ANSWERS: list[tuple[OSError | None, bool]] = [
    (None, True),
    (ProcessLookupError(), False),
    (PermissionError(), True),
    (OSError(errno.EINVAL, "invalid argument"), True),
]
CONFIG_VARIABLE = "CLAUDE_CONFIG_DIR"
PROJECT_FOLDER = Path("projects") / "-home-user-project"
OTHER_PROJECT_FOLDER = Path("projects") / "-home-user-other"
REJECTIONS = [
    {"decision": "reject", "source": "user_reject", "reasonCode": "user_reject"},
    {"decision": "reject", "source": "user_abort", "reasonCode": "user_abort"},
    {"decision": "reject", "source": "hook", "reasonCode": "hook"},
    {"decision": "reject", "source": "config", "reasonCode": "rule"},
]
ACCEPT = {"decision": "accept", "source": "config", "reasonCode": "rule"}


def make_result(call_id: str, decision: dict[str, str] | None = None, text: str = "") -> dict[str, Any]:
    part = {"type": "tool_result", "tool_use_id": call_id, "content": text}
    entry: dict[str, Any] = {"type": "user", "message": {"role": "user", "content": [part]}}

    if decision is not None:
        entry["permissionDecision"] = decision
    return entry


def make_use(call_id: str, command: str, cwd: str = "/work") -> dict[str, Any]:
    part = {"type": "tool_use", "id": call_id, "name": "Bash", "input": {"command": command}}

    return {"type": "assistant", "cwd": cwd, "message": {"role": "assistant", "content": [part]}}


def write_brief(folder: Path, session_id: str, first_line: str) -> str:
    """A transcript whose first prompt is a brief starting with this line."""
    entry = {"type": "user", "message": {"role": "user", "content": f"{first_line}\nbrief"}}
    path = folder / f"{session_id}.jsonl"

    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entry) + "\n", encoding=ENCODING)
    return str(path)


def write_empty_transcript(folder: Path, session_id: str) -> Path:
    path = folder / f"{session_id}.jsonl"

    path.write_text("", encoding=ENCODING)
    return path


def is_top_level(cli_session: str, transcript_path: str | None) -> bool:
    """A judgment of its own for each call, so each reads the app records as they are then."""
    is_top: bool = session_lineage.BriefLinks().is_top_level(cli_session, transcript_path)

    return is_top


class CallOutcomesTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.transcript = self.root / "transcript.jsonl"

    def write(self, *entries: dict[str, Any]) -> None:
        self.transcript.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding=ENCODING)

    def outcomes(self, *call_ids: str) -> dict[str, Any]:
        return session_lineage.read_call_outcomes(str(self.transcript), call_ids)

    def test_a_transcript_that_cannot_be_read_raises(self) -> None:
        with self.assertRaises(OSError):
            session_lineage.read_call_outcomes(str(self.root / "missing.jsonl"), [CALL_ID])

    def test_the_users_words_are_told_from_briefs_notices_summaries_and_results(self) -> None:
        """Only what the user typed, pasted, or picked counts, as the question log reads it (PR #179); a started brief,
        Orca's message notice, a summary, a hook's message, and a tool's result do not (review, 2026-12-21)."""

        def prompt(content: Any, **fields: Any) -> dict[str, Any]:
            return {"type": "user", "message": {"role": "user", "content": content}, **fields}

        notice = "You have 1 orchestration message. Run `orca orchestration check --terminal term_a`."
        result = [{"type": "tool_result", "tool_use_id": CALL_ID, "content": "done"}]
        others = [
            prompt("[STARTED BY SESSION abc]\nbrief"),
            prompt(notice),
            prompt("summary", isCompactSummary=True),
            prompt("hook", isMeta=True),
            prompt(result),
        ]

        self.write(*others)
        self.assertFalse(session_lineage.has_user_words(str(self.transcript)))
        self.write(*others, prompt("응 진행해줘"))
        self.assertTrue(session_lineage.has_user_words(str(self.transcript)))
        with self.assertRaises(OSError):
            session_lineage.has_user_words(str(self.root / "missing.jsonl"))

    def test_a_started_tab_with_only_teammate_messages_has_no_user_words(self) -> None:
        """The design tab's finished child on 2026-12-22 held, after its brief, only Orca's notices, a task
        notification, and five messages from its teammate, recorded as prompts with no origin and no meta mark; the
        user's words came only from another tab, so the child had none of its own and its starter may close it
        (session-management: a relayed answer is not the user's turn in the receiving session). A word the user typed
        among them still counts."""
        notice = "You have 1 orchestration message. Run `orca orchestration check --terminal term_a`."
        listed = {"role": "user", "content": [{"type": "text", "text": TEAMMATE_MESSAGE}]}
        entries = [
            {"type": "user", "message": {"role": "user", "content": "[STARTED BY SESSION abc]\nbrief"}},
            make_typed_entry(notice),
            make_teammate_entry(),
            {"type": "user", "message": {"role": "user", "content": "<task-notification>\n<task-id>t1</task-id>"}},
            make_teammate_entry(TEAMMATE_MESSAGES),
            {**make_teammate_entry(CROSS_SESSION_MESSAGES), "isMeta": True},
            make_teammate_entry(CROSS_SESSION_MESSAGES),
            make_teammate_entry(ORCA_CHAT_MESSAGE),
            {**make_teammate_entry(), "message": listed},
        ]

        self.write(*entries)
        self.assertFalse(session_lineage.has_user_words(str(self.transcript)))
        self.write(*entries, make_typed_entry(f"{TEAMMATE_MESSAGE}\n이거 무슨 말이야?"))
        self.assertTrue(session_lineage.has_user_words(str(self.transcript)))
        self.write(*entries, make_typed_entry("응 그렇게 해줘"))
        self.assertTrue(session_lineage.has_user_words(str(self.transcript)))

    def test_words_typed_during_a_turn_into_a_dialog_or_after_the_apps_reminder_are_the_users(self) -> None:
        """Claude Code records what the user types while a turn runs only as a queued command, and what they type into
        a permission dialog as a text part beside the tool's result, and the desktop app puts a reminder part of its
        own before what the user types; started child tabs on 2026-12-01 held the user's words only the first two ways,
        so they read as tabs the user never wrote in (master's check, 2026-12-22). Orca's notices, task notifications,
        and agents' messages queued the same way, a result alone, and the reminder alone stay program input."""
        notice = "You have 1 orchestration message. Run `orca orchestration check --terminal term_a`."
        result = {"type": "tool_result", "tool_use_id": CALL_ID, "content": ""}
        dialog_words = {"type": "text", "text": "이건 왜 허락을 받아야 하는 거지?"}
        entries = [
            {"type": "user", "message": {"role": "user", "content": [result]}},
            {"type": "user", "message": {"role": "user", "content": "[STARTED BY SESSION abc]\nbrief"}},
            make_queued_entry(notice),
            make_queued_entry("<task-notification>\n<task-id>t1</task-id>", "task-notification", "task-notification"),
            make_queued_entry(TEAMMATE_MESSAGE, origin="peer"),
            make_desktop_entry(notice),
        ]

        self.write(*entries)
        self.assertFalse(session_lineage.has_user_words(str(self.transcript)))
        self.write(*entries, make_queued_entry("메모리별로 몇 개까지 돌릴 수 있는지 알려줘"))
        self.assertTrue(session_lineage.has_user_words(str(self.transcript)))
        self.write(*entries, make_desktop_entry("네, 맞아요"))
        self.assertTrue(session_lineage.has_user_words(str(self.transcript)))
        self.write(*entries, {"type": "user", "message": {"role": "user", "content": [result, dialog_words]}})
        self.assertTrue(session_lineage.has_user_words(str(self.transcript)))

    def test_a_queued_message_of_notices_and_commands_alone_or_a_broken_line_holds_no_user_words(self) -> None:
        """Claude Code joins inputs queued during a turn with line breaks, so a session's `/rename` typed into its own
        tab after Orca's notice arrives as one message, which made two started tabs read as written in; and a line cut
        off or holding no entry is skipped, as before the queued reading, rather than stopping the check (master's
        check, 2026-12-22)."""
        notice = "You have 1 orchestration message. Run `orca orchestration check --terminal term_a`."
        renamed = f"{notice}\n/rename 작업 이름"
        broken_lines = ['{"type":"user","message":{"content":"hel', '["queued_command", "user"]', '"user"']

        self.write(make_queued_entry(renamed), make_queued_entry("/rename 작업 이름"))
        self.assertFalse(session_lineage.has_user_words(str(self.transcript)))
        for words in [f"{renamed}\n이것도 봐줘", f"{notice}\n\n이거 봐줘", "이거 봐줘\n/rename 작업 이름"]:
            with self.subTest(words=words):
                self.write(make_queued_entry(words))
                self.assertTrue(session_lineage.has_user_words(str(self.transcript)))
        self.transcript.write_text(
            "".join(line + "\n" for line in broken_lines[1:] + broken_lines[:1]), encoding=ENCODING
        )
        self.assertFalse(session_lineage.has_user_words(str(self.transcript)))
        with self.transcript.open("a", encoding=ENCODING) as stream:
            stream.write("\n" + json.dumps(make_typed_entry("응 그렇게 해줘")) + "\n")
        self.assertTrue(session_lineage.has_user_words(str(self.transcript)))

    def test_commands_the_user_ran_and_words_after_the_apps_note_are_the_users(self) -> None:
        """A `!` shell command and a slash command are recorded as tags rather than words, and the desktop app puts its
        note of the artifact the user is viewing before their words, so a finished tab the user only ran commands in,
        or wrote in while viewing an artifact, read as never written in (re-survey 2026-12-27: 282 shell commands, 40
        slash commands, and 3 such messages). A session's own `/rename`, alone or joined to Orca's notice during a
        turn, stays the session's; a question the user starts with a folder's slash during a turn is theirs."""
        brief = {"type": "user", "message": {"role": "user", "content": "[STARTED BY SESSION abc]\nbrief"}}
        caveat = {"type": "user", "isMeta": True, "message": {"role": "user", "content": "<local-command-caveat>"}}
        sessions_own = [
            brief,
            caveat,
            make_teammate_entry(make_slash_command_text("rename", "작업 이름")),
            make_queued_entry(f"{ORCA_NOTICE}\n{SESSION_RENAME}"),
            make_teammate_entry("<bash-stdout>On branch main</bash-stdout><bash-stderr></bash-stderr>"),
        ]
        users = {
            "shell command in the desktop app": make_desktop_entry(SHELL_COMMAND_TEXT),
            "shell command in a terminal": make_teammate_entry(SHELL_INPUT_TEXT),
            "slash command": make_teammate_entry(make_slash_command_text("model")),
            "skill command": make_teammate_entry(make_skill_command_text("code-plan", "계획")),
            "slash question during a turn": make_queued_entry("/tmp 폴더에 뭐 있어?"),
            "words after the app's note": make_typed_entry(APP_CONTEXT_WORDS),
            "words after the app's note in its own part": make_desktop_entry(APP_CONTEXT_WORDS),
        }

        self.write(*sessions_own)
        self.assertFalse(session_lineage.has_user_words(str(self.transcript)))
        for name, entry in users.items():
            with self.subTest(name=name):
                self.write(*sessions_own, entry)
                self.assertTrue(session_lineage.has_user_words(str(self.transcript)))

    def test_no_calls_read_nothing(self) -> None:
        self.assertEqual(session_lineage.read_call_outcomes(str(self.root / "missing.jsonl"), []), {})

    def test_each_way_a_permission_step_says_no_counts_as_turned_down(self) -> None:
        """The user's no, a dialog closed unanswered, a hook's refusal, and a setting's refusal, as Claude Code 2.1.337
        writes them (transcripts read 2026-12-06 and 2026-12-07)."""
        for rejection in REJECTIONS:
            with self.subTest(source=rejection["source"]):
                self.write(make_use(CALL_ID, "rm a"), make_result(CALL_ID, rejection))
                self.assertTrue(self.outcomes(CALL_ID)[CALL_ID].turned_down)

    def test_a_refusal_marked_as_after_the_call_ran_is_not_a_call_that_never_ran(self) -> None:
        """Claude Code marks the result of a script whose earlier calls may have run this way (binary read
        2026-12-07)."""
        after_run = {**make_result(CALL_ID, REJECTIONS[0]), "toolDenialAfterRun": True}

        self.write(after_run)
        self.assertFalse(self.outcomes(CALL_ID)[CALL_ID].turned_down)

    def test_only_calls_without_a_result_run_and_each_transcript_is_read_once(self) -> None:
        """A call still running has no result yet and counts; one that ended, whatever its result says, a refusal
        marked as after the call ran included, one named on a line that cannot be read, and every call of a transcript
        that cannot be read do not (follow-up of 2026-12-11)."""
        after_run = {**make_result(INNER_CALL_ID, REJECTIONS[0]), "toolDenialAfterRun": True}
        cut_line = json.dumps(make_result("toolu_cut")).rstrip("]}")
        reference = session_lineage.CallReference
        calls = [
            reference(CALL_ID, str(self.transcript)),
            reference(PLAIN_CALL_ID, str(self.transcript)),
            reference(APPROVED_CALL_ID, str(self.transcript)),
            reference(INNER_CALL_ID, str(self.transcript)),
            reference("toolu_cut", str(self.transcript)),
            reference(CALL_ID, str(self.root / "missing.jsonl")),
        ]

        self.write(make_use(PLAIN_CALL_ID, "ls"), make_result(CALL_ID, REJECTIONS[2]), make_result(APPROVED_CALL_ID))
        with self.transcript.open("a", encoding=ENCODING) as stream:
            stream.write(json.dumps(after_run) + "\n" + cut_line + "\n")
        with patch.object(session_lineage, "read_call_outcomes", wraps=session_lineage.read_call_outcomes) as reads:
            found = session_lineage.list_running_calls(calls)

        self.assertEqual(found, {calls[1]})
        self.assertEqual(reads.call_count, 2)

    def test_a_command_moved_to_the_background_still_runs(self) -> None:
        """Claude Code writes a result naming the background task as it moves a shell command there, and the command
        keeps running; any other result naming a task ends the call, so a shape misread only asks again."""
        error_part = {"type": "tool_result", "tool_use_id": "toolu_error", "content": "", "is_error": True}
        stopped = {**BACKGROUND_START, "interrupted": True}
        two_parts = [make_result(call_id)["message"]["content"][0] for call_id in ["toolu_two_parts", "toolu_other"]]
        results = {
            CALL_ID: {**make_result(CALL_ID), "toolUseResult": BACKGROUND_START},
            "toolu_refused": {**make_result("toolu_refused", REJECTIONS[0]), "toolUseResult": BACKGROUND_START},
            "toolu_stopped": {**make_result("toolu_stopped"), "toolUseResult": stopped},
            "toolu_not_shell": {**make_result("toolu_not_shell"), "toolUseResult": {"backgroundTaskId": "b1"}},
            "toolu_two_parts": {"type": "user", "message": {"content": two_parts}, "toolUseResult": BACKGROUND_START},
            "toolu_error": {"type": "user", "message": {"content": [error_part]}, "toolUseResult": BACKGROUND_START},
        }
        calls = [session_lineage.CallReference(call_id, str(self.transcript)) for call_id in results]

        self.write(*results.values())
        self.assertEqual(session_lineage.list_running_calls(calls), {calls[0]})

    def test_a_call_reference_names_the_transcript_that_records_the_call(self) -> None:
        """A subagent keeps its calls in a transcript of its own beside the session's; a transcript that does not
        exist, an input without a call id, and a subagent without a session id name no call."""
        main = write_empty_transcript(self.root, SESSION_ID)
        agent = self.root / SESSION_ID / "subagents" / "agent-a1.jsonl"
        base = {"tool_use_id": CALL_ID, "transcript_path": str(main), "session_id": SESSION_ID}
        reference = session_lineage.CallReference
        read = session_lineage.read_call_reference

        agent.parent.mkdir(parents=True)
        agent.touch()
        self.assertEqual(read(base), reference(CALL_ID, str(main)))
        self.assertEqual(read({**base, "agent_id": "a1"}), reference(CALL_ID, str(agent)))
        self.assertIsNone(read({**base, "agent_id": "a2"}))
        self.assertIsNone(read({**base, "agent_id": "a1", "session_id": None}))
        self.assertIsNone(read({**base, "agent_id": 1}))
        self.assertIsNone(read({**base, "agent_id": "../a1"}))
        self.assertIsNone(read({**base, "tool_use_id": None}))
        self.assertIsNone(read({**base, "transcript_path": str(self.root / "gone")}))

    def test_a_call_reference_reads_back_from_its_fields(self) -> None:
        call = session_lineage.CallReference(CALL_ID, str(self.transcript))

        self.assertEqual(session_lineage.CallReference.read_fields({"other": 1, **call.to_fields()}), call)
        self.assertIsNone(session_lineage.CallReference.read_fields({"call": CALL_ID}))
        self.assertIsNone(session_lineage.CallReference.read_fields({"call": 1, "transcript": "t"}))
        self.assertTrue(session_lineage.CallReference.has_damaged_fields({"call": 1, "transcript": "t"}))
        self.assertTrue(session_lineage.CallReference.has_damaged_fields({"call": CALL_ID}))
        self.assertFalse(session_lineage.CallReference.has_damaged_fields({"other": 1}))
        self.assertFalse(session_lineage.CallReference.has_damaged_fields(call.to_fields()))

    def test_only_a_rejected_result_of_the_same_call_counts(self) -> None:
        self.write(
            make_result(APPROVED_CALL_ID, REJECTIONS[0], text=f"mentions {CALL_ID} and {PLAIN_CALL_ID}"),
            make_result(CALL_ID, REJECTIONS[0]),
            make_result(APPROVED_CALL_ID, ACCEPT),
            make_result(PLAIN_CALL_ID),
        )
        found = self.outcomes(CALL_ID, PLAIN_CALL_ID, "toolu_never_written")

        self.assertTrue(found[CALL_ID].turned_down)
        self.assertFalse(found[PLAIN_CALL_ID].turned_down)
        self.assertEqual(found["toolu_never_written"], session_lineage.CallOutcome(False, None))

    def test_recorded_calls_are_read_with_their_input_and_folder_in_one_pass(self) -> None:
        inner = {"type": "tool_use", "id": INNER_CALL_ID, "name": "Bash", "input": {"command": "ls"}}
        other = {"type": "tool_use", "id": PLAIN_CALL_ID, "name": "Bash", "input": "not a mapping"}
        entry = {"type": "assistant", "cwd": "/work", "message": {"role": "assistant", "content": [other, inner]}}

        opened: list[Path] = []
        real_open = Path.open

        def count_open(path: Path, *arguments: Any, **options: Any) -> Any:
            opened.append(path)
            return real_open(path, *arguments, **options)

        self.write(make_result(CALL_ID, ACCEPT), make_use(CALL_ID, "git status", "/task"), entry)
        with patch.object(Path, "open", count_open):
            found = self.outcomes(CALL_ID, INNER_CALL_ID, PLAIN_CALL_ID)

        recorded = session_lineage.RecordedCall

        self.assertEqual(opened, [self.transcript])
        self.assertEqual(found[CALL_ID].recorded, recorded("Bash", {"command": "git status"}, "/task"))
        self.assertEqual(found[INNER_CALL_ID].recorded, recorded("Bash", {"command": "ls"}, "/work"))
        self.assertIsNone(found[PLAIN_CALL_ID].recorded)

    def test_an_id_that_begins_another_hides_neither(self) -> None:
        longer = f"{PLAIN_CALL_ID}_2"

        self.write(make_use(longer, "ls", "/task"), make_use(PLAIN_CALL_ID, "pwd", "/task"))
        found = self.outcomes(PLAIN_CALL_ID, longer)
        recorded = session_lineage.RecordedCall

        self.assertEqual(found[longer].recorded, recorded("Bash", {"command": "ls"}, "/task"))
        self.assertEqual(found[PLAIN_CALL_ID].recorded, recorded("Bash", {"command": "pwd"}, "/task"))

    def test_session_transcript_is_found_in_any_project_folder_by_its_exact_id(self) -> None:
        project = self.root / PROJECT_FOLDER

        project.mkdir(parents=True)
        found = write_empty_transcript(project, SESSION_ID)

        with patch.dict(os.environ, {CONFIG_VARIABLE: str(self.root)}):
            self.assertEqual(session_lineage.find_session_transcript(SESSION_ID), str(found))
            self.assertIsNone(session_lineage.find_session_transcript("*"))
            self.assertIsNone(session_lineage.find_session_transcript("local_missing"))

    def test_brief_links_lead_through_task_briefs_to_the_first_ancestor_only(self) -> None:
        """Each link is a brief that names its starter; ids compare in any case; a session that leads on its own by its
        brief or by a desktop-app record, the first one included, one the app puts under another session than its brief
        names, a missing, unmarked, or twice-recorded conversation,
        a loop, a session naming itself, and more than six sessions between lead to no ancestor (review, 2026-12-22)."""
        project = self.root / PROJECT_FOLDER
        names = [f"chain-{number}" for number in range(9)]
        top_level = {"sessionId": "local_x"}
        first_under = {"sessionId": "local_0", "spawnedFrom": {"sessionId": "local_1"}}
        second_under = {"sessionId": "local_1", "spawnedFrom": {"sessionId": names[2]}}
        elsewhere = {"sessionId": "local_0", "spawnedFrom": {"sessionId": "local_9"}}

        def chain(ancestors: set[str], records: dict[str, dict[str, Any]] | None = None) -> list[str] | None:
            found = records or {}

            with (
                patch.object(session_lineage, "_read_app_records", return_value=[]),
                patch.object(session_lineage, "_find_app_record", side_effect=lambda name, _: found.get(name)),
            ):
                links: list[str] | None = session_lineage.BriefLinks().find_chain(names[0], ancestors)
            return links

        for session, starter in zip(names, names[1:]):
            write_brief(project, session, session_lineage.make_starter_line(starter))
        with patch.dict(os.environ, {CONFIG_VARIABLE: str(self.root)}):
            self.assertEqual(chain({names[1]}), [])
            self.assertEqual(chain({names[3].upper()}), names[1:3])
            self.assertEqual(chain({names[3], names[2]}), [names[1]])
            self.assertEqual(chain({names[7]}), names[1:7])
            self.assertIsNone(chain({names[8]}))
            self.assertIsNone(chain({"elsewhere"}))
            self.assertIsNone(chain({names[1]}, {names[0]: top_level}))
            self.assertIsNone(chain({names[2]}, {names[1]: top_level}))
            self.assertEqual(chain({names[3]}, {names[0]: first_under, names[1]: second_under}), names[1:3])
            self.assertIsNone(chain({names[2]}, {names[0]: elsewhere}))
            self.assertIsNone(chain({names[3]}, {names[1]: elsewhere}))
            write_brief(project, names[2], session_lineage.make_top_level_line(names[3]))
            self.assertIsNone(chain({names[3]}))
            self.assertEqual(chain({names[2]}), [names[1]])
            for first in (session_lineage.make_starter_line(names[1]), session_lineage.make_starter_line(names[2])):
                with self.subTest(first=first):
                    write_brief(project, names[2], first)
                    self.assertIsNone(chain({names[3]}))
            write_brief(project, names[0], session_lineage.make_starter_line(names[0]))
            self.assertIsNone(chain({names[0]}))
            write_brief(project, names[0], session_lineage.make_starter_line(names[1]))
            write_brief(project, names[2], "no mark")
            self.assertIsNone(chain({names[3]}))
            write_brief(self.root / OTHER_PROJECT_FOLDER, names[1], session_lineage.make_starter_line(names[3]))
            self.assertIsNone(chain({names[3]}))
            (project / f"{names[1]}.jsonl").unlink()
            self.assertEqual(chain({names[3]}), [names[1]])

    def test_only_a_transcript_one_searchable_folder_holds_names_a_session(self) -> None:
        """A copy under the same id in a second folder could stand in for the real one, and a folder that cannot be
        searched could hold one, also under the id in other letters, which a file system that tells case apart keeps
        apart from it, even in the same folder (review, 2026-12-22); an id in capitals finds the transcript named in
        lower case."""
        only = session_lineage.find_only_session_transcript
        closed = self.root / "projects" / "zzz"
        other = self.root / OTHER_PROJECT_FOLDER

        (self.root / PROJECT_FOLDER).mkdir(parents=True)
        found = write_empty_transcript(self.root / PROJECT_FOLDER, SESSION_ID)
        with patch.dict(os.environ, {CONFIG_VARIABLE: str(self.root)}):
            self.assertEqual(only(SESSION_ID), str(found))
            self.assertIsNotNone(only(SESSION_ID.upper()))
            self.assertIsNone(only("missing"))
            closed.mkdir()
            closed.chmod(0)
            self.addCleanup(closed.chmod, 0o700)
            self.assertIsNone(only(SESSION_ID))
            closed.chmod(0o700)
            other.mkdir(parents=True)
            for copy_id in (SESSION_ID, SESSION_ID.upper()):
                with self.subTest(copy_id=copy_id):
                    copy = write_empty_transcript(other, copy_id)

                    self.assertIsNone(only(SESSION_ID))
                    copy.unlink()
            twin = write_empty_transcript(self.root / PROJECT_FOLDER, SESSION_ID.upper())
            self.assertEqual(only(SESSION_ID) is None, not twin.samefile(found))

    def test_brief_links_read_again_a_lookup_that_failed(self) -> None:
        """A lookup that raises is not kept, so the next tab that needs it fails again rather than finding nothing
        (review, 2026-12-22), while the records one judgment has read serve its top-level check too (master's check,
        2026-12-22)."""
        links = session_lineage.BriefLinks()
        failure = session_lineage.SessionRecordError("a record cannot be read")

        with (
            patch.dict(os.environ, {CONFIG_VARIABLE: str(self.root), session_lineage.HOST_SESSION_VARIABLE: ""}),
            patch.object(session_lineage, "_read_app_records", side_effect=[failure, []]) as read,
        ):
            self.assertRaises(session_lineage.SessionRecordError, links.find_chain, SESSION_ID, {"x"})
            self.assertIsNone(links.find_chain(SESSION_ID, {"x"}))
            self.assertFalse(links.is_top_level(SESSION_ID, None))
            self.assertEqual(read.call_count, 2)

    def test_an_app_id_is_matched_by_name_and_never_as_a_file_name_pattern(self) -> None:
        """A text such as `local_*` named every record before the review of 2026-12-29."""
        records = self.root / "records"
        path = records / "group" / "folder" / "local_self.json"
        own = {"sessionId": "local_self", "cliSessionId": SESSION_ID}

        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(own), encoding=ENCODING)
        with patch.object(session_lineage, "_get_records_directory", return_value=records):
            self.assertEqual(session_lineage.find_session_record("local_self"), own)
            for pattern in ("local_*", "local_sel?", "local_[s]elf"):
                with self.subTest(pattern=pattern):
                    self.assertIsNone(session_lineage.find_session_record(pattern))

    def test_an_app_record_that_cannot_be_read_leaves_the_session_unknown(self) -> None:
        """Any record, a half-written one that does not name the session yet included, or a folder of them that cannot
        be read could be the one that names the session, so reading them fails rather than reading as no record, and two
        records naming it leave it unknown (review, 2026-12-22); ids match in any case."""
        records = self.root / "records"
        path = records / "group" / "folder" / "local_self.json"
        other = records / "group" / "older" / "local_old.json"
        own = {"sessionId": "local_self", "cliSessionId": SESSION_ID}
        read = session_lineage._read_app_records
        broken = ["", '{"sessionId": "local_old"', f'{{"cliSessionId": "{SESSION_ID}"', "[]", "null"]

        path.parent.mkdir(parents=True)
        other.parent.mkdir(parents=True)
        with patch.object(session_lineage, "_get_records_directory", return_value=records):
            self.assertEqual(read(), [])
            path.write_text(json.dumps(own), encoding=ENCODING)
            self.assertEqual(session_lineage._find_app_record(SESSION_ID.upper(), read()), own)
            self.assertIsNone(session_lineage._find_app_record("missing", read()))
            for text in broken:
                with self.subTest(text=text):
                    other.write_text(text, encoding=ENCODING)
                    self.assertRaises(session_lineage.SessionRecordError, read)
            other.write_text(json.dumps({**own, "sessionId": "local_old"}), encoding=ENCODING)
            self.assertRaises(session_lineage.SessionRecordError, session_lineage._find_app_record, SESSION_ID, read())
            other.unlink()
            for locked in (path, path.parent, records / "group"):
                with self.subTest(locked=locked.name):
                    locked.chmod(0)
                    self.addCleanup(locked.chmod, 0o700)
                    self.assertRaises(session_lineage.SessionRecordError, read)
                    locked.chmod(0o700)

    def test_the_current_session_is_top_level_only_when_no_starter_is_recorded_above_it(self) -> None:
        """The desktop app's record decides when there is one, found by the app's id or, for an app session resumed in
        a terminal, by the Claude Code id, and each record found must put it under no session; a desktop session whose
        record cannot be found is not top level, and two records naming it or one that cannot be read leave it unknown;
        otherwise the brief decides: none or a top-level mark is, a starter line, a transcript that cannot be read, and
        a line before the first prompt that does not read are not."""
        project = self.root / PROJECT_FOLDER
        records = self.root / "records"
        record_path = records / "group" / "folder" / "local_self.json"
        started = session_lineage.make_starter_line("x")
        briefs = [("brief", True), (session_lineage.make_top_level_line("x"), True), (started, False)]
        own_record = {"sessionId": "local_self", "cliSessionId": SESSION_ID}
        under = {**own_record, "spawnedFrom": {"sessionId": "local_up"}}
        old_path = records / "group" / "older" / "local_old.json"
        corrupt = project / "corrupt.jsonl"

        record_path.parent.mkdir(parents=True)
        old_path.parent.mkdir(parents=True)
        with patch.object(session_lineage, "_get_records_directory", return_value=records):
            with patch.dict(os.environ, {session_lineage.HOST_SESSION_VARIABLE: ""}):
                for first, expected in briefs:
                    with self.subTest(first=first):
                        self.assertEqual(is_top_level(SESSION_ID, write_brief(project, SESSION_ID, first)), expected)
                self.assertFalse(is_top_level(SESSION_ID, str(project / "missing.jsonl")))
                self.assertFalse(is_top_level(SESSION_ID, None))
                plain = Path(write_brief(project, "plain", "brief")).read_text(encoding=ENCODING)

                corrupt.write_text("{not json\n" + plain, encoding=ENCODING)
                self.assertFalse(is_top_level(SESSION_ID, str(corrupt)))
                record_path.write_text(json.dumps(under), encoding=ENCODING)
                self.assertFalse(is_top_level(SESSION_ID, write_brief(project, SESSION_ID, "brief")))
                record_path.write_text(json.dumps(own_record), encoding=ENCODING)
                self.assertTrue(is_top_level(SESSION_ID, write_brief(project, SESSION_ID, started)))
            with patch.dict(os.environ, {session_lineage.HOST_SESSION_VARIABLE: "local_self"}):
                transcript = write_brief(project, SESSION_ID, started)

                self.assertTrue(is_top_level(SESSION_ID, transcript))
                record_path.write_text(json.dumps(under), encoding=ENCODING)
                self.assertFalse(is_top_level(SESSION_ID, transcript))
                record_path.write_text(json.dumps({"sessionId": "local_self"}), encoding=ENCODING)
                old_path.write_text(json.dumps({**under, "sessionId": "local_old"}), encoding=ENCODING)
                self.assertFalse(is_top_level(SESSION_ID, transcript))
                old_path.write_text(json.dumps({"sessionId": "local_self"}), encoding=ENCODING)
                self.assertRaises(session_lineage.SessionRecordError, is_top_level, SESSION_ID, transcript)
                old_path.write_text('{"sessionId": "local_o', encoding=ENCODING)
                self.assertRaises(session_lineage.SessionRecordError, is_top_level, SESSION_ID, transcript)
                old_path.unlink()
                record_path.unlink()
                self.assertFalse(is_top_level(SESSION_ID, write_brief(project, SESSION_ID, "brief")))

    def test_the_start_of_an_id_names_the_one_session_whose_id_it_starts(self) -> None:
        """As Git takes a unique start of a commit id and refuses an ambiguous one (2026-12-14), and takes no other
        text than a whole id, its start, or the app's id, since a made-up name would record an owner no session is
        (follow-up of 2026-12-08)."""
        project = self.root / PROJECT_FOLDER
        twin = f"{SESSION_ID[:9]}ffff-4c5d-8e9f-0a1b2c3d4e5f"
        refused = [
            SESSION_ID[:8],
            SESSION_ID[:4],
            UNKNOWN_ID_START,
            "",
            f" {SESSION_ID}",
            "term_6b1d0c2e",
            "TERM_6B1D0C2E",
            SESSION_ID.replace("-", ""),
            "6b1d0c2-e1f3a",
            f"{SESSION_ID}0",
            "dev tab",
            f"dev tab ({SESSION_ID[:8]})",
            f"{SESSION_ID[:9]}…",
            f"{SESSION_ID[:9]}...",
            "session-own",
            "ttogallae-dev",
            "local_",
            "local_a b",
            "LOCAL_abc",
            "local_abc…",
            "local_abc...",
            "local_…",
            "local_*",
            "local_a/b",
            "local_../x",
        ]
        complete = session_lineage.complete_session_id

        project.mkdir(parents=True)
        for name in (SESSION_ID, twin):
            write_empty_transcript(project, name)
        with patch.dict(os.environ, {CONFIG_VARIABLE: str(self.root)}):
            self.assertEqual(complete(SESSION_ID[:13]), SESSION_ID)
            self.assertEqual(complete(SESSION_ID[:13].upper()), SESSION_ID)
            self.assertEqual(complete(SESSION_ID.upper()), SESSION_ID)
            for kept in (SESSION_ID, "local_abc", f"local_{SESSION_ID}"):
                self.assertEqual(complete(kept), kept)
            for text in refused:
                with self.subTest(text=text), self.assertRaises(session_lineage.SessionIdError):
                    complete(text)

    def test_a_running_session_without_a_transcript_counts_among_the_ids_a_start_may_name(self) -> None:
        """A session that has not finished its first turn may have no transcript yet (review, 2026-12-14)."""
        project = self.root / PROJECT_FOLDER
        running = self.root / RUNNING_SESSIONS_FOLDER
        alone = "9a8b7c6d-1f3a-4c5d-8e9f-0a1b2c3d4e5f"
        twin = f"{SESSION_ID[:9]}eeee-4c5d-8e9f-0a1b2c3d4e5f"
        complete = session_lineage.complete_session_id

        project.mkdir(parents=True)
        running.mkdir()
        write_empty_transcript(project, SESSION_ID)
        for number, name in enumerate((alone, twin.upper()), start=1):
            (running / f"{number}.json").write_text(json.dumps({"pid": number, "sessionId": name}), encoding=ENCODING)
        with patch.dict(os.environ, {CONFIG_VARIABLE: str(self.root)}):
            self.assertEqual(complete(alone[:8]), alone)
            with self.assertRaises(session_lineage.SessionIdError):
                complete(SESSION_ID[:8])

    def test_a_transcript_named_in_capitals_completes_to_the_id_in_lower_case(self) -> None:
        """Claude Code takes an id in any case, so a transcript or a running session may name it in capitals, and both
        name one session (review, 2026-12-14)."""
        project = self.root / PROJECT_FOLDER
        running = self.root / RUNNING_SESSIONS_FOLDER

        project.mkdir(parents=True)
        running.mkdir()
        write_empty_transcript(project, SESSION_ID.upper())
        with patch.dict(os.environ, {CONFIG_VARIABLE: str(self.root)}):
            self.assertEqual(session_lineage.complete_session_id(SESSION_ID[:8]), SESSION_ID)
            (running / "1.json").write_text(json.dumps({"pid": 1, "sessionId": SESSION_ID}), encoding=ENCODING)
            self.assertEqual(session_lineage.complete_session_id(SESSION_ID[:8]), SESSION_ID)

    @unittest.skipIf(os.geteuid() == 0, "the superuser lists every folder")
    def test_a_start_is_refused_while_a_folder_that_could_hold_its_session_cannot_be_listed(self) -> None:
        """A transcript or a running session there could share the start, and a record keeps its text (review,
        2026-12-14: a folder the transcript search could not list was skipped without a word)."""
        project = self.root / PROJECT_FOLDER
        hidden = self.root / OTHER_PROJECT_FOLDER
        running = self.root / RUNNING_SESSIONS_FOLDER

        for folder in (project, hidden, running):
            folder.mkdir(parents=True)
        write_empty_transcript(project, SESSION_ID)
        with patch.dict(os.environ, {CONFIG_VARIABLE: str(self.root)}):
            for folder in (hidden, hidden.parent, running):
                with self.subTest(folder=folder.name):
                    folder.chmod(0)
                    try:
                        with self.assertRaises(session_lineage.SessionIdError):
                            session_lineage.complete_session_id(SESSION_ID[:8])
                        self.assertEqual(session_lineage.complete_recorded_session_id(SESSION_ID[:8]), SESSION_ID[:8])
                    finally:
                        folder.chmod(0o755)


TURN_END = {"type": "system", "subtype": "turn_duration", "version": "2.1.357"}
FINISHED_ANSWER = {"type": "assistant", "message": {"role": "assistant", "stop_reason": "end_turn"}}
NEXT_PROMPT = {"type": "user", "message": {"role": "user", "content": "next"}}


class TurnEndTest(unittest.TestCase):
    """Whether a conversation's last turn ended with no background work left, by the transcript Claude Code writes
    (2.1.350 transcripts, read 2026-12-29)."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / f"{SESSION_ID}.jsonl"

    def ended(self, entries: list[dict[str, Any]]) -> bool:
        self.path.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding=ENCODING)
        return session_lineage.has_turn_ended(str(self.path))

    def test_a_turns_end_with_nothing_counted_ends_it(self) -> None:
        summary = {"type": "user", "isCompactSummary": True, "message": {"role": "user", "content": "summary"}}
        side = {**FINISHED_ANSWER, "isSidechain": True}
        hook = {"type": "system", "subtype": "stop_hook_summary"}
        cases = [
            ([NEXT_PROMPT, FINISHED_ANSWER, hook, TURN_END], True),
            ([NEXT_PROMPT, TURN_END, summary, side, {"type": "attachment"}], True),
            ([TURN_END, {**TURN_END, "pendingBackgroundAgentCount": 0}], True),
            ([TURN_END, {**TURN_END, "pendingBackgroundAgentCount": 2}], False),
            ([TURN_END, {**TURN_END, "pendingWorkflowCount": 1}], False),
            ([{**TURN_END, "version": "2.1.349"}], False),
            ([{**TURN_END, "version": "2.1.x"}], False),
            ([{key: value for key, value in TURN_END.items() if key != "version"}], False),
            ([TURN_END, NEXT_PROMPT], False),
            ([TURN_END, FINISHED_ANSWER], False),
            ([], False),
        ]

        for entries, expected in cases:
            with self.subTest(entries=entries):
                self.assertEqual(self.ended(entries), expected)

    def test_a_turns_end_beyond_the_read_tail_or_an_unreadable_transcript_does_not_end_it(self) -> None:
        filler = {"type": "attachment", "text": "x" * 1000}

        with (
            patch.object(session_lineage, "_TRANSCRIPT_CHUNK_BYTES", 256),
            patch.object(session_lineage, "_TRANSCRIPT_TAIL_BYTES", 2048),
        ):
            self.assertFalse(self.ended([TURN_END, *[filler] * 4]))
            self.assertTrue(self.ended([filler, TURN_END]))
        self.path.unlink()
        self.assertRaises(OSError, session_lineage.has_turn_ended, str(self.path))

    def test_a_last_line_still_being_written_does_not_end_it(self) -> None:
        """Claude Code may be writing the next line when the transcript is read (review of the code, 2026-12-29)."""
        whole = json.dumps(TURN_END)

        self.path.write_text(f"{whole}\n{json.dumps(NEXT_PROMPT)[:20]}", encoding=ENCODING)
        self.assertFalse(session_lineage.has_turn_ended(str(self.path)))
        self.path.write_text(whole, encoding=ENCODING)
        self.assertTrue(session_lineage.has_turn_ended(str(self.path)))


class RunningSessionTest(unittest.TestCase):
    """The files Claude Code 2.1.337 keeps in its config folder's sessions folder while a process runs a conversation,
    named after the process id (files read 2026-12-07)."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.folder = self.root / RUNNING_SESSIONS_FOLDER
        patcher = patch.dict(os.environ, {CONFIG_VARIABLE: str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, pid: int, **fields: Any) -> Path:
        path = self.folder / f"{pid}.json"
        record = {"pid": pid, "sessionId": SESSION_ID, "status": "idle", **fields}

        self.folder.mkdir(exist_ok=True)
        path.write_text(json.dumps(record), encoding=ENCODING)
        return path

    def ended_pid(self) -> int:
        process = subprocess.Popen(["true"])

        process.wait()
        return process.pid

    def test_the_conversation_is_found_by_its_id_in_any_case(self) -> None:
        """Claude Code reads a session id in any case (review, 2026-12-08)."""
        self.write(os.getpid())

        self.assertIsNotNone(session_lineage.find_running_session(SESSION_ID.upper()))

    def test_no_folder_or_no_file_names_no_running_session(self) -> None:
        self.assertIsNone(session_lineage.find_running_session(SESSION_ID))
        self.write(os.getpid(), sessionId="another")
        self.assertIsNone(session_lineage.find_running_session(SESSION_ID))

    def test_a_file_whose_process_runs_names_it_with_its_status(self) -> None:
        expected = session_lineage.RunningSession(os.getpid(), "busy", SESSION_ID)

        self.write(os.getpid(), status="busy")
        self.assertEqual(session_lineage.find_running_session(SESSION_ID), expected)

    def test_a_process_names_the_conversation_its_file_records(self) -> None:
        """A terminal's Claude Code process is found by its process id, the name of the file it keeps while it runs;
        a process without a file, a file naming another process, and one left by an ended process name none."""
        expected = session_lineage.RunningSession(os.getpid(), "busy", SESSION_ID)
        ended = self.ended_pid()
        other_process_record = {"pid": os.getpid(), "sessionId": SESSION_ID}

        self.assertIsNone(session_lineage.find_process_session(os.getpid()))
        self.write(os.getpid(), status="busy")
        self.assertEqual(session_lineage.find_process_session(os.getpid()), expected)
        self.write(ended)
        self.assertIsNone(session_lineage.find_process_session(ended))
        (self.folder / f"{ended}.json").write_text(json.dumps(other_process_record), encoding=ENCODING)
        self.assertIsNone(session_lineage.find_process_session(ended))

    def test_a_file_without_a_conversation_id_names_none(self) -> None:
        """An empty id would look for a transcript named only by its suffix (review, 2026-12-21)."""
        self.write(os.getpid(), sessionId="")

        self.assertIsNone(session_lineage.find_process_session(os.getpid()))

    def test_only_known_statuses_count_as_at_work(self) -> None:
        """A status a later Claude Code may write is neither at work nor between turns (review, 2026-12-21)."""
        cases = {"busy": True, "waiting": True, "shell": True, "idle": False, "ready": False, "": False}

        for status, expected in cases.items():
            with self.subTest(status=status):
                session = session_lineage.RunningSession(os.getpid(), status, SESSION_ID)

                self.assertEqual(session.is_working, expected)
                self.assertEqual(session.is_idle, status == "idle")

    def test_a_file_whose_process_ended_names_none(self) -> None:
        self.write(self.ended_pid())

        self.assertIsNone(session_lineage.find_running_session(SESSION_ID))

    def test_a_process_id_given_to_a_program_started_at_another_moment_names_none(self) -> None:
        """After a restart the system can give the same id to another program, whose start differs."""
        with patch.object(session_lineage, "_read_process_start", return_value="12345"):
            self.write(os.getpid(), procStart="999")
            self.assertIsNone(session_lineage.find_running_session(SESSION_ID))
            self.write(os.getpid(), procStart="12345")
            self.assertIsNotNone(session_lineage.find_running_session(SESSION_ID))

    def test_a_start_that_cannot_be_read_counts_as_the_same_process(self) -> None:
        with patch.object(session_lineage, "_read_process_start", return_value=None):
            self.write(os.getpid(), procStart="999")
            self.assertIsNotNone(session_lineage.find_running_session(SESSION_ID))

    def test_the_start_is_read_as_claude_code_writes_it(self) -> None:
        start = session_lineage._read_process_start(os.getpid())

        self.assertTrue(start)
        self.assertEqual(start, session_lineage._read_process_start(os.getpid()))

    def test_a_status_between_turns_is_idle(self) -> None:
        self.assertTrue(session_lineage.RunningSession(1, "idle", SESSION_ID).is_idle)
        for status in ("busy", "waiting", "shell", ""):
            with self.subTest(status=status):
                self.assertFalse(session_lineage.RunningSession(1, status, SESSION_ID).is_idle)

    def test_a_file_written_where_process_ids_differ_raises(self) -> None:
        """Claude Code counts a session recorded in another process-id space, such as a container sharing the config
        folder, as running, and this computer cannot check its process (review, 2026-12-07)."""
        here = session_lineage._read_pid_domain()

        self.write(os.getpid(), pidDomain=here, status="busy")
        self.assertEqual(
            session_lineage.find_running_session(SESSION_ID),
            session_lineage.RunningSession(os.getpid(), "busy", SESSION_ID),
        )
        self.write(self.ended_pid(), pidDomain=f"{here}-elsewhere")
        with self.assertRaises(OSError):
            session_lineage.find_running_session(SESSION_ID)

    def test_the_process_id_space_is_read_as_claude_code_builds_it(self) -> None:
        domain = session_lineage._read_pid_domain()

        if sys.platform.startswith("linux"):
            machine = Path("/etc/machine-id").read_text(encoding=ENCODING).strip()

            self.assertEqual(domain, f"linux:{machine}:{os.readlink('/proc/self/ns/pid')}")
        else:
            self.assertEqual(domain, sys.platform)

    def test_a_mac_reads_its_process_id_space_as_its_files_record_it(self) -> None:
        """Every running-session file on the Mac records "darwin" (Claude Code 2.1.332 to 2.1.346, read 2026-12-14),
        and "linux" there made every close of a child's terminal ask (2026-12-14)."""
        session_lineage._read_pid_domain.cache_clear()
        self.addCleanup(session_lineage._read_pid_domain.cache_clear)
        with patch.object(session_lineage, "is_linux", return_value=False), patch.object(sys, "platform", "darwin"):
            self.assertEqual(session_lineage._read_pid_domain(), "darwin")

    def test_an_unreadable_file_raises_only_while_its_process_runs(self) -> None:
        self.folder.mkdir()
        (self.folder / f"{self.ended_pid()}.json").write_text("{not json", encoding=ENCODING)
        self.assertIsNone(session_lineage.find_running_session(SESSION_ID))
        (self.folder / f"{os.getpid()}.json").write_text("{not json", encoding=ENCODING)
        with self.assertRaises(OSError):
            session_lineage.find_running_session(SESSION_ID)


class SessionProcessesTest(unittest.TestCase):
    """Processes whose command line names a conversation, as a Claude Code process resuming it does even when it
    keeps no running-session file (review, 2026-12-07)."""

    def start(self, *words: str) -> subprocess.Popen[bytes]:
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", *words])

        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def test_a_running_program_that_names_the_conversation_is_found(self) -> None:
        """Also as `-r<id>` in one word and in upper case, as Claude Code reads them (review, 2026-12-08)."""
        holders = [
            self.start("--resume", HELD_SESSION_ID),
            self.start(f"-r{HELD_SESSION_ID}"),
            self.start(HELD_SESSION_ID.upper()),
        ]
        longer = self.start(f"{HELD_SESSION_ID}-x")
        found = session_lineage.list_session_processes(HELD_SESSION_ID)

        self.assertEqual([holder.pid in found for holder in holders], [True, True, True])
        self.assertNotIn(longer.pid, found)
        self.assertNotIn(os.getpid(), found)

    def test_processes_that_cannot_be_listed_raise(self) -> None:
        with (
            patch.object(integration_commands.subprocess, "run", side_effect=OSError("no ps")),
            self.assertRaises(integration_commands.CommandError),
        ):
            session_lineage.list_session_processes(SESSION_ID)


class ProcessRunningTest(unittest.TestCase):
    """The one signal-0 judgment the session lineage and the folder owner share, and the copy the lone session-state
    reader keeps (review, 2026-12-07)."""

    def test_only_a_missing_process_reads_as_ended(self) -> None:
        for error, expected in SIGNAL_ANSWERS:
            with self.subTest(error=error), patch.object(os, "kill", side_effect=error) as kill:
                self.assertIs(integration_commands.is_process_running(PROCESS_ID), expected)
                kill.assert_called_once_with(PROCESS_ID, 0)

    def test_a_number_no_process_can_have_runs_none_and_sends_no_signal(self) -> None:
        for pid in NO_PROCESS_IDS:
            with self.subTest(pid=pid), patch.object(os, "kill") as kill:
                self.assertFalse(integration_commands.is_process_running(pid))
                kill.assert_not_called()

    def test_this_process_runs_and_an_ended_one_does_not(self) -> None:
        process = subprocess.Popen(["true"])

        process.wait()
        self.assertTrue(integration_commands.is_process_running(os.getpid()))
        self.assertFalse(integration_commands.is_process_running(process.pid))

    def test_the_session_state_reader_keeps_the_same_judgment(self) -> None:
        """The reader runs alone with `python3 -I`, so it keeps a copy that must give the same answers."""
        session_states = load_script("session_states")

        for error, _ in SIGNAL_ANSWERS:
            with self.subTest(error=error), patch.object(os, "kill", side_effect=error):
                self.assertIs(session_states._is_alive(PROCESS_ID), integration_commands.is_process_running(PROCESS_ID))
        for pid in NO_PROCESS_IDS:
            with self.subTest(pid=pid), patch.object(os, "kill"):
                self.assertIs(session_states._is_alive(pid), integration_commands.is_process_running(pid))


if __name__ == "__main__":
    unittest.main()
