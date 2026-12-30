"""Tests for scripts/check-time-comparisons.py.

Each shape the check must stop, or must let through, is a small program read the way the check reads the repository,
and the list comparison runs on a temporary repository top with the script's command line.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
CHECK_SCRIPT = REPOSITORY_ROOT / "scripts" / "check-time-comparisons.py"
CHECK_SPECIFICATION = importlib.util.spec_from_file_location("check_time_comparisons", CHECK_SCRIPT)
assert CHECK_SPECIFICATION is not None and CHECK_SPECIFICATION.loader is not None
check = importlib.util.module_from_spec(CHECK_SPECIFICATION)
sys.modules[CHECK_SPECIFICATION.name] = check
CHECK_SPECIFICATION.loader.exec_module(check)
PYTHON_PATH = "scripts/sample.py"
SCRIPT_PATH = "mods/panel/hooks/sample.ts"
LIST_FILE = "time-comparisons.json"
REASON = "the wall clock is the only source here"
ENCODING = "utf-8"
EXIT_PASSED = 0
EXIT_FOUND = 1
EXIT_UNUSABLE = 2


def _find_python(source: str) -> list[tuple[int, str]]:
    return [(site.line, site.function) for site in check.find_python_sites(PYTHON_PATH, textwrap.dedent(source))]


def _find_script(source: str) -> list[tuple[int, str]]:
    return [(site.line, site.function) for site in check.find_script_sites(SCRIPT_PATH, textwrap.dedent(source))]


class PythonComparisonTest(unittest.TestCase):
    def test_finds_two_modification_times_compared(self) -> None:
        source = """
        def is_newer(first, second):
            return first.stat().st_mtime > second.stat().st_mtime
        """

        self.assertEqual(_find_python(source), [(3, "is_newer")])

    def test_finds_a_parsed_time_against_the_clock_through_assignments(self) -> None:
        source = """
        import datetime
        def is_alive(lease):
            expires = datetime.datetime.fromisoformat(lease["expires"])
            now = datetime.datetime.now()
            return expires > now
        """

        self.assertEqual(_find_python(source), [(6, "is_alive")])

    def test_finds_the_age_of_a_recorded_time(self) -> None:
        source = """
        import time
        def is_recent(record):
            shown_at = record.get("shown_at")
            return time.time() - shown_at < 60
        """

        self.assertEqual(_find_python(source), [(5, "is_recent")])

    def test_finds_a_clock_parameter_against_a_record_field(self) -> None:
        source = """
        def is_new(record, now):
            return now - record[SHOWN_AT_KEY] > REPEAT_SECONDS
        """

        self.assertEqual(_find_python(source), [(3, "is_new")])

    def test_finds_two_time_named_values_ordered(self) -> None:
        source = """
        class Merge:
            def is_later(self, row, other):
                return row.updated_at > other.updated_at
        """

        self.assertEqual(_find_python(source), [(4, "Merge.is_later")])

    def test_finds_sorting_by_modification_time(self) -> None:
        source = """
        import os
        def newest(paths):
            return sorted(paths, key=os.path.getmtime)[-1]
        def oldest(paths):
            return min(paths, key=lambda path: path.stat().st_mtime)
        """

        self.assertEqual(_find_python(source), [(4, "newest"), (6, "oldest")])

    def test_finds_the_largest_collected_time(self) -> None:
        source = """
        def newest(paths):
            found = []
            for path in paths:
                found.append((path.stat().st_mtime, path))
            return max(found)[1]
        """

        self.assertEqual(_find_python(source), [(6, "newest")])

    def test_finds_a_same_file_function_that_returns_a_recorded_time(self) -> None:
        source = """
        import time
        def _modified(path):
            return path.stat().st_mtime
        def is_stale(path):
            return _modified(path) < time.time() - LIFETIME_SECONDS
        """

        self.assertEqual(_find_python(source), [(6, "is_stale")])

    def test_finds_a_comparison_inside_a_lambda_and_a_comprehension(self) -> None:
        source = """
        def recent(entries, since):
            kept = [entry for entry in entries if entry.at >= since]
            return list(filter(lambda entry: entry.updated_at > since, kept))
        """

        self.assertEqual(_find_python(source), [(3, "recent"), (4, "recent")])

    def test_lets_equality_and_spans_of_one_clock_through(self) -> None:
        source = """
        import time
        def unchanged(before, after):
            return before.st_mtime_ns == after.st_mtime_ns
        def wait(ready, timeout):
            end = time.time() + timeout
            while time.time() < end and not ready():
                started = time.monotonic()
                if time.monotonic() - started > 1:
                    break
        def deadline(days):
            return time.time() - days * SECONDS_PER_DAY
        def after_zero(path):
            return path.stat().st_mtime > 0
        """

        self.assertEqual(_find_python(source), [])

    def test_lets_unrelated_names_through(self) -> None:
        source = """
        def bigger(record, other):
            return min(record.record_format, other.record_format) >= FORMAT and record.count > other.count
        """

        self.assertEqual(_find_python(source), [])

    def test_finds_shapes_an_earlier_draft_missed(self) -> None:
        source = """
        import os
        import stat
        from datetime import datetime as moment_class
        from operator import attrgetter
        from time import time as clock
        def stamped(record, now_milliseconds):
            return now_milliseconds - record.changed
        def helper_times(first, second):
            first_at = read(first)
            second_at = read(second)
            return first_at < second_at
        def aliases(record):
            return clock() - record["shown_at"] > LIMIT_SECONDS or moment_class.now() > record.expires
        def status_index(path, other):
            return os.stat(path)[stat.ST_MTIME] > other
        def getter(paths):
            return sorted(paths, key=attrgetter("st_mtime"))
        def sorted_in_place(paths):
            times = [path.stat().st_mtime for path in paths]
            times.sort()
        def latest(results):
            return max(result.at for result in results)
        """

        self.assertEqual(
            [function for _, function in _find_python(source)],
            ["stamped", "helper_times", "aliases", "aliases", "status_index", "getter", "sorted_in_place", "latest"],
        )

    def test_lets_a_span_named_by_its_unit_through(self) -> None:
        source = """
        import time
        def boot_time(text):
            uptime_seconds = float(text.split()[0])
            return time.time() - uptime_seconds
        """

        self.assertEqual(_find_python(source), [])

    def test_finds_shapes_the_code_review_named(self) -> None:
        source = """
        import heapq
        from os.path import getmtime as modified
        from operator import itemgetter
        def unit_words(path, params, record, entry, a, b):
            return path.stat().st_mtime > params or now > record.recovery or now > entry.expiresMs or a.createdMs < b.createdMs
        def else_none(path, deadline):
            if path.exists():
                mtime = path.stat().st_mtime
            else:
                mtime = None
            return mtime is not None and mtime < deadline
        def loops(rows, paths, since, cutoff):
            mtimes = [path.stat().st_mtime for path in paths]
            for event_at in fetch_rows(rows):
                print(event_at > cutoff)
            if (updated_at := read(rows)) and updated_at > cutoff:
                print([t for t in mtimes if t >= since])
        def heaps(paths):
            mtimes = [path.stat().st_mtime for path in paths]
            return heapq.nlargest(5, mtimes), sorted(paths, key=modified), sorted(paths, key=itemgetter("id", "created_at"))
        def items(rows, record):
            stamps = [row.created_at for row in rows]
            return stamps[0] < stamps[-1] or record["UPDATED_AT"] > record["CREATED_AT"]
        """

        self.assertEqual(
            [function for _, function in _find_python(source)],
            [
                "unit_words",
                "unit_words",
                "unit_words",
                "unit_words",
                "else_none",
                "loops",
                "loops",
                "loops",
                "heaps",
                "heaps",
                "heaps",
                "items",
                "items",
            ],
        )

    def test_lets_through_what_the_code_review_named(self) -> None:
        source = """
        import time
        class Cache:
            def get(self, path):
                return path.stat().st_mtime
        def counts(path, counts, limit, other):
            p = path.stat().st_mtime
            for delay_seconds in read_delays():
                print(time.time() - delay_seconds)
            return list(filter(lambda p: p > limit, counts)), counts.get("n") > limit, 0 < p == other, p + 60 == other
        """

        self.assertEqual(_find_python(source), [])


class ScriptComparisonTest(unittest.TestCase):
    def test_finds_age_and_order_in_typescript_lines(self) -> None:
        source = """
        function isDue(state: State, now: number): boolean {
          return now - (state.readAt ?? 0) >= EVERY_MS
        }
        const newer = (a: Work, b: Work) => b.startedAt - a.startedAt
        export function isOld(entry: Entry): boolean {
          return Date.now() - entry.mtimeMs > KEEP_MS
        }
        """

        self.assertEqual(_find_script(source), [(3, "isDue"), (5, "newer"), (7, "isOld")])

    def test_lets_arrows_generics_and_spans_through(self) -> None:
        source = """
        const pick = <T,>(items: T[]): T[] => items.filter(item => item.count > LIMIT)
        function later(delay: number): number {
          return delay - SPAN_MS
        }
        """

        self.assertEqual(_find_script(source), [])

    def test_finds_grouped_operands_assigned_times_and_extremes(self) -> None:
        source = """
        function cacheView(state: State): boolean {
          return (state.summaryAt ?? 0) > state.requestAt
        }
        function keptWorks(works: Work[]): Work[] {
          return works.sort((a, b) => (a.finishedAt ?? 0) - (b.finishedAt ?? 0))
        }
        function isNewWeek(before: Limit, after: Limit): boolean {
          const beforeEnd = Date.parse(before.resetsAt ?? '')
          const afterEnd = Date.parse(after.resetsAt ?? '')
          return afterEnd - beforeEnd > SHIFT_MS
        }
        function expiresAt(work: Work): number {
          return Math.max(work.startedAt, work.finishedAt ?? 0) + KEEP_MS
        }
        """

        self.assertEqual(
            [function for _, function in _find_script(source)],
            ["cacheView", "keptWorks", "isNewWeek", "expiresAt"],
        )

    def test_lets_scaled_spans_one_clock_and_links_through(self) -> None:
        source = """
        function folders(now: number): string[] {
          return [0, 1].map(back => folder(now - back * DAY_MS))
        }
        async function waitUntil(isReady: () => boolean, timeoutMs: number): Promise<void> {
          const deadline = Date.now() + timeoutMs
          while (!isReady() && Date.now() < deadline) {
            await sleep(POLL_MS)
          }
        }
        const SOURCE = 'https://example.com/a' // count > 1
        """

        self.assertEqual(_find_script(source), [])

    def test_finds_assigned_names_and_new_dates(self) -> None:
        source = """
        function isLater(a: Row, b: Row): boolean {
          const firstAt = read(a)
          const secondAt = read(b)
          return firstAt < secondAt || a.createdAt > new Date(b.text) || new Date() > a.createdAt
        }
        """

        self.assertEqual([function for _, function in _find_script(source)], ["isLater", "isLater", "isLater"])

    def test_lets_differences_equality_and_other_blocks_through(self) -> None:
        source = """
        function isSlow(limit: number, back: number): boolean {
          const start = Date.now()
          const elapsed = Date.now() - start
          const shifted = DAY_MS * (back) - KEEP_MS
          return elapsed > limit || (Date.now() - start) > limit || a.mtimeMs === b.mtimeMs || shifted > 0
        }
        const QUERY = String.raw`
        SELECT name FROM rows WHERE size < 10
        `
        """

        self.assertEqual(_find_script(source), [])

    def test_reads_python_blocks_as_python(self) -> None:
        source = """
        const READER = String.raw`
        import os
        def newest(paths):
            return sorted(paths, key=os.path.getmtime)
        `
        const count = 1
        """

        self.assertEqual(_find_script(source), [(5, "READER:newest")])


class AllowedListTest(unittest.TestCase):
    def setUp(self) -> None:
        self._folder = tempfile.TemporaryDirectory()
        self.root = Path(self._folder.name)
        (self.root / "scripts").mkdir()
        (self.root / "tests").mkdir()
        (self.root / PYTHON_PATH).write_text(
            "def is_newer(first, second):\n    return first.stat().st_mtime > second.stat().st_mtime\n",
            encoding=ENCODING,
        )
        (self.root / "tests" / "test_sample.py").write_text(
            "def test(a, b):\n    assert a.stat().st_mtime > b.stat().st_mtime\n", encoding=ENCODING
        )

    def tearDown(self) -> None:
        self._folder.cleanup()

    def run_check(self) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, str(CHECK_SCRIPT), "--root", str(self.root)]

        return subprocess.run(command, capture_output=True, text=True, check=False)

    def write_list(self, entries: list[dict[str, object]]) -> None:
        (self.root / LIST_FILE).write_text(json.dumps({"allowed": entries}), encoding=ENCODING)

    def test_a_listed_comparison_passes_and_tests_are_not_read(self) -> None:
        self.write_list([{"file": PYTHON_PATH, "function": "is_newer", "count": 1, "reason": REASON}])
        result = self.run_check()

        self.assertEqual(result.returncode, EXIT_PASSED, result.stderr)

    def test_an_unlisted_comparison_stops_with_its_line_and_advice(self) -> None:
        self.write_list([])
        result = self.run_check()

        self.assertEqual(result.returncode, EXIT_FOUND)
        self.assertIn(f"{PYTHON_PATH}:2 in is_newer", result.stderr)
        self.assertIn("record_order.py", result.stderr)

    def test_an_entry_recording_more_than_found_stops(self) -> None:
        self.write_list([{"file": PYTHON_PATH, "function": "is_newer", "count": 2, "reason": REASON}])
        result = self.run_check()

        self.assertEqual(result.returncode, EXIT_FOUND)
        self.assertIn("lower its count or remove the entry", result.stderr)

    def test_an_entry_without_a_reason_makes_the_list_unusable(self) -> None:
        self.write_list([{"file": PYTHON_PATH, "function": "is_newer", "count": 1, "reason": " "}])
        result = self.run_check()

        self.assertEqual(result.returncode, EXIT_UNUSABLE)

    def test_a_repeated_entry_makes_the_list_unusable(self) -> None:
        entry = {"file": PYTHON_PATH, "function": "is_newer", "count": 1, "reason": REASON}

        self.write_list([entry, entry])
        self.assertEqual(self.run_check().returncode, EXIT_UNUSABLE)

    def test_a_missing_list_is_unusable(self) -> None:
        self.assertEqual(self.run_check().returncode, EXIT_UNUSABLE)

    def test_a_malformed_entry_makes_the_list_unusable(self) -> None:
        entries: list[dict[str, object]] = [
            {"file": PYTHON_PATH, "function": "is_newer", "count": 0, "reason": REASON},
            {"file": PYTHON_PATH, "function": "is_newer", "count": True, "reason": REASON},
            {"file": " ", "function": "is_newer", "count": 1, "reason": REASON},
            {"file": PYTHON_PATH, "function": "is_newer", "count": 1, "reason": REASON, "note": "typo"},
        ]

        for entry in entries:
            with self.subTest(entry=entry):
                self.write_list([entry])
                self.assertEqual(self.run_check().returncode, EXIT_UNUSABLE)

    def test_a_python_file_that_cannot_be_parsed_is_named(self) -> None:
        (self.root / "scripts" / "broken.py").write_text("def broken(:\n", encoding=ENCODING)
        self.write_list([{"file": PYTHON_PATH, "function": "is_newer", "count": 1, "reason": REASON}])
        result = self.run_check()

        self.assertEqual(result.returncode, EXIT_UNUSABLE)
        self.assertIn("scripts/broken.py", result.stderr)


if __name__ == "__main__":
    unittest.main()
