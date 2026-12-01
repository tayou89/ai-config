#!/usr/bin/env python3
"""Tests for scripts/tool_protocol.py: which protocol a hook command selects, and Claude Code's unchanged answers.

The answer tests run every hook script settings.json registers, on every event it runs on, in a freshly made
temporary home: once with an unknown tool named, which every hook must answer as its own error (only the error's kind
for a hook whose errors may quote a secret), so none ignores the option, and twice more with and without
`--tool claude-code`, comparing exit codes, answers, error output, and the files each run leaves. The hooks in
`ANSWERING_INPUTS` get an input and files that make them answer, so the comparison covers a refusal, a notice before
a call, a notice after it, a closing check, and the notices at a session's start and a user's turn. A registered
command these tests cannot read fails them, so a hook cannot drop out of the comparison unseen.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple
from unittest import mock

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIRECTORY = REPOSITORY_ROOT / "scripts"
SETTINGS_FILE = REPOSITORY_ROOT / "settings.json"
SCRIPT_COMMAND = re.compile(r'^python3 "\$HOME/\.claude/scripts/([a-z_-]+\.py)"$')
# Registered commands that run no hook script of this repository: the configuration pull and the compaction text.
OTHER_COMMAND_STARTS = ("python3 -c ", "cat ")
UNKNOWN_TOOL = "other-tool"
EVENT_KEY = "hook_event_name"
TOOL_NAME_KEY = "tool_name"
TOOL_INPUT_KEY = "tool_input"
SOURCE_KEY = "source"
STARTUP = "startup"
PRE_TOOL_USE = "PreToolUse"
POST_TOOL_USE = "PostToolUse"
SESSION_START = "SessionStart"
USER_PROMPT_SUBMIT = "UserPromptSubmit"
BASH = "Bash"
WRITE = "Write"
TOOL_EVENTS = frozenset({PRE_TOOL_USE, POST_TOOL_USE, "PostToolUseFailure", "PreSkillShellCommand"})
# Hooks with an entry of their own, whose every error, an unknown tool's included, is printed with exit 0, since they
# only add a notice; every other hook answers through run_hook, which exits 1 when it has no input to answer.
NOTICE_HOOKS = frozenset({"bulletin-hook.py", "config-sync-hook.py", "project-goal-hook.py", "report-check-hook.py"})
# Folders of Python's bytecode caches, which only show which modules a run loaded.
CACHE_FOLDER_NAMES = frozenset({"__pycache__", "Caches"})
REPORT_FILE = "home/Documents/session-notes/demo/report.md"
BULLETIN_FILE = "home/Library/Application Support/Claude/side-session-notes/bulletin.md"
INSTALL_RECORD_FOLDER = "claude/.ai-config-install"


def load_module(name: str) -> ModuleType:
    specification = importlib.util.spec_from_file_location(name, SCRIPTS_DIRECTORY / f"{name}.py")

    if specification and specification.loader:
        module = importlib.util.module_from_spec(specification)

        sys.modules[name] = module
        specification.loader.exec_module(module)
        return module
    else:
        raise ImportError(f"cannot load {name}")


tool_protocol = load_module("tool_protocol")
CLAUDE_CODE_ARGUMENTS = [tool_protocol.TOOL_OPTION, tool_protocol.CLAUDE_CODE]


class Answer(NamedTuple):
    exit_code: int
    stdout: str
    stderr: str
    files: tuple[str, ...]


def list_registered_commands() -> list[tuple[str, str]]:
    """Each event settings.json registers a hook command for, with that command."""
    settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))

    return [
        (event, hook["command"])
        for event, entries in settings["hooks"].items()
        for entry in entries
        for hook in entry["hooks"]
    ]


def list_hook_runs() -> list[tuple[str, str]]:
    """Each script settings.json runs through a plain script command, once for every event it runs on."""
    runs = [(match.group(1), event) for event, match in _match_commands() if match]

    return list(dict.fromkeys(runs))


def list_unread_commands() -> list[str]:
    return [command for _, command in list_registered_commands() if not SCRIPT_COMMAND.match(command)]


def _match_commands() -> list[tuple[str, re.Match[str] | None]]:
    return [(event, SCRIPT_COMMAND.match(command)) for event, command in list_registered_commands()]


def make_plain_input(event: str) -> dict[str, Any]:
    if event in TOOL_EVENTS:
        return {EVENT_KEY: event, TOOL_NAME_KEY: BASH, TOOL_INPUT_KEY: {"command": "true"}}
    else:
        return {EVENT_KEY: event, "prompt": "hello", SOURCE_KEY: STARTUP, "last_assistant_message": "done"}


def write_answering_files(root: Path) -> None:
    """The files the answering inputs rely on: project rules with no goal, a settings file, a bulletin entry, a report
    with too long an opening, and a recorded checkout whose install check finds differences."""
    checkout = root / "checkout" / "scripts"

    (root / "project" / ".git").mkdir()
    (root / "project" / "AGENTS.md").write_text("# Rules\n\nNo goal here.\n", encoding="utf-8")
    (root / "project" / ".env").write_text("KEY=value\n", encoding="utf-8")
    for path in (root / BULLETIN_FILE, root / REPORT_FILE, checkout / "install.py", root / INSTALL_RECORD_FOLDER):
        path.parent.mkdir(parents=True, exist_ok=True)
    (root / BULLETIN_FILE).write_text("# Bulletin\n\n- 2026-12-01 10:00 notice for every session\n", encoding="utf-8")
    (root / REPORT_FILE).write_text("# Report\n\n" + "long opening text " * 200 + "\n", encoding="utf-8")
    (checkout / "install.py").write_text(
        "import sys\nprint('Only on this computer: x')\nsys.exit(7)\n", encoding="utf-8"
    )
    (root / INSTALL_RECORD_FOLDER).mkdir()
    (root / INSTALL_RECORD_FOLDER / "checkout").write_text(f"{checkout.parent}\n", encoding="utf-8")


ANSWERING_INPUTS: dict[str, Callable[[Path], dict[str, Any]]] = {
    "shell-guard-hook.py": lambda root: {
        EVENT_KEY: PRE_TOOL_USE,
        TOOL_NAME_KEY: BASH,
        TOOL_INPUT_KEY: {"command": "git commit -m change"},
    },
    "secret-read-guard-hook.py": lambda root: {
        EVENT_KEY: PRE_TOOL_USE,
        TOOL_NAME_KEY: "Read",
        TOOL_INPUT_KEY: {"file_path": str(root / "project" / ".env")},
    },
    "plan-reminder-hook.py": lambda root: {
        EVENT_KEY: PRE_TOOL_USE,
        TOOL_NAME_KEY: WRITE,
        TOOL_INPUT_KEY: {"file_path": str(root / "project" / "claude-plans" / "plan-x.md"), "content": "x"},
    },
    "reply-language-hook.py": lambda root: {
        EVENT_KEY: "Stop",
        "stop_hook_active": False,
        "last_assistant_message": "This closing message is written entirely in English words.",
    },
    "project-goal-hook.py": lambda root: {EVENT_KEY: SESSION_START, SOURCE_KEY: STARTUP},
    "config-sync-hook.py": lambda root: {EVENT_KEY: SESSION_START, SOURCE_KEY: STARTUP},
    "bulletin-hook.py": lambda root: {EVENT_KEY: USER_PROMPT_SUBMIT, "prompt": "hello"},
    "report-check-hook.py": lambda root: {
        EVENT_KEY: POST_TOOL_USE,
        TOOL_NAME_KEY: WRITE,
        TOOL_INPUT_KEY: {"file_path": str(root / REPORT_FILE)},
        "tool_response": {},
    },
}


class SelectProtocolTest(unittest.TestCase):
    def test_a_command_without_the_option_first_is_claude_code(self) -> None:
        wrapped = ["--around", "formatter", tool_protocol.TOOL_OPTION, UNKNOWN_TOOL]

        for arguments in ([], ["--now"], wrapped):
            with self.subTest(arguments=arguments):
                self.assertIs(tool_protocol.select_protocol(arguments), tool_protocol.CLAUDE_CODE_PROTOCOL)

    def test_the_option_names_claude_code_in_either_form(self) -> None:
        inline = [f"{tool_protocol.TOOL_OPTION}={tool_protocol.CLAUDE_CODE}"]

        for arguments in (CLAUDE_CODE_ARGUMENTS, inline):
            with self.subTest(arguments=arguments):
                self.assertIs(tool_protocol.select_protocol(arguments), tool_protocol.CLAUDE_CODE_PROTOCOL)

    def test_a_missing_or_unknown_tool_name_is_an_error(self) -> None:
        option = tool_protocol.TOOL_OPTION
        cases = (
            ([option], "needs the name"),
            ([f"{option}="], "needs the name"),
            ([option, UNKNOWN_TOOL], UNKNOWN_TOOL),
            ([f"{option}={UNKNOWN_TOOL}"], UNKNOWN_TOOL),
            ([option, "--now"], "--now"),
        )

        for arguments, message in cases:
            with self.subTest(arguments=arguments), self.assertRaisesRegex(ValueError, message):
                tool_protocol.select_protocol(arguments)


class ClaudeCodeProtocolTest(unittest.TestCase):
    def test_input_is_parsed_and_the_answer_passes_unchanged(self) -> None:
        protocol = tool_protocol.CLAUDE_CODE_PROTOCOL
        hook_input = {EVENT_KEY: PRE_TOOL_USE, TOOL_NAME_KEY: BASH, TOOL_INPUT_KEY: {"command": "true"}}
        answer = {"hookSpecificOutput": {"hookEventName": PRE_TOOL_USE, "permissionDecision": "ask"}}

        self.assertEqual(protocol.read_input(json.dumps(hook_input)), hook_input)
        self.assertIs(protocol.write_output(PRE_TOOL_USE, answer), answer)
        self.assertIsNone(protocol.write_output(PRE_TOOL_USE, None))

    def test_input_that_is_not_json_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            tool_protocol.CLAUDE_CODE_PROTOCOL.read_input("not json")


class PrintAnswerTest(unittest.TestCase):
    def test_an_answer_is_printed_as_json_and_no_answer_prints_nothing(self) -> None:
        answer = {"hookSpecificOutput": {"hookEventName": SESSION_START, "additionalContext": "note"}}

        for output, printed in ((answer, f"{json.dumps(answer)}\n"), (None, ""), ({}, "")):
            with self.subTest(output=output), contextlib.redirect_stdout(io.StringIO()) as stdout:
                tool_protocol.print_answer(tool_protocol.CLAUDE_CODE_PROTOCOL, SESSION_START, output)

                self.assertEqual(stdout.getvalue(), printed)

    def test_the_answer_printed_is_the_one_the_protocol_writes_for_the_event(self) -> None:
        written = {"hookSpecificOutput": {"hookEventName": SESSION_START, "additionalContext": "changed"}}
        protocol = mock.Mock(write_output=mock.Mock(return_value=written))

        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            tool_protocol.print_answer(protocol, SESSION_START, {"original": True})

        protocol.write_output.assert_called_once_with(SESSION_START, {"original": True})
        self.assertEqual(stdout.getvalue(), f"{json.dumps(written)}\n")


class HookAnswerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self._root = Path(self._directory.name).resolve() / "run"

    def tearDown(self) -> None:
        self._directory.cleanup()

    def test_every_registered_command_is_read(self) -> None:
        unread = [command for command in list_unread_commands() if not command.startswith(OTHER_COMMAND_STARTS)]

        self.assertEqual(unread, [])

    def test_every_hook_refuses_an_unknown_tool(self) -> None:
        """A guarding hook's settings entry blocks on exit 1, so a hook command that names an unknown tool must exit 1;
        a notice hook prints the error with exit 0 as it does every error. None writes anything."""
        for script, event in list_hook_runs():
            with self.subTest(script=script, event=event):
                answer = self._run(script, event, [tool_protocol.TOOL_OPTION, UNKNOWN_TOOL])
                exit_code = 0 if script in NOTICE_HOOKS else 1

                self.assertEqual((answer.exit_code, answer.stdout), (exit_code, ""))
                self.assertRegex(answer.stderr, f"{UNKNOWN_TOOL}|ValueError")
                self.assertEqual(answer.files, self._list_prepared_files())

    def test_every_hook_answers_claude_code_the_same_with_the_option(self) -> None:
        answered = set()

        for script, event in list_hook_runs():
            with self.subTest(script=script, event=event):
                without_option = self._run(script, event, [])
                with_option = self._run(script, event, CLAUDE_CODE_ARGUMENTS)

                self.assertEqual(with_option, without_option)
                if without_option.stdout:
                    answered.add(script)
        self.assertEqual(set(ANSWERING_INPUTS) - answered, set(), "these hooks gave no answer")

    def test_every_answering_hook_is_registered(self) -> None:
        self.assertLessEqual(set(ANSWERING_INPUTS), {script for script, _ in list_hook_runs()})

    def _run(self, script: str, event: str, arguments: list[str]) -> Answer:
        """Each run starts from the same files in the same place, so a record one run writes cannot change the
        other's answer."""
        project = self._root / "project"

        shutil.rmtree(self._root, ignore_errors=True)
        project.mkdir(parents=True)
        write_answering_files(self._root)
        environment = {
            **os.environ,
            "HOME": str(self._root / "home"),
            "CLAUDE_CONFIG_DIR": str(self._root / "claude"),
            "CODEX_HOME": str(self._root / "codex"),
            "REPLY_LANGUAGE": "ko",
        }
        make_input = ANSWERING_INPUTS.get(script)
        answering_input = make_input(self._root) if make_input else {}
        hook_input = answering_input if answering_input.get(EVENT_KEY) == event else make_plain_input(event)
        common = {
            "session_id": "session-1",
            "cwd": str(project),
            "transcript_path": str(project / "t.jsonl"),
            "tool_use_id": "call-1",
        }
        result = subprocess.run(
            [sys.executable, str(SCRIPTS_DIRECTORY / script), *arguments],
            input=json.dumps({**common, **hook_input}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=environment,
            cwd=project,
            check=False,
        )

        return Answer(result.returncode, result.stdout, result.stderr, self._list_files())

    def _list_prepared_files(self) -> tuple[str, ...]:
        """The files a run starts from, as `_run` makes them."""
        shutil.rmtree(self._root, ignore_errors=True)
        (self._root / "project").mkdir(parents=True)
        write_answering_files(self._root)
        return self._list_files()

    def _list_files(self) -> tuple[str, ...]:
        """The files under the run's folder, Python's caches left out."""
        paths = [path for path in self._root.rglob("*") if path.is_file() and not _is_cache(path)]

        return tuple(sorted(str(path.relative_to(self._root)) for path in paths))


def _is_cache(path: Path) -> bool:
    return not CACHE_FOLDER_NAMES.isdisjoint(path.parts)


if __name__ == "__main__":
    unittest.main()
