#!/usr/bin/env python3
"""Tests for scripts/handed_decisions.py: reading the decision sections of a notes index and the once-a-day record."""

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
SESSION = "0a1b2c3d-0000-4000-8000-000000000001"
GIT_VARIABLE_PREFIX = "GIT_"
ENCODING = "utf-8"
FIRST_ROW_LINE = 9
RECORD_DIRECTORY = "handed-decisions-notice"
EXPIRED_SECONDS = 15 * 24 * 60 * 60
HANDED_TWO_DAYS_AGO = "맡김 11-30"
ONE_ROW_TEXT = "holds 1 decision row"
FAILURE_TEXT = "could not finish"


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


def read(text: str, today: datetime.date = TODAY) -> Any:
    return handed_decisions.read_decision_table(text, today)


class DecisionTableTest(unittest.TestCase):
    def test_row_handed_on_two_days_ago_is_overdue(self) -> None:
        reading = read(make_index(make_row(HANDED_TWO_DAYS_AGO)))

        self.assertEqual([(row.line_number, row.owner) for row in reading.overdue_rows], [(9, "깃 가지 정리")])
        self.assertEqual(reading.unreadable_lines, ())

    def test_row_handed_on_yesterday_is_not_yet_overdue(self) -> None:
        self.assertEqual(read(make_index(make_row("맡김 12-01"))).overdue_rows, ())

    def test_received_done_and_decided_rows_are_not_overdue(self) -> None:
        reading = read(make_index(make_row("받음 11-20"), make_row("끝남 11-20"), make_row("정함 11-20")))

        self.assertEqual((reading.overdue_rows, reading.unreadable_lines), ((), ()))

    def test_english_state_words_and_a_full_date_are_read(self) -> None:
        text = make_index(make_row("handed on 2026-11-28"), heading="## Decisions")
        english = text.replace("상태", "State").replace("맡은 세션", "Owner session")
        reading = read(english.replace("사용자 말과 날짜", "User's words with their date"))

        self.assertEqual(len(reading.overdue_rows), 1)

    def test_columns_are_found_by_name_in_any_order(self) -> None:
        text = "## 결정\n\n| 상태 | 맡은 세션 | 사용자 말과 날짜 |\n| --- | --- | --- |\n| 맡김 11-30 | 갑 | 을 |\n"

        self.assertEqual([row.owner for row in read(text).overdue_rows], ["갑"])

    def test_day_without_a_year_is_last_year_when_this_year_is_more_than_a_month_ahead(self) -> None:
        reading = read(make_index(make_row("맡김 12-31")), datetime.date(2027, 1, 2))

        self.assertEqual(reading.overdue_rows[0].handed_on, datetime.date(2026, 12, 31))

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
        self.assertEqual([row.line_number for row in reading.overdue_rows], [11])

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

        self.assertEqual(len(read(text).overdue_rows), 2)

    def test_table_inside_a_code_fence_is_left_out(self) -> None:
        fence = "\x60" * 3
        text = f"## 결정\n\n{fence}\n{HEADER}{make_row('맡김 11-20')}\n{fence}\n\n{HEADER}{make_row('맡김 11-30')}\n"
        reading = read(text)

        self.assertEqual([row.owner for row in reading.overdue_rows], ["깃 가지 정리"])
        self.assertEqual(reading.overdue_rows[0].handed_on, datetime.date(2026, 11, 30))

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

        self.assertEqual(reading, handed_decisions.DecisionTableReading((), (), False))

    def test_table_in_a_longer_fence_holding_a_shorter_one_is_left_out(self) -> None:
        outer = "\x60" * 4
        inner = "\x60" * 3
        text = f"## 결정\n\n{outer}\n{inner}\n{HEADER}{make_row('맡김 11-20')}\n{inner}\n{outer}\n"

        self.assertEqual(read(text), handed_decisions.DecisionTableReading((), (), False))

    def test_table_in_indented_code_is_left_out(self) -> None:
        indented = "".join(f"    {line}\n" for line in (HEADER + make_row("맡김 11-20")).splitlines())

        self.assertEqual(read(f"## 결정\n\n{indented}"), handed_decisions.DecisionTableReading((), (), False))

    def test_handed_word_only_inside_code_is_not_a_missing_table(self) -> None:
        fence = "\x60" * 3

        self.assertFalse(read(f"# 목록\n\n{fence}\n상태: 맡김 11-30\n{fence}\n").is_table_missing)

    def test_decision_heading_inside_another_reads_its_table_once(self) -> None:
        reading = read(make_index(make_row(HANDED_TWO_DAYS_AGO), heading="## 결정\n\n### Decisions"))

        self.assertEqual([row.line_number for row in reading.overdue_rows], [11])

    def test_escaped_pipe_stays_inside_its_cell(self) -> None:
        reading = read(make_index(make_row(HANDED_TWO_DAYS_AGO, words=r"a \| b")))

        self.assertEqual(reading.overdue_rows[0].words, r"a \| b")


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
        self._write_index(make_row("받음 12-02"), make_row("맡김 11-29", owner="다른 세션"))

        self.assertIsNone(self._make_notice(TODAY))

    def test_unreadable_line_is_told_once_a_day(self) -> None:
        self._write_index(make_row("맡김"))

        self.assertIn("Lines 9 of the decision section", self._make_notice(TODAY) or "")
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


if __name__ == "__main__":
    unittest.main()
