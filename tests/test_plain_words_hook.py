#!/usr/bin/env python3
"""Tests for scripts/plain-words-hook.py."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from functools import partial
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = REPOSITORY_ROOT / "scripts" / "plain-words-hook.py"
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))

import plain_words  # noqa: E402
import time_budget
from program_inputs import (
    AGENT_MESSAGE,
    APP_CONTEXT_BLOCK,
    CROSS_SESSION_MESSAGES,
    ORCA_CHAT_MESSAGE,
    ORCA_INBOX_TEXT,
    ORCA_NOTICE,
    PEER_HEADER,
    PEER_NOTE,
    T3_RELAY,
    TEAMMATE_MESSAGE,
    USER_WORDS_BESIDE_PROGRAM_PROMPTS,
    make_desktop_entry,
    make_queued_entry,
)
from secret_fakes import make_fake
from secret_prose import MASKED_ANSWER

WRAP_UP_TOOL = "mcp__ccd_turn__wrap_up"
QUESTION_TOOL = "AskUserQuestion"
PRE_TOOL_USE = "PreToolUse"
HOOK_OUTPUT_KEY = "hookSpecificOutput"
NOTICE_PREFIX = "[PLAIN WORDS]"
RELAY_NOTICE_START = "Only this session read this report"
DENY = "deny"
SLOW_SECONDS = 1.0
FAILED_CLOSING = """**아직 답을 기다리는 것**: 규칙 글 다섯 줄이 맞는지 확인 부탁드립니다.
1. 설명서의 비밀 읽기 장치 설명입니다.
2. 설명서의 우회 모드 안전장치 설명입니다. 가려 읽기 도구는 통과시킵니다.

