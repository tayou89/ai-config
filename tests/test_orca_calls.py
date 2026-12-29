#!/usr/bin/env python3
"""Tests for scripts/orca_calls.py: which Orca calls write no file in the folder they name, which terminals a close
ends, and which conversation a new terminal reopens."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from workflow_world import load_script

command_reading = load_script("command_reading")
integration_commands = load_script("integration_commands")
orca_calls = load_script("orca_calls")
FOLDER = "path:/work/task"
RESUMED_SESSION = "3f2b9c1e-0d4a-4b7e-9f10-2a3b4c5d6e7f"
PLUGIN_FOLDER = "/home/user/.orca/claude-agent-view/54750e2410c362736f11/orca-agent-view"
MAC_PLUGIN_FOLDER = (
    "/Users/user/Library/Application Support/orca/claude-agent-view/6de969e792c52ed046dd/orca-agent-view"
)
PLUGIN_VARIABLE = "ORCA_CLAUDE_AGENT_VIEW_PLUGIN_DIR"
PLUGIN_LAUNCH = f"claude --plugin-dir {PLUGIN_FOLDER} --model m 'brief'"
CONFIG_VARIABLE = "CLAUDE_CONFIG_DIR"
MAC_ORCA_LAUNCHER = """#!/usr/bin/env bash
set -euo pipefail
APP_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ORCA_BIN="$APP_ROOT/Contents/MacOS/Orca"
ELECTRON_RUN_AS_NODE=1 "$ORCA_BIN" "$APP_ROOT/Contents/Resources/app.asar.unpacked/out/cli/index.js" "$@"
"""


def setUpModule() -> None:
    """The reader takes shell aliases from the Claude folder's shell snapshots, so an empty folder keeps the aliases of
    the computer running the tests, such as macOS's `ls -G`, out of what a line runs (seen on the Mac, 2026-12-11)."""
    folder = tempfile.TemporaryDirectory()
    configuration = mock.patch.dict(os.environ, {CONFIG_VARIABLE: folder.name})

    unittest.addModuleCleanup(folder.cleanup)
    configuration.start()
    unittest.addModuleCleanup(configuration.stop)


def judge(command: str) -> list[bool]:
    return [orca_calls.writes_no_folder(call) for call in orca_calls.expand_command(command, "/work", environment={})]


