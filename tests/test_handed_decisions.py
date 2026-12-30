#!/usr/bin/env python3
"""Tests for scripts/handed_decisions.py: reading the decision and follow-up sections of a notes index and the once-a-day
record."""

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

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIRECTORY = REPOSITORY_ROOT / "scripts"
TODAY = datetime.date(2026, 12, 2)
HEADER = "| 정한 날 | 사용자 말과 날짜 | 맡은 세션 | 상태 | 하는 곳 |\n| --- | --- | --- | --- | --- |\n"
CHECKED_HEADER = (
    "| 정한 날 | 사용자 말과 날짜 | 맡은 세션 | 상태 | 하는 곳 | 다음 확인일 |\n| --- | --- | --- | --- | --- | --- |\n"
)
SESSION = "0a1b2c3d-0000-4000-8000-000000000001"
GIT_VARIABLE_PREFIX = "GIT_"
ENCODING = "utf-8"
FIRST_ROW_LINE = 9
RECORD_DIRECTORY = "handed-decisions-notice"
EXPIRED_SECONDS = 15 * 24 * 60 * 60
HANDED_TWO_DAYS_AGO = "맡김 11-30"
ONE_ROW_TEXT = "holds 1 decision row"
FAILURE_TEXT = "could not finish"
FOLLOW_UP_ENGLISH_COLUMNS = (
    ("날짜", "Date"),
    ("할 일", "Step"),
    ("요청한 문서", "Requesting document"),
    ("승인 근거", "Approval"),
    ("맡은 세션", "Owner session"),
    ("상태", "State"),
    ("다음 확인일", "Next check date"),
)
FOLLOW_UP_HEADER = "| 날짜 | 할 일 | 요청한 문서 | 승인 근거 | 맡은 세션 | 상태 | 다음 확인일 |\n| --- | --- | --- | --- | --- | --- | --- |\n"


def load_module(name: str, path: Path) -> ModuleType:
    specification = importlib.util.spec_from_file_location(name, path)

    if specification and specification.loader:
        module = importlib.util.module_from_spec(specification)

        sys.path.insert(0, str(SCRIPTS_DIRECTORY))
        sys.modules[name] = module
        specification.loader.exec_module(module)
        return module
    else:
        raise ImportError(f"Cannot load {path}")


handed_decisions = load_module("handed_decisions", SCRIPTS_DIRECTORY / "handed_decisions.py")
hold_file_lock = load_module("integration_lock", SCRIPTS_DIRECTORY / "integration_lock.py").hold_file_lock


def make_expired(path: Path) -> None:
    expired_at = time.time() - EXPIRED_SECONDS

    os.utime(path, (expired_at, expired_at))


def list_git_free_environment() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if not name.startswith(GIT_VARIABLE_PREFIX)}


def make_index(*rows: str, heading: str = "## 결정", after: str = "") -> str:
    table = HEADER + "".join(row + "\n" for row in rows)

    return f"# 목록\n\n{heading}\n\n설명 한 줄.\n\n{table}{after}\n## 다음\n"


def make_row(state: str, owner: str = "깃 가지 정리", words: str = '"네"(11-29)') -> str:
    return f"| 11-29 | {words} | {owner} | {state} | 보고서 |"


def make_checked_index(*rows: str) -> str:
    return make_index(*rows).replace(HEADER, CHECKED_HEADER)


def make_checked_row(state: str, check: str = "2026-12-02", owner: str = "깃 가지 정리") -> str:
    return f"{make_row(state, owner=owner)} {check} |"


def make_follow_up_index(*rows: str) -> str:
    return f"# 목록\n\n## 후속 일\n\n{FOLLOW_UP_HEADER}" + "".join(row + "\n" for row in rows) + "\n## 다음\n"


def make_follow_up_row(
    state: str,
    check: str = "2026-12-08",
    step: str = "보관함 출처 등록",
    document: str = "계획서",
    owner: str = "보관함 세션",
) -> str:
    return f"| 11-29 | {step} | {document} | 사용자 결정 12-05 | {owner} | {state} | {check} |"


def read(text: str, today: datetime.date = TODAY) -> Any:
    return handed_decisions.read_handed_tables(text, today)


