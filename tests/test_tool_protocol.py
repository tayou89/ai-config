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
import datetime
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
SCRIPT_COMMAND = re.compile(
    r'^python3 -S "\$HOME/\.claude/scripts/hook-runner\.py" "\$HOME/\.claude/scripts/([a-z_-]+\.py)"$',
)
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
CODEX_TRANSCRIPT = "/experiment/home/.codex/sessions/2026/12/01/rollout-2026-12-01T15-41-35-01a23056.jsonl"
# Inputs Codex 0.163.0 sent its hooks in isolated runs on 2026-12-01, with the run's folder written as /experiment.
CODEX_INPUTS = {
    "PreToolUsePatch": json.dumps(
        {
            "session_id": "01a23056-5cc2-7fc3-bdb6-59adc7d81ecd",
            "turn_id": "01a23056-5d30-76c2-948d-57ebb3b42071",
            "transcript_path": CODEX_TRANSCRIPT,
            "cwd": "/experiment/project",
            "hook_event_name": "PreToolUse",
            "model": "gpt-6-astra",
            "permission_mode": "bypassPermissions",
            "tool_name": "apply_patch",
            "tool_input": {"command": "*** Begin Patch\n*** Add File: a.txt\n+hello\n*** End Patch\n"},
            "tool_use_id": "c2",
        }
    ),
    "StopFirst": json.dumps(
        {
            "session_id": "01a2305c-6bd4-7452-9058-15530cbe1659",
            "turn_id": "01a2305c-6c30-79d0-9af8-6ca20f89d885",
            "transcript_path": CODEX_TRANSCRIPT,
            "cwd": "/experiment/project",
            "hook_event_name": "Stop",
            "model": "gpt-6-astra",
            "permission_mode": "bypassPermissions",
            "stop_hook_active": False,
            "last_assistant_message": "first answer",
        }
    ),
    "SessionStart": json.dumps(
        {
            "session_id": "01a23056-5cc2-7fc3-bdb6-59adc7d81ecd",
            "transcript_path": CODEX_TRANSCRIPT,
            "cwd": "/experiment/project",
            "hook_event_name": "SessionStart",
            "model": "gpt-6-astra",
            "permission_mode": "bypassPermissions",
            "source": "startup",
        }
    ),
}
_UNIVERSAL_FIELDS = frozenset({"systemMessage"})
CODEX_TEXT_FIELDS = frozenset({"reason", "permissionDecisionReason", "additionalContext", "systemMessage"})
CODEX_ANSWER_FIELDS = {
    PRE_TOOL_USE: (
        _UNIVERSAL_FIELDS | {"hookSpecificOutput", "decision", "reason"},
        frozenset({"hookEventName", "permissionDecision", "permissionDecisionReason", "additionalContext"}),
    ),
    POST_TOOL_USE: (
        _UNIVERSAL_FIELDS | {"hookSpecificOutput", "decision", "reason"},
        frozenset({"hookEventName", "additionalContext"}),
    ),
    USER_PROMPT_SUBMIT: (
        _UNIVERSAL_FIELDS | {"hookSpecificOutput", "decision", "reason"},
        frozenset({"hookEventName", "additionalContext"}),
    ),
    SESSION_START: (_UNIVERSAL_FIELDS | {"hookSpecificOutput"}, frozenset({"hookEventName", "additionalContext"})),
    "Stop": (_UNIVERSAL_FIELDS | {"decision", "reason"}, frozenset()),
}


def load_module(name: str) -> ModuleType:
    specification = importlib.util.spec_from_file_location(name, SCRIPTS_DIRECTORY / f"{name}.py")

    if specification and specification.loader:
        module = importlib.util.module_from_spec(specification)

        sys.modules[name] = module
        specification.loader.exec_module(module)
        return module
    else:
        raise ImportError(f"cannot load {name}")


if str(SCRIPTS_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIRECTORY))

from patch_files import PatchError

