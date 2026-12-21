#!/usr/bin/env python3
"""Tests for scripts/question-log-hook.py, scripts/question_log.py, and scripts/past-answers.py."""

from __future__ import annotations

import datetime
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

from secret_fakes import make_fake

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = REPOSITORY_ROOT / "scripts" / "question-log-hook.py"
ANSWERS_SCRIPT = REPOSITORY_ROOT / "scripts" / "past-answers.py"
QUESTION_TOOL = "AskUserQuestion"
WRAP_UP_TOOL = "mcp__ccd_turn__wrap_up"
SESSION = "session-1"
NOTICE_PREFIX = "[PAST ANSWERS]"
BLOCKING_EXIT_CODE = 2
INCOMPLETE_EXIT_CODE = 3
DEPLOY_TARGET = "설정 저장소 규칙 변경 커밋과 푸시"
DEPLOY_QUESTION = "설정 저장소 규칙 변경을 커밋하고 푸시할까요?"
ORCA_NOTICE = "You have 1 orchestration message. Run `orca orchestration check --terminal term_1a2b`."
USAGE_RESET_NOTICE = (
    "Your claude.ai usage limit has reset. Continue the task you were working on when the limit was reached; "
    "do not repeat work that is already complete."
)
PROGRAM_NOTICE_TARGET = "orchestration messages check terminal usage limit reset"
PROGRAM_INPUTS = (
    ORCA_NOTICE,
    "You have 4 orchestration messages. Run `orca orchestration check --terminal term_1a2b`.",
    f"\n\n{ORCA_NOTICE}\n\r\n{ORCA_NOTICE}\n\r\n{ORCA_NOTICE}",
    USAGE_RESET_NOTICE,
    f"{ORCA_NOTICE}\n\r\n{USAGE_RESET_NOTICE}\n{ORCA_NOTICE}",
    "<pasted_content>\n[STARTED BY SESSION s-1]\n할 일\n</pasted_content>",
    '\n<pasted_content id="63be">\n[STARTED BY SESSION s-1]\n작업 탭 브리프\n</pasted_content id="63be">\n',
    '<pasted_content id="7f0a">\n[STARTED AS TOP-LEVEL BY SESSION s-1]\n새 마스터\n</pasted_content id="7f0a">',
)
MASK = "[masked]"
PROSE_AFTER_LABELS = (
    "토큰 사용량을 줄인다",
    "토큰을 아끼려면 요약을 먼저 읽는다",
    "모든 토큰이 거둬집니다",
    "토큰은 세션마다 따로 셉니다",
    "비밀번호를 바꾸면 다시 로그인합니다",
    "비밀번호 2단계 인증을 켠다",
    "비밀번호를 2번 틀리면 잠긴다",
    "비밀번호는 8자리 이상으로 정한다",
    "비밀번호는 8자리입니다",
    "인증 번호는 6자리입니다",
    "비밀번호 2번째 칸",
    "비밀번호는 2배로 길게",
    "인증 코드 5분이면 끝난다",
    "비밀번호는 필수입니다",
    "토큰 150000으로 제한한다",
    "비밀번호를 변경할까요?",
    "비밀번호는 필수인가요?",
    "비밀번호가 있는지 확인",
    "비밀번호는 8자리였습니다",
    "(토큰 150000까지)",
    "토큰 150000으로.",
    "pytotp 2.9.0",
    "authotp 2.1",
    "비밀번호 이름표",
    "password question",
    "비밀번호 변경 화면",
    "비밀번호를 입력한다",
    "비밀번호 없음",
    "비밀번호가 필요하다",
    "비밀번호 관리자에 넣는다",
    "비밀번호 정책과 규칙",
    "비밀번호를 재설정한다",
    "암호화된 파일",
    "password manager",
    "password reset link",
    "passwords are stored",
    "토큰 150000이 넘으면",
    "토큰 150000에서 멈춘다",
    "인증 번호 6자리를 입력한다",
    "인증 코드 5분 안에 넣는다",
    "인증 코드가 오지 않으면 다시 보낸다",
    "토큰 (사용량) 기준",
    "토큰 (200k) 한도",
    "토큰 **사용량**을 줄인다",
    "토큰 `사용량`을 줄인다",
    "토큰 - 사용량 요약",
    "토큰 → 요약",
    "토큰 / 세션",
    "토큰 [문서](https://example.com) 참고",
    "tokens are counted per session",
    "tokens (budget)",
    "token budget",
    "secret santa list",
    "pwd command in bash",
    "OTP code login",
    "토큰이 200k를 넘으면 요약한다",
    "토큰이 150000을 넘으면 요약한다",
    "tokens 1500",
    "secretary는 Kim",
    "hotpot 123",
)
SLOW_TEXT_SECONDS = 1.0
GLUED_PROSE = (
    "passwordless login",
    "password-protected file",
    "password's strength",
    "passwords",
    "tokens",
    "tokenizer",
    "token_count",
    "token200k",
    "secretary",
    "토큰수",
    "토큰수가 200k를 넘으면",
    "토큰이200k를",
    "비밀번호변경",
    "비밀번호4자리",
    "인증번호6자리",
    "암호화",
    "token 2배로",
    "secret 2배로",
    "OTP 2번째",
    "hotpot123",
    "footpath2",
    "plans/plan-secret-mask-v2.done.md",
    "review-secret-urls-2026-12-07.md",
    "scripts/secret_files.py#L120",
    "[[token-budget-2026-12-21]]",
    "[[비밀번호-교훈-2026-12-21]]",
    "tiktoken-0.7.0",
    "max_tokens_2",
    "암호화2단계",
    'dict["password"].strip()',
    'row["token"][0]',
    'os.getenv("PASSWORD").strip()',
    '"password"(optional)',
    "check the passwords' strength",
    "python-otp-1.2",
    "[[token-2026-12-21]]",
    "pyotp 2.9.0",
    "[[비밀번호-2026-12-21]]",
    'row["token값"][0]',
    'dict["비밀번호 값"].strip()',
    "tiktoken-0.7.0.",
)
SECOND_BRAIN_PROSE = (
    "토큰 사용량을 줄인다",
    "토큰을 아끼려면",
    "0토큰 비서 줄",
    "그 승인에 딸린 모든 토큰이 거둬집니다",
    "크기 토큰이 없었습니다",
    "'토큰은 표면만 바꾼다'",
    "tokens are counted",
    "Token expiration and revocation",
    "token budget",
    "hotpot recipe",
    "options menu",
    "토큰 한 줄 거두기",
    "대조군에 필요한 토큰을 빠뜨리지",
    "토큰은 Claude Code가 셉니다",
    "토큰을 GitHub에서 만든다",
)


