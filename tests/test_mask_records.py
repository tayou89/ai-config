"""Tests for the tool that masks capture addresses and phone numbers left in review records written before the tools
masked them."""

from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from secret_fakes import CAPTURE_ADDRESS, CAPTURE_ID, DESIGN_LINK, FAKE, MOBILE_PHONE, STORE_PHONE, make_phone
from test_outside_review_run import load_module

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
TOOL = REPOSITORY_ROOT / "skills" / "outside-review" / "mask-records.py"
OLD_SECONDS = 3600
BROKEN_BYTES = b"\xea\xb0"

mask_records = load_module(TOOL, "mask_records")
PHONE_MASK = mask_records.mask_phone_text(STORE_PHONE).text


def make_old(path: Path) -> None:
    """Older than the ten minutes in which the tool leaves a file alone, as a record no session writes any more."""
    past = time.time() - OLD_SECONDS

    os.utime(path, (past, past))


class MaskRecordsTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.text = self.folder / "review-x.log"
        self.lines = self.folder / "transcript-x.masked.jsonl"
        self.plain = self.folder / "notes.md"
        self.text.write_text(f"read {CAPTURE_ADDRESS}\r\nkeep {DESIGN_LINK}\nkey {FAKE}\n", encoding="utf-8")
        entry = {"message": {"content": [{"type": "text", "text": f"see {CAPTURE_ADDRESS} 에서"}]}}
        self.lines.write_text(json.dumps(entry, ensure_ascii=False) + "\n", encoding="utf-8")
        self.plain.write_text("nothing to mask\n", encoding="utf-8")
        for path in (self.text, self.lines, self.plain):
            make_old(path)
        self.text.chmod(0o640)

    def run_tool(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(TOOL), *arguments],
            capture_output=True,
            text=True,
            check=False,
        )

    def append_while_masking(self) -> contextlib.AbstractContextManager[object]:
        """Stands in for a writer that adds a line between the tool's read and its replace."""
        original_read = mask_records.read_text

        def read_then_append(path: Path) -> str:
            text: str = original_read(path)

            with open(path, "a", encoding="utf-8") as writer:
                writer.write("written meanwhile\n")
            return text

        return mock.patch.object(mask_records, "read_text", read_then_append)

    def test_a_dry_run_counts_and_changes_nothing(self) -> None:
        before = {path: path.read_bytes() for path in self.folder.iterdir()}
        finished = self.run_tool(str(self.folder))

        self.assertEqual(finished.returncode, 0)
        self.assertIn("2 files, 2 addresses, 0 phone numbers to mask (dry run", finished.stdout)
        self.assertEqual({path: path.read_bytes() for path in self.folder.iterdir()}, before)
        self.assertNotIn(CAPTURE_ID, finished.stdout + finished.stderr)

    def test_apply_masks_only_the_addresses_and_a_second_run_finds_none(self) -> None:
        finished = self.run_tool("--apply", str(self.folder))
        text = self.text.read_bytes().decode("utf-8")
        entry = json.loads(self.lines.read_text(encoding="utf-8"))

        self.assertEqual(finished.returncode, 0)
        self.assertIn("2 files, 2 addresses, 0 phone numbers masked", finished.stdout)
        self.assertNotIn(CAPTURE_ID, text + self.lines.read_text(encoding="utf-8") + finished.stdout)
        self.assertIn("\r\n", text)
        self.assertIn(DESIGN_LINK, text)
        self.assertIn(FAKE, text)
        self.assertIn("https://www.", entry["message"]["content"][0]["text"])
        self.assertEqual(stat.S_IMODE(self.text.stat().st_mode), 0o640)
        self.assertEqual(self.plain.read_text(encoding="utf-8"), "nothing to mask\n")
        self.assertEqual(
            sorted(path.name for path in self.folder.iterdir()),
            ["notes.md", "review-x.log", "transcript-x.masked.jsonl"],
        )
        self.assertIn("0 files, 0 addresses", self.run_tool(str(self.folder)).stdout)

    def test_phone_numbers_are_masked_only_in_what_the_tools_wrote_for_or_from_a_reviewer(self) -> None:
        """A report, brief, or note may name a public office's number on purpose; the conversation texts and copies,
        and the reviewers' answers and logs, carried store numbers to another vendor (2026-12-28). A note named like a
        conversation text but not opened like one, an answer with no log beside it, and a text beside a link stay
        as written."""
        result = {"type": "tool_result", "content": f'{{"TELNO":"{STORE_PHONE}"}}'}
        stored = {"result": {"tel": int(make_phone("1588", "1234", separator=""))}, "text": "a\u2028b"}
        conversation = self.folder / "transcript-y.md"
        named_otherwise = self.folder / "session-y.md"
        answers = [self.folder / "review-x.md", self.folder / "codex-result-x.md"]
        kept = [
            self.plain,
            self.folder / "review-brief-x.md",
            self.folder / "review-packet-x.md",
            self.folder / "review-y.md",
            self.folder / "transcripts.md",
            self.folder / "transcript-notes.md",
            self.folder / "session-z.md",
        ]

        self.lines.write_text(
            json.dumps({"message": {"content": [result]}}, ensure_ascii=False)
            + "\n"
            + json.dumps(stored, ensure_ascii=False)
            + "\n"
            + '{"text": "\\ud800 \\udcea", "tel": "'
            + STORE_PHONE
            + '"}\n',
            encoding="utf-8",
        )
        with open(self.text, "a", encoding="utf-8") as writer:
            writer.write(f"read {STORE_PHONE}\n")
        conversation.write_text(f"\n## L3 user 2026-12-28T01:02:03.000Z\noffice {STORE_PHONE}\n", encoding="utf-8")
        for path in (named_otherwise, *answers, *kept):
            path.write_text(f"office {STORE_PHONE}\n", encoding="utf-8")
        (self.folder / "codex-result-x.log").write_text(f"{PHONE_MASK} {MOBILE_PHONE}\n", encoding="utf-8")
        (self.folder / "session-y.masked.jsonl").write_text("{}\n", encoding="utf-8")
        (self.folder / "session-z.masked.jsonl").symlink_to(self.folder / "session-y.masked.jsonl")
        for path in self.folder.iterdir():
            make_old(path)
        dry_run = self.run_tool(str(self.folder))
        finished = self.run_tool("--apply", str(self.folder))
        lines = self.lines.read_text(encoding="utf-8").split("\n")

        self.assertIn("7 files, 1 addresses, 9 phone numbers to mask (dry run", dry_run.stdout)
        self.assertIn("7 files, 1 addresses, 9 phone numbers masked", finished.stdout)
        for path in (self.lines, self.text, conversation, named_otherwise, *answers):
            self.assertNotIn(STORE_PHONE[3:], path.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(lines[0])["message"]["content"][0]["type"], "tool_result")
        self.assertTrue(json.loads(lines[1])["result"]["tel"].startswith("<masked"))
        self.assertEqual(json.loads(lines[1])["text"], "a\u2028b")
        self.assertEqual(json.loads(lines[2]), {"text": "\ud800 \udcea", "tel": PHONE_MASK})
        self.assertEqual(
            (self.folder / "codex-result-x.log").read_text(encoding="utf-8"), f"{PHONE_MASK} {PHONE_MASK}\n"
        )
        for path in kept:
            self.assertEqual(path.read_text(encoding="utf-8"), f"office {STORE_PHONE}\n")
        self.assertNotIn(STORE_PHONE, finished.stdout + dry_run.stdout)
        self.assertIn("0 files, 0 addresses, 0 phone numbers", self.run_tool(str(self.folder)).stdout)

    def test_a_recent_record_holding_only_a_phone_number_is_left_alone(self) -> None:
        conversation = self.folder / "transcript-z.md"

        conversation.write_text(
            f"Line numbers point into transcript-z.masked.jsonl.\n{STORE_PHONE}\n", encoding="utf-8"
        )
        finished = self.run_tool("--apply", str(self.folder))

        self.assertIn(STORE_PHONE, conversation.read_text(encoding="utf-8"))
        self.assertIn("1 skipped (changed in the last ten minutes)", finished.stdout)

    def test_links_and_recent_files_are_left_alone(self) -> None:
        outside = tempfile.TemporaryDirectory()

        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / "elsewhere.md"
        target.write_text(f"{CAPTURE_ADDRESS}\n", encoding="utf-8")
        make_old(target)
        (self.folder / "link.md").symlink_to(target)
        self.text.touch()
        finished = self.run_tool("--apply", str(self.folder))

        self.assertIn(CAPTURE_ID, target.read_text(encoding="utf-8"))
        self.assertIn(CAPTURE_ID, self.text.read_text(encoding="utf-8"))
        self.assertIn(
            "1 files, 1 addresses, 0 phone numbers masked, 1 skipped (a link, not followed), 1 skipped (changed in the last ten minutes)",
            finished.stdout,
        )

    @unittest.skipUnless(hasattr(os, "mkfifo"), "only POSIX systems have named pipes")
    def test_a_pipe_is_never_opened(self) -> None:
        os.mkfifo(self.folder / "pipe.log")
        finished = subprocess.run(
            [sys.executable, str(TOOL), str(self.folder)],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

        self.assertIn("1 skipped (not a regular file)", finished.stdout)

    def test_a_folder_given_as_a_link_is_refused(self) -> None:
        link = self.folder.parent / f"{self.folder.name}-link"
        link.symlink_to(self.folder)
        self.addCleanup(link.unlink)
        finished = self.run_tool("--apply", str(link))

        self.assertEqual(finished.returncode, 2)
        self.assertIn(CAPTURE_ID, self.text.read_text(encoding="utf-8"))

    def test_a_file_that_changes_while_it_is_masked_is_kept_as_the_writer_left_it(self) -> None:
        with self.append_while_masking(), contextlib.redirect_stdout(io.StringIO()):
            totals = mask_records.mask_target(self.folder, True, time.time())

        self.assertEqual(totals.skipped, {mask_records.CHANGED_REASON: 2})
        self.assertTrue(self.text.read_text(encoding="utf-8").endswith("written meanwhile\n"))
        self.assertIn(CAPTURE_ID, self.text.read_text(encoding="utf-8"))
        self.assertEqual(min(path.name for path in self.folder.iterdir()), "notes.md")
        self.assertTrue(totals.has_failure())

    def test_a_link_to_a_folder_is_counted_and_an_unreadable_folder_fails_the_run(self) -> None:
        outside = tempfile.TemporaryDirectory()
        closed = self.folder / "closed"

        self.addCleanup(outside.cleanup)
        (self.folder / "elsewhere").symlink_to(outside.name)
        closed.mkdir()
        closed.chmod(0)
        self.addCleanup(closed.chmod, 0o700)
        finished = self.run_tool(str(self.folder))

        self.assertIn("1 skipped (a link, not followed)", finished.stdout)
        self.assertIn("1 skipped (could not be read or written)", finished.stdout)
        self.assertEqual(finished.returncode, 1)

    def test_a_file_that_changes_while_it_is_masked_fails_the_run(self) -> None:
        with self.append_while_masking(), contextlib.redirect_stdout(io.StringIO()):
            returncode = mask_records.main(["--apply", str(self.folder)])

        self.assertEqual(returncode, mask_records.FAILED_EXIT)

    def test_a_file_that_cannot_be_written_is_counted_and_the_rest_go_on(self) -> None:
        original_replace = mask_records.replace_file

        def refuse_the_log(path: Path, text: str, state: object) -> bool:
            if path == self.text:
                raise PermissionError(path)
            else:
                return bool(original_replace(path, text, state))

        with mock.patch.object(mask_records, "replace_file", refuse_the_log), contextlib.redirect_stdout(io.StringIO()):
            totals = mask_records.mask_target(self.folder, True, time.time())

        self.assertEqual((totals.files, totals.skipped), (1, {mask_records.WRITE_FAILED_REASON: 1}))
        self.assertNotIn(CAPTURE_ID, self.lines.read_text(encoding="utf-8"))

    def test_bytes_that_are_not_utf8_stay_as_they_were(self) -> None:
        chunk = self.folder / "chunk.jsonl"
        chunk.write_bytes(BROKEN_BYTES + f" {CAPTURE_ADDRESS} ".encode() + BROKEN_BYTES)
        make_old(chunk)
        self.run_tool("--apply", str(self.folder))
        data = chunk.read_bytes()

        self.assertTrue(data.startswith(BROKEN_BYTES) and data.endswith(BROKEN_BYTES))
        self.assertNotIn(CAPTURE_ID.encode(), data)

    def test_an_address_running_into_a_broken_byte_is_masked_up_to_it(self) -> None:
        chunk = self.folder / "cut.log"
        chunk.write_bytes(f"{CAPTURE_ADDRESS}".encode() + BROKEN_BYTES)
        make_old(chunk)
        finished = self.run_tool("--apply", str(self.folder))
        data = chunk.read_bytes()

        self.assertEqual(finished.returncode, 0)
        self.assertNotIn(CAPTURE_ID.encode(), data)
        self.assertTrue(data.endswith(BROKEN_BYTES))

    def test_a_missing_folder_is_refused(self) -> None:
        finished = self.run_tool(str(self.folder / "missing"))

        self.assertEqual(finished.returncode, 2)
        self.assertIn("Not a folder", finished.stderr)

    def test_a_record_file_given_alone_is_masked_and_the_records_beside_it_are_not(self) -> None:
        """A project can mask one record while another in the same folder waits, as the second-brain notes did on
        2026-12-29."""
        other = self.folder / "review-y.log"

        other.write_text(f"office {STORE_PHONE}\n", encoding="utf-8")
        with open(self.text, "a", encoding="utf-8") as writer:
            writer.write(f"office {STORE_PHONE}\n")
        for path in (self.text, other):
            make_old(path)
        dry_run = self.run_tool(str(self.text))
        finished = self.run_tool("--apply", str(self.text))

        self.assertEqual(finished.returncode, 0)
        self.assertIn(f"{self.text}: 1 files, 1 addresses, 1 phone numbers to mask (dry run", dry_run.stdout)
        self.assertIn(f"{self.text}: 1 files, 1 addresses, 1 phone numbers masked", finished.stdout)
        self.assertNotIn(STORE_PHONE, self.text.read_text(encoding="utf-8"))
        self.assertNotIn(CAPTURE_ID, self.text.read_text(encoding="utf-8"))
        self.assertEqual(other.read_text(encoding="utf-8"), f"office {STORE_PHONE}\n")
        self.assertIn(CAPTURE_ID, self.lines.read_text(encoding="utf-8"))
        self.assertNotIn(STORE_PHONE, finished.stdout + dry_run.stdout)

    def test_a_recent_record_file_given_alone_is_left_alone(self) -> None:
        self.text.touch()
        finished = self.run_tool("--apply", str(self.text))

        self.assertEqual(finished.returncode, 0)
        self.assertIn(CAPTURE_ID, self.text.read_text(encoding="utf-8"))
        self.assertIn("1 skipped (changed in the last ten minutes)", finished.stdout)

    def test_a_record_file_given_alone_that_no_reviewer_wrote_keeps_its_phone_numbers(self) -> None:
        self.plain.write_text(f"office {STORE_PHONE}\nread {CAPTURE_ADDRESS}\n", encoding="utf-8")
        make_old(self.plain)
        finished = self.run_tool("--apply", str(self.plain))

        self.assertIn(f"{self.plain}: 1 files, 1 addresses, 0 phone numbers masked", finished.stdout)
        self.assertIn(STORE_PHONE, self.plain.read_text(encoding="utf-8"))
        self.assertNotIn(CAPTURE_ID, self.plain.read_text(encoding="utf-8"))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "only POSIX systems have named pipes")
    def test_a_pipe_given_alone_is_refused_and_never_opened(self) -> None:
        pipe = self.folder / "pipe.log"

        os.mkfifo(pipe)
        finished = subprocess.run(
            [sys.executable, str(TOOL), "--apply", str(pipe)],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

        self.assertEqual(finished.returncode, 2)
        self.assertIn("Not a folder or a record file", finished.stderr)

    def test_a_folder_link_given_to_the_walk_is_not_entered(self) -> None:
        link = self.folder.parent / f"{self.folder.name}-walk-link"

        link.symlink_to(self.folder)
        self.addCleanup(link.unlink)
        with contextlib.redirect_stdout(io.StringIO()):
            totals = mask_records.mask_target(link, True, time.time())

        self.assertEqual(totals.skipped, {mask_records.LINK_REASON: 1})
        self.assertIn(CAPTURE_ID, self.text.read_text(encoding="utf-8"))

    def test_a_link_or_a_file_no_record_is_named_as_is_refused(self) -> None:
        link = self.folder / "review-link.log"
        script = self.folder / "review-x.py"

        link.symlink_to(self.text)
        script.write_text(f"office = '{STORE_PHONE}'\n", encoding="utf-8")
        for target in (link, script):
            with self.subTest(target.name):
                finished = self.run_tool("--apply", str(target))

                self.assertEqual(finished.returncode, 2)
                self.assertIn("Not a folder or a record file", finished.stderr)
        self.assertIn(CAPTURE_ID, self.text.read_text(encoding="utf-8"))
        self.assertIn(STORE_PHONE, script.read_text(encoding="utf-8"))

    def test_a_record_file_in_a_folder_that_cannot_be_read_is_refused(self) -> None:
        closed = self.folder / "closed"

        closed.mkdir()
        (closed / "review-x.log").write_text(f"office {STORE_PHONE}\n", encoding="utf-8")
        closed.chmod(0)
        self.addCleanup(closed.chmod, 0o700)
        finished = self.run_tool("--apply", str(closed / "review-x.log"))

        self.assertEqual(finished.returncode, 2)
        self.assertIn("Not a folder or a record file", finished.stderr)
        self.assertTrue(mask_records.mask_target(closed / "review-x.log", True, time.time()).has_failure())


if __name__ == "__main__":
    unittest.main()
