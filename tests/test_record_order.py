"""The record counter gives numbers that keep the order separate processes took them in, whatever the clock does.

Run: python3 -m unittest discover -s tests
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from workflow_world import SCRIPTS_DIRECTORY, load_script

record_order = load_script("record_order")
COUNTER_NAME = "order"
PROCESS_COUNT = 6
TAKES_PER_PROCESS = 40
COUNTER_MODE = 0o600
BROKEN_HEADER = b"not a counter\n"
OPEN_FILES_FOLDER = "/proc/self/fd"
TAKE_IN_CHILD = """import sys
sys.path.insert(0, sys.argv[1])
from record_order import take_order
from pathlib import Path
for _ in range(int(sys.argv[3])):
    order = take_order(Path(sys.argv[2]))
    print(order.generation, order.number)
"""


class RecordOrderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.counter = Path(self.directory.name) / COUNTER_NAME

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_numbers_go_up_in_one_generation(self) -> None:
        orders = [record_order.take_order(self.counter) for _ in range(3)]

        self.assertEqual([order.number for order in orders], [1, 2, 3])
        self.assertEqual(len({order.generation for order in orders}), 1)
        self.assertTrue(orders[0].is_before(orders[1]))
        self.assertFalse(orders[2].is_before(orders[1]))

    def test_processes_taking_at_once_never_get_the_same_number(self) -> None:
        children = [
            subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    TAKE_IN_CHILD,
                    str(SCRIPTS_DIRECTORY),
                    str(self.counter),
                    str(TAKES_PER_PROCESS),
                ],
                stdout=subprocess.PIPE,
                text=True,
            )
            for _ in range(PROCESS_COUNT)
        ]
        outputs = [child.communicate()[0] for child in children]
        taken = [line.split() for output in outputs for line in output.splitlines()]

        self.assertEqual([child.returncode for child in children], [0] * PROCESS_COUNT)
        self.assertEqual(len({generation for generation, _ in taken}), 1)
        self.assertEqual(
            sorted(int(number) for _, number in taken), list(range(1, PROCESS_COUNT * TAKES_PER_PROCESS + 1))
        )

    def test_processes_mending_a_broken_counter_at_once_share_one_generation(self) -> None:
        self.counter.write_bytes(BROKEN_HEADER)
        children = [
            subprocess.Popen(
                [sys.executable, "-c", TAKE_IN_CHILD, str(SCRIPTS_DIRECTORY), str(self.counter), "1"],
                stdout=subprocess.PIPE,
                text=True,
            )
            for _ in range(PROCESS_COUNT)
        ]
        taken = [child.communicate()[0].split() for child in children]

        self.assertEqual([child.returncode for child in children], [0] * PROCESS_COUNT)
        self.assertEqual(len({generation for generation, _ in taken}), 1)
        self.assertEqual(sorted(int(number) for _, number in taken), list(range(1, PROCESS_COUNT + 1)))

    def test_counter_is_made_with_its_folder_and_kept_private(self) -> None:
        counter = Path(self.directory.name) / "missing" / COUNTER_NAME
        order = record_order.take_order(counter)

        self.assertEqual(order.number, 1)
        self.assertEqual(stat.S_IMODE(os.stat(counter).st_mode), COUNTER_MODE)

    def test_emptied_or_broken_counter_starts_a_generation_that_orders_against_none_before(self) -> None:
        before = record_order.take_order(self.counter)
        self.counter.write_bytes(b"")
        emptied = record_order.take_order(self.counter)
        self.counter.write_bytes(BROKEN_HEADER)
        broken = record_order.take_order(self.counter)

        self.assertEqual((emptied.number, broken.number), (1, 1))
        self.assertEqual(len({before.generation, emptied.generation, broken.generation}), 3)
        self.assertIsNone(before.is_before(emptied))
        self.assertIsNone(broken.is_before(emptied))

    def test_counter_that_cannot_be_made_gives_no_number(self) -> None:
        blocked = Path(self.directory.name) / "file"
        blocked.write_text("")

        self.assertIsNone(record_order.try_take_order(blocked / COUNTER_NAME))

    @unittest.skipUnless(Path(OPEN_FILES_FOLDER).is_dir(), "needs a folder listing this process's open files")
    def test_counter_that_cannot_be_written_leaves_no_file_open_or_behind(self) -> None:
        opened = len(os.listdir(OPEN_FILES_FOLDER))

        with mock.patch.object(record_order.os, "fchmod", side_effect=OSError("refused")):
            self.assertIsNone(record_order.try_take_order(self.counter))

        self.assertEqual(len(os.listdir(OPEN_FILES_FOLDER)), opened)
        self.assertEqual(os.listdir(self.directory.name), [])

    def test_numbers_are_kept_and_read_back_and_anything_else_reads_as_none(self) -> None:
        order = record_order.take_order(self.counter)

        self.assertEqual(record_order.parse_order(record_order.dump_order(order)), order)
        self.assertIsNone(record_order.dump_order(None))
        for broken in (
            None,
            "1",
            {"generation": "a"},
            {"generation": "a", "number": True},
            {"generation": 1, "number": 1},
        ):
            self.assertIsNone(record_order.parse_order(broken))


if __name__ == "__main__":
    unittest.main()
