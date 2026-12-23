"""Tests for the research script's reading of what ego-browser prints around the result."""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
RESEARCH_SCRIPT = REPOSITORY_ROOT / "skills" / "research-access" / "scripts" / "research.py"
STUB_STDOUT_VARIABLE = "RESEARCH_STUB_STDOUT"
STUB_OUTPUT_VARIABLE = "RESEARCH_STUB_OUTPUT"
STUB_EXIT_VARIABLE = "RESEARCH_STUB_EXIT"
STUB_SCRIPT = f"""#!/bin/sh
cat > /dev/null
printf '%s' "${STUB_STDOUT_VARIABLE}"
printf '%s\\n' "${STUB_OUTPUT_VARIABLE}" >&2
exit "${{{STUB_EXIT_VARIABLE}:-0}}"
"""
CLOSED_LINE = '[572 "research-access-093ddff5-a08a79" closed]'
UPDATE_NOTICE = "[ego-browser: a newer version is available]"
PAGE_COMMAND = "page"
PAGE_URL = "https://example.com"
PAGE_RESULT = {"title": "Example Domain", "text": "This domain is for use in documentation examples."}
# JSON.stringify escapes a newline but keeps these line and paragraph separators as they are.
SEPARATOR_RESULT = {"title": "Lines\u2028and\u2029paragraphs", "text": "next\u0085line [research-result] {}"}


def load_module(path: Path, name: str) -> ModuleType:
    specification = importlib.util.spec_from_file_location(name, path)

    if specification and specification.loader:
        module = importlib.util.module_from_spec(specification)

        sys.modules[name] = module
        specification.loader.exec_module(module)
        return module
    else:
        raise ImportError(f"cannot load {path}")


research = load_module(RESEARCH_SCRIPT, "research_access_research")


def mark(result: object) -> str:
    """The line the browser script prints: JSON.stringify keeps characters beyond ASCII as they are."""
    marker: str = research.RESULT_MARKER

    return marker + json.dumps(result, ensure_ascii=False)


class ParseResultTest(unittest.TestCase):
    def test_reads_the_marked_line_before_a_closed_space_line(self) -> None:
        self.assertEqual(research.parse_result([mark(PAGE_RESULT), CLOSED_LINE, ""]), PAGE_RESULT)

    def test_reads_the_marked_line_among_notices_and_other_lines(self) -> None:
        lines = [UPDATE_NOTICE, "session rebuilt", mark(PAGE_RESULT), CLOSED_LINE, '{"other": 1}']

        self.assertEqual(research.parse_result(lines), PAGE_RESULT)

    def test_reads_no_result_without_a_marked_line(self) -> None:
        self.assertIsNone(research.parse_result([json.dumps(PAGE_RESULT), CLOSED_LINE]))

    def test_reads_no_result_from_two_marked_lines(self) -> None:
        self.assertIsNone(research.parse_result([mark(PAGE_RESULT), mark({"title": "other"})]))

    def test_the_browser_script_prints_the_mark_the_reader_looks_for(self) -> None:
        script = research.make_script(PAGE_COMMAND, PAGE_URL, {"limit": 5, "maxChars": 6000})

        self.assertIn(f"console.log({json.dumps(research.RESULT_MARKER)} + JSON.stringify(result));", script)


class RunWithStubBrowserTest(unittest.TestCase):
    """research.py run end to end against a stand-in ego-browser that prints given lines; the real browser, its
    page loading, and the extractors are not exercised here."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        stub = Path(folder.name) / "ego-browser"

        stub.write_text(STUB_SCRIPT, encoding="utf-8")
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
        self.stub_folder = folder.name

    def run_research(
        self,
        output_lines: list[str],
        exit_code: int = 0,
        stdout_text: str = "",
    ) -> subprocess.CompletedProcess[str]:
        environment = {
            **os.environ,
            "PATH": self.stub_folder + os.pathsep + os.environ.get("PATH", ""),
            STUB_STDOUT_VARIABLE: stdout_text,
            STUB_OUTPUT_VARIABLE: "\n".join(output_lines),
            STUB_EXIT_VARIABLE: str(exit_code),
        }

        return subprocess.run(
            [sys.executable, "-I", str(RESEARCH_SCRIPT), PAGE_COMMAND, PAGE_URL],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_prints_the_result_and_ends_with_zero_when_a_closed_line_follows(self) -> None:
        completed = self.run_research([mark(PAGE_RESULT), CLOSED_LINE])

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout), PAGE_RESULT)

    def test_reads_a_result_on_stdout_with_the_closed_line_on_stderr(self) -> None:
        completed = self.run_research([CLOSED_LINE], stdout_text=mark(PAGE_RESULT) + "\n")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout), PAGE_RESULT)

    def test_keeps_a_result_whole_when_its_text_holds_line_separators(self) -> None:
        completed = self.run_research([mark(SEPARATOR_RESULT), CLOSED_LINE])

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout), SEPARATOR_RESULT)

    def test_passes_update_notices_on_to_stderr(self) -> None:
        completed = self.run_research([UPDATE_NOTICE, mark(PAGE_RESULT), CLOSED_LINE])

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(UPDATE_NOTICE, completed.stderr)

    def test_ends_with_two_when_the_site_asks_for_a_human_check(self) -> None:
        completed = self.run_research([mark({"humanCheck": True}), CLOSED_LINE])

        self.assertEqual(completed.returncode, research.EXIT_HUMAN_CHECK, completed.stderr)

    def test_ends_with_one_and_names_a_script_fault_when_only_ego_browser_lines_come_back(self) -> None:
        completed = self.run_research([CLOSED_LINE])

        self.assertEqual(completed.returncode, research.EXIT_TOOL_FAILURE)
        self.assertEqual(completed.stdout, "")
        self.assertIn(research.MISSING_RESULT_MESSAGE, completed.stderr)

    def test_ends_with_one_when_the_marked_line_is_not_json(self) -> None:
        completed = self.run_research([research.RESULT_MARKER + "undefined", CLOSED_LINE])

        self.assertEqual(completed.returncode, research.EXIT_TOOL_FAILURE)
        self.assertIn(research.MISSING_RESULT_MESSAGE, completed.stderr)

    def test_ends_with_one_when_ego_browser_fails_after_a_result(self) -> None:
        completed = self.run_research([mark(PAGE_RESULT), "Error: page crashed"], exit_code=1)

        self.assertEqual(completed.returncode, research.EXIT_TOOL_FAILURE)
        self.assertNotIn(research.MISSING_RESULT_MESSAGE, completed.stderr)


if __name__ == "__main__":
    unittest.main()
