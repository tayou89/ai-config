#!/usr/bin/env python3
"""Tests for scripts/worktree_links.py: notes links into a removed worktree are pointed at the original checkout."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import SCRIPTS_DIRECTORY, load_script

links = load_script("worktree_links")
atomic_write = load_script("atomic_write")

ENCODING = "utf-8"
WORKTREE_NAME = "agent-a1"
INNER_FILE = "scripts/tool.py"
OTHER_FILE = "README.md"
MISSING_FILE = "scripts/gone.py"
NOTE_MODE = 0o640
APPLY_OPTION = "--apply"
FENCE = "\x60\x60\x60"
TICK = "\x60"


class _NotesWorld:
    """A repository folder with a worktree folder and a notes folder on disk; no Git runs here."""

    def __init__(self) -> None:
        self._folder = tempfile.TemporaryDirectory()
        self.root = Path(self._folder.name).resolve()
        self.original = self.root / "my repo"
        self.worktree = self.original / ".claude" / "worktrees" / WORKTREE_NAME
        self.notes = self.root / "session-notes"
        for folder in (self.original / ".git", self.worktree / "scripts", self.original / "scripts", self.notes):
            folder.mkdir(parents=True)
        for base in (self.original, self.worktree):
            (base / INNER_FILE).write_text("print()\n", encoding=ENCODING)
            (base / OTHER_FILE).write_text("read me\n", encoding=ENCODING)

    def close(self) -> None:
        self._folder.cleanup()

    def url(self, base: Path, inner: str) -> str:
        return "file://" + f"{base}/{inner}".replace(" ", "%20")

    def write_note(self, name: str, text: str) -> Path:
        path = self.notes / name

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding=ENCODING)
        return path

    def point(self) -> Any:
        return links.point_links_to_original(self.worktree, self.original, self.is_held, self.notes)

    def preview(self) -> Any:
        return links.preview_links_to_original(self.worktree, self.original, self.is_held, self.notes)

    def run_tool(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPTS_DIRECTORY / "worktree_links.py"), *arguments],
            env={**os.environ, "HOME": str(self.root)},
            capture_output=True,
            text=True,
            encoding=ENCODING,
            timeout=60,
            check=False,
        )

    def is_held(self, inner_path: str) -> bool:
        return (self.original / inner_path).exists()


class LinkFormTest(unittest.TestCase):
    """Only link destinations change, and only their worktree part."""

    def setUp(self) -> None:
        self.world = _NotesWorld()
        self.addCleanup(self.world.close)
        self.old = self.world.url(self.world.worktree, INNER_FILE)
        self.new = self.world.url(self.world.original, INNER_FILE)

    def test_link_forms_point_at_the_original_and_keep_their_tails(self) -> None:
        plain = f"{self.world.worktree}/{INNER_FILE}"
        text = "\n".join(
            [
                f"- [tool]({self.old}) line 33",
                f'- [tool]({self.old}#L3-L9 "title")',
                f"- [tool](<{plain}>)",
                f"- ![shot]({self.old})",
                f"[ref]: {self.old}",
                f"- <{self.old}>",
                f"| a | [tool]({self.old}) |",
                "",
            ]
        )
        expected = text.replace(self.old, self.new).replace(plain, f"{self.world.original}/{INNER_FILE}")
        note = self.world.write_note("report.md", text)
        change = self.world.point()

        self.assertEqual(note.read_text(encoding=ENCODING), expected)
        self.assertEqual(change.count_moved(), 7)
        self.assertEqual(change.count_left(), 0)

    def test_code_bare_paths_and_other_folders_stay(self) -> None:
        other = self.world.url(self.world.original / ".claude" / "worktrees" / "agent-b2", INNER_FILE)
        lookalike = self.world.url(self.world.original / ".claude" / "worktrees" / f"{WORKTREE_NAME}x", INNER_FILE)
        text = "\n".join(
            [
                FENCE,
                f"[tool]({self.old})",
                FENCE,
                "~~~",
                f"[tool]({self.old})",
                "~~~",
                f"{TICK}[tool]({self.old}){TICK} and {TICK}{TICK}[tool]({self.old}){TICK}{TICK}",
                f"bare {self.world.worktree}/{INNER_FILE}",
                f"[other]({other}) [lookalike]({lookalike})",
                "",
            ]
        )
        note = self.world.write_note("report.md", text)
        change = self.world.point()

        self.assertEqual(note.read_text(encoding=ENCODING), text)
        self.assertEqual(change.count_moved(), 0)

    def test_code_in_callouts_lists_and_spans_over_lines_stays(self) -> None:
        text = "\n".join(
            [
                "> [!note]- record",
                f"> {FENCE}",
                f"> [tool]({self.old})",
                f"> {FENCE}",
                "",
                f"- item\n    {FENCE}\n    [tool]({self.old})\n    {FENCE}",
                "",
                f"{TICK}start of code",
                f"[tool]({self.old}) end{TICK}",
                "",
            ]
        )
        note = self.world.write_note("report.md", text)

        self.world.point()
        self.assertEqual(note.read_text(encoding=ENCODING), text)

    def test_escaped_unclosed_and_titled_lookalikes_stay(self) -> None:
        other = self.world.url(self.world.original, OTHER_FILE)
        text = "\n".join(
            [
                f"\\[tool\\]({self.old})",
                f"[tool]({self.old} and prose without a closing parenthesis",
                f'[other]({other} "see <{self.old}>")',
                f'[ref]: {other} "see <{self.old}>"',
                "",
            ]
        )
        note = self.world.write_note("report.md", text)

        self.world.point()
        self.assertEqual(note.read_text(encoding=ENCODING), text)

    def test_a_link_inside_an_autolink_and_an_escaped_backslash_label(self) -> None:
        inner = self.world.url(self.world.worktree, OTHER_FILE)
        text = f"<{self.old}#x]({inner})>\n[tool\\\\]({self.old})\n"
        expected = f"<{self.new}#x]({inner})>\n[tool\\\\]({self.new})\n"
        note = self.world.write_note("report.md", text)
        change = self.world.point()

        self.assertEqual(note.read_text(encoding=ENCODING), expected)
        self.assertEqual(change.count_moved(), 2)

    def test_a_folder_link_with_a_closing_separator_moves(self) -> None:
        text = f"[scripts]({self.world.url(self.world.worktree, 'scripts/')})\n"
        note = self.world.write_note("report.md", text)

        self.world.point()
        self.assertEqual(
            note.read_text(encoding=ENCODING), f"[scripts]({self.world.url(self.world.original, 'scripts/')})\n"
        )

    def test_a_path_holding_a_nul_is_no_link(self) -> None:
        text = f"[tool]({self.old}%00)\n"
        note = self.world.write_note("report.md", text)
        change = self.world.point()

        self.assertEqual(note.read_text(encoding=ENCODING), text)
        self.assertEqual(change.count_left(), 0)

    def test_a_link_that_climbs_out_with_dots_is_left(self) -> None:
        climbing = f"{self.world.url(self.world.worktree, '')}../../../{OTHER_FILE}"
        text = f"[climb]({climbing})\n"
        note = self.world.write_note("report.md", text)
        change = self.world.point()

        self.assertEqual(note.read_text(encoding=ENCODING), text)
        self.assertEqual(change.count_left(), 1)

    def test_a_link_after_a_closed_fence_moves(self) -> None:
        text = f"{FENCE}python\ncode\n{FENCE}\n[tool]({self.old})\n"
        note = self.world.write_note("report.md", text)

        self.world.point()
        self.assertEqual(note.read_text(encoding=ENCODING), text.replace(self.old, self.new))

    def test_links_whose_file_the_original_lacks_or_to_the_folder_itself_are_left_and_listed(self) -> None:
        missing = self.world.url(self.world.worktree, MISSING_FILE)
        folder = "file://" + str(self.world.worktree).replace(" ", "%20")
        text = f"[gone]({missing}) [folder]({folder})\n"
        note = self.world.write_note("report.md", text)
        change = self.world.point()

        self.assertEqual(note.read_text(encoding=ENCODING), text)
        self.assertEqual(change.count_left(), 2)
        self.assertIn("Left 2 link(s) that name the worktree folder itself", links.describe_change(change, True))

    def test_without_apply_nothing_changes(self) -> None:
        text = f"[tool]({self.old})\n"
        note = self.world.write_note("report.md", text)
        change = self.world.preview()

        self.assertEqual(note.read_text(encoding=ENCODING), text)
        self.assertEqual(change.count_moved(), 1)
        self.assertIn("Would point 1", links.describe_change(change, False))


class WorktreeOutsideTest(unittest.TestCase):
    """A worktree outside the original checkout, such as an Orca workspace, and a path written through a link."""

    def setUp(self) -> None:
        self.world = _NotesWorld()
        self.addCleanup(self.world.close)

    def test_a_worktree_elsewhere_points_at_the_original_checkout(self) -> None:
        elsewhere = self.world.root / "workspaces" / "task-b"

        (elsewhere / "scripts").mkdir(parents=True)
        (elsewhere / INNER_FILE).write_text("print()\n", encoding=ENCODING)
        text = f"[tool]({self.world.url(elsewhere, INNER_FILE)}) line 2\n"
        note = self.world.write_note("report.md", text)
        links.point_links_to_original(elsewhere, self.world.original, self.world.is_held, self.world.notes)
        self.assertEqual(
            note.read_text(encoding=ENCODING), f"[tool]({self.world.url(self.world.original, INNER_FILE)}) line 2\n"
        )

    def test_a_plain_path_the_original_folder_name_would_break_is_left(self) -> None:
        elsewhere = self.world.root / "workspaces" / "task-b"
        text = f"[tool]({elsewhere}/{INNER_FILE})\n"

        (elsewhere / "scripts").mkdir(parents=True)
        (elsewhere / INNER_FILE).write_text("print()\n", encoding=ENCODING)
        note = self.world.write_note("report.md", text)
        change = links.point_links_to_original(elsewhere, self.world.original, self.world.is_held, self.world.notes)

        self.assertEqual(note.read_text(encoding=ENCODING), text)
        self.assertEqual(change.count_left(), 1)

    def test_a_path_written_through_a_linked_folder_keeps_its_written_form(self) -> None:
        alias = self.world.root / "alias"

        alias.symlink_to(self.world.original)
        written = self.world.url(alias / ".claude" / "worktrees" / WORKTREE_NAME, INNER_FILE)
        note = self.world.write_note("report.md", f"[tool]({written})\n")
        self.world.point()
        self.assertEqual(note.read_text(encoding=ENCODING), f"[tool]({self.world.url(alias, INNER_FILE)})\n")


class NotesSelectionTest(unittest.TestCase):
    """Review records and backups keep what they recorded; notes a session wrote are changed. A reviewer's answer may
    carry any name and need not have a brief beside it (2026-12-30: 47 such answers in the notes)."""

    def setUp(self) -> None:
        self.world = _NotesWorld()
        self.addCleanup(self.world.close)
        self.text = f"[tool]({self.world.url(self.world.worktree, INNER_FILE)})\n"

    def test_review_records_backups_and_hidden_folders_stay(self) -> None:
        kept = [
            "proj/reviews/review-brief-topic.md",
            "proj/reviews/review-topic.md",
            "proj/reviews/review-topic-answer.md",
            "proj/reviews/review-topic.answer.md",
            "proj/reviews/review-result-topic-round1.md",
            "proj/reviews/review-git-meaning-2026-11-26.md",
            "proj/reviews/plan-snapshot-v1.md",
            "proj/reviews/captures/notes.md",
            "proj/Reviews/draft.md",
            "proj/review-plan-topic-2026-12-27.md",
            "proj/Review-topic.md",
            "proj/codex-brief-topic.md",
            "proj/codex-result-topic.md",
            "proj/transcript-topic.md",
            "proj/notes-backup/report.md",
            "proj/backups/report.md",
            "proj/.obsidian/report.md",
            "proj/report.txt",
        ]
        notes = [self.world.write_note(name, self.text) for name in kept]

        self.world.point()
        self.assertEqual([note.read_text(encoding=ENCODING) for note in notes], [self.text] * len(kept))

    def test_reports_plans_packets_and_the_index_change(self) -> None:
        changed = [
            "proj/INDEX.md",
            "proj/report-2026-12-30.md",
            "proj/reviewed-plan-2026-11-29.md",
            "proj/plans/plan-task.md",
            "proj/reviews/review-packet-topic.md",
            "proj/review-packet-topic.md",
            "proj/previews/report.md",
            "proj/plans/backup-plan/plan-step.md",
        ]
        notes = [self.world.write_note(name, self.text) for name in changed]

        self.world.write_note("proj/reviews/review-brief-topic.md", self.text)
        self.world.point()
        self.assertNotIn(WORKTREE_NAME, "".join(note.read_text(encoding=ENCODING) for note in notes))

    def test_a_reviews_folder_given_by_a_relative_path_or_a_link_stays(self) -> None:
        snapshot = self.world.write_note("proj/reviews/plan-snapshot-v1.md", self.text)
        alias = self.world.notes / "proj" / "latest"

        alias.symlink_to(snapshot.parent)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(snapshot.parent)

        for root in (Path("."), alias):
            links.point_links_to_original(self.world.worktree, self.world.original, self.world.is_held, root)
        self.assertEqual(snapshot.read_text(encoding=ENCODING), self.text)

    def test_a_linked_note_is_not_followed(self) -> None:
        real = self.world.root / "elsewhere.md"

        real.write_text(self.text, encoding=ENCODING)
        (self.world.notes / "linked.md").symlink_to(real)
        self.world.point()
        self.assertEqual(real.read_text(encoding=ENCODING), self.text)


class ConcurrentWriterTest(unittest.TestCase):
    """Another session's write between the read and the rename is kept."""

    def setUp(self) -> None:
        self.world = _NotesWorld()
        self.addCleanup(self.world.close)
        self.old = self.world.url(self.world.worktree, INNER_FILE)
        self.note = self.world.write_note("INDEX.md", f"[tool]({self.old})\n")
        self.note.chmod(NOTE_MODE)

    def test_a_write_before_the_rename_is_kept_and_the_link_still_moves(self) -> None:
        original_replace = atomic_write.replace_file_if_unchanged
        calls: list[int] = []

        def write_first(path: Path, expected: bytes, data: bytes) -> bool:
            if not calls:
                with path.open("a", encoding=ENCODING) as opened:
                    opened.write("| row another session added |\n")
            calls.append(1)
            return bool(original_replace(path, expected, data))

        with mock.patch.object(links, "replace_file_if_unchanged", write_first):
            change = self.world.point()
        text = self.note.read_text(encoding=ENCODING)

        self.assertIn("row another session added", text)
        self.assertNotIn(WORKTREE_NAME, text)
        self.assertEqual(len(calls), 2)
        self.assertEqual(change.list_busy(), [])
        self.assertEqual(stat.S_IMODE(self.note.stat().st_mode), NOTE_MODE)

    def test_a_note_that_keeps_changing_is_left_and_named(self) -> None:
        def write_always(path: Path, expected: bytes, data: bytes) -> bool:
            with path.open("a", encoding=ENCODING) as opened:
                opened.write("more\n")
            return bool(atomic_write.replace_file_if_unchanged(path, expected, data))

        with mock.patch.object(links, "replace_file_if_unchanged", write_always):
            change = self.world.point()

        self.assertIn(WORKTREE_NAME, self.note.read_text(encoding=ENCODING))
        self.assertEqual(change.list_busy(), [self.note])
        self.assertEqual(change.count_moved(), 0)
        self.assertIn("Pointed 0 notes link(s)", links.describe_change(change, True))
        self.assertIn("another writer kept changing", links.describe_change(change, True))
        self.assertEqual([path.name for path in self.note.parent.iterdir()], [self.note.name])


