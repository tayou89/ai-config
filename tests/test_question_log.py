#!/usr/bin/env python3
"""Tests for scripts/question-log-hook.py, scripts/question_log.py, and scripts/past-answers.py."""

from __future__ import annotations

import datetime
import importlib.util
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from functools import partial
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple, Optional
from unittest import mock

import question_log_installed_rule
import time_budget
from program_inputs import (
    APP_CONTEXT_BLOCK,
    APP_CONTEXT_WORDS,
    ORCA_CHAT_MESSAGE,
    ORCA_NOTICE,
    PEER_HEADER,
    PEER_NOTE,
    PROGRAM_PROMPTS,
    SESSION_RENAME,
    USER_WORDS_BESIDE_PROGRAM_PROMPTS,
)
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
    *PROGRAM_PROMPTS,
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
LONG_MESSAGE_LINES = 20_000
# A started brief that quotes its own closing tag on a line, which the line-split reading takes whole (re-review
# 2026-12-27).
QUOTING_BRIEF = (
    "<pasted_content>\n[STARTED BY SESSION abc]\nCheck the closing tag:\n</pasted_content>\nand fix the scanner.\n"
    "</pasted_content>"
)
# The user's own prose naming the app's note tags mid-text, which stay theirs (re-review 2026-12-27).
USER_PROSE_WITH_APP_TAGS = '여는 <artifact-view-context artifact="a"> 뒤에 닫는 </artifact-view-context> 없을 때'
# Two Orca chat messages glued on one line, the first rule longer than its 20 dashes (review of the change, 2026-12-27).
GLUED_ORCA_CHATS = "──── From: a ────\nhi\n" + "─" * 24 + " From: b ────\nho\n" + "─" * 20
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
    "plans/plan-secret-mask-v2.done.md",
    "review-secret-urls-2026-12-07.md",
    "scripts/secret_files.py#L120",
    "[[token-budget-2026-12-21]]",
    "[[비밀번호-교훈-2026-12-21]]",
    "tiktoken-0.7.0",
    "암호화2단계",
    'dict["password"].strip()',
    'row["token"][0]',
    'os.getenv("PASSWORD").strip()',
    "check the passwords' strength",
    "python-otp-1.2",
    "[[token-2026-12-21]]",
    "pyotp 2.9.0",
    "[[비밀번호-2026-12-21]]",
    'row["token값"][0]',
    'dict["비밀번호 값"].strip()',
    "tiktoken-0.7.0.",
)
# Names and counts no restore rule can tell from a secret; they stay masked as the installed rule masked them.
UNRESTORED_SHAPES = (
    "hotpot123",
    "footpath2",
    "max_tokens_2",
    '"password"(optional)',
    "password-1234.md",
    "(토큰 150000까지)",
    "토큰 150000으로.",
)
CHECKER_PROSE = (
    "토큰 사용량을 줄인다",
    "비밀번호 2단계 인증을 켠다",
    "토큰 (사용량)을 본다",
    "토큰 **사용량**이 늘었다",
    "토큰 - 사용량 표",
    "[토큰 사용량](https://example.com/a)을 본다",
    "비밀번호를 변경할까요?",
    "비밀번호는 필수인가요?",
    "비밀번호가 있는지 확인",
    "비밀번호는 8자리였습니다",
    "토큰 수를 센다",
    "비밀번호 정책을 바꾼다",
    "password manager를 쓴다",
    "password reset 메일을 보낸다",
    "the token budget is large",
    "토큰이 부족하다",
    "토큰 한도를 올렸다",
    "암호화 방식을 정한다",
    "비밀번호 입력 칸이 비어 있다",
    "비밀번호 관리자를 설치한다",
    "secret 값은 .env에 둔다",
    "[[비밀번호-교훈-2026-12-21]]를 읽는다",
    "tokiktoken-0.7.0은 설치됨",
    "OTP code를 입력한다",
    "pwd command를 쓴다",
    "토큰 150000까지 허용",
    "토큰을 아낀다",
    "Passwords:\n  check the policy",
    "API key rotation 정책",
    "secret scanning을 켠다",
    "토큰 사용량 (월간)",
    "비밀번호 재설정 링크",
    "비밀번호를 잊었을 때",
    "password policy: at least 12 characters",
    "api key는 .env에서 읽는다",
    "토큰은 세션마다 따로 센다",
    "비밀번호 이름표",
    "토큰 150000으로 제한한다",
    "토큰이 200k를 넘으면",
    "토큰 값을 줄인다",
)
# The shapes the independent check of 7d6d93e and the fourth review of ed864ea showed (2026-12-22), masked at least as
# the installed rule masked them.
CHECKED_LEAKS = {
    "token-482913이다": MASK,
    "OTP는 1234이다": f"OTP는 {MASK}",
    "pwd 9999이다": f"pwd {MASK}",
    "secret-12345678이다": MASK,
    "token-482913야": MASK,
    "secret key는hunter2": f"secret {MASK}",
    "secret_key는hunter2": MASK,
    "secret-key는hunter2": MASK,
    'password("mysecret")': f'password{MASK}"my{MASK}',
    "password['mysecret']": f"password{MASK}'my{MASK}",
    'password("my-token")': f'password{MASK}"my-{MASK}',
    "token a사과12": f"token {MASK}",
    "token 사과1234": f"token {MASK}",
    "token 가나다1": f"token{MASK}",
    "비밀번호  는 hunter2": f"비밀번호  는 {MASK}",
    "secrets:\n  api key: abc12345xyz": f"secrets:\n  api key: {MASK}",
    'password("mysecret!"': f'password{MASK}"my{MASK}"',
    "password는: mysecret!": f"password{MASK} {MASK}",
    "xotp는 X": f"x{MASK}",
    "토큰은 비밀번호가 hunter2": f"토큰은 {MASK} {MASK}",
    "token password otp 1234": f"token {MASK} otp {MASK}",
    "Passwords:\n  password1: hunter2": f"Passwords:\n  {MASK} {MASK}",
    "Passwords: dbPassword: hunter2": f"Passwords: db{MASK}",
    "tokens: access_token = hunter2": f"tokens: access_{MASK}",
    "비밀번호1: 관리자비밀번호는 hunter2": f"{MASK} 관리자{MASK}",
    "token password my_password: hunter2": f"token {MASK} my_{MASK}",
    "secrets: (api_key: hunter2)": f"secrets: (api_key: {MASK}",
    "password1: passwords": f"{MASK} {MASK}",
    "password1: 암호화": f"{MASK} {MASK}",
    "password1: 비밀번호4자리": f"{MASK} {MASK}",
    "password1: token200k": f"{MASK} {MASK}",
    "password1: secret_v2.py": f"{MASK} {MASK}",
    "[[비밀번호: hunter2]]": f"[[비밀번호: {MASK}",
    "[[비밀번호는 hunter2]]": f"[[비밀번호는 {MASK}",
    "[[token=abc123def]]": f"[[token={MASK}",
    "[[password-hunter2]]": f"[[{MASK}",
    "[메모: 비밀번호=hunter2](https://example.com)": f"[메모: 비밀번호={MASK}",
    "토큰 [문서](https://example.com?token=hunter2)": f"토큰 {MASK}",
    'password="[a](b)"': f'password="{MASK}"',
    '비밀번호: "1225일"': f'비밀번호: "{MASK}"',
    "OTP=482913번": f"OTP={MASK}",
    "비밀번호는 19951225일": f"비밀번호는 {MASK}",
    "암호는 1234-5678번": f"암호는 {MASK}",
    'password: "---"': f'password: "{MASK}"',
    "(1) 비밀번호는 변경)": f"(1) 비밀번호는 {MASK}",
    "123456passwords": f"123456{MASK}",
    "abc123hotpot": f"abc123h{MASK}",
    '비밀번호를 "hunter2"로 바꿨다': f'비밀번호를 "{MASK}"로 바꿨다',
    "비밀번호를 'hunter2'로 바꿨다": f"비밀번호를 '{MASK}'로 바꿨다",
    '토큰 값은 "hunter2"': f'토큰 값은 "{MASK}"',
    'password1: "hunter2"': f'{MASK} "{MASK}"',
    '{"password1": "hunter2"}': f'{{"{MASK}": "{MASK}"}}',
    "access token 482913k": f"access token {MASK}",
    "인증 토큰 482913k": f"인증 토큰 {MASK}",
    "mytoken12.34": f"my{MASK}",
    "token-2026-12-21-482913.md": MASK,
    "auth.secret_key는: password']": f"auth.{MASK} password'{MASK}",
    "hunter2pwd를 입력했다": f"hunter2{MASK} 입력했다",
    "db-secret-1.2.3": f"db-{MASK}",
    "password1: 비밀번호를 hunter2로": f"{MASK} 비밀번호를 {MASK}",
    "password1: 비밀번호도 hunter2": f"{MASK} 비밀번호도 {MASK}",
    "password1: 암호를 hunter2 입니다": f"{MASK} 암호를 {MASK} 입니다",
    "password1: 비밀번호값 hunter2": f"{MASK} 비밀번호값 {MASK}",
    "password1: 비밀번호 값은 hunter2": f"{MASK} 비밀번호 값은 {MASK}",
    "secret: (password: hunter2)": f"secret: {MASK} {MASK}",
    "password:= hunter2": f"password:{MASK} {MASK}",
    "passwords: password1: hunter2": f"passwords: {MASK} {MASK}",
    "[[token-9999-99-99]]": f"[[{MASK}",
    "token-9999-99-99.md": MASK,
    "passwords: api key=값": f"passwords: api key={MASK}",
    "password1: 인증 번호:값": f"{MASK} 인증 번호:{MASK}",
    "비밀번호는: 비밀 키=값": f"비밀번호{MASK} 비밀 키={MASK}",
    "secrets: Api Key=값": f"secrets: Api Key={MASK}",
    "passwords: (api key=값)": f"passwords: (api key={MASK}",
}
ORACLE_LABELS = (
    "password",
    "Password",
    "PASSWORD",
    "passwd",
    "passphrase",
    "pwd",
    "secret",
    "token",
    "Token",
    "api key",
    "api_key",
    "apikey",
    "API_KEY",
    "access key",
    "client secret",
    "private key",
    "authorization",
    "otp",
    "OTP",
    "비밀번호",
    "비번",
    "암호",
    "토큰",
    "비밀값",
    "비밀 키",
    "비밀키",
    "접속 키",
    "인증 번호",
    "인증코드",
    "secret key",
    "secret_key",
    "secret-key",
    "secrets",
    "accessToken",
    "토큰 값",
)
ORACLE_BEFORE = ("", "", "", "x", "my", "(", '"', "MFA ", "보안 ", "auth.", "_", "그럼 ", "\n  ", "Please use ")
ORACLE_CONNECTORS = (
    "",
    " ",
    "  ",
    ":",
    ": ",
    " : ",
    "=",
    " = ",
    "은 ",
    "는 ",
    "이 ",
    "가 ",
    "으로 ",
    "로 ",
    "를 ",
    "을 ",
    "도 ",
    "는",
    "은",
    "이",
    "가",
    " 는 ",
    "  는 ",
    "는: ",
    "는  ",
    "'",
    " '",
    '"',
    ' "',
    '("',
    "['",
    "-",
    "_",
    "#",
    " - ",
    " → ",
    "\t",
    ":\n  ",
    " 값은 ",
    "값 ",
    "값",
    "에 ",
    "와 ",
    "의 ",
    "는 *",
    "는 (",
    ': "',
    "입니다 ",
    "/",
    ".",
    "(",
    "[",
    "<",
)
ORACLE_VALUES = (
    "hunter2",
    "Passw0rd",
    "1234",
    "12345",
    "123456",
    "12345678",
    "482913",
    "a사과12",
    "사과1234",
    "가나다1",
    "나비7",
    "hunter사과",
    "1234사과",
    "abc123한글",
    "hunter2!",
    "mysecret!",
    "H2o!",
    "p4ss",
    "x7k9",
    "aB3$",
    "!@#$",
    "abc",
    "x",
    "7",
    "99",
    "my-token",
    "abc12345xyz",
    "token-482913",
    "나비",
    "오렌지",
    "화이트-하우스",
    "무궁화삼천리",
    "변경불가",
    "correcthorse",
    "this",
    "manager",
    "관리자",
    "with",
    "blue-sky",
    "사과나무",
    "Tiger",
    "한글abc",
    "가나다",
    "꽃",
    "사용량을",
    "2단계",
    "8자리",
    "이름표",
    "150000으로",
    "(200k)",
    "200k를",
    "**사용량**이",
    "-",
    "→",
    "password",
    "비밀번호가",
    "otp",
    "Key:",
    "1:",
    "Hash:",
    "s:",
    "값은",
    ".env에",
    "policy.md",
    "v2.md",
    "2026-12-21.md",
    "[[x]]",
    "](https://example.com)",
)
ORACLE_AFTER = (
    "",
    "",
    "",
    "이다",
    "야",
    "입니다",
    " 입니다",
    "입니다.",
    ".",
    ")",
    '")',
    "']",
    " 끝",
    ", ok",
    "를",
    "로",
    "\n",
    " hunter2",
    " 482913",
    " password hunter2",
    " dbPassword: hunter2",
    " access_token = hunter2",
    " 관리자비밀번호는 hunter2",
    " (api_key: hunter2)",
    " my_password: hunter2",
    " passwords",
    " 암호화",
    " token200k",
    " 'hunter2'",
    ' "hunter2"',
    " 비밀번호를 hunter2로",
    " api key=hunter2",
    " (Api Key=hunter2)",
    " CLIENT SECRET:hunter2",
    " private key=hunter2",
    " 인증 번호:hunter2",
    " (비밀 키=hunter2)",
    " 접속 키:hunter2",
    " 인증 코드=hunter2",
    "요",
    "이에요",
    " 다",
    "군요",
)
LABEL_RULES = frozenset({"label word", "connector"})
TraceDecider = Callable[[re.Match[str]], tuple[tuple[int, int, Optional[str]], ...]]
INSTALLED_VALUE = r"[^\s\"',]+"
INSTALLED_VALUE_GROUP = "value"
HIDDEN_VALUE = "hidden value"
MARK_RULE = "mark"
SPAN_SHOWN = "shown"
SPAN_HIDDEN = "hidden"
SPAN_INSERTED = "inserted"
# The same span in places a rule reads differently, so a rendering kept for one place and reused in another shows.
KEPT_SPAN_TEXTS = (
    "(토큰 사용량) 토큰 사용량) 끝",
    "토큰을 아낀다 x토큰을 아낀다",
    "hotpot 123hotpot hotpot",
    "[[token-budget]] token-budget]]",
    "tiktoken-0.7.0 mytoken-0.7.0 tiktoken-0.7.0",
    "password1: x password1: x",
    "비밀번호를 hunter2로 hunter2pwd를 입력 비밀번호를 hunter2로",
    "토큰 150000으로 제한 (토큰 150000으로 제한",
)
ORACLE_SEED = 20261222
ORACLE_SAMPLE_SIZE = 12000
ORACLE_LEAKS_SHOWN = 20
ORACLE_EXAMPLES_SHOWN = 40
ORACLE_REPORT_SWITCH = "MASK_ORACLE_REPORT"
MANY_SPANS = 2100
TIMING_RUNS = 2
SLOWER_THAN_INSTALLED = 10
# Lines where the installed rule's pattern went back through a run of spaces one at a time (0.3 s at 8,000).
QUADRATIC_BEFORE_TEXTS = (
    "token:" + " " * 400000,
    'token: "' + " " * 400000,
    "password" + " " * 400000 + "x",
    "token" + "\n" * 400000 + "x",
    "비밀번호를" + " " * 400000 + "x",
    "password1:" + " " * 400000 + "x",
    "토큰 값" + " " * 400000 + "x",
)
LONG_LINES = {
    "repeated 비번": "비번" * 600000,
    "repeated 비번 and a space": "비번 " * 300000,
    "repeated token and a space": "token " * 150000,
    "repeated 토큰은 and a space": "토큰은 " * 200000,
    "repeated password and a colon": "password: " * 80000,
    "repeated password file": "password.txt " * 60000,
    "repeated token count": "토큰 150000으로 " * 60000,
    "one label and a long value": "비밀번호는 " + "x" * 800000,
    "letters": "a" * 800000,
    "lines of labels": "\n".join(["비밀번호: x"] * 80000),
    "token.": "token." * 100000,
}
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
        """A teammate's message or another program's text with the user's own words beside it, or the user quoting
        part of one, is the user's (2026-12-22: teammate messages joined the program inputs)."""
        prompts = (
            f"{USAGE_RESET_NOTICE} 왜 이게 떴지?",
            f"{ORCA_NOTICE} 이 알림은 뭐야?",
            '<pasted_content id="9c1d">\n[STARTED BY SESSION s-1]\n할 일\n</pasted_content id="9c1d">\n이거 봐 줘',
            '<pasted_content id="2b7e">\n로그 첫 줄\n[STARTED BY SESSION s-1]\n</pasted_content id="2b7e">',
            "<pasted_content>[STARTED BY SESSION s-1]</pasted_content> 이건 지워 <pasted_content>로그</pasted_content>",
            *USER_WORDS_BESIDE_PROGRAM_PROMPTS,
        )

        for prompt in prompts:
            self._show_box("이 파일을 지울까요?")
            self._submit(prompt)
        self.assertEqual([entry["kind"] for entry in self._read_observations()], ["question", "input"] * len(prompts))

    def test_words_after_the_apps_artifact_note_are_an_answer_kept_without_the_note(self) -> None:
        """The desktop app puts its note of the artifact the user is viewing before their words in the same text, so
        such answers read as no words until 2026-12-27; the note alone is not an answer."""
        self._show_box("표를 이렇게 바꿀까요?")
        self.assertEqual(self._submit(APP_CONTEXT_BLOCK), {})
        self._submit(APP_CONTEXT_WORDS)
        entries = self._read_observations()

        self.assertEqual([entry["kind"] for entry in entries], ["question", "input"])
        self.assertEqual(entries[1]["text"], "아래 줄도 같은 모양으로 맞춰 줘")

    def test_a_notice_joined_to_a_sessions_rename_is_no_answer_but_a_slash_question_is(self) -> None:
        """A hook receives the inputs queued during a turn as one prompt joined by line breaks, so Orca's notice and a
        session's own `/rename` got past answers attached as if the user had written (2026-12-22, a started tab); a
        question the user starts with a folder's slash is still theirs."""
        self._show_box("이 파일을 지울까요?")
        self.assertEqual(self._submit(f"{ORCA_NOTICE}\n{SESSION_RENAME}"), {})
        self._submit("/tmp 폴더에 뭐 있어?")
        entries = self._read_observations()

        self.assertEqual([entry["kind"] for entry in entries], ["question", "input"])
        self.assertEqual(entries[1]["text"], "/tmp 폴더에 뭐 있어?")

    def test_program_notice_gets_no_past_answers(self) -> None:
        self._add_decision(PROGRAM_NOTICE_TARGET, "해", "approve")

        self.assertIn("additionalContext", json.dumps(self._submit(PROGRAM_NOTICE_TARGET)))
        for prompt in PROGRAM_INPUTS:
            self.assertEqual(self._submit(prompt), {}, prompt)

    def test_recorded_program_notice_is_not_offered_as_an_answer(self) -> None:
        """Inputs recorded before the check knew a program's text stay out, also when the record cut them to their
        first 400 characters inside the frame (review, 2026-12-22) and when a notice and a session's rename were
        recorded joined (re-review 2026-12-27); the user's words seen after a frame stay in."""
        input_limit = _load_question_log().INPUT_LIMIT
        long_chat = ORCA_CHAT_MESSAGE.replace(
            "Subject: 목표 확정\n", "Subject: 목표 확정\n" + "긴 본문 줄입니다.\n" * 40
        )
        long_brief = (
            '<pasted_content id="63be">\n[STARTED BY SESSION s-1]\n' + "할 일 줄\n" * 80 + '</pasted_content id="63be">'
        )
        joined = f"{ORCA_NOTICE}\n/rename 작업 폴더 정리"
        recorded = [prompt[:input_limit] for prompt in (*PROGRAM_INPUTS, long_chat, long_brief, joined)]
        user_words = (f"{ORCA_CHAT_MESSAGE}\n" + "작업 폴더는 다시 보자. " * 30)[:input_limit]

        self._show_box("작업 폴더를 정리할까요?")
        self._submit("작업 폴더는 그대로 둬")
        path = next(self.log.glob("observations-*.jsonl"))
        human = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])

        with path.open("a", encoding="utf-8") as stream:
            for text in (*recorded, user_words):
                stream.write(json.dumps({**human, "text": text}, ensure_ascii=False) + "\n")
        found = self._run_answers("find", "작업", "폴더", "정리", "--limit", "50").stdout

        self.assertIn("그대로 둬", found)
        self.assertIn("다시 보자", found)
        self.assertEqual(found.count("[observation]"), 2, found)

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

    def test_reading_gets_a_note_that_settled_matters_are_not_asked(self) -> None:
        command = [sys.executable, str(ANSWERS_SCRIPT), "add", "--target", DEPLOY_TARGET, "--answer", "해"]
        arguments = ["--relation", "approve", "--scope", "once", "--source", "session-0"]
        with_reading = self._run_process([*command, *arguments, "--reading", "목표 문장만 정함"], "")
        without_reading = self._run_process([*command, *arguments], "")

        self.assertIn("gets its own add and is not asked again", with_reading.stdout)
        self.assertNotIn("gets its own add", without_reading.stdout)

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
            f"비밀번호를 {value}로 바꿨다": f"비밀번호를 {MASK} 바꿨다",
            f"비밀번호는 {value} 입니다": f"비밀번호는 {MASK} 입니다",
            f"'비밀번호'는 {value}": f"'비밀번호'는 {MASK}",
            f"비밀번호를 `{value}`로 바꿨다": f"비밀번호를 {MASK} 바꿨다",
            "비밀번호는 a사과나무12": f"비밀번호는 {MASK}",
            "비밀번호는 !사과나무12": f"비밀번호는 {MASK}",
            "비밀번호는 1234사과나무": f"비밀번호는 {MASK}",
            "비밀번호는 ㄱㄴㄷ1234": f"비밀번호는 {MASK}",
            "비밀번호는사과나무12": f"비밀번호{MASK}",
            "비밀번호를 사과나무12로 바꿨다": f"비밀번호를 {MASK} 바꿨다",
            "비밀키는 사과나무12": f"비밀키는 {MASK}",
            "접속키는 사과나무12": f"접속키는 {MASK}",
            "인증 토큰은 482913": f"인증 토큰은 {MASK}",
            "accessToken은 482913": f"access{MASK}",
            "refreshToken이 98765432": f"refresh{MASK}",
            "토큰 값은 482913": f"토큰 값은 {MASK}",
            "토큰은 482913": f"토큰은 {MASK}",
            "토큰은 12345678901234567890": f"토큰은 {MASK}",
            f"토큰은 비밀번호가 {value}": f"토큰은 {MASK} {MASK}",
            f"토큰은 password가 {value}": f"토큰은 {MASK} {MASK}",
            f"토큰 값은 {value}": f"토큰 값은 {MASK}",
            f"토큰이 {value}": f"토큰이 {MASK}",
            f"비번으로 '{value}'를 넣었다": f"비번으로 '{MASK}'를 넣었다",
            f"accessToken은 {value}": f"access{MASK}",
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
            f"dbPassword {value}": f"db{MASK}",
            f"accessToken {value}": f"access{MASK}",
            f"비밀번호 값 {value}": f"비밀번호 값 {MASK}",
            f"token password {value}": f"token {MASK} {MASK}",
            "token otp 482913": f"token {MASK} {MASK}",
            "MFA token 482913": f"MFA token {MASK}",
            "인증 토큰 482913": f"인증 토큰 {MASK}",
            "token 1234_5678_9012_3456": f"token {MASK}",
            f"토큰 {value}": f"토큰 {MASK}",
            "비밀번호 hunter": f"비밀번호 {MASK}",
            "비밀번호 !사과나무12": f"비밀번호 {MASK}",
            "otp 482913": f"otp {MASK}",
            f"secret {value.lower()}{value.lower()}": f"secret {MASK}",
            f"stripeApiKey sk_live_{value}": f"stripe{MASK}",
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
            f"DB_PASSWORD_PROD={value}": f"DB_{MASK}",
            f"client-secret = {value}": f"client-secret = {MASK}",
            f"password : {value}": f"password : {MASK}",
            f"비밀번호: {value}": f"비밀번호: {MASK}",
            f"토큰값={value}": f"{MASK}",
            f"비밀번호값={value}": f"{MASK}",
            f"토큰값:{value}": f"{MASK}",
            f"토큰 값: {value}": f"토큰 값: {MASK}",
            f"token:    {value}": f"token:    {MASK}",
        }

        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.question_log.mask_secrets(text), expected)

    def test_masks_a_value_glued_to_a_label(self) -> None:
        """A value written right after its label, or after a quote, is masked as the installed rule masked it,
        unless a named prose rule shows it, while words that only start with a label stay."""
        value = make_fake(10, 14)
        cases = {
            "passwordhunter2": f"{MASK}",
            "password123": f"{MASK}",
            "PASSWORD1234 끝": f"{MASK} 끝",
            "mypassword2024!": f"my{MASK}",
            "비밀번호hunter2로 바꿨다": f"{MASK} 바꿨다",
            "비밀번호사과나무12": f"{MASK}",
            "otp482913": f"{MASK}",
            "accessToken123abc": f"access{MASK}",
            "mytoken123": f"my{MASK}",
            "password'hunter2": f"password'{MASK}",
            f'token"{value}': f'token"{MASK}',
            f"mytoken {value}": f"my{MASK}",
            "token hunter2입니다": f"token {MASK}",
            "otp 482913입니다": f"otp {MASK}",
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
            "OTP는 1234입니다": f"OTP는 {MASK}",
            "pwd 9999입니다": f"pwd {MASK}",
            "otp1234입니다": f"{MASK}",
            "secret은 !@#12입니다": f"secret은 {MASK}",
            "비밀번호는 hunter2입니다": f"비밀번호는 {MASK}",
            "토큰은 482913입니다": f"토큰은 {MASK}",
            "토큰은 482913요": f"토큰은 {MASK}",
            "MFA token 482913입니다": f"MFA token {MASK}",
            "access_token은 482913로": f"access_{MASK}",
            "refresh-token은 98765432입니다": f"refresh-{MASK}",
            "보안토큰은 482913입니다": f"보안{MASK}",
            "totp 482913": f"t{MASK}",
            "HOTP 482913": f"H{MASK}",
            "dbpwd 123456": f"db{MASK}",
            "TOTP'482913": f"T{MASK}",
            "'비밀번호는' hunter2": f"'비밀번호는' {MASK}",
            '"토큰은" abc123def': f'"토큰은" {MASK}',
            '"password""hunter2"': f'"password""{MASK}"',
            "'비밀번호''사과나무12'": f"'비밀번호''{MASK}'",
            "비밀번호는 '무궁화삼천리'": f"비밀번호는 '{MASK}'",
            '비밀번호로 "사과나무"를 썼다': f'비밀번호로 "{MASK}"를 썼다',
            "토큰과password1234": f"{MASK}",
            "token_비밀번호1234": f"{MASK}",
            "토큰은 " + "가" * 130 + "비밀번호는hunter2": f"토큰은 {MASK}",
            "토큰도hunter2": f"{MASK}",
            "Passwords:\npassword: hunter2": f"Passwords:\npassword: {MASK}",
            "비밀번호확인=hunter2": f"{MASK}",
            "password-1234": f"{MASK}",
            "비밀번호 " + "가" * 129: f"비밀번호{MASK}",
            "비밀번호는 무궁화삼천리": f"비밀번호는 {MASK}",
            "비밀번호를 무궁화로 바꿨다": f"비밀번호를 {MASK} 바꿨다",
            "passwordabcdefgh": f"{MASK}",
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
            "암호화이트": f"{MASK}",
            "비밀번호나비": f"{MASK}",
            "password a": f"password {MASK}",
            "토큰 값hunter2": f"토큰 {MASK}",
            "password-correct-horse-2": f"{MASK}",
            "비밀번호-사과-1234": f"{MASK}",
            "password#!@#$": f"password{MASK}",
            "password *manager": f"password {MASK}",
            "비밀번호는 변경)": f"비밀번호는 {MASK}",
            "암호화hunter2": f"{MASK}",
            "암호화한강": f"{MASK}",
            "passwordthis": f"{MASK}",
            '비밀번호는 " hunter2"': f'비밀번호는 " {MASK}"',
            "비밀번호 는 hunter2": f"비밀번호 는 {MASK}",
            "password: hunter2Pwd=": f"password: {MASK}",
            "Passwords:\n  password1: hunter2": f"Passwords:\n  {MASK} {MASK}",
            'secrets:\n  "api_key": "abc12345"': f'secrets:\n  "api_key": "{MASK}"',
            "OTP는 1234였어요": f"OTP는 {MASK}",
            "token-482913.": f"{MASK}",
            "OTP_123456로": f"{MASK}",
            "secret_v2_9fj2k3l4m5": f"{MASK}",
            "토큰은 482913이 맞다": f"토큰은 {MASK} 맞다",
            "MFA token 482913을 입력": f"MFA token {MASK} 입력",
            "보안 토큰은 482913을 썼다": f"보안 토큰은 {MASK} 썼다",
            "userpwd 123456": f"user{MASK}",
            "SMSOTP 482913": f"SMS{MASK}",
            "password: abc`123": f"password: {MASK}",
            "password_abc.md": f"{MASK}",
            "token-hunter2로": f"{MASK}",
            "토큰은 " + "가" * 130 + ";xotp는 hunter2": f"토큰은 {MASK} hunter2",
            "auth.token 150000까지": f"auth.{MASK}",
            "세션 토큰 150000을": f"세션 토큰 {MASK}",
            "API token 482913을": f"API token {MASK}",
            'password " hunter2"': f'password " {MASK}"',
            'token " abc123"': f'token " {MASK}"',
            "password-1234.md": f"{MASK}",
            "토큰 값는this": f"토큰 {MASK}",
            "passwordhunter2Pwd=": f"{MASK}",
            "토큰은 " + "가" * 115 + ";비밀번호는hunter2;rootpath": f"토큰은 {MASK}",
            "OTP는 1234입니다.": f"OTP는 {MASK}",
            "토큰은 482913입니다;": f"토큰은 {MASK}",
            "token-482913": f"{MASK}",
            "OTP_123456": f"{MASK}",
            "secret_9fj2k3l4m5": f"{MASK}",
            "password: hunter2pwd=": f"password: {MASK}",
            "conf: my_api_key: abc123": f"conf: my_{MASK}",
            "보안토큰은 482913을": f"보안{MASK}",
            "비밀번호_1234": f"{MASK}",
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
            "비밀번호를 hunter2로 바꿨다": f"비밀번호를 {MASK} 바꿨다",
            "pwd: x": f"pwd: {MASK}",
            "OTP 482913": f"OTP {MASK}",
            "인증 번호 482913": f"인증 번호 {MASK}",
            "비번은 qwerty": f"비번은 {MASK}",
            f"accessToken={fake}": f"access{MASK}",
            "dbPassword: hunter2": f"db{MASK}",
            f"appSecret={fake}": f"app{MASK}",
            "SECRET_KEY=django-insecure-xyz": f"{MASK}",
            "token2=abc": f"{MASK}",
            "stripeApiKey: sk_live_abc": f"stripe{MASK}",
            f"refreshToken: {fake}": f"refresh{MASK}",
            "APITOKEN=xyz789": f"API{MASK}",
            f'"authToken": "{fake}"': f'"auth{MASK}"',
            f"SECRET_KEY_BASE={fake}": f"{MASK}",
            f"tokenValue={fake}": f"{MASK}",
            "mytoken=abc": f"my{MASK}",
            f"secretKey: {fake}": f"{MASK} {MASK}",
            "password1: hunter2": f"{MASK} {MASK}",
            "passwordHash: $2b$10$abcdefgh": f"{MASK} {MASK}",
            "password sunshine": f"password {MASK}",
            "비밀번호 사과나무12": f"비밀번호 {MASK}",
            "비밀번호를 사과나무12로 바꿨다": f"비밀번호를 {MASK} 바꿨다",
        }

        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.question_log.mask_secrets(text), expected)
        for text in SECOND_BRAIN_PROSE:
            with self.subTest(text=text):
                self.assertEqual(self.question_log.mask_secrets(text), text)

    def test_masks_a_long_label_line_quickly(self) -> None:
        for text in QUADRATIC_BEFORE_TEXTS:
            with self.subTest(text=text[:8]):
                masking = partial(self.question_log.mask_secrets, text)

                time_budget.run_within_processor_budget(self, masking, SLOW_TEXT_SECONDS)

    def test_stays_near_the_installed_rules_time_on_long_lines(self) -> None:
        """The masking also runs the shared rules it took in (plan-mask-merge, 2026-12-23), so their own time on the
        text counts with the installed rule's."""
        for name, text in LONG_LINES.items():
            with self.subTest(text=name):
                shared = partial(sys.modules["secret_prose"].list_record_spans, text)
                excess = partial(_time_over_installed_rules, self.question_log.mask_secrets, text)

                time_budget.run_within_processor_budget(self, shared, SLOW_TEXT_SECONDS)
                time_budget.run_within_budget(self, excess, SLOW_TEXT_SECONDS / 4)

    def test_stops_restoring_after_many_spans_in_one_text(self) -> None:
        text = " ".join(f"토큰 {count}으로 제한한다" for count in range(150000, 150000 + MANY_SPANS))
        masked = self.question_log.mask_secrets(text)

        self.assertTrue(masked.startswith("토큰 150000으로 제한한다 토큰 150001으로 제한한다"))
        self.assertTrue(masked.endswith(f"토큰 {MASK} 제한한다"))
        self.assertEqual(_compare_with_installed(self.question_log, text).leaked, set())

    def test_keeps_the_anchors_of_later_steps_after_many_spans(self) -> None:
        text = "토큰 150000으로 " * MANY_SPANS + "비밀번호를 hunter2로, 토큰 값은 hunter2"
        comparison = _compare_with_installed(self.question_log, text)

        self.assertTrue(comparison.output.endswith(f"비밀번호를 {MASK}, 토큰 값은 {MASK}"))
        self.assertEqual(comparison.leaked, set())


