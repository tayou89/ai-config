#!/usr/bin/env python3
"""Tests for scripts/user-step-hook.py."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = REPOSITORY_ROOT / "scripts" / "user-step-hook.py"
WRAP_UP_TOOL = "mcp__ccd_turn__wrap_up"
PRE_TOOL_USE = "PreToolUse"
STOP = "Stop"
HOOK_OUTPUT_KEY = "hookSpecificOutput"
NOTICE_PREFIX = "[USER STEP]"
BLOCK = "block"


class UserStepHookTest(unittest.TestCase):
    def test_continues_closing_message_that_hands_over_a_settings_step(self) -> None:
        message = "합치기가 멈췄습니다.\n\n사용자께서 GitHub 설정 하나를 바꿔 주셔야 이어 갈 수 있습니다."
        output = self._run_stop(message, stop_hook_active=False)

        self.assertEqual(output["decision"], BLOCK)
        self.assertIn(NOTICE_PREFIX, output["reason"])
        self.assertIn("바꿔 주셔야", output["reason"])
        self.assertIn("signed-in browsers", output["reason"])

    def test_continues_other_hand_step_forms(self) -> None:
        messages = [
            "기획 탭 이름이 아직 그대로입니다. 그 탭에서 이름 바꾸는 명령을 입력해 주세요.",
            "맥 앱 설치는 직접 해 주셔야 할 수 있습니다.",
            "Herdr를 더 시험하려면 사용자께서 맥에 앱을 설치하셔야 합니다.",
            "GitHub 설정 화면을 열어 주세요.",
            "목록에서 저장소를 선택해 주세요.",
            "설정에서 저장소를 추가하세요.",
            "저장소를 추가해 주시면 오류가 없어집니다.",
            "To finish, please open the settings page and add the repository.",
            "Open GitHub settings and add the repository.",
        ]

        for message in messages:
            with self.subTest(message=message):
                self.assertEqual(self._run_stop(message, stop_hook_active=False)["decision"], BLOCK)

    def test_routes_tried_or_a_nearby_reason_do_not_pass_on_their_own(self) -> None:
        messages = [
            "이 탭의 브라우저는 GitHub에 로그인돼 있지 않아, 저장소 추가는 직접 해 주셔야 합니다.",
            "ego 브라우저로 시도했지만 로그인돼 있지 않아 저장소를 추가해 주세요.",
            "다른 브라우저는 시도해 보지 않았습니다. 저장소를 추가해 주세요.",
            "설정 창에서 저장소를 추가해 주세요.",
            "기존 키는 그대로입니다. 저장소를 추가해 주세요.",
            "결제는 승인받았습니다. 앱을 설치해 주세요.",
            "인증 번호는 직접 입력해 주세요.\n\n그다음 앱을 설치해 주세요.",
        ]

        for message in messages:
            with self.subTest(message=message):
                self.assertEqual(self._run_stop(message, stop_hook_active=False)["decision"], BLOCK)

    def test_checks_every_request_and_relayed_quotes(self) -> None:
        messages = [
            "작업 탭의 요청입니다. “저장소를 추가해 주세요.” 그대로 진행해 주시면 됩니다.",
            "사용자께서 결정하셔야 하며 저장소를 추가해 주세요.",
            "사용자께서 하실 일이 생기면 알려드리니 지금은 앱을 설치해 주세요.",
            "세션이 멈췄으니 앱을 설치해 주세요.",
        ]

        for message in messages:
            with self.subTest(message=message):
                self.assertEqual(self._run_stop(message, stop_hook_active=False)["decision"], BLOCK)

    def test_passes_steps_only_the_user_can_take(self) -> None:
        messages = [
            "그 탭의 확인 창에서 1번을 눌러 주세요.",
            '노트북에 오시면 그 탭에서 "1. Yes"를 눌러 주세요.',
            "카카오 키는 비밀 값이라 사용자께서 직접 넣으셔야 합니다.",
            "원래 폴더는 안전장치가 막아 두어, 직접 하시려면 아래 한 줄을 붙여 넣어 주세요.",
            "Cloudflare에 결제 카드를 등록해 주세요.",
            "운영체제 동의 창에서 허용을 눌러 주세요.",
            "블루투스 설정에서 키보드를 연결해 주세요.",
            "Open the Bluetooth settings and pair the keyboard.",
        ]

        for message in messages:
            with self.subTest(message=message):
                self.assertIsNone(self._run_stop(message, stop_hook_active=False))

    def test_passes_decisions_negations_mentions_and_code(self) -> None:
        messages = [
            "사용자께서 하실 일은 없습니다.",
            "기존 결정의 자리를 바꾸므로 사용자께서 정해 주셔야 해요.",
            "추천은 A입니다. 맞으면 승인해 주세요.",
            '훅은 "설정을 바꿔 주세요" 같은 문장을 찾습니다.',
            "사용자께서 하실 일이 생기면 이 탭에서 여쭙겠습니다.",
            "방향을 선택해 주세요.",
            "보고서는 아래 링크로 열어 보세요.",
            "명령은 `git push`입니다.\n\n```\n설정을 바꿔 주세요\n```",
            "I added the hook and ran the tests.",
            "Open questions: none.",
            "Select one of the options below.",
            "1. Add the hook to the settings file.",
            "GitHub에 로그인해 주세요.",
        ]

        for message in messages:
            with self.subTest(message=message):
                self.assertIsNone(self._run_stop(message, stop_hook_active=False))

    def test_skips_a_turn_already_continued(self) -> None:
        self.assertIsNone(self._run_stop("설정을 바꿔 주세요.", stop_hook_active=True))

    def test_notices_wrap_up_box_that_hands_over_a_step(self) -> None:
        tool_input = {"recap": "합치기가 멈췄습니다.", "ask": "GitHub 설정에서 저장소를 추가해 주시겠어요?"}
        output = self._run_pre(WRAP_UP_TOOL, tool_input)
        context = str(output[HOOK_OUTPUT_KEY]["additionalContext"])

        self.assertIn(NOTICE_PREFIX, context)
        self.assertNotIn("permissionDecision", output[HOOK_OUTPUT_KEY])
        self.assertIsNone(self._run_pre(WRAP_UP_TOOL, {"recap": "다 끝났습니다.", "ask": "합칠까요?"}))

    def test_passes_unrelated_tool_and_shows_bad_input_as_a_hook_error(self) -> None:
        self.assertIsNone(self._run_pre("Bash", {"command": "echo 설정을 바꿔 주세요"}))
        completed = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input="not json",
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual((completed.returncode, completed.stdout), (1, ""))
        self.assertIn("user-step-hook:", completed.stderr)

    def _run_pre(self, tool_name: str, tool_input: dict[str, Any]) -> Any:
        return self._run({"hook_event_name": PRE_TOOL_USE, "tool_name": tool_name, "tool_input": tool_input})

    def _run_stop(self, message: str, stop_hook_active: bool) -> Any:
        hook_input = {"hook_event_name": STOP, "stop_hook_active": stop_hook_active, "last_assistant_message": message}

        return self._run(hook_input)

    def _run(self, hook_input: dict[str, Any]) -> Any:
        completed = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=json.dumps(hook_input),
            capture_output=True,
            text=True,
            check=True,
        )

        return json.loads(completed.stdout) if completed.stdout.strip() else None


if __name__ == "__main__":
    unittest.main()
