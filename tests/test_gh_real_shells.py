"""Lines that hand gh to another program, run in the real bash and zsh with stand-in programs, against the shell guard.

The guard reads command text; a shell decides what runs. Each line here runs in /bin/bash and, where it is installed,
/bin/zsh, with a stand-in `gh` first on the search path that records the words it gets, and stand-ins for the programs
that start it (`script`, `su`, `runuser`, `docker`, `tmux`, `screen`, `setsid`, `flock`, `parallel`,
`osascript`, `at`, `expect`, `sandbox-exec`), each running its command as the real program does with the words these
lines give it; `awk` and `python3` are the real programs. Whenever the stand-in gh ran a command the shared
table does not let the shell guard run, the guard must not have passed the line (follow-up of 2026-12-22; the batch
plan of 2026-12-28 asks for this comparison). The stand-ins are what the real programs do with these words, not the
programs: another user, a container, or a terminal session is not made, so the test shows that the guard reads the
command those programs would run, not how each program treats its environment or reads options these lines do not use.
The bypass guard reads the same lines in its own unit test.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import gh_command_classes
from workflow_world import load_script

_SHELL_GUARD_MODULE = load_script("shell-guard-hook")
_SHELL_COMMAND_MODULE = load_script("shell_command")
_SHELL_GUARD = _SHELL_COMMAND_MODULE.GhGuard.SHELL
_SHELLS = tuple(shell for shell in ("/bin/bash", "/bin/zsh") if os.access(shell, os.X_OK))
_SECONDS = 20
_LOG_NAME = "gh-calls.txt"
_FIELD_SEPARATOR = "\x1f"
_GH_STAND_IN = f"""#!/bin/sh
printf '%s{_FIELD_SEPARATOR}' "$@" >> "$GH_CALL_LOG"
printf '\\n' >> "$GH_CALL_LOG"
"""
# Each stand-in runs the command its real program would, with the words the lines below give it.
_STARTERS = {
    "script": 'shift 2; exec "$@"',
    "su": 'while [ "$#" -gt 0 ]; do if [ "$1" = -c ]; then exec /bin/sh -c "$2"; fi; shift; done',
    "runuser": 'while [ "$1" != "--" ]; do shift; done; shift; exec "$@"',
    "docker": 'shift 2; exec "$@"',
    "tmux": 'eval "last=\\${$#}"; exec /bin/sh -c "$last"',
    "screen": 'shift; exec "$@"',
    "setsid": 'exec "$@"',
    "flock": 'shift; exec "$@"',
    "parallel": 'words=""; while [ "$1" != ":::" ]; do words="$words $1"; shift; done; shift; for item in "$@"; do /bin/sh -c "$words $item"; done',
    "expect": 'exec /bin/sh -c "$(printf %s "$2" | sed "s/^exec //")"',
    "sandbox-exec": 'shift 2; exec "$@"',
    "at": 'exec /bin/sh',
    "osascript": 'text=$(printf %s "$2" | sed -n \'s/^do shell script "\\(.*\\)"$/\\1/p\'); exec /bin/sh -c "$text"',
}
# Lines a stand-in can run as written; `GH_BROWSER=…` needs gh's own browser handling, `node` may be missing, ssh
# needs another computer, and Git runs its editor only when it edits.
_RUNNABLE_EXCLUDED = ("GH_BROWSER=", "node -e", "ssh ", "GIT_CONFIG_VALUE_")


class RealShellTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()

        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.programs = self.root / "bin"
        self.work = self.root / "work"
        self.programs.mkdir()
        self.work.mkdir()
        self.write_program("gh", _GH_STAND_IN)
        for name, body in _STARTERS.items():
            self.write_program(name, f"#!/bin/sh\n{body}\n")

    def write_program(self, name: str, text: str) -> None:
        path = self.programs / name

        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def run_line(self, shell: str, line: str) -> list[list[str]]:
        """The words each gh run of the line got, in order."""
        log = self.root / _LOG_NAME
        environment = {
            "PATH": f"{self.programs}:/usr/bin:/bin",
            "HOME": str(self.root),
            "GH_CALL_LOG": str(log),
        }

        log.write_text("", encoding="utf-8")
        subprocess.run(
            [shell, "-c", line],
            cwd=self.work,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_SECONDS,
            check=False,
        )
        return [entry.split(_FIELD_SEPARATOR)[:-1] for entry in log.read_text(encoding="utf-8").splitlines()]

    def judge(self, line: str) -> bool:
        """Whether the shell guard asks about the line's GitHub use."""
        calls = _SHELL_GUARD_MODULE.expand_command(line, str(self.work))

        return bool(_SHELL_GUARD_MODULE.find_github_write_reasons(line, calls))

    def test_every_hidden_gh_run_the_shells_make_is_asked_about(self) -> None:
        lines = [
            line
            for line in gh_command_classes.GH_HANDED_LINES_THAT_ASK
            if not any(part in line for part in _RUNNABLE_EXCLUDED)
        ]

        for shell in _SHELLS:
            for line in lines:
                with self.subTest(shell=shell, line=line):
                    runs = self.run_line(shell, line)

                    self.assertTrue(runs or line.startswith("xargs"), "the stand-ins started no gh")
                    self.assertTrue(self.judge(line))

    def test_lines_that_only_name_gh_start_no_gh_command_the_table_does_not_pass(self) -> None:
        for shell in _SHELLS:
            for line in gh_command_classes.GH_NAMING_LINES_THAT_PASS:
                with self.subTest(shell=shell, line=line):
                    runs = self.run_line(shell, line)
                    passed = [
                        _SHELL_COMMAND_MODULE.is_passed_gh_command(tuple(words[:2]), _SHELL_GUARD)
                        or _SHELL_COMMAND_MODULE.is_passed_gh_command(tuple(words[:1]), _SHELL_GUARD)
                        for words in runs
                    ]

                    self.assertTrue(all(passed), runs)
                    self.assertFalse(self.judge(line))


if __name__ == "__main__":
    unittest.main()