class MaskOracleTest(unittest.TestCase):
    """The masking installed on 2026-12-21 is the base (frozen in question_log_installed_rule.py). These tests fail
    when a character it masks is shown outside any named rule, for example through the rendering or the pieces a
    rule returns; whether each named rule is narrow enough is what the expected outputs in MaskSecretsTest and the
    printed record check. Set MASK_ORACLE_REPORT=1 to print what each rule restored over the grid."""

    def setUp(self) -> None:
        self.question_log = _load_question_log()

    def test_restores_only_through_named_rules_over_the_grid(self) -> None:
        restored: dict[str, list[tuple[str, str]]] = {}
        leaks = []

        for text in _list_oracle_texts():
            comparison = _compare_with_installed(self.question_log, text)
            if comparison.leaked:
                leaks.append((text, comparison.output))
            for rule in sorted(set(comparison.restored.values())):
                restored.setdefault(rule, []).append((text, comparison.output))
        if os.environ.get(ORACLE_REPORT_SWITCH):
            _print_restored(restored)
        self.assertEqual(leaks[:ORACLE_LEAKS_SHOWN], [])

    def test_masks_the_shapes_the_independent_check_found(self) -> None:
        for text, expected in CHECKED_LEAKS.items():
            with self.subTest(text=text):
                comparison = _compare_with_installed(self.question_log, text)

                self.assertEqual(comparison.output, expected)
                self.assertEqual(comparison.leaked, set())

    def test_prose_is_shown_through_named_rules(self) -> None:
        for text in PROSE_AFTER_LABELS + GLUED_PROSE + SECOND_BRAIN_PROSE + CHECKER_PROSE:
            with self.subTest(text=text):
                comparison = _compare_with_installed(self.question_log, text)

                self.assertEqual(comparison.output, text)
                self.assertEqual(comparison.leaked, set())

    def test_names_it_cannot_tell_from_a_secret_are_not_restored(self) -> None:
        for text in UNRESTORED_SHAPES:
            with self.subTest(text=text):
                comparison = _compare_with_installed(self.question_log, text)

                self.assertIn(MASK, comparison.output)
                self.assertLessEqual(set(comparison.restored.values()), LABEL_RULES)