tool_protocol = load_module("tool_protocol")
CLAUDE_CODE_ARGUMENTS = [tool_protocol.TOOL_OPTION, tool_protocol.CLAUDE_CODE]
CODEX_ARGUMENTS = [tool_protocol.TOOL_OPTION, tool_protocol.CODEX]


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
    # bulletin-hook.py shows only entries dated within its last 7 days, so the fixed 2026-12-01 entry this wrote gave no
    # answer from 2026-12-08 on.
    (root / BULLETIN_FILE).write_text(
        f"# Bulletin\n\n- {datetime.date.today().isoformat()} 10:00 notice for every session\n",
        encoding="utf-8",
    )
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

    def test_the_tool_name_comes_from_the_first_argument_alone(self) -> None:
        option = tool_protocol.TOOL_OPTION
        wrapped = ["--around", "formatter", option, tool_protocol.CODEX]
        cases = (
            ([], tool_protocol.CLAUDE_CODE),
            (wrapped, tool_protocol.CLAUDE_CODE),
            ([option, tool_protocol.CODEX], tool_protocol.CODEX),
            ([f"{option}={tool_protocol.CODEX}"], tool_protocol.CODEX),
            ([option, UNKNOWN_TOOL], UNKNOWN_TOOL),
            ([option], ""),
            ([f"{option}="], ""),
        )

        for arguments, name in cases:
            with self.subTest(arguments=arguments):
                self.assertEqual(tool_protocol.read_tool_name(arguments), name)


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


