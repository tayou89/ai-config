#!/usr/bin/env python3
"""Tests for scripts/daily-decisions.py: which recorded items the morning decision report lists, and its record."""

from __future__ import annotations

import contextlib
import datetime
import importlib.util
import io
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

from mail_web_app_double import FakeWebApp, allow_local_web_app

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIRECTORY = REPOSITORY_ROOT / "scripts"
SCRIPT = SCRIPTS_DIRECTORY / "daily-decisions.py"
ENCODING = "utf-8"
OLD_SECONDS = 10 * 24 * 60 * 60
TODAY = datetime.date.today()
TODAY_TEXT = TODAY.isoformat()
OLD_DATE_TEXT = (TODAY - datetime.timedelta(days=10)).isoformat()
DECISION_HEADER = "| 정한 날 | 사용자 말과 날짜 | 맡은 세션 | 상태 | 하는 곳 |\n| --- | --- | --- | --- | --- |\n"
CODE_FENCE = "\x60\x60\x60"
EXIT_SUCCESS = 0
EXIT_NOTHING = 10
EXIT_RECORD_FAILURE = 2
EXIT_LEASE_HELD = 3
EXIT_MAIL_NOT_SET_UP = 4
EXIT_SUMMARY_REJECTED = 5
ITEMS = "items"
KIND = "kind"
LEAD = "lead"
LINE = "line"
STATUS = "status"
NEW_DECISION = "## 먼저 정한 것\n\n- **새 결정**: 오늘\n"


def load_module() -> ModuleType:
    sys.path.insert(0, str(SCRIPTS_DIRECTORY))
    specification = importlib.util.spec_from_file_location("daily_decisions", SCRIPT)
    assert specification is not None and specification.loader is not None
    module = importlib.util.module_from_spec(specification)
    sys.modules[specification.name] = module
    specification.loader.exec_module(module)
    return module


class DailyDecisionsCase(unittest.TestCase):
    """The notes and state folders of one test, and the tool runs the tests share."""

    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.notes = self.root / "notes"
        self.config = self.root / "config"
        self.state = self.config / "daily-decisions"
        (self.notes / "daily-decisions").mkdir(parents=True)

    def tearDown(self) -> None:
        self.folder.cleanup()

    def write(self, relative: str, text: str, age_seconds: float = 0) -> Path:
        path = self.notes / relative
        moment = time.time() - age_seconds

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding=ENCODING)
        os.utime(path, (moment, moment))
        return path

    def run_tool(self, *arguments: str, state: Path | None = None) -> subprocess.CompletedProcess[str]:
        """The default state folder is the test's own, so mark writes its reading copy as it does for the real one."""
        command = [
            sys.executable,
            str(SCRIPT),
            *arguments,
            "--notes",
            str(self.notes),
            "--state-dir",
            str(state or self.state),
        ]
        environment = {**os.environ, "CLAUDE_CONFIG_DIR": str(self.config)}

        return subprocess.run(command, capture_output=True, text=True, encoding=ENCODING, check=False, env=environment)

    def run_show(self, run: str, *arguments: str) -> dict[str, Any]:
        command = [sys.executable, str(SCRIPT), "show", self.run_file(run), *arguments]
        result = subprocess.run(command, capture_output=True, text=True, encoding=ENCODING, check=False)

        self.assertEqual(result.returncode, EXIT_SUCCESS, result.stderr)
        page: dict[str, Any] = json.loads(result.stdout)
        return page

    def run_file(self, run: str) -> str:
        return str(self.state / "runs" / f"{run}.json")

    def pending(self, run: str | None = None) -> dict[str, Any]:
        """The listing: printed without a run, read from the run file with one."""
        save = ["--save", self.run_file(run)] if run else []
        result = self.run_tool("pending", *save)

        self.assertEqual(result.returncode, EXIT_SUCCESS, result.stderr)
        printed: dict[str, Any] = json.loads(result.stdout)
        listing: dict[str, Any] = json.loads(Path(self.run_file(run)).read_text(encoding=ENCODING)) if run else printed
        return listing

    def mark(self, run: str, judged: int | None = None) -> subprocess.CompletedProcess[str]:
        listing = json.loads(Path(self.run_file(run)).read_text(encoding=ENCODING))
        count = len(listing[ITEMS]) if judged is None else judged

        return self.run_tool("mark", self.run_file(run), "--judged", str(count))

    def report(self, run: str) -> dict[str, Any]:
        listing = self.pending(run)
        marked = self.mark(run)

        self.assertEqual(marked.returncode, EXIT_SUCCESS, marked.stderr)
        return listing

    def leads(self, listing: dict[str, Any]) -> list[str]:
        return [item[LEAD] for item in listing[ITEMS]]


