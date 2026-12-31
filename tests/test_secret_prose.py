#!/usr/bin/env python3
"""Tests for scripts/secret_prose.py: one masking for prose that also hides what the tool-result masking finds, keeps
the marks an earlier masking left, gives the same text when run again, and asks for a whole answer only when a
question asks for a secret (plan-mask-merge, 2026-12-23)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import random
import stat
import subprocess
import sys
import tempfile
import unittest
from functools import partial
from pathlib import Path
from types import ModuleType
from unittest import mock

import time_budget
from secret_fakes import CAPTURE_ADDRESS, make_fake

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIRECTORY = REPOSITORY_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIRECTORY))

import decision_mail
import secret_prose
import secret_text

MASK = "[masked]"
ANGLE_MARK = secret_text.MASK_PREFIX + " secret: 12 chars>"
ANSWERS_SCRIPT = SCRIPTS_DIRECTORY / "past-answers.py"
DIGEST_FILES = ("secret_prose.py", "secret_text.py", "secret_files.py")
SLOW_SECONDS = 1.0
LONG_LENGTH = 200000
NESTED_DEPTH = 600
STAND_IN = chr(0x100000)
INCOMPLETE_EXIT_CODE = 3
REMASK_SECONDS = 60
HEX_RUN = "0123456789abcdef" * 2
HANDED_MARK = "\x01"
SPAN_SEED = 20261231
SPAN_SAMPLES = 2000
VALUE = make_fake(12, 5)
API_KEY = "sk-" + make_fake(40, 2)
MASKED_ONCE = {
    f"비밀번호를 {VALUE}로 바꿨다": f"비밀번호를 {MASK} 바꿨다",
    f"비밀번호에는 {VALUE} 넣음": f"비밀번호에는 {MASK} 넣음",
    f"Passwords: dbPassword: {VALUE}": f"Passwords: db{MASK}",
    f"'비밀번호'는 '{VALUE}'": f"'비밀번호'는 '{MASK}'",
    f"mypassword{VALUE}": f"my{MASK}",
}
PROSE = (
    "토큰 낭비를 줄입니다",
    "44,909토큰을 썼다",
    "토큰당 1원",
    "토큰이라는 말",
    "'토큰' 같은 말",
    "비밀번호를 받는다",
    "비밀값을 받아 둔다",
    "카카오 로그인 키는 서버에만 둡니다",
    "plan-secret-mask-v2에서 정한 가림을 그대로 씁니다",
)
ASKS = (
    "비밀번호를 알려 주세요",
    "oauth2 토큰 값을 넣어 주세요",
    "v2 토큰 값을 알려 주세요",
    "oauth2token 값을 넣어 주세요",
    "mytoken 사용량은?",
    "40만 토큰 값을 넣어 주세요",
    "암호화 키를 알려 주세요",
    "GitHub 토큰 사용할까요?",
    "GITHUB_TOKEN 값을 주세요",
    "secrets.json에 넣을 값은요?",
    "passwords 목록을 주세요",
)
DOES_NOT_ASK = (
    "토큰 사용량을 줄일까요?",
    "40만 토큰이면 될까요?",
    "secret_text.py를 고칠까요?",
    "max_tokens를 늘릴까요?",
    "입력 토큰 단가를 볼까요?",
)
SPAN_PARTS = (
    "password=",
    "토큰은 ",
    "비밀번호를 ",
    "비밀값",
    "Bearer ",
    "token",
    ": ",
    '"',
    "'",
    "“",
    "”",
    "\n",
    " ",
    "그리고 ",
    "12k토큰",
    "{",
    "}",
    VALUE,
    API_KEY,
    HEX_RUN,
    MASK,
    HANDED_MARK,
    ANGLE_MARK,
    CAPTURE_ADDRESS,
)


class MaskProseTest(unittest.TestCase):
    def test_masks_values_after_labels_with_their_endings(self) -> None:
        for text, expected in MASKED_ONCE.items():
            with self.subTest(text=text):
                self.assertEqual(secret_prose.mask_prose(text), expected)

    def test_masking_again_changes_nothing(self) -> None:
        for text in [*MASKED_ONCE, *PROSE, f"password={API_KEY}", f"주소 {CAPTURE_ADDRESS} 봄"]:
            with self.subTest(text=text):
                once = secret_prose.mask_prose(text)

                self.assertEqual(secret_prose.mask_prose(once), once)

    def test_keeps_prose_after_labels(self) -> None:
        for text in PROSE:
            with self.subTest(text=text):
                self.assertEqual(secret_prose.mask_prose(text), text)

    def test_keeps_the_marks_an_earlier_masking_left(self) -> None:
        texts = (
            secret_prose.MASKED_ANSWER,
            f"dbPassword: {ANGLE_MARK}",
            f"토큰 {ANGLE_MARK} 받음",
            f"access{MASK} 그대로",
        )

        for text in texts:
            with self.subTest(text=text):
                self.assertEqual(secret_prose.mask_prose(text), text)

    def test_hides_what_the_tool_result_masking_finds(self) -> None:
        texts = (
            f"키는 {API_KEY} 입니다",
            f'{{"secret":"{VALUE}","note":"plain"}}',
            f"주소 {CAPTURE_ADDRESS} 봄",
        )

        for text in texts:
            with self.subTest(text=text):
                masked = secret_prose.mask_prose(text)

                self.assertIn(MASK, masked)
                self.assertNotIn(VALUE, masked)
                self.assertNotIn(API_KEY, masked)
                self.assertNotIn(CAPTURE_ADDRESS, masked)

    def test_hides_a_value_after_a_label_a_shared_rule_took_as_a_value(self) -> None:
        masked = secret_prose.mask_prose(f'"secrets: my_api_key: {VALUE}"')

        self.assertNotIn(VALUE, masked)

    def test_hides_the_letters_a_shared_rule_found_around_a_mark(self) -> None:
        mark = secret_text.MASK_PREFIX + "...>"
        masked = secret_prose.mask_prose(f"https://admin:{mark}@host and Bearer {mark}")

        self.assertNotIn("admin", masked)
        self.assertEqual(masked.count(mark), 2)

    def test_hides_letters_glued_after_a_mark(self) -> None:
        for text in (
            f"Passwords: {MASK}{VALUE}",
            f"Passwords: db{MASK}!{VALUE}",
            f"Passwords: {ANGLE_MARK}{VALUE}",
            f"password1: {MASK}{VALUE}",
        ):
            with self.subTest(text=text):
                masked = secret_prose.mask_prose(text)

                self.assertNotIn(VALUE, masked)
                self.assertEqual(secret_prose.mask_prose(masked), masked)

    def test_hides_a_json_value_written_again_before_a_particle(self) -> None:
        masked = secret_prose.mask_prose(f'{{"secret": "{VALUE}", "note": "{VALUE}로 바꿨다"}}')

        self.assertNotIn(VALUE, masked)

    def test_shows_a_listed_word_only_after_a_label_standing_as_a_word(self) -> None:
        self.assertNotEqual(secret_prose.mask_prose("내 건 mypassword 다"), "내 건 mypassword 다")
        self.assertEqual(secret_prose.mask_prose("0토큰 비서 줄"), "0토큰 비서 줄")

    def test_reads_each_count_before_a_token_label_on_its_own(self) -> None:
        for text in (f"12토큰이었고 {VALUE}토큰이었고 끝", f"{VALUE}토큰이었고 12토큰이었고 끝"):
            with self.subTest(text=text):
                masked = secret_prose.mask_prose(text)

                self.assertIn("12토큰이었고", masked)
                self.assertEqual(masked.count(MASK), 1)

    def test_keeps_marks_in_a_text_holding_the_stand_in_characters(self) -> None:
        forged = "<x>".translate(secret_prose._STAND_IN_TABLE)

        for text in (f"{STAND_IN} {secret_prose.MASKED_ANSWER}", f"{STAND_IN} {ANGLE_MARK}"):
            with self.subTest(text=text):
                self.assertEqual(secret_prose.mask_prose(text), text)
        self.assertEqual(secret_prose.mask_prose(f"password: {forged}"), f"password: {MASK}")

    def test_finds_secrets_in_json_deeper_than_the_old_reading(self) -> None:
        objects = '{"a": ' * NESTED_DEPTH + f'{{"password": "{VALUE}"}}' + "}" * NESTED_DEPTH
        arrays = "[" * NESTED_DEPTH + f'{{"token": "{VALUE}"}}' + "]" * NESTED_DEPTH

        for text in (objects, arrays):
            with self.subTest(text=text[:4]):
                self.assertIn(VALUE, [value for _kind, value in secret_text.list_json_secrets(text)])
                self.assertNotIn(VALUE, secret_prose.mask_prose(text))

    def test_a_record_line_nested_past_the_parser_is_left_out(self) -> None:
        masked = secret_text.mask_record_line("[" * 100000 + "]" * 100000 + "\n", frozenset())

        self.assertEqual(masked, '{"type": "left-out", "reason": "' + secret_text.DEEP_MASK + '"}\n')

    def test_masks_json_nested_past_the_parser_whole(self) -> None:
        text = "[" * 100000 + f'"password={VALUE}"'

        self.assertEqual(secret_prose.mask_prose(text), MASK)
        self.assertEqual(secret_text.list_json_secrets(text), [(secret_text.TOO_DEEP_KIND, "")])
        self.assertIn(secret_text.TOO_DEEP_KIND, secret_text.find_content_secrets(text, "deep.json"))

    def test_long_lines_take_linear_time(self) -> None:
        texts = {
            "letters": "a" * LONG_LENGTH,
            "dots": "a." * (LONG_LENGTH // 2),
            "label and long value": "비밀번호는 " + "x" * LONG_LENGTH,
            "api key start": "sk-" * (LONG_LENGTH // 3),
            "web token start": "eyJ" * (LONG_LENGTH // 3),
            "address": "a:" * (LONG_LENGTH // 2) + "//",
        }

        for name, text in texts.items():
            with self.subTest(text=name):
                time_budget.run_within_processor_budget(self, partial(_mask_both_ways, text), SLOW_SECONDS * 2)
                time_budget.run_within_processor_budget(
                    self, partial(secret_prose.list_masked_spans, text), SLOW_SECONDS
                )


class MaskedSpansTest(unittest.TestCase):
    """The parts the masking writes as marks, which the second brain reads to put back the quotes and line breaks a
    mark took with a secret (plan-knowhow-stage3b-redo, 2026-12-31)."""

    def test_writing_a_mark_over_each_span_gives_the_masking(self) -> None:
        for text in _list_span_texts():
            with self.subTest(text=text):
                _check_spans_contract(self, text)

    def test_random_texts_keep_the_contract(self) -> None:
        generator = random.Random(SPAN_SEED)

        for _ in range(SPAN_SAMPLES):
            text = "".join(generator.choice(SPAN_PARTS) for _ in range(generator.randrange(1, 10)))

            with self.subTest(text=text):
                _check_spans_contract(self, text)

    def test_a_span_holds_the_quote_and_line_break_a_mark_took(self) -> None:
        quoted = f'"Bearer {VALUE}" 끝'
        broken = f"Bearer\n{VALUE} 끝"

        self.assertEqual(_read_spans(quoted), [f'Bearer {VALUE}"'])
        self.assertEqual(_read_spans(broken), [f"Bearer\n{VALUE}"])

    def test_marks_joined_or_written_over_keep_the_contract(self) -> None:
        texts = {
            "a later step masks over an earlier step's mark": f"비밀번호 값은 password{VALUE} 끝",
            "a step's mark joins a shared rule's span": f"비밀번호는 Bearer {VALUE}",
            "the text holds stand-in characters": f"{STAND_IN} {ANGLE_MARK} password={VALUE}",
        }

        for name, text in texts.items():
            with self.subTest(text=name):
                _check_spans_contract(self, text)
                self.assertEqual(len(secret_prose.list_masked_spans(text)), 1)

    def test_a_text_using_every_free_block_is_one_span(self) -> None:
        blocks = range(secret_prose._FIRST_PRIVATE_BLOCK, secret_prose._PRIVATE_BLOCK_END)
        text = "".join(chr(block * secret_prose._ASCII_END) for block in blocks)

        self.assertEqual(secret_prose.list_masked_spans(text), [(0, len(text))])

    def test_two_marks_side_by_side_are_two_spans(self) -> None:
        text = HEX_RUN + "비밀값" + HANDED_MARK

        self.assertEqual(secret_prose.list_masked_spans(text), [(0, len(HEX_RUN)), (len(HEX_RUN), len(text))])

    def test_prose_and_earlier_marks_have_no_span(self) -> None:
        for text in [*PROSE, secret_prose.MASKED_ANSWER, f"dbPassword: {ANGLE_MARK}", f"access{MASK} 그대로"]:
            with self.subTest(text=text):
                self.assertEqual(secret_prose.list_masked_spans(text), [])

    def test_question_log_hands_the_spans_over(self) -> None:
        question_log = _load_module("question_log", SCRIPTS_DIRECTORY / "question_log.py")
        text = f"password={VALUE}"

        self.assertEqual(question_log.SECRET_MARK, MASK)
        self.assertEqual(
            secret_prose._write_marks(text, question_log.find_secret_spans(text)),
            question_log.mask_secrets(text),
        )


class AsksForSecretTest(unittest.TestCase):
    def test_questions_that_ask_for_a_secret(self) -> None:
        for question in ASKS:
            with self.subTest(question=question):
                self.assertTrue(secret_prose.asks_for_secret(question))

    def test_questions_that_only_name_a_label(self) -> None:
        for question in DOES_NOT_ASK:
            with self.subTest(question=question):
                self.assertFalse(secret_prose.asks_for_secret(question))


class RulesDigestTest(unittest.TestCase):
    def test_question_log_names_the_masking_rules_it_loads(self) -> None:
        question_log = _load_module("question_log", SCRIPTS_DIRECTORY / "question_log.py")
        content = b"".join((SCRIPTS_DIRECTORY / name).read_bytes() for name in DIGEST_FILES)

        self.assertEqual(question_log.PROSE_RULES_DIGEST, hashlib.sha256(content).hexdigest()[:16])

    def test_loading_again_reads_the_masking_again(self) -> None:
        _load_module("question_log", SCRIPTS_DIRECTORY / "question_log.py")
        first = sys.modules["secret_prose"].mask_prose
        _load_module("question_log", SCRIPTS_DIRECTORY / "question_log.py")

        self.assertIsNot(sys.modules["secret_prose"].mask_prose, first)

    def test_loading_by_path_refuses_a_masking_from_another_folder(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            for name in DIGEST_FILES:
                (Path(folder) / name).write_bytes((SCRIPTS_DIRECTORY / name).read_bytes())
            program = (
                "import importlib.util, sys\n"
                f"sys.path.insert(0, {folder!r})\n"
                "import secret_prose\n"
                f"spec = importlib.util.spec_from_file_location('question_log', {str(SCRIPTS_DIRECTORY / 'question_log.py')!r})\n"
                "module = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(module)\n"
            )
            result = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, check=False)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not the one loaded", result.stderr)


class DecisionMailTest(unittest.TestCase):
    def test_a_title_with_a_password_after_a_particle_is_hidden(self) -> None:
        self.assertEqual(decision_mail.hide_sensitive(f"비밀번호를 {VALUE}로 바꿨다"), decision_mail.HIDDEN_TITLE)

    def test_titles_with_a_label_in_prose_stay(self) -> None:
        for title in ("토큰 사용량 줄이기", "비밀번호 규칙 정리"):
            with self.subTest(title=title):
                self.assertEqual(decision_mail.hide_sensitive(title), title)

    def test_long_titles_take_linear_time(self) -> None:
        for unit in ("a.", "a/", "a/1.", "a@", "1://", "a-"):
            with self.subTest(unit=unit):
                hiding = partial(decision_mail.hide_sensitive, unit * (LONG_LENGTH // len(unit)))

                time_budget.run_within_processor_budget(self, hiding, SLOW_SECONDS)


class RemaskTest(unittest.TestCase):
    def setUp(self) -> None:
        self._home = tempfile.TemporaryDirectory()
        self.home = Path(self._home.name)
        self.log = self.home / ".claude" / "question-log"
        self.log.mkdir(parents=True)

    def tearDown(self) -> None:
        self._home.cleanup()

    def test_counts_then_masks_entries_again_once(self) -> None:
        month = self.log / "observations-2026-12.jsonl"
        lines = [
            '{"time": "t", "kind": "question", "text": "' + f"password={VALUE}" + '"}\n',
            '{"time": "t", "kind": "input", "questions": [], "text": "' + secret_prose.MASKED_ANSWER + '"}\n',
            '{"time": "t", "kind": "question", "text": "토큰 사용량"}\n',
        ]

        month.write_text("".join(lines), encoding="utf-8")
        counted = self._run_remask()
        applied = self._run_remask("--apply")
        again = self._run_remask()
        written = month.read_text(encoding="utf-8").splitlines(keepends=True)

        self.assertIn("total: 1 entries to mask again", counted.stdout)
        self.assertIn("total: 1 entries masked again", applied.stdout)
        self.assertIn("total: 0 entries", again.stdout)
        self.assertNotIn(VALUE, written[0])
        self.assertEqual(written[1:], lines[1:])
        self.assertEqual(stat.S_IMODE(month.stat().st_mode), 0o600)

    def test_turns_the_whole_answer_mark_on_and_masks_open_questions(self) -> None:
        month = self.log / "observations-2026-12.jsonl"
        open_state = self.log / "open" / "session.json"
        question = '{"text": "비밀번호를 알려 주세요"'
        lines = [
            '{"time": "t", "kind": "question", ' + question[1:] + ', "asks_secret": false}\n',
            '{"time": "t", "kind": "input", "questions": [' + question + '}], "text": "plain answer"}\n',
            '{"time": "t", "kind": "input", "questions": null, "text": "토큰 사용량"}\n',
        ]

        open_state.parent.mkdir()
        month.write_text("".join(lines), encoding="utf-8")
        open_state.write_text('{"questions": [{"text": "' + f"password={VALUE}" + '"}]}', encoding="utf-8")
        applied = self._run_remask("--apply")
        written = [json.loads(line) for line in month.read_text(encoding="utf-8").splitlines()]

        self.assertIn("total: 3 entries masked again", applied.stdout)
        self.assertTrue(written[0]["asks_secret"])
        self.assertEqual(written[1]["text"], secret_prose.MASKED_ANSWER)
        self.assertEqual(written[2]["text"], "토큰 사용량")
        self.assertNotIn(VALUE, open_state.read_text(encoding="utf-8"))

    def test_a_busy_log_lock_leaves_the_file_for_the_next_run(self) -> None:
        question_log = _load_module("question_log", SCRIPTS_DIRECTORY / "question_log.py")
        month = self.log / "observations-2026-12.jsonl"
        line = '{"time": "t", "kind": "question", "text": "' + f"password={VALUE}" + '"}\n'

        month.write_text(line, encoding="utf-8")
        with mock.patch.object(question_log, "_lock", side_effect=TimeoutError):
            result = question_log.remask_file(month, True)

        self.assertIn("run again", result.note)
        self.assertEqual(month.read_text(encoding="utf-8"), line)

    def test_refuses_a_file_that_is_not_a_regular_file(self) -> None:
        os.mkfifo(self.log / "observations-2026-10.jsonl")
        result = self._run_remask("--apply")

        self.assertEqual(result.returncode, INCOMPLETE_EXIT_CODE)
        self.assertIn("not a question-log record", result.stdout)

    def test_leaves_links_and_other_files_as_they_are(self) -> None:
        other = self.home / "notes.jsonl"
        link = self.log / "observations-2026-11.jsonl"

        other.write_text('{"name": "' + f"password={VALUE}" + '"}\n', encoding="utf-8")
        os.symlink(other, link)
        result = self._run_remask("--apply", str(other), str(link))

        self.assertEqual(result.returncode, INCOMPLETE_EXIT_CODE)
        self.assertIn(VALUE, other.read_text(encoding="utf-8"))
        self.assertEqual(result.stdout.count("not a question-log record"), 2)

    def _run_remask(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        environment = {**os.environ, "HOME": str(self.home)}

        return subprocess.run(
            [sys.executable, str(ANSWERS_SCRIPT), "remask", *arguments],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
            timeout=REMASK_SECONDS,
        )


def _list_span_texts() -> list[str]:
    return [
        *MASKED_ONCE,
        *PROSE,
        f"password={API_KEY}",
        f"주소 {CAPTURE_ADDRESS} 봄",
        f'{{"secret":"{VALUE}","note":"plain"}}',
        f"토큰 {ANGLE_MARK} 받음",
        f"Mypassword{MASK}{VALUE}",
        f"비밀번호는 {VALUE}\n다음 줄",
    ]


def _check_spans_contract(test: unittest.TestCase, text: str) -> None:
    spans = secret_prose.list_masked_spans(text)

    test.assertEqual(secret_prose._write_marks(text, spans), secret_prose.mask_prose(text))
    test.assertTrue(_are_ordered_and_apart(spans, len(text)))


def _are_ordered_and_apart(spans: list[tuple[int, int]], length: int) -> bool:
    return all(0 <= start < end <= length for start, end in spans) and all(
        spans[index][1] <= spans[index + 1][0] for index in range(len(spans) - 1)
    )


def _read_spans(text: str) -> list[str]:
    return [text[start:end] for start, end in secret_prose.list_masked_spans(text)]


def _mask_both_ways(text: str) -> None:
    """The prose masking and the tool-result masking, which a record's text goes through one after the other."""
    secret_prose.mask_prose(text)
    secret_text.mask_secrets(text, frozenset(), False)


def _load_module(name: str, path: Path) -> ModuleType:
    specification = importlib.util.spec_from_file_location(name, path)

    if specification and specification.loader:
        module = importlib.util.module_from_spec(specification)

        sys.modules[name] = module
        specification.loader.exec_module(module)
        return module
    else:
        raise ImportError(f"cannot load {name}")


if __name__ == "__main__":
    unittest.main()
