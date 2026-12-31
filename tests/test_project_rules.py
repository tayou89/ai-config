#!/usr/bin/env python3
"""Tests for scripts/project_rules.py: the role list's titles and the project master's titles (2026-12-31)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from workflow_world import load_script

project_rules = load_script("project_rules")
pr_merge = load_script("pr-merge")

ENCODING = "utf-8"
MASTER = "ai-config master"
OLD_MASTER = "설정 관리 마스터"
RENAMING_ITEMS = (f"- `{MASTER}`: the project master.", f"- `{OLD_MASTER}` (earlier title): until the tab shows it.")


class RoleListTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        (self.root / ".git").mkdir()

    def tearDown(self) -> None:
        self.folder.cleanup()

    def write_rules(self, *items: str, name: str = "AGENTS.md") -> None:
        text = "\n".join(
            ["# Rules", "", "## Role sessions (decisions)", "", *items, "", "## Next", "", "- `not a role`"]
        )

        (self.root / name).write_text(text, encoding=ENCODING)

    def test_an_earlier_title_still_counts_as_a_listed_role(self) -> None:
        self.write_rules(*RENAMING_ITEMS)

        self.assertEqual(project_rules.list_role_titles(self.root), {MASTER, OLD_MASTER})
        self.assertEqual(project_rules.list_not_main_role_titles(self.root), set())

    def test_the_master_is_the_first_unmarked_item_with_its_earlier_titles_below(self) -> None:
        self.write_rules(
            *RENAMING_ITEMS, "- `design`: a role still open.", "- `old design` (Earlier Title): its old one."
        )

        self.assertEqual(project_rules.read_master_titles(self.root), project_rules.MasterTitles(MASTER, (OLD_MASTER,)))

    def test_a_set_apart_role_listed_first_is_not_the_master(self) -> None:
        self.write_rules("- `writer` (not main): kept apart.", f"- `{MASTER}`: the project master.")

        self.assertEqual(project_rules.read_master_titles(self.root), project_rules.MasterTitles(MASTER, ()))
        self.assertEqual(project_rules.list_not_main_role_titles(self.root), {"writer"})

    def test_an_earlier_title_without_its_new_one_above_names_no_earlier_title(self) -> None:
        self.write_rules(f"- `{OLD_MASTER}` (earlier title): old.", f"- `{MASTER}`: the project master.")

        self.assertEqual(project_rules.read_master_titles(self.root), project_rules.MasterTitles(MASTER, ()))

    def test_marks_stand_in_either_order_and_a_set_apart_earlier_title_is_not_the_masters(self) -> None:
        self.write_rules(
            f"- `{MASTER}`: the project master.",
            "- `old writer` (earlier title) (not main): a set-apart role's old title.",
            "- `writer` (not main): kept apart.",
            "- `older writer` (Not Main) (Earlier Title): another old title.",
        )

        self.assertEqual(project_rules.read_master_titles(self.root), project_rules.MasterTitles(MASTER, ()))
        self.assertEqual(project_rules.list_not_main_role_titles(self.root), {"old writer", "writer", "older writer"})

    def test_an_unknown_parenthetical_before_not_main_keeps_its_old_reading(self) -> None:
        self.write_rules(f"- `{MASTER}`: the master.", "- `writer` (draft) (not main): kept apart.")

        self.assertEqual(project_rules.list_not_main_role_titles(self.root), set())

    def test_a_blank_title_is_never_the_master_and_titles_are_not_repeated(self) -> None:
        self.write_rules(
            "- `  `: blank.",
            *RENAMING_ITEMS,
            f"- `{OLD_MASTER}` (earlier title): twice.",
            f"- `{MASTER}` (earlier title): same.",
        )

        self.assertEqual(project_rules.read_master_titles(self.root), project_rules.MasterTitles(MASTER, (OLD_MASTER,)))
        self.assertIn("", project_rules.list_role_titles(self.root))

    def test_an_earlier_title_in_another_list_or_file_does_not_join_the_master(self) -> None:
        self.write_rules(f"- `{MASTER}`: the master.")
        (self.root / "CLAUDE.md").write_text(
            f"## Role sessions\n\n- `{OLD_MASTER}` (earlier title): elsewhere.\n", encoding=ENCODING
        )

        self.assertEqual(project_rules.read_master_titles(self.root), project_rules.MasterTitles(MASTER, ()))

    def test_a_second_role_list_in_one_file_starts_apart(self) -> None:
        text = (
            f"## Role sessions\n\n- `{MASTER}`: master.\n\n## Role sessions\n\n- `{OLD_MASTER}` (earlier title): x.\n"
        )

        (self.root / "AGENTS.md").write_text(text, encoding=ENCODING)
        self.assertEqual(project_rules.read_master_titles(self.root), project_rules.MasterTitles(MASTER, ()))

    def test_no_role_list_or_only_marked_items_name_no_master(self) -> None:
        self.assertIsNone(project_rules.read_master_titles(self.root))
        self.write_rules("- `writer` (not main): kept apart.")
        self.assertIsNone(project_rules.read_master_titles(self.root))

    def test_a_subfolder_reads_its_repository_rules(self) -> None:
        subfolder = self.root / "site" / "pages"

        subfolder.mkdir(parents=True)
        self.write_rules(*RENAMING_ITEMS, name="CLAUDE.md")
        self.assertEqual(project_rules.read_master_titles(subfolder), project_rules.MasterTitles(MASTER, (OLD_MASTER,)))

    def test_a_blank_earlier_title_ends_the_masters_earlier_titles(self) -> None:
        self.write_rules(
            f"- `{MASTER}`: the master.", "- ` ` (earlier title): blank.", f"- `{OLD_MASTER}` (earlier title): old."
        )

        self.assertEqual(project_rules.read_master_titles(self.root), project_rules.MasterTitles(MASTER, ()))

    def test_the_merge_tool_names_the_current_master_or_the_role(self) -> None:
        self.assertEqual(pr_merge.read_master_title(self.root), pr_merge.DEFAULT_OWNER)
        self.write_rules(*RENAMING_ITEMS, "- `design`: a role still open under the master.")
        self.assertEqual(pr_merge.read_master_title(self.root), MASTER)


if __name__ == "__main__":
    unittest.main()
