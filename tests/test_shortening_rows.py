"""Tests for the tool that numbers removed or reworded rule clauses to start a shortening table."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
ROWS_SCRIPT = REPOSITORY_ROOT / "scripts" / "shortening_rows.py"
GIT_PREFIX = "GIT_"
GIT_SETTINGS = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}
QUIET = "-q"
RULE = "shared-rules/sample.md"
CODEX_COPY = "codex/global-instructions.md"
GENERATED_COPY = "skills/sample/SKILL.md"
BASE_RULE = """\
# Sample rules

- Keep the link in the reply; give an absolute path for a file outside the folder.
- Never merge without the checks.
- Ask before deleting (decision 2026-11-01).
"""
CHANGED_RULE = """\
# Sample rules, shorter

- Keep the link in the reply.
- Ask before deleting (decision 2026-11-20).
"""
BASE_CODEX = "# Codex\n\n- Never merge without the checks.\n- Answer in Korean.\n"
CHANGED_CODEX = "# Codex\n\n- Answer in Korean.\n"
UNNUMBERED_NOTE = "> 날짜 표시, 띄어쓰기, 대소문자만 바뀐 줄 1곳은 번호를 받지 않았습니다(같은 줄은 한 번만 셈)."
GENERATED_HEADER = (
    "---\nname: sample\ndescription: Sample rules.\n---\n\n"
    "<!-- Generated from shared-rules/sample.md by scripts/sync-shared-rules.py -->\n\n"
)
MARKER = re.compile(r"^<!-- shortening-rows (\w+)\.\.(\w+) (\d+) -->$")
LONG_RULE = "# Rules\n\n" + "".join(f"- Keep rule number {number} in place.\n" for number in range(1, 11))
CLAUSE_RULE = "clauses.md"
BASE_CLAUSES = """\
# Rules

- Ask before deleting files.
- Use links (a file, a page: both clickable); never bare paths.
- Review the draft (decision 2026-11-01, only for drafts).
- Keep the summary short (decision 2026-11-02).
"""
CHANGED_CLAUSES = """\
# Rules

- Ask before deleting files, unless the user asks.
- Review the draft (decision 2026-11-01).
- keep the summary short (decisions 2026-11-02, 11-26).
"""
ADAPTED_COPY = "codex/skills/sample/SKILL.md"
ADAPTED_TEXT = """\
<!-- Adapted from skills/sample/SKILL.md at abc1234 -->