class DecisionTableTest(unittest.TestCase):
    def test_row_handed_on_two_days_ago_is_overdue(self) -> None:
        reading = read(make_index(make_row(HANDED_TWO_DAYS_AGO)))

        self.assertEqual([(row.line_number, row.owner) for row in reading.due_rows], [(9, "깃 가지 정리")])
        self.assertEqual(reading.unreadable_lines, ())

    def test_row_handed_on_yesterday_is_not_yet_overdue(self) -> None:
        self.assertEqual(read(make_index(make_row("맡김 12-01"))).due_rows, ())

    def test_done_and_decided_rows_are_quiet_and_received_ones_without_a_check_column_are_listed(self) -> None:
        reading = read(make_index(make_row("받음 11-20"), make_row("끝남 11-20"), make_row("정함 11-20")))

        self.assertEqual((reading.due_rows, reading.unreadable_lines, reading.unchecked_lines), ((), (), (9,)))

    def test_received_decision_is_due_from_its_check_date(self) -> None:
        rows = [
            make_checked_row("받음 11-30", check="2026-12-02", owner="오늘"),
            make_checked_row("받음 11-30", check="2026-12-01", owner="어제"),
            make_checked_row("받음 11-30", check="2026-12-03", owner="내일"),
        ]
        reading = read(make_checked_index(*rows))

        self.assertEqual([row.owner for row in reading.due_rows], ["오늘", "어제"])
        self.assertEqual(reading.due_rows[0].check_on, datetime.date(2026, 12, 2))
        self.assertEqual((reading.unreadable_lines, reading.unchecked_lines), ((), ()))

    def test_received_decision_without_a_readable_check_date_is_unreadable_and_no_decision_item(self) -> None:
        text = make_checked_index(
            make_checked_row("받음 11-30", check=""),
            make_checked_row("받음 11-30", check="곧"),
            make_checked_row("받음 11-30", check="12-01"),
        )
        decisions = handed_decisions.list_decision_rows(text, TODAY)

        self.assertEqual([line for line, _ in read(text).unreadable_lines], [9, 10, 11])
        self.assertEqual(decisions.rows, ())
        self.assertEqual([line for line, _ in decisions.unreadable_lines], [9, 10, 11])

    def test_check_date_of_a_decision_row_not_received_is_not_required(self) -> None:
        rows = [
            make_checked_row("끝남 11-20", check="—"),
            make_checked_row("정함 11-20", check="곧"),
            make_checked_row(HANDED_TWO_DAYS_AGO, check=""),
        ]
        reading = read(make_checked_index(*rows))

        self.assertEqual([row.state_word for row in reading.due_rows], ["맡김"])
        self.assertEqual(len(handed_decisions.list_decision_rows(make_checked_index(*rows), TODAY).rows), 3)
        self.assertEqual((reading.unreadable_lines, reading.unchecked_lines), ((), ()))

    def test_received_decision_without_a_check_column_stays_a_decision_item(self) -> None:
        decisions = handed_decisions.list_decision_rows(make_index(make_row("받음 11-20")), TODAY)

        self.assertEqual(([row.line_number for row in decisions.rows], decisions.unreadable_lines), ([9], ()))

    def test_decision_table_with_two_check_columns_is_unreadable(self) -> None:
        text = make_checked_index(make_checked_row("받음 11-30")).replace(
            "| 다음 확인일 |\n| --- |", "| 다음 확인일 | Next check date |\n| --- | --- |"
        )
        doubled = text.replace("| 2026-12-02 |", "| 2026-12-02 | 2026-12-02 |")
        reading = read(doubled)

        self.assertEqual([line for line, _ in reading.unreadable_lines], [7])
        self.assertEqual((reading.due_rows, reading.unchecked_lines), ((), ()))
        self.assertEqual(handed_decisions.list_decision_rows(doubled, TODAY).rows, ())

    def test_received_decision_with_a_check_date_stays_a_decision_item(self) -> None:
        decisions = handed_decisions.list_decision_rows(make_checked_index(make_checked_row("받음 11-30")), TODAY)

        self.assertEqual(([row.state_word for row in decisions.rows], decisions.unreadable_lines), (["받음"], ()))

    def test_freshly_handed_decision_with_a_past_check_date_is_not_due(self) -> None:
        reading = read(make_checked_index(make_checked_row("맡김 12-01", check="2026-12-01")))

        self.assertEqual((reading.due_rows, reading.unreadable_lines), ((), ()))

    def test_received_decision_with_an_impossible_check_date_is_unreadable(self) -> None:
        reading = read(make_checked_index(make_checked_row("받음 11-30", check="2026-02-30")))

        self.assertEqual([line for line, _ in reading.unreadable_lines], [9])

    def test_english_decision_table_without_a_check_column_lists_its_received_rows(self) -> None:
        text = make_index(make_row("received 2026-11-30"), heading="## Decisions")
        english = text.replace("상태", "State").replace("맡은 세션", "Owner session")
        reading = read(english.replace("사용자 말과 날짜", "User's words with their date"))

        self.assertEqual((reading.due_rows, reading.unchecked_lines), ((), (9,)))

    def test_checked_and_unchecked_decision_tables_in_one_index_are_read_apart(self) -> None:
        checked = make_checked_index(make_checked_row("받음 11-30")).removeprefix("# 목록\n\n")
        text = make_index(make_row("받음 11-20"), after="\n" + checked.replace("\n## 다음\n", ""))
        reading = read(text)

        self.assertEqual(([row.line_number for row in reading.due_rows], reading.unchecked_lines), ([17], (9,)))

    def test_english_decision_table_reads_its_check_date(self) -> None:
        text = make_checked_index(make_checked_row("received 2026-11-30")).replace("## 결정", "## Decisions")
        english = (
            text.replace("상태", "State")
            .replace("맡은 세션", "Owner session")
            .replace("다음 확인일", "Next check date")
        )
        reading = read(english.replace("사용자 말과 날짜", "User's words with their date"))

        self.assertEqual([row.check_on for row in reading.due_rows], [datetime.date(2026, 12, 2)])

    def test_received_decision_check_date_across_a_year_end(self) -> None:
        text = make_checked_index(make_checked_row("받음 2026-12-30", check="2027-01-02"))

        self.assertEqual(read(text, datetime.date(2026, 12, 31)).due_rows, ())
        self.assertEqual(len(read(text, datetime.date(2027, 1, 2)).due_rows), 1)

    def test_received_decision_after_a_blank_line_is_unreadable(self) -> None:
        text = make_index(make_row("끝남 11-20"), after="\n" + make_row("받음 11-30") + "\n")

        self.assertEqual(([line for line, _ in read(text).unreadable_lines], read(text).unchecked_lines), ([11], ()))

    def test_english_state_words_and_a_full_date_are_read(self) -> None:
        text = make_index(make_row("handed on 2026-11-28"), heading="## Decisions")
        english = text.replace("상태", "State").replace("맡은 세션", "Owner session")
        reading = read(english.replace("사용자 말과 날짜", "User's words with their date"))

        self.assertEqual(len(reading.due_rows), 1)

    def test_columns_are_found_by_name_in_any_order(self) -> None:
        text = "## 결정\n\n| 상태 | 맡은 세션 | 사용자 말과 날짜 |\n| --- | --- | --- |\n| 맡김 11-30 | 갑 | 을 |\n"

        self.assertEqual([row.owner for row in read(text).due_rows], ["갑"])

    def test_day_without_a_year_is_last_year_when_this_year_is_more_than_a_month_ahead(self) -> None:
        reading = read(make_index(make_row("맡김 12-31")), datetime.date(2027, 1, 2))

        self.assertEqual(reading.due_rows[0].state_on, datetime.date(2026, 12, 31))

    def test_dates_ahead_of_today_or_with_extra_digits_are_unreadable(self) -> None:
        rows = [
            make_row("맡김 12-03"),
            make_row("맡김 2027-01-01"),
            make_row("맡김 11-30-2026"),
            make_row("맡김 02-30"),
        ]

        self.assertEqual([line for line, _ in read(make_index(*rows)).unreadable_lines], [9, 10, 11, 12])

    def test_state_that_is_not_a_word_and_a_date_is_named_by_its_line(self) -> None:
        rows = [make_row("맡김"), make_row("보류 11-20"), make_row(HANDED_TWO_DAYS_AGO)]
        reading = read(make_index(*rows))

        self.assertEqual([line for line, _ in reading.unreadable_lines], [9, 10])
        self.assertEqual([row.line_number for row in reading.due_rows], [11])

    def test_row_with_a_missing_or_extra_cell_is_unreadable(self) -> None:
        reading = read(make_index("| 11-29 | 네 | 갑 | 맡김 11-30 |", make_row(HANDED_TWO_DAYS_AGO) + " 더 |"))

        self.assertEqual([line for line, _ in reading.unreadable_lines], [9, 10])

    def test_rows_after_a_blank_line_or_without_a_leading_pipe_are_unreadable(self) -> None:
        after = "\n" + make_row(HANDED_TWO_DAYS_AGO) + "\n11-29 | 네 | 갑 | 맡김 11-30 | 보고서 |\n"
        reading = read(make_index(make_row("받음 11-30"), after=after))

        self.assertEqual([line for line, _ in reading.unreadable_lines], [11, 12])

    def test_every_table_and_every_decision_section_is_read(self) -> None:
        text = (
            make_index(after="\n" + HEADER + make_row(HANDED_TWO_DAYS_AGO) + "\n")
            + "\n## 결정\n\n"
            + HEADER
            + make_row("맡김 11-29")
        )

        self.assertEqual(len(read(text).due_rows), 2)

    def test_table_inside_a_code_fence_is_left_out(self) -> None:
        fence = "\x60" * 3
        text = f"## 결정\n\n{fence}\n{HEADER}{make_row('맡김 11-20')}\n{fence}\n\n{HEADER}{make_row('맡김 11-30')}\n"
        reading = read(text)

        self.assertEqual([row.owner for row in reading.due_rows], ["깃 가지 정리"])
        self.assertEqual(reading.due_rows[0].state_on, datetime.date(2026, 11, 30))

    def test_prose_that_names_the_state_word_is_not_a_row(self) -> None:
        reading = read(make_index(make_row("받음 11-30"), after="\n상태는 정함, 맡김, 받음, 끝남 순서입니다.\n"))

        self.assertEqual(reading.unreadable_lines, ())

    def test_table_with_a_renamed_required_column_is_named_and_counts_as_missing(self) -> None:
        reading = read(make_index(make_row(HANDED_TWO_DAYS_AGO)).replace("맡은 세션", "담당자"))

        self.assertTrue(reading.is_table_missing)
        self.assertEqual([line for line, _ in reading.unreadable_lines], [7])

    def test_renamed_heading_with_the_handed_word_left_is_a_missing_table(self) -> None:
        self.assertTrue(read(make_index(make_row(HANDED_TWO_DAYS_AGO), heading="## 결정들")).is_table_missing)

    def test_index_without_a_decision_table_or_the_handed_word_is_quiet(self) -> None:
        reading = read("# 목록\n\n| 날짜 | 파일 |\n| --- | --- |\n")

        self.assertEqual(reading, handed_decisions.HandedTablesReading((), (), False, ()))

    def test_table_in_a_longer_fence_holding_a_shorter_one_is_left_out(self) -> None:
        outer = "\x60" * 4
        inner = "\x60" * 3
        text = f"## 결정\n\n{outer}\n{inner}\n{HEADER}{make_row('맡김 11-20')}\n{inner}\n{outer}\n"

        self.assertEqual(read(text), handed_decisions.HandedTablesReading((), (), False, ()))

    def test_table_in_indented_code_is_left_out(self) -> None:
        indented = "".join(f"    {line}\n" for line in (HEADER + make_row("맡김 11-20")).splitlines())

        self.assertEqual(read(f"## 결정\n\n{indented}"), handed_decisions.HandedTablesReading((), (), False, ()))

    def test_handed_word_only_inside_code_is_not_a_missing_table(self) -> None:
        fence = "\x60" * 3

        self.assertFalse(read(f"# 목록\n\n{fence}\n상태: 맡김 11-30\n{fence}\n").is_table_missing)

    def test_decision_heading_inside_another_reads_its_table_once(self) -> None:
        reading = read(make_index(make_row(HANDED_TWO_DAYS_AGO), heading="## 결정\n\n### Decisions"))

        self.assertEqual([row.line_number for row in reading.due_rows], [11])

    def test_escaped_pipe_stays_inside_its_cell(self) -> None:
        reading = read(make_index(make_row(HANDED_TWO_DAYS_AGO, words=r"a \| b")))

        self.assertEqual(reading.due_rows[0].words, r"a \| b")

    def test_second_brain_words_column_name_is_read(self) -> None:
        reading = read(make_index(make_row(HANDED_TWO_DAYS_AGO)).replace("사용자 말과 날짜", "사용자 말(날짜)"))

        self.assertEqual((len(reading.due_rows), reading.unreadable_lines, reading.is_table_missing), (1, (), False))