class QuestionLogTest(unittest.TestCase):
    def setUp(self) -> None:
        self._home = tempfile.TemporaryDirectory()
        self.home = Path(self._home.name)
        self.log = self.home / ".claude" / "question-log"
        self.export = self.home / "Documents" / "session-notes" / ".question-log"

    def tearDown(self) -> None:
        self._home.cleanup()

    def test_questions_made_at_the_same_moment_get_different_ids(self) -> None:
        question_log = _load_question_log()

        with mock.patch.object(question_log.time, "time", return_value=1.0):
            first = question_log._make_question_entry(SESSION, "dialog", "첫 질문인가요?", "")
            second = question_log._make_question_entry(SESSION, "dialog", "둘째 질문인가요?", "")

        self.assertNotEqual(first["id"], second["id"])

    def test_records_dialog_question_with_its_answer(self) -> None:
        self._answer_dialog("배포 스크립트를 지금 돌릴까요?", "아니요, 내일")
        inputs = [entry for entry in self._read_observations() if entry["kind"] == "input"]

        self.assertEqual(len(inputs), 1)
        self.assertEqual(inputs[0]["text"], "아니요, 내일")
        self.assertEqual(inputs[0]["questions"][0]["text"], "배포 스크립트를 지금 돌릴까요?")

    def test_links_next_input_to_every_box_and_closing_question(self) -> None:
        self._show_box("작업 폴더를 정리할까요?")
        self._run_hook(self._make_stop("요약입니다.\n\n이 계획을 승인하실까요?", False))
        self._submit("둘 다 해줘")
        self._submit("다음 일")
        inputs = [entry for entry in self._read_observations() if entry["kind"] == "input"]

        self.assertEqual(len(inputs), 1)
        self.assertEqual(len(inputs[0]["questions"]), 2)
        self.assertEqual(inputs[0]["text"], "둘 다 해줘")

    def test_box_rejected_before_it_was_shown_is_not_recorded(self) -> None:
        self._run_hook(self._make_tool("PreToolUse", WRAP_UP_TOOL, {"ask": "작업 폴더를 정리할까요?"}))

        self.assertEqual(self._read_observations(), [])

    def test_machine_prompt_is_not_an_answer(self) -> None:
        self._show_box("이 파일을 지울까요?")
        self._submit("<task-notification>done")

        self.assertEqual([entry["kind"] for entry in self._read_observations()], ["question"])

    def test_program_notices_and_started_briefs_are_not_answers(self) -> None:
        self._show_box("이 파일을 지울까요?")
        for prompt in PROGRAM_INPUTS:
            self.assertEqual(self._submit(prompt), {}, prompt)
        self._submit("응 지워 줘")

        entries = self._read_observations()

        self.assertEqual([entry["kind"] for entry in entries], ["question", "input"])
        self.assertEqual(entries[1]["text"], "응 지워 줘")

    def test_users_words_around_a_program_notice_stay_human(self) -> None:
        for prompt in (
            f"{USAGE_RESET_NOTICE} 왜 이게 떴지?",
            f"{ORCA_NOTICE} 이 알림은 뭐야?",
            '<pasted_content id="9c1d">\n[STARTED BY SESSION s-1]\n할 일\n</pasted_content id="9c1d">\n이거 봐 줘',
            '<pasted_content id="2b7e">\n로그 첫 줄\n[STARTED BY SESSION s-1]\n</pasted_content id="2b7e">',
            "<pasted_content>[STARTED BY SESSION s-1]</pasted_content> 이건 지워 <pasted_content>로그</pasted_content>",
        ):
            self._show_box("이 파일을 지울까요?")
            self._submit(prompt)

        self.assertEqual([entry["kind"] for entry in self._read_observations()], ["question", "input"] * 5)

    def test_program_notice_gets_no_past_answers(self) -> None:
        self._add_decision(PROGRAM_NOTICE_TARGET, "해", "approve")

        self.assertIn("additionalContext", json.dumps(self._submit(PROGRAM_NOTICE_TARGET)))
        for prompt in PROGRAM_INPUTS:
            self.assertEqual(self._submit(prompt), {}, prompt)

    def test_recorded_program_notice_is_not_offered_as_an_answer(self) -> None:
        self._show_box("작업 폴더를 정리할까요?")
        self._submit("작업 폴더는 그대로 둬")
        path = next(self.log.glob("observations-*.jsonl"))
        human = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])

        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({**human, "text": ORCA_NOTICE}, ensure_ascii=False) + "\n")
        found = self._run_answers("find", "작업", "폴더", "정리").stdout

        self.assertIn("그대로 둬", found)
        self.assertNotIn("orchestration", found)

    def test_masks_secrets_before_writing(self) -> None:
        secrets = (
            "token=abcdef1234567890",
            "ghp_" + "a" * 30,
            '"password": "Example-Only-42"',
            "비밀번호는 Example-Only-43 입니다",
            "Authorization: Bearer abc.def",
            "https://user:Example-Only-44@example.com",
        )
        self._show_box("이 열쇠들로 접속할까요? " + " ".join(secrets))
        text = self._read_observations()[0]["text"]

        for secret in ("abcdef1234567890", "ghp_", "Example-Only-42", "Example-Only-43", "abc.def", "Example-Only-44"):
            self.assertNotIn(secret, text)

    def test_masks_whole_answer_to_a_secret_question(self) -> None:
        self._answer_dialog("서버 비밀번호를 알려 주실 수 있나요?", "hunter2")
        inputs = [entry for entry in self._read_observations() if entry["kind"] == "input"]

        self.assertNotIn("hunter2", json.dumps(inputs, ensure_ascii=False))

    def test_masks_secret_found_in_memory_before_attaching(self) -> None:
        memory = self.home / ".claude" / "projects" / "p" / "memory" / "deploy.md"
        memory.parent.mkdir(parents=True)
        memory.write_text(
            "---\nmetadata:\n  type: feedback\n---\n배포 서버 접속 token=EXAMPLEONLY99\n", encoding="utf-8"
        )
        output = self._submit("배포 서버 접속 방법")
        context = output["hookSpecificOutput"]["additionalContext"]

        self.assertIn("deploy.md", context)
        self.assertNotIn("EXAMPLEONLY99", context)

    def test_records_closing_question_once_and_after_a_continue(self) -> None:
        self._run_hook(self._make_stop("일을 끝냈습니다.\n\n변경은 저장했습니다.", False))
        self._run_hook(self._make_stop("요약입니다.\n\n이 계획을 승인하실까요?", False))
        self._run_hook(self._make_stop("요약입니다.\n\n이 계획을 승인하실까요?", True))
        self._run_hook(self._make_stop("다시 썼습니다.\n\n세 가지 가운데 무엇을 먼저 할까요?", True))
        texts = [entry["text"] for entry in self._read_observations()]

        self.assertEqual(len(texts), 2)
        self.assertIn("승인하실까요", texts[0])

    def test_denies_question_once_when_a_decision_answers_it(self) -> None:
        self._add_decision(DEPLOY_TARGET, "커밋 푸시는 묻지 말고 해", "approve")
        first = self._ask_dialog(DEPLOY_QUESTION)
        second = self._ask_dialog(DEPLOY_QUESTION)
        reason = first["hookSpecificOutput"]["permissionDecisionReason"]

        self.assertEqual(first["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertTrue(reason.startswith(NOTICE_PREFIX))
        self.assertIn("커밋 푸시는 묻지 말고 해", reason)
        self.assertEqual(second, {})

    def test_lead_that_is_not_a_decision_does_not_deny(self) -> None:
        self._answer_dialog(DEPLOY_QUESTION, "응")

        self.assertEqual(self._ask_dialog(DEPLOY_QUESTION), {})

    def test_latest_withdrawal_replaces_earlier_approvals(self) -> None:
        for answer in ("해", "응 해", "그래 해"):
            self._add_decision(DEPLOY_TARGET, answer, "approve")
        self._add_decision(DEPLOY_TARGET, "이제 묻고 해", "withdraw", "개발 환경에서만 " + "조건 " * 80)
        result = self._run_answers("find", "설정", "저장소", "규칙", "커밋", "푸시")
        decision_lines = [line for line in result.stdout.splitlines() if line.startswith("[decision]")]

        self.assertEqual(len(decision_lines), 1)
        self.assertIn("[withdraw, once; only 개발 환경에서만", decision_lines[0])

    def test_recorders_reading_shows_apart_from_the_users_limits(self) -> None:
        self._add_decision(DEPLOY_TARGET, "이런 것도 정하고 보고해", "approve", reading="화면 세부만")
        result = self._run_answers("find", "설정", "저장소", "규칙", "커밋", "푸시")
        decision_lines = [line for line in result.stdout.splitlines() if line.startswith("[decision]")]

        self.assertEqual(len(decision_lines), 1)
        self.assertIn("[approve, once; recorder's own reading, not the user's words: 화면 세부만]", decision_lines[0])
        self.assertNotIn("only", decision_lines[0])

    def test_observation_points_to_its_own_session_across_months(self) -> None:
        self.log.mkdir(parents=True)
        last_month = self.log / "observations-2000-01.jsonl"
        last_month.write_text("", encoding="utf-8")
        self._show_box("탭 이름 규칙을 바꿀까요?", "/transcripts/first.jsonl")
        self._submit("응 바꿔")
        result = self._run_answers("find", "이름", "규칙", "바꿀까요")

        self.assertIn("from /transcripts/first.jsonl", result.stdout)
        self.assertIn("탭 이름 규칙을 바꿀까요? → 응 바꿔", result.stdout)

    def test_keeps_long_transcript_path_readable(self) -> None:
        path = "/Users/u/.claude/projects/-Users-u-orca-workspaces-ai-config-repeated-questions/" + "a" * 36 + ".jsonl"
        self._show_box("배포 스크립트를 지금 돌릴까요?", path)

        self.assertEqual(self._read_observations()[0]["transcript"], path)

    def test_new_input_does_not_find_itself(self) -> None:
        self._show_box("배포 스크립트 규칙 변경을 지금 돌릴까요?")
        output = self._submit("배포 스크립트 규칙 변경 돌려줘")

        self.assertEqual(output, {})

    def test_reads_only_decision_rows_of_notes_index(self) -> None:
        index = self.home / "Documents" / "session-notes" / "project" / "INDEX.md"
        index.parent.mkdir(parents=True)
        index.write_text(
            "## 보고서\n| 11-28 | 탭 이름 터미널 보고서 | 끝남 |\n## 결정\n| 11-29 | 탭 이름은 터미널 목록 이름으로 | 정함 |\n",
            encoding="utf-8",
        )
        result = self._run_answers("find", "탭", "이름", "터미널")

        self.assertIn("INDEX.md:4", result.stdout)
        self.assertNotIn("INDEX.md:2", result.stdout)

    def test_unreadable_source_reports_incomplete_search(self) -> None:
        self._add_decision(DEPLOY_TARGET, "해", "approve")
        decisions = self.log / "decisions.jsonl"
        decisions.chmod(0)
        result = self._run_process([sys.executable, str(ANSWERS_SCRIPT), "find", "커밋", "푸시"], "")
        decisions.chmod(0o600)

        self.assertEqual(result.returncode, INCOMPLETE_EXIT_CODE)
        self.assertIn("search incomplete", result.stdout)

    def test_removes_observations_older_than_ninety_days(self) -> None:
        self.log.mkdir(parents=True)
        today = datetime.date.today()
        old = self.log / "observations-2000-01.jsonl"
        old.write_text("{}\n", encoding="utf-8")
        edge_day = today - datetime.timedelta(days=95)
        edge = self.log / f"observations-{edge_day:%Y-%m}.jsonl"
        kept_day = max(edge_day.replace(day=28), today - datetime.timedelta(days=80))
        lines = [f'{{"time": "{day.isoformat()}T09:00:00+09:00", "kind": "x"}}' for day in (edge_day, kept_day)]
        edge.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self._show_box("남길까요?")

        self.assertFalse(old.exists())
        self.assertNotIn(edge_day.isoformat(), edge.read_text(encoding="utf-8") if edge.exists() else "")

    def test_does_not_stop_turn_when_log_cannot_be_written(self) -> None:
        self.log.parent.mkdir(parents=True)
        self.log.write_text("not a folder", encoding="utf-8")
        hook_input = self._make_tool("PreToolUse", QUESTION_TOOL, {"questions": [{"question": "진행할까요?"}]})
        result = self._run_process([sys.executable, str(HOOK_SCRIPT)], json.dumps(hook_input))

        self.assertNotEqual(result.returncode, BLOCKING_EXIT_CODE)
        self.assertNotIn('"deny"', result.stdout)

    def test_log_files_are_private(self) -> None:
        self._show_box("진행할까요?")
        month_file = next(self.log.glob("observations-*.jsonl"))
        open_file = next((self.log / "open").glob("*.json"))

        self.assertEqual(month_file.stat().st_mode & 0o077, 0)
        self.assertEqual(open_file.stat().st_mode & 0o077, 0)

    def test_decision_is_copied_whole_to_this_computers_notes_file(self) -> None:
        self._add_decision(DEPLOY_TARGET, "해", "approve")
        self._add_decision("다른 일", "하지 마", "decline")
        copies = list(self.export.glob("decisions-*.jsonl"))
        name = (self.log / "computer-name").read_text(encoding="utf-8")

        self.assertEqual([path.name for path in copies], [f"decisions-{name}.jsonl"])
        self.assertEqual(copies[0].read_bytes(), (self.log / "decisions.jsonl").read_bytes())
        self.assertEqual(copies[0].stat().st_mode & 0o077, 0)

    def test_kept_computer_name_names_the_copy(self) -> None:
        self.log.mkdir(parents=True)
        (self.log / "computer-name").write_text("my-laptop\n", encoding="utf-8")
        self._add_decision(DEPLOY_TARGET, "해", "approve")

        self.assertTrue((self.export / "decisions-my-laptop.jsonl").is_file())

    def test_export_copies_decisions_made_before_the_copy_existed(self) -> None:
        self._add_decision(DEPLOY_TARGET, "해", "approve")
        for path in self.export.glob("*.jsonl"):
            path.unlink()
        result = self._run_answers("export")

        self.assertIn("copied to", result.stdout)
        self.assertEqual(len(next(self.export.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()), 1)

    def test_failed_notes_copy_keeps_the_decision_and_says_so(self) -> None:
        self.export.parent.mkdir(parents=True)
        self.export.write_text("not a folder", encoding="utf-8")
        command = [sys.executable, str(ANSWERS_SCRIPT), "add", "--target", DEPLOY_TARGET, "--answer", "해"]
        arguments = ["--relation", "approve", "--scope", "once", "--source", "session-0"]
        result = self._run_process([*command, *arguments], "")

        self.assertEqual(result.returncode, 0)
        self.assertIn("notes copy failed", result.stdout)
        self.assertIn(DEPLOY_TARGET, (self.log / "decisions.jsonl").read_text(encoding="utf-8"))

    def test_unreadable_decisions_never_empty_a_good_copy(self) -> None:
        self._add_decision(DEPLOY_TARGET, "해", "approve")
        copy = next(self.export.glob("decisions-*.jsonl"))
        before = copy.read_bytes()
        decisions = self.log / "decisions.jsonl"
        decisions.write_bytes(decisions.read_bytes() + b"\xff\n")
        result = self._run_process([sys.executable, str(ANSWERS_SCRIPT), "export"], "")

        self.assertEqual(result.returncode, INCOMPLETE_EXIT_CODE)
        self.assertEqual(copy.read_bytes(), before)

    def test_missing_decisions_never_empty_a_good_copy(self) -> None:
        self._add_decision(DEPLOY_TARGET, "해", "approve")
        copy = next(self.export.glob("decisions-*.jsonl"))
        before = copy.read_bytes()
        (self.log / "decisions.jsonl").unlink()
        result = self._run_answers("export")

        self.assertIn("nothing was copied", result.stdout)
        self.assertEqual(copy.read_bytes(), before)

    def test_kept_computer_name_with_path_characters_is_refused(self) -> None:
        self._add_decision(DEPLOY_TARGET, "해", "approve")
        (self.log / "computer-name").write_text("../outside", encoding="utf-8")
        result = self._run_process([sys.executable, str(ANSWERS_SCRIPT), "export"], "")

        self.assertEqual(result.returncode, INCOMPLETE_EXIT_CODE)
        self.assertFalse((self.export.parent / "outside.jsonl").exists())

    def test_new_computer_name_has_a_random_part(self) -> None:
        self._add_decision(DEPLOY_TARGET, "해", "approve")
        name = (self.log / "computer-name").read_text(encoding="utf-8")

        self.assertRegex(name, r"-[0-9a-f]{8}$")

    def _ask_dialog(self, question: str) -> dict[str, Any]:
        return self._run_hook(self._make_tool("PreToolUse", QUESTION_TOOL, {"questions": [{"question": question}]}))

    def _answer_dialog(self, question: str, answer: str) -> dict[str, Any]:
        hook_input = self._make_tool("PostToolUse", QUESTION_TOOL, {"questions": [{"question": question}]})

        return self._run_hook({**hook_input, "tool_response": {"answers": {question: answer}}})

    def _show_box(self, question: str, transcript: str = "/transcripts/t.jsonl") -> dict[str, Any]:
        hook_input = self._make_tool("PostToolUse", WRAP_UP_TOOL, {"recap": "", "ask": question, "actions": []})

        return self._run_hook({**hook_input, "transcript_path": transcript})

    def _submit(self, prompt: str) -> dict[str, Any]:
        return self._run_hook({"hook_event_name": "UserPromptSubmit", "session_id": SESSION, "prompt": prompt})

    def _add_decision(self, target: str, answer: str, relation: str, conditions: str = "", reading: str = "") -> None:
        self._run_answers(
            "add",
            *("--target", target, "--answer", answer, "--relation", relation),
            *("--scope", "once", "--source", "session-0", "--conditions", conditions, "--reading", reading),
        )

    def _make_tool(self, event: str, tool_name: str, tool_input: dict[str, Any]) -> dict[str, Any]:
        return {"hook_event_name": event, "tool_name": tool_name, "session_id": SESSION, "tool_input": tool_input}

    def _make_stop(self, message: str, active: bool) -> dict[str, Any]:
        return {
            "hook_event_name": "Stop",
            "session_id": SESSION,
            "last_assistant_message": message,
            "stop_hook_active": active,
        }

    def _run_hook(self, hook_input: dict[str, Any]) -> dict[str, Any]:
        result = self._run_process([sys.executable, str(HOOK_SCRIPT)], json.dumps(hook_input))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def _run_answers(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        result = self._run_process([sys.executable, str(ANSWERS_SCRIPT), *arguments], "")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def _run_process(self, command: list[str], stdin: str) -> subprocess.CompletedProcess[str]:
        environment = {**os.environ, "HOME": str(self.home)}

        return subprocess.run(command, input=stdin, capture_output=True, text=True, env=environment, check=False)

    def _read_observations(self) -> list[dict[str, Any]]:
        paths = sorted(self.log.glob("observations-*.jsonl"))
        lines = [line for path in paths for line in path.read_text(encoding="utf-8").splitlines()]

        return [json.loads(line) for line in lines if line.strip()]


class MaskSecretsTest(unittest.TestCase):
    """The label rule masks the value after a secret's label, never the words, counters, or Markdown marks of a
    sentence that only mentions one (second-brain weekly run and the Gemini review of the fix, 2026-12-21)."""

    def setUp(self) -> None:
        self.question_log = _load_question_log()

    def test_keeps_sentences_that_only_mention_a_label(self) -> None:
        for text in PROSE_AFTER_LABELS:
            with self.subTest(text=text):
                self.assertEqual(self.question_log.mask_secrets(text), text)

    def test_masks_the_value_after_a_korean_particle(self) -> None:
        value = make_fake(12, 5)
        cases = {
            f"비밀번호를 {value}로 바꿨다": f"비밀번호를 {MASK}로 바꿨다",
            f"비밀번호는 {value} 입니다": f"비밀번호는 {MASK} 입니다",
            f"'비밀번호'는 {value}": f"'비밀번호'는 {MASK}",
            f"비밀번호를 `{value}`로 바꿨다": f"비밀번호를 `{MASK}`로 바꿨다",
            "비밀번호는 a사과나무12": f"비밀번호는 {MASK}",
            "비밀번호는 !사과나무12": f"비밀번호는 {MASK}",
            "비밀번호는 1234사과나무": f"비밀번호는 {MASK}",
            "비밀번호는 ㄱㄴㄷ1234": f"비밀번호는 {MASK}",
            "비밀번호는사과나무12": f"비밀번호는{MASK}",
            "비밀번호를 사과나무12로 바꿨다": f"비밀번호를 {MASK}로 바꿨다",
            "비밀키는 사과나무12": f"비밀키는 {MASK}",
            "접속키는 사과나무12": f"접속키는 {MASK}",
            "인증 토큰은 482913": f"인증 토큰은 {MASK}",
            "accessToken은 482913": f"accessToken은 {MASK}",
            "refreshToken이 98765432": f"refreshToken이 {MASK}",
            "토큰 값은 482913": f"토큰 값은 {MASK}",
            "토큰은 482913": f"토큰은 {MASK}",
            "토큰은 12345678901234567890": f"토큰은 {MASK}",
            f"토큰은 비밀번호가 {value}": f"토큰은 비밀번호가 {MASK}",
            f"토큰은 password가 {value}": f"토큰은 password가 {MASK}",
            f"토큰 값은 {value}": f"토큰 값은 {MASK}",
            f"토큰이 {value}": f"토큰이 {MASK}",
            f"비번으로 '{value}'를 넣었다": f"비번으로 '{MASK}'를 넣었다",
            f"accessToken은 {value}": f"accessToken은 {MASK}",
            f"인증 번호가 {value}": f"인증 번호가 {MASK}",
            f'"토큰"은 {value}': f'"토큰"은 {MASK}',
        }

        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.question_log.mask_secrets(text), expected)

    def test_masks_a_secret_looking_value_after_a_space(self) -> None:
        value = make_fake(10, 7)
        cases = {
            f"password {value}": f"password {MASK}",
            f'"password" {value}': f'"password" {MASK}',
            f"dbPassword {value}": f"dbPassword {MASK}",
            f"accessToken {value}": f"accessToken {MASK}",
            f"비밀번호 값 {value}": f"비밀번호 값 {MASK}",
            f"token password {value}": f"token password {MASK}",
            "token otp 482913": f"token otp {MASK}",
            "MFA token 482913": f"MFA token {MASK}",
            "인증 토큰 482913": f"인증 토큰 {MASK}",
            "token 1234_5678_9012_3456": f"token {MASK}",
            f"토큰 {value}": f"토큰 {MASK}",
            "비밀번호 hunter": f"비밀번호 {MASK}",
            "비밀번호 !사과나무12": f"비밀번호 {MASK}",
            "otp 482913": f"otp {MASK}",
            f"secret {value.lower()}{value.lower()}": f"secret {MASK}",
            f"stripeApiKey sk_live_{value}": f"stripeApiKey {MASK}",
        }

        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.question_log.mask_secrets(text), expected)

    def test_masks_the_value_after_a_colon_or_equals(self) -> None:
        value = make_fake(14, 9)
        cases = {
            f"token={value}": f"token={MASK}",
            f'"password": "{value}"': f'"password": "{MASK}"',
            f"api_key: {value}": f"api_key: {MASK}",
            f"DB_PASSWORD_PROD={value}": f"DB_PASSWORD_PROD={MASK}",
            f"client-secret = {value}": f"client-secret = {MASK}",
            f"password : {value}": f"password : {MASK}",
            f"비밀번호: {value}": f"비밀번호: {MASK}",
            f"토큰값={value}": f"토큰값={MASK}",
            f"비밀번호값={value}": f"비밀번호값={MASK}",
            f"토큰값:{value}": f"토큰값:{MASK}",
            f"토큰 값: {value}": f"토큰 값: {MASK}",
            f"token:    {value}": f"token:    {MASK}",
        }

        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.question_log.mask_secrets(text), expected)

    def test_masks_a_value_glued_to_a_label(self) -> None:
        """A value written right after its label, or after a quote, is masked: after a password's label any word but
        an ending or a listed word, after a weaker label one that holds a digit or a secret's shape, as the earlier
        rule did, while words that only start with a label stay."""
        value = make_fake(10, 14)
        cases = {
            "passwordhunter2": f"password{MASK}",
            "password123": f"password{MASK}",
            "PASSWORD1234 끝": f"PASSWORD{MASK} 끝",
            "mypassword2024!": f"mypassword{MASK}",
            "비밀번호hunter2로 바꿨다": f"비밀번호{MASK}로 바꿨다",
            "비밀번호사과나무12": f"비밀번호{MASK}",
            "otp482913": f"otp{MASK}",
            "accessToken123abc": f"accessToken{MASK}",
            "mytoken123": f"mytoken{MASK}",
            "password'hunter2": f"password'{MASK}",
            f'token"{value}': f'token"{MASK}',
            f"mytoken {value}": f"mytoken {MASK}",
            "token hunter2입니다": f"token {MASK}입니다",
            "otp 482913입니다": f"otp {MASK}입니다",
        }

        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.question_log.mask_secrets(text), expected)
        for text in GLUED_PROSE:
            with self.subTest(text=text):
                self.assertEqual(self.question_log.mask_secrets(text), text)

    def test_masks_what_the_installed_rule_hid(self) -> None:
        """Values the earlier rule hid stay hidden: before a Korean copula, after a qualified or compound token or
        one-time code label, after a quoted label, between quotes, inside a glued chunk with a second label, and in a
        nested list (second Gemini review, 2026-12-22); after a joiner, a symbol, an unmatched wrapper, a spaced
        particle, a past copula, a qualified token label, or a short label inside a word (third review)."""
        cases = {
            "OTP는 1234입니다": f"OTP는 {MASK}입니다",
            "pwd 9999입니다": f"pwd {MASK}입니다",
            "otp1234입니다": f"otp{MASK}입니다",
            "secret은 !@#12입니다": f"secret은 {MASK}입니다",
            "비밀번호는 hunter2입니다": f"비밀번호는 {MASK}입니다",
            "토큰은 482913입니다": f"토큰은 {MASK}입니다",
            "토큰은 482913요": f"토큰은 {MASK}요",
            "MFA token 482913입니다": f"MFA token {MASK}입니다",
            "access_token은 482913로": f"access_token은 {MASK}로",
            "refresh-token은 98765432입니다": f"refresh-token은 {MASK}입니다",
            "보안토큰은 482913입니다": f"보안토큰은 {MASK}입니다",
            "totp 482913": f"totp {MASK}",
            "HOTP 482913": f"HOTP {MASK}",
            "dbpwd 123456": f"dbpwd {MASK}",
            "TOTP'482913": f"TOTP'{MASK}",
            "'비밀번호는' hunter2": f"'비밀번호는' {MASK}",
            '"토큰은" abc123def': f'"토큰은" {MASK}',
            '"password""hunter2"': f'"password""{MASK}"',
            "'비밀번호''사과나무12'": f"'비밀번호''{MASK}'",
            "비밀번호는 '무궁화삼천리'": f"비밀번호는 '{MASK}'",
            '비밀번호로 "사과나무"를 썼다': f'비밀번호로 "{MASK}"를 썼다',
            "토큰과password1234": f"토큰과password{MASK}",
            "token_비밀번호1234": f"token_비밀번호{MASK}",
            "토큰은 " + "가" * 130 + "비밀번호는hunter2": "토큰은 " + "가" * 130 + f"비밀번호는{MASK}",
            "토큰도hunter2": f"토큰도{MASK}",
            "Passwords:\npassword: hunter2": f"Passwords:\npassword: {MASK}",
            "비밀번호확인=hunter2": f"비밀번호확인={MASK}",
            "password-1234": f"password{MASK}",
            "비밀번호 " + "가" * 129: f"비밀번호 {MASK}",
            "비밀번호는 무궁화삼천리": f"비밀번호는 {MASK}",
            "비밀번호를 무궁화로 바꿨다": f"비밀번호를 {MASK} 바꿨다",
            "passwordabcdefgh": f"password{MASK}",
            "password sunshine": f"password {MASK}",
            "암호 사과나무": f"암호 {MASK}",
            "passphrase correcthorse": f"passphrase {MASK}",
            "비밀번호가 짧으면": f"비밀번호가 {MASK}",
            "비밀번호는 나비": f"비밀번호는 {MASK}",
            "비밀번호는 오렌지": f"비밀번호는 {MASK}",
            "비밀번호는 화이트": f"비밀번호는 {MASK}",
            "비밀번호는 과일": f"비밀번호는 {MASK}",
            "비밀번호는 창문": f"비밀번호는 {MASK}",
            "비밀번호는 나비!": f"비밀번호는 {MASK}",
            "비밀번호는 오렌지#": f"비밀번호는 {MASK}",
            "비밀번호는 변경!불가": f"비밀번호는 {MASK}",
            "비밀번호는 화이트-하우스": f"비밀번호는 {MASK}",
            "비밀번호는 변경불가": f"비밀번호는 {MASK}",
            "비밀번호는 호랑이": f"비밀번호는 {MASK}",
            "암호는 사과": f"암호는 {MASK}",
            "비밀번호는 '변경불가'": f"비밀번호는 '{MASK}'",
            "암호화이트": f"암호{MASK}",
            "비밀번호나비": f"비밀번호{MASK}",
            "password a": f"password {MASK}",
            "토큰 값hunter2": f"토큰 값{MASK}",
            "password-correct-horse-2": f"password{MASK}",
            "비밀번호-사과-1234": f"비밀번호{MASK}",
            "password#!@#$": f"password{MASK}",
            "password *manager": f"password {MASK}",
            "비밀번호는 변경)": f"비밀번호는 {MASK}",
            "암호화hunter2": f"암호{MASK}",
            "암호화한강": f"암호{MASK}",
            "passwordthis": f"password{MASK}",
            '비밀번호는 " hunter2"': f'비밀번호는 " {MASK}"',
            "비밀번호 는 hunter2": f"비밀번호 {MASK} {MASK}",
            "password: hunter2Pwd=": f"password: {MASK}",
            "Passwords:\n  password1: hunter2": f"Passwords:\n  password1: {MASK}",
            'secrets:\n  "api_key": "abc12345"': f'secrets:\n  "api_key": "{MASK}"',
            "OTP는 1234였어요": f"OTP는 {MASK}였어요",
            "token-482913.": f"token{MASK}",
            "OTP_123456로": f"OTP{MASK}로",
            "secret_v2_9fj2k3l4m5": f"secret{MASK}",
            "토큰은 482913이 맞다": f"토큰은 {MASK}이 맞다",
            "MFA token 482913을 입력": f"MFA token {MASK}을 입력",
            "보안 토큰은 482913을 썼다": f"보안 토큰은 {MASK}을 썼다",
            "userpwd 123456": f"userpwd {MASK}",
            "SMSOTP 482913": f"SMSOTP {MASK}",
            "password: abc`123": f"password: {MASK}",
            "password_abc.md": f"password{MASK}",
            "token-hunter2로": f"token{MASK}로",
            "토큰은 " + "가" * 130 + ";xotp는 hunter2": "토큰은 " + "가" * 130 + f";xotp는 {MASK}",
            "auth.token 150000까지": f"auth.token {MASK}까지",
            "세션 토큰 150000을": f"세션 토큰 {MASK}을",
            "API token 482913을": f"API token {MASK}을",
            'password " hunter2"': f'password " {MASK}"',
            'token " abc123"': f'token " {MASK}"',
            "password-1234.md": f"password{MASK}",
            "토큰 값는this": f"토큰 값는{MASK}",
            "passwordhunter2Pwd=": f"password{MASK}=",
            "토큰은 " + "가" * 115 + ";비밀번호는hunter2;rootpath": "토큰은 " + "가" * 115 + f";비밀번호는{MASK}",
            "OTP는 1234입니다.": f"OTP는 {MASK}입니다.",
            "토큰은 482913입니다;": f"토큰은 {MASK}입니다;",
            "token-482913": f"token{MASK}",
            "OTP_123456": f"OTP{MASK}",
            "secret_9fj2k3l4m5": f"secret{MASK}",
            "password: hunter2pwd=": f"password: {MASK}",
            "conf: my_api_key: abc123": f"conf: my_api_key: {MASK}",
            "보안토큰은 482913을": f"보안토큰은 {MASK}을",
            "비밀번호_1234": f"비밀번호{MASK}",
            "토큰 값은 abcdefgh": f"토큰 값은 {MASK}",
            "secret값 mysecret!": f"secret값 {MASK}",
        }

        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.question_log.mask_secrets(text), expected)

    def test_still_masks_every_secret_shape(self) -> None:
        texts = (
            "-----BEGIN RSA " + "PRIVATE KEY-----\n" + make_fake(64) + "\n-----END RSA " + "PRIVATE KEY-----",
            "Bearer " + make_fake(24, 1),
            "Basic " + make_fake(16, 2),
            "https://user:" + make_fake(12, 3) + "@example.com",
            "sk-" + make_fake(24, 4),
            "sk_" + "test_" + make_fake(20, 10),
            "ghp_" + make_fake(36, 5),
            "glpat-" + make_fake(20, 6),
            "AKIA" + make_fake(16, 7).upper(),
            "ASIA" + make_fake(16, 13).upper(),
            make_fake(44, 8),
            "0123456789abcdef" * 3,
        )

        for text in texts:
            with self.subTest(text=text[:12]):
                masked = self.question_log.mask_secrets(f"값 {text} 끝")

                self.assertNotIn(text, masked)
                self.assertIn(MASK, masked)

    def test_masks_the_second_brain_probe_cases(self) -> None:
        """All 27 secret forms and 13 sentences of the second-brain probe (masking_probe.py, 2026-12-21) and the forms
        its reviewer added, checked against exact masked outputs."""
        fake = make_fake(10, 11)
        cases = {
            f"token={fake}": f"token={MASK}",
            "ghp_" + make_fake(30, 12): MASK,
            '"password": "Example-Only-42"': f'"password": "{MASK}"',
            "비밀번호는 Example-Only-43 입니다": f"비밀번호는 {MASK} 입니다",
            "Authorization: Bearer abc.def": f"Authorization: {MASK}",
            "https://user:Example-Only-44@example.com": f"https{MASK}example.com",
            "token=EXAMPLEONLY99": f"token={MASK}",
            "비밀번호는 hunter2": f"비밀번호는 {MASK}",
            "비밀번호 1234": f"비밀번호 {MASK}",
            "토큰 abcdEFGH1234": f"토큰 {MASK}",
            "API key: sk-live-xyz": f"API key: {MASK}",
            f"password={fake}": f"password={MASK}",
            'secret="hello"': f'secret="{MASK}"',
            "토큰값은 abc123": f"토큰값은 {MASK}",
            "비밀번호를 hunter2로 바꿨다": f"비밀번호를 {MASK}로 바꿨다",
            "pwd: x": f"pwd: {MASK}",
            "OTP 482913": f"OTP {MASK}",
            "인증 번호 482913": f"인증 번호 {MASK}",
            "비번은 qwerty": f"비번은 {MASK}",
            f"accessToken={fake}": f"accessToken={MASK}",
            "dbPassword: hunter2": f"dbPassword: {MASK}",
            f"appSecret={fake}": f"appSecret={MASK}",
            "SECRET_KEY=django-insecure-xyz": f"SECRET_KEY={MASK}",
            "token2=abc": f"token2={MASK}",
            "stripeApiKey: sk_live_abc": f"stripeApiKey: {MASK}",
            f"refreshToken: {fake}": f"refreshToken: {MASK}",
            "APITOKEN=xyz789": f"APITOKEN={MASK}",
            f'"authToken": "{fake}"': f'"authToken": "{MASK}"',
            f"SECRET_KEY_BASE={fake}": f"SECRET_KEY_BASE={MASK}",
            f"tokenValue={fake}": f"tokenValue={MASK}",
            "mytoken=abc": f"mytoken={MASK}",
            f"secretKey: {fake}": f"secretKey: {MASK}",
            "password1: hunter2": f"password1: {MASK}",
            "passwordHash: $2b$10$abcdefgh": f"passwordHash: {MASK}",
            "password sunshine": f"password {MASK}",
            "비밀번호 사과나무12": f"비밀번호 {MASK}",
            "비밀번호를 사과나무12로 바꿨다": f"비밀번호를 {MASK}로 바꿨다",
        }

        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.question_log.mask_secrets(text), expected)
        for text in SECOND_BRAIN_PROSE:
            with self.subTest(text=text):
                self.assertEqual(self.question_log.mask_secrets(text), text)

    def test_masks_a_long_label_line_quickly(self) -> None:
        texts = (
            "token:" + " " * 40000,
            'token: "' + " " * 40000,
            "token." * 7000,
            "토큰은 " * 10000,
            "token " * 8000,
            "비밀번호 " + "가" * 40000,
            "토큰은" * 10000,
            "비밀번호가" * 8000,
            "token." * 7000 + "1",
            "token." * 7000 + "= ",
            "비번" * 20000 + " :",
            "password: " + "token" * 16000 + "!:",
        )

        for text in texts:
            with self.subTest(text=text[:8]):
                started = time.monotonic()

                self.question_log.mask_secrets(text)
                self.assertLess(time.monotonic() - started, SLOW_TEXT_SECONDS)


def _load_question_log() -> ModuleType:
    path = REPOSITORY_ROOT / "scripts" / "question_log.py"
    specification = importlib.util.spec_from_file_location("question_log", path)

    if specification and specification.loader:
        module = importlib.util.module_from_spec(specification)

        sys.modules["question_log"] = module
        specification.loader.exec_module(module)
        return module
    else:
        raise ImportError("cannot load question_log")


if __name__ == "__main__":
    unittest.main()
