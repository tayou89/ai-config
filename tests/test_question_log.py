#!/usr/bin/env python3
"""Tests for scripts/question-log-hook.py, scripts/question_log.py, and scripts/past-answers.py."""

from __future__ import annotations

import datetime
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))

import question_log
from secret_fakes import FAKE, FAKE_SHORT, make_fake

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
KEY_BLOCK_START = "-----BEGIN RSA " + "PRIVATE KEY-----"
KEY_BLOCK_END = "-----END RSA " + "PRIVATE KEY-----"
KEY_BLOCK = f"{KEY_BLOCK_START}\nabc\n{KEY_BLOCK_END}"
SPAN_FRAGMENTS = (
    "token",
    "password",
    "비밀번호는",
    "api_key",
    "Bearer ",
    "basic ",
    "sk-",
    "ghp_",
    "AKIA",
    "=",
    ":",
    '"',
    "'",
    " ",
    "\n",
    ",",
    "+",
    "은",
    "a",
    question_log.MASK,
    "https://user:pass@host/",
    "/path/to/file",
    KEY_BLOCK_START,
    KEY_BLOCK_END,
    KEY_BLOCK,
    FAKE,
    FAKE_SHORT,
    make_fake(20, 5),
    make_fake(16).upper(),
    "0123456789abcdef" * 3,
)
SPAN_SAMPLE_COUNT = 3000
SPAN_SAMPLE_SEED = 11
SPAN_SAMPLE_MAX_FRAGMENTS = 16


class QuestionLogTest(unittest.TestCase):
    def setUp(self) -> None:
        self._home = tempfile.TemporaryDirectory()
        self.home = Path(self._home.name)
        self.log = self.home / ".claude" / "question-log"
        self.export = self.home / "Documents" / "session-notes" / ".question-log"

    def tearDown(self) -> None:
        self._home.cleanup()

    def test_questions_made_at_the_same_moment_get_different_ids(self) -> None:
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


class SecretSpansTest(unittest.TestCase):
    def test_spans_mark_what_each_pattern_in_turn_hides(self) -> None:
        sampler = random.Random(SPAN_SAMPLE_SEED)

        for _ in range(SPAN_SAMPLE_COUNT):
            count = sampler.randint(0, SPAN_SAMPLE_MAX_FRAGMENTS)
            text = "".join(sampler.choice(SPAN_FRAGMENTS) for _ in range(count))
            spans = question_log.find_secret_spans(text)

            self.assertEqual(question_log.mask_secrets(text), _mask_each_pattern_in_turn(text), text)
            self.assertEqual(_mask_by_spans(text, spans), _mask_each_pattern_in_turn(text), text)
            self.assertTrue(_are_ordered_apart(spans), (text, spans))

    def test_span_holds_the_quote_marks_the_masking_takes(self) -> None:
        text = f'"password": "{FAKE_SHORT}" 다음'
        spans = question_log.find_secret_spans(text)

        self.assertEqual(spans, [(1, text.index(f'{FAKE_SHORT}"') + len(FAKE_SHORT))])
        self.assertEqual(text[spans[0][0] : spans[0][1]].count('"'), 2)

    def test_later_match_over_marks_takes_every_hidden_part(self) -> None:
        one_mark = f"password=Bearer {FAKE_SHORT} 끝"
        two_marks = f"password=sk-{make_fake(20, 5)}+ghp_{make_fake(20, 9)} 끝"

        self.assertEqual(question_log.find_secret_spans(one_mark), [(0, one_mark.index(" 끝"))])
        self.assertEqual(question_log.find_secret_spans(two_marks), [(0, two_marks.index(" 끝"))])

    def test_touching_secrets_stay_two_spans(self) -> None:
        secret = f"password={FAKE_SHORT}"
        text = f"{KEY_BLOCK}{secret}"

        self.assertEqual(question_log.find_secret_spans(text), [(0, len(KEY_BLOCK)), (len(KEY_BLOCK), len(text))])
        self.assertEqual(question_log.mask_secrets(text), question_log.MASK * 2)

    def test_mark_already_in_the_text_is_not_a_span_until_a_pattern_takes_it(self) -> None:
        secret = f"password={FAKE_SHORT}"
        text = f"앞 {question_log.MASK} 뒤 {secret}"
        labelled = f"password={question_log.MASK}"

        self.assertEqual(question_log.find_secret_spans(f"앞 {question_log.MASK} 뒤"), [])
        self.assertEqual(question_log.find_secret_spans(text), [(text.index(secret), len(text))])
        self.assertEqual(question_log.find_secret_spans(labelled), [(0, len(labelled))])

    def test_same_words_inside_and_after_a_secret_give_exact_spans(self) -> None:
        first = f'{KEY_BLOCK_START}\n" 구분 "\n{KEY_BLOCK_END}'
        second = f'"password": "{FAKE_SHORT}"'
        text = f'{first}" 구분 "{second}'
        second_start = text.index(second) + 1

        self.assertEqual(question_log.find_secret_spans(text), [(0, len(first)), (second_start, len(text) - 1)])

    def test_text_without_secrets_has_no_spans(self) -> None:
        self.assertEqual(question_log.find_secret_spans(""), [])
        self.assertEqual(question_log.find_secret_spans("평범한 문장입니다."), [])


def _mask_each_pattern_in_turn(text: str) -> str:
    masked = text

    for pattern in question_log._SECRET_PATTERNS:
        masked = pattern.sub(question_log.MASK, masked)
    return masked


def _mask_by_spans(text: str, spans: list[tuple[int, int]]) -> str:
    ends = [0, *(end for _, end in spans)]
    starts = [*(start for start, _ in spans), len(text)]

    return question_log.MASK.join(text[end:start] for end, start in zip(ends, starts))


def _are_ordered_apart(spans: list[tuple[int, int]]) -> bool:
    is_each_nonempty = all(start < end for start, end in spans)
    is_each_after_the_last = all(spans[index][1] <= spans[index + 1][0] for index in range(len(spans) - 1))

    return is_each_nonempty and is_each_after_the_last


if __name__ == "__main__":
    unittest.main()