class MaskComparison(NamedTuple):
    output: str
    leaked: set[int]
    restored: dict[int, str]


class MaskTrace(NamedTuple):
    output: str
    hidden: set[int]
    values: set[int]
    shown: dict[int, str]
    visible: set[int]


def _compare_with_installed(question_log: ModuleType, text: str) -> MaskComparison:
    """Traces the frozen installed rule and the live steps over text. leaked holds the indexes the installed rule
    hid that the live output shows outside any named prose rule, and those it hid as a label's value that the live
    output shows only as a label word or connector; restored maps the others it shows to their rule. The live steps
    are traced without the renderings the masking keeps, so the comparison of outputs also checks that keeping them
    changes nothing."""
    installed = _trace_masking(text, _list_installed_steps(), None)
    prose = sys.modules["secret_prose"]
    branch = _trace_masking(text, _list_live_steps(prose), prose)
    shown_again = installed.hidden & branch.visible
    beside_marks = _list_marks_punctuation(text, installed.hidden, branch.shown)
    leaked = {
        index
        for index in shown_again - beside_marks
        if index not in branch.shown or (index in installed.values and branch.shown[index] in LABEL_RULES)
    }

    if installed.output != question_log_installed_rule.mask_secrets(text):
        raise AssertionError(f"the trace of the installed rule differs from it on {text!r}")
    elif branch.output != question_log.mask_secrets(text):
        raise AssertionError(f"the trace of the live steps differs from mask_secrets on {text!r}")
    return MaskComparison(
        branch.output,
        leaked,
        {index: branch.shown.get(index, MARK_RULE) for index in shown_again if index not in leaked},
    )


