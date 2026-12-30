"""Tests for bulletin_lines.py, the shared writer of the session bulletin."""

from __future__ import annotations

import contextlib
import io
import re
import tempfile
import unittest
from pathlib import Path

from workflow_world import load_script

bulletin_lines = load_script("bulletin_lines")
ENTRY_PATTERN = re.compile(r"^- \d{4}-\d{2}-\d{2} \d{2}:\d{2} · (.*)$")


class AddBulletinLineTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self._root = Path(directory.name)
        self._bulletin = self._root / "notes" / "bulletin.md"

        self.addCleanup(directory.cleanup)

    def test_an_entry_gets_the_minute_and_makes_the_folder(self) -> None:
        self.assertTrue(bulletin_lines.add_bulletin_line(self._bulletin, "예약 일 보류"))
        lines = self._bulletin.read_text(encoding="utf-8").splitlines()
        match = ENTRY_PATTERN.match(lines[0])

        self.assertEqual(len(lines), 1)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1) if match else None, "예약 일 보류")

    def test_an_entry_with_line_breaks_stays_one_list_entry(self) -> None:
        bulletin_lines.add_bulletin_line(self._bulletin, "첫 줄\n둘째 줄\u2028셋째  줄")
        lines = self._bulletin.read_text(encoding="utf-8").splitlines()

        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].endswith("첫 줄 둘째 줄 셋째 줄"))

    def test_an_entry_after_a_last_line_without_its_end_starts_on_a_line_of_its_own(self) -> None:
        self._bulletin.parent.mkdir()
        self._bulletin.write_text("- 2026-12-30 09:00 · 앞 항목", encoding="utf-8")
        bulletin_lines.add_bulletin_line(self._bulletin, "새 항목")
        lines = self._bulletin.read_text(encoding="utf-8").splitlines()

        self.assertEqual(lines[0], "- 2026-12-30 09:00 · 앞 항목")
        self.assertTrue(lines[1].endswith("새 항목"))

    def test_entries_after_whole_lines_add_no_empty_line(self) -> None:
        bulletin_lines.add_bulletin_line(self._bulletin, "하나")
        bulletin_lines.add_bulletin_line(self._bulletin, "둘")

        self.assertEqual(len(self._bulletin.read_text(encoding="utf-8").splitlines()), 2)

    def test_a_bulletin_that_cannot_be_written_returns_false_and_says_why(self) -> None:
        blocked = self._root / "file"
        error = io.StringIO()

        blocked.write_text("", encoding="utf-8")
        with contextlib.redirect_stderr(error):
            self.assertFalse(bulletin_lines.add_bulletin_line(blocked / "bulletin.md", "못 씀"))
        self.assertIn("게시판", error.getvalue())

    def test_a_character_utf8_cannot_hold_is_replaced_rather_than_failing_the_entry(self) -> None:
        undecodable = "파일 \udcff 을 읽지 못함"

        self.assertTrue(bulletin_lines.add_bulletin_line(self._bulletin, undecodable))
        self.assertIn("읽지 못함", self._bulletin.read_text(encoding="utf-8"))

    def test_the_stamp_reads_back_with_the_shared_format(self) -> None:
        stamp = bulletin_lines.make_minute_stamp()

        self.assertRegex(stamp, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")


if __name__ == "__main__":
    unittest.main()
