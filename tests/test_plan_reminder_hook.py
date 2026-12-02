#!/usr/bin/env python3
"""Tests for scripts/plan-reminder-hook.py.

Each test runs the hook as Claude Code would, with the hook input on stdin, and
reads the notice it adds before a plan in claude-plans/ is written.
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = REPOSITORY_ROOT / "scripts" / "plan-reminder-hook.py"
NOTICE_MARK = "[PLAN CODE REMINDER]"
PLAN_PATH = "/repo/claude-plans/plan-new-check.md"
WRITE_TOOL = "Write"
EDIT_TOOL = "Edit"


def run_hook(tool_name: str, file_path: str) -> subprocess.CompletedProcess[str]:
    hook_input = {"hook_event_name": "PreToolUse", "tool_name": tool_name, "tool_input": {"file_path": file_path}}

    return subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)], input=json.dumps(hook_input), capture_output=True, text=True, check=False
    )


def read_context(result: subprocess.CompletedProcess[str]) -> str:
    output: dict[str, Any] = json.loads(result.stdout) if result.stdout.strip() else {}

    return str(output.get("hookSpecificOutput", {}).get("additionalContext", ""))


class PlanReminderHookTest(unittest.TestCase):
    def test_writing_a_plan_adds_the_code_rules_notice(self) -> None:
        for tool_name in (WRITE_TOOL, EDIT_TOOL):
            with self.subTest(tool=tool_name):
                result = run_hook(tool_name, PLAN_PATH)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(NOTICE_MARK, read_context(result))

    def test_other_files_get_no_notice(self) -> None:
        paths = ("/repo/scripts/plan-new-check.md", "/repo/claude-plans/notes.md", "/repo/claude-plans/plan-x.txt")

        for path in paths:
            with self.subTest(path=path):
                result = run_hook(WRITE_TOOL, path)

                self.assertEqual((result.returncode, result.stdout.strip()), (0, ""), result.stderr)


if __name__ == "__main__":
    unittest.main()