class DailyDecisionsTest(DailyDecisionsCase):
    def test_first_run_lists_only_recent_items_and_mark_empties_the_list(self) -> None:
        self.write("p/old.md", "## 먼저 정한 것\n\n- **옛 결정**: 오래됨\n", OLD_SECONDS)
        self.write("p/new.md", NEW_DECISION)

        self.assertEqual(self.leads(self.report("run-1")), ["새 결정"])
        self.assertEqual(self.pending()[ITEMS], [])

    def test_late_file_with_an_old_time_is_listed_after_the_first_run(self) -> None:
        self.report("run-1")
        self.write("p/late.md", "## 먼저 정한 것\n\n- **늦게 온 결정**: 다른 컴퓨터\n", OLD_SECONDS)

        self.assertEqual(self.leads(self.pending()), ["늦게 온 결정"])

    def test_decision_row_state_change_is_listed_as_changed_with_the_earlier_excerpt(self) -> None:
        row = '| {date} | "그렇게 해줘"(12-07) | 설정 탭 | {state} | 저장소 |\n'

        self.write(
            "p/INDEX.md", "## 결정\n\n" + DECISION_HEADER + row.format(date=TODAY_TEXT, state=f"맡김 {TODAY_TEXT}")
        )
        self.report("run-1")
        self.write(
            "p/INDEX.md", "## 결정\n\n" + DECISION_HEADER + row.format(date=TODAY_TEXT, state=f"끝남 {TODAY_TEXT}")
        )
        items = self.pending()[ITEMS]

        self.assertEqual([item[STATUS] for item in items], ["changed"])
        self.assertIn("맡김", items[0]["previous_excerpt"])
        self.assertIn("끝남", items[0]["state"])

    def test_rows_sharing_a_quote_start_get_their_own_ids(self) -> None:
        quote = (
            '"모두 예로 해주는데 노트북 원인은 안찾아도 될거 같애 자주 재발하면 그떄 확인해보자 길게 더 이어지는 말"'
        )
        rows = "".join(f"| {TODAY_TEXT} | {quote}; {number}번 | 탭 | 정함 {TODAY_TEXT} | 곳 |\n" for number in range(4))

        self.write("p/INDEX.md", "## 결정\n\n" + DECISION_HEADER + rows)
        first = self.report("run-1")

        self.assertEqual(len({item["item_id"] for item in first[ITEMS]}), 4)
        self.assertEqual(self.pending()[ITEMS], [])

    def test_plan_renamed_when_done_keeps_its_items(self) -> None:
        path = self.write("p/plans/plan-x.md", "## 먼저 정한 것\n\n- **고른 길**: 까닭\n")

        self.report("run-1")
        path.rename(path.with_name("plan-x.done.md"))
        self.assertEqual(self.pending()[ITEMS], [])

    def test_label_quote_and_callout_forms_are_read_and_mentions_are_not(self) -> None:
        text = (
            "# 보고\n\n**먼저 정한 것:**\n\n- **꼬리표 결정**: 하나\n- **둘째 결정**: 둘\n\n다음 문단.\n\n"
            "> **먼저 정한 것:** 인용 안 결정입니다.\n\n"
            "> [!note]- 먼저 정한 것\n> 알림 상자 결정입니다.\n\n"
            "먼저 정한 것 절에 적었듯이 이 문장은 결정이 아닙니다.\n\n"
            f"{CODE_FENCE}\n## 먼저 정한 것\n- **코드 안**: 아님\n{CODE_FENCE}\n"
        )

        self.write("p/report.md", text)
        items = self.pending()[ITEMS]

        self.assertEqual(
            [item[LEAD] for item in items if item[KIND] == "decided-first"],
            ["꼬리표 결정", "둘째 결정", "인용 안 결정입니다.", "알림 상자 결정입니다."],
        )
        self.assertEqual([item[LINE] for item in items if item[KIND] == "mention"], [15])

    def test_superseded_versions_are_left_out(self) -> None:
        text = (
            "# 계획\n\n## v2 — 2026-12-07 | REVIEWED\n\n### 먼저 정한 것\n\n- **지금 판**: 둘\n\n"
            "## v1 — 2026-12-06 | SUPERSEDED\n\n### 먼저 정한 것\n\n- **옛 판**: 하나\n\n"
            "## 부록\n\n> [!note]- v0 — 2026-12-05 | SUPERSEDED\n> ## 먼저 정한 것\n> - **더 옛 판**: 영\n"
        )

        self.write("p/plans/plan-y.md", text)
        self.assertEqual(self.leads(self.pending()), ["지금 판"])

    def test_daily_report_summary_bullets_and_answers_are_listed(self) -> None:
        words = "이 버튼 이름은 그대로 두고 색만 바꿔줘 부탁해"
        row = f'| {TODAY_TEXT} | "{words}"(오늘) | 디자인 | 정함 {TODAY_TEXT} | 화면 |\n'
        answer = {
            "time": f"{TODAY_TEXT}T10:00:00+09:00",
            "target": "버튼 이름",
            "answer": words,
            "relation": "approve",
            "scope": "once",
            "source": "탭",
        }

        self.write(f"t/daily-reports/{TODAY_TEXT}/design.md", "# 디자인\n\n## 요약\n\n- **버튼 이름 정함**: 까닭\n")
        self.write("t/INDEX.md", "## 결정\n\n" + DECISION_HEADER + row)
        self.write(".question-log/decisions-mac.jsonl", json.dumps(answer, ensure_ascii=False) + "\n")
        items = {item[KIND]: item for item in self.pending()[ITEMS]}

        self.assertEqual(items["daily-report"][LEAD], "버튼 이름 정함")
        self.assertEqual(items["answer"]["same_as"], ["t/INDEX.md:5"])

    def test_summary_heading_with_more_words_and_a_report_without_one(self) -> None:
        self.write(
            f"t/daily-reports/{TODAY_TEXT}/design.md", "# 디자인\n\n## 요약 · 꼭 확인하실 것\n\n- **색 정함**: 까닭\n"
        )
        self.write(f"t/daily-reports/{TODAY_TEXT}/dev.md", "# 개발\n\n## 한 일\n\n- 고침\n")
        listing = self.pending()

        self.assertEqual(self.leads(listing), ["색 정함", "요약 없는 보고"])
        self.assertEqual(listing[ITEMS][1]["path"], f"t/daily-reports/{TODAY_TEXT}/dev.md")
        self.report("run-1")
        self.assertEqual(self.pending()[ITEMS], [])

    def test_bullet_label_numbered_items_and_headings_that_contain_the_words(self) -> None:
        text = (
            "# 보고\n\n- **근거:** 검토함\n- **먼저 정한 것:** 줄 꼬리표 결정\n  - 딸린 결정\n- **검토:** 한 번\n\n"
            "## 5. 먼저 정한 것\n\n1. **번호 결정**: 하나\n2. **둘째 번호**: 둘\n\n"
            "## 검토하며 먼저 정한 것\n\n앞 문단 결정입니다.\n\n- **뒤 글머리**: 셋\n"
        )

        self.write("p/report.md", text)
        self.assertEqual(
            self.leads(self.pending()),
            ["줄 꼬리표 결정", "딸린 결정", "번호 결정", "둘째 번호", "앞 문단 결정입니다.", "뒤 글머리"],
        )

    def test_a_quoted_label_ends_with_its_quote_and_keeps_its_own_text(self) -> None:
        self.write(
            "p/report.md", "# 보고\n\n> **먼저 정한 것:** 인용 안 결정입니다.\n\n- 다른 목록 하나\n- 다른 목록 둘\n"
        )

        self.assertEqual(self.leads(self.pending()), ["인용 안 결정입니다."])

    def test_a_line_naming_the_words_outside_any_section_is_listed_as_a_mention(self) -> None:
        self.write("p/report.md", "# 보고\n\n표에 적은 먼저 정한 것 셋을 따릅니다.\n")
        items = self.pending()[ITEMS]

        self.assertEqual([item[KIND] for item in items], ["mention"])

    def test_unreadable_files_and_rows_are_listed(self) -> None:
        (self.notes / "p").mkdir()
        (self.notes / "p" / "broken.md").write_bytes(b"\xff\xfe broken")
        self.write("p/INDEX.md", "## 결정\n\n" + DECISION_HEADER + f"| {TODAY_TEXT} | 말 | 탭 | 고민 중 | 곳 |\n")
        listing = self.pending()

        self.assertEqual(len(listing["unreadable_files"]), 1)
        self.assertEqual(len(listing["unreadable_rows"]), 1)

    def test_a_failed_start_leaves_no_lease(self) -> None:
        record = self.state / "reported.json"

        self.write("p/new.md", NEW_DECISION)
        self.report("run-1")
        record.write_text("{broken", encoding=ENCODING)
        self.assertEqual(self.run_tool("pending", "--save", self.run_file("run-2")).returncode, EXIT_RECORD_FAILURE)
        record.unlink()
        self.pending("run-3")
        self.assertEqual(self.mark("run-3").returncode, EXIT_SUCCESS)
        self.assertEqual(self.run_tool("pending", "--save", self.run_file("run-3")).returncode, EXIT_RECORD_FAILURE)
        self.assertEqual(self.pending("run-4")[ITEMS], [])

    def test_an_expired_lease_does_not_block_a_new_run(self) -> None:
        expired = (datetime.datetime.now().astimezone() - datetime.timedelta(hours=1)).isoformat()
        lease = {"run": "old-run", "started": expired, "expires": expired}

        self.state.mkdir(parents=True)
        (self.state / "run-lease.json").write_text(json.dumps(lease), encoding=ENCODING)
        self.assertEqual(self.pending("run-1")[ITEMS], [])

    def test_mark_without_a_record_records_nothing(self) -> None:
        self.pending("run-1")
        (self.state / "reported.json").unlink()

        self.assertEqual(self.mark("run-1").returncode, EXIT_RECORD_FAILURE)
        self.assertFalse((self.state / "reported.json").exists())

    def test_mark_removes_run_files_older_than_thirty_days(self) -> None:
        old_run = self.state / "runs" / "old.json"

        self.pending("run-1")
        old_run.write_text("{}", encoding=ENCODING)
        os.utime(old_run, (time.time() - 31 * 24 * 60 * 60,) * 2)
        self.assertEqual(self.mark("run-1").returncode, EXIT_SUCCESS)
        self.assertFalse(old_run.exists())
        self.assertTrue(Path(self.run_file("run-1")).exists())

    def test_exists_exit_codes(self) -> None:
        self.assertEqual(self.run_tool("exists").returncode, EXIT_NOTHING)
        self.write("p/new.md", NEW_DECISION)
        self.assertEqual(self.run_tool("exists").returncode, EXIT_SUCCESS)
        self.report("run-1")
        self.assertEqual(self.run_tool("exists").returncode, EXIT_NOTHING)
        (self.state / "reported.json").write_text("{broken", encoding=ENCODING)
        self.assertEqual(self.run_tool("exists").returncode, EXIT_SUCCESS)
        self.assertIn("failed", (self.state / "last-check.json").read_text(encoding=ENCODING))

    def test_a_second_run_waits_for_the_first_runs_lease(self) -> None:
        self.write("p/new.md", NEW_DECISION)
        self.pending("run-1")
        self.assertEqual(self.run_tool("pending", "--save", self.run_file("run-2")).returncode, EXIT_LEASE_HELD)
        self.assertEqual(self.mark("run-1").returncode, EXIT_SUCCESS)
        self.assertEqual(self.pending("run-3")[ITEMS], [])
        self.assertTrue((self.notes / "daily-decisions" / ".reported-mirror.json").exists())

    def test_a_broken_record_is_neither_read_nor_overwritten(self) -> None:
        record = self.state / "reported.json"

        self.write("p/new.md", NEW_DECISION)
        self.pending("run-1")
        record.write_text("{broken", encoding=ENCODING)
        self.assertEqual(self.run_tool("pending").returncode, EXIT_RECORD_FAILURE)
        self.assertEqual(self.mark("run-1").returncode, EXIT_RECORD_FAILURE)
        self.assertEqual(record.read_text(encoding=ENCODING), "{broken")

    def test_first_record_counts_items_before_the_floor_as_reported(self) -> None:
        module = load_module()
        now = datetime.datetime.now().astimezone()
        new_status = module.ItemStatus.NEW
        kind = module.ItemKind.DECIDED_FIRST
        old = module.Item("old", "f-old", new_status, kind, "p", "p/a.md", 1, "", "옛", "옛", OLD_DATE_TEXT)
        new = module.Item("new", "f-new", new_status, kind, "p", "p/a.md", 2, "", "새", "새", TODAY_TEXT)
        record = module.make_first_record((old, new), (now - datetime.timedelta(days=1)).date(), now.date())

        self.assertEqual(list(record.items), ["old"])
        self.assertEqual([item.item_id for item in module.select_pending((old, new), record)], ["new"])

    def test_baseline_counts_only_items_before_its_floor_and_runs_once(self) -> None:
        floor = (TODAY - datetime.timedelta(days=5)).isoformat()

        self.write("p/old.md", "## 먼저 정한 것\n\n- **옛 결정**: 오래됨\n", OLD_SECONDS)
        self.write("p/mid.md", "## 먼저 정한 것\n\n- **사흘 전 결정**: 늦은 예약\n", 3 * 24 * 60 * 60)
        self.assertEqual(self.run_tool("baseline", "--floor", floor).returncode, EXIT_SUCCESS)
        self.assertEqual(self.leads(self.pending()), ["사흘 전 결정"])
        self.assertEqual(self.run_tool("exists").returncode, EXIT_SUCCESS)
        self.assertEqual(self.run_tool("baseline", "--floor", floor).returncode, EXIT_RECORD_FAILURE)

    def test_a_saved_run_prints_a_summary_and_show_prints_numbered_slices(self) -> None:
        self.write("p/a.md", "## 먼저 정한 것\n\n- **하나**: 1\n- **둘**: 2\n- **셋**: 3\n")
        result = self.run_tool("pending", "--save", self.run_file("run-1"))
        summary = json.loads(result.stdout)
        page = self.run_show("run-1", "--start", "2", "--count", "1")

        self.assertNotIn(ITEMS, summary)
        self.assertEqual(summary["item_count"], 3)
        self.assertEqual(summary["item_counts"], {"p": {"decided-first": 3}})
        self.assertEqual((page["total"], page["start"], page["end"]), (3, 2, 2))
        self.assertEqual([(item["number"], item[LEAD]) for item in page[ITEMS]], [(2, "둘")])

    def test_mark_records_nothing_unless_every_item_was_judged(self) -> None:
        self.write("p/a.md", "## 먼저 정한 것\n\n- **하나**: 1\n- **둘**: 2\n")
        self.pending("run-1")

        self.assertEqual(self.mark("run-1", judged=1).returncode, EXIT_RECORD_FAILURE)
        self.assertEqual(len(self.pending()[ITEMS]), 2)
        self.assertEqual(self.mark("run-1").returncode, EXIT_SUCCESS)
        self.assertEqual(self.pending()[ITEMS], [])

    def test_a_trial_record_writes_no_reading_copy_into_the_notes(self) -> None:
        trial = self.root / "trial"

        self.write("p/new.md", NEW_DECISION)
        self.assertEqual(self.run_tool("pending", "--save", str(trial / "runs" / "r.json"), state=trial).returncode, 0)
        marked = self.run_tool("mark", str(trial / "runs" / "r.json"), "--judged", "1", state=trial)

        self.assertEqual(marked.returncode, EXIT_SUCCESS, marked.stderr)
        self.assertFalse((self.notes / "daily-decisions" / ".reported-mirror.json").exists())

    def test_a_failed_reading_copy_keeps_the_mark_and_ends_the_lease(self) -> None:
        (self.notes / "daily-decisions" / ".reported-mirror.json").mkdir()
        self.write("p/new.md", NEW_DECISION)
        self.pending("run-1")
        marked = self.mark("run-1")

        self.assertEqual(marked.returncode, EXIT_SUCCESS, marked.stderr)
        self.assertIn("reading copy", marked.stderr)
        self.assertEqual(self.pending("run-2")[ITEMS], [])

    def test_exists_starts_a_run_when_rows_become_unreadable_and_keeps_its_checks(self) -> None:
        self.report("run-1")
        self.assertEqual(self.run_tool("exists").returncode, EXIT_NOTHING)
        self.write("p/INDEX.md", "## 결정\n\n" + DECISION_HEADER + f"| {TODAY_TEXT} | 말 | 탭 | 고민 중 | 곳 |\n")
        self.assertEqual(self.run_tool("exists").returncode, EXIT_SUCCESS)
        self.assertEqual(self.run_tool("exists").returncode, EXIT_NOTHING)
        self.assertEqual(
            [check["result"] for check in self.pending()["recent_checks"]],
            ["nothing", "items", "nothing"],
        )

    def test_a_moved_file_is_not_reported_again(self) -> None:
        path = self.write("p/a.md", NEW_DECISION)

        self.report("run-1")
        (self.notes / "p" / "archive").mkdir()
        path.rename(self.notes / "p" / "archive" / "a.md")
        self.assertEqual(self.pending()[ITEMS], [])

    def test_blocks_sharing_a_lead_are_both_listed(self) -> None:
        text = "## 먼저 정한 것\n\n- **같은 머리**: 첫째\n\n## 다른 절 먼저 정한 것\n\n- **같은 머리**: 둘째\n"

        self.write("p/a.md", text)
        self.assertEqual(len(self.pending()[ITEMS]), 2)

    def test_a_confirmed_master_decision_keeps_its_id(self) -> None:
        row = "| {date} | {words} | 개발 | {state} | 앱 |\n"
        words = "카카오톡 안 브라우저에서 Google 단추는 두고 다른 브라우저 안내"
        marked = f"마스터 결정(사용자 확인 전, {TODAY_TEXT}): {words}"

        self.write(
            "p/INDEX.md",
            "## 결정\n\n" + DECISION_HEADER + row.format(date=TODAY_TEXT, words=marked, state=f"맡김 {TODAY_TEXT}"),
        )
        self.report("run-1")
        self.write(
            "p/INDEX.md",
            "## 결정\n\n" + DECISION_HEADER + row.format(date=TODAY_TEXT, words=words, state=f"받음 {TODAY_TEXT}"),
        )
        self.assertEqual([item[STATUS] for item in self.pending()[ITEMS]], ["changed"])

    def test_an_answer_keeps_the_recorders_reading_apart_from_the_users_words(self) -> None:
        answer = {
            "time": f"{TODAY_TEXT}T10:00:00+09:00",
            "target": "보고 형태",
            "answer": "응 그렇게 해줘",
            "relation": "approve",
            "scope": "way-of-working",
            "conditions": "노트에만",
            "reading": "노트와 알림 둘 다로 읽음",
            "source": "탭",
        }

        self.write(".question-log/decisions-mac.jsonl", json.dumps(answer, ensure_ascii=False) + "\n")
        item = self.pending()[ITEMS][0]

        self.assertEqual(item["words"], "응 그렇게 해줘")
        self.assertEqual(item["reading"], "노트와 알림 둘 다로 읽음")
        self.assertIn("노트에만", item["excerpt"])
        self.assertNotIn("둘 다로", item["excerpt"])

    def test_excerpts_older_than_a_month_are_dropped_from_the_record(self) -> None:
        module = load_module()
        old = module.ReportedItem("지문", "옛 발췌", OLD_DATE_TEXT)
        recent = module.ReportedItem("지문", "새 발췌", TODAY_TEXT)
        oldest_kept = (TODAY - datetime.timedelta(days=5)).isoformat()

        self.assertEqual(module._drop_old_excerpt(old, oldest_kept).excerpt, "")
        self.assertEqual(module._drop_old_excerpt(recent, oldest_kept).excerpt, "새 발췌")


