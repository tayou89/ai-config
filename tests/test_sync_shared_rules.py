"""Tests for scripts/sync-shared-rules.py.

Each test copies the real script into a temporary repository holding a stand-in
for every registered shared rule, then runs it the way the README and the commit
check do.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_FOLDER = "scripts"
SHARED_RULES_FOLDER = "shared-rules"
SYNC_SCRIPT = REPOSITORY_ROOT / SCRIPTS_FOLDER / "sync-shared-rules.py"
SYNC_SPECIFICATION = importlib.util.spec_from_file_location("sync_shared_rules", SYNC_SCRIPT)
assert SYNC_SPECIFICATION is not None and SYNC_SPECIFICATION.loader is not None
sync_shared_rules = importlib.util.module_from_spec(SYNC_SPECIFICATION)
SYNC_SPECIFICATION.loader.exec_module(sync_shared_rules)
ENCODING = "utf-8"
CHECK_OPTION = "--check"
SOURCE_FILE = "sessions.md"
SKILL_NAME = sync_shared_rules.SKILL_RULES[SOURCE_FILE][0]
REFERENCE_NAME = "closing.md"
REFERENCE_SOURCE = f"{SHARED_RULES_FOLDER}/sessions/{REFERENCE_NAME}"
SIBLING_NAME = "tabs.md"
NOT_MARKDOWN_SOURCE = f"{SHARED_RULES_FOLDER}/sessions/notes.txt"
SIBLING_SOURCE = f"{SHARED_RULES_FOLDER}/sessions/{SIBLING_NAME}"
REFERENCE_TEXT = "# Closing\n\n- Close a finished session.\n"
CHANGED_TEXT = "# Closing\n\n- Close a finished session once its turn ends.\n"
CLAUDE_COPY = f"skills/{SKILL_NAME}/references/{REFERENCE_NAME}"
CODEX_COPY = f"codex/skills/{SKILL_NAME}/references/{REFERENCE_NAME}"
CLAUDE_SIBLING_COPY = f"skills/{SKILL_NAME}/references/{SIBLING_NAME}"
NESTED_LEFTOVER = f"skills/{SKILL_NAME}/references/nested/extra.md"
HAND_WRITTEN_REFERENCE = "skills/git-commit/references/wrapper-steps.md"
STALE_PREFIX = "STALE: "
REMOVED_PREFIX = "REMOVED: "
FINDER_SETTINGS_NAME = ".DS_Store"
GENERATED_NOTICE = f"<!-- Generated from {REFERENCE_SOURCE} by scripts/sync-shared-rules.py -->\n\n"
EXIT_PASSED = 0
EXIT_STALE = 1
EXIT_UNREGISTERED = 3
GIT_NOT_IGNORED = 1
GITIGNORE_NAME = ".gitignore"


class SharedRulesFixture:
    def __init__(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.repository = Path(self._directory.name) / "repository"

    def create(self) -> None:
        (self.repository / SCRIPTS_FOLDER).mkdir(parents=True)
        shutil.copy2(SYNC_SCRIPT, self.repository / SCRIPTS_FOLDER / SYNC_SCRIPT.name)
        for source_file, heading in sync_shared_rules.ALWAYS_RULES.items():
            self.write(f"{SHARED_RULES_FOLDER}/{source_file}", f"{heading.removeprefix('#')}\n\n- A rule.\n")
        for source_file in sync_shared_rules.SKILL_RULES:
            self.write(f"{SHARED_RULES_FOLDER}/{source_file}", f"# {source_file}\n\n- A rule.\n")
        headings = "\n\n".join(sync_shared_rules.ALWAYS_RULES.values())

        self.write("codex/global-instructions.md", f"# Codex\n\n{headings}\n")
        (self.repository / "rules").mkdir()

    def remove(self) -> None:
        self._directory.cleanup()

    def write(self, relative_path: str, text: str) -> None:
        path = self.repository / relative_path

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding=ENCODING)

    def read(self, relative_path: str) -> str:
        return (self.repository / relative_path).read_text(encoding=ENCODING)

    def exists(self, relative_path: str) -> bool:
        return (self.repository / relative_path).exists()

    def run(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, str(self.repository / SCRIPTS_FOLDER / SYNC_SCRIPT.name), *arguments]

        return subprocess.run(command, capture_output=True, text=True, encoding=ENCODING, check=False)


class SyncSharedRulesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = SharedRulesFixture()
        self.addCleanup(self.fixture.remove)
        self.fixture.create()

    def test_writes_reference_copies_for_both_tools(self) -> None:
        self.fixture.write(REFERENCE_SOURCE, REFERENCE_TEXT)
        written = self.fixture.run()
        checked = self.fixture.run(CHECK_OPTION)

        self.assertEqual(written.returncode, EXIT_PASSED, written.stderr)
        self.assertEqual(self.fixture.read(CLAUDE_COPY), GENERATED_NOTICE + REFERENCE_TEXT)
        self.assertEqual(self.fixture.read(CODEX_COPY), GENERATED_NOTICE + REFERENCE_TEXT)
        self.assertEqual(checked.returncode, EXIT_PASSED, checked.stdout)

    def test_check_reports_reference_copies_of_a_changed_source(self) -> None:
        self.fixture.write(REFERENCE_SOURCE, REFERENCE_TEXT)
        self.fixture.run()
        self.fixture.write(REFERENCE_SOURCE, CHANGED_TEXT)
        checked = self.fixture.run(CHECK_OPTION)

        self.assertEqual(checked.returncode, EXIT_STALE)
        self.assertIn(f"{STALE_PREFIX}{CLAUDE_COPY}", checked.stdout)
        self.assertIn(f"{STALE_PREFIX}{CODEX_COPY}", checked.stdout)

    def test_removes_copies_whose_source_is_gone(self) -> None:
        self.fixture.write(REFERENCE_SOURCE, REFERENCE_TEXT)
        self.fixture.run()
        (self.fixture.repository / REFERENCE_SOURCE).unlink()
        checked = self.fixture.run(CHECK_OPTION)
        written = self.fixture.run()
        checked_again = self.fixture.run(CHECK_OPTION)

        self.assertEqual(checked.returncode, EXIT_STALE)
        self.assertIn(f"{STALE_PREFIX}{CLAUDE_COPY}", checked.stdout)
        self.assertIn(f"{REMOVED_PREFIX}{CODEX_COPY}", written.stdout)
        self.assertFalse(self.fixture.exists(CLAUDE_COPY))
        self.assertFalse(self.fixture.exists(CODEX_COPY))
        self.assertEqual(checked_again.returncode, EXIT_PASSED, checked_again.stdout)

    def test_removes_a_references_folder_left_empty(self) -> None:
        self.fixture.write(REFERENCE_SOURCE, REFERENCE_TEXT)
        self.fixture.run()
        (self.fixture.repository / REFERENCE_SOURCE).unlink()
        self.fixture.run()
        self.assertFalse(self.fixture.exists(str(Path(CLAUDE_COPY).parent)))
        self.assertFalse(self.fixture.exists(str(Path(CODEX_COPY).parent)))

    def test_ignores_finder_settings_files(self) -> None:
        self.fixture.write(REFERENCE_SOURCE, REFERENCE_TEXT)
        self.fixture.run()
        self.fixture.write(str(Path(REFERENCE_SOURCE).parent / FINDER_SETTINGS_NAME), "")
        self.fixture.write(str(Path(CLAUDE_COPY).parent / FINDER_SETTINGS_NAME), "")
        checked = self.fixture.run(CHECK_OPTION)

        self.assertEqual(checked.returncode, EXIT_PASSED, checked.stdout + checked.stderr)

    def test_removes_nested_leftovers_and_keeps_a_folder_still_in_use(self) -> None:
        self.fixture.write(REFERENCE_SOURCE, REFERENCE_TEXT)
        self.fixture.write(SIBLING_SOURCE, REFERENCE_TEXT)
        self.fixture.run()
        self.fixture.write(NESTED_LEFTOVER, REFERENCE_TEXT)
        (self.fixture.repository / SIBLING_SOURCE).unlink()
        self.fixture.run()
        self.assertFalse(self.fixture.exists(str(Path(NESTED_LEFTOVER).parent)))
        self.assertFalse(self.fixture.exists(CLAUDE_SIBLING_COPY))
        self.assertTrue(self.fixture.exists(CLAUDE_COPY))

    def test_removes_an_empty_folder_when_every_copy_matches(self) -> None:
        empty_folder = self.fixture.repository / Path(NESTED_LEFTOVER).parent

        self.fixture.run()
        empty_folder.mkdir(parents=True)
        written = self.fixture.run()

        self.assertEqual(written.returncode, EXIT_PASSED, written.stdout + written.stderr)
        self.assertFalse(empty_folder.parent.exists())

    def test_keeps_finder_settings_when_the_last_reference_goes(self) -> None:
        finder_settings = str(Path(CLAUDE_COPY).parent / FINDER_SETTINGS_NAME)

        self.fixture.write(REFERENCE_SOURCE, REFERENCE_TEXT)
        self.fixture.run()
        self.fixture.write(finder_settings, "")
        (self.fixture.repository / REFERENCE_SOURCE).unlink()
        written = self.fixture.run()

        self.assertEqual(written.returncode, EXIT_PASSED, written.stdout + written.stderr)
        self.assertTrue(self.fixture.exists(finder_settings))
        self.assertFalse(self.fixture.exists(CLAUDE_COPY))

    def test_leaves_references_of_a_hand_written_skill(self) -> None:
        self.fixture.write(HAND_WRITTEN_REFERENCE, REFERENCE_TEXT)
        written = self.fixture.run()
        checked = self.fixture.run(CHECK_OPTION)

        self.assertEqual(checked.returncode, EXIT_PASSED, checked.stdout)
        self.assertNotIn(HAND_WRITTEN_REFERENCE, written.stdout)
        self.assertEqual(self.fixture.read(HAND_WRITTEN_REFERENCE), REFERENCE_TEXT)

    def test_repository_ignore_list_keeps_reference_sources(self) -> None:
        shutil.copy2(REPOSITORY_ROOT / GITIGNORE_NAME, self.fixture.repository / GITIGNORE_NAME)
        subprocess.run(["git", "init", "--quiet", str(self.fixture.repository)], check=True)
        command = ["git", "-C", str(self.fixture.repository), "check-ignore", "--quiet", REFERENCE_SOURCE]
        result = subprocess.run(command, capture_output=True, text=True, check=False)

        self.assertEqual(result.returncode, GIT_NOT_IGNORED, result.stderr)

    def test_check_reports_a_hand_written_file_in_a_generated_references_folder(self) -> None:
        self.fixture.run()
        self.fixture.write(CLAUDE_COPY, REFERENCE_TEXT)
        checked = self.fixture.run(CHECK_OPTION)

        self.assertEqual(checked.returncode, EXIT_STALE)
        self.assertIn(f"{STALE_PREFIX}{CLAUDE_COPY}", checked.stdout)

    def test_fails_on_a_folder_no_task_scoped_rule_owns(self) -> None:
        cases = {
            "unknown folder": (f"{SHARED_RULES_FOLDER}/unknown/notes.md", f"{SHARED_RULES_FOLDER}/unknown"),
            "folder of an always-loaded rule": (
                f"{SHARED_RULES_FOLDER}/work-principles/notes.md",
                f"{SHARED_RULES_FOLDER}/work-principles",
            ),
            "file that is not Markdown": (NOT_MARKDOWN_SOURCE, NOT_MARKDOWN_SOURCE),
            "nested folder": (
                f"{SHARED_RULES_FOLDER}/sessions/deeper/notes.md",
                f"{SHARED_RULES_FOLDER}/sessions/deeper",
            ),
        }

        for case, (relative_path, named_path) in cases.items():
            with self.subTest(case):
                self.fixture.write(relative_path, REFERENCE_TEXT)
                result = self.fixture.run(CHECK_OPTION)

                shutil.rmtree(self.fixture.repository.joinpath(*Path(relative_path).parts[:2]))
                self.assertEqual(result.returncode, EXIT_UNREGISTERED)
                self.assertIn(named_path, result.stderr)


if __name__ == "__main__":
    unittest.main()