class DecisionRowListTest(unittest.TestCase):
    def test_rows_of_every_state_are_listed_with_their_cells(self) -> None:
        text = make_index(make_row("끝남 11-30"), make_row(HANDED_TWO_DAYS_AGO, owner="설정 탭"))
        rows = handed_decisions.list_decision_rows(text, TODAY).rows

        self.assertEqual(
            [(row.line_number, row.owner, row.state_word) for row in rows],
            [(9, "깃 가지 정리", "끝남"), (10, "설정 탭", "맡김")],
        )
        self.assertEqual(rows[0].decided, "11-29")
        self.assertEqual(rows[0].words, '"네"(11-29)')
        self.assertEqual(rows[0].state_on, datetime.date(2026, 11, 30))

    def test_unreadable_rows_are_returned_apart(self) -> None:
        reading = handed_decisions.list_decision_rows(make_index(make_row("고민 중")), TODAY)

        self.assertEqual(reading.rows, ())
        self.assertEqual([line for line, _ in reading.unreadable_lines], [FIRST_ROW_LINE])

    def test_headings_and_code_lines(self) -> None:
        text = "# 하나\n\n## 둘\n\n\x60\x60\x60\n## 코드 안\n\x60\x60\x60\n"
        headings = handed_decisions.list_markdown_headings(text)

        self.assertEqual(
            [(heading.line_number, heading.level, heading.title) for heading in headings],
            [(1, 1, "하나"), (3, 2, "둘")],
        )
        self.assertEqual(handed_decisions.list_code_line_numbers(text), frozenset({5, 6, 7}))


