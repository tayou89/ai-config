"""How long each guard that judges a tool call before it runs takes on a script that writes hundreds of files.

The guards answer within Claude Code's 30-second hook limit or the call is refused (the shell, secret read, worktree,
and notes place guards block on failure) or loses its record (the bypass guard). On 2026-12-07 a test script whose
functions each wrote files ran the bypass guard past that limit on a loaded computer, and on 2026-12-29 the same kind
of script still took it 13 seconds, 7 of them asking Git the same question again for each written file. Each guard
runs here as its own process, as Claude Code runs it, in a disposable home and settings folder, and its processor time
(time_budget.py) is held to a budget a few times what it takes now, so a change that makes a guard ask again for each
path fails here rather than on a loaded computer.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from functools import partial
from pathlib import Path

import time_budget

SCRIPTS_DIRECTORY = Path(__file__).resolve().parent.parent / "scripts"
ENCODING = "utf-8"
SESSION_ID = "00000000-0000-4000-8000-0000000000c5"
WRITES = 300
WRITE_FOLDERS = 7
SCRIPT_NAME = "write-many.sh"
BYPASS_MODE = "bypassPermissions"
# Each guard's process took 0.2 to 0.56 seconds on the reference computer with Python 3.9 (2026-12-29); these allow
# about three times that. The bypass guard took 3.6 to 3.8 seconds before it asked Git once for each folder.
GUARD_SECONDS = {
    "shell-guard-hook.py": 1.0,
    "secret-read-guard-hook.py": 1.0,
    "bypass-guard-hook.py": 1.5,
    "worktree-guard-hook.py": 1.2,
    "notes-place-hook.py": 0.6,
}
GIT_SETTINGS = "[user]\n\tname = Test\n\temail = test@example.invalid\n[init]\n\tdefaultBranch = main\n[maintenance]\n\tauto = false\n"


class GuardJudgmentCostTest(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.root = Path(os.path.realpath(self._directory.name))
        self.home = self.root / "home"
        self.project = self.root / "project"
        self.environment = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.home),
            "CLAUDE_CONFIG_DIR": str(self.home / ".claude"),
            "TMPDIR": str(self.root),
            "GIT_CONFIG_GLOBAL": str(self.root / "gitconfig"),
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        lines = [f'printf "x\\n" > "out-{index % WRITE_FOLDERS}/file-{index}.txt"\n' for index in range(WRITES)]

        (self.home / ".claude").mkdir(parents=True)
        (self.root / "gitconfig").write_text(GIT_SETTINGS, encoding=ENCODING)
        self.project.mkdir()
        subprocess.run(["git", "init", "-q", str(self.project)], env=self.environment, check=True)
        for index in range(WRITE_FOLDERS):
            (self.project / f"out-{index}").mkdir()
        (self.project / SCRIPT_NAME).write_text("".join(lines), encoding=ENCODING)

    def tearDown(self) -> None:
        self._directory.cleanup()

    def run_guard(self, script: str) -> subprocess.CompletedProcess[str]:
        hook_input = {
            "hook_event_name": "PreToolUse",
            "session_id": SESSION_ID,
            "tool_name": "Bash",
            "tool_input": {"command": f"bash {SCRIPT_NAME}", "description": "write files"},
            "tool_use_id": "toolu_cost",
            "cwd": str(self.project),
            "permission_mode": BYPASS_MODE,
            "transcript_path": str(self.root / "transcript.jsonl"),
        }

        return subprocess.run(
            [sys.executable, str(SCRIPTS_DIRECTORY / script)],
            input=json.dumps(hook_input),
            capture_output=True,
            text=True,
            env=self.environment,
            cwd=self.project,
            check=False,
        )

    def test_each_guard_judges_a_script_writing_many_files_within_its_budget(self) -> None:
        for script, seconds in GUARD_SECONDS.items():
            with self.subTest(script=script):
                measure = partial(time_budget.measure_children_processor_time, partial(self.run_guard, script))
                result = time_budget.run_within_budget(self, measure, seconds)

                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
