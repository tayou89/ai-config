#!/usr/bin/env python3
"""Tests for turning down dialogs nobody would see, in a session another session started and in any subagent.

`session_lineage.find_dialog_place` decides from the session's transcript, `dialog_relay.DialogCheck` turns a
guard's ask into a refusal, the guards keep no record of a dialog that was not shown, and
`sub-session-question-hook.py` turns down Claude Code's own dialogs on PermissionRequest. Transcripts are written in
Claude Code's line shapes: a prompt, words the user typed while a turn ran (a `queued_command` attachment), Orca
notices, and tool results. The case behind this check: three subagents of a master each waited two hours on a dialog
on 2026-12-23, more than an hour after the user's last words.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import SCRIPTS_DIRECTORY, load_script

session_lineage = load_script("session_lineage")
dialog_relay = load_script("dialog_relay")
hook_failure = load_script("hook_failure")
DialogPlace = session_lineage.DialogPlace
WINDOW = session_lineage.RECENT_WORDS_SECONDS

SUB_SESSION_HOOK = SCRIPTS_DIRECTORY / "sub-session-question-hook.py"
SHELL_GUARD = SCRIPTS_DIRECTORY / "shell-guard-hook.py"
ENCODING = "utf-8"
STARTER_ID = "0a1b2c3d-0000-4000-8000-00000000000a"
STARTER_BRIEF = (
    f'\n\n<pasted_content id="x">\n[STARTED BY SESSION {STARTER_ID}]\n\n# 작업\n조사합니다.\n</pasted_content>'
)
TOP_LEVEL_BRIEF = f"[STARTED AS TOP-LEVEL BY SESSION {STARTER_ID}]\n새 마스터입니다."
PLAIN_BRIEF = "설정 하나를 바꿔 주세요."
ORCA_NOTICE = "You have 1 orchestration message. Run `orca orchestration check --terminal term_1`."
TAG = "[SUB-SESSION QUESTION]"
PRODUCTION_COMMAND = "APP_MODE=live npm start"
PRODUCTION_WORDS = "APP_MODE=live"
SESSION_ID = "dialog-relay-test"
SUBAGENT = {"agent_id": "a1", "agent_type": "general-purpose"}
ASK_HOOKS = re.compile(r'Decision\.ASK|^_ASK = "ask"$|permissionDecision["\']?\s*[:=]\s*["\']ask["\']', re.MULTILINE)
CODEX_ARGUMENTS = ["hook", "--tool", "codex"]
GUARD_CASES = {
    "seen": (TOP_LEVEL_BRIEF, {}, ["hook"], "ask", True),
    "unseen": (STARTER_BRIEF, {}, ["hook"], "deny", False),
    "unseen subagent": (TOP_LEVEL_BRIEF, SUBAGENT, ["hook"], "deny", False),
    "codex": (TOP_LEVEL_BRIEF, {}, CODEX_ARGUMENTS, "ask", False),
}


def make_stamp(minutes_ago: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - minutes_ago * 60))


def prompt_line(text: str, minutes_ago: float, **extra: Any) -> dict[str, Any]:
    line = {"type": "user", "message": {"role": "user", "content": text}, "timestamp": make_stamp(minutes_ago)}

    return {**line, **extra}


def queued_line(text: str, minutes_ago: float) -> dict[str, Any]:
    attachment = {"type": "queued_command", "prompt": text, "commandMode": "prompt"}

    return {"type": "attachment", "attachment": attachment, "timestamp": make_stamp(minutes_ago)}


def result_line(minutes_ago: float) -> dict[str, Any]:
    content = [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "ok"}]

    return {"type": "user", "message": {"role": "user", "content": content}, "timestamp": make_stamp(minutes_ago)}


def assistant_line(minutes_ago: float) -> dict[str, Any]:
    message = {"role": "assistant", "content": [{"type": "text", "text": "진행합니다."}]}

    return {"type": "assistant", "message": message, "timestamp": make_stamp(minutes_ago)}


class TranscriptCase(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self.root = Path(self._directory.name).resolve()
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.root / "home")})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("CLAUDE_CODE_HOST_SESSION_ID", None)
        os.environ.pop("SUB_SESSION_QUESTION", None)

    def write(self, brief: str, *lines: dict[str, Any]) -> str:
        """A new transcript each time, so a test may hold several."""
        entries = [prompt_line(brief, 600), assistant_line(599), *lines]
        handle, path = tempfile.mkstemp(suffix=".jsonl", dir=self.root)

        with os.fdopen(handle, "w", encoding=ENCODING) as stream:
            stream.write("".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries))
        return path

    def place(self, brief: str, *lines: dict[str, Any], is_subagent: bool = False) -> DialogPlace:
        return session_lineage.find_dialog_place(self.write(brief, *lines), is_subagent, WINDOW)


class DialogPlaceTest(TranscriptCase):
    def test_a_top_level_sessions_own_calls_keep_their_dialogs(self) -> None:
        for name, brief in {"top-level": TOP_LEVEL_BRIEF, "no mark": PLAIN_BRIEF}.items():
            with self.subTest(name=name):
                self.assertEqual(self.place(brief, prompt_line("진행해 주세요", 120)), DialogPlace.SEEN)

    def test_a_started_session_whose_start_cannot_be_read_keeps_its_dialogs(self) -> None:
        for path in [None, str(self.root / "missing.jsonl")]:
            with self.subTest(path=path):
                self.assertEqual(session_lineage.find_dialog_place(path, False, WINDOW), DialogPlace.SEEN)

    def test_a_started_session_is_seen_only_within_minutes_of_the_users_words(self) -> None:
        cases = {
            "only its brief": ([], DialogPlace.UNSEEN),
            "typed a minute ago": ([prompt_line("이거 진행해 주세요", 1)], DialogPlace.SEEN),
            "typed eleven minutes ago": ([prompt_line("이거 진행해 주세요", 11)], DialogPlace.UNSEEN),
            "queued while the turn ran": (
                [prompt_line(ORCA_NOTICE, 3), queued_line("일단 띄워줘", 1)],
                DialogPlace.SEEN,
            ),
            "a notice after old words": (
                [prompt_line("진행해 주세요", 15), prompt_line(ORCA_NOTICE, 1)],
                DialogPlace.UNSEEN,
            ),
            # A session types a command into its own pane, as `/effort` to change its level, so no command counts.
            "a shell command run a minute ago": (
                [prompt_line("<bash-input>git status</bash-input><bash-stdout></bash-stdout>", 1)],
                DialogPlace.UNSEEN,
            ),
            "a session's effort command during the turn": ([queued_line("/effort", 1)], DialogPlace.UNSEEN),
            "a slash question during the turn": ([queued_line("/tmp 폴더에 뭐 있어?", 1)], DialogPlace.UNSEEN),
            "a session's rename joined to a notice": (
                [queued_line(f"{ORCA_NOTICE}\n/rename 작업 이름", 1)],
                DialogPlace.UNSEEN,
            ),
            "words after the desktop app's artifact note": (
                [prompt_line('<artifact-view-context artifact="a">\n</artifact-view-context>\n\n이거 고쳐 줘', 1)],
                DialogPlace.SEEN,
            ),
            "a clock five minutes behind": ([prompt_line("이거 진행해 주세요", -5)], DialogPlace.SEEN),
            "a clock an hour behind": ([prompt_line("이거 진행해 주세요", -60)], DialogPlace.UNSEEN),
        }

        for name, (lines, expected) in cases.items():
            with self.subTest(name=name):
                self.assertEqual(self.place(STARTER_BRIEF, *lines), expected)

    def test_a_subagent_is_judged_in_any_session(self) -> None:
        """On 2026-12-23 a master's subagents waited two hours on dialogs whose session's user had last written 100
        minutes and more before; the master's own calls keep their dialogs."""
        cases = {
            "user wrote a minute ago": ([prompt_line("진행해 주세요", 1)], DialogPlace.SEEN),
            "user wrote 100 minutes ago": (
                [prompt_line("진행해 주세요", 100), *[assistant_line(5)] * 3],
                DialogPlace.UNSEEN,
            ),
            "user never wrote": ([], DialogPlace.UNSEEN),
        }

        for name, (lines, expected) in cases.items():
            with self.subTest(name=name):
                self.assertEqual(self.place(TOP_LEVEL_BRIEF, *lines, is_subagent=True), expected)
                self.assertEqual(self.place(TOP_LEVEL_BRIEF, *lines), DialogPlace.SEEN)

    def test_results_summaries_and_notices_are_not_the_users_words(self) -> None:
        lines = [
            prompt_line("이거 진행해 주세요", 30),
            result_line(1),
            prompt_line("요약입니다", 1, isCompactSummary=True),
            prompt_line(ORCA_NOTICE, 1),
            queued_line(ORCA_NOTICE, 1),
            assistant_line(0),
        ]

        self.assertEqual(self.place(STARTER_BRIEF, *lines), DialogPlace.UNSEEN)

    def test_a_subagent_whose_transcript_cannot_be_read_is_unreadable(self) -> None:
        for path in [None, str(self.root / "missing.jsonl")]:
            with self.subTest(path=path):
                self.assertEqual(session_lineage.find_dialog_place(path, True, WINDOW), DialogPlace.UNREADABLE)

    def test_a_line_cut_at_a_chunk_start_is_read_whole(self) -> None:
        lines = [prompt_line("이거 진행해 주세요 " * 40, 1), assistant_line(0)]

        for size in (61, 62, 63, 64):
            with self.subTest(size=size), mock.patch.object(session_lineage, "_TRANSCRIPT_CHUNK_BYTES", size):
                self.assertEqual(self.place(STARTER_BRIEF, *lines), DialogPlace.SEEN)

    def test_reading_stops_at_an_entry_older_than_the_window(self) -> None:
        with mock.patch.object(session_lineage, "_holds_user_words", wraps=session_lineage._holds_user_words) as held:
            place = self.place(STARTER_BRIEF, prompt_line("진행해 주세요", 1), assistant_line(30))

        self.assertEqual(place, DialogPlace.UNSEEN)
        self.assertEqual(held.call_count, 0)

    def test_a_time_inside_an_entry_does_not_stop_the_reading(self) -> None:
        """A file snapshot written after the user's words carries an older time inside it, not as its own."""
        snapshot = {
            "type": "file-history-snapshot",
            "snapshot": {"timestamp": make_stamp(60)},
            "isSnapshotUpdate": True,
        }
        result = {**result_line(0), "toolUseResult": {"timestamp": make_stamp(90)}}

        self.assertEqual(self.place(STARTER_BRIEF, prompt_line("진행해 주세요", 1), snapshot, result), DialogPlace.SEEN)

    def test_a_tail_too_long_to_settle_is_unreadable(self) -> None:
        recent_words_far_back = [prompt_line("진행해 주세요", 1), *[assistant_line(0)] * 20]

        with (
            mock.patch.object(session_lineage, "_TRANSCRIPT_CHUNK_BYTES", 64),
            mock.patch.object(session_lineage, "_TRANSCRIPT_TAIL_BYTES", 512),
        ):
            self.assertEqual(self.place(STARTER_BRIEF, *recent_words_far_back), DialogPlace.UNREADABLE)

    def test_an_app_record_sessions_own_calls_keep_their_dialogs_and_its_subagents_are_judged(self) -> None:
        app_record = session_lineage.LineageSource.APP_RECORD

        with mock.patch.object(session_lineage, "find_lineage_source", return_value=app_record):
            self.assertEqual(self.place(PLAIN_BRIEF), DialogPlace.SEEN)
            self.assertEqual(self.place(PLAIN_BRIEF, is_subagent=True), DialogPlace.UNSEEN)

    def test_a_long_line_is_read_only_when_it_may_hold_the_users_words(self) -> None:
        """Reading a line of hundreds of kilobytes costs time, so one with no mark of the user's words is passed over,
        its time included; a long prompt is still read."""
        long_text = {"role": "assistant", "content": [{"type": "text", "text": "가" * 300_000}]}
        long_answer = {**assistant_line(30), "message": long_text}
        cases = {
            "long old answer after recent words": ([prompt_line("진행해 주세요", 1), long_answer], DialogPlace.SEEN),
            "long recent prompt": ([prompt_line("진행해 주세요 " * 40_000, 1)], DialogPlace.SEEN),
            "short old answer after recent words": (
                [prompt_line("진행해 주세요", 1), assistant_line(30)],
                DialogPlace.UNSEEN,
            ),
        }

        for name, (lines, expected) in cases.items():
            with self.subTest(name=name):
                self.assertEqual(self.place(STARTER_BRIEF, *lines), expected)

    def test_the_users_words_without_a_time_count_as_unseen(self) -> None:
        words = prompt_line("진행해 주세요", 1)

        del words["timestamp"]
        self.assertEqual(self.place(STARTER_BRIEF, words), DialogPlace.UNSEEN)

    def test_a_subagent_transcript_with_no_entries_counts_as_unseen(self) -> None:
        """Either way the dialog is turned down; only its stated cause is 'no one wrote' rather than 'unreadable'."""
        path = self.root / "damaged.jsonl"

        path.write_text("not json\n" * 3, encoding=ENCODING)
        self.assertEqual(session_lineage.find_dialog_place(str(path), True, WINDOW), DialogPlace.UNSEEN)

    def test_the_switch_turns_it_off(self) -> None:
        with mock.patch.dict(os.environ, {"SUB_SESSION_QUESTION": "off"}):
            self.assertEqual(self.place(STARTER_BRIEF), DialogPlace.SEEN)
            self.assertEqual(self.place(TOP_LEVEL_BRIEF, is_subagent=True), DialogPlace.SEEN)