class FollowUpTableTest(unittest.TestCase):
    def test_follow_up_handed_on_two_days_ago_is_due(self) -> None:
        reading = read(make_follow_up_index(make_follow_up_row(HANDED_TWO_DAYS_AGO, check="")))

        self.assertEqual([(row.kind, row.words) for row in reading.due_rows], [("follow-up", "보관함 출처 등록")])
        self.assertEqual(reading.unreadable_lines, ())

    def test_received_follow_up_is_due_from_its_check_date(self) -> None:
        rows = [
            make_follow_up_row("받음 11-30", check="2026-12-02"),
            make_follow_up_row("받음 11-30", check="2026-12-01"),
            make_follow_up_row("받음 11-30", check="2026-12-03"),
        ]

        self.assertEqual([row.line_number for row in read(make_follow_up_index(*rows)).due_rows], [7, 8])

    def test_received_follow_up_without_a_readable_check_date_is_unreadable(self) -> None:
        rows = [
            make_follow_up_row("받음 11-30", check=""),
            make_follow_up_row("받음 11-30", check="곧"),
            make_follow_up_row("받음 11-30", check="12-01"),
        ]

        self.assertEqual([line for line, _ in read(make_follow_up_index(*rows)).unreadable_lines], [7, 8, 9])

    def test_done_or_freshly_handed_follow_up_is_quiet_without_a_check_date(self) -> None:
        rows = [make_follow_up_row("끝남 11-20", check="—"), make_follow_up_row("맡김 12-01", check="")]

        self.assertEqual(read(make_follow_up_index(*rows)), handed_decisions.HandedTablesReading((), (), False, ()))

    def test_english_follow_up_table_is_read(self) -> None:
        rows = [make_follow_up_row("received 2026-11-30", check="2026-12-02")]
        english = make_follow_up_index(*rows).replace("## 후속 일", "## Follow-ups")

        for korean, name in FOLLOW_UP_ENGLISH_COLUMNS:
            english = english.replace(korean, name)
        self.assertEqual(read(english).due_rows[0].check_on, datetime.date(2026, 12, 2))

    def test_follow_up_without_owner_or_step_or_with_a_decision_state_is_unreadable(self) -> None:
        rows = [
            make_follow_up_row(HANDED_TWO_DAYS_AGO, owner=""),
            make_follow_up_row(HANDED_TWO_DAYS_AGO, step=""),
            make_follow_up_row("정함 11-30"),
        ]

        self.assertEqual([line for line, _ in read(make_follow_up_index(*rows)).unreadable_lines], [7, 8, 9])

    def test_received_follow_up_after_a_blank_line_is_unreadable(self) -> None:
        text = make_follow_up_index(make_follow_up_row("끝남 11-30")).replace(
            "\n\n## 다음", "\n\n" + make_follow_up_row("받음 11-30", check="2026-12-02") + "\n\n## 다음"
        )

        self.assertEqual([line for line, _ in read(text).unreadable_lines], [9])

    def test_received_row_under_a_renamed_heading_is_unreadable(self) -> None:
        text = make_follow_up_index(make_follow_up_row("받음 11-30", check="2026-12-02")).replace(
            "## 후속 일", "## 후속 작업"
        )
        reading = read(make_index(make_row("끝남 11-30")) + "\n" + text)

        self.assertEqual([line[1].split("|")[-2].strip() for line in reading.unreadable_lines], ["2026-12-02"])

    def test_follow_up_table_with_an_extra_column_is_named(self) -> None:
        text = make_follow_up_index(make_follow_up_row(HANDED_TWO_DAYS_AGO) + " 메모 |")
        text = text.replace("다음 확인일 |\n| --- |", "다음 확인일 | 비고 |\n| --- | --- |")

        self.assertEqual([line for line, _ in read(text).unreadable_lines], [5])

    def test_check_date_not_written_as_year_month_day_is_unreadable(self) -> None:
        rows = [
            make_follow_up_row("받음 11-30", check="2026-1-5"),
            make_follow_up_row("받음 11-30", check="2026-12-01 (예정)"),
        ]

        self.assertEqual([line for line, _ in read(make_follow_up_index(*rows)).unreadable_lines], [7, 8])

    def test_words_that_only_contain_a_state_word_are_not_rows(self) -> None:
        text = make_follow_up_index(make_follow_up_row("끝남 11-30")).replace(
            "\n\n## 다음", "\n\nabandoned | x\nsome | text done here\n\n## 다음"
        )

        self.assertEqual(read(text).unreadable_lines, ())

    def test_rows_that_differ_only_in_their_requesting_document_have_their_own_keys(self) -> None:
        rows = [make_follow_up_row(HANDED_TWO_DAYS_AGO, document=f"보고서 {number}") for number in range(2)]
        keys = {row.key for row in read(make_follow_up_index(*rows)).due_rows}

        self.assertEqual(len(keys), 2)

    def test_follow_up_section_inside_a_decision_section_keeps_its_kind(self) -> None:
        follow_up = make_follow_up_index(make_follow_up_row("받음 11-30", check="2026-12-02")).replace(
            "## 후속 일", "### 후속 일"
        )
        text = make_index(make_row(HANDED_TWO_DAYS_AGO), after="\n" + follow_up.removeprefix("# 목록\n\n"))
        reading = read(text.replace("\n## 다음\n\n## 다음\n", "\n## 다음\n"))

        self.assertEqual(
            ([row.kind for row in reading.due_rows], reading.unreadable_lines), (["decision", "follow-up"], ())
        )

    def test_follow_up_table_without_its_check_column_is_named(self) -> None:
        text = make_follow_up_index(make_follow_up_row(HANDED_TWO_DAYS_AGO)).replace("다음 확인일", "확인")

        self.assertEqual([line for line, _ in read(text).unreadable_lines], [5])

    def test_decision_and_follow_up_rows_are_read_together(self) -> None:
        text = make_index(make_row(HANDED_TWO_DAYS_AGO)) + "\n" + make_follow_up_index(make_follow_up_row("받음 11-30"))

        self.assertEqual(
            [row.kind for row in read(text, datetime.date(2026, 12, 8)).due_rows], ["decision", "follow-up"]
        )


class HandedNoticeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self._root = Path(self._directory.name).resolve()
        self._home = self._root / "home"
        self._config = self._root / "claude"
        self._project = self._root / "my-project"
        self._index = self._home / "Documents" / "session-notes" / "my-project" / "INDEX.md"
        inherited = list_git_free_environment()

        subprocess.run(["git", "init", "-q", str(self._project)], env=inherited, capture_output=True, check=True)
        self._index.parent.mkdir(parents=True)

    def tearDown(self) -> None:
        self._directory.cleanup()

    def test_overdue_row_is_told_once_a_day_and_again_the_next_day(self) -> None:
        self._write_index(make_row(HANDED_TWO_DAYS_AGO))
        first = self._make_notice(TODAY)
        second = self._make_notice(TODAY)
        next_day = self._make_notice(TODAY + datetime.timedelta(days=1))

        self.assertIn("holds 1 decision row handed on (맡김) for more than a day", first or "")
        self.assertIn('line 9, 깃 가지 정리, handed on 11-30, ""네"(11-29)"', first or "")
        self.assertIsNone(second)
        self.assertIsNotNone(next_day)

    def test_moved_row_is_not_told_again_the_same_day(self) -> None:
        self._write_index(make_row(HANDED_TWO_DAYS_AGO))
        self._make_notice(TODAY)
        self._write_index(make_row("끝남 11-20"), make_row(HANDED_TWO_DAYS_AGO))

        self.assertIsNone(self._make_notice(TODAY))

    def test_only_the_newly_overdue_row_is_told_the_same_day(self) -> None:
        self._write_index(make_row(HANDED_TWO_DAYS_AGO))
        self._make_notice(TODAY)
        self._write_index(make_row(HANDED_TWO_DAYS_AGO), make_row("맡김 11-29", owner="다른 세션"))
        notice = self._make_notice(TODAY) or ""

        self.assertIn("holds 2 decision rows", notice)
        self.assertIn("다른 세션", notice)
        self.assertNotIn("깃 가지 정리", notice)

    def test_row_beyond_the_first_five_is_told_when_it_is_new(self) -> None:
        owners = [f"세션 {number}" for number in range(6)]

        self._write_index(*(make_row(HANDED_TWO_DAYS_AGO, owner=owner) for owner in owners))
        self._make_notice(TODAY)
        self._write_index(*(make_row(HANDED_TWO_DAYS_AGO, owner=owner) for owner in [*owners[:5], "새 세션"]))
        self.assertIn("새 세션", self._make_notice(TODAY) or "")

    def test_rows_past_the_first_five_are_named_on_the_next_turn(self) -> None:
        self._write_index(*(make_row(HANDED_TWO_DAYS_AGO, owner=f"세션 {number}") for number in range(6)))
        first = self._make_notice(TODAY) or ""
        second = self._make_notice(TODAY) or ""

        self.assertIn("세션 4", first)
        self.assertNotIn("세션 5", first)
        self.assertIn("1 more on a later turn", first)
        self.assertIn("세션 5", second)
        self.assertNotIn("세션 4", second)
        self.assertIsNone(self._make_notice(TODAY))

    def test_handled_row_leaves_the_rest_untold_again(self) -> None:
        self._write_index(make_row(HANDED_TWO_DAYS_AGO), make_row("맡김 11-29", owner="다른 세션"))
        self._make_notice(TODAY)
        self._write_index(make_row("끝남 12-02"), make_row("맡김 11-29", owner="다른 세션"))

        self.assertIsNone(self._make_notice(TODAY))

    def test_received_decision_is_told_with_its_check_date(self) -> None:
        self._index.write_text(make_checked_index(make_checked_row("받음 11-30")), encoding=ENCODING)
        notice = self._make_notice(TODAY) or ""

        self.assertIn("holds 1 decision row handed on (맡김) for more than a day or received (받음)", notice)
        self.assertIn('line 9, 깃 가지 정리, 받음 11-30, next check 12-02, ""네"(11-29)"', notice)
        self.assertIsNone(self._make_notice(TODAY))
        self.assertIsNotNone(self._make_notice(TODAY + datetime.timedelta(days=1)))

    def test_received_decision_stops_once_done_or_checked_later(self) -> None:
        later = TODAY + datetime.timedelta(days=2)

        self._index.write_text(make_checked_index(make_checked_row("끝남 12-02")), encoding=ENCODING)
        self.assertIsNone(self._make_notice(later))
        self._index.write_text(
            make_checked_index(make_checked_row("받음 11-30", check="2026-12-09")), encoding=ENCODING
        )
        self.assertIsNone(self._make_notice(later))

    def test_received_decisions_without_a_check_column_share_one_sentence_a_day(self) -> None:
        self._write_index(make_row("받음 11-20"))
        first = self._make_notice(TODAY) or ""

        self._write_index(make_row("받음 11-20"), make_row("받음 11-21", owner="다른 세션"))
        same_day = self._make_notice(TODAY)
        next_day = self._make_notice(TODAY + datetime.timedelta(days=1)) or ""

        self.assertIn("holds 1 received (받음) decision row without a 다음 확인일", first)
        self.assertIn("at line 9, outside", first)
        self.assertIsNone(same_day)
        self.assertIn("holds 2 received (받음) decision rows", next_day)
        self.assertIn("at lines 9, 10, outside", next_day)

    def test_follow_up_row_is_told_in_its_own_sentence(self) -> None:
        self._index.write_text(
            make_follow_up_index(make_follow_up_row("받음 11-30", check="2026-12-02")), encoding=ENCODING
        )
        notice = self._make_notice(TODAY) or ""

        self.assertIn("holds 1 follow-up row", notice)
        self.assertIn('line 7, 보관함 세션, 받음 11-30, next check 12-02, "보관함 출처 등록"', notice)
        self.assertNotIn("decision row", notice)

    def test_unreadable_line_is_told_once_a_day(self) -> None:
        self._write_index(make_row("맡김"))

        self.assertIn("look like decision or follow-up rows", self._make_notice(TODAY) or "")
        self.assertIsNone(self._make_notice(TODAY))

    def test_nothing_overdue_or_unreadable_gives_no_notice_and_no_record(self) -> None:
        self._write_index(make_row("맡김 12-01"), make_row("끝남 11-20"))

        self.assertIsNone(self._make_notice(TODAY))
        self.assertFalse((self._config / RECORD_DIRECTORY).exists())

    def test_project_without_a_notes_index_gives_no_notice(self) -> None:
        self.assertIsNone(self._make_notice(TODAY))

    def test_notes_folder_named_after_the_origin_remote_is_found(self) -> None:
        remote_index = self._home / "Documents" / "session-notes" / "real-name" / "INDEX.md"
        config = self._project / ".git" / "config"

        config.write_text(config.read_text() + '[remote "origin"]\n\turl = https://example.com/me/real-name.git\n')
        remote_index.parent.mkdir(parents=True)
        remote_index.write_text(make_index(make_row(HANDED_TWO_DAYS_AGO)), encoding=ENCODING)
        self.assertIn(str(remote_index), self._make_notice(TODAY) or "")

    def test_remote_written_in_other_valid_forms_is_read_as_git_reads_it(self) -> None:
        remote_index = self._home / "Documents" / "session-notes" / "real-name" / "INDEX.md"
        config = self._project / ".git" / "config"
        remote = '[remote "origin"] # where it came from\n\tURL = "https://example.com/me/real-name.git"\n'

        config.write_text(config.read_text() + remote)
        remote_index.parent.mkdir(parents=True)
        remote_index.write_text(make_index(make_row(HANDED_TWO_DAYS_AGO)), encoding=ENCODING)
        self.assertIn(str(remote_index), self._make_notice(TODAY) or "")

    def test_cleanup_that_cannot_list_the_records_keeps_the_notice(self) -> None:
        self._write_index(make_row(HANDED_TWO_DAYS_AGO))
        with mock.patch.object(Path, "iterdir", side_effect=PermissionError("denied")):
            notice = self._make_notice(TODAY)
        self.assertIn(ONE_ROW_TEXT, notice or "")

    def test_records_held_by_another_turn_too_long_give_a_failure_sentence(self) -> None:
        directory = self._config / RECORD_DIRECTORY

        self._write_index(make_row(HANDED_TWO_DAYS_AGO))
        directory.mkdir(parents=True)
        with hold_file_lock(directory / "records.lock", 1, 0.05):
            notice = self._make_notice(TODAY)
        self.assertIn(FAILURE_TEXT, notice or "")
        self.assertIn(ONE_ROW_TEXT, self._make_notice(TODAY) or "")

    def test_record_that_cannot_be_written_gives_a_failure_sentence(self) -> None:
        self._write_index(make_row(HANDED_TWO_DAYS_AGO))
        self._config.mkdir()
        (self._config / RECORD_DIRECTORY).write_text("not a folder", encoding=ENCODING)

        self.assertIn(FAILURE_TEXT, self._make_notice(TODAY) or "")

    def test_expired_record_removed_by_another_session_meanwhile_keeps_the_notice(self) -> None:
        directory = self._config / RECORD_DIRECTORY
        expired = directory / "old.json"
        original_stat = Path.stat

        def stat_after_removal(path: Path, *arguments: Any, **options: Any) -> os.stat_result:
            if path == expired:
                raise FileNotFoundError(path)
            else:
                return original_stat(path, *arguments, **options)

        self._write_index(make_row(HANDED_TWO_DAYS_AGO))
        directory.mkdir(parents=True)
        expired.write_text(json.dumps({}), encoding=ENCODING)
        make_expired(expired)
        with mock.patch.object(Path, "stat", stat_after_removal):
            notice = self._make_notice(TODAY)
        self.assertIn(ONE_ROW_TEXT, notice or "")
        self.assertIsNone(self._make_notice(TODAY))

    def test_expired_record_is_removed_when_a_new_record_is_made(self) -> None:
        directory = self._config / RECORD_DIRECTORY
        expired = directory / "old.json"

        self._write_index(make_row(HANDED_TWO_DAYS_AGO))
        directory.mkdir(parents=True)
        expired.write_text(json.dumps({}), encoding=ENCODING)
        make_expired(expired)
        self._make_notice(TODAY)
        self.assertFalse(expired.exists())

    def _write_index(self, *rows: str) -> None:
        self._index.write_text(make_index(*rows), encoding=ENCODING)

    def _make_notice(self, today: datetime.date) -> str | None:
        inherited = list_git_free_environment()

        with mock.patch.dict(os.environ, {**inherited, "HOME": str(self._home)}, clear=True):
            return handed_decisions.make_handed_notice(self._find_project, SESSION, self._config, today)

    def _find_project(self) -> Path:
        return self._project