class ReplaceIfUnchangedTest(unittest.TestCase):
    def test_a_link_is_never_turned_into_a_file(self) -> None:
        world = _NotesWorld()
        real = world.write_note("real.md", "old\n")
        linked = world.notes / "linked.md"

        self.addCleanup(world.close)
        linked.symlink_to(real)
        self.assertFalse(atomic_write.replace_file_if_unchanged(linked, b"old\n", b"new\n"))
        self.assertTrue(linked.is_symlink())
        self.assertEqual(real.read_text(encoding=ENCODING), "old\n")


class ManualToolTest(unittest.TestCase):
    """By hand it points links into worktrees that are gone, only at files the original checkout has."""

    def setUp(self) -> None:
        self.world = _NotesWorld()
        self.addCleanup(self.world.close)
        self.text = (
            f"[tool]({self.world.url(self.world.worktree, INNER_FILE)}) "
            f"[gone]({self.world.url(self.world.worktree, MISSING_FILE)})\n"
        )
        self.note = self.world.write_note("proj/report.md", self.text)

    def test_a_live_worktree_is_left_alone(self) -> None:
        result = self.world.run_tool(APPLY_OPTION, str(self.world.notes))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.note.read_text(encoding=ENCODING), self.text)

    def test_a_folder_that_is_no_git_checkout_is_left_alone(self) -> None:
        shutil.rmtree(self.world.worktree)
        (self.world.original / ".git").rmdir()
        result = self.world.run_tool(APPLY_OPTION, str(self.world.notes))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.note.read_text(encoding=ENCODING), self.text)

    def test_a_missing_folder_is_an_error_not_an_empty_run(self) -> None:
        result = self.world.run_tool(APPLY_OPTION, str(self.world.root / "ai-config"))

        self.assertEqual(result.returncode, 2)
        self.assertIn("No such notes folder", result.stderr)

    def test_a_log_it_cannot_write_stops_it_before_any_note_changes(self) -> None:
        shutil.rmtree(self.world.worktree)
        result = self.world.run_tool(
            APPLY_OPTION, "--log", str(self.world.root / "no-folder" / "log.jsonl"), str(self.world.notes)
        )

        self.assertEqual(result.returncode, 2)
        self.assertIn("Could not write the log", result.stderr)
        self.assertEqual(self.note.read_text(encoding=ENCODING), self.text)

    def test_a_worktree_folder_it_may_not_look_into_counts_as_present(self) -> None:
        worktrees = self.world.worktree.parent

        worktrees.chmod(0)
        self.addCleanup(worktrees.chmod, stat.S_IRWXU)
        result = self.world.run_tool(APPLY_OPTION, str(self.world.notes))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.note.read_text(encoding=ENCODING), self.text)

    def test_a_notes_folder_it_cannot_list_is_named(self) -> None:
        closed = self.world.notes / "closed"

        closed.mkdir()
        closed.chmod(0)
        self.addCleanup(closed.chmod, stat.S_IRWXU)
        result = self.world.run_tool(str(self.world.notes))

        self.assertEqual(result.returncode, 2)
        self.assertIn(f"Could not read or change {closed}", result.stdout)

    def test_preview_changes_nothing_and_apply_points_links_at_the_original(self) -> None:
        shutil.rmtree(self.world.worktree)
        log = self.world.root / "apply-log.jsonl"
        before = self.note.read_bytes()
        preview = self.world.run_tool(str(self.world.notes))
        unchanged = self.note.read_text(encoding=ENCODING)
        applied = self.world.run_tool(APPLY_OPTION, "--log", str(log), str(self.world.notes))
        entry = json.loads(log.read_text(encoding=ENCODING))
        expected = self.text.replace(
            self.world.url(self.world.worktree, INNER_FILE), self.world.url(self.world.original, INNER_FILE)
        )

        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn("Would point 1", preview.stdout)
        self.assertEqual(unchanged, self.text)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn("Left 1 link(s)", applied.stdout)
        self.assertEqual(self.note.read_text(encoding=ENCODING), expected)
        self.assertEqual(entry["before_sha256"], hashlib.sha256(before).hexdigest())
        self.assertEqual(entry["after_sha256"], hashlib.sha256(self.note.read_bytes()).hexdigest())
        self.assertEqual(entry["moved"], 1)


if __name__ == "__main__":
    unittest.main()