class RelayTest(TranscriptCase):
    def ask_output(self) -> dict[str, Any]:
        output = hook_failure.make_decision(hook_failure.Decision.ASK, ["배포 전에 확인해 주세요."])
        output[hook_failure.OUTPUT_KEY]["additionalContext"] = "kept"

        return output

    def relay(self, hook_input: dict[str, Any], output: dict[str, Any] | None) -> dict[str, Any] | None:
        return dialog_relay.DialogCheck(hook_input).relay_unseen_ask(output)

    def test_an_unseen_ask_becomes_a_refusal_carrying_the_question(self) -> None:
        cases = {
            "started session": (
                {"transcript_path": self.write(STARTER_BRIEF)},
                "The step goes to the session that started this one",
            ),
            "subagent": (
                {"transcript_path": self.write(TOP_LEVEL_BRIEF), **SUBAGENT},
                "The step goes into this subagent's result",
            ),
        }

        for name, (hook_input, route) in cases.items():
            with self.subTest(name=name):
                payload = self.relay(hook_input, self.ask_output())[hook_failure.OUTPUT_KEY]
                reason = payload["permissionDecisionReason"]

                self.assertEqual(payload[hook_failure.DECISION_KEY], "deny")
                self.assertTrue(reason.startswith(TAG))
                self.assertIn("The check would have asked: 배포 전에 확인해 주세요.", reason)
                self.assertIn(route, reason)
                self.assertEqual(payload["additionalContext"], "kept")

    def test_other_answers_and_seen_asks_stay(self) -> None:
        unseen = {"transcript_path": self.write(STARTER_BRIEF)}
        deny = hook_failure.make_decision(hook_failure.Decision.DENY, ["아니요"])
        top_level = {"transcript_path": self.write(TOP_LEVEL_BRIEF)}

        self.assertEqual(self.relay(unseen, deny), deny)
        self.assertIsNone(self.relay(unseen, None))
        self.assertEqual(self.relay(top_level, self.ask_output()), self.ask_output())

    def test_codex_shows_no_dialog_and_relays_nothing(self) -> None:
        """Codex turns every ask into a refusal itself, so a guard there keeps no record of a dialog."""
        unseen = {"transcript_path": self.write(STARTER_BRIEF)}

        with mock.patch.object(sys, "argv", ["hook", "--tool", "codex"]):
            dialog = dialog_relay.DialogCheck(unseen)

            self.assertFalse(dialog.is_shown())
            self.assertEqual(dialog.relay_unseen_ask(self.ask_output()), self.ask_output())
        self.assertFalse(dialog_relay.DialogCheck(unseen).is_shown())
        self.assertTrue(dialog_relay.DialogCheck({"transcript_path": self.write(TOP_LEVEL_BRIEF)}).is_shown())

    def test_one_run_judges_once(self) -> None:
        dialog = dialog_relay.DialogCheck({"transcript_path": self.write(STARTER_BRIEF)})

        with mock.patch.object(dialog_relay, "find_dialog_place", wraps=dialog_relay.find_dialog_place) as judged:
            dialog.is_shown()
            dialog.relay_unseen_ask(self.ask_output())
        self.assertEqual(judged.call_count, 1)

    def test_answers_that_do_not_ask_and_codex_read_no_transcript(self) -> None:
        unseen = {"transcript_path": self.write(STARTER_BRIEF)}
        deny = hook_failure.make_decision(hook_failure.Decision.DENY, ["아니요"])

        with mock.patch.object(dialog_relay, "find_dialog_place") as judged:
            for output in (None, deny):
                dialog_relay.DialogCheck(unseen).relay_unseen_ask(output)
            with mock.patch.object(sys, "argv", CODEX_ARGUMENTS):
                dialog_relay.DialogCheck(unseen).relay_unseen_ask(self.ask_output())
                dialog_relay.DialogCheck(unseen).is_shown()
                dialog_relay.DialogCheck(unseen).relay_permission_request("Bash")
        self.assertEqual(judged.call_count, 0)

    def test_an_unreadable_transcript_says_so(self) -> None:
        payload = self.relay(SUBAGENT, self.ask_output())[hook_failure.OUTPUT_KEY]

        self.assertIn("could not be read", payload["permissionDecisionReason"])

    def test_every_hook_that_can_ask_passes_its_answer_through_the_relay(self) -> None:
        """A guard that asked without it would wait unseen again; the failure policies never ask. A hook asks through
        `hook_failure.Decision.ASK` or a constant of its own; an `"ask"` key elsewhere names a tool's field."""
        hooks = sorted(SCRIPTS_DIRECTORY.glob("*-hook.py"))
        asking = [path.name for path in hooks if ASK_HOOKS.search(path.read_text(encoding=ENCODING))]
        unrelayed = [
            name
            for name in asking
            if ".relay_unseen_ask" not in (SCRIPTS_DIRECTORY / name).read_text(encoding=ENCODING)
        ]
        coverage = json.loads((SCRIPTS_DIRECTORY.parent / "tool-coverage.json").read_text(encoding=ENCODING))
        scripts = [name for name, entry in coverage["scripts"].items() if "run_hook" in entry["entry"]]

        self.assertEqual(sorted(asking), ["bypass-guard-hook.py", "shell-guard-hook.py", "worktree-guard-hook.py"])
        self.assertEqual(unrelayed, [])
        for name in scripts:
            with self.subTest(script=name):
                policy = load_script(name.removesuffix(".py")).FAILURE_POLICY
                self.assertNotEqual(policy.on_error, hook_failure.Decision.ASK)
        self.assertIn("bypass-guard-hook.py", scripts)


