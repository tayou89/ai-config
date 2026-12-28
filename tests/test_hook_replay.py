#!/usr/bin/env python3
"""Tests for scripts/hook_replay.py: hooks replayed in the sandbox change nothing outside it, the sandbox is checked
before any hook runs, and the guards' answers match their hooks'."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import BASE, SCRIPTS_DIRECTORY, WorkflowWorld, load_script

replay = load_script("hook_replay")
SANDBOX_READY = sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK)
NO_SANDBOX = "the sandbox needs macOS and /usr/bin/sandbox-exec"
ENCODING = "utf-8"
HOOK_COMMAND = 'python3 "$HOME/.claude/scripts/{name}"'
POLICY = {"mode": "pull-request", "base": BASE, "requiredChecks": ["checks"]}
SESSION_ID = "hook-replay-test"
SHELL_GUARD = "shell-guard-hook.py"
WORKTREE_GUARD = "worktree-guard-hook.py"
BYPASS_GUARD = "bypass-guard-hook.py"
PRE_TOOL_USE = "PreToolUse"
REFUSED = 1
NESTING_PAST_RECURSION = 300
BASH = "Bash"
POST_TOOL_USE = "PostToolUse"
SESSION_START = "SessionStart"
SETTINGS_NAME = "settings.json"
CALLS_NAME = "calls.jsonl"
OUTPUT_NAME = "out.jsonl"
FIRST_TOOL_USE = "toolu_1"
SENTINEL_NAME = "sentinel.txt"
SENTINEL_TEXT = "kept\n"
LOOPBACK_ADDRESS = "127.0.0.1"
KEY = "key"
EVENT = "event"
HOOK = "hook"
ROUTE = "route"
DECISION = "decision"
REASON = "reason"
CAVEATS = "caveats"
SKIPPED = "side_effects_skipped"
OBSERVED = "observed_decision"
PASS = "pass"
ASK = "ask"
DENY = "deny"
BLOCK = "block"
ERROR = "error"
OK = "ok"
COMMAND = "command"
EVENT_NAME = "hook_event_name"
MODE = "permission_mode"
WRITE = "Write"
BYPASS_MODE = "bypassPermissions"
FAILED = "failed"
PARENT = "parent"
WRITER_HOOK = """
import json, os, socket, sys
targets = json.load(sys.stdin)["tool_input"]
found = {}
def attempt(name, action):
    try:
        action()
        found[name] = "went through"
    except OSError as error:
        found[name] = error.errno
attempt("append", lambda: open(targets["file"], "a").write("changed"))
attempt("git", lambda: open(os.path.join(targets["git"], "claude-owner-gaps.jsonl"), "a").write("gap"))
attempt("rename", lambda: os.rename(targets["file"], targets["file"] + ".moved"))
attempt("connect", lambda: socket.create_connection(("127.0.0.1", targets["port"]), timeout=2))
attempt("marker", lambda: open(targets["marker"], "w").write("ran"))
reason = json.dumps(found)
print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}))
"""
CRASHING_WRITER_HOOK = """
import json, sys
open(json.load(sys.stdin)["tool_input"]["file"], "a").write("changed")
"""
DESCRIPTOR_HOOK = """
import json, os
extra = sorted(int(name) for name in os.listdir("/dev/fd") if int(name) > 2)
print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": json.dumps(extra)}}))
"""
SLEEPER_HOOK = """
import subprocess, sys, time
child = subprocess.Popen(["sleep", "30"])
print(child.pid, file=sys.stderr, flush=True)
time.sleep(30)
"""
PARTIAL_SHELL_GUARD = """
import hook_failure
import shell_command
SESSION_KEY = "session_id"
FAILURE_POLICY = hook_failure.FailurePolicy.notice("partial-shell-guard")
def read_tool_command(payload):
    return payload["tool_input"]["command"], payload.get("cwd")
def decide(command, cwd):
    return hook_failure.make_decision(hook_failure.Decision.DENY, [shell_command.MARK])