class RestingProcessTest(unittest.TestCase):
    def test_resident_helpers_and_quiet_shells_are_not_busy(self) -> None:
        """An idle child's terminal on the Mac held the prompt's gitstatusd and Git's file-change monitor under a
        watcher shell, which made its close ask (2026-12-14); a dev server or a push under a shell stays busy."""
        parents = {10: 1, 11: 10, 12: 10, 13: 12, 14: 12, 20: 1, 21: 20, 30: 1, 31: 30, 40: 1, 41: 40, 42: 40}
        programs = {
            10: "-/bin/zsh",
            11: "/Users/user/.cache/gitstatus/gitstatusd-darwin-arm64",
            12: "/bin/sh",
            13: "/usr/bin/git",
            14: "/bin/sh",
            20: "bash",
            21: "node",
            30: "zsh",
            31: "/usr/bin/git",
            40: "/bin/sh",
            41: "node",
            42: "/usr/bin/git",
        }
        commands = {
            13: "/usr/bin/git fsmonitor--daemon run --detach",
            21: "node server.js",
            31: "git push origin main",
            40: "/bin/sh -c npm run dev & git fsmonitor--daemon run",
            41: "npm run dev",
            42: "git fsmonitor--daemon run",
        }
        table = integration_commands.ProcessTable(parents, programs, commands)

        self.assertEqual(table.list_busy([10, 11, 12, 13, 14]), set())
        self.assertEqual(table.list_busy([20, 21, 30, 31]), {20, 21, 30, 31})
        self.assertEqual(table.list_busy([40, 41, 42]), {40, 41})

    def test_claude_codes_file_monitor_with_settings_before_its_command_rests(self) -> None:
        """Claude Code 2.1.351 starts Git's file monitor with dozens of `-c` settings, one holding spaces, inside a
        shell that ends it with its parent; the pattern that wanted `fsmonitor--daemon` right after `git` matched none
        of them (2026-12-17), while a command that only names the monitor in a message stays busy."""
        settings = '-c protocol.ext.allow=never -c core.alternateRefsCommand=f() { git --git-dir="$1" for-each-ref; }; f -c core.fsmonitor= -c core.quotePath=false'
        monitor = f"/Library/Developer/CommandLineTools/usr/bin/git {settings} fsmonitor--daemon run"
        wrapper = f'/bin/sh -c exec 3<&0; "$@" & watcher=$!; (read -r _ <&3; kill 0) & stopper=$!; wait $watcher; kill $stopper sh /usr/bin/git {settings} fsmonitor--daemon run'
        parents = {10: 1, 11: 10, 12: 10, 20: 1}
        programs = {10: "/bin/sh", 11: "/Library/Developer/CommandLineTools/usr/bin/git", 12: "sh", 20: "/usr/bin/git"}
        commands = {10: wrapper, 11: monitor, 12: wrapper, 20: "git commit -m fsmonitor--daemon run now"}
        table = integration_commands.ProcessTable(parents, programs, commands)

        self.assertEqual(table.list_busy([10, 11, 12]), set())
        self.assertEqual(table.list_busy([20]), {20})

    def test_only_gits_own_options_stand_before_a_resting_file_monitor(self) -> None:
        """The monitor's command follows Git's own options and ends with its own, a count given after a space
        included; a Git command whose message ends in the monitor's words is at work (review, 2026-12-21)."""
        cases = {
            "/usr/bin/git fsmonitor--daemon run --ipc-threads 8": set(),
            "/usr/bin/git -c core.fsmonitor= fsmonitor--daemon run --detach": set(),
            "/usr/bin/git commit -m fix fsmonitor--daemon run": {10},
            "/usr/bin/git log fsmonitor--daemon run": {10},
            "/usr/bin/git --git-dir=/x commit -m foo fsmonitor--daemon run": {10},
            "/usr/bin/git -C /x commit -m note git fsmonitor--daemon run": {10},
        }

        for command, expected in cases.items():
            with self.subTest(command=command):
                table = integration_commands.ProcessTable({10: 1}, {10: "/usr/bin/git"}, {10: command})

                self.assertEqual(table.list_busy([10]), expected)
        named_python = integration_commands.ProcessTable({10: 1}, {10: "python3"}, {10: "git fsmonitor--daemon run"})

        self.assertEqual(named_python.list_busy([10]), {10})

    def test_a_shell_rests_only_when_all_under_it_rests_or_is_named_resting(self) -> None:
        """Processes the caller names as resting count as helpers do, so a shell above them rests, while a program
        other than a shell above them still works (review, 2026-12-21: a runner above a finished child was skipped)."""
        parents = {10: 1, 11: 10, 20: 1, 21: 20}
        programs = {10: "-zsh", 11: "claude", 20: "python3", 21: "claude"}
        table = integration_commands.ProcessTable(parents, programs, {})

        self.assertEqual(table.list_busy([10, 11], resting=[11]), set())
        self.assertEqual(table.list_busy([20, 21], resting=[21]), {20})
        self.assertEqual(table.list_busy([10, 11]), {10, 11})

    def test_a_terminals_processes_include_those_heading_the_device_its_holders_run_on(self) -> None:
        """macOS hides the handles of login and zsh while gitstatusd shows its handle under a shell whose parent ended,
        so a terminal's login and shells are found by the device (8 of 8 Orca terminals, 2026-12-29); a device a
        program on another device opened adds nothing, nor does a holder on no device."""
        parents = {10: 9, 11: 10, 12: 1, 13: 12, 20: 11, 21: 20, 22: 21, 30: 1, 40: 9}
        programs = {9: "orca-terminal-host", 10: "/usr/bin/login", 11: "-/bin/zsh", 12: "-/bin/zsh", 13: "gitstatusd"}
        programs.update({20: "/usr/bin/script", 21: "/bin/zsh", 22: "gitstatusd", 30: "gitstatusd", 40: "/bin/zsh"})
        terminals = {9: "??", 10: "ttys1", 11: "ttys1", 12: "ttys1", 13: "ttys1", 20: "ttys1", 21: "ttys2", 22: "ttys2"}
        terminals.update({30: "??", 40: "ttys3"})
        table = integration_commands.ProcessTable(parents, programs, {}, terminals)

        self.assertEqual(table.list_terminal_processes([13]), {10, 11, 12, 13, 20, 21, 22})
        self.assertEqual(table.list_terminal_processes([22]), {22})
        self.assertEqual(table.list_terminal_processes([30]), {30})

    def test_only_a_terminals_prompt_shells_and_its_login_wait_on_what_runs_under_them(self) -> None:
        """A shell the terminal itself runs rests only at its prompt, since one given a script runs it, as a script
        waiting in `read` does (review, 2026-12-29); a shell a program started, as Claude Code starts its helpers'
        shells, rests by its name as before, and login rests only at a terminal's head."""
        parents = {10: 9, 11: 10, 13: 11, 14: 13, 15: 9, 12: 15, 20: 9, 30: 9, 31: 30}
        programs = {9: "orca-terminal-host", 10: "/usr/bin/login", 11: "-/bin/zsh", 12: "/bin/zsh", 13: "claude"}
        programs.update({14: "/bin/sh", 15: "/bin/zsh", 20: "/bin/zsh", 30: "/bin/zsh", 31: "/usr/bin/login"})
        commands = {10: "/usr/bin/login -flpq user /bin/zsh", 11: "-/bin/zsh -l", 12: "/bin/zsh build.sh"}
        commands.update({13: "claude", 14: "/bin/sh -c read -r _", 15: "/bin/zsh -l", 20: "/bin/zsh -i"})
        commands.update({30: "zsh run.sh", 31: "login"})
        terminals = dict.fromkeys([10, 11, 12, 13, 14, 15, 20, 30, 31], "ttys1")
        table = integration_commands.ProcessTable(parents, programs, commands, {9: "??", **terminals})

        self.assertEqual(table.list_busy([15, 12]), {15, 12})
        self.assertEqual(table.list_busy([14, 20]), set())
        self.assertEqual(table.list_busy([10, 11, 13, 14], resting=[13]), set())
        self.assertEqual(table.list_busy([30, 31]), {30, 31})

    def test_the_process_table_reads_each_process_terminal(self) -> None:
        listing = (
            "  10     1 ttys001  /usr/bin/login\n  11    10 ??       /Applications/My App.app/Contents/MacOS/My App"
        )

        with mock.patch.object(integration_commands, "run_required", side_effect=[listing, "10 1 login\n"]):
            table = integration_commands.read_process_table()
        self.assertEqual(table.terminals, {10: "ttys001", 11: "??"})
        self.assertEqual(table.programs[11], "/Applications/My App.app/Contents/MacOS/My App")

    def test_a_terminal_whose_seen_processes_are_only_helpers_has_a_program_besides(self) -> None:
        """macOS hides an Apple-signed shell's terminal handle from `ps -E` but shows gitstatusd's, so helpers seen
        alone stand for a shell that cannot be seen (review, 2026-12-14)."""
        parents = {10: 1, 11: 10, 12: 10, 20: 1}
        programs = {
            10: "-/bin/zsh",
            11: "/Users/user/.cache/gitstatus/gitstatusd-darwin-arm64",
            12: "/usr/bin/git",
            20: "bash",
        }
        commands = {12: "/usr/bin/git fsmonitor--daemon run --detach"}
        table = integration_commands.ProcessTable(parents, programs, commands)

        self.assertFalse(table.has_non_helper([11, 12]))
        self.assertFalse(table.has_non_helper([99]))
        self.assertTrue(table.has_non_helper([10, 11]))
        self.assertTrue(table.has_non_helper([20]))