class GuardRecordTest(TranscriptCase):
    def test_the_worktree_guard_notes_no_gap_for_a_dialog_nobody_sees(self) -> None:
        guard = load_script("worktree-guard-hook")
        verdict = guard._Verdict([], ["take the folder?"], [], offered_gaps=[("worktree", ["gap"])])
        call = guard._PendingCall("toolu_1", None, lambda: guard.CallReference("toolu_1", "transcript.jsonl"))

        for is_shown, calls in [(True, 1), (False, 0)]:
            with (
                self.subTest(is_shown=is_shown),
                mock.patch.object(guard, "offer_gaps") as offer,
                mock.patch.object(guard, "_add_pending_gaps") as pending,
            ):
                decision = guard._settle_verdict(verdict, lambda: None, call, lambda shown=is_shown: shown)

                self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "ask")
                self.assertEqual((offer.call_count, pending.call_count), (calls, calls))

    def test_the_worktree_guard_refuses_a_gap_dialog_it_cannot_keep_with_its_call(self) -> None:
        """The commit counts a gap dialog only by its call's transcript, so one kept without it would be refused after
        the user approved it (follow-up of 2026-12-11)."""
        guard = load_script("worktree-guard-hook")
        verdict = guard._Verdict([], ["accept the gaps?"], [], offered_gaps=[("worktree", ["gap"])])
        call = guard._PendingCall("toolu_1", None, lambda: None)

        with (
            mock.patch.object(guard, "offer_gaps") as offer,
            mock.patch.object(guard, "_add_pending_gaps") as pending,
        ):
            decision = guard._settle_verdict(verdict, lambda: None, call, lambda: True)

        self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("no call id", decision["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertEqual((offer.call_count, pending.call_count), (0, 0))

    def test_the_bypass_guard_logs_a_relayed_ask_as_relayed(self) -> None:
        guard = load_script("bypass-guard-hook")
        ask = hook_failure.make_decision(hook_failure.Decision.ASK, ["질문"])
        deny = hook_failure.make_decision(hook_failure.Decision.DENY, ["아니요"])
        unseen = dialog_relay.DialogCheck({"transcript_path": self.write(STARTER_BRIEF)}).relay_unseen_ask
        seen = dialog_relay.DialogCheck({"transcript_path": self.write(TOP_LEVEL_BRIEF)}).relay_unseen_ask
        cases = [(ask, unseen, "relayed"), (ask, seen, "ask"), (deny, unseen, "deny"), (ask, None, "ask")]

        for output, settle, expected in cases:
            with self.subTest(expected=expected, settle=settle is not None):
                record = {"decision": output["hookSpecificOutput"]["permissionDecision"]}
                settled = guard._settle_judgment(guard.Judgment(output, record), settle)

                self.assertEqual(settled.record["decision"], expected)


class GuardWiringTest(TranscriptCase):
    """Each guard's answer and its dialog records rest on one judgment: a seen ask keeps them, an unseen ask is turned
    down keeping none, and Codex, which shows no dialog, keeps none and leaves the ask for its protocol to refuse."""

    def make_input(self, brief: str, extra: dict[str, Any]) -> dict[str, Any]:
        return {
            "hook_event_name": "PreToolUse",
            "session_id": SESSION_ID,
            "transcript_path": self.write(brief),
            "tool_name": "Bash",
            "tool_input": {"command": "ls"},
            "cwd": str(self.root),
            "tool_use_id": "toolu_1",
            **extra,
        }

    def test_the_shell_guard_keeps_include_records_only_for_a_dialog_shown(self) -> None:
        guard = load_script("shell-guard-hook")
        ask = hook_failure.make_decision(hook_failure.Decision.ASK, ["포함할까요?"])

        for name, (brief, extra, arguments, expected, is_kept) in GUARD_CASES.items():
            with (
                self.subTest(name=name),
                mock.patch.object(sys, "argv", arguments),
                mock.patch.object(guard, "judge", return_value=guard.Judgment(ask, [mock.Mock()])),
                mock.patch.object(guard, "store_offer", return_value={}) as stored,
                mock.patch.object(guard, "add_include_offer") as offered,
            ):
                output = guard.make_output(self.make_input(brief, extra))

                self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], expected)
                self.assertEqual((stored.call_count, offered.call_count), (int(is_kept), int(is_kept)))

    def test_the_worktree_guard_notes_gaps_and_new_folders_only_for_a_dialog_shown(self) -> None:
        guard = load_script("worktree-guard-hook")
        verdict = guard._Verdict([], ["take the folder?"], [], offered_gaps=[("worktree", ["gap"])])

        for name, (brief, extra, arguments, expected, is_kept) in GUARD_CASES.items():
            with (
                self.subTest(name=name),
                mock.patch.object(sys, "argv", arguments),
                mock.patch.object(guard, "judge_before_call", return_value=verdict),
                mock.patch.object(guard, "offer_gaps") as offered,
                mock.patch.object(guard, "_add_pending_gaps") as pending,
                mock.patch.object(guard, "_note_folders_to_add") as noted,
            ):
                decision = guard._decide_before_call(self.make_input(brief, extra))
                calls = int(is_kept)

                self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], expected)
                self.assertEqual((offered.call_count, pending.call_count, noted.call_count), (calls, calls, calls))

    def test_the_bypass_guard_relays_and_logs_an_unseen_ask(self) -> None:
        guard = load_script("bypass-guard-hook")
        ask = hook_failure.make_decision(hook_failure.Decision.ASK, ["질문"])

        for name, (brief, extra, arguments, expected, is_kept) in GUARD_CASES.items():
            with (
                self.subTest(name=name),
                mock.patch.object(sys, "argv", arguments),
                mock.patch.object(guard, "judge", return_value=guard.Judgment(ask, {"decision": "ask"})),
                mock.patch.object(guard, "_append_log") as logged,
            ):
                output = guard.make_output(self.make_input(brief, extra))
                logged_decision = logged.call_args.args[0]["decision"]

                self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], expected)
                self.assertEqual(logged_decision, "relayed" if expected == "deny" else "ask")


