#!/usr/bin/env python3
"""Tests for scripts/pipe-status-hook.py.

Each test runs the hook as Claude Code would, with the hook input on stdin, and reads the notice it adds before a
shell line whose pipeline ends in tail or head after a program that does more than read.
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = REPOSITORY_ROOT / "scripts" / "pipe-status-hook.py"
NOTICE_MARK = "Pipe status:"
PIPEFAIL_WORD = "pipefail"
EVENT_NAME_KEY = "hook_event_name"
TOOL_NAME_KEY = "tool_name"
TOOL_INPUT_KEY = "tool_input"
COMMAND_KEY = "command"
OUTPUT_KEY = "hookSpecificOutput"
CONTEXT_KEY = "additionalContext"
PRE_TOOL_USE = "PreToolUse"
BASH_TOOL = "Bash"


def run_hook(command: str) -> subprocess.CompletedProcess[str]:
    hook_input = {EVENT_NAME_KEY: PRE_TOOL_USE, TOOL_NAME_KEY: BASH_TOOL, TOOL_INPUT_KEY: {COMMAND_KEY: command}}

    return subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        input=json.dumps(hook_input),
        capture_output=True,
        text=True,
        check=False,
    )


def read_context(result: subprocess.CompletedProcess[str]) -> str:
    output: dict[str, Any] = json.loads(result.stdout) if result.stdout.strip() else {}

    return str(output.get(OUTPUT_KEY, {}).get(CONTEXT_KEY, ""))


class PipeStatusHookTest(unittest.TestCase):
    def test_a_program_piped_into_a_final_trimmer_gets_the_notice(self) -> None:
        cases = {
            "npm test 2>&1 | tail -5": ("npm", "tail"),
            "npm test |& tail -5": ("npm", "tail"),
            "cd /repo && uv run pytest -q 2>&1 | tail -15": ("uv", "tail"),
            "git push 2>&1 | tail -2": ("git", "tail"),
            "npx tsc --noEmit 2>&1 | grep -v svelte | head": ("npx", "head"),
            "npm test | tee out.log | tail -5": ("npm", "tail"),
            "npm test | awk '/FAIL/' | tail -5": ("npm", "tail"),
            "x=$(python3 run.py | tail -1)": ("python3", "tail"),
            "{ npm run a; npm run b; } 2>&1 | tail -3": ("npm", "tail"),
            "python3 check.py < input.txt | tail": ("python3", "tail"),
            "npm test | tail -5; set -o pipefail": ("npm", "tail"),
            "set +o pipefail; npm test | tail -5": ("npm", "tail"),
            "setopt no_pipefail; make | tail": ("make", "tail"),
            "pytest -k pipestatus | tail -10": ("pytest", "tail"),
        }

        for command, (producer, trimmer) in cases.items():
            with self.subTest(command=command):
                result = run_hook(command)
                context = read_context(result)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(NOTICE_MARK, context)
                self.assertIn(f"pipes {producer} into {trimmer}", context)

    def test_the_head_notice_does_not_suggest_pipefail(self) -> None:
        tail_context = read_context(run_hook("npm test | tail -5"))
        head_context = read_context(run_hook("npm test | head -5"))

        self.assertIn(PIPEFAIL_WORD, tail_context)
        self.assertIn("pipes npm into head", head_context)
        self.assertNotIn(f"Turning on {PIPEFAIL_WORD}", head_context)

    def test_lines_whose_status_stays_visible_get_no_notice(self) -> None:
        commands = (
            "rg pattern src | head -20",
            "git log --oneline | head -5",
            "cat build.log | tail -3",
            "echo done | tail -1",
            "tail -5 build.log",
            "git push && rg pattern | head",
            "npm test",
            "npm test | tail -20 | grep -q FAIL",
            "git diff | grep x | awk 'length > 3' | head",
            "sort words.txt | uniq -c | sort -rn | head -25",
            "uv --version | head -1",
            "python3 worktree-cleanup.py --check | tail",
            "set -o pipefail; npm test 2>&1 | tail -5",
            "set -eo pipefail; npm test | tail -5",
            "setopt PIPE_FAIL; make | tail",
            "bash -o pipefail -c 'npm test | tail'",
            "npm test | tail -5; echo ${PIPESTATUS[0]}",
            "npm test | tail -5; echo $pipestatus",
        )

        for command in commands:
            with self.subTest(command=command):
                result = run_hook(command)

                self.assertEqual((result.returncode, result.stdout.strip()), (0, ""), result.stderr)


if __name__ == "__main__":
    unittest.main()