class WritesNoFolderTest(unittest.TestCase):
    def test_message_terminal_and_listing_calls_write_no_folder(self) -> None:
        commands = [
            "orca orchestration send --to term_x --subject s --body 'see /work/task/a.md'",
            "orca orchestration reply --id msg_1 --body done",
            "orca orchestration check --terminal term_x",
            "orca orchestration inbox --terminal term_x --json",
            f"orca terminal close --worktree '{FOLDER}' --all",
            "orca terminal list --json",
            "orca terminal read --terminal term_x --screen",
            "orca terminal rename --terminal term_x --title t",
            "orca terminal wait --terminal term_x",
            f"orca worktree show --worktree '{FOLDER}' --json",
            "orca worktree list --json",
            "orca --json orchestration check",
            "orca orchestration --json check --terminal term_x",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(judge(command), [True])

    def test_a_terminal_that_only_reopens_a_conversation_writes_no_folder(self) -> None:
        command = (
            f"orca terminal create --worktree '{FOLDER}' --command \"claude --resume {RESUMED_SESSION} 'go on'\" --json"
        )

        self.assertEqual(judge(command), [True])

    def test_calls_that_run_remove_or_type_something_are_judged_as_before(self) -> None:
        commands = [
            f"orca terminal create --worktree '{FOLDER}' --command 'rm -rf src'",
            f"orca terminal create --worktree '{FOLDER}' --title t --keep-open --json",
            f"orca terminal create --worktree '{FOLDER}' --command \"{PLUGIN_LAUNCH}\"",
            f"orca terminal create --worktree '{FOLDER}' --command \"claude --settings s.json -p 'brief'\"",
            f"orca terminal create --worktree '{FOLDER}' --command \"claude 'x' > /work/task/out.txt\"",
            f"orca terminal create --worktree '{FOLDER}' --command \"claude 'x'; rm /work/task/a\"",
            f"orca terminal create --worktree '{FOLDER}' --command \"$LAUNCH\"",
            f"orca terminal create --worktree '{FOLDER}' --command claude --command 'rm a'",
            "orca terminal send --terminal term_x --text 'rm a'",
            f"orca worktree rm --worktree '{FOLDER}'",
            "orca worktree create --name task-b",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(judge(command), [False])

    def test_only_closing_or_stopping_terminals_stops_them(self) -> None:
        """A command word known only when the line runs may be close, so it counts (review, 2026-12-07)."""
        stopping = [
            f"orca terminal close --worktree '{FOLDER}' --all",
            "orca terminal stop --terminal term_x",
            'orca terminal "$VERB" --terminal term_x',
        ]
        others = ["orca terminal create --json", "orca terminal list", "orca orchestration send --to t --body b", "ls"]

        for command in stopping + others:
            with self.subTest(command=command):
                calls = orca_calls.expand_command(command, "/work", environment={})
                self.assertEqual([orca_calls.stops_terminals(call) for call in calls], [command in stopping])

    def test_other_programs_and_hidden_orca_commands_are_not_folderless(self) -> None:
        self.assertEqual(judge("cat /work/task/a.md"), [False])
        self.assertEqual(judge('orca "$ACTION" close --all'), [False])


def read_last_call(command: str) -> object:
    """The call a line runs last, which for an Orca call with a substitution in its words is Orca's own."""
    return orca_calls.expand_command(command, "/work", environment={})[-1]


class OrcaTextTest(unittest.TestCase):
    """Orca passes a prompt, a message's subject and body, a comment, a task's spec, notes, and titles, and the like on
    as text, never opening a path in them, while a terminal's command runs (Orca 1.4.283 command help, read
    2026-12-11)."""

    def test_the_text_orca_passes_on_is_left_out_of_the_path_words(self) -> None:
        cases = {
            "orca agent launch --agent claude --worktree path:/w/x --prompt 'read /w/y/a.md'": [
                "agent",
                "launch",
                "--agent",
                "claude",
                "--worktree",
                "path:/w/x",
                "--prompt",
            ],
            "orca orchestration send --to t --subject 'about /w/y' --body='see /w/y'": [
                "orchestration",
                "send",
                "--to",
                "t",
                "--subject",
            ],
            "orca worktree create --name n --comment /w/y --phase /w/z": [
                "worktree",
                "create",
                "--name",
                "n",
                "--comment",
                "--phase",
            ],
            "orca orchestration task-create --spec 'read /w/y' --task-title /w/z --display-name /w/z": [
                "orchestration",
                "task-create",
                "--spec",
                "--task-title",
                "--display-name",
            ],
            "orca terminal create --title /w/y --command 'ls /w/z'": [
                "terminal",
                "create",
                "--title",
                "--command",
                "ls /w/z",
            ],
            "orca agent launch --prompt --worktree=path:/w/x": ["agent", "launch", "--prompt", "--worktree=path:/w/x"],
            "ls --prompt /w/y": ["--prompt", "/w/y"],
        }

        for command, words in cases.items():
            with self.subTest(command=command):
                self.assertEqual(orca_calls.list_path_words(read_last_call(command)), words)

    def test_a_launch_starts_its_agent_in_the_last_workspace_it_names(self) -> None:
        """Orca keeps an option's last value and reads `current` and `active`, like no --worktree, as the workspace of
        the call's folder; `path:` and `id:` name a folder outright (Orca 1.4.283, read 2026-12-11)."""
        cases = {
            "orca agent launch --agent claude --worktree path:/w/x --prompt p": "/w/x",
            "orca agent launch --agent claude --worktree=id:1::/w/x --prompt p": "/w/x",
            "orca agent launch --agent claude --worktree path:sub/x --prompt p": "/work/sub/x",
            "orca agent launch --agent claude --worktree current --worktree path:/w/x": "/w/x",
            "orca agent launch --agent claude --worktree path:/w/x --worktree current": None,
            "orca agent launch --agent claude --worktree active --prompt p": None,
            "orca agent launch --agent claude --prompt p": None,
            "orca agent launch --agent claude --worktree --prompt p": None,
            'orca agent launch --agent claude --worktree path:/w/x "$(pick)"': None,
            "orca worktree create --name n --agent claude --prompt p": None,
            "orca terminal create --worktree path:/w/x": None,
        }

        for command, expected in cases.items():
            with self.subTest(command=command), mock.patch.object(orca_calls.subprocess, "run") as run:
                self.assertEqual(orca_calls.find_launch_folder(read_last_call(command)), expected)
                run.assert_not_called()

    def test_any_other_selector_is_placed_by_orca(self) -> None:
        command = "orca agent launch --agent claude --worktree name:task-a --prompt p"

        with mock.patch.object(orca_calls.subprocess, "run", return_value=shown("local", "/w/a")) as run:
            self.assertEqual(orca_calls.find_launch_folder(read_last_call(command)), "/w/a")
        self.assertEqual(run.call_args.args[0][1:5], ["worktree", "show", "--worktree", "name:task-a"])

    def test_a_launch_whose_folder_cannot_be_read_raises(self) -> None:
        """A word known only when the line runs, a selector Orca does not place, or variables that send the launch to
        another computer or workspace (review, 2026-12-11)."""
        commands = [
            'orca agent launch --agent claude --worktree "$W" --prompt p',
            "orca agent launch --agent claude --worktree name:task-a --prompt p",
            "orca agent launch --agent claude --environment mac --prompt p",
            "ORCA_ENVIRONMENT=mac orca agent launch --agent claude --prompt p",
            "ORCA_PAIRING_CODE=x orca agent launch --agent claude --worktree current",
            "ORCA_WORKTREE_ID=x orca agent launch --agent claude --prompt p",
        ]

        for command in commands:
            with (
                self.subTest(command=command),
                mock.patch.object(orca_calls.subprocess, "run", return_value=shown("local")),
                self.assertRaises(orca_calls.OrcaLookupError),
            ):
                orca_calls.find_launch_folder(read_last_call(command))
        with (
            mock.patch.dict(orca_calls.os.environ, {"ORCA_ENVIRONMENT": "mac"}),
            self.assertRaises(orca_calls.OrcaLookupError),
        ):
            orca_calls.find_launch_folder(read_last_call("orca agent launch --agent claude --prompt p"))

    def test_a_value_known_only_when_the_line_runs_stays_a_value_of_any_option_that_takes_one(self) -> None:
        """A message's recipient or a reply's id from a variable left the message unread as one that writes no folder,
        and its text was then searched for folders (review, 2026-12-11); a value after a switch may still be an option."""
        cases = {
            'orca orchestration send --to "$TO" --subject s --body b': True,
            'orca orchestration reply --id "$ID" --body b': True,
            'orca terminal read --terminal "$T" --screen': True,
            'orca orchestration send --json "$X" --to t --subject s': False,
            "orca agent list --worktree path:/w/x --json": True,
            "orca orchestration worker-read --dispatch d --limit 20": True,
            "orca orchestration task-create --spec s": False,
        }

        for command, expected in cases.items():
            with self.subTest(command=command):
                self.assertEqual(orca_calls.writes_no_folder(read_last_call(command)), expected)


class ReopenedSessionTest(unittest.TestCase):
    def reopened(self, command: str, host: str = "local") -> list[str | None]:
        calls = orca_calls.expand_command(command, "/work", environment={})

        with mock.patch.object(orca_calls.subprocess, "run", return_value=shown(host)) as run:
            found = [orca_calls.find_reopened_session(call) for call in calls]
        self.lookups = [call.args[0] for call in run.call_args_list]
        return found

    def test_a_terminal_that_only_resumes_a_conversation_names_it(self) -> None:
        command = f"orca terminal create --worktree '{FOLDER}' --command \"claude --resume {RESUMED_SESSION} 'go on'\""

        self.assertEqual(self.reopened(command), [RESUMED_SESSION])
        self.assertEqual(self.lookups, [["orca", "worktree", "show", "--worktree", FOLDER, "--json"]])

    def test_the_callers_own_workspace_needs_no_lookup(self) -> None:
        """With no workspace named, or `current`, Orca opens the terminal where the call runs, on this computer."""
        for workspace in ("", "--worktree current "):
            command = f'orca terminal create {workspace}--command "claude --resume {RESUMED_SESSION}"'

            with self.subTest(command=command):
                self.assertEqual(self.reopened(command), [RESUMED_SESSION])
                self.assertEqual(self.lookups, [])

    def test_a_reopening_names_the_options_it_gives(self) -> None:
        """Each option that sets how the conversation runs counts in either spelling, and a call that is no reopening
        gives none, so the shell guard checks only reopenings (follow-up of 2026-12-11)."""
        resume = f"--resume {RESUMED_SESSION}"
        cases = [
            (f"claude {resume}", orca_calls.ReopenOptions(False, False, False)),
            (f"claude --model opus --effort high {resume}", orca_calls.ReopenOptions(False, True, True)),
            (f"claude --model=opus --effort=high -r {RESUMED_SESSION}", orca_calls.ReopenOptions(False, True, True)),
            (
                f"claude --dangerously-skip-permissions --effort xhigh {resume}",
                orca_calls.ReopenOptions(True, False, True),
            ),
            (f"claude --model= --effort '' {resume}", orca_calls.ReopenOptions(False, False, False)),
            (f"claude --model ' ' --effort=high {resume}", orca_calls.ReopenOptions(False, False, True)),
            (f"claude --model opus --model= --effort high {resume}", orca_calls.ReopenOptions(False, False, True)),
            (f"claude --model opus --effort high --effort '' {resume}", orca_calls.ReopenOptions(False, True, False)),
            ("claude 'Do x'", None),
        ]

        for claude, expected in cases:
            command = f'orca terminal create --command "{claude}"'
            call = orca_calls.expand_command(command, "/work", environment={})[0]

            with self.subTest(command=command):
                self.assertEqual(orca_calls.find_reopen_options(call), expected)
        self.assertIsNone(orca_calls.find_reopen_options(orca_calls.expand_command("orca terminal list", "/w")[0]))

    def test_a_reopening_misses_the_bypass_switch_only_for_a_caller_in_bypass_mode(self) -> None:
        given = orca_calls.ReopenOptions(has_bypass=False, has_model=True, has_effort=False)

        self.assertEqual(given.list_missing(needs_bypass=False), ["--effort"])
        self.assertEqual(given.list_missing(needs_bypass=True), ["--effort", "--dangerously-skip-permissions"])
        self.assertEqual(orca_calls.ReopenOptions(True, True, True).list_missing(needs_bypass=True), [])

    def test_a_workspace_that_runs_elsewhere_or_cannot_be_told_raises(self) -> None:
        """A workspace over SSH opens the terminal on that computer, whose running conversations this one cannot
        list (review, 2026-12-07)."""
        command = f"orca terminal create --worktree '{FOLDER}' --command \"claude --resume {RESUMED_SESSION}\""
        dynamic = f'orca terminal create --worktree "$W" --command "claude --resume {RESUMED_SESSION}"'

        for check in (lambda: self.reopened(command, "ssh-laptop"), lambda: self.reopened(dynamic)):
            with self.subTest(check=check), self.assertRaises(orca_calls.OrcaLookupError):
                check()
        with (
            mock.patch.object(orca_calls.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "x")),
            self.assertRaises(orca_calls.OrcaLookupError),
        ):
            orca_calls.find_reopened_session(orca_calls.expand_command(command, "/work", environment={})[0])

    def test_only_orcas_own_plugins_keep_a_reopening(self) -> None:
        """A plugin outside the folder Orca gives its tabs runs code of its own when the conversation starts, which
        no guard judges, so the call is judged as a new start (review, 2026-12-07). Orca keeps that folder in its data
        folder, which differs between the laptop, the Mac, and a data folder of Orca's own choosing, as the caller's
        terminal shows it (review, 2026-12-08)."""
        own_data = "/srv/orca-data/claude-agent-view/0123456789abcdef0123/orca-agent-view"
        kept = [PLUGIN_FOLDER, MAC_PLUGIN_FOLDER, own_data]
        refused = [
            "/tmp/p",
            "/tmp/.orca/claude-agent-view/54750e2410c362736f11/orca-agent-view",
            "/home/user/.orca/claude-agent-view/x/orca-agent-view",
            "/home/user/.orca/claude-agent-view/54750e2410c362736f11/other",
            "/home/user/.orca/claude-agent-view/../../p",
            "/srv/other/claude-agent-view/0123456789abcdef0123/orca-agent-view",
        ]
        other_plugin = f'orca terminal create --command "claude --plugin-dir /tmp/p --resume {RESUMED_SESSION}"'

        with mock.patch.dict(orca_calls.os.environ, {PLUGIN_VARIABLE: own_data}):
            for folder in [*kept, *refused]:
                command = (
                    f"orca terminal create --command \"claude --plugin-dir='{folder}' --resume {RESUMED_SESSION}\""
                )
                expected = [RESUMED_SESSION] if folder in kept else [None]

                with self.subTest(folder=folder):
                    self.assertEqual(self.reopened(command), expected)
        self.assertEqual(judge(other_plugin), [False])

    def test_other_calls_reopen_nothing(self) -> None:
        commands = [
            f"orca terminal create --worktree '{FOLDER}' --command \"claude 'brief'\"",
            f"orca terminal send --terminal term_x --text 'claude --resume {RESUMED_SESSION}'",
            f"claude --resume {RESUMED_SESSION}",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.reopened(command), [None])

    def test_a_reopening_on_another_computer_raises(self) -> None:
        """By its option or by the variables Orca reads for one (review, 2026-12-11)."""
        resume = f"--command \"claude --resume {RESUMED_SESSION} 'go on'\""
        commands = [
            f"orca terminal create --environment mac {resume}",
            f"ORCA_ENVIRONMENT=mac orca terminal create {resume}",
            f"ORCA_WORKTREE_ID=x orca terminal create {resume}",
        ]

        for command in commands:
            with self.subTest(command=command), self.assertRaises(orca_calls.OrcaLookupError):
                self.reopened(command)


class TryExpandCommandTest(unittest.TestCase):
    def test_a_line_too_deep_to_follow_reads_as_no_calls(self) -> None:
        too_deep = orca_calls.ExpansionLimitError("too deep")

        with mock.patch.object(orca_calls, "expand_shell_command", side_effect=too_deep):
            self.assertEqual(orca_calls.try_expand_command("ls", "/work"), [])
        self.assertEqual([call.argv for call in orca_calls.try_expand_command("ls -a", "/work", {})], [["ls", "-a"]])


def listed(rows: list[dict[str, object]], **fields: object) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], 0, json.dumps({"result": {"terminals": rows, **fields}}), "")


