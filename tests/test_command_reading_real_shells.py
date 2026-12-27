"""Each shape the command reading takes as setting a variable or running a command does so in the shells this
computer runs, bash 3.2 and zsh 5.9, and each shape it takes as only reading leaves the variable as it was there, so
the reading's own tests cannot pass on a shape the shells read otherwise (review of the plan,
plan-command-reading-tighten, 2026-12-27)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIRECTORY = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIRECTORY))

from shell_command import expand_shell_command

ZSH = "/bin/zsh"
BASH = "/bin/bash"
ZSH_OPTIONS = ["-f", "-c"]
BASH_OPTIONS = ["--norc", "--noprofile", "-c"]
NAME = "ROUTE"
SEARCH_PATH = "/usr/bin:/bin"
NO_CONFIG_DIRECTORY = Path("/nonexistent-claude-config")
ZSH_SETUP = "zmodload zsh/zutil zsh/datetime"
SHOW_VALUE = f'\nprint -r -- "${{{NAME}}}"'
BASH_SHOW_VALUE = f'\nprintf "%s" "${{{NAME}}}"'
SHELL_SECONDS = 10
RUN_MARK = "ran"
# Subscripts bash ends by counting brackets as written while zsh reads a quote, `$'…'`, or a comment in them
# (checked in bash 3.2, 2026-12-27; review of the code).
WHOLE_TAKEN_SUBSCRIPTS = (
    '${a:-"}"',
    r"""$(: $'\'')${a:-"}"$(: \')""",
    "$(echo # '\n)${a:-\"}\"$(echo # '\n)",
)
LAUNCHER_NAME = "orca"
STAND_IN_LAUNCHER_TEXT = '#!/bin/bash\nexec "${ORCA_CLI_COMMAND:-/usr/bin/true}" "$@"\n'
LAUNCHER_MODE = 0o755
PRINT_PROGRAM = "/usr/bin/printf"
PREVIOUS_FOLDER_LINES = ["cd /tmp && cd ~- && pwd", 'cd /tmp && cd "$OLDPWD" && pwd']
ZSH_SETTING_SHAPES = [
    f"(( {NAME} = 1 ))",
    f"(( {NAME} ||= 1 ))",
    f"(( {NAME}++ ))",
    f"echo $(( {NAME} = 1 )) >/dev/null",
    f"a[{NAME}=2]=3",
    f"a+=([{NAME}=1]=2)",
    f"echo ${{a[{NAME}=1]}} >/dev/null",
    f"[[ {NAME}=1 -eq 1 ]]",
    f"let {NAME}=1",
    f": ${{{NAME}:=mac}}",
    f": ${{{NAME}::=mac}}",
    f"true <<EOF\n${{{NAME}:=mac}}\nEOF",
    f"zformat -f {NAME} mac a:1",
    f"zstyle ':c' s mac; zstyle -s ':c' s {NAME}",
    f"strftime -s {NAME} '%Y' 0",
    f"set -- -a x; zparseopts -A {NAME} a:",
]
BASH_SETTING_SHAPES = [
    f"(( {NAME} = 1 ))",
    f"a[{NAME}=2]=3",
    f"a+=([{NAME}=1]=2)",
    f"[[ {NAME}=1 -eq 1 ]]",
    f": ${{{NAME}:=mac}}",
]
READING_SHAPES = [
    f"(( {NAME} == 1 ))",
    f"echo $(( {NAME} + 1 )) >/dev/null",
    f"[[ ${NAME} = b ]]",
    "arr=([a-z]*.txt)",
]


def run_shell(shell: str, options: list[str], script: str, cwd: str) -> str:
    environment = {"PATH": SEARCH_PATH, NAME: "", "PWD": cwd}
    completed = subprocess.run(
        [shell, *options, script],
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        timeout=SHELL_SECONDS,
        check=False,
    )

    return completed.stdout


def read_changes(command: str) -> set[str]:
    calls = expand_shell_command(command, None, NO_CONFIG_DIRECTORY, {"PATH": SEARCH_PATH})

    return {name for call in calls for name in call.shell_changes}


@unittest.skipUnless(os.access(ZSH, os.X_OK) and os.access(BASH, os.X_OK), "needs the bash and zsh macOS ships")
class RealShellTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.folder = os.path.realpath(directory.name)

        self.addCleanup(directory.cleanup)

    def test_shapes_read_as_setting_set_the_variable_in_zsh(self) -> None:
        for shape in ZSH_SETTING_SHAPES:
            with self.subTest(shape=shape):
                line = f"{ZSH_SETUP}; {shape}"

                self.assertNotEqual(run_shell(ZSH, ZSH_OPTIONS, line + SHOW_VALUE, self.folder).strip(), "")
                self.assertIn(NAME, read_changes(line))

    def test_shapes_read_as_setting_set_the_variable_in_bash(self) -> None:
        for shape in BASH_SETTING_SHAPES:
            with self.subTest(shape=shape):
                self.assertNotEqual(run_shell(BASH, BASH_OPTIONS, shape + BASH_SHOW_VALUE, self.folder), "")
                self.assertIn(NAME, read_changes(shape))

    def test_shapes_read_as_only_reading_leave_the_variable_in_both_shells(self) -> None:
        for shape in READING_SHAPES:
            with self.subTest(shape=shape):
                self.assertEqual(run_shell(ZSH, ZSH_OPTIONS, shape + SHOW_VALUE, self.folder).strip(), "")
                self.assertEqual(run_shell(BASH, BASH_OPTIONS, shape + BASH_SHOW_VALUE, self.folder), "")
                self.assertNotIn(NAME, read_changes(shape))

    def test_a_subscript_bash_takes_whole_runs_the_command_after_it(self) -> None:
        for subscript in WHOLE_TAKEN_SUBSCRIPTS:
            line = f"X[{subscript}]=1 printf {RUN_MARK}"

            with self.subTest(line=line):
                calls = expand_shell_command(line, self.folder, NO_CONFIG_DIRECTORY, {"PATH": SEARCH_PATH})

                self.assertEqual(run_shell(BASH, BASH_OPTIONS, line, self.folder), RUN_MARK)
                self.assertIn(["printf", RUN_MARK], [call.argv for call in calls])

    def test_an_equals_word_runs_the_program_the_search_path_finds_in_zsh(self) -> None:
        line = f"=printf {RUN_MARK}"
        calls = expand_shell_command(line, self.folder, NO_CONFIG_DIRECTORY, {"PATH": SEARCH_PATH})
        found = run_shell(ZSH, ZSH_OPTIONS, "print -r -- =printf", self.folder).strip()

        self.assertEqual(run_shell(ZSH, ZSH_OPTIONS, line, self.folder), RUN_MARK)
        self.assertIn([found, RUN_MARK], [call.argv for call in calls])

    def test_the_folder_before_is_the_one_a_cd_left_in_both_shells(self) -> None:
        shells = [(ZSH, ZSH_OPTIONS), (BASH, BASH_OPTIONS)]

        for (shell, options), line in [(shell, line) for shell in shells for line in PREVIOUS_FOLDER_LINES]:
            with self.subTest(shell=shell, line=line):
                calls = expand_shell_command(line, self.folder, NO_CONFIG_DIRECTORY)
                ran = run_shell(shell, options, line, self.folder).strip()

                self.assertEqual(os.path.realpath(ran), self.folder)
                self.assertIn(self.folder, [call.cwd for call in calls if call.argv == ["pwd"]])

    def test_a_launcher_run_by_its_bare_name_runs_the_program_the_line_names(self) -> None:
        """The search path finds a stand-in launcher for its bare name in both shells, and it runs the program the
        line exported, which the reading shows as the call it starts. The stand-in takes the place of Orca's launcher,
        so this shows how a launcher found by name is read, not what Orca's own launcher text runs; the reading may
        show the program as one known only when the line runs, which the guards refuse."""
        launcher = Path(self.folder) / LAUNCHER_NAME
        line = f"export ORCA_CLI_COMMAND={PRINT_PROGRAM}; {LAUNCHER_NAME} {RUN_MARK}"
        environment = {"PATH": f"{self.folder}:{SEARCH_PATH}"}

        launcher.write_text(STAND_IN_LAUNCHER_TEXT)
        launcher.chmod(LAUNCHER_MODE)
        with mock.patch.dict(expand_shell_command.__globals__, {"_KNOWN_APP_LAUNCHERS": (str(launcher),)}):
            calls = expand_shell_command(line, self.folder, NO_CONFIG_DIRECTORY, environment)
        for shell, options in [(ZSH, ZSH_OPTIONS), (BASH, BASH_OPTIONS)]:
            with self.subTest(shell=shell):
                self.assertEqual(run_shell(shell, options, f"PATH={self.folder}:$PATH; {line}", self.folder), RUN_MARK)
        self.assertTrue(any(call.dynamic_name or call.argv[:1] == [PRINT_PROGRAM] for call in calls))


if __name__ == "__main__":
    unittest.main()
