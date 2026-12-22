#!/usr/bin/env python3
"""Tests for scripts/decision_mail.py: what the morning mail shows, what it hides, and how it reaches the web app."""

from __future__ import annotations

import datetime
import json
import os
import socketserver
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))

import decision_mail
from mail_web_app_double import FakeWebApp, allow_local_web_app

ENCODING = "utf-8"
NOW = datetime.datetime(2026, 12, 11, 10, 5, tzinfo=datetime.timezone(datetime.timedelta(hours=9)))
SETTINGS = {
    "projects": {
        "ai-config": {"name": "설정 관리", "detail": "titles"},
        "ttogallae": {"name": "또갈래", "detail": "titles"},
        "startup": {"name": "창업", "detail": "count"},
        "resume": {"name": "이력서", "detail": "count"},
    }
}
RUN_ITEMS = [
    {"project": "ttogallae", "kind": "decided-first"},
    {"project": "ttogallae", "kind": "decision-row"},
    {"project": "startup", "kind": "decided-first"},
    {"project": "ai-config", "kind": "decision-row"},
    {"project": "", "kind": "answer"},
    {"project": "resume", "kind": "decided-first"},
    {"project": "new-company", "kind": "decided-first"},
]


class MailTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.state = self.root / "state"
        self.report = self.root / "notes" / "daily-decisions"
        self.report.mkdir(parents=True)

    def tearDown(self) -> None:
        self.folder.cleanup()

    def write_settings(self, data: Any = SETTINGS) -> None:
        text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)

        (self.report / decision_mail.SETTINGS_FILE_NAME).write_text(text, encoding=ENCODING)

    def make_summary(self, decisions: list[Any], note: str = "2026-12-11.md") -> decision_mail.Summary:
        path = self.root / "summary.json"

        path.write_text(json.dumps({"note": note, "decisions": decisions}, ensure_ascii=False), encoding=ENCODING)
        return decision_mail.read_summary(path, RUN_ITEMS)

    def compose(self, decisions: list[dict[str, Any]]) -> decision_mail.Mail:
        return decision_mail.compose_report(
            self.make_summary(decisions),
            len(RUN_ITEMS),
            decision_mail.read_settings(self.report),
        )


class _GarbageHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.rfile.readline()
        self.wfile.write(b"garbage\r\n\r\n")


def decision(project: str, items: Any, title: Any, **extra: Any) -> dict[str, Any]:
    """Items stay as given, so a test can hand the summary a value of the wrong JSON type."""
    return {"project": project, "items": items, "title": title, **extra}


class SummaryTest(MailTestCase):
    def test_an_item_may_serve_several_decisions_and_a_decision_several_projects(self) -> None:
        summary = self.make_summary(
            [
                decision("ttogallae", [1, 4], "공용 규칙을 두 프로젝트에 맞춥니다"),
                decision("ai-config", [4], "같은 줄의 둘째 결정"),
            ]
        )

        self.assertEqual(summary.decisions[0].verified_projects, frozenset({"ttogallae", "ai-config"}))
        self.assertEqual(summary.note_date, datetime.date(2026, 12, 11))

    def test_a_project_its_items_do_not_have_is_refused(self) -> None:
        with self.assertRaisesRegex(decision_mail.MailSummaryError, "names 'ai-config'"):
            self.make_summary([decision("ai-config", [3], "창업 결정을 설정 관리로 적음")])

    def test_bad_numbers_ranks_and_note_names_are_refused(self) -> None:
        cases = [
            [decision("ttogallae", [], "번호 없음")],
            [decision("ttogallae", [1, 1], "같은 번호 둘")],
            [decision("ttogallae", [99], "없는 번호")],
            [decision("ttogallae", [1], "첫째", first_look=1), decision("ttogallae", [2], "둘째", first_look=1)],
            [decision("ttogallae", [1], "넷째 순위", first_look=4)],
            [decision("ttogallae", [1], "  ")],
        ]

        for decisions in cases:
            with self.subTest(decisions=decisions), self.assertRaises(decision_mail.MailSummaryError):
                self.make_summary(decisions)
        with self.assertRaises(decision_mail.MailSummaryError):
            self.make_summary([], note="../secret.md")

    def test_values_of_the_wrong_json_type_are_refused(self) -> None:
        cases: list[list[Any]] = [
            [decision("ttogallae", [1.0], "실수 번호")],
            [decision("ttogallae", [True], "참 거짓 번호")],
            [decision("ttogallae", [1], "글자 참 거짓", decided_for_you="false")],
            [decision("ttogallae", [1], "큰 순위", first_look=10**400)],
            [decision("ttogallae", "1", "목록 아닌 번호")],
            [decision("ttogallae", [1], None)],
            [{**decision("ttogallae", [1], "프로젝트 숫자"), "project": 3}],
            ["결정이 아닌 글"],
        ]

        for decisions in cases:
            with self.subTest(decisions=decisions), self.assertRaises(decision_mail.MailSummaryError):
                self.make_summary(decisions)

    def test_an_answer_only_decision_keeps_its_named_project_unchecked(self) -> None:
        summary = self.make_summary([decision("resume", [5], "이력서 결정")])

        self.assertEqual(summary.decisions[0].verified_projects, frozenset())


