"""Tests for the outside review's transcript text, which goes to another vendor and stays in the work-data folder."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from secret_fakes import CAPTURE_ADDRESS, CAPTURE_ID, DESIGN_LINK, FAKE, MOBILE_PHONE, STORE_PHONE, make_fake
from test_outside_review_run import load_module

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
TRANSCRIPT_SCRIPT = REPOSITORY_ROOT / "skills" / "outside-review" / "transcript-text.py"
ENCODING = "utf-8"
SECRET_VARIABLE = "API_TOKEN"
MASK_START = "<masked secret: "

transcript_text = load_module(TRANSCRIPT_SCRIPT, "transcript_text")
PHONE_MASK = transcript_text.mask_review_text(STORE_PHONE, frozenset())


def make_entry(kind: str, content: Any) -> str:
    return json.dumps({"type": kind, "timestamp": "2026-12-07T12:00:00Z", "message": {"content": content}})


class TranscriptTextTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.source = self.folder / "session.jsonl"
        self.target = self.folder / "transcript.md"
        self.token = f"ghp_{make_fake(36, 5)}"
        tool_call = {"type": "tool_use", "name": "Bash", "input": {"command": f"curl -sS '{CAPTURE_ADDRESS}' -o a.png"}}
        lines = [
            make_entry("user", f"Board: {DESIGN_LINK}"),
            make_entry("assistant", [{"type": "text", "text": f"Saved {CAPTURE_ADDRESS} with {self.token}."}]),
            make_entry("assistant", [tool_call]),
            make_entry("user", [{"type": "tool_result", "content": f"downloaded {CAPTURE_ADDRESS}"}]),
            make_entry("assistant", [{"type": "text", "text": f"The variable held {FAKE}."}]),
        ]

        self.source.write_text("\n".join(lines) + "\n", encoding=ENCODING)

    def test_capture_addresses_and_secrets_never_reach_the_text(self) -> None:
        with mock.patch.dict(os.environ, {SECRET_VARIABLE: FAKE}):
            entries = transcript_text.convert_transcript(str(self.source), str(self.target))
        text = self.target.read_text(encoding=ENCODING)

        self.assertEqual(entries, 5)
        self.assertNotIn(CAPTURE_ID[:7], text)
        self.assertNotIn(self.token, text)
        self.assertNotIn(FAKE, text)
        self.assertEqual(text.count(MASK_START), 4)
        self.assertIn(DESIGN_LINK, text)
        self.assertIn("[tool call Bash: curl -sS '", text)
        self.assertIn("[tool result: ", text)
        self.assertIn("transcript.masked.jsonl", text.splitlines()[0])

    def test_the_masked_copy_keeps_every_line_and_masks_as_the_text_does(self) -> None:
        with mock.patch.dict(os.environ, {SECRET_VARIABLE: FAKE}):
            transcript_text.convert_transcript(str(self.source), str(self.target))
        copy_lines = (self.folder / "transcript.masked.jsonl").read_text(encoding=ENCODING).splitlines()
        copy = "\n".join(copy_lines)

        self.assertEqual(len(copy_lines), len(self.source.read_text(encoding=ENCODING).splitlines()))
        self.assertNotIn(CAPTURE_ID[:7], copy)
        self.assertNotIn(self.token[:8], copy)
        self.assertNotIn(FAKE, copy)
        self.assertEqual([json.loads(line)["type"] for line in copy_lines][:2], ["user", "assistant"])

    def test_half_a_character_pair_keeps_the_copy_valid_json(self) -> None:
        self.source.write_text(make_entry("user", "cut here \ud83d") + "\n", encoding=ENCODING)
        transcript_text.convert_transcript(str(self.source), str(self.target))
        copy = (self.folder / "transcript.masked.jsonl").read_text(encoding=ENCODING)

        self.assertEqual(json.loads(copy)["type"], "user")

    def test_a_secret_across_the_tool_input_cut_never_shows_in_part(self) -> None:
        command = "x" * 190 + f" {self.token} {CAPTURE_ADDRESS}"
        tool_call = {"type": "tool_use", "name": "Bash", "input": {"command": command}}

        self.source.write_text(make_entry("assistant", [tool_call]) + "\n", encoding=ENCODING)
        transcript_text.convert_transcript(str(self.source), str(self.target))
        text = self.target.read_text(encoding=ENCODING)

        self.assertNotIn(self.token[:8], text)
        self.assertNotIn(CAPTURE_ID[:7], text)
        self.assertIn("x" * 190, text)

    def test_a_line_nested_too_deep_is_left_out_and_the_copy_keeps_its_lines(self) -> None:
        deep = "[" * 100_000 + "]" * 100_000
        lines = [make_entry("user", deep), deep, make_entry("assistant", f"next {self.token}")]
        self.source.write_text("\n".join(lines) + "\n", encoding=ENCODING)
        transcript_text.convert_transcript(str(self.source), str(self.target))
        copy_lines = (self.folder / "transcript.masked.jsonl").read_text(encoding=ENCODING).splitlines()
        text = self.target.read_text(encoding=ENCODING)

        self.assertEqual(len(copy_lines), 3)
        # A text inside an entry that reads as JSON too deep to check is masked whole by the deep mark, which keeps
        # the entry; a line that is itself too deep to parse is left out (2026-12-23).
        self.assertEqual([json.loads(line)["type"] for line in copy_lines], ["user", "left-out", "assistant"])
        self.assertIn("nested too deep to check", copy_lines[0])
        self.assertIn("nested too deep to check", copy_lines[1])
        self.assertNotIn("[[[", copy_lines[0])
        self.assertIn("nested too deep to check", text)
        self.assertNotIn("[[[", text)
        self.assertNotIn(self.token, text)

    def test_an_output_that_would_overwrite_the_transcript_is_refused(self) -> None:
        original = self.source.read_bytes()
        source = self.folder / "transcript.masked.jsonl"
        source.write_bytes(original)
        finished = subprocess.run(
            [sys.executable, str(TRANSCRIPT_SCRIPT), str(source), str(self.target)],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(finished.returncode, 2)
        self.assertIn("would overwrite the transcript", finished.stderr)
        self.assertEqual(source.read_bytes(), original)

    def test_a_hard_link_to_the_transcript_is_refused_too(self) -> None:
        original = self.source.read_bytes()
        os.link(self.source, self.target)

        with self.assertRaises(ValueError):
            transcript_text.check_paths_apart(str(self.source), str(self.target))
        self.assertEqual(self.source.read_bytes(), original)

    def test_phone_numbers_never_reach_the_text_or_the_copy(self) -> None:
        """A tool result quoting a public-data response carries a store's number without separators after its field
        name; the text and the copy both mask it, and the copy stays valid JSON (2026-12-28)."""
        response = json.dumps({"TELNO": STORE_PHONE.replace("-", ""), "BPLC_NM": "가게"}, ensure_ascii=False)
        tool_call = {"type": "tool_use", "name": "Bash", "input": {"command": f"grep '{STORE_PHONE}' rows.json"}}
        lines = [
            make_entry("assistant", [tool_call]),
            make_entry("user", [{"type": "tool_result", "content": f"{response}\n{MOBILE_PHONE}"}]),
            make_entry("assistant", [{"type": "text", "text": f"The store's number {STORE_PHONE} is gone."}]),
        ]
        self.source.write_text("\n".join(lines) + "\n", encoding=ENCODING)
        transcript_text.convert_transcript(str(self.source), str(self.target))
        text = self.target.read_text(encoding=ENCODING)
        copy_lines = (self.folder / "transcript.masked.jsonl").read_text(encoding=ENCODING).splitlines()

        for written in (text, *copy_lines):
            self.assertNotIn(STORE_PHONE[3:], written)
            self.assertNotIn(STORE_PHONE.replace("-", "")[3:], written)
            self.assertNotIn(MOBILE_PHONE[4:], written)
        self.assertEqual(text.count(PHONE_MASK), 2)
        self.assertEqual("\n".join(copy_lines).count(PHONE_MASK), 4)
        self.assertIn("가게", json.loads(copy_lines[1])["message"]["content"][0]["content"])

    def test_the_installed_command_finds_the_shared_rules_beside_the_skills(self) -> None:
        """Runs as the skill's instructions run it, from a copy laid out as the install lays out the Claude folder."""
        installed = self.folder / ".claude"
        script = installed / "skills" / "outside-review" / TRANSCRIPT_SCRIPT.name

        shutil.copytree(REPOSITORY_ROOT / "scripts", installed / "scripts")
        shutil.copytree(TRANSCRIPT_SCRIPT.parent, script.parent)
        finished = subprocess.run(
            [sys.executable, "-I", str(script), str(self.source), str(self.target)],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assertEqual(json.loads(finished.stdout)["entries"], 5)
        self.assertNotIn(CAPTURE_ID[:7], self.target.read_text(encoding=ENCODING))


if __name__ == "__main__":
    unittest.main()