def row(
    handle: str,
    folder: str = "/work/task",
    connected: bool = True,
    agent: str | None = None,
    tab: str | None = None,
    orphaned: bool = False,
    host: str = "local",
) -> dict[str, object]:
    return {
        "handle": handle,
        "title": handle,
        "worktreePath": folder,
        "connected": connected,
        "orphaned": orphaned,
        "agentIdentity": agent,
        "tabId": f"pty:{handle}" if orphaned else tab or f"tab-{handle}",
        "executionHostId": host,
    }


def gone(code: str) -> subprocess.CompletedProcess[str]:
    """Orca's answer to `terminal show` for a handle no live terminal holds, written to standard output."""
    return subprocess.CompletedProcess([], 1, json.dumps({"ok": False, "error": {"code": code, "message": code}}), "")


def shown(host: str, path: str | None = None) -> subprocess.CompletedProcess[str]:
    worktree = {"hostId": host, **({"path": path} if path is not None else {})}

    return subprocess.CompletedProcess([], 0, json.dumps({"result": {"worktree": worktree}}), "")


class OrcaRoutingTest(unittest.TestCase):
    """A line that changes where Orca acts before calling it (review, 2026-12-11)."""

    def is_rerouted(self, command: str) -> bool:
        return command_reading.is_orca_rerouted(orca_calls.expand_command(command, "/work", environment={}))

    def test_a_variable_set_cleared_or_assigned_before_orca_reroutes_it(self) -> None:
        commands = [
            "export ORCA_ENVIRONMENT=laptop; orca terminal close --terminal term_a",
            "unset ORCA_WORKTREE_ID; orca terminal close",
            "ORCA_PAIRING_CODE=x; orca terminal close --terminal term_a",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.is_rerouted(command))

    def test_orca_words_and_lines_without_orca_do_not(self) -> None:
        commands = [
            "orca orchestration send --to term_a --body 'set ORCA_ENVIRONMENT first'",
            "export ORCA_ENVIRONMENT=laptop; echo done",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertFalse(self.is_rerouted(command))

    def test_words_handed_to_a_program_the_shell_starts_change_no_routing(self) -> None:
        """A program the shell starts gets a copy of the variables, so a routing variable's name in its words, or in a
        value a builtin gives another name, changes nothing (2026-12-14, after such lines asked on 2026-12-12 and
        2026-12-14)."""
        commands = [
            "git commit -m 'use $ORCA_TERMINAL_HANDLE' && orca terminal list",
            "python3 -c 'print(1)' '$ORCA_TERMINAL_HANDLE'; orca terminal list",
            "export BODY='use $ORCA_TERMINAL_HANDLE'; orca terminal list",
            "local note='ORCA_ENVIRONMENT is set'; orca terminal list",
            'export PATH="$HOME/bin:$PATH"; orca terminal list',
            "ORCA_ENVIRONMENT_NOTE=x python3 x.py; orca terminal list",
            "printf '%s' \"$BODY\" > f; orca orchestration send --to term_a --body-file f",
            "print -r -- 'use $ORCA_TERMINAL_HANDLE'; orca terminal list",
            "printf -v BODY '%s' 'use $ORCA_TERMINAL_HANDLE'; orca terminal list",
            "sh -c 'export ORCA_ENVIRONMENT=x'; sh -c 'orca terminal list'",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertFalse(self.is_rerouted(command))

    def test_the_shell_binding_a_name_it_learns_or_running_unread_code_reroutes(self) -> None:
        """The shell itself may set a routing variable through a name known only when the line runs, code the hook
        could not read, a function body, a trap, a reference, or math (2026-12-14)."""
        commands = [
            'unset "$V"; orca terminal list',
            'read -r "$V" < f; orca terminal list',
            'declare "$N"=x; orca terminal list',
            'printf -v "$V" x; orca terminal list',
            'eval "$X"; orca terminal list',
            "source ./missing.sh; orca terminal list",
            "builtin export ORCA_ENVIRONMENT=x; orca terminal list",
            "f() { export ORCA_ENVIRONMENT=x; }; f; orca terminal list",
            "trap 'export ORCA_ENVIRONMENT=x' EXIT; orca terminal list",
            "f() { :; }; ORCA_ENVIRONMENT=mac f; orca terminal list",
            "vared ORCA_ENVIRONMENT; orca terminal list",
            "print -v ORCA_ENVIRONMENT mac; orca terminal list",
            "declare -n ref=ORCA_ENVIRONMENT; ref=x; orca terminal list",
            "let ORCA_ENVIRONMENT++; orca terminal list",
            '"$CMD" ORCA_ENVIRONMENT=x; orca terminal list',
            "declare -i n='ORCA_WORKTREE_ID=0'; orca terminal list",
            "export 'a[x=1,ORCA_ENVIRONMENT=2]=3'; orca terminal list",
            "declare 'a[x=1,ORCA_ENVIRONMENT=2]=3'; orca terminal list",
            "local 'a=([ORCA_WORKTREE_ID=0]=1)'; orca terminal list",
            'integer "$V"=1; orca terminal list',
            'private "$V"=x; orca terminal list',
            'vared "$V"; orca terminal list',
            'print -v "$V" mac; orca terminal list',
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.is_rerouted(command))

    def test_math_parameters_and_zsh_builtins_that_set_a_routing_variable_reroute(self) -> None:
        """An exported routing variable changed by math, a `${name:=value}`, a subscript, or a zsh builtin reaches
        Orca as an assignment would, and so does one whose name only the run knows; these shapes passed as no
        change before (follow-up of 2026-12-14; plan-command-reading-tighten, 2026-12-27)."""
        commands = [
            "a[ORCA_ENVIRONMENT=2]=3; orca terminal list",
            "a+=([ORCA_ENVIRONMENT=1]=2); orca terminal list",
            "(( ORCA_ENVIRONMENT = 1 )); orca terminal list",
            ": ${ORCA_ENVIRONMENT:=mac}; orca terminal list",
            "echo $(( ORCA_ENVIRONMENT = 1 )); orca terminal list",
            "echo ${a[ORCA_ENVIRONMENT=1]}; orca terminal list",
            "[[ ORCA_ENVIRONMENT=1 -eq 1 ]]; orca terminal list",
            "x=$(cat f); (( x )); orca terminal list",
            "(( $V = 1 )); orca terminal list",
            "P=ORCA; (( ${P}_ENVIRONMENT = 1 )); orca terminal list",
            "(( ORCA_ENVIRONMENT ||= 1 )); orca terminal list",
            "cat <<EOF\n${ORCA_ENVIRONMENT:=mac}\nEOF\norca terminal list",
            "zformat -f ORCA_ENVIRONMENT mac a:1; orca terminal list",
            "zstyle -s ':c' s ORCA_ENVIRONMENT; orca terminal list",
            "zmodload zsh/datetime; strftime -s ORCA_ENVIRONMENT '%Y' 0; orca terminal list",
        ]
        reading = ["(( a == b )); orca terminal list", "echo $((n+1)); orca terminal list"]

        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.is_rerouted(command))
        for command in reading:
            with self.subTest(command=command):
                self.assertFalse(self.is_rerouted(command))

    def test_a_change_inside_another_process_reaches_only_the_orca_calls_it_runs(self) -> None:
        """On the Mac, Orca's command is a bash script that starts Orca under a name known only when it runs, with the
        line's words, so the guard read the message text as a change and asked on every such line; a change inside
        another process reaches only the Orca calls that process runs (2026-12-14)."""
        with tempfile.TemporaryDirectory() as folder:
            launcher = Path(folder) / "orca"
            launcher.write_text(MAC_ORCA_LAUNCHER, encoding="utf-8")
            launcher.chmod(0o755)
            harmless = [
                f"{launcher} orchestration send --to term_a --body 'close: orca terminal close --terminal \"$ORCA_TERMINAL_HANDLE\"'",
                f"sh -c 'export ORCA_ENVIRONMENT=x'; {launcher} terminal list",
            ]
            rerouting = [
                f"export ORCA_ENVIRONMENT=laptop; {launcher} terminal list",
                f"bash -c 'export ORCA_ENVIRONMENT=x; {launcher} terminal list'",
            ]

            for command in harmless:
                with self.subTest(command=command):
                    self.assertFalse(self.is_rerouted(command))
            for command in rerouting:
                with self.subTest(command=command):
                    self.assertTrue(self.is_rerouted(command))

    def test_env_clearing_a_variable_counts_as_setting_it_on_the_call(self) -> None:
        """`env -u` and `env -i` change what Orca reads although they set no value (review, 2026-12-11)."""
        commands = [
            "env -u ORCA_WORKTREE_ID orca terminal list",
            "env -uORCA_WORKTREE_ID orca terminal list",
            "env --unset=ORCA_WORKTREE_ID orca terminal list",
            "env -iu PATH orca terminal list",
            "env -0u ORCA_WORKTREE_ID orca terminal list",
            "env -i orca terminal list",
        ]
        kept = orca_calls.expand_command("env -C -i orca terminal list", "/work", environment={"ORCA_WORKTREE_ID": "w"})

        for command in commands:
            with self.subTest(command=command):
                call = orca_calls.expand_command(command, "/work", environment={"ORCA_WORKTREE_ID": "w"})[0]

                self.assertEqual(call.argv[:3], ["orca", "terminal", "list"])
                self.assertIn(("ORCA_WORKTREE_ID", ""), call.assignments)
        self.assertNotIn(("ORCA_WORKTREE_ID", ""), kept[0].assignments)


class ListStoppedTerminalsTest(unittest.TestCase):
    """Which live terminals a close would end, as Orca lists them (review, 2026-12-07)."""

    def stopped(self, command: str, result: subprocess.CompletedProcess[str], own: str = "") -> list[str]:
        calls = orca_calls.expand_command(command, "/work", environment={})

        with (
            mock.patch.object(orca_calls.subprocess, "run", return_value=result) as run,
            mock.patch.dict(orca_calls.os.environ, {orca_calls.ORCA_HANDLE_VARIABLE: own}),
        ):
            found = [terminal.handle for call in calls for terminal in orca_calls.list_stopped_terminals(call)]
        self.arguments = run.call_args.args[0] if run.call_args else []
        self.folder = run.call_args.kwargs.get("cwd") if run.call_args else None
        return found

    def test_a_handle_picks_its_terminal(self) -> None:
        rows = [row("term_a"), row("term_b"), row("term_gone", connected=False)]

        self.assertEqual(self.stopped("orca terminal close --terminal term_a", listed(rows)), ["term_a"])
        self.assertEqual(self.stopped("orca terminal close --terminal term_gone", listed(rows)), ["term_gone"])

    def test_terminals_whose_pane_is_gone_are_listed_too(self) -> None:
        """Orca marks a terminal orphaned when no pane holds it while its process runs, and closing the workspace's
        terminals ends it too (Orca 1.4.283 server, read 2026-12-07; review, 2026-12-07)."""
        rows = [row("term_a", orphaned=True), row("term_b")]

        self.assertEqual(
            self.stopped(f"orca terminal close --worktree '{FOLDER}' --all", listed(rows)), ["term_a", "term_b"]
        )
        self.assertEqual(self.stopped("orca terminal close --terminal term_a", listed(rows)), ["term_a"])

    def test_a_workspace_selector_lists_through_orca(self) -> None:
        rows = [row("term_a", agent="claude"), row("term_b")]

        found = self.stopped(f"orca terminal close --worktree '{FOLDER}' --all", listed(rows))

        self.assertEqual(found, ["term_a", "term_b"])
        self.assertIn("--worktree", self.arguments)

    def test_closing_a_tab_ends_every_terminal_in_it(self) -> None:
        rows = [row("term_a", tab="tab-1"), row("term_b", tab="tab-1"), row("term_c", tab="tab-2")]
        whole_tab = self.stopped("orca terminal close --terminal term_a --tab", listed(rows))

        self.assertEqual(whole_tab, ["term_a", "term_b"])
        self.assertEqual(self.stopped("orca terminal close --terminal term_a", listed(rows)), ["term_a"])

    def test_a_close_with_no_handle_counts_every_terminal_where_it_runs(self) -> None:
        """Orca closes the active pane of the workspace that holds the call's folder, which the hook cannot tell
        (Orca 1.4.283 close handler, read 2026-12-07)."""
        rows = [row("term_a"), row("term_b")]

        self.assertEqual(self.stopped("orca terminal close", listed(rows)), ["term_a", "term_b"])
        self.assertEqual(self.arguments[-3:], ["--worktree", "current", "--json"])
        self.assertEqual(self.folder, "/work")

    def test_the_callers_own_terminal_is_left_out(self) -> None:
        found = self.stopped("orca terminal close --terminal term_a", listed([row("term_a")]), own="term_a")

        self.assertEqual(found, [])

    def test_the_terminals_folder_computer_and_connection_are_read(self) -> None:
        calls = orca_calls.expand_command("orca terminal close --terminal term_a", "/work", environment={})
        rows = [row("term_a", host="ssh-laptop", connected=False)]

        with mock.patch.object(orca_calls.subprocess, "run", return_value=listed(rows)):
            terminal = orca_calls.list_stopped_terminals(calls[0])[0]
        self.assertEqual(
            (terminal.folder, terminal.is_remote, terminal.is_connected), (Path("/work/task"), True, False)
        )

    def test_what_cannot_be_listed_raises(self) -> None:
        failed = subprocess.CompletedProcess([], 1, "", "selector_not_found")
        cases = [
            ("orca terminal close --terminal term_a", failed),
            ("orca terminal close --terminal term_a", subprocess.CompletedProcess([], 0, "not json", "")),
            ("orca terminal close --terminal term_a", subprocess.CompletedProcess([], 0, '{"result": {}}', "")),
            ("orca terminal close --environment mac --terminal term_a", listed([row("term_a")])),
            ("ORCA_ENVIRONMENT=mac orca terminal close --terminal term_a", listed([row("term_a")])),
            ("ORCA_WORKSPACE_ID=x orca terminal close", listed([row("term_a")])),
            ('orca terminal close --terminal "$HANDLE"', listed([row("term_a")])),
            ("orca terminal close --terminal term_a", listed([row("term_a")], truncated=True)),
            ("orca terminal close --terminal term_a", listed([row("term_a")], totalCount=2)),
        ]

        for command, result in cases:
            with self.subTest(command=command), self.assertRaises(orca_calls.OrcaLookupError):
                self.stopped(command, result)

    def test_a_call_with_no_known_folder_raises(self) -> None:
        call = orca_calls.expand_command("orca terminal close --terminal term_a", None, environment={})[0]

        with self.assertRaises(orca_calls.OrcaLookupError):
            orca_calls.list_stopped_terminals(call)

    def test_the_holders_of_each_terminal_are_the_processes_holding_its_handle(self) -> None:
        holders = {10: "term_a", 11: "term_a", 20: "term_b"}

        with mock.patch.object(orca_calls, "read_process_variable", return_value=holders):
            found = orca_calls.list_terminal_holders(["term_a", "term_b", "term_c"])
        self.assertEqual(found, {"term_a": {10, 11}, "term_b": {20}, "term_c": set()})

    def test_on_macos_a_handle_is_read_from_the_environment_ps_adds_last(self) -> None:
        """`ps -E` adds the environment after the command's own words, so a word of the command that looks like the
        handle does not count (review, 2026-12-08)."""
        listing = (
            "  101 node app.js ORCA_TERMINAL_HANDLE=term_other HOME=/Users/u ORCA_TERMINAL_HANDLE=term_real\n"
            "  102 -zsh HOME=/Users/u ORCA_TERMINAL_HANDLE=term_b\n"
            "  103 /usr/sbin/syslogd"
        )

        with (
            mock.patch.object(integration_commands.sys, "platform", "darwin"),
            mock.patch.object(integration_commands, "run_required", return_value=listing),
        ):
            found = integration_commands.read_process_variable(orca_calls.ORCA_HANDLE_VARIABLE)
        self.assertEqual(found, {101: "term_real", 102: "term_b"})

    def test_a_handle_missing_from_the_list_or_an_option_without_a_value_raises(self) -> None:
        """A handle this computer's Orca does not list may be another computer's terminal, reached through a variable
        set earlier on the line, so not finding it must not read as nothing to close (review, 2026-12-11)."""
        rows = [row("term_a")]

        with mock.patch.object(orca_calls, "read_process_variable", return_value={}):
            for command in ("orca terminal close --terminal term_remote", "orca terminal close --terminal"):
                with self.subTest(command=command), self.assertRaises(orca_calls.OrcaLookupError):
                    self.stopped(command, listed(rows))

    def test_a_handle_orca_says_is_gone_names_nothing_to_close(self) -> None:
        """A task tab that closed itself leaves its handle out of the list, and Orca closes nothing for a handle it
        answers no live terminal holds (Orca 1.4.323, 2026-12-29); any other answer, a terminal Orca shows, or a process
        still holding the handle keeps it unknown, as does a handle the list shows again, as while Orca reattaches its
        terminals after a restart (review of the code, 2026-12-29)."""
        calls = orca_calls.expand_command("orca terminal close --terminal term_gone --tab", "/work", environment={})
        before = listed([row("term_a")])
        cases: list[
            tuple[
                subprocess.CompletedProcess[str],
                dict[int, str],
                subprocess.CompletedProcess[str],
                list[orca_calls.OrcaTerminal] | None,
            ]
        ] = [
            (gone("terminal_handle_stale"), {}, before, []),
            (gone("terminal_not_found"), {}, before, []),
            (gone("terminal_handle_stale"), {}, listed([row("term_a"), row("term_gone")]), None),
            (gone("terminal_handle_stale"), {10: "term_gone"}, before, None),
            (gone("runtime_unavailable"), {}, before, None),
            (subprocess.CompletedProcess([], 1, "not json", ""), {}, before, None),
            (subprocess.CompletedProcess([], 0, '{"ok": true, "result": {"terminal": {}}}', ""), {}, before, None),
        ]

        for answer, holders, after, expected in cases:
            with (
                self.subTest(answer=answer.stdout, holders=holders, after=after.stdout),
                mock.patch.object(orca_calls.subprocess, "run", side_effect=[before, answer, after]) as run,
                mock.patch.object(orca_calls, "read_process_variable", return_value=holders),
            ):
                if expected is None:
                    self.assertRaises(orca_calls.OrcaLookupError, orca_calls.list_stopped_terminals, calls[0])
                else:
                    self.assertEqual(orca_calls.list_stopped_terminals(calls[0]), expected)
                    shown = run.call_args_list[1].args[0][1:5]

                    self.assertEqual(shown, ["terminal", "show", "--terminal", "term_gone"])

    def test_orca_shows_which_panes_ended_their_turn(self) -> None:
        """Orca's state also covers the background work an agent left running, and its main state the agent's own turn
        (Orca 1.4.323, 2026-12-29: masters whose turns had ended showed "working" and "done"), so a pane's turn ended
        when its main state is done, or its state where no main state is given, in every row Orca shows for it; a
        terminal's pane is keyed as Orca keys an agent's."""
        agents = [
            {"paneKey": "tab-1:leaf-1", "state": "done", "mainAgentState": "done"},
            {"paneKey": "tab-2:leaf-2", "state": "working", "mainAgentState": "done", "workingMode": "monitoring"},
            {"paneKey": "tab-3:leaf-3", "state": "done"},
            {"paneKey": "tab-4:leaf-4", "state": "waiting", "mainAgentState": "waiting"},
            {"paneKey": "tab-5:leaf-5", "state": "done", "mainAgentState": "done"},
            {"paneKey": "tab-5:leaf-5", "state": "working", "mainAgentState": "working"},
            {"state": "done", "mainAgentState": "done"},
        ]
        answer = subprocess.CompletedProcess([], 0, json.dumps({"ok": True, "result": {"agents": agents}}), "")
        failed = subprocess.CompletedProcess([], 0, json.dumps({"ok": True, "result": {}}), "")
        calls = orca_calls.expand_command("orca terminal close --terminal term_a", "/work", environment={})

        with mock.patch.object(orca_calls.subprocess, "run", return_value=answer):
            self.assertEqual(orca_calls.list_turn_ended_panes(), {"tab-1:leaf-1", "tab-2:leaf-2", "tab-3:leaf-3"})
        with mock.patch.object(orca_calls.subprocess, "run", return_value=failed):
            self.assertRaises(orca_calls.OrcaLookupError, orca_calls.list_turn_ended_panes)
        with mock.patch.object(orca_calls.subprocess, "run", return_value=listed([{**row("term_a"), "leafId": "l"}])):
            self.assertEqual(orca_calls.list_stopped_terminals(calls[0])[0].pane, "tab-term_a:l")
        with mock.patch.object(orca_calls.subprocess, "run", return_value=listed([row("term_a")])):
            self.assertIsNone(orca_calls.list_stopped_terminals(calls[0])[0].pane)

    def test_the_local_environment_is_this_computer(self) -> None:
        """Orca keeps the last `--environment` and runs here for `local` (Orca 1.4.283, read 2026-12-11); a pairing
        code, an option without a value, or a later remote name is another computer."""
        rows = [row("term_a")]
        remote = [
            "orca terminal close --pairing-code local --terminal term_a",
            "orca terminal close --environment local --environment mac --terminal term_a",
            "orca terminal close --terminal term_a --environment",
        ]

        self.assertEqual(
            self.stopped("orca terminal close --environment mac --environment local --terminal term_a", listed(rows)),
            ["term_a"],
        )
        for command in remote:
            with self.subTest(command=command), self.assertRaises(orca_calls.OrcaLookupError):
                self.stopped(command, listed(rows))

    def test_options_orca_reads_without_a_value_are_not_taken_as_named(self) -> None:
        """Orca makes a value option right before the command words, or one followed by `--...` or nothing, a switch
        (Orca 1.4.283 parseArgs, read 2026-12-12), so the close still counts and an unnamed target is not known."""
        rows = [row("term_a")]
        unnamed = [
            "orca terminal close --terminal --tab",
            "orca terminal close --worktree --all",
            "orca terminal close --worktree=",
        ]
        launches = [
            "orca --prompt agent launch --agent claude --worktree path:/v --prompt b",
        ]
        own_workspace = [
            "orca agent launch --agent claude --worktree path:/s --worktree --prompt p",
            "orca agent launch --agent claude --worktree path:/s --worktree",
        ]
        leading = orca_calls.expand_command("orca --terminal terminal close --terminal term_a", "/work", environment={})

        self.assertTrue(orca_calls.stops_terminals(leading[0]))
        for command in unnamed:
            with self.subTest(command=command), self.assertRaises(orca_calls.OrcaLookupError):
                self.stopped(command, listed(rows))
        for command in launches:
            call = orca_calls.expand_command(command, "/work", environment={})[0]

            with self.subTest(command=command), self.assertRaises(orca_calls.OrcaLookupError):
                orca_calls.find_launch_folder(call)
        for command in own_workspace:
            with self.subTest(command=command):
                call = orca_calls.expand_command(command, "/w", environment={})[0]

                self.assertIsNone(orca_calls.find_launch_folder(call))

    def test_other_names_variables_and_hosts_that_move_orca_count(self) -> None:
        """`orca-ide` is the same command, and `ORCA_CLI_CWD` or `--host` sends it elsewhere (Orca 1.4.283, read
        2026-12-12)."""
        renamed = orca_calls.expand_command("orca-ide terminal close --terminal term_a", "/work", environment={})
        commands = [
            "ORCA_CLI_CWD=/v orca terminal close --terminal term_a",
            "orca terminal close --host mac --terminal term_a",
        ]

        self.assertTrue(orca_calls.stops_terminals(renamed[0]))
        for command in commands:
            with self.subTest(command=command), self.assertRaises(orca_calls.OrcaLookupError):
                self.stopped(command, listed([row("term_a")]))

    def test_orca_that_cannot_start_raises(self) -> None:
        calls = orca_calls.expand_command("orca terminal close --terminal term_a", "/work", environment={})

        with (
            mock.patch.object(orca_calls.subprocess, "run", side_effect=OSError("no orca")),
            self.assertRaises(orca_calls.OrcaLookupError),
        ):
            orca_calls.list_stopped_terminals(calls[0])


if __name__ == "__main__":
    unittest.main()