- Answer in Korean.
<!-- Left out on purpose: the merge rule. -->
"""


class ShorteningRowsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.repository = Path(self.directory.name)
        self.environment = {name: value for name, value in os.environ.items() if not name.startswith(GIT_PREFIX)}

        self.environment.update(GIT_SETTINGS)
        self._run_git("init", QUIET)
        self._write_files(BASE_RULE, BASE_CODEX)
        self._commit_all("base")
        self._write_files(CHANGED_RULE, CHANGED_CODEX)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_removed_and_reworded_clauses_get_numbers_against_the_working_tree(self) -> None:
        result = self._run_rows("--base", "HEAD")
        lines = result.stdout.splitlines()
        marker = MARKER.match(lines[0])

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(marker.group(2, 3) if marker else None, ("worktree", "2"))
        self.assertEqual(lines[1:3], ["| 지우거나 고친 의무 | 남는 문장 | 자리와 읽는 경로 | 사례 |", "| --- | --- | --- | --- |"])
        self.assertIn(f'> 1. "Never merge without the checks." — {CODEX_COPY} 3줄, {RULE} 4줄', lines)
        self.assertIn(f'> 2. "give an absolute path for a file outside the folder." — {RULE} 3줄', lines)
        self.assertIn(UNNUMBERED_NOTE, lines)

    def test_kept_clauses_headings_and_generated_copies_get_no_number(self) -> None:
        output = self._run_rows("--base", "HEAD").stdout

        self.assertNotIn("Keep the link in the reply", output)
        self.assertNotIn("Sample rules", output)
        self.assertNotIn(GENERATED_COPY, output)

    def test_a_committed_head_and_the_english_labels(self) -> None:
        self._run_git("commit", QUIET, "-am", "shorten")
        result = self._run_rows("--base", "HEAD~1", "--head", "HEAD", "--english")
        lines = result.stdout.splitlines()
        marker = MARKER.match(lines[0])

        self.assertEqual(marker.group(3) if marker else None, "2")
        self.assertNotEqual(marker.group(2) if marker else None, "worktree")
        self.assertEqual(lines[1], "| requirement | surviving text | place and reading path | case |")
        self.assertIn(f'> 1. "Never merge without the checks." — {CODEX_COPY} line 3, {RULE} line 4', lines)

    def test_an_unknown_base_is_reported(self) -> None:
        result = self._run_rows("--base", "no-such-revision")

        self.assertEqual((result.returncode, result.stdout), (2, ""))
        self.assertIn("git failed", result.stderr)

    def test_the_default_base_is_where_the_branch_left_the_upstream(self) -> None:
        self._run_git("checkout", QUIET, "-b", "work")
        self._commit_all("shorten")
        self._run_git("checkout", QUIET, "HEAD~1")
        self._write({RULE: BASE_RULE + "- Added upstream later.\n"})
        self._commit_all("upstream")
        self._run_git("update-ref", "refs/remotes/origin/main", "HEAD")
        self._run_git("checkout", QUIET, "work")
        result = self._run_rows()
        marker = MARKER.match(result.stdout.splitlines()[0]) if result.stdout else None

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(marker.group(3) if marker else None, "2")
        self.assertNotIn("Added upstream", result.stdout)

    def test_a_renamed_file_keeps_its_removed_clauses(self) -> None:
        old_path = "shared-rules/long rules.md"
        new_path = "shared-rules/moved rules.md"

        self._commit_all("shorten")
        self._write({old_path: LONG_RULE})
        self._commit_all("long")
        self._run_git("mv", old_path, new_path)
        self._write({new_path: LONG_RULE.replace("- Keep rule number 4 in place.\n", "")})
        lines = self._run_rows("--base", "HEAD").stdout.splitlines()
        marker = MARKER.match(lines[0]) if lines else None

        self.assertEqual(marker.group(3) if marker else None, "1")
        self.assertIn(f'> 1. "Keep rule number 4 in place." — {old_path} 6줄', lines)

    def test_clauses_are_compared_one_by_one(self) -> None:
        self._commit_all("shorten")
        self._write({CLAUSE_RULE: BASE_CLAUSES})
        self._commit_all("clauses")
        self._write({CLAUSE_RULE: CHANGED_CLAUSES})
        lines = self._run_rows("--base", "HEAD").stdout.splitlines()
        items = [line.split(" — ")[0] for line in lines if re.match(r"^> \d+\. ", line)]

        self.assertEqual(
            items,
            [
                '> 1. "Ask before deleting files."',
                '> 2. "Use links (a file, a page: both clickable)"',
                '> 3. "never bare paths."',
                '> 4. "Review the draft (decision 2026-11-01, only for drafts)."',
            ],
        )
        self.assertIn(UNNUMBERED_NOTE, lines)

    def test_a_deleted_file_gives_every_clause_but_its_source_pointer(self) -> None:
        self._commit_all("shorten")
        self._write({ADAPTED_COPY: ADAPTED_TEXT})
        self._commit_all("adapted")
        (self.repository / ADAPTED_COPY).unlink()
        output = self._run_rows("--base", "HEAD").stdout
        marker = MARKER.match(output.splitlines()[0]) if output else None

        self.assertEqual(marker.group(3) if marker else None, "3")
        self.assertIn(f'"Answer in Korean." — {ADAPTED_COPY} 3줄', output)
        self.assertIn('"the merge rule."', output)
        self.assertNotIn("Adapted from", output)

    def _write_files(self, rule: str, codex: str) -> None:
        self._write({RULE: rule, CODEX_COPY: codex, GENERATED_COPY: GENERATED_HEADER + rule})

    def _write(self, files: dict[str, str]) -> None:
        for relative, text in files.items():
            target = self.repository / relative

            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")

    def _commit_all(self, message: str) -> None:
        self._run_git("add", "-A")
        self._run_git("commit", QUIET, "-m", message)

    def _run_git(self, *arguments: str) -> None:
        subprocess.run(["git", *arguments], cwd=self.repository, env=self.environment, capture_output=True, check=True)

    def _run_rows(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(ROWS_SCRIPT), *arguments],
            cwd=self.repository,
            env=self.environment,
            capture_output=True,
            text=True,
            check=False,
        )


if __name__ == "__main__":
    unittest.main()