def _list_marks_punctuation(text: str, hidden: set[int], shown: dict[int, str]) -> set[int]:
    """The spaces and punctuation in a run the installed rule hid that holds a mark an earlier masking left
    (the :// and @ around a mark in an address, the space after Bearer), which the live masking shows since the
    mark ends the value; a letter or digit there stays a leak."""
    beside: set[int] = set()
    run: list[int] = []

    for index in [*range(len(text)), len(text)]:
        if index < len(text) and index in hidden:
            run.append(index)
        else:
            if any(shown.get(place) == MARK_RULE for place in run):
                beside.update(place for place in run if not text[place].isalnum())
            run = []
    return beside


def _list_installed_steps() -> list[tuple[re.Pattern[str], TraceDecider]]:
    """The installed steps, with the label pattern given a group around its value (which changes none of its
    matches), so the trace knows which hidden indexes were a value."""
    steps: list[tuple[re.Pattern[str], TraceDecider]] = []

    for pattern in question_log_installed_rule._SECRET_PATTERNS:
        if question_log_installed_rule._SECRET_WORDS in pattern.pattern and pattern.pattern.endswith(INSTALLED_VALUE):
            head = pattern.pattern[: -len(INSTALLED_VALUE)]
            steps.append((re.compile(f"{head}(?P<{INSTALLED_VALUE_GROUP}>{INSTALLED_VALUE})"), _hide_label_and_value))
        else:
            steps.append((pattern, _hide_whole))
    return steps