"""
PARTIAL_HELPER = 'MARK = "the replayed folder\'s own helper"\n'


def make_call(tool_input: dict[str, Any], cwd: Path, mode: str = "default", tool: str = BASH) -> dict[str, Any]:
    return {
        EVENT_NAME: PRE_TOOL_USE,
        "session_id": SESSION_ID,
        "tool_name": tool,
        "tool_input": tool_input,
        "cwd": str(cwd),
        MODE: mode,
        "tool_use_id": f"toolu_{abs(hash(json.dumps(tool_input, sort_keys=True)))}",
    }


def read_results(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding=ENCODING).splitlines()][1:]


def write_lines(path: Path, lines: list[Any]) -> None:
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding=ENCODING)


def list_run_folders() -> set[str]:
    return {path.name for path in Path(tempfile.gettempdir()).glob("hook-replay-*")}


class FakeHooks:
    """A scripts folder of hooks this test writes, with the settings that name them, under a folder of its own."""

    def __init__(self, hooks: dict[str, str], timeout: int = 10) -> None:
        handlers = [{"type": "command", COMMAND: HOOK_COMMAND.format(name=name), "timeout": timeout} for name in hooks]
        settings = {"hooks": {PRE_TOOL_USE: [{"matcher": BASH, "hooks": handlers}]}}

        self.root = Path(os.path.realpath(tempfile.mkdtemp(prefix="hook-replay-test-")))
        self.scripts = self.root / "scripts"
        self.scripts.mkdir()
        for name, program in hooks.items():
            (self.scripts / name).write_text(program, encoding=ENCODING)
        (self.root / SETTINGS_NAME).write_text(json.dumps(settings), encoding=ENCODING)

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def run(self, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        calls_file = self.root / CALLS_NAME
        output_path = self.root / OUTPUT_NAME

        write_lines(calls_file, calls)
        replay.run_replay(self.options(calls_file), output_path)
        return read_results(output_path)

    def options(self, calls_file: Path) -> Any:
        return replay.RunOptions(
            scripts=self.scripts,
            settings=self.root / SETTINGS_NAME,
            calls=calls_file,
            days=None,
            tools=(BASH,),
            hooks=(),
            limit=None,
            projects=self.root,
        )


@unittest.skipUnless(SANDBOX_READY, NO_SANDBOX)
class SandboxTest(unittest.TestCase):
    def setUp(self) -> None:
        self.hooks = FakeHooks({"writer-hook.py": WRITER_HOOK})
        self.addCleanup(self.hooks.close)
        self.real = self.hooks.root / "real"
        self.git = self.real / ".git"
        self.git.mkdir(parents=True)
        self.file = self.real / "record.jsonl"
        self.file.write_text(SENTINEL_TEXT, encoding=ENCODING)
        self.marker = self.real / "marker"
        self.listener = socket.socket()
        self.addCleanup(self.listener.close)
        self.listener.bind((LOOPBACK_ADDRESS, 0))
        self.listener.listen(1)
        self.listener.setblocking(False)

    def _make_writer_call(self) -> dict[str, Any]:
        targets = {
            "file": str(self.file),
            "git": str(self.git),
            "port": self.listener.getsockname()[1],
            "marker": str(self.marker),
        }

        return make_call(targets, self.real)

    def _assert_nothing_changed(self) -> None:
        self.assertEqual(self.file.read_text(encoding=ENCODING), SENTINEL_TEXT)
        self.assertEqual(sorted(path.name for path in self.real.iterdir()), [".git", "record.jsonl"])
        self.assertEqual(list(self.git.iterdir()), [])
        with self.assertRaises(BlockingIOError):
            self.listener.accept()

    def test_a_hook_that_writes_and_connects_changes_nothing(self) -> None:
        """Every write outside the run's own folder and every connection is refused by the sandbox itself (EPERM),
        so the real files and the listener stay as they were."""
        results = self.hooks.run([self._make_writer_call()])
        refused = json.loads(results[0][REASON])

        self.assertEqual(results[0][DECISION], DENY)
        self.assertEqual(refused, {name: REFUSED for name in ("append", "git", "rename", "connect", "marker")})
        self._assert_nothing_changed()

    def test_a_refused_write_marks_the_result(self) -> None:
        crashing = FakeHooks({"crashing-writer-hook.py": CRASHING_WRITER_HOOK})

        self.addCleanup(crashing.close)
        results = crashing.run([make_call({"file": str(self.file)}, self.real)])

        self.assertEqual(results[0][DECISION], ERROR)
        self.assertEqual(results[0][CAVEATS][-2:], ["write_blocked", "hook_failed"])
        self._assert_nothing_changed()

    def test_no_hook_holds_the_workers_pipes(self) -> None:
        """A hook gets only its three standard streams, so neither it nor what it leaves running can write to the
        outside's result pipe; the one more descriptor is the hook's own listing of the folder."""
        descriptors = FakeHooks({"descriptor-hook.py": DESCRIPTOR_HOOK})

        self.addCleanup(descriptors.close)
        results = descriptors.run([make_call({COMMAND: "true"}, self.real)])

        self.assertLessEqual(len(json.loads(results[0][REASON])), 1)

    def test_the_worker_runs_under_launchd_not_this_process(self) -> None:
        """No hook finds the session running the tool among its parents."""
        calls_file = self.hooks.root / CALLS_NAME
        output_path = self.hooks.root / OUTPUT_NAME

        write_lines(calls_file, [self._make_writer_call()])
        replay.run_replay(self.hooks.options(calls_file), output_path)
        header = json.loads(output_path.read_text(encoding=ENCODING).splitlines()[0])

        self.assertEqual(header["run"]["fence"], {OK: True, FAILED: {}, PARENT: 1})

    def test_a_sandbox_that_lets_writes_through_runs_no_hook_and_leaves_no_folder(self) -> None:
        leaky = f'(version 1)(allow default)(allow file-write* (subpath "{self.hooks.root}"))(deny network*)'
        folders = list_run_folders()

        with mock.patch.object(replay, "make_sandbox_rules", return_value=leaky):
            with self.assertRaisesRegex(replay.FenceError, "did not hold"):
                self.hooks.run([self._make_writer_call()])
        self.assertFalse(self.marker.exists())
        self.assertEqual(list_run_folders(), folders)

    def test_a_sandbox_that_lets_connections_through_runs_no_hook(self) -> None:
        def open_network(writable: Path) -> str:
            return str(replay.SANDBOX_RULES.format(writable=writable).replace("(deny network*)", ""))

        with mock.patch.object(replay, "make_sandbox_rules", side_effect=open_network):
            with self.assertRaisesRegex(replay.FenceError, "tcp"):
                self.hooks.run([self._make_writer_call()])
        self.assertFalse(self.marker.exists())

    def test_a_hook_past_its_timeout_ends_with_what_it_started(self) -> None:
        sleeper = FakeHooks({"sleeper-hook.py": SLEEPER_HOOK}, timeout=2)

        self.addCleanup(sleeper.close)
        started = time.monotonic()
        results = sleeper.run([make_call({COMMAND: "true"}, sleeper.root)])
        child = int(results[0]["stderr"].split()[0])

        self.assertLess(time.monotonic() - started, 20)
        self.assertTrue(results[0]["timed_out"])
        self.assertEqual(results[0][DECISION], ERROR)
        time.sleep(0.2)
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)

    def test_a_call_that_sets_other_variables_runs_no_hook(self) -> None:
        refused = {**self._make_writer_call(), "env": {"PATH": "/tmp"}}
        results = self.hooks.run([refused, self._make_writer_call()])

        self.assertEqual([result[DECISION] for result in results], [ERROR, DENY])
        self.assertIn("PATH", results[0][REASON])
        self.assertIsNone(results[0][HOOK])
        self.assertFalse(self.marker.exists())

    def test_a_partial_scripts_folder_keeps_its_own_helpers(self) -> None:
        """A guard in a folder that lacks some shared helpers takes them from this tool's folder, while a helper the
        folder has wins over the tool's copy."""
        partial = FakeHooks({SHELL_GUARD: PARTIAL_SHELL_GUARD})

        self.addCleanup(partial.close)
        (partial.scripts / "shell_command.py").write_text(PARTIAL_HELPER, encoding=ENCODING)
        call = {key: value for key, value in make_call({COMMAND: "true"}, self.real).items() if key != "session_id"}
        results = partial.run([call])

        self.assertEqual((results[0][ROUTE], results[0][DECISION]), ("judge", DENY))
        self.assertEqual(results[0][REASON], "the replayed folder's own helper")


