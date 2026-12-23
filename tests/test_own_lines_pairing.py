"""Which session a line belongs to when a write's diff has to choose between lines of the same text.

The records keep each write's whole file before and after, not which line moved, so where lines of one text sit
beside or across another session's uncommitted lines, the diff's choice of which copy it keeps decides whose line
each copy is. A session's write that moved another session's lines past a long block once made them its own and
committed them without asking (17 of 300 random histories, 2026-12-23). These tests hold that the choices the commit
asks about do ask, in both directions (a line that may be another session's, a removal that may be another
session's), that the dialog lists them, and that moves of lines no other session owns still commit without asking.
Some choices still pass unasked: another session's removal of a line of the same text with a line of other text
between them, which the plan for this change counts.

Run: python3 -m unittest discover -s tests -p test_own_lines_pairing.py
"""

from __future__ import annotations

import importlib.util
import random
import sys
import unittest
from collections import Counter
from pathlib import Path

SCRIPTS_DIRECTORY = Path(__file__).resolve().parent.parent / "scripts"
OWN_LINES_SPECIFICATION = importlib.util.spec_from_file_location("own_lines", SCRIPTS_DIRECTORY / "own_lines.py")
assert OWN_LINES_SPECIFICATION is not None and OWN_LINES_SPECIFICATION.loader is not None
own_lines = importlib.util.module_from_spec(OWN_LINES_SPECIFICATION)
sys.modules[OWN_LINES_SPECIFICATION.name] = own_lines
OWN_LINES_SPECIFICATION.loader.exec_module(own_lines)

RANDOM_SEED = 20261223
RANDOM_CASES = 300
RANDOM_TEXTS = ("a\n", "b\n", "c\n", "}\n")
RANDOM_BASE_LINES = 6
OTHER_WRITE_CHANCE = 0.6
MOVE_OPERATION = "move"
ADD_OPERATION = "add"
REMOVE_OPERATION = "remove"
OPERATIONS = (MOVE_OPERATION, ADD_OPERATION, REMOVE_OPERATION)
BLOCK = "one\ntwo\nthree\nfour\n"
THEIRS = "theirs\n"
MINE = "mine\n"
IMPORTS = "import os\nimport b\nimport a\n\nrun()\n"
SWAPPED_IMPORTS = "import os\nimport a\nimport b\n\nrun()\n"


class RandomMoveTest(unittest.TestCase):
    """Random histories where this session moves, adds, and removes lines between other sessions' added lines."""

    def test_no_other_session_line_commits_as_own_without_asking(self) -> None:
        generator = random.Random(RANDOM_SEED)

        for case in range(RANDOM_CASES):
            base, writes, working, own_added = make_random_history(generator)
            history = make_history(writes, working)
            own = own_lines.build_own_content(base, history)
            gained = Counter(own.text.splitlines(keepends=True)) - Counter(base.splitlines(keepends=True))

            with self.subTest(case=case, writes=writes):
                self.assertTrue(own.entangled or own.contested or not gained - own_added)