def _list_live_steps(prose: ModuleType) -> list[tuple[re.Pattern[str], TraceDecider]]:
    """The live steps after the first spans and the marks' stand-ins, each label step split by a renderer of its own,
    as mask_prose makes one for each step."""
    return [
        (pattern, decide if decide is prose._mask_whole else prose._LabelRenderer(decide).decide)
        for pattern, decide in prose._list_mask_steps()
    ]


def _trace_masking(
    text: str,
    steps: list[tuple[re.Pattern[str], TraceDecider]],
    prose: ModuleType | None,
) -> MaskTrace:
    """Runs the steps as mask_secrets does, rendering each match from its decided pieces, and follows every
    character of text: the indexes any step hid, those hidden as a label's value, the prose rule (or else the
    label rule) that showed each index inside a match, and the indexes left in the output. For the live masking
    (prose), the marks an earlier masking left are shown under the mark rule while the steps read their stand-ins,
    which keep every index in place, and the first spans are hidden last by their original indexes."""
    current, origins = text, list(range(len(text)))
    hidden: set[int] = set()
    values: set[int] = set()
    shown: dict[int, str] = {}
    protected: Any = None

    if prose is not None:
        for found in prose._MARK_PATTERN.finditer(text):
            shown.update({origin: MARK_RULE for origin in range(found.start(), found.end())})
        protected = prose._protect_marks(text)
        current = protected.text
    for pattern, decide in steps:
        parts: list[str] = []
        kept: list[int] = []
        last = 0
        for found in pattern.finditer(current):
            parts.append(current[last : found.start()])
            kept.extend(origins[last : found.start()])
            is_after_mask = False
            for start, end, rule in decide(found):
                piece_origins = [origin for origin in origins[start:end] if origin >= 0]
                if rule is None or rule == HIDDEN_VALUE:
                    hidden.update(piece_origins)
                    values.update(piece_origins if rule == HIDDEN_VALUE else [])
                    if not is_after_mask:
                        parts.append(MASK)
                        kept.extend([-1] * len(MASK))
                    is_after_mask = True
                else:
                    shown.update(
                        {
                            origin: rule
                            for origin in piece_origins
                            if shown.get(origin) is None or shown[origin] in LABEL_RULES
                        }
                    )
                    parts.append(current[start:end])
                    kept.extend(origins[start:end])
                    is_after_mask = False
            last = found.end()
        parts.append(current[last:])
        kept.extend(origins[last:])
        current, origins = "".join(parts), kept
    if prose is not None:
        first = {index for start, end in prose._list_first_spans(text) for index in range(start, end)}
        current, origins = _hide_first_spans(current, origins, first)
        hidden.update(first)
    if prose is not None:
        current = prose._restore_marks(current, protected)
    return MaskTrace(current, hidden, values, shown, {origin for origin in origins if origin >= 0})


