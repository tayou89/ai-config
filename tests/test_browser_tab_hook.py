#!/usr/bin/env python3
"""Tests for scripts/browser-tab-hook.py.

Each test runs the hook as Claude Code would, with the hook input on stdin, and reads whether it refuses a shell line
that opens or closes an Orca browser tab directly instead of through orca-browser-tabs.py (user correction,
2026-12-27).
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = REPOSITORY_ROOT / "scripts" / "browser-tab-hook.py"
EVENT_NAME_KEY = "hook_event_name"
TOOL_NAME_KEY = "tool_name"
TOOL_INPUT_KEY = "tool_input"
COMMAND_KEY = "command"
OUTPUT_KEY = "hookSpecificOutput"
DECISION_KEY = "permissionDecision"
REASON_KEY = "permissionDecisionReason"
PRE_TOOL_USE = "PreToolUse"
BASH_TOOL = "Bash"
DENY = "deny"
WRAPPER_NAME = "orca-browser-tabs.py"


def run_hook(command: str) -> dict[str, Any]:
    hook_input = {EVENT_NAME_KEY: PRE_TOOL_USE, TOOL_NAME_KEY: BASH_TOOL, TOOL_INPUT_KEY: {COMMAND_KEY: command}}
    completed = subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        input=json.dumps(hook_input),
        capture_output=True,
        text=True,
        check=True,
    )
    output: dict[str, Any] = json.loads(completed.stdout).get(OUTPUT_KEY, {}) if completed.stdout.strip() else {}

    return output


class BrowserTabHookTest(unittest.TestCase):
    def test_a_direct_tab_create_is_refused_with_the_wrapper_named(self) -> None:
        for command in (
            "orca tab create --url http://127.0.0.1:8770/board/ --worktree path:/work/site",
            "orca browser tab create --url http://127.0.0.1:8770/board/ --split right --json",
            "cd /work/site && orca --json browser tab create --url http://127.0.0.1:8770/",
            'for url in a b; do orca tab create --url "$url"; done',
            "orca browser tab create --headless --url http://127.0.0.1:8770/",
            "orca --foo bar tab create --url http://127.0.0.1:8770/",
            "orca tab $ACTION --page abc",
            "bash -c 'orca tab close --page abc'",
        ):
            with self.subTest(command=command):
                output = run_hook(command)
                self.assertEqual(output.get(DECISION_KEY), DENY)
                self.assertIn(WRAPPER_NAME, output.get(REASON_KEY, ""))

    def test_a_direct_tab_close_is_refused(self) -> None:
        for command in ("orca tab close --page abc", "orca browser tab close --page abc --worktree path:/work/site"):
            with self.subTest(command=command):
                self.assertEqual(run_hook(command).get(DECISION_KEY), DENY)

    def test_other_orca_calls_and_the_wrapper_pass(self) -> None:
        for command in (
            "orca browser tab list --worktree all --json",
            "orca tab create --help",
            "orca browser tab close -h",
            "orca terminal create --title close-tab-notes",
            "orca browser goto --page abc --url http://127.0.0.1:8770/create/",
            "python3 ~/.claude/scripts/orca-browser-tabs.py show --topic menu http://127.0.0.1:8770/tab/create/",
            "python3 ~/.claude/scripts/orca-browser-tabs.py close --all",
            "echo 'orca tab create is refused'",
            "rg -n 'orca tab create' shared-rules",
        ):
            with self.subTest(command=command):
                self.assertEqual(run_hook(command), {})


if __name__ == "__main__":
    unittest.main()