class FollowUpWriteTest(unittest.TestCase):
    """A tool hands a step on in the notes index: one row the daily reminder reads, never doubled while it is open."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.index = Path(folder.name) / "INDEX.md"
        patcher = mock.patch.object(handed_decisions, "_find_notes_index", return_value=self.index)
        patcher.start()
        self.addCleanup(patcher.stop)

    def add(self, step: str = "자동 삭제 확인: owner/repo 꺼짐") -> Any:
        row = handed_decisions.FollowUpRow(
            marker="자동 삭제 확인: owner/repo",
            step=step,
            request="pr-merge.py",
            approval="마스터 결정 2026-12-30",
            owner="ai-config master",
        )

        return handed_decisions.add_follow_up_row(Path("checkout"), row, TODAY)

    def test_adds_one_row_after_the_last_row_that_the_reminder_reads_two_days_later(self) -> None:
        self.index.write_text(make_follow_up_index(make_follow_up_row("받음 11-30")), encoding=ENCODING)
        written = self.add()
        lines = self.index.read_text(encoding=ENCODING).splitlines()
        later = read(self.index.read_text(encoding=ENCODING), TODAY + datetime.timedelta(days=2))

        self.assertEqual(written, handed_decisions.FollowUpWrite.ADDED)
        self.assertEqual(
            lines[7],
            "| 2026-12-02 | 자동 삭제 확인: owner/repo 꺼짐 | pr-merge.py | 마스터 결정 2026-12-30 | ai-config master "
            "| 맡김 2026-12-02 | - |",
        )
        self.assertEqual(lines[8:], ["", "## 다음"])
        self.assertEqual([row.words for row in later.due_rows], ["자동 삭제 확인: owner/repo 꺼짐"])
        self.assertEqual(later.unreadable_lines, ())

    def test_an_open_row_with_the_marker_is_not_added_again_but_a_done_one_is(self) -> None:
        self.index.write_text(make_follow_up_index(), encoding=ENCODING)
        first = self.add()
        second = self.add("자동 삭제 확인: owner/repo 읽지 못함")
        done = self.index.read_text(encoding=ENCODING).replace("맡김 2026-12-02", "끝남 2026-12-02")
        self.index.write_text(done, encoding=ENCODING)
        third = self.add()

        self.assertEqual(
            [first, second, third],
            [
                handed_decisions.FollowUpWrite.ADDED,
                handed_decisions.FollowUpWrite.ALREADY_OPEN,
                handed_decisions.FollowUpWrite.ADDED,
            ],
        )
        self.assertEqual(self.index.read_text(encoding=ENCODING).count("owner/repo"), 2)

    def test_an_english_table_gets_its_own_column_order_and_state_word(self) -> None:
        english = make_follow_up_index(make_follow_up_row("received 2026-11-30", check="2026-12-08"))
        english = english.replace("## 후속 일", "## Follow-ups")

        for korean, name in FOLLOW_UP_ENGLISH_COLUMNS:
            english = english.replace(korean, name)
        english = english.replace("| Date | Step |", "| Step | Date |")
        self.index.write_text(english, encoding=ENCODING)
        self.add()
        added = self.index.read_text(encoding=ENCODING).splitlines()[7]

        self.assertTrue(added.startswith("| 자동 삭제 확인: owner/repo 꺼짐 | 2026-12-02 |"), added)
        self.assertIn("| handed on 2026-12-02 |", added)

    def test_line_endings_are_kept_and_pipes_in_a_cell_are_escaped(self) -> None:
        text = make_follow_up_index(make_follow_up_row("받음 11-30")).replace("\n", "\r\n")
        self.index.write_bytes(text.encode(ENCODING))
        self.add("자동 삭제 확인: owner/repo a | b\nc")
        lines = self.index.read_bytes().decode(ENCODING).split("\r\n")

        self.assertIn("| 자동 삭제 확인: owner/repo a \\| b c |", lines[7])
        self.assertNotIn("\n", "".join(lines))

    def test_without_an_index_or_a_follow_up_table_nothing_is_written(self) -> None:
        with mock.patch.object(handed_decisions, "_find_notes_index", return_value=None):
            missing = self.add()
        self.index.write_text(make_index(make_row("맡김 11-30")), encoding=ENCODING)
        no_table = self.add()

        self.assertEqual(missing, handed_decisions.FollowUpWrite.NO_INDEX)
        self.assertEqual(no_table, handed_decisions.FollowUpWrite.NO_TABLE)
        self.assertNotIn("owner/repo", self.index.read_text(encoding=ENCODING))

    def test_an_index_that_keeps_changing_is_left_after_three_reads(self) -> None:
        self.index.write_text(make_follow_up_index(), encoding=ENCODING)

        with mock.patch.object(handed_decisions, "replace_file_if_unchanged", return_value=False) as replace:
            written = self.add()
        self.assertEqual(written, handed_decisions.FollowUpWrite.BUSY)
        self.assertEqual(replace.call_count, 3)


if __name__ == "__main__":
    unittest.main()