def _hide_first_spans(current: str, origins: list[int], first: set[int]) -> tuple[str, list[int]]:
    """A first span's characters become one mark, joined with a step's mark right before or after them."""
    parts: list[str] = []
    kept: list[int] = []
    index = 0
    last = SPAN_SHOWN

    while index < len(current):
        if origins[index] < 0:
            parts.append("" if last == SPAN_HIDDEN else MASK)
            kept.extend([] if last == SPAN_HIDDEN else [-1] * len(MASK))
            last = SPAN_INSERTED
            index += len(MASK)
        elif origins[index] in first:
            parts.append("" if last != SPAN_SHOWN else MASK)
            kept.extend([] if last != SPAN_SHOWN else [-1] * len(MASK))
            last = SPAN_HIDDEN
            index += 1
        else:
            parts.append(current[index])
            kept.append(origins[index])
            last = SPAN_SHOWN
            index += 1
    return "".join(parts), kept


def _hide_whole(found: re.Match[str]) -> tuple[tuple[int, int, None], ...]:
    return ((found.start(), found.end(), None),)


def _hide_label_and_value(found: re.Match[str]) -> tuple[tuple[int, int, str | None], ...]:
    value_start = found.start(INSTALLED_VALUE_GROUP)

    return ((found.start(), value_start, None), (value_start, found.end(), HIDDEN_VALUE))