class HookRunTest(TranscriptCase):
    def run_script(self, script: Path, hook_input: dict[str, Any]) -> dict[str, Any] | None:
        environment = {**os.environ, "HOME": str(self.root / "home"), "CLAUDE_CONFIG_DIR": str(self.root / "claude")}

        environment.pop("CLAUDE_CODE_HOST_SESSION_ID", None)
        result = subprocess.run(
            [sys.executable, str(script)],
            input=json.dumps(hook_input),
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            cwd=self.root,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)["hookSpecificOutput"] if result.stdout.strip() else None

    def permission_input(self, transcript: str, **extra: Any) -> dict[str, Any]:
        return {
            "hook_event_name": "PermissionRequest",
            "session_id": SESSION_ID,
            "transcript_path": transcript,
            "tool_name": "Bash",
            "tool_input": {"command": "rm -rf build"},
            "permission_suggestions": [],
            **extra,
        }

    def test_claude_codes_own_dialog_is_turned_down_when_unseen(self) -> None:
        cases = {"started session": (STARTER_BRIEF, {}), "subagent": (TOP_LEVEL_BRIEF, SUBAGENT)}

        for name, (brief, extra) in cases.items():
            with self.subTest(name=name):
                output = self.run_script(SUB_SESSION_HOOK, self.permission_input(self.write(brief), **extra))

                self.assertEqual(output["hookEventName"], "PermissionRequest")
                self.assertEqual(output["decision"]["behavior"], "deny")
                self.assertTrue(output["decision"]["message"].startswith(TAG))
                self.assertIn("before this Bash call", output["decision"]["message"])

    def test_claude_codes_own_dialog_shows_when_seen_with_two_minutes_more(self) -> None:
        cases = {
            "typed now": (STARTER_BRIEF, [prompt_line("진행해 주세요", 1)], {}),
            "typed eleven minutes ago": (STARTER_BRIEF, [prompt_line("진행해 주세요", 11)], {}),
            "top-level": (TOP_LEVEL_BRIEF, [], {}),
            "subagent typed eleven minutes ago": (TOP_LEVEL_BRIEF, [prompt_line("진행해 주세요", 11)], SUBAGENT),
        }

        for name, (brief, lines, extra) in cases.items():
            with self.subTest(name=name):
                hook_input = self.permission_input(self.write(brief, *lines), **extra)

                self.assertIsNone(self.run_script(SUB_SESSION_HOOK, hook_input))

    def test_claude_codes_own_dialog_is_turned_down_past_its_window(self) -> None:
        transcript = self.write(STARTER_BRIEF, prompt_line("진행해 주세요", 13))

        self.assertEqual(
            self.run_script(SUB_SESSION_HOOK, self.permission_input(transcript))["decision"]["behavior"], "deny"
        )

    def test_a_subagents_question_dialog_is_turned_down_when_unseen(self) -> None:
        hook_input = {
            **self.permission_input(self.write(TOP_LEVEL_BRIEF), **SUBAGENT),
            "tool_name": "AskUserQuestion",
            "tool_input": {"questions": [{"question": "어느 쪽으로 할까요?", "options": []}]},
        }
        output = self.run_script(SUB_SESSION_HOOK, hook_input)

        self.assertEqual(output["decision"]["behavior"], "deny")
        self.assertIn("This question dialog would have waited", output["decision"]["message"])

    def test_claude_codes_own_dialog_says_what_it_could_not_read_or_name(self) -> None:
        missing = str(self.root / "missing.jsonl")
        unnamed_input = self.permission_input(self.write(STARTER_BRIEF))
        late_subagent_input = self.permission_input(
            self.write(TOP_LEVEL_BRIEF, prompt_line("진행해 주세요", 13)),
            **SUBAGENT,
        )

        del unnamed_input["tool_name"]
        unreadable = self.run_script(SUB_SESSION_HOOK, self.permission_input(missing, **SUBAGENT))
        unnamed = self.run_script(SUB_SESSION_HOOK, unnamed_input)
        late_subagent = self.run_script(SUB_SESSION_HOOK, late_subagent_input)

        self.assertIn("could not be read", unreadable["decision"]["message"])
        self.assertIn("before this tool call", unnamed["decision"]["message"])
        self.assertEqual(late_subagent["decision"]["behavior"], "deny")

    def test_the_switch_lets_claude_codes_own_dialog_through(self) -> None:
        transcript = self.write(STARTER_BRIEF)

        with mock.patch.dict(os.environ, {"SUB_SESSION_QUESTION": "off"}):
            self.assertIsNone(self.run_script(SUB_SESSION_HOOK, self.permission_input(transcript)))

    def test_the_shell_guards_ask_is_relayed_with_its_question(self) -> None:
        def run(transcript: str, **extra: Any) -> dict[str, Any] | None:
            hook_input = {
                "hook_event_name": "PreToolUse",
                "session_id": SESSION_ID,
                "transcript_path": transcript,
                "tool_name": "Bash",
                "tool_input": {"command": PRODUCTION_COMMAND},
                "cwd": str(self.root),
                **extra,
            }

            return self.run_script(SHELL_GUARD, hook_input)

        unseen = run(self.write(STARTER_BRIEF))
        subagent = run(self.write(TOP_LEVEL_BRIEF), **SUBAGENT)
        seen = run(self.write(STARTER_BRIEF, prompt_line("진행해 주세요", 1)))

        for output in (unseen, subagent):
            self.assertEqual(output["permissionDecision"], "deny")
            self.assertTrue(output["permissionDecisionReason"].startswith(TAG))
            self.assertIn(PRODUCTION_WORDS, output["permissionDecisionReason"])
        self.assertEqual(seen["permissionDecision"], "ask")


if __name__ == "__main__":
    unittest.main()