class MovedLineTest(unittest.TestCase):
    def test_moving_other_session_lines_past_a_block_asks(self) -> None:
        before = THEIRS + BLOCK
        after = BLOCK + THEIRS
        own = own_lines.build_own_content(BLOCK, make_history([(before, after)], after))

        self.assertTrue(own.entangled)

    def test_moving_other_session_lines_twice_asks(self) -> None:
        first = THEIRS + BLOCK
        second = BLOCK + THEIRS
        third = THEIRS + BLOCK + MINE
        own = own_lines.build_own_content(BLOCK, make_history([(first, second), (second, third)], third))

        self.assertTrue(own.entangled)

    def test_cutting_and_pasting_other_session_lines_in_two_writes_asks(self) -> None:
        before = THEIRS + BLOCK
        after = BLOCK + THEIRS
        own = own_lines.build_own_content(BLOCK, make_history([(before, BLOCK), (BLOCK, after)], after))

        self.assertTrue(own.entangled)

    def test_moved_other_session_lines_are_listed_for_the_dialog(self) -> None:
        before = THEIRS + BLOCK
        after = BLOCK + THEIRS
        own = own_lines.build_own_content(BLOCK, make_history([(before, after)], after))
        foreign = own_lines.list_foreign_lines(BLOCK, after, own)

        self.assertEqual([(line.kind, line.text) for line in foreign], [(own_lines.ChangeKind.ADDED, THEIRS.rstrip())])

    def test_moving_other_session_lines_after_an_own_commit_asks(self) -> None:
        added = THEIRS + BLOCK + MINE
        moved = BLOCK + THEIRS + MINE
        point = own_lines.CommitPoint(1, added, BLOCK, BLOCK + MINE)
        history = make_history([(THEIRS + BLOCK, added), (added, moved)], moved, (point,))
        own = own_lines.build_own_content(BLOCK + MINE, history)

        self.assertTrue(own.entangled)

    def test_moving_committed_own_lines_commits_as_own(self) -> None:
        added = MINE + BLOCK
        moved = BLOCK + MINE
        point = own_lines.CommitPoint(1, added, BLOCK, added)
        history = make_history([(BLOCK, added), (added, moved)], moved, (point,))
        own = own_lines.build_own_content(added, history)

        self.assertEqual((own.entangled, own.contested, own.text), ((), (), moved))

    def test_moving_a_line_written_back_after_an_own_commit_asks(self) -> None:
        """A committed line the session removed and committed, then another session wrote back, is theirs again:
        the commit settles only the lines it held then (code review, 2026-12-23)."""
        point = own_lines.CommitPoint(1, BLOCK, THEIRS + BLOCK, BLOCK)
        history = make_history([(THEIRS + BLOCK, BLOCK), (THEIRS + BLOCK, BLOCK + THEIRS)], BLOCK + THEIRS, (point,))
        own = own_lines.build_own_content(BLOCK, history)
        foreign = own_lines.list_foreign_lines(BLOCK, BLOCK + THEIRS, own)

        self.assertEqual(own.entangled, (THEIRS,))
        self.assertEqual([(line.kind, line.text) for line in foreign], [(own_lines.ChangeKind.ADDED, THEIRS.rstrip())])

    def test_moving_lines_no_record_explains_asks(self) -> None:
        added = BLOCK + MINE
        unexplained = THEIRS + added
        moved = BLOCK + THEIRS + MINE
        writes = [(BLOCK, added), (unexplained, moved)]
        history = own_lines.FileHistory(BLOCK, make_writes(writes), moved, frozenset({2}))
        own = own_lines.build_own_content(BLOCK, history)

        self.assertTrue(own.entangled or own.contested)

    def test_moving_base_lines_past_a_block_commits_as_own(self) -> None:
        base = "base\n" + BLOCK
        after = BLOCK + "base\n"
        own = own_lines.build_own_content(base, make_history([(base, after)], after))

        self.assertEqual((own.entangled, own.contested, own.text), ((), (), after))

    def test_moving_own_lines_past_a_block_commits_as_own(self) -> None:
        added = MINE + BLOCK
        moved = BLOCK + MINE
        own = own_lines.build_own_content(BLOCK, make_history([(BLOCK, added), (added, moved)], moved))

        self.assertEqual((own.entangled, own.contested, own.text), ((), (), moved))


class OtherSessionRemovalTest(unittest.TestCase):
    """Another session's removal of a line where this session has a line of the same text with only removed lines
    between them, so the records cannot tell which of the two went."""

    def test_removal_across_removed_lines_asks(self) -> None:
        base = "def f():\n    a = 1\n"
        before = "def f():\n    a = 2\n    return None\n"
        after = before + "def g():\n    x = 1\n    return None\n"
        working = "def f():\n    a = 1\n    return None\n"
        own = own_lines.build_own_content(base, make_history([(before, after)], working))

        self.assertTrue(own.entangled)

    def test_removal_with_a_kept_line_between_commits_as_own(self) -> None:
        base = "def f():\n    return 1\n"
        before = base + THEIRS
        after = before + "def g():\n" + THEIRS
        working = base + "def g():\n" + THEIRS
        own = own_lines.build_own_content(base, make_history([(before, after)], working))

        self.assertEqual((own.entangled, own.contested, own.text), ((), (), base + "def g():\n" + THEIRS))


class SeveralBaseReadingsTest(unittest.TestCase):
    def test_dialog_lists_what_a_later_reading_finds_unsure(self) -> None:
        """When base is the text of several versions, the lines any reading may take for another session's are
        listed, so a refused commit's dialog never comes up empty (code review, 2026-12-23)."""
        base = "c\na\n}\nb\nc\nb\n"
        swapped = "c\na\n}\nb\nb\nc\n"
        working = "c\n}\nb\nb\nc\nb\n"
        own = own_lines.build_own_content(
            base, make_history([(base, swapped), (swapped, base), (base, working)], working)
        )
        foreign = own_lines.list_foreign_lines(base, working, own)

        self.assertTrue(own.entangled)
        self.assertTrue(foreign)