def _list_oracle_texts() -> list[str]:
    """A seeded sample of labels, words before them, connectors, values, and words after them, with the shapes of
    the independent checks of 2026-12-22 among them."""
    sample = random.Random(ORACLE_SEED)
    parts = (ORACLE_BEFORE, ORACLE_LABELS, ORACLE_CONNECTORS, _list_oracle_values(), ORACLE_AFTER)
    texts = ["".join(sample.choice(choices) for choices in parts) for _ in range(ORACLE_SAMPLE_SIZE)]
    every_pair = [label + connector + "hunter2" for label in ORACLE_LABELS for connector in ORACLE_CONNECTORS]

    return texts + every_pair + _list_checked_texts()


def _list_oracle_values() -> tuple[str, ...]:
    return (*ORACLE_VALUES, make_fake(12, 21), "sk-" + make_fake(24, 22), make_fake(44, 23), "ghp_" + make_fake(36, 24))


def _list_checked_texts() -> list[str]:
    path = REPOSITORY_ROOT / "tests" / "fixtures" / "mask-leak-cases.json"

    return [
        *json.loads(path.read_text(encoding="utf-8")),
        *CHECKED_LEAKS,
        *UNRESTORED_SHAPES,
        *KEPT_SPAN_TEXTS,
        "secret key는sk-" + make_fake(24, 25),
        "password=sk_live_" + make_fake(24, 26) + "(hunter2)",
        "토큰 150000으로 " * MANY_SPANS + "비밀번호를 hunter2로 토큰 (사용량) 토큰을 아낀다 토큰 150000으로 제한",
        "토큰 사용량을 줄인다 " * MANY_SPANS,
    ]


def _print_restored(restored: dict[str, list[tuple[str, str]]]) -> None:
    for rule, pairs in sorted(restored.items()):
        print(f"\n{rule}: {len(pairs)} texts")
        for text, output in pairs[:ORACLE_EXAMPLES_SHOWN]:
            print(f"    {text!r} -> {output!r}")


def _time_over_installed_rules(mask: Callable[[str], str], text: str) -> time_budget.Measurement[None]:
    """How much longer the masking takes than the shared rules it runs and SLOWER_THAN_INSTALLED times the installed
    rule, each the fastest of TIMING_RUNS runs taken in turns, so a slower moment falls on all three alike."""
    shared: list[float] = []
    installed: list[float] = []
    branch: list[float] = []

    for _ in range(TIMING_RUNS):
        shared.append(_time_masking(sys.modules["secret_prose"].list_record_spans, text))
        installed.append(_time_masking(question_log_installed_rule.mask_secrets, text))
        branch.append(_time_masking(mask, text))
    detail = f"(masking {min(branch):.3f} s, shared rules {min(shared):.3f} s, installed rule {min(installed):.3f} s)"

    return time_budget.Measurement(None, min(branch) - min(shared) - SLOWER_THAN_INSTALLED * min(installed), detail)


def _time_masking(mask: Callable[[str], Any], text: str) -> float:
    return time_budget.measure_processor_time(partial(mask, text)).seconds