class CodexProtocolTest(unittest.TestCase):
    """The answers follow Codex 0.163.0's hook schemas (codex-rs/hooks/schema/generated/*.command.output.schema.json)
    and its output parser, which refuses `continue:false`, `stopReason`, and `suppressOutput` before a call, an
    allow without a changed input, an ask, an old-form approve, a field holding something other than text where text
    goes, and a changed result after a call, dropping the whole answer."""

    protocol = tool_protocol.select_protocol(CODEX_ARGUMENTS)

    def test_the_option_names_codex_in_either_form(self) -> None:
        inline = tool_protocol.select_protocol([f"{tool_protocol.TOOL_OPTION}={tool_protocol.CODEX}"])

        self.assertIs(inline, self.protocol)
        self.assertIsNot(self.protocol, tool_protocol.CLAUDE_CODE_PROTOCOL)

    def test_input_is_read_without_codex_s_own_session_file(self) -> None:
        for name, text in CODEX_INPUTS.items():
            with self.subTest(name=name):
                expected = {key: value for key, value in json.loads(text).items() if key != "transcript_path"}

                self.assertEqual(self.protocol.read_input(text), expected)
        self.assertEqual(self.protocol.read_input("[1]"), [1])

    def test_a_shell_line_codex_applies_as_a_patch_reaches_the_checks_as_the_patch_tool(self) -> None:
        """Codex applies a lone here-document to apply_patch itself, as written, in the `cd` folder joined as written
        (experiment e13 and invocation.rs); Claude Code runs the same line in the shell."""
        patch = "*** Begin Patch\n*** Add File: a.txt\n+$HOME\n*** End Patch"
        cases = (
            ("apply_patch <<'EOF'\n" + patch + "\nEOF\n", "/work"),
            ("cd ~ && apply_patch <<EOF\n" + patch + "\nEOF", "/work/~"),
            ("cd /abs && applypatch first second <<'EOF'\n" + patch + "\nEOF", "/abs"),
        )

        for command, folder in cases:
            with self.subTest(command=command):
                shell_call = {TOOL_NAME_KEY: BASH, TOOL_INPUT_KEY: {"command": command}, "cwd": "/work", "turn_id": "t"}
                patch_call = {TOOL_NAME_KEY: "apply_patch", TOOL_INPUT_KEY: {"command": patch}, "cwd": folder}

                self.assertEqual(self.protocol.read_input(json.dumps(shell_call)), {**patch_call, "turn_id": "t"})
                self.assertEqual(tool_protocol.CLAUDE_CODE_PROTOCOL.read_input(json.dumps(shell_call)), shell_call)

    def test_a_shell_line_codex_runs_stays_a_shell_call_and_an_unclear_one_raises(self) -> None:
        patch = "*** Begin Patch\n*** Add File: a.txt\n+x\n*** End Patch"
        run = {TOOL_NAME_KEY: BASH, TOOL_INPUT_KEY: {"command": "apply_patch <<'EOF'\n" + patch + "\nEOF\necho done"}}
        unclear = {
            TOOL_NAME_KEY: BASH,
            TOOL_INPUT_KEY: {"command": 'cd "$DIR" && apply_patch <<EOF\n' + patch + "\nEOF"},
        }

        self.assertEqual(self.protocol.read_input(json.dumps(run)), run)
        with self.assertRaises(PatchError):
            self.protocol.read_input(json.dumps(unclear))

    def test_answers_codex_reads_pass_unchanged(self) -> None:
        cases = (
            (PRE_TOOL_USE, deny_answer("blocked")),
            (PRE_TOOL_USE, {"hookSpecificOutput": {"hookEventName": PRE_TOOL_USE, "additionalContext": "note"}}),
            (POST_TOOL_USE, {"hookSpecificOutput": {"hookEventName": POST_TOOL_USE, "additionalContext": "note"}}),
            (POST_TOOL_USE, {"decision": "block", "reason": "why"}),
            (PRE_TOOL_USE, {"decision": "block", "reason": "old form"}),
            (SESSION_START, {"hookSpecificOutput": {"hookEventName": SESSION_START, "additionalContext": "note"}}),
            (
                USER_PROMPT_SUBMIT,
                {"hookSpecificOutput": {"hookEventName": USER_PROMPT_SUBMIT, "additionalContext": "x"}},
            ),
            ("Stop", {"decision": "block", "reason": "write it in Korean"}),
            ("Stop", {"systemMessage": "shown"}),
        )

        for event, answer in cases:
            with self.subTest(event=event, answer=answer):
                self.assertEqual(self.protocol.write_output(event, answer), answer)

    def test_an_ask_becomes_a_deny_that_hands_the_call_to_the_user(self) -> None:
        answer = {
            "hookSpecificOutput": {
                "hookEventName": PRE_TOOL_USE,
                "permissionDecision": "ask",
                "permissionDecisionReason": "a push",
            }
        }
        written = self.protocol.write_output(PRE_TOOL_USE, answer) or {}
        output = written["hookSpecificOutput"]

        self.assertEqual(output["permissionDecision"], "deny")
        self.assertTrue(output["permissionDecisionReason"].startswith("Codex cannot ask the user before a call"))
        self.assertTrue(output["permissionDecisionReason"].endswith(":\na push"))

    def test_an_ask_without_a_reason_still_hands_the_call_to_the_user(self) -> None:
        answer = {"hookSpecificOutput": {"hookEventName": PRE_TOOL_USE, "permissionDecision": "ask"}}
        output = (self.protocol.write_output(PRE_TOOL_USE, answer) or {})["hookSpecificOutput"]

        self.assertEqual(output["permissionDecision"], "deny")
        self.assertTrue(output["permissionDecisionReason"].startswith("Codex cannot ask the user before a call"))

    def test_an_allow_and_an_empty_answer_give_none(self) -> None:
        allow = {
            "hookSpecificOutput": {
                "hookEventName": PRE_TOOL_USE,
                "permissionDecision": "allow",
                "permissionDecisionReason": "fine",
            }
        }
        allow_with_note = {"hookSpecificOutput": {**allow["hookSpecificOutput"], "additionalContext": "note"}}

        self.assertIsNone(self.protocol.write_output(PRE_TOOL_USE, allow))
        self.assertIsNone(self.protocol.write_output(PRE_TOOL_USE, None))
        self.assertIsNone(self.protocol.write_output(PRE_TOOL_USE, {}))
        self.assertEqual(
            self.protocol.write_output(PRE_TOOL_USE, allow_with_note),
            {"hookSpecificOutput": {"hookEventName": PRE_TOOL_USE, "additionalContext": "note"}},
        )

    def test_answers_codex_would_drop_raise(self) -> None:
        cases = (
            (POST_TOOL_USE, {"hookSpecificOutput": {"hookEventName": POST_TOOL_USE, "updatedToolOutput": {}}}),
            (PRE_TOOL_USE, {"continue": False, "stopReason": "stop"}),
            (PRE_TOOL_USE, {"suppressOutput": True}),
            (PRE_TOOL_USE, {"decision": "approve", "reason": "old form"}),
            (PRE_TOOL_USE, {**deny_answer("new form"), "decision": "block", "reason": "old form"}),
            (PRE_TOOL_USE, deny_answer("   ")),
            (PRE_TOOL_USE, {"hookSpecificOutput": {"hookEventName": PRE_TOOL_USE, "updatedInput": {}}}),
            (PRE_TOOL_USE, {"hookSpecificOutput": {"hookEventName": PRE_TOOL_USE, "permissionDecision": "deny"}}),
            (PRE_TOOL_USE, {"hookSpecificOutput": {"hookEventName": PRE_TOOL_USE, "permissionDecision": "defer"}}),
            (PRE_TOOL_USE, {"hookSpecificOutput": {"hookEventName": PRE_TOOL_USE, "permissionDecisionReason": "x"}}),
            (PRE_TOOL_USE, {"hookSpecificOutput": {"hookEventName": POST_TOOL_USE, "additionalContext": "x"}}),
            (POST_TOOL_USE, {"decision": "block", "reason": "  "}),
            (POST_TOOL_USE, {"decision": "approve", "reason": "x"}),
            (POST_TOOL_USE, {"reason": "no decision"}),
            ("Stop", {"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": "x"}}),
            ("Notification", {"systemMessage": "x"}),
        )

        for event, answer in cases:
            with self.subTest(event=event, answer=answer), self.assertRaises(ValueError):
                self.protocol.write_output(event, answer)
        wrong_types: tuple[dict[str, Any], ...] = (
            {"hookSpecificOutput": "deny"},
            {"hookSpecificOutput": {"hookEventName": PRE_TOOL_USE, "additionalContext": 42}},
            {"systemMessage": {}},
            {"decision": "block", "reason": ["why"]},
        )

        for answer in wrong_types:
            with self.subTest(answer=answer), self.assertRaises(TypeError):
                self.protocol.write_output(PRE_TOOL_USE, answer)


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

    def test_every_answering_hook_answers_codex_in_its_form(self) -> None:
        """Codex gets the answer Claude Code gets, as its protocol writes it, in fields Codex takes."""
        codex = tool_protocol.select_protocol(CODEX_ARGUMENTS)

        for script, event in list_hook_runs():
            hook_input = ANSWERING_INPUTS[script](self._root) if script in ANSWERING_INPUTS else {}

            if hook_input.get(EVENT_KEY) == event:
                with self.subTest(script=script, event=event):
                    claude_answer = self._run(script, event, [])
                    codex_answer = self._run(script, event, CODEX_ARGUMENTS)
                    written = codex.write_output(event, json.loads(claude_answer.stdout))
                    answer = json.loads(codex_answer.stdout)

                    self.assertEqual((codex_answer.exit_code, answer), (claude_answer.exit_code, written))
                    self.assertTrue(is_codex_answer(event, answer), answer)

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