class ComposeTest(MailTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.write_settings()

    def test_titles_show_only_for_titled_projects_and_the_first_line_holds_counts_only(self) -> None:
        mail = self.compose(
            [
                decision("ttogallae", [1], "지도 첫 화면을 먼저 만듭니다", decided_for_you=True, first_look=2),
                decision("startup", [3], "회사 이름은 한꿰미", decided_for_you=True, first_look=1),
                decision("resume", [6], "이력서 첫 줄 문장"),
                decision("new-company", [7], "새 회사 결정", decided_for_you=True),
            ]
        )
        lines = mail.body.splitlines()

        self.assertEqual(mail.subject, "12-11 결정 4건(먼저 보실 것 2건)")
        self.assertEqual(lines[0], "12월 11일 결정 4건: 또갈래 1 · 이력서 1 · 창업 1 · 그 밖의 프로젝트 1")
        self.assertIn("1. 창업: 먼저 보실 결정 1건 — 맥 노트에서 확인", lines)
        self.assertIn("2. 또갈래: 지도 첫 화면을 먼저 만듭니다", lines)
        self.assertIn("창업 1건 — 제목은 맥 노트에서 확인", lines)
        self.assertIn("그 밖의 프로젝트 1건 — 제목은 맥 노트에서 확인", lines)
        for hidden in ("한꿰미", "이력서 첫 줄", "새 회사", "new-company"):
            self.assertNotIn(hidden, mail.body + mail.subject)

    def test_a_decision_with_a_counts_only_item_shows_no_title(self) -> None:
        mail = self.compose([decision("ttogallae", [1, 3], "창업과 함께 정한 일", decided_for_you=True)])

        self.assertNotIn("창업과 함께", mail.body)
        self.assertIn("또갈래 1건 — 제목은 맥 노트에서 확인", mail.body)

    def test_an_answer_only_decision_never_shows_its_title(self) -> None:
        mail = self.compose([decision("ai-config", [5], "답에서만 나온 결정", first_look=1)])

        self.assertNotIn("답에서만", mail.body)
        self.assertIn("1. 설정 관리: 먼저 보실 결정 1건 — 맥 노트에서 확인", mail.body)

    def test_five_titles_per_project_then_the_rest_as_a_count(self) -> None:
        decisions = [decision("ttogallae", [1], f"결정 {number}번", decided_for_you=True) for number in range(8)]
        lines = self.compose(decisions).body.splitlines()

        self.assertIn("또갈래 8건", lines)
        self.assertEqual(sum(line.startswith("- 결정") for line in lines), 5)
        self.assertIn("- 외 3건", lines)

    def test_unreadable_settings_show_every_project_as_counts(self) -> None:
        self.write_settings("{broken")
        mail = self.compose([decision("ttogallae", [1], "지도 첫 화면", decided_for_you=True)])

        self.assertNotIn("지도 첫 화면", mail.body)
        self.assertIn("메일 설정 파일을 읽지 못해", mail.body)

    def test_no_kept_decision_still_makes_a_report(self) -> None:
        mail = self.compose([])

        self.assertEqual(mail.subject, "12-11 새 결정 없음")
        self.assertIn(f"후보 {len(RUN_ITEMS)}건", mail.body)


class LongTitleTest(MailTestCase):
    def test_a_key_past_the_cut_still_hides_the_whole_title(self) -> None:
        self.write_settings()
        key = "".join(chr(ord("a") + index % 26) + str(index % 10) for index in range(20))
        mail = self.compose([decision("ttogallae", [1], "가" * 100 + " " + key, decided_for_you=True)])

        self.assertIn(f"- {decision_mail.HIDDEN_TITLE}", mail.body)
        self.assertNotIn(key[:8], mail.body)

    def test_a_long_plain_title_is_cut_with_an_ellipsis(self) -> None:
        self.write_settings()
        mail = self.compose([decision("ttogallae", [1], "가" * 200, decided_for_you=True)])

        self.assertIn("- " + "가" * 119 + "…", mail.body.splitlines())


class HideTest(unittest.TestCase):
    def test_sensitive_shapes_hide_the_title(self) -> None:
        titles = [
            "tayou@example.com 으로 보냄",
            "010-1234-5678 로 연락",
            "+82 10 1234 5678 번호",
            "주민번호 900101-1234567 확인",
            "사업자 123-45-67890 등록",
            "카드 1234-5678-9012-3456",
            "https://example.com/a 주소",
            "file:///Users/tayou/x.md 링크",
            "/Users/tayou/private 폴더",
            "(~/Documents/resume) 옮김",
            "C:\\Users\\tayou 폴더",
            "resume/draft.pdf 고침",
            "열쇠 " + "gh" + "p_" + "ab12cd34" * 4 + "ef56" + " 바꿈",
            "토큰 Zq8xL2mN4pR7sT9vW1yB3cD5fG6hJ0kQ",
            "해시 0123456789abcdef0123456789abcdef",
            "경로 </Users/tayou/resume> 정리",
            "경로:/Users/tayou/private 옮김",
            "폴더는~/Documents/resume에 둠",
            "카드 1234567890123456",
            "비밀번호를 hunter2로 바꿨다",
            "비밀번호는 사과나무12 입니다",
            # A name a password could follow: the question log has masked it since 2026-12-21, and the mail now uses
            # the same masking (plan-mask-merge, 2026-12-23).
            "secret_sha256_property_name 이름",
        ]

        for title in titles:
            with self.subTest(title=title):
                self.assertEqual(decision_mail.hide_sensitive(title), decision_mail.HIDDEN_TITLE)

    def test_plain_titles_stay(self) -> None:
        titles = [
            "plan-secret-mask-v2에서 정한 가림을 그대로 씁니다",
            "Claude Code 2.1.337 설정을 바꿉니다",
            "카카오 로그인 키는 서버에만 둡니다",
            "PR #155 합침 뒤 맥 설치",
            "목록 한 줄 높이는 56px",
            "Git/GitHub 설정 정리",
            "/mcp 권한 안내 추가",
            "/login 화면에서 카카오 단추 위치 조정",
            "클로드/코덱스(0.163.0) 훅 동기화",
            "맥/노트북(Python3.9) 맞춤",
            "decision-mail-2026-12-11 보고서 반영",
            "structure-trial-eval-2026-12-03 반영",
            "claude-sonnet-4-20250514 모델로 바꿈",
            "토큰 사용량을 줄이는 규칙",
            "비밀번호 규칙 정리",
        ]

        for title in titles:
            with self.subTest(title=title):
                self.assertEqual(decision_mail.hide_sensitive(title), title)


class SendTest(MailTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = FakeWebApp()
        self.addCleanup(self.app.close)
        allow_local_web_app(self, decision_mail)

    def enroll(self) -> None:
        decision_mail.enroll_secret(self.state, self.app.address)

    def test_enrollment_keeps_a_private_key_only_when_the_web_app_took_it(self) -> None:
        self.enroll()
        secret_file = self.state / decision_mail.SECRET_FILE_NAME
        stored = json.loads(secret_file.read_text(encoding=ENCODING))

        self.assertEqual(self.app.requests[0], {"action": "enroll", "secret": stored["secret"]})
        self.assertGreaterEqual(len(stored["secret"]), 32)
        self.assertEqual(stat.S_IMODE(os.stat(secret_file).st_mode), 0o600)
        self.assertEqual(self.app.methods, ["POST", "GET"])
        with self.assertRaises(decision_mail.MailSetupError):
            self.enroll()

    def test_a_refused_enrollment_leaves_no_key(self) -> None:
        self.app.reply = {"ok": False, "error": "already-enrolled"}

        with self.assertRaisesRegex(decision_mail.MailSendError, "already-enrolled"):
            self.enroll()
        self.assertEqual(sorted(path.name for path in self.state.iterdir()), ["mail.lock"])

    def test_an_address_off_script_google_is_refused_before_any_request(self) -> None:
        with self.assertRaises(decision_mail.MailSetupError):
            decision_mail.enroll_secret(self.state, "https://example.com/macros/s/x/exec")
        self.assertEqual(self.app.requests, [])

    def test_a_mail_goes_out_through_the_redirect_and_is_logged(self) -> None:
        self.enroll()
        decision_mail.send_mail(self.state, decision_mail.compose_test(NOW.date()), NOW)

        self.assertEqual(self.app.requests[-1]["action"], "send")
        self.assertEqual(self.app.requests[-1]["subject"], "12-11 시험 메일")
        self.assertEqual(self.app.methods, ["POST", "GET", "POST", "GET"])
        self.assertEqual(decision_mail.read_recent_mails(self.state)[-1]["result"], "ok")
        self.assertFalse(decision_mail.has_sent_daily_mail(self.state, NOW.date()))

    def test_without_a_key_nothing_is_sent(self) -> None:
        with self.assertRaises(decision_mail.MailNotSetUpError):
            decision_mail.send_mail(self.state, decision_mail.compose_nothing(NOW.date()), NOW)
        self.assertEqual(self.app.requests, [])

    def test_an_error_page_or_a_refusal_fails_and_keeps_only_the_error_word(self) -> None:
        self.enroll()
        replies: list[Any] = [
            b"<html>Sign in</html>",
            {"ok": False, "error": "unauthorized"},
            {"ok": False, "error": "a long text with tayou@example.com"},
        ]

        for reply, word in zip(replies, ["JSONDecodeError", "unauthorized", "unexpected-reply"]):
            self.app.reply = reply
            with self.subTest(reply=reply), self.assertRaisesRegex(decision_mail.MailSendError, word):
                decision_mail.send_mail(self.state, decision_mail.compose_nothing(NOW.date()), NOW)
        self.assertNotIn("example.com", json.dumps(decision_mail.read_recent_mails(self.state)))

    def test_a_reply_that_is_not_http_fails_as_a_send_failure(self) -> None:
        server = socketserver.TCPServer(("127.0.0.1", 0), _GarbageHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        address = f"http://127.0.0.1:{server.server_address[1]}/macros/s/fake/exec"

        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.state.mkdir(parents=True)
        (self.state / decision_mail.SECRET_FILE_NAME).write_text(
            json.dumps({"webhook_secret": address, "secret": "s" * 43}),
            encoding=ENCODING,
        )
        with self.assertRaisesRegex(decision_mail.MailSendError, "BadStatusLine"):
            decision_mail.send_mail(self.state, decision_mail.compose_nothing(NOW.date()), NOW)
        self.assertEqual(decision_mail.read_recent_mails(self.state)[-1]["result"], "failed: BadStatusLine")

    def test_a_redirect_off_the_allowed_hosts_is_not_followed(self) -> None:
        self.enroll()
        self.app.redirect_host = "localhost"

        with self.assertRaises(decision_mail.MailSendError):
            decision_mail.send_mail(self.state, decision_mail.compose_nothing(NOW.date()), NOW)
        self.assertEqual(self.app.methods[-1], "POST")

    def test_overlapping_no_decisions_mails_send_one(self) -> None:
        self.enroll()
        barrier = threading.Barrier(2)
        results: list[bool] = []

        def send_nothing() -> None:
            barrier.wait()
            results.append(decision_mail.send_mail(self.state, decision_mail.compose_nothing(NOW.date()), NOW))

        threads = [threading.Thread(target=send_nothing) for _ in range(2)]

        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual([request["action"] for request in self.app.requests], ["enroll", "send"])

    def test_a_damaged_key_file_is_logged(self) -> None:
        self.state.mkdir(parents=True)
        (self.state / decision_mail.SECRET_FILE_NAME).write_text("{", encoding=ENCODING)

        with self.assertRaises(decision_mail.MailSendError):
            decision_mail.send_mail(self.state, decision_mail.compose_test(NOW.date()), NOW)
        self.assertTrue(decision_mail.read_recent_mails(self.state)[-1]["result"].startswith("failed: "))

    def test_the_key_goes_only_to_the_web_app_address(self) -> None:
        self.state.mkdir(parents=True)
        (self.state / decision_mail.SECRET_FILE_NAME).write_text(
            json.dumps({"webhook_secret": self.app.address + "?x=1", "secret": "s" * 43}),
            encoding=ENCODING,
        )

        with self.assertRaisesRegex(decision_mail.MailSendError, "not-web-app-address"):
            decision_mail.send_mail(self.state, decision_mail.compose_test(NOW.date()), NOW)
        self.assertEqual(self.app.requests, [])

    def test_three_mails_a_day_at_most_and_the_refusal_is_logged(self) -> None:
        self.enroll()
        decision_mail.send_mail(self.state, decision_mail.compose_nothing(NOW.date()), NOW)
        for _ in range(decision_mail.DAILY_LIMIT - 1):
            decision_mail.send_mail(self.state, decision_mail.compose_test(NOW.date()), NOW)

        with self.assertRaises(decision_mail.MailLimitError):
            decision_mail.send_mail(self.state, decision_mail.compose_test(NOW.date()), NOW)
        results = [entry["result"] for entry in decision_mail.read_recent_mails(self.state)]

        self.assertTrue(decision_mail.has_sent_daily_mail(self.state, NOW.date()))
        self.assertEqual(results[:-1], ["ok"] * decision_mail.DAILY_LIMIT)
        self.assertTrue(results[-1].startswith("failed: "))


if __name__ == "__main__":
    unittest.main()