class QueuedMessageTest(unittest.TestCase):
    """Claude Code joins the inputs queued during a turn with line breaks (question_log.find_queued_human_text)."""

    def setUp(self) -> None:
        self.question_log = _load_question_log()

    def test_runs_of_program_input_and_a_sessions_rename_hold_no_words(self) -> None:
        rename = SESSION_RENAME
        program = (
            f"{ORCA_NOTICE}\n{rename}",
            rename,
            f"\n{ORCA_NOTICE}\n\n{ORCA_NOTICE}\n",
            f"{APP_CONTEXT_BLOCK}\n{ORCA_NOTICE}",
            f"{ORCA_NOTICE}\n{APP_CONTEXT_BLOCK}",
            '<artifact-view-context artifact="a">\n<title>x</title>\n</artifact-view-context>\n/rename 새 이름',
            f"{PROGRAM_PROMPTS[0]}\n{rename}\n{ORCA_NOTICE}",
            "Task (from the session that started this one):\n할 일",
            QUOTING_BRIEF,
            f"{ORCA_NOTICE}\r\n{rename}\r\n",
            f"{PROGRAM_PROMPTS[0]}\r\n{ORCA_NOTICE}\r\n",
            GLUED_ORCA_CHATS,
            *PROGRAM_PROMPTS,
        )
        human = (
            "/tmp 폴더에 뭐 있어?",
            "/model",
            f"{ORCA_NOTICE}\n/tmp 폴더에 뭐 있어?",
            f"{ORCA_NOTICE}\n{rename}\n이것도 봐줘",
            f"이거 봐줘\n{rename}",
            APP_CONTEXT_WORDS,
            '<artifact-view-context artifact="a">\n</artifact-view-context>\n이거 봐줘',
            '<artifact-view-context artifact="a">\n<title>x</title>\n</artifact-view-context>\n이거 봐줘',
            f"{ORCA_NOTICE}\n{APP_CONTEXT_WORDS}",
            f"{ORCA_NOTICE} 그리고 이것\n{ORCA_NOTICE}",
            f"{QUOTING_BRIEF}\n응 진행해",
            USER_PROSE_WITH_APP_TAGS,
            *USER_WORDS_BESIDE_PROGRAM_PROMPTS,
        )

        for text in program:
            with self.subTest(text=text):
                self.assertEqual(self.question_log.find_queued_human_text(text), "")
                self.assertFalse(self.question_log.has_queued_words_beyond_commands(text))
        for text in human:
            with self.subTest(text=text):
                self.assertNotEqual(self.question_log.find_queued_human_text(text), "")

    def test_any_slash_command_may_be_a_sessions_own_for_the_unseen_dialog_check(self) -> None:
        """A session types `/model` or `/effort` into its own pane to change its level (agent-usage "Model and Effort
        for Subagents and Sessions"), so the reading that keeps a dialog open for a user who is there counts no slash command (re-review 2026-12-27)."""
        for text in ("/effort", "/model\r\n", f"{ORCA_NOTICE}\n/effort", "/tmp 폴더에 뭐 있어?"):
            with self.subTest(text=text):
                self.assertFalse(self.question_log.has_queued_words_beyond_commands(text))
        self.assertTrue(self.question_log.has_queued_words_beyond_commands(f"/effort\n{APP_CONTEXT_WORDS}"))

    def test_a_brief_quoting_its_closing_tag_hides_later_words_only_from_the_unseen_dialog_check(self) -> None:
        """Such a brief could end at any of its closing tags; following every way took time growing with the square of
        the quotes (review of the change, 2026-12-27), so the readings that count more keep the last one and the dialog
        check, safe counting fewer, reads the rest as the program's."""
        message = f"{QUOTING_BRIEF}\n응 진행해"

        self.assertEqual(self.question_log.find_queued_human_text(message), "응 진행해")
        self.assertFalse(self.question_log.has_queued_words_beyond_commands(message))
        self.assertTrue(
            self.question_log.has_queued_words_beyond_commands(
                "<pasted_content>[STARTED BY SESSION a]\n할 일\n</pasted_content>\n응 진행해"
            )
        )

    def test_the_users_words_are_kept_without_the_program_input_before_them(self) -> None:
        """A recorded input keeps its first 400 characters, so a teammate's message before the user's answer left only
        part of that message (re-review 2026-12-27)."""
        teammate = PROGRAM_PROMPTS[0]

        self.assertEqual(self.question_log.find_queued_human_text(f"{teammate}\n응 그렇게 해줘"), "응 그렇게 해줘")
        self.assertEqual(
            self.question_log.find_queued_human_text(f"{teammate}\n{ORCA_NOTICE} 응 그렇게 해줘"),
            f"{ORCA_NOTICE} 응 그렇게 해줘",
        )
        self.assertEqual(self.question_log.find_queued_human_text(f"{QUOTING_BRIEF}\n응 진행해"), "응 진행해")
        self.assertEqual(self.question_log.find_queued_human_text(APP_CONTEXT_WORDS), "아래 줄도 같은 모양으로 맞춰 줘")
        self.assertEqual(
            self.question_log.find_queued_human_text(USER_PROSE_WITH_APP_TAGS),
            USER_PROSE_WITH_APP_TAGS,
        )

    def test_a_long_message_is_judged_in_time_proportional_to_its_length(self) -> None:
        """Every split of a 4,000-line paste was judged again for each line, 1.1 seconds on 2026-12-22 and growing with
        the square of the lines; a plan's first reader took 87 seconds on 2,000 app notes and words, and the third
        version time growing with the square of a brief's quoted closing tags (reviews, 2026-12-27). 20,000 lines of
        words, of notices and renames, of app notes or pasted briefs before words, of program messages with words after
        their closing mark, of a brief whose closing tags each have a command or an unclosed multi-line opening after
        them, and an app note's opening repeated with no closing mark take a small part of the budget now."""
        lines = "\n".join(f"붙여 넣은 기록 줄 {index}" for index in range(LONG_MESSAGE_LINES))
        teammate = f'{PEER_HEADER}<teammate-message teammate_id="r">\n{lines}\n</teammate-message>\n\n{PEER_NOTE} 끝'
        alternating = "\n".join(ORCA_NOTICE if index % 2 else "/rename 작업" for index in range(LONG_MESSAGE_LINES))
        notes = "\n".join(APP_CONTEXT_BLOCK for _ in range(LONG_MESSAGE_LINES))
        briefs = "\n".join("<pasted_content>[STARTED BY SESSION a]</pasted_content>" for _ in range(LONG_MESSAGE_LINES))
        closings = "<pasted_content>[STARTED BY SESSION a]\n" + "\n".join(
            "</pasted_content>\n/effort" for _ in range(LONG_MESSAGE_LINES)
        )
        unclosed = "<artifact-view-context " * LONG_MESSAGE_LINES
        chat_openings = "<pasted_content>[STARTED BY SESSION a]\n" + "\n".join(
            "</pasted_content>\n──── From: 마스터 ────" for _ in range(LONG_MESSAGE_LINES // 2)
        )
        note_openings = "<pasted_content>[STARTED BY SESSION a]\n" + "\n".join(
            '</pasted_content>\n<artifact-view-context artifact="a">x' for _ in range(LONG_MESSAGE_LINES // 2)
        )
        messages = (
            lines,
            f"{ORCA_NOTICE}\n{lines}",
            teammate,
            alternating,
            f"{notes}\n끝",
            f"{briefs}\n끝",
            f"{closings}\n끝",
            unclosed,
            f"{chat_openings}\n</pasted_content>\n끝",
            f"{note_openings}\n</pasted_content>\n끝",
        )

        def judge() -> list[tuple[bool, bool]]:
            return [
                (
                    self.question_log.find_queued_human_text(message) != "",
                    self.question_log.has_queued_words_beyond_commands(message),
                )
                for message in messages
            ]

        self.assertEqual(
            time_budget.run_within_processor_budget(self, judge, SLOW_TEXT_SECONDS),
            [
                (True, True),
                (True, True),
                (True, True),
                (False, False),
                (True, True),
                (True, True),
                (True, False),
                (False, False),
                (True, False),
                (True, False),
            ],
        )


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