class EqualNeighboursTest(unittest.TestCase):
    """Lines of one text side by side, one this session's and one another's, where a removal could be either."""

    def test_own_removal_beside_another_session_copy_asks(self) -> None:
        own_added = "a\n" + MINE
        theirs_added = own_added + MINE
        removed = "a\n" + MINE
        writes = [("a\n", own_added), (theirs_added, removed)]
        own = own_lines.build_own_content("a\n", make_history(writes, removed))

        self.assertTrue(own.entangled)

    def test_other_session_removal_beside_an_own_copy_asks(self) -> None:
        own_added = "a\n" + MINE
        theirs_added = own_added + MINE
        own_appended = theirs_added + "z\n"
        theirs_removed = "a\n" + MINE + "z\n"
        own_last = theirs_removed + "y\n"
        writes = [("a\n", own_added), (theirs_added, own_appended), (theirs_removed, own_last)]
        own = own_lines.build_own_content("a\n", make_history(writes, own_last))

        self.assertTrue(own.entangled)

    def test_other_session_removal_after_an_own_swap_asks(self) -> None:
        """The diff reads a swap as removing a base line and writing it anew, so another session's removal of the
        line lands on the new copy and the base line's removal looked like this session's (code review,
        2026-12-23)."""
        working = "import os\nimport b\n\nrun()\n"
        own = own_lines.build_own_content(IMPORTS, make_history([(IMPORTS, SWAPPED_IMPORTS)], working))
        foreign = own_lines.list_foreign_lines(IMPORTS, working, own)

        self.assertEqual(own.entangled, ("import a\n",))
        self.assertEqual([(line.kind, line.text) for line in foreign], [(own_lines.ChangeKind.REMOVED, "import a")])

    def test_own_swap_commits_as_own(self) -> None:
        own = own_lines.build_own_content(IMPORTS, make_history([(IMPORTS, SWAPPED_IMPORTS)], SWAPPED_IMPORTS))

        self.assertEqual((own.entangled, own.contested, own.text), ((), (), SWAPPED_IMPORTS))

    def test_own_removal_of_an_own_copy_with_no_other_copy_commits(self) -> None:
        added = "a\n" + MINE + MINE
        removed = "a\n" + MINE
        own = own_lines.build_own_content("a\n", make_history([("a\n", added), (added, removed)], removed))

        self.assertEqual((own.entangled, own.contested, own.text), ((), (), removed))


def make_history(
    writes: list[tuple[str, str]],
    working: str,
    points: tuple[own_lines.CommitPoint, ...] = (),
) -> own_lines.FileHistory:
    return own_lines.FileHistory(writes[0][0], make_writes(writes), working, frozenset(), points)


def make_writes(writes: list[tuple[str, str]]) -> tuple[own_lines.RecordedWrite, ...]:
    return tuple(own_lines.RecordedWrite(before, after, False) for before, after in writes)


def make_random_history(generator: random.Random) -> tuple[str, list[tuple[str, str]], str, Counter[str]]:
    """A base of random lines, then one to three writes of this session, each after another session may have added a
    line; returns the base, the writes, the file at the end, and the lines this session added."""
    texts = [generator.choice(RANDOM_TEXTS) for _ in range(RANDOM_BASE_LINES)]
    line_ids = list(range(RANDOM_BASE_LINES))
    own_ids: set[int] = set()
    writes = []

    for _ in range(generator.randint(1, 3)):
        before_ids = (
            add_random_line(line_ids, texts, generator) if generator.random() < OTHER_WRITE_CHANCE else line_ids
        )
        line_ids, added = change_own_lines(before_ids, texts, generator)
        own_ids.update(added)
        writes.append((join_lines(texts, before_ids), join_lines(texts, line_ids)))
    base = join_lines(texts, list(range(RANDOM_BASE_LINES)))
    own_added = Counter(texts[line_id] for line_id in line_ids if line_id in own_ids)

    return base, writes, join_lines(texts, line_ids), own_added


def add_random_line(line_ids: list[int], texts: list[str], generator: random.Random) -> list[int]:
    texts.append(generator.choice(RANDOM_TEXTS))
    position = generator.randint(0, len(line_ids))

    return [*line_ids[:position], len(texts) - 1, *line_ids[position:]]


def change_own_lines(line_ids: list[int], texts: list[str], generator: random.Random) -> tuple[list[int], set[int]]:
    changed = list(line_ids)
    added = set()

    for _ in range(generator.randint(1, 2)):
        operation = generator.choice(OPERATIONS) if changed else ADD_OPERATION

        if operation == MOVE_OPERATION:
            line_id = changed.pop(generator.randrange(len(changed)))
            changed.insert(generator.randint(0, len(changed)), line_id)
        elif operation == ADD_OPERATION:
            texts.append(generator.choice(RANDOM_TEXTS))
            changed.insert(generator.randint(0, len(changed)), len(texts) - 1)
            added.add(len(texts) - 1)
        else:
            changed.pop(generator.randrange(len(changed)))
    return changed, added


def join_lines(texts: list[str], line_ids: list[int]) -> str:
    return "".join(texts[line_id] for line_id in line_ids)


if __name__ == "__main__":
    unittest.main()