다섯 줄이 모두 맞으면 "맞아요"라고 답해 주시고, 고칠 것이 있으면 그 줄만 말씀해 주세요."""


def _user(text: str) -> dict[str, Any]:
    return {"type": "user", "message": {"role": "user", "content": text}}


def _assistant(text: str, tool_uses: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    blocks = [{"type": "text", "text": text}] if text else []

    return {"type": "assistant", "message": {"role": "assistant", "content": [*blocks, *(tool_uses or [])]}}


def _tool_use(name: str, tool_input: dict[str, Any]) -> dict[str, Any]:
    return {"type": "tool_use", "id": "toolu_1", "name": name, "input": tool_input}


def _listed_names(notice: str) -> str:
    return notice.split("never wrote: ", 1)[1].split(". ", 1)[0]


def _quoted_inputs(notice: str) -> str:
    return notice.split("oldest first: ", 1)[1].split(". A question", 1)[0]


class PlainWordsHookTest(unittest.TestCase):
    def setUp(self) -> None:
        self._home = tempfile.TemporaryDirectory()
        self._transcripts = 0
        self.addCleanup(self._home.cleanup)

    def test_denies_box_with_identifiers(self) -> None:
        cases: dict[str, dict[str, Any]] = {
            "commit number": {"recap": "규칙을 올렸습니다(커밋 170d2d4)."},
            "sentence-final commit number": {"recap": "규칙을 올린 커밋은 170d2d4. 다음은 설치입니다."},
            "command option": {"recap": "설치를 --from-upstream으로 마쳤습니다."},
            "exit code": {"recap": "커밋 도구가 종료 8로 멈췄습니다."},
            "English exit code": {"recap": "The tool stopped with exit code 7."},
            "file name": {"recap": "AGENTS.md 71행을 고쳤습니다."},
            "file path": {"recap": "scripts/install.py를 고쳤습니다."},
            "home path": {"recap": "~/.claude/rules/x.md를 고쳤습니다."},
            "hidden file name": {"ask": ".agent-workflow.json을 넣을까요?"},
            "code": {"actions": [{"label": "`main`에 넣기"}]},
        }

        for kind, tool_input in cases.items():
            with self.subTest(kind=kind):
                output = self._run_pre(WRAP_UP_TOOL, tool_input)[HOOK_OUTPUT_KEY]

                self.assertEqual(output["permissionDecision"], DENY)
                self.assertIn(NOTICE_PREFIX, output["permissionDecisionReason"])

    def test_names_the_words_it_found(self) -> None:
        output = self._run_pre(WRAP_UP_TOOL, {"recap": "baae498을 올리고 install.py로 설치했습니다."})
        reason = str(output[HOOK_OUTPUT_KEY]["permissionDecisionReason"])

        self.assertIn("baae498 (commit number)", reason)
        self.assertIn("install.py (file name)", reason)

    def test_denies_question_dialog_with_identifiers(self) -> None:
        tool_input = {
            "questions": [
                {
                    "question": "어느 쪽으로 할까요?",
                    "header": "방식",
                    "options": [{"label": "바로 넣기", "description": "--no-stage로 커밋합니다."}],
                },
            ],
        }
        output = self._run_pre(QUESTION_TOOL, tool_input)[HOOK_OUTPUT_KEY]

        self.assertEqual(output["permissionDecision"], DENY)

    def test_notices_plain_box_that_asks_decision(self) -> None:
        tool_input = {
            "recap": "계획을 썼고 아직 고친 것은 없습니다.",
            "ask": "이대로 진행할까요?",
            "actions": [{"label": "네, 진행"}],
        }
        output = self._run_pre(WRAP_UP_TOOL, tool_input)[HOOK_OUTPUT_KEY]

        self.assertNotIn("permissionDecision", output)
        self.assertIn(NOTICE_PREFIX, str(output["additionalContext"]))

    def test_passes_plain_box_without_decision(self) -> None:
        tool_input = {
            "recap": "규칙을 고쳐 설치했습니다. 새 세션부터 따릅니다.",
            "actions": [{"label": "커밋", "action": "commit"}],
        }

        self.assertIsNone(self._run_pre(WRAP_UP_TOOL, tool_input))

    def test_passes_numbers_links_and_session_ids(self) -> None:
        tool_input = {
            "recap": "시험 538개가 통과했고 20~30분 걸립니다. 2026-11-17에 [보고서](notes/report.md)를 남겼습니다. 색은 #1a2b3c입니다.",
            "ask": "",
            "actions": [{"label": "보고서 열기", "action": "verify"}],
        }

        self.assertIsNone(self._run_pre(WRAP_UP_TOOL, tool_input))
        self.assertIsNone(self._run_pre(WRAP_UP_TOOL, {"recap": "local_c01e4481-76fe-4d8e 세션에 알렸습니다."}))
        self.assertIsNone(self._run_pre(WRAP_UP_TOOL, {"recap": "화면은 Node.js와 Vue.js로 만듭니다."}))

    def test_passes_unrelated_tool_and_shows_bad_input_as_a_hook_error(self) -> None:
        self.assertIsNone(self._run_pre("Bash", {"command": "git show 170d2d4"}))
        completed = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input="not json",
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual((completed.returncode, completed.stdout), (1, ""))
        self.assertIn("plain-words-hook:", completed.stderr)

    def test_search_result_gets_notice_with_unshared_names(self) -> None:
        transcript = self._write_transcript(
            [
                _user("비밀값 파일을 가려서 읽게 해 줘"),
                _assistant("**가려 읽기 도구**를 만들었고 비밀 읽기 장치가 거절합니다."),
            ]
        )
        output = self._run_post({"command": "python3 scripts/past-answers.py find 가려 읽기"}, transcript)
        context = output[HOOK_OUTPUT_KEY]["additionalContext"]

        self.assertTrue(context.startswith(NOTICE_PREFIX))
        self.assertIn("가려 읽기 도구", context)
        self.assertIn("비밀 읽기 장치", context)

    def test_notices_quote_the_users_last_inputs_and_the_settled_route(self) -> None:
        lean = "응 목표 문장 넓혀줘 그리고 취업용과 대학원용은 별도로 만드는게 나을것 같기도 하고"
        transcript = self._write_transcript(
            [
                _user("첫 요청"),
                _user("이력서 정리해 줘"),
                _user(lean),
                _user("<task-notification>끝남</task-notification>"),
                _user("Stop hook feedback: 이어서 써 주세요"),
                _user("이름은 영어로 해 줘"),
                _assistant("확인했습니다.", [_tool_use("Bash", {"command": "git status"})]),
            ]
        )
        context = self._search_context(transcript, "이력서")
        reason = self._run_stop(FAILED_CLOSING, transcript)["reason"]
        quotes = f'time unknown "이력서 정리해 줘"; time unknown "{lean}"; time unknown "이름은 영어로 해 줘"'

        for text in (context, reason):
            self.assertIn(f"The user's last inputs, oldest first: {quotes}", text)
            self.assertNotIn("첫 요청", text)
            self.assertNotIn("task-notification", text)
            self.assertNotIn("Stop hook feedback", text)
            self.assertIn("a confirmed past answer for the same target, conditions, cost, audience, and effect", text)
            self.assertIn("even against an earlier decision of theirs, unless test (1), (2), or (3) of", text)
            self.assertIn("it changes those tests or stops an ask", text)
            self.assertIn("departs from a recorded goal those words do not explicitly change", text)
        self.assertIn("none is needed for a choice", context)
        self.assertIn("restate only the question in everyday words", reason)
        self.assertIn("stands as written", reason)
        self.assertIn("withdraw the question and go ahead in this turn, reporting its undo", reason)

    def test_input_quotes_carry_their_time(self) -> None:
        entry = {**_user("따로 만드는 게 나을 것 같기도"), "timestamp": "2026-12-23T09:37:23.123Z"}
        transcript = self._write_transcript([entry])
        context = self._search_context(transcript, "이력서")

        self.assertIn('2026-12-23 09:37 UTC "따로 만드는 게 나을 것 같기도"', context)

    def test_input_time_without_utc_mark_has_no_zone(self) -> None:
        entry = {**_user("따로 만드는 게 나을 것 같기도"), "timestamp": "2026-12-23T18:37:23+09:00"}
        transcript = self._write_transcript([entry])
        context = self._search_context(transcript, "이력서")

        self.assertIn('2026-12-23 18:37 "따로 만드는 게 나을 것 같기도"', context)

    def test_input_time_reads_utc_offsets_and_unknown_text(self) -> None:
        cases = {
            "2026-12-23T09:37:23+00:00": '2026-12-23 09:37 UTC "말"',
            "sixteen characters or more": 'time unknown "말"',
        }

        for timestamp, quote in cases.items():
            with self.subTest(timestamp=timestamp):
                transcript = self._write_transcript([{**_user("말"), "timestamp": timestamp}])
                context = self._search_context(transcript, "말")

                self.assertIn(quote, context)

    def test_long_inputs_keep_their_end(self) -> None:
        text = "이력서를 조금 더 다듬어 주세요. " * 30 + "따로 만드는 게 나을 것 같기도"
        transcript = self._write_transcript([_user(text)])
        context = self._search_context(transcript, "이력서")

        self.assertIn('"…', context)
        self.assertIn('따로 만드는 게 나을 것 같기도"', context)
        self.assertNotIn(text.strip(), context)

    def test_inputs_are_masked_before_they_are_cut(self) -> None:
        secret = "hunter2abc"
        tail = f"{secret}로 바꿨어요 "
        text = "앞의 말 " * 40 + "비밀번호를 " + tail + "가" * (200 - len(tail))
        transcript = self._write_transcript([_user(text)])
        context = self._search_context(transcript, "비밀번호")

        self.assertNotIn(secret, context)
        self.assertIn("[masked]", context)
        self.assertIn("바꿨어요", context)

    def test_answer_to_a_secret_question_is_masked_whole(self) -> None:
        transcript = self._write_transcript([_assistant("새 비밀번호를 알려 주세요."), _user("hunter2abc")])
        context = self._search_context(transcript, "비밀번호")

        self.assertNotIn("hunter2abc", context)
        self.assertIn(MASKED_ANSWER, context)

    def test_answer_to_a_secret_asked_in_a_box_is_masked_whole(self) -> None:
        box = _tool_use(WRAP_UP_TOOL, {"recap": "설정을 바꿨습니다.", "ask": "새 비밀번호를 알려 주세요."})
        transcript = self._write_transcript([_assistant("", [box]), _user("hunter2abc")])
        context = self._search_context(transcript, "비밀번호")

        self.assertNotIn("hunter2abc", context)
        self.assertIn(MASKED_ANSWER, context)

    def test_secret_asked_in_a_box_before_a_plain_closing_message_masks_the_answer(self) -> None:
        """The desktop app draws the box before the closing message, so a closing message that does not repeat the
        box's question must not clear it: an outside review found the answer quoted whole in that case."""
        box = _tool_use(WRAP_UP_TOOL, {"recap": "설정을 바꿨습니다.", "ask": "새 비밀번호를 알려 주세요."})
        closing = _assistant("위 상자에 적어 주시면 반영하겠습니다.")
        transcript = self._write_transcript([_assistant("", [box]), closing, _user("hunter2abc")])
        context = self._search_context(transcript, "비밀번호")

        self.assertNotIn("hunter2abc", context)
        self.assertIn(MASKED_ANSWER, context)

    def test_report_that_mentions_a_secret_word_leaves_the_answer_quoted(self) -> None:
        transcript = self._write_transcript(
            [_assistant("비밀번호 가리기 규칙을 고쳤습니다."), _user("다음 일로 넘어가 줘")]
        )
        context = self._search_context(transcript, "규칙")

        self.assertIn('"다음 일로 넘어가 줘"', context)

    def test_quote_starts_where_the_users_words_follow_a_program_message(self) -> None:
        transcript = self._write_transcript([_user(f"{ORCA_CHAT_MESSAGE}\n이 메시지 답해 줘")])
        context = self._search_context(transcript, "메시지")
        quoted = _quoted_inputs(context)

        self.assertIn('"이 메시지 답해 줘"', quoted)
        self.assertNotIn("그게 맞긴해", quoted)

    def test_secret_words_early_in_a_long_message_leave_the_answer_quoted(self) -> None:
        message = (
            "어제는 비밀번호를 알려 주세요라고 적었습니다. "
            + "진행 상황을 정리했습니다. " * 120
            + "다음 단계로 갈까요?"
        )
        transcript = self._write_transcript([_assistant(message), _user("따로 만드는 게 나을 것 같기도")])
        context = self._search_context(transcript, "이력서")

        self.assertIn('"따로 만드는 게 나을 것 같기도"', context)

    def test_inputs_say_none_without_user_words(self) -> None:
        transcript = self._write_transcript([_assistant("시작합니다.", [_tool_use("Bash", {"command": "git status"})])])
        context = self._search_context(transcript, "이력서")
        reason = self._run_stop(FAILED_CLOSING, transcript)["reason"]

        for text in (context, reason):
            self.assertIn("The user's last inputs, oldest first: none typed in this session", text)

    def test_quotes_hold_only_the_users_own_words(self) -> None:
        """A relayed session's message, a program's notice, and the desktop app's note are not the user's words, so a
        notice never offers them as a choice the user made (check of 2026-12-27 for words read as a decision)."""
        teammate_block = '<teammate-message teammate_id="r">\n따로 만드는 게 나을 것 같기도 하고\n</teammate-message>'
        transcript = self._write_transcript(
            [
                _user("이력서는 하나로 둬"),
                _user(f"{PEER_HEADER}{teammate_block}\n\n{PEER_NOTE}"),
                _user(ORCA_NOTICE),
                make_desktop_entry(f"{APP_CONTEXT_BLOCK}\n\n다음도 해 줘"),
                make_queued_entry("이름은 영어로 해 줘"),
            ]
        )
        context = self._search_context(transcript, "이력서")
        quoted = _quoted_inputs(context)

        self.assertIn('"이력서는 하나로 둬"', quoted)
        self.assertIn('"다음도 해 줘"', quoted)
        self.assertIn('"이름은 영어로 해 줘"', quoted)
        self.assertNotIn("따로 만드는", quoted)
        self.assertNotIn("orchestration", quoted)
        self.assertNotIn(APP_CONTEXT_BLOCK[:20], quoted)

    def test_settled_route_leaves_out_torn_musing_and_asking_words(self) -> None:
        """Of 111 hedged inputs read on 2026-12-27, some said the user was still torn, mused, or asked the session's
        view while leaning toward an option, and the user decided only after hearing it, so the route that goes
        ahead names them as not settling a choice."""
        torn = "이렇게 할지 저렇게 할지 고민되네"
        transcript = self._write_transcript([_user(torn)])
        context = self._search_context(transcript, "고민")
        reason = self._run_stop(FAILED_CLOSING, transcript)["reason"]
        excluded = "not words that say they are still torn, muse, or ask your view, even while leaning toward an option"

        for text in (context, reason):
            self.assertIn(f'"{torn}"', text)
            self.assertIn(f"the user's own statements on that matter ({excluded})", text)

    def test_names_the_user_wrote_are_not_listed(self) -> None:
        transcript = self._write_transcript(
            [_user("가려 읽기 도구로 바꿔 줘"), _assistant("가려 읽기 도구를 고쳤습니다.")]
        )
        output = self._run_post({"command": "python3 scripts/past-answers.py find 도구"}, transcript)

        self.assertNotIn("가려 읽기 도구", _listed_names(output[HOOK_OUTPUT_KEY]["additionalContext"]))

    def test_other_commands_get_no_notice(self) -> None:
        transcript = self._write_transcript([_user("상태 알려 줘")])

        self.assertIsNone(self._run_post({"command": "python3 scripts/past-answers.py add --target x"}, transcript))
        self.assertIsNone(self._run_post({"command": "git status"}, transcript))

    def test_continues_decision_asked_without_search(self) -> None:
        transcript = self._write_transcript(
            [_user("고쳐 줘"), _assistant("확인했습니다.", [_tool_use("Bash", {"command": "git status"})])]
        )
        output = self._run_stop(FAILED_CLOSING, transcript)

        self.assertEqual(output["decision"], "block")
        self.assertTrue(output["reason"].startswith(NOTICE_PREFIX))
        self.assertIn("가려 읽기 도구", output["reason"])
        self.assertIn("비밀 읽기 장치", output["reason"])

    def test_passes_decision_asked_after_search_or_in_a_box(self) -> None:
        searched = self._write_transcript(
            [
                _user("고쳐 줘"),
                _assistant("", [_tool_use("Bash", {"command": "python3 scripts/past-answers.py find 규칙"})]),
            ]
        )
        boxed = self._write_transcript(
            [_user("고쳐 줘"), _assistant("", [_tool_use(QUESTION_TOOL, {"questions": []})])]
        )

        self.assertIsNone(self._run_stop(FAILED_CLOSING, searched))
        self.assertIsNone(self._run_stop(FAILED_CLOSING, boxed))

    def test_search_in_an_earlier_turn_does_not_count(self) -> None:
        transcript = self._write_transcript(
            [
                _user("고쳐 줘"),
                _assistant("", [_tool_use("Bash", {"command": "python3 scripts/past-answers.py find 규칙"})]),
                _user("다음도 해 줘"),
            ]
        )

        self.assertEqual(self._run_stop(FAILED_CLOSING, transcript)["decision"], "block")

    def test_passes_reports_quoted_questions_and_continued_turns(self) -> None:
        transcript = self._write_transcript([_user("고쳐 줘")])

        self.assertIsNone(self._run_stop("고쳤고 설치까지 끝냈습니다.", transcript))
        self.assertIsNone(self._run_stop('앞서 "진행할까요?"라고 물었던 방식을 바꿨습니다.', transcript))
        self.assertIsNone(self._run_stop(FAILED_CLOSING, transcript, stop_hook_active=True))

    def test_passes_without_a_transcript_and_fails_on_a_missing_one(self) -> None:
        missing = self._run_raw(
            {
                "hook_event_name": "Stop",
                "last_assistant_message": FAILED_CLOSING,
                "transcript_path": str(Path(self._home.name) / "missing.jsonl"),
            }
        )

        self.assertIsNone(self._run({"hook_event_name": "Stop", "last_assistant_message": FAILED_CLOSING}))
        self.assertEqual(missing.returncode, 1)

    def test_only_a_run_search_or_a_box_counts(self) -> None:
        written = self._write_transcript(
            [
                _user("고쳐 줘"),
                _assistant("", [_tool_use("Write", {"file_path": "a.md", "content": "past-answers.py find 규칙"})]),
            ]
        )
        grepped = self._write_transcript(
            [_user("고쳐 줘"), _assistant("", [_tool_use("Bash", {"command": "rg AskUserQuestion scripts"})])]
        )
        quoted = self._write_transcript(
            [
                _user("고쳐 줘"),
                _assistant("", [_tool_use("Bash", {"command": 'python3 "scripts/past-answers.py" find 규칙'})]),
            ]
        )

        self.assertEqual(self._run_stop(FAILED_CLOSING, written)["decision"], "block")
        self.assertEqual(self._run_stop(FAILED_CLOSING, grepped)["decision"], "block")
        self.assertIsNone(self._run_stop(FAILED_CLOSING, quoted))
        self.assertIsNotNone(self._run_post({"command": 'python3 "scripts/past-answers.py" find 규칙'}, quoted))

    def test_machine_inputs_and_summaries_do_not_start_a_turn(self) -> None:
        searched = _assistant("", [_tool_use("Bash", {"command": "python3 scripts/past-answers.py find 규칙"})])
        notified = self._write_transcript(
            [
                _user("고쳐 줘"),
                searched,
                _user("<task-notification>done</task-notification>"),
                _user("Stop hook feedback:\n[PLAIN WORDS] 비밀 읽기 장치"),
                _user("Task (from the session that started this one):\n비밀 읽기 장치를 고쳐"),
            ]
        )
        summarized = self._write_transcript(
            [_user("고쳐 줘"), searched, {**_user("요약: 비밀 읽기 장치를 고침"), "isCompactSummary": True}]
        )

        self.assertIsNone(self._run_stop(FAILED_CLOSING, notified))
        self.assertIsNone(self._run_stop(FAILED_CLOSING, summarized))
        self.assertIn(
            "비밀 읽기 장치",
            self._run_stop(
                FAILED_CLOSING, self._write_transcript([{**_user("비밀 읽기 장치"), "isCompactSummary": True}])
            )["reason"],
        )

    def test_pasted_text_counts_as_the_users_words(self) -> None:
        transcript = self._write_transcript([_user("<pasted_content id=1>비밀 읽기 장치를 고쳐</pasted_content>")])

        self.assertNotIn("비밀 읽기 장치", _listed_names(self._run_stop(FAILED_CLOSING, transcript)["reason"]))

    def test_words_typed_during_a_turn_are_the_users(self) -> None:
        """What the user types while a turn runs reaches the transcript only as a queued command attachment, so its
        words were listed as names the user never wrote (follow-up row from 2026-12-08); Orca's notice with a session's
        own `/rename` joined to it, queued the same way, is not the user's."""
        typed = self._write_transcript([_user("고쳐 줘"), make_queued_entry("비밀 읽기 장치를 고쳐")])
        joined = self._write_transcript([_user("고쳐 줘"), make_queued_entry(f"{ORCA_NOTICE}\n/rename 비밀 읽기 장치")])

        self.assertNotIn("비밀 읽기 장치", _listed_names(self._run_stop(FAILED_CLOSING, typed)["reason"]))
        self.assertIn("비밀 읽기 장치", self._run_stop(FAILED_CLOSING, joined)["reason"])

    def test_desktop_prompts_open_turns_and_words_beside_notes_and_results_are_the_users(self) -> None:
        """The desktop app puts a reminder part before the user's message, so the whole entry read as a folded notice
        and no turn opened there (re-review 2026-12-27: 1,388 turns in 790 transcripts), leaving an earlier turn's
        search counted; the user's words after the app's artifact note, and those typed into a permission dialog
        beside a tool's result, are names the user wrote."""
        searched = _assistant("", [_tool_use("Bash", {"command": "python3 scripts/past-answers.py find 규칙"})])
        later_turn = self._write_transcript([_user("고쳐 줘"), searched, make_desktop_entry("다음도 해 줘")])
        dialog_words = {"type": "text", "text": "비밀 읽기 장치는 왜 묻지?"}
        result = {"type": "tool_result", "tool_use_id": "toolu_1", "content": "거절됨"}
        noted = make_desktop_entry(f"{APP_CONTEXT_BLOCK}\n\n비밀 읽기 장치를 고쳐")
        in_dialog = self._write_transcript(
            [_user("고쳐 줘"), {**_user(""), "message": {"role": "user", "content": [result, dialog_words]}}]
        )
        noted_reason = self._run_stop(FAILED_CLOSING, self._write_transcript([noted]))["reason"]

        self.assertEqual(self._run_stop(FAILED_CLOSING, later_turn)["decision"], "block")
        self.assertNotIn("비밀 읽기 장치", _listed_names(noted_reason))
        self.assertNotIn("비밀 읽기 장치", _listed_names(self._run_stop(FAILED_CLOSING, in_dialog)["reason"]))

    def test_program_notice_opens_a_turn_but_is_not_the_users_words(self) -> None:
        searched = _assistant("", [_tool_use("Bash", {"command": "python3 scripts/past-answers.py find 규칙"})])
        notified = self._write_transcript(
            [
                _user("고쳐 줘"),
                searched,
                _user("You have 1 orchestration message. Run `orca orchestration check --terminal term_1a2b`."),
            ]
        )
        briefed = self._write_transcript(
            [
                _user(
                    '<pasted_content id="63be">\n[STARTED BY SESSION s-1]\n비밀 읽기 장치를 고쳐\n</pasted_content id="63be">'
                )
            ]
        )
        teammate_block = '<teammate-message teammate_id="r">\n비밀 읽기 장치를 고쳐\n</teammate-message>'
        relayed = self._write_transcript([_user(f"{PEER_HEADER}{teammate_block}\n\n{PEER_NOTE}")])

        self.assertEqual(self._run_stop(FAILED_CLOSING, notified)["decision"], "block")
        self.assertIn("비밀 읽기 장치", self._run_stop(FAILED_CLOSING, briefed)["reason"])
        self.assertIn("비밀 읽기 장치", self._run_stop(FAILED_CLOSING, relayed)["reason"])

    def test_masks_secrets_in_names(self) -> None:
        fake_token = "ghp" + "_" + "A" * 24
        transcript = self._write_transcript([_user("고쳐 줘"), _assistant(f"`{fake_token}` 값을 바꿨습니다.")])
        output = self._run_post({"command": "python3 scripts/past-answers.py find 값"}, transcript)

        self.assertNotIn(fake_token, json.dumps(output))

    def test_unreadable_transcript_is_a_hook_error_not_a_verdict(self) -> None:
        path = Path(self._home.name) / "broken.jsonl"

        path.write_text('{"type": "user"\n', encoding="utf-8")
        completed = self._run_raw(
            {"hook_event_name": "Stop", "last_assistant_message": FAILED_CLOSING, "transcript_path": str(path)}
        )

        self.assertEqual(completed.returncode, 1)
        self.assertEqual(completed.stdout.strip(), "")
        self.assertIsNone(self._run_stop(FAILED_CLOSING, self._write_transcript([])))

    def test_relayed_report_gets_a_notice_with_its_names(self) -> None:
        transcript = self._write_transcript([_user("전국 가게를 넣어 줘"), _assistant("조사를 맡겼습니다.")])
        prompt = (
            "<task-notification>\n<task-id>a1</task-id>\n<status>completed</status>\n"
            '<summary>Agent "boundary research" finished</summary>\n'
            "<result>추천 자료는 브이월드의 ‘법정구역정보’입니다.\n\n**넣기 검사**를 바꿉니다.</result>\n"
            "</task-notification>"
        )
        context = self._prompt_context(prompt, transcript)

        self.assertIn(RELAY_NOTICE_START, context)
        self.assertIn("법정구역정보", _listed_names(context))
        self.assertIn("넣기 검사", _listed_names(context))
        self.assertNotIn("boundary research", context)

    def test_messages_from_other_sessions_get_the_report_notice(self) -> None:
        transcript = self._write_transcript([_user("고쳐 줘")])

        for prompt in (AGENT_MESSAGE, TEAMMATE_MESSAGE, ORCA_CHAT_MESSAGE):
            with self.subTest(prompt=prompt[:30]):
                context = self._prompt_context(prompt, transcript)

                self.assertIn(RELAY_NOTICE_START, context)
                self.assertNotIn("other Claude session", _listed_names(context))

    def test_agent_result_gets_the_report_notice_outside_subagents(self) -> None:
        transcript = self._write_transcript([_user("조사해 줘")])
        response = {"content": [{"type": "text", "text": "**경계 자료**를 받으려면 가입이 필요합니다."}]}
        output = self._run_tool("Agent", {"prompt": "조사"}, response, transcript)

        self.assertIn("경계 자료", _listed_names(output[HOOK_OUTPUT_KEY]["additionalContext"]))
        self.assertEqual(output[HOOK_OUTPUT_KEY]["hookEventName"], "PostToolUse")
        self.assertIsNone(self._run_tool("Agent", {"prompt": "조사"}, response, transcript, agent_id="a1"))
        self.assertIsNone(self._run_tool("Agent", {"prompt": "조사"}, {"content": []}, transcript))
        launched = {"status": "async_launched", "agentId": "a1", "description": "조사", "prompt": "**경계 자료** 조사"}

        self.assertIsNone(self._run_tool("Agent", {"prompt": "조사"}, launched, transcript))

    def test_orca_inbox_read_gets_the_report_notice(self) -> None:
        transcript = self._write_transcript([_user("조사해 줘")])
        inbox = {
            "ok": True,
            "result": {"messages": [{"id": "msg_1", "subject": "보고", "body": "**위치 검사**를 바꿨습니다."}]},
        }
        command = {"command": "orca orchestration inbox --terminal term_1 --json"}
        output = self._run_tool("Bash", command, {"stdout": json.dumps(inbox, ensure_ascii=False)}, transcript)

        self.assertIn("위치 검사", _listed_names(output[HOOK_OUTPUT_KEY]["additionalContext"]))
        self.assertIsNone(self._run_tool("Bash", command, {"stdout": "orca: no messages"}, transcript))
        self.assertIsNone(
            self._run_tool("Bash", {"command": "git status"}, {"stdout": json.dumps(inbox)}, transcript),
        )

    def test_question_about_a_word_of_the_last_reply_gets_a_notice(self) -> None:
        reply = _assistant("**경계 파일**이 있어야 합니다. 브이월드(VWorld)에 가입해도 될까요?")
        before = [_user("전국 가게를 넣어 줘"), reply]

        for prompt, word in (("경계파일은 뭔데?", "경계파일"), ("브이월드는 왜 필요한거야?", "브이월드")):
            for entries in (before, [*before, _user(prompt)]):
                with self.subTest(prompt=prompt, written=len(entries)):
                    context = self._prompt_context(prompt, self._write_transcript(entries))

                    self.assertIn("basic picture", context)
                    self.assertIn(f"they had not used: {word}", context)

    def test_search_notice_lists_a_relayed_reports_names_first(self) -> None:
        report = (
            "<task-notification>\n<result>추천 자료는 ‘법정구역정보’입니다. 'Vworld 도형'을 받습니다. `notes/boundary-20261228.md`</result>\n"
            "</task-notification>"
        )
        transcript = self._write_transcript(
            [_user("전국 가게를 넣어 줘"), _assistant("**옛 저장장치**를 정리했습니다."), _user(report)]
        )
        names = _listed_names(self._search_context(transcript, "가입"))

        self.assertIn("법정구역정보", names)
        self.assertIn("Vworld 도형", names)
        self.assertLess(names.index("법정구역정보"), names.index("옛 저장장치"))
        self.assertNotIn("boundary", names)

    def test_question_about_a_word_of_the_last_question_box_gets_a_notice(self) -> None:
        box = {"questions": [{"question": "경계파일을 받으려고 가입해도 될까요?", "header": "가입", "options": []}]}
        entries = [_user("전국 가게를 넣어 줘"), _assistant("", [_tool_use(QUESTION_TOOL, box)])]
        context = self._prompt_context("경계파일은 뭔데?", self._write_transcript(entries))

        self.assertIn("they had not used: 경계파일", context)

    def test_search_notice_reads_reports_that_reach_a_running_turn(self) -> None:
        notice = "<task-notification>\n<result>‘법정구역정보’를 씁니다.</result>\n</task-notification>"
        queued = {
            "type": "attachment",
            "attachment": {"type": "queued_command", "commandMode": "task-notification", "prompt": notice},
        }
        agent_call = _assistant("", [_tool_use("Agent", {"prompt": "조사"})])
        agent_result = {
            "type": "user",
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call-1", "content": ""}]},
            "toolUseResult": {
                "status": "completed",
                "agentId": "a1",
                "content": [{"type": "text", "text": "**구역의 도형**을 받습니다."}],
            },
        }
        launched = {
            **agent_result,
            "toolUseResult": {"status": "async_launched", "agentId": "a1", "prompt": "**구역의 도형** 조사"},
        }
        before = [_user("전국 가게를 넣어 줘"), _assistant("**옛 저장장치**를 정리했습니다.")]

        for entries, name in (
            ([*before, queued], "법정구역정보"),
            ([*before, agent_call, agent_result], "구역의 도형"),
        ):
            with self.subTest(name=name):
                names = _listed_names(self._search_context(self._write_transcript(entries), "가입"))

                self.assertLess(names.index(name), names.index("옛 저장장치"))
        names = _listed_names(self._search_context(self._write_transcript([*before, agent_call, launched]), "가입"))

        self.assertNotIn("구역의 도형", names)

    def test_report_notice_reads_names_from_a_long_reports_opening(self) -> None:
        report = "**법정구역정보**를 추천합니다.\n" + "세부 내용입니다. " * 600 + "\n**마지막 항목**"
        prompt = f"<task-notification>\n<result>{report}</result>\n</task-notification>"
        context = self._prompt_context(prompt, self._write_transcript([_user("조사해 줘")]))

        self.assertIn("법정구역정보", _listed_names(context))

    def test_report_notice_leaves_out_frame_headers(self) -> None:
        transcript = self._write_transcript([_user("고쳐 줘")])
        frame_words = ("map-pin-reviewer", "yellow", "uds:peer.sock", "bypass", "a1b2c3d4", "delegated-task")

        for prompt in (TEAMMATE_MESSAGE, CROSS_SESSION_MESSAGES, AGENT_MESSAGE, T3_RELAY):
            with self.subTest(prompt=prompt[:30]):
                names = _listed_names(self._prompt_context(prompt, transcript))

                for word in frame_words:
                    self.assertNotIn(word, names)

    def test_users_words_beside_a_frame_get_no_report_notice(self) -> None:
        transcript = self._write_transcript([_user("고쳐 줘"), _assistant("확인했습니다.")])

        for prompt in USER_WORDS_BESIDE_PROGRAM_PROMPTS:
            with self.subTest(prompt=prompt[:30]):
                output = self._run_prompt(prompt, transcript)
                context = "" if output is None else str(output[HOOK_OUTPUT_KEY]["additionalContext"])

                self.assertNotIn(RELAY_NOTICE_START, context)

    def test_question_notice_keeps_a_secret_masked(self) -> None:
        fake = make_fake(44, 3)
        key = "sk-ant-api03-" + fake
        entries = [_user("설정해 줘"), _assistant(f"{key} 값을 넣었습니다.")]
        output = self._run_prompt(f"{key} 이거 왜 안돼?", self._write_transcript(entries))
        context = "" if output is None else str(output[HOOK_OUTPUT_KEY]["additionalContext"])

        for piece in ("api03", fake[:8], fake[-8:]):
            self.assertNotIn(piece, context)

    def test_orca_inbox_text_output_gets_the_report_notice(self) -> None:
        transcript = self._write_transcript([_user("조사해 줘")])
        command = {"command": "orca orchestration check --terminal term_1"}
        output = self._run_tool("Bash", command, {"stdout": ORCA_INBOX_TEXT}, transcript)

        self.assertIn("법정구역정보", _listed_names(output[HOOK_OUTPUT_KEY]["additionalContext"]))
        self.assertNotIn("term_96dc", output[HOOK_OUTPUT_KEY]["additionalContext"])
        self.assertIsNone(self._run_tool("Bash", command, {"stdout": "No messages."}, transcript))

    def test_question_sent_again_is_read_against_the_last_reply(self) -> None:
        entries = [
            _user("전국 가게를 넣어 줘"),
            _assistant("브이월드 자료를 씁니다."),
            _user("브이월드는 왜 필요한거야?"),
            _assistant("동네 경계를 받는 곳입니다."),
        ]

        self.assertIsNone(self._run_prompt("브이월드는 왜 필요한거야?", self._write_transcript(entries)))

    def test_asked_words_lose_one_particle_at_a_time(self) -> None:
        words = plain_words.list_asked_words("측량성과는 뭔데?", "측량성과의 국외 반출을 막습니다.", [])

        self.assertEqual(words, ["측량성과"])

    def test_question_asked_again_gets_a_notice(self) -> None:
        entries = [_user("가입해 줘"), _assistant("브이월드는 로그인한 회원에게만 파일을 줘서 가입이 필요합니다.")]
        context = self._prompt_context(
            "아니 그러니까 왜 가입이 필요한거냐고 묻는거잖아", self._write_transcript(entries)
        )

        self.assertIn("the last reply again", context)

    def test_other_prompts_get_no_notice(self) -> None:
        entries = [_user("브이월드 자료를 쓰자"), _assistant("브이월드 자료를 받았습니다. 지도에 넣었습니다.")]
        transcript = self._write_transcript(entries)

        for prompt in (
            "고마워",
            "브이월드는 왜 필요한거야?",
            "왜 이렇게 느려?",
            "Stop hook feedback: 왜?",
            "지도에 넣었다니 좋네 그런데 오늘 이상하게 이 탭이 계속 느린데 왜 그럴까?",
        ):
            with self.subTest(prompt=prompt):
                self.assertIsNone(self._run_prompt(prompt, transcript))

    def _prompt_context(self, prompt: str, transcript: str) -> str:
        output = self._run_prompt(prompt, transcript)[HOOK_OUTPUT_KEY]

        self.assertEqual(output["hookEventName"], "UserPromptSubmit")
        return str(output["additionalContext"])

    def _run_prompt(self, prompt: str, transcript: str) -> Any:
        hook_input = {"hook_event_name": "UserPromptSubmit", "prompt": prompt, "transcript_path": transcript}

        return self._run(hook_input)

    def _run_tool(
        self,
        tool_name: str,
        tool_input: dict[str, Any],
        tool_response: Any,
        transcript: str,
        agent_id: str = "",
    ) -> Any:
        hook_input = {
            "hook_event_name": "PostToolUse",
            "tool_name": tool_name,
            "tool_input": tool_input,
            "tool_response": tool_response,
            "transcript_path": transcript,
            **({"agent_id": agent_id} if agent_id else {}),
        }

        return self._run(hook_input)

    def _run_pre(self, tool_name: str, tool_input: dict[str, Any]) -> Any:
        hook_input = {"hook_event_name": PRE_TOOL_USE, "tool_name": tool_name, "tool_input": tool_input}

        return self._run(hook_input)

    def _search_context(self, transcript: str, words: str) -> str:
        search = self._run_post({"command": f"python3 scripts/past-answers.py find {words}"}, transcript)

        return str(search[HOOK_OUTPUT_KEY]["additionalContext"])

    def _run_post(self, tool_input: dict[str, Any], transcript: str) -> Any:
        hook_input = {
            "hook_event_name": "PostToolUse",
            "tool_name": "Bash",
            "tool_input": tool_input,
            "transcript_path": transcript,
        }

        return self._run(hook_input)

    def _run_stop(self, message: str, transcript: str, stop_hook_active: bool = False) -> Any:
        hook_input = {
            "hook_event_name": "Stop",
            "stop_hook_active": stop_hook_active,
            "last_assistant_message": message,
            "transcript_path": transcript,
        }

        return self._run(hook_input)

    def _write_transcript(self, entries: list[dict[str, Any]]) -> str:
        self._transcripts += 1
        path = Path(self._home.name) / f"transcript-{self._transcripts}.jsonl"

        path.write_text("".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries), encoding="utf-8")
        return str(path)

    def _run(self, hook_input: dict[str, Any]) -> Any:
        completed = self._run_raw(hook_input)

        completed.check_returncode()
        stdout = completed.stdout.strip()

        return json.loads(stdout) if stdout else None

    def _run_raw(self, hook_input: dict[str, Any]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=json.dumps(hook_input),
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "HOME": self._home.name},
        )


class PlainWordsTest(unittest.TestCase):
    def test_tells_decision_questions_from_reports_and_instructions(self) -> None:
        asked = [
            "이 변경을 승인해 주세요.",
            "이 변경에 동의하시나요?",
            "이대로 진행할까요?",
            '"네"라고 답해 주시면 합칩니다.',
        ]
        not_asked = [
            "지금 정해 주실 것은 없습니다.",
            "설정 화면에서 저장을 누른 뒤 결과를 확인해 주세요.",
            "앞서 ‘진행할까요?’라고 물었던 방식을 바꿨습니다.",
            "```\n" + "x\n" * 2000 + "진행할까요?\n```\n끝났습니다.",
        ]

        for text in asked:
            self.assertTrue(plain_words.asks_decision(text), text)
        for text in not_asked:
            self.assertFalse(plain_words.asks_decision(text), text[:40])

    def test_long_text_is_read_quickly(self) -> None:
        texts = ["```" + "a" * 24000 + "```", "가" * 30000 + " 장치"]
        listing = partial(plain_words.list_unshared_names, texts, [], 8)

        time_budget.run_within_processor_budget(self, listing, SLOW_SECONDS)


if __name__ == "__main__":
    unittest.main()