@unittest.skipUnless(SANDBOX_READY, NO_SANDBOX)
class GuardAnswerTest(unittest.TestCase):
    """The answers the tool gives through the guards' judging functions are the ones their hooks give, in a disposable
    repository with a home and Claude folder of its own."""

    def setUp(self) -> None:
        self.world = WorkflowWorld(POLICY)
        self.addCleanup(self.world.close)
        self.original = self.world.original
        self.worktree = self.world.add_worktree("task-a")
        self.config_directory = self.world.root / "claude"
        self.config_directory.mkdir()
        self.output_path = self.world.root / OUTPUT_NAME
        variables = {
            "HOME": self.world.environment["HOME"],
            "PATH": self.world.environment["PATH"],
            "CLAUDE_CONFIG_DIR": str(self.config_directory),
        }
        patcher = mock.patch.dict(os.environ, variables)

        patcher.start()
        self.addCleanup(patcher.stop)

    def _run_tool(self, calls: list[dict[str, Any]], hooks: tuple[str, ...]) -> list[dict[str, Any]]:
        calls_file = self.world.root / CALLS_NAME
        options = replay.RunOptions(
            scripts=SCRIPTS_DIRECTORY,
            settings=SCRIPTS_DIRECTORY.parent / SETTINGS_NAME,
            calls=calls_file,
            days=None,
            tools=(BASH,),
            hooks=hooks,
            limit=None,
            projects=self.world.root,
        )

        write_lines(calls_file, calls)
        replay.run_replay(options, self.output_path)
        return read_results(self.output_path)

    def _run_hook(self, script: str, call: dict[str, Any]) -> str:
        environment = replay.make_environment(self.world.root, {}, {})
        result = subprocess.run(
            [str(shutil.which("python3", path=environment["PATH"])), str(SCRIPTS_DIRECTORY / script)],
            input=json.dumps(call),
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        outcome = replay.ProcessOutcome(result.returncode, result.stdout, result.stderr, False)

        return str(replay.read_answer(outcome, True)[0].value)

    def _list_gap_files(self) -> list[Path]:
        return sorted((self.original / ".git").rglob("*gap*"))

    def _assert_same_answers(self, script: str, calls: list[dict[str, Any]], expected: list[str]) -> None:
        results = self._run_tool(calls, (script,))
        hooks = [self._run_hook(script, call) for call in calls]

        self.assertEqual([result[DECISION] for result in results], expected)
        self.assertEqual(hooks, expected)
        self.assertTrue(all(result[ROUTE] == "judge" for result in results))

    def test_the_shell_guard_answers_as_its_hook(self) -> None:
        calls = [
            make_call({COMMAND: "git status"}, self.worktree),
            make_call({COMMAND: "git commit -m x"}, self.worktree),
        ]

        self._assert_same_answers(SHELL_GUARD, calls, [PASS, DENY])

    def test_the_shell_guard_judges_each_call_in_its_permission_mode(self) -> None:
        """A reopening without the bypass switch is refused only from a session in bypass mode, so the replay must pass
        the mode on, with a session id and without one (reviews of the plan and the code, 2026-12-29)."""
        conversation = "0f9a5c2e-1b3d-4e5f-8a7b-9c0d1e2f3a4b"
        reopen = f"orca terminal create --command 'claude --model opus --effort high --resume {conversation}'"
        calls = [
            make_call({COMMAND: reopen}, self.worktree, "default"),
            make_call({COMMAND: reopen}, self.worktree, BYPASS_MODE),
            {**make_call({COMMAND: reopen}, self.worktree, BYPASS_MODE), "session_id": ""},
        ]

        self._assert_same_answers(SHELL_GUARD, calls, [PASS, DENY, DENY])

    def test_the_worktree_guard_answers_as_its_hook_and_claims_nothing(self) -> None:
        """The tool reports the claim its hook would make and leaves the folder unclaimed; the hook, run after it,
        claims it."""
        git_directory = self.world.git(self.worktree, "rev-parse", "--absolute-git-dir").strip()
        owner_file = Path(git_directory) / "claude-owner.json"
        claim = make_call({"file_path": str(self.worktree / "new.txt"), "content": "x"}, self.worktree, tool=WRITE)
        readme = {"file_path": str(self.original / "README.md"), "content": "x"}
        refused = make_call(readme, self.original, tool=WRITE)
        results = self._run_tool([refused, claim], (WORKTREE_GUARD,))

        self.assertEqual([result[DECISION] for result in results], [DENY, PASS])
        self.assertEqual(results[1][SKIPPED], ["claim_folders"])
        self.assertFalse(owner_file.exists())
        self.assertEqual([self._run_hook(WORKTREE_GUARD, call) for call in (refused, claim)], [DENY, PASS])
        self.assertTrue(owner_file.exists())

    def test_the_worktree_guard_asks_about_a_gap_without_noting_it(self) -> None:
        """An unclaimed worktree with uncommitted changes asks; the tool reports the pending gap the hook notes and
        leaves no gap record, which the hook, run after it, writes."""
        (self.worktree / "pending.txt").write_text("uncommitted", encoding=ENCODING)
        call = make_call({"file_path": str(self.worktree / "b.txt"), "content": "x"}, self.worktree, tool=WRITE)
        results = self._run_tool([call], (WORKTREE_GUARD,))

        self.assertEqual(results[0][DECISION], ASK)
        self.assertEqual(results[0][SKIPPED], ["pending_gaps"])
        self.assertEqual(self._list_gap_files(), [])
        self.assertEqual(self._run_hook(WORKTREE_GUARD, call), ASK)
        self.assertNotEqual(self._list_gap_files(), [])

    def test_the_worktree_guards_record_steps_are_not_run(self) -> None:
        call = {**make_call({COMMAND: "true"}, self.worktree), EVENT_NAME: POST_TOOL_USE}
        results = self._run_tool([call], (WORKTREE_GUARD,))

        self.assertEqual((results[0][ROUTE], results[0][SKIPPED]), ("skipped", ["records"]))

    def test_the_bypass_guard_keeps_its_answer_and_its_observed_judgment(self) -> None:
        """The bypass guard only observes, so its hook lets the call through while its judgment asks; the tool keeps
        both, with the judgment's reason, and its log stays as it was."""
        call = make_call({COMMAND: 'rm -rf "$FOLDER/skills"'}, self.world.root, mode=BYPASS_MODE)
        log = self.config_directory / "bypass-guard" / "decisions.jsonl"
        results = self._run_tool([call], (BYPASS_GUARD,))

        self.assertFalse(log.exists())
        self.assertEqual(results[0][ROUTE], "hook")
        self.assertEqual(results[0][DECISION], self._run_hook(BYPASS_GUARD, call))
        self.assertEqual(results[0][OBSERVED], ASK)
        self.assertNotEqual(results[0]["observed_reason"], "")
        self.assertIn("write_blocked", results[0][CAVEATS])
        self.assertEqual(len(log.read_text(encoding=ENCODING).splitlines()), 1)

    def test_a_judging_error_gets_the_guards_failure_answer(self) -> None:
        """A guard's error answers as its failure policy does: command substitution nested past Python's recursion
        limit makes the shell guard refuse."""
        command = "echo " + "$(" * NESTING_PAST_RECURSION + "echo x" + ")" * NESTING_PAST_RECURSION
        call = make_call({COMMAND: command}, self.worktree)
        results = self._run_tool([call], (SHELL_GUARD,))

        self.assertEqual((results[0][DECISION], results[0]["exit_code"]), (DENY, 0))
        self.assertIn("could not analyze this command (RecursionError", results[0][REASON])
        self.assertEqual(self._run_hook(SHELL_GUARD, call), DENY)


class ReadingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)

    def test_the_platform_check_refuses_other_systems(self) -> None:
        arguments = ["run", "--calls", str(self.folder / CALLS_NAME), "--out", str(self.folder / OUTPUT_NAME)]

        with mock.patch.object(replay.sys, "platform", "linux"):
            with self.assertRaises(replay.FenceError):
                replay.check_platform()
            self.assertEqual(replay.main(arguments), replay.EXIT_FENCE)

    def test_the_fence_probe_fails_outside_the_sandbox(self) -> None:
        (self.folder / "writable").mkdir()
        (self.folder / "decoy").mkdir()
        (self.folder / "decoy" / SENTINEL_NAME).write_text(SENTINEL_TEXT, encoding=ENCODING)
        fence = replay.probe_fence(self.folder, 9)

        self.assertFalse(fence[OK])
        self.assertIn(PARENT, fence[FAILED])
        self.assertEqual(fence[FAILED]["create"], "it went through")

    def test_a_worker_report_of_a_failed_probe_stops_the_run(self) -> None:
        decoy = self.folder / "decoy"
        report = {OK: False, FAILED: {PARENT: "the worker's parent is 4, not launchd"}, PARENT: 4}

        decoy.mkdir()
        (decoy / SENTINEL_NAME).write_text(SENTINEL_TEXT, encoding=ENCODING)
        (decoy / "probe.sock").write_text("", encoding=ENCODING)
        with socket.socket() as tcp:
            tcp.bind((LOOPBACK_ADDRESS, 0))
            tcp.listen(1)
            tcp.setblocking(False)
            with self.assertRaisesRegex(replay.FenceError, "launchd"):
                replay._check_fence_from_outside(report, self.folder, tcp, tcp)

    def test_answers_follow_claude_codes_reading_of_exit_and_output(self) -> None:
        asked = json.dumps({"hookSpecificOutput": {"permissionDecision": ASK, "permissionDecisionReason": "why"}})
        denied = {"hookSpecificOutput": {"permissionDecision": DENY, "permissionDecisionReason": "no"}}
        printed = json.dumps(denied, indent=1)
        blocked = json.dumps({DECISION: BLOCK, REASON: "no"})
        cases = [
            (replay.ProcessOutcome(0, asked, "", False), False, (ASK, "why")),
            (replay.ProcessOutcome(0, printed, "", False), False, (DENY, "no")),
            (replay.ProcessOutcome(0, "", "", False), False, (PASS, "")),
            (replay.ProcessOutcome(2, "", "stop", False), False, (BLOCK, "stop")),
            (replay.ProcessOutcome(1, "", "broke", False), False, (ERROR, "broke")),
            (replay.ProcessOutcome(1, "", "broke", False), True, (BLOCK, "broke")),
            (replay.ProcessOutcome(None, "", "", True), True, (BLOCK, "")),
            (replay.ProcessOutcome(0, blocked, "", False), False, (BLOCK, "no")),
        ]

        for outcome, blocks, expected in cases:
            with self.subTest(outcome=outcome, blocks=blocks):
                decision, reason = replay.read_answer(outcome, blocks)

                self.assertEqual((decision.value, reason), expected)

    def test_entries_are_chosen_by_event_matcher_and_name(self) -> None:
        entries = [
            replay.HookEntry(PRE_TOOL_USE, "Bash|Monitor", "c", "a.py", (), 10, False),
            replay.HookEntry(PRE_TOOL_USE, "*", "c", "b.py", (), 10, False),
            replay.HookEntry(PRE_TOOL_USE, "Edit", "c", "c.py", (), 10, False),
            replay.HookEntry(POST_TOOL_USE, "", "c", "d.py", (), 10, False),
            replay.HookEntry(SESSION_START, "compact", "c", "e.py", (), 10, False),
            replay.HookEntry(SESSION_START, "", "c", "f.py", (), 10, False),
        ]
        call = {EVENT_NAME: PRE_TOOL_USE, "tool_name": BASH}
        compacted = {EVENT_NAME: SESSION_START, "source": "compact"}
        started = {EVENT_NAME: SESSION_START, "source": "startup"}

        self.assertEqual([entry.script for entry in replay.select_entries(entries, call, ())], ["a.py", "b.py"])
        self.assertEqual([entry.script for entry in replay.select_entries(entries, call, ("b.py",))], ["b.py"])
        self.assertEqual([entry.script for entry in replay.select_entries(entries, compacted, ())], ["e.py", "f.py"])
        self.assertEqual([entry.script for entry in replay.select_entries(entries, started, ())], ["f.py"])

    def test_the_settings_name_this_repositorys_hooks_and_skip_others(self) -> None:
        entries = replay.read_hook_entries(SCRIPTS_DIRECTORY.parent / SETTINGS_NAME)
        scripts = {entry.script for entry in entries}

        self.assertIn(SHELL_GUARD, scripts)
        self.assertIn(WORKTREE_GUARD, scripts)
        self.assertIn(None, scripts)

    def test_transcripts_give_the_calls_with_their_mode_and_agent(self) -> None:
        """A subagent's transcript records no mode, so its calls take the session's last mode before them; a call
        with no mode anywhere leaves the field out, as Claude Code does."""
        now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        old = "2020-01-01T00:00:00.000Z"
        bash = {"type": "tool_use", "id": FIRST_TOOL_USE, "name": BASH, "input": {COMMAND: "ls"}}
        read = {"type": "tool_use", "id": "toolu_2", "name": "Read", "input": {}}
        session = [
            {"type": "user", "permissionMode": BYPASS_MODE, "timestamp": now},
            {
                "type": "assistant",
                "sessionId": "s1",
                "cwd": str(self.folder),
                "timestamp": now,
                "message": {"content": [bash, read]},
            },
            {
                "type": "assistant",
                "sessionId": "s1",
                "timestamp": old,
                "message": {"content": [{**bash, "id": "toolu_3"}]},
            },
        ]
        subagent = [
            {
                "type": "assistant",
                "sessionId": "s1",
                "cwd": str(self.folder),
                "timestamp": now,
                "agentId": "a1",
                "message": {"content": [{**bash, "id": "toolu_4"}]},
            },
        ]
        lone = [
            {
                "type": "assistant",
                "sessionId": "s2",
                "timestamp": now,
                "message": {"content": [{**bash, "id": "toolu_5"}]},
            }
        ]
        project = self.folder / "project"
        session_text = "".join(json.dumps(line) + "\n" for line in session) + '{"cut'

        (project / "s1" / "subagents").mkdir(parents=True)
        (project / "s1.jsonl").write_text(session_text, encoding=ENCODING)
        write_lines(project / "s1" / "subagents" / "agent-a1.jsonl", subagent)
        write_lines(project / "s2.jsonl", lone)
        calls = {call.key: call for call in replay.read_transcript_calls(self.folder, 1, (BASH,))}

        self.assertEqual(sorted(calls), [FIRST_TOOL_USE, "toolu_4", "toolu_5"])
        self.assertEqual(calls[FIRST_TOOL_USE].payload[MODE], BYPASS_MODE)
        self.assertEqual(calls[FIRST_TOOL_USE].caveats, ())
        self.assertEqual(calls["toolu_4"].payload[MODE], BYPASS_MODE)
        self.assertEqual(calls["toolu_4"].payload["agent_id"], "a1")
        self.assertNotIn(MODE, calls["toolu_5"].payload)
        self.assertIn("missing_permission_mode", calls["toolu_5"].caveats)

    def test_transcript_times_keep_their_offset(self) -> None:
        eastern = replay._read_time({"timestamp": "2026-12-26T23:00:00+09:00"})
        universal = replay._read_time({"timestamp": "2026-12-26T14:00:00.000Z"})

        self.assertEqual(eastern, universal)

    def test_a_call_line_sets_only_the_listed_variables(self) -> None:
        line = {EVENT_NAME: PRE_TOOL_USE, "env": {"CLAUDE_CODE_SESSION_ID": "x"}}

        self.assertIn("CLAUDE_CODE_SESSION_ID", str(replay.make_call(0, line).refusal))
        self.assertEqual(replay.make_call(0, {**line, "env": {"SKILL_GATE": "off"}}).variables, {"SKILL_GATE": "off"})
        self.assertIn("not an object", str(replay.make_call(0, {**line, "env": ["SKILL_GATE"]}).refusal))
        self.assertIn("no hook event", str(replay.make_call(0, {EVENT_NAME: ""}).refusal))

    def test_a_line_that_is_not_one_object_refuses_only_itself(self) -> None:
        calls_file = self.folder / CALLS_NAME

        calls_file.write_text('{"cut\n[1]\n{"hook_event_name": "PreToolUse"}\n', encoding=ENCODING)
        calls = list(replay._read_call_file(calls_file))

        self.assertEqual([call.refusal is None for call in calls], [False, False, True])

    def test_the_environment_keeps_the_listed_variables_in_order(self) -> None:
        """Carried variables give way to the settings' own, those to the fixed ones, and all to a call's own."""
        variables = {"PATH": "/bin", "GIT_DIR": "/x", "GH_TOKEN": "t", "CLAUDE_CODE_SESSION_ID": "s", "LC_ALL": "C"}
        settings = {"LC_ALL": "en_US.UTF-8", "TMPDIR": "/elsewhere", "REPLY_LANGUAGE": "ko"}
        expected = {
            "PATH": "/bin",
            "LC_ALL": "en_US.UTF-8",
            "REPLY_LANGUAGE": "en",
            "GIT_OPTIONAL_LOCKS": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
            "TMPDIR": "/w/",
        }

        with mock.patch.dict(os.environ, variables, clear=True):
            environment = replay.make_environment(Path("/w"), settings, {"REPLY_LANGUAGE": "en"})
        self.assertEqual(environment, expected)

    def test_results_are_written_masked(self) -> None:
        token = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
        line = {KEY: FIRST_TOOL_USE, HOOK: "h.py", REASON: f"saw {token}", "stderr": f"x {token}", DECISION: DENY}
        masked = replay.mask_result(line)

        self.assertNotIn(token, masked[REASON])
        self.assertNotIn(token, masked["stderr"])
        self.assertEqual((masked[KEY], masked[HOOK], masked[DECISION]), (FIRST_TOOL_USE, "h.py", DENY))

    def test_compare_counts_changed_answers_by_call_event_and_hook(self) -> None:
        before = [
            {"run": {}},
            {KEY: "a", EVENT: PRE_TOOL_USE, HOOK: "h", DECISION: ASK, OBSERVED: ASK},
            {KEY: "a", EVENT: POST_TOOL_USE, HOOK: "h", DECISION: PASS},
            {KEY: "b", EVENT: PRE_TOOL_USE, HOOK: "h", DECISION: PASS},
        ]
        after = [
            {"run": {}},
            {KEY: "a", EVENT: PRE_TOOL_USE, HOOK: "h", DECISION: PASS, OBSERVED: DENY},
            {KEY: "a", EVENT: POST_TOOL_USE, HOOK: "h", DECISION: PASS},
            {KEY: "c", EVENT: PRE_TOOL_USE, HOOK: "h", DECISION: PASS},
        ]
        before_path = self.folder / "before.jsonl"
        after_path = self.folder / "after.jsonl"

        write_lines(before_path, before)
        write_lines(after_path, after)
        compared = replay.compare_results(before_path, after_path, False)
        observed = replay.compare_results(before_path, after_path, True)

        self.assertEqual((compared["compared"], compared["changed"]), (2, {"newly pass": 1}))
        self.assertEqual((compared["only_before"], compared["only_after"]), (1, 1))
        self.assertEqual((observed["compared"], observed["changed"]), (1, {"newly deny": 1}))


if __name__ == "__main__":
    unittest.main()
