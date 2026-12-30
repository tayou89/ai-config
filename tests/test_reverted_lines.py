#!/usr/bin/env python3
"""Tests for scripts/reverted_lines.py on small disposable repositories."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from workflow_world import load_script

reverted_lines = load_script("reverted_lines")

BASE = "main"
TASKS = "tasks.md"
OLD_TASKS = "# Tasks\n\n- I20 waits for the design\n- I21 waits for the server\n- I39 open\n"
NEW_TASKS = "# Tasks\n\n- I20 done in #243\n- I21 done in #246\n- I39 open\n"
ENCODING = "utf-8"


class RevertedLinesTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.git("init", "-q", "-b", BASE)
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test")
        self.commit(TASKS, OLD_TASKS, "Docs: add the task list")
        self.git("checkout", "-q", "-b", "older")
        self.git("checkout", "-q", BASE)
        self.fix_commit = self.commit(TASKS, NEW_TASKS, "Docs: mark two tasks done (#243)")

    def git(self, *arguments: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(self.root), *arguments],
            capture_output=True,
            text=True,
            encoding=ENCODING,
            check=True,
        )

        return result.stdout.strip()

    def commit(self, name: str, text: str, message: str) -> str:
        (self.root / name).write_text(text, encoding=ENCODING)
        self.git("add", name)
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def branch_with(self, text: str) -> str:
        self.git("checkout", "-q", "-b", "task", BASE)
        head = self.commit(TASKS, text, "Feat: carry over deferred work")
        self.git("checkout", "-q", BASE)
        return head

    def find(self, head: str, body: str = "") -> tuple[object, ...]:
        return tuple(reverted_lines.find_reverted_changes(self.root, BASE, head, body))

    def test_finds_a_whole_file_copied_from_an_older_branch(self) -> None:
        head = self.branch_with(OLD_TASKS + "- I42 tolerant reader done\n")
        changes = self.find(head)

        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].commit, self.fix_commit)
        self.assertEqual(changes[0].path, TASKS)
        self.assertEqual(changes[0].head_lines, (3, 4))
        self.assertEqual(changes[0].sample, "- I20 waits for the design")
        self.assertEqual(changes[0].pull_request, "243")

    def test_a_body_line_that_says_it_reverts_the_commit_or_its_pull_request_lets_it_pass(self) -> None:
        head = self.branch_with(OLD_TASKS)
        bodies = [
            f"Reverts {self.fix_commit[:7].upper()} on purpose.",
            "되돌림: #243 marked them too early.",
            "#243을 되돌립니다.",
            f"{self.fix_commit[:7]}를 되돌림",
            "This reverts https://github.com/owner/repo/pull/243.",
        ]
        kept = [
            "Reverts #24.",
            "Follows #243.",
            f"Builds on {self.fix_commit[:7]}.\nReverts nothing else.",
            "Reverts the layout of https://example.com/page#243.",
        ]

        self.assertEqual([self.find(head, body) for body in bodies], [(), (), (), (), ()])
        self.assertEqual([len(self.find(head, body)) for body in kept], [1, 1, 1, 1])

    def test_a_copy_over_two_changes_that_share_a_line_is_found(self) -> None:
        older = "Updated: 12-17\n- I20 open\n- I39 open\n"
        self.commit("todo.md", older, "Docs: add the list")
        first = self.commit("todo.md", "Updated: 12-19\n- I20 done\n- I39 open\n", "Docs: close I20 (#243)")
        second = self.commit("todo.md", "Updated: 12-21\n- I20 done\n- I39 done\n", "Docs: close I39 (#246)")
        self.git("checkout", "-q", "-b", "task", BASE)
        head = self.commit("todo.md", older, "Feat: carry over deferred work")
        self.git("checkout", "-q", BASE)

        self.assertEqual(sorted(change.commit for change in self.find(head)), sorted([first, second]))

    def test_a_file_named_outside_ascii_is_read(self) -> None:
        name = "할 일.md"
        self.commit(name, "- I20 waits\n", "Docs: add a Korean list")
        fix = self.commit(name, "- I20 done\n", "Docs: close I20")
        self.git("checkout", "-q", "-b", "task", BASE)
        head = self.commit(name, "- I20 waits\n", "Feat: copy the old list")
        self.git("checkout", "-q", BASE)

        self.assertEqual([(change.commit, change.path) for change in self.find(head)], [(fix, name)])

    def test_histories_without_a_common_commit_share_no_change(self) -> None:
        self.git("checkout", "-q", "--orphan", "lonely")
        self.git("rm", "-rq", "--cached", ".")
        head = self.commit("other.md", "alone\n", "Feat: start over")
        self.git("checkout", "-q", "-f", BASE)

        self.assertEqual(self.find(head), ())

    def test_an_old_line_written_elsewhere_in_a_large_earlier_hunk_does_not_count(self) -> None:
        old = "def read():\n    value = load()\n    if value:\n        return value\n    return None\n"
        new = "def read():\n    return load() or default_value()\n"
        self.commit("reader.py", old, "Feat: add the reader")
        self.commit("reader.py", new, "Refactor: shorten the reader")
        self.git("checkout", "-q", "-b", "task", BASE)
        head = self.commit("reader.py", "def read():\n    return None\n", "Fix: stop reading")
        self.git("checkout", "-q", BASE)

        self.assertEqual(self.find(head), ())

    def test_turning_back_one_line_of_a_larger_change_passes(self) -> None:
        old = "from typing import Iterator\n\ndef rows():\n    return iter_rows()\n"
        new = "from typing import Callable, Iterator\n\ndef rows():\n    return iter_rows(Callable)\n"
        self.commit("rows.py", old, "Feat: add rows")
        self.commit("rows.py", new, "Feat: pass a callback")
        self.git("checkout", "-q", "-b", "task", BASE)
        head = self.commit("rows.py", new.replace("Callable, Iterator", "Iterator"), "Fix: drop an import")
        self.git("checkout", "-q", BASE)

        self.assertEqual(self.find(head), ())

    def test_a_link_or_a_file_turned_into_a_link_is_skipped(self) -> None:
        (self.root / "pointer").symlink_to("first-target-with-words")
        self.git("add", "pointer")
        self.git("commit", "-q", "-m", "Chore: add a pointer")
        (self.root / "pointer").unlink()
        (self.root / "pointer").symlink_to("second-target-with-words")
        self.git("commit", "-q", "-am", "Chore: move the pointer")
        self.git("checkout", "-q", "-b", "task", BASE)
        (self.root / "pointer").unlink()
        (self.root / "pointer").symlink_to("first-target-with-words")
        (self.root / TASKS).unlink()
        (self.root / TASKS).symlink_to("pointer")
        self.git("commit", "-q", "-am", "Chore: point back")
        head = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", BASE)

        self.assertEqual(self.find(head), ())

    def test_a_new_text_for_an_old_line_passes(self) -> None:
        head = self.branch_with(NEW_TASKS.replace("done in #243", "closed after review"))

        self.assertEqual(self.find(head), ())

    def test_deleting_lines_an_earlier_commit_wrote_passes(self) -> None:
        head = self.branch_with("# Tasks\n\n- I39 open\n")

        self.assertEqual(self.find(head), ())

    def test_lines_without_letters_or_digits_do_not_count(self) -> None:
        self.commit("values.txt", "first\n}\nlast\n", "Feat: add values")
        self.commit("values.txt", "first\n]\nlast\n", "Fix: close values with a bracket")
        self.git("checkout", "-q", "-b", "task", BASE)
        head = self.commit("values.txt", "first\n}\nlast\n", "Fix: close values with a brace")
        self.git("checkout", "-q", BASE)

        self.assertEqual(self.find(head), ())

    def test_binary_files_and_odd_bytes_are_read_without_failing(self) -> None:
        (self.root / "image.bin").write_bytes(bytes(range(256)))
        self.git("add", "image.bin")
        self.git("commit", "-q", "-m", "Feat: add an image")
        latin = "caf\xe9 old\n".encode("latin-1")
        (self.root / "latin.txt").write_bytes(latin)
        self.git("add", "latin.txt")
        self.git("commit", "-q", "-m", "Docs: add a note")
        (self.root / "latin.txt").write_bytes("caf\xe9 new\n".encode("latin-1"))
        self.git("commit", "-q", "-am", "Docs: change the note")
        self.git("checkout", "-q", "-b", "task", BASE)
        (self.root / "image.bin").write_bytes(bytes(range(255, -1, -1)))
        (self.root / "latin.txt").write_bytes(latin)
        self.git("commit", "-q", "-am", "Chore: bring back the note")
        head = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", BASE)
        changes = self.find(head)

        self.assertEqual([change.path for change in changes], ["latin.txt"])


if __name__ == "__main__":
    unittest.main()