def deny_answer(reason: str) -> dict[str, Any]:
    payload = {"hookEventName": PRE_TOOL_USE, "permissionDecision": "deny", "permissionDecisionReason": reason}

    return {"hookSpecificOutput": payload}


def is_codex_answer(event: str, answer: dict[str, Any]) -> bool:
    """Whether an answer holds only fields and values Codex 0.163.0 takes for the event, read from its schemas."""
    fields, specific_fields = CODEX_ANSWER_FIELDS[event]
    specific = answer.get("hookSpecificOutput", {})
    decision = answer.get("decision")
    permission = specific.get("permissionDecision")
    texts = [value for key, value in (*answer.items(), *specific.items()) if key in CODEX_TEXT_FIELDS]

    return (
        set(answer) <= fields
        and all(isinstance(text, str) for text in texts)
        and set(specific) <= specific_fields
        and specific.get("hookEventName", event) == event
        and decision in (None, "block")
        and (decision is None or bool(str(answer.get("reason", "")).strip()))
        and permission in (None, "deny")
        and (permission is None or bool(str(specific.get("permissionDecisionReason", "")).strip()))
    )


def _is_cache(path: Path) -> bool:
    return not CACHE_FOLDER_NAMES.isdisjoint(path.parts)


if __name__ == "__main__":
    unittest.main()
