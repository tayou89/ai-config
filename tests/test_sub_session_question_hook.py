#!/usr/bin/env python3
"""Tests for scripts/sub-session-question-hook.py.

Each test runs the hook as Claude Code would, with the hook input on stdin
and the home folder pointed at a temporary folder holding fake app session
records and a fake transcript whose first prompt may carry a starter line,
so nothing on this computer is read.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = REPOSITORY_ROOT / "scripts" / "sub-session-question-hook.py"
RECORDS_PATH = Path("Library") / "Application Support" / "Claude" / "claude-code-sessions" / "account" / "org"
ENCODING = "utf-8"
HOST_SESSION_VARIABLE = "CLAUDE_CODE_HOST_SESSION_ID"
SWITCH_VARIABLE = "SUB_SESSION_QUESTION"
NOTICE_TAG = "[SUB-SESSION QUESTION]"
ADVICE_TAG = "[SUB-SESSION ADVICE]"
STARTER_ID = "0a1b2c3d-0000-4000-8000-00000000000a"
STARTER_BRIEF = f'\n\n<pasted_content id="x">\n[STARTED BY SESSION {STARTER_ID}]\n\n# 작업\n조사합니다.\n</pasted_content>'
TOP_LEVEL_BRIEF = f"[STARTED AS TOP-LEVEL BY SESSION {STARTER_ID}]\n새 마스터입니다."
PLAIN_BRIEF = "설정 하나를 바꿔 주세요."
ADVICE_MESSAGE = "끝났습니다. 다음 작업 전에 `/clear`를 권합니다."
PARENT_SESSION = "local_parent"
CHILD_SESSION = "local_child"
QUESTION_INPUT = {
    "hook_event_name": "PreToolUse",
    "tool_name": "AskUserQuestion",
    "tool_input": {"questions": [{"question": "어느 쪽으로 할까요?", "header": "방향", "options": []}]},
}


class SubSessionQuestionHookTest(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self._home = Path(self._directory.name).resolve() / "home"
        self._records = self._home / RECORDS_PATH
        self._transcript = self._home / "transcript.jsonl"
        self._records.mkdir(parents=True)
        self._write_record(PARENT_SESSION)
        self._write_record(CHILD_SESSION, spawned_from=PARENT_SESSION)

    def tearDown(self) -> None:
        self._directory.cleanup()

    def test_question_dialog_in_a_started_session_is_denied(self) -> None:
        decision = json.loads(self._run_hook(CHILD_SESSION, QUESTION_INPUT))["hookSpecificOutput"]

        self.assertEqual(decision["hookEventName"], "PreToolUse")
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertTrue(decision["permissionDecisionReason"].startswith(NOTICE_TAG))
        self.assertIn("mcp__ccd_turn__wrap_up", decision["permissionDecisionReason"])

    def test_question_dialog_in_a_top_level_session_passes(self) -> None:
        self.assertEqual(self._run_hook(PARENT_SESSION, QUESTION_INPUT), "")

    def test_question_dialog_in_a_detached_session_passes(self) -> None:
        self._write_record(CHILD_SESSION, spawned_from=PARENT_SESSION, detached=True)

        self.assertEqual(self._run_hook(CHILD_SESSION, QUESTION_INPUT), "")

    def test_subagent_question_passes(self) -> None:
        self.assertEqual(self._run_hook(CHILD_SESSION, {**QUESTION_INPUT, "agent_id": "agent_1"}), "")

    def test_session_outside_the_app_passes(self) -> None:
        self.assertEqual(self._run_hook(None, QUESTION_INPUT), "")

    def test_session_without_its_own_record_passes(self) -> None:
        self.assertEqual(self._run_hook("local_unknown", QUESTION_INPUT), "")

    def test_other_tools_pass(self) -> None:
        wrap_up_input = {**QUESTION_INPUT, "tool_name": "mcp__ccd_turn__wrap_up"}

        self.assertEqual(self._run_hook(CHILD_SESSION, wrap_up_input), "")

    def test_switch_off_lets_the_dialog_through(self) -> None:
        self.assertEqual(self._run_hook(CHILD_SESSION, QUESTION_INPUT, {SWITCH_VARIABLE: "off"}), "")

    def test_other_events_pass(self) -> None:
        post_tool_input = {**QUESTION_INPUT, "hook_event_name": "PostToolUse"}

        self.assertEqual(self._run_hook(CHILD_SESSION, post_tool_input), "")

    def test_damaged_record_lets_the_dialog_through(self) -> None:
        (self._records / f"{CHILD_SESSION}.json").write_text("{not json", encoding=ENCODING)

        self.assertEqual(self._run_hook(CHILD_SESSION, QUESTION_INPUT), "")

    def test_record_that_is_not_an_object_lets_the_dialog_through(self) -> None:
        (self._records / f"{CHILD_SESSION}.json").write_text("[]", encoding=ENCODING)

        self.assertEqual(self._run_hook(CHILD_SESSION, QUESTION_INPUT), "")

    def test_empty_spawned_from_counts_as_top_level(self) -> None:
        record = {"sessionId": CHILD_SESSION, "spawnedFrom": None}

        (self._records / f"{CHILD_SESSION}.json").write_text(json.dumps(record), encoding=ENCODING)
        self.assertEqual(self._run_hook(CHILD_SESSION, QUESTION_INPUT), "")

    def test_question_dialog_in_a_briefed_terminal_session_is_denied_with_terminal_wording(self) -> None:
        self._write_transcript(STARTER_BRIEF)
        decision = json.loads(self._run_hook(None, self._with_transcript(QUESTION_INPUT)))["hookSpecificOutput"]

        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertTrue(decision["permissionDecisionReason"].startswith(NOTICE_TAG))
        self.assertNotIn("mcp__ccd_turn__wrap_up", decision["permissionDecisionReason"])
        self.assertIn("closing message", decision["permissionDecisionReason"])

    def test_question_dialog_in_an_unbriefed_terminal_session_passes(self) -> None:
        self._write_transcript(PLAIN_BRIEF)

        self.assertEqual(self._run_hook(None, self._with_transcript(QUESTION_INPUT)), "")

    def test_starter_line_that_is_not_on_its_own_line_does_not_count(self) -> None:
        self._write_transcript(f"이 줄은 [STARTED BY SESSION {STARTER_ID}] 를 인용합니다.")

        self.assertEqual(self._run_hook(None, self._with_transcript(QUESTION_INPUT)), "")

    def test_starter_line_after_other_text_does_not_count(self) -> None:
        self._write_transcript(f"# 작업\n[STARTED BY SESSION {STARTER_ID}]\n조사합니다.")

        self.assertEqual(self._run_hook(None, self._with_transcript(QUESTION_INPUT)), "")

    def test_session_started_as_top_level_passes(self) -> None:
        self._write_transcript(TOP_LEVEL_BRIEF)

        self.assertEqual(self._run_hook(None, self._with_transcript(QUESTION_INPUT)), "")
        self.assertEqual(self._run_hook(None, self._make_stop_input(ADVICE_MESSAGE)), "")

    def test_session_advice_with_a_korean_particle_is_continued(self) -> None:
        self._write_transcript(STARTER_BRIEF)
        messages = ["/clear로 비우시길 권합니다.", "/compact를 권합니다.", "/compact하시면 됩니다.", "`/clear`로 비우세요."]

        for message in messages:
            with self.subTest(message=message):
                self.assertEqual(json.loads(self._run_hook(None, self._make_stop_input(message)))["decision"], "block")

    def test_starter_line_in_a_later_message_does_not_count(self) -> None:
        self._write_transcript(PLAIN_BRIEF, STARTER_BRIEF)

        self.assertEqual(self._run_hook(None, self._with_transcript(QUESTION_INPUT)), "")

    def test_app_record_outranks_the_brief(self) -> None:
        self._write_transcript(STARTER_BRIEF)

        self.assertEqual(self._run_hook(PARENT_SESSION, self._with_transcript(QUESTION_INPUT)), "")

    def test_session_advice_in_a_briefed_session_is_continued(self) -> None:
        self._write_transcript(STARTER_BRIEF)
        output = json.loads(self._run_hook(None, self._make_stop_input(ADVICE_MESSAGE)))

        self.assertEqual(output["decision"], "block")
        self.assertTrue(output["reason"].startswith(ADVICE_TAG))

    def test_session_advice_in_an_app_child_session_is_continued(self) -> None:
        output = json.loads(self._run_hook(CHILD_SESSION, self._make_stop_input("다음은 /compact 를 권합니다.")))

        self.assertEqual(output["decision"], "block")

    def test_session_advice_in_a_top_level_session_passes(self) -> None:
        self._write_transcript(PLAIN_BRIEF)

        self.assertEqual(self._run_hook(None, self._make_stop_input(ADVICE_MESSAGE)), "")
        self.assertEqual(self._run_hook(PARENT_SESSION, self._make_stop_input(ADVICE_MESSAGE)), "")

    def test_closing_message_already_continued_once_passes(self) -> None:
        self._write_transcript(STARTER_BRIEF)
        stop_input = {**self._make_stop_input(ADVICE_MESSAGE), "stop_hook_active": True}

        self.assertEqual(self._run_hook(None, stop_input), "")

    def test_closing_message_without_the_commands_passes(self) -> None:
        self._write_transcript(STARTER_BRIEF)
        messages = ["작업 기록을 지우지 않고 남겼습니다.", "scripts/clear-cache.sh 와 src/compact 를 고쳤습니다.", "/compact-mode 설정"]

        for message in messages:
            with self.subTest(message=message):
                self.assertEqual(self._run_hook(None, self._make_stop_input(message)), "")

    def test_subagent_closing_message_passes(self) -> None:
        self._write_transcript(STARTER_BRIEF)

        self.assertEqual(self._run_hook(None, {**self._make_stop_input(ADVICE_MESSAGE), "agent_id": "agent_1"}), "")

    def test_switch_off_lets_the_closing_message_through(self) -> None:
        self._write_transcript(STARTER_BRIEF)

        self.assertEqual(self._run_hook(None, self._make_stop_input(ADVICE_MESSAGE), {SWITCH_VARIABLE: "off"}), "")

    def test_empty_input_shows_a_hook_error_and_lets_the_call_through(self) -> None:
        result = self._run_process(CHILD_SESSION, "")

        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("sub-session-question-hook:", result.stderr)

    def _write_transcript(self, *prompts: str) -> None:
        meta = {"type": "user", "isMeta": True, "timestamp": "2026-11-29T10:00:00Z", "message": {"content": "hook"}}
        entries = [meta, *({"type": "user", "message": {"role": "user", "content": prompt}} for prompt in prompts)]

        self._transcript.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding=ENCODING)

    def _with_transcript(self, hook_input: dict[str, Any]) -> dict[str, Any]:
        return {**hook_input, "transcript_path": str(self._transcript)}

    def _make_stop_input(self, message: str) -> dict[str, Any]:
        stop_input = {"hook_event_name": "Stop", "stop_hook_active": False, "last_assistant_message": message}

        return self._with_transcript(stop_input)

    def _write_record(self, session_id: str, spawned_from: str | None = None, detached: bool = False) -> None:
        record: dict[str, Any] = {"sessionId": session_id}

        if spawned_from is not None:
            record["spawnedFrom"] = {"sessionId": spawned_from, "sideSession": True}
        if detached:
            record["lineageDetached"] = True
        (self._records / f"{session_id}.json").write_text(json.dumps(record), encoding=ENCODING)

    def _run_hook(
        self,
        session_id: str | None,
        hook_input: dict[str, Any],
        extra_environment: dict[str, str] | None = None,
    ) -> str:
        result = self._run_process(session_id, json.dumps(hook_input), extra_environment)

        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def _run_process(
        self,
        session_id: str | None,
        stdin_text: str,
        extra_environment: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        removed = (HOST_SESSION_VARIABLE, SWITCH_VARIABLE)
        environment = {key: value for key, value in os.environ.items() if key not in removed}

        environment["HOME"] = str(self._home)
        if session_id is not None:
            environment[HOST_SESSION_VARIABLE] = session_id
        environment.update(extra_environment or {})
        return subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=stdin_text,
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )


if __name__ == "__main__":
    unittest.main()