class MorningMailTest(DailyDecisionsCase):
    """The mail steps of the morning report: the precheck's no-decisions mail and the run's summary mail."""

    def setUp(self) -> None:
        super().setUp()
        self.module = load_module()
        self.mail = sys.modules["decision_mail"]
        self.note = f"{TODAY_TEXT}.md"

    def write_key(self, address: str) -> None:
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / self.mail.SECRET_FILE_NAME).write_text(
            json.dumps({"webhook_secret": address, "secret": "s" * 43}),
            encoding=ENCODING,
        )

    def write_summary(
        self,
        name: str = "run-1",
        project: str = "p",
        note: str | None = None,
        state: Path | None = None,
    ) -> str:
        summary = (state or self.state) / "runs" / f"{name}.mail.json"
        entry = {"project": project, "items": [1], "title": "새 결정", "decided_for_you": True, "first_look": None}

        summary.write_text(json.dumps({"note": note or self.note, "decisions": [entry]}), encoding=ENCODING)
        return str(summary)

    def start_web_app(self) -> FakeWebApp:
        app = FakeWebApp()

        self.addCleanup(app.close)
        allow_local_web_app(self, self.mail)
        self.mail.enroll_secret(self.state, app.address)
        return app

    def run_in_process(self, *arguments: str) -> int:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            exit_code: int = self.module.main([*arguments, "--notes", str(self.notes), "--state-dir", str(self.state)])

        return exit_code

    def test_precheck_without_mail_setup_skips_and_sends_nothing(self) -> None:
        self.report("run-1")

        self.assertEqual(self.run_tool("precheck").returncode, EXIT_NOTHING)
        self.assertEqual(self.pending()["recent_mails"], [])

    def test_precheck_opens_the_run_when_the_no_decisions_mail_fails(self) -> None:
        self.report("run-1")
        self.write_key("https://example.com/macros/s/x/exec")

        self.assertEqual(self.run_tool("precheck").returncode, EXIT_SUCCESS)
        self.assertEqual(self.pending()["recent_mails"][-1]["result"], "failed: not-web-app-address")

    def test_precheck_sends_one_no_decisions_mail_a_day(self) -> None:
        self.report("run-1")
        app = self.start_web_app()

        self.assertEqual(self.run_in_process("precheck"), EXIT_NOTHING)
        self.assertEqual(self.run_in_process("precheck"), EXIT_NOTHING)
        self.assertEqual([request["action"] for request in app.requests], ["enroll", "send"])
        self.assertTrue(app.requests[-1]["subject"].endswith("새 결정 없음"))

    def test_report_mail_needs_files_of_this_run_and_a_matching_summary(self) -> None:
        """A state folder of its own, since the default one, which the tests share with the tool, mails only the
        default notes."""
        trial = self.root / "trial"
        saved = str(trial / "runs" / "run-1.json")
        outside = self.root / "summary.json"

        self.write("p/new.md", NEW_DECISION)
        self.assertEqual(self.run_tool("pending", "--save", saved, state=trial).returncode, EXIT_SUCCESS)
        self.write(f"daily-decisions/{self.note}", "# 아침 결정 보고\n")
        outside.write_text("{}", encoding=ENCODING)
        cases = [
            (["--summary", str(outside), "--saved", saved], EXIT_SUMMARY_REJECTED),
            (
                ["--summary", self.write_summary("other", project="q", state=trial), "--saved", saved],
                EXIT_SUMMARY_REJECTED,
            ),
            (
                ["--summary", self.write_summary("missing", note="2026-01-01.md", state=trial), "--saved", saved],
                EXIT_SUMMARY_REJECTED,
            ),
            (["--summary", self.write_summary(state=trial), "--saved", saved], EXIT_MAIL_NOT_SET_UP),
        ]
        for arguments, expected in cases:
            with self.subTest(arguments=arguments):
                self.assertEqual(self.run_tool("mail", "report", *arguments, state=trial).returncode, expected)

    def test_the_default_state_folder_mails_only_the_default_notes(self) -> None:
        self.write("p/new.md", NEW_DECISION)
        self.pending("run-1")
        self.write(f"daily-decisions/{self.note}", "# 아침 결정 보고\n")
        result = self.run_tool("mail", "report", "--summary", self.write_summary(), "--saved", self.run_file("run-1"))

        self.assertEqual(result.returncode, EXIT_SUMMARY_REJECTED)
        self.assertIn("mails only notes from", result.stderr)

    def test_mail_setup_refuses_an_address_off_the_web_app_without_the_retry_hint(self) -> None:
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "mail-setup", "--notes", str(self.notes), "--state-dir", str(self.state)],
            input="https://example.com/macros/s/x/exec\n",
            capture_output=True,
            text=True,
            encoding=ENCODING,
            check=False,
        )

        self.assertEqual(result.returncode, EXIT_RECORD_FAILURE)
        self.assertIn("MailSetupError", result.stderr)
        self.assertNotIn("secret_sha256", result.stderr)

    def test_report_mail_goes_out_with_titles_only_where_the_settings_allow(self) -> None:
        self.write("p/new.md", NEW_DECISION)
        self.pending("run-1")
        self.write(f"daily-decisions/{self.note}", "# 아침 결정 보고\n")
        self.write(
            "daily-decisions/mail-settings.json", json.dumps({"projects": {"p": {"name": "피", "detail": "titles"}}})
        )
        app = self.start_web_app()
        arguments = ["--summary", self.write_summary(), "--saved", self.run_file("run-1")]

        self.assertEqual(self.run_in_process("mail", "report", *arguments), EXIT_SUCCESS)
        self.assertIn("- 새 결정", app.requests[-1]["body"])
        self.assertEqual(self.pending()["recent_mails"][-1]["kind"], "report")


class BriefTest(unittest.TestCase):
    def test_the_brief_never_closes_its_own_terminal(self) -> None:
        """A run that closed its terminal ended before Orca saw it finish, so Orca marked a delivered report failed."""
        brief = (SCRIPTS_DIRECTORY / "daily-decisions-brief.md").read_text(encoding=ENCODING).lower()

        self.assertNotIn("close the terminal", brief)
        self.assertNotIn("orca terminal close", brief)
        self.assertIn("leave this terminal open", brief)


if __name__ == "__main__":
    unittest.main()
