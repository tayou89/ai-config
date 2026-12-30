#!/usr/bin/env python3
"""Tests for the folder-owner part of scripts/worktree-guard-hook.py.

Only a task worktree's owner session writes there; other sessions may read.
Owners are recorded when the worktree is made, and an unowned or abandoned
worktree is taken by the next session that writes there, asking first when
it holds uncommitted changes.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
import unittest
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from owner_world import (
    ASK,
    BACKGROUND_PROGRAM,
    COMMIT_MESSAGE,
    DENY,
    FOLDER_OWNER_COMMAND,
    FOURTH,
    GAPS_EXIT,
    GAPS_FILE_NAME,
    IDLE_SHELL,
    ORCA_HANDLE_VARIABLE,
    OTHER,
    OWNER,
    PASS,
    POST_TOOL_USE,
    RECORDS_PATH,
    SESSION_START,
    SESSION_WRITES_COMMAND,
    STARTER_LINE,
    TERMINAL,
    THIRD,
    TRANSCRIPT_FOLDER,
    WHOLE_ID_SESSION,
    WORKING_PROGRAM,
    OwnerWorld,
    Session,
    agent_row,
    brief_entry,
    ended_process_start,
    make_twin_session_id,
    shows_shell_handles,
    started_working_process,
    terminal_row,
    working_process,
    write_result_line,
    write_transcript,
)
from program_inputs import make_queued_entry, make_teammate_entry, make_typed_entry
from ssh_fakes import OTHER_ALIAS, write_fake_ssh
from workflow_world import BASE, ENCODING, SCRIPTS_DIRECTORY, load_script

NESTED_SHELLS = 14
# A terminal whose only process is an idle shell is seen and closed without a question where the shell's environment
# shows its handle; macOS 27 hides it, so there the terminal cannot be seen and is asked about (Mac probe, 2026-12-11).
IDLE_SHELL_DECISION = PASS if shows_shell_handles() else ASK
PENDING_TAKE_NOTE = "was asked to take the folder"
PENDING_GUESSED_NOTE = "was asked to run where it may write in this folder"
GUESSED_WRITE_NOTE = "named this folder and may have written in it"
LEFT_FILE = "left.txt"
IDLE_STATE = "idle"
# Conversations this process names on its own, since a program started to resume one shares the process table with
# every test process here, as the sessions in owner_world are named.
RESUMED_SESSION = str(uuid.uuid4())
# A desktop-app session whose conversation id has Claude Code's shape, as the tab reopening tool takes it.
REOPENED = Session("local_reopen0006", str(uuid.uuid4()), "다시 여는 세션")
OTHER_CALL = "call-other"
SETTLED_GAPS_FILE_NAME = "claude-owner-gaps-settled.jsonl"
POST_TOOL_USE_FAILURE = "PostToolUseFailure"
REJECT = {"decision": "reject", "source": "user_abort", "reasonCode": "unknown"}
ACCEPT = {"decision": "accept", "source": "user_temporary", "grantScope": "once"}
ACCEPT_GAPS_COMMAND = f"python3 ~/.claude/scripts/claude-commit.py --accept-gaps 'Fix: x' {LEFT_FILE}"
LONG_NAME_PROGRAM = "import json\nprint(" + "1" * 300 + " / 60)\n"
LONG_PATH_PROGRAM = "".join(f"print({'2' * 150} / 3)\n" for _ in range(8))
# A program that says it runs, then works, for a shell that starts it as its child.
ANNOUNCING_PROGRAM = [sys.executable, "-c", "import time; print('started', flush=True); time.sleep(60)"]
# A resident helper as macOS shows it while hiding the shell: a copy of a program under the helper's name.
HELPER_PROGRAM_NAME = "gitstatusd"
SLEEP_PROGRAM = Path("/bin/sleep")
MACOS_PLATFORM = "darwin"
# A helper built from source, since a re-signed copy of an Apple program runs only where macOS takes ad-hoc arm64e
# programs: this Mac's macOS 27 ran it, while GitHub's macOS 15 runner never showed it (2026-12-29).
HELPER_SOURCE = (
    "#include <stdlib.h>\n#include <unistd.h>\nint main(int count, char **words) { sleep(atoi(words[1])); }\n"
)
HELPER_BUILD_COMMAND = ["cc", "-x", "c", "-", "-o"]
# A stand-in for a Claude Code process between turns, with the helpers Claude Code 2.1.351 starts as its own children
# (Mac, 2026-12-17): its sleep guard, a plugin's connection server as `npx` shows it, and a plugin's language server.
# Each helper is `sleep` under the name it shows; the stand-in is not Apple-signed, so macOS shows its terminal handle.
CLAUDE_STAND_IN = (
    "import json, subprocess, sys, time\n"
    "for argv, program in json.loads(sys.argv[1]):\n"
    "    subprocess.Popen(argv, executable=program)\n"
    "print('started', flush=True)\n"
    "time.sleep(300)\n"
)
SLEEP_GUARD_HELPER = (["caffeinate -i -t", "300"], "/bin/sleep")
CONNECTION_SERVER_HELPER = (["npm exec @example/fake-mcp", "300"], "/bin/sleep")
LANGUAGE_SERVER_HELPER = (["/opt/fake/bin/fake-langserver", "300"], "/bin/sleep")
UNREGISTERED_SERVER_HELPER = (["npm exec @example/other-mcp", "300"], "/bin/sleep")
SHELL_TOOL_SERVER = (["bash", "-c", "sleep 300; npm exec @example/fake-mcp"], "/bin/bash")
CLAUDE_HELPERS = [SLEEP_GUARD_HELPER, CONNECTION_SERVER_HELPER, LANGUAGE_SERVER_HELPER]
TOP_LEVEL_LINE = "[STARTED AS TOP-LEVEL BY SESSION {session}]"
RUNNER_STAND_IN = "import json, subprocess, sys\nsubprocess.run(json.loads(sys.argv[1]))\n"
ROLE_TITLE = "Test role"
ROLE_RULES = f"# Rules\n\n## Role sessions\n\n- `{ROLE_TITLE}`: a role the user works with.\n"
ORCA_NOTICE = "You have 1 orchestration message. Run `orca orchestration check --terminal {handle}`."
GRANDCHILD_WAIT_SECONDS = 10
GRANDCHILD_POLL_SECONDS = 0.05
# Longer than the 256 KiB session_lineage reads of a transcript's head, so the first prompt cannot be read.
PAST_HEAD_READ_LENGTH = 300_000
# The line Claude Code writes when a turn ends, with the background agents it leaves running counted only when there
# are some, Claude's answer before it, and a summary written after compacting (2.1.350 transcripts, read 2026-12-29).
TURN_END_ENTRY = {"type": "system", "subtype": "turn_duration", "durationMs": 1000, "version": "2.1.350"}
AGENT_LEFT_ENTRY = {**TURN_END_ENTRY, "pendingBackgroundAgentCount": 1}
OLD_TURN_END_ENTRY = {**TURN_END_ENTRY, "version": "2.1.340"}
FINISHED_ANSWER_ENTRY = {"type": "assistant", "message": {"role": "assistant", "stop_reason": "end_turn"}}
COMPACT_SUMMARY_ENTRY = {"type": "user", "isCompactSummary": True, "message": {"role": "user", "content": "summary"}}
PROMPT_ENTRY = {"type": "user", "message": {"role": "user", "content": "next"}}
DONE_STATE = "done"
WORKING_STATE = "working"
# Starts the script in a session of its own whose controlling terminal is the pseudo-terminal on standard input, under
# no process on a terminal, as a terminal host does, and returns at once.
TERMINAL_TAKER = (
    "import fcntl, os, sys, termios\n"
    "if os.fork() == 0:\n"
    "    os.setsid()\n"
    "    fcntl.ioctl(0, termios.TIOCSCTTY, 0)\n"
    "    os.execvp('sh', ['sh', '-c', sys.argv[1]])\n"
)
TERMINAL_STARTED_MARK = b"started"
TERMINAL_READ_BYTES = 1024
HELPER_START_SECONDS = 10
HELPER_POLL_SECONDS = 0.05
LIST_COMMANDS = ["ps", "-axo", "args="]


def write_call_line(transcript: Path, call_id: str, command: str, cwd: Path) -> None:
    """The line Claude Code writes for a shell call the session made, with the folder it worked in."""
    part = {"type": "tool_use", "id": call_id, "name": "Bash", "input": {"command": command}}
    entry = {"type": "assistant", "cwd": str(cwd), "message": {"role": "assistant", "content": [part]}}

    with transcript.open("a", encoding=ENCODING) as stream:
        stream.write(json.dumps(entry) + "\n")


def nest(command: str) -> str:
    """A command inside more shells than the guard follows, so it cannot be read."""
    for _ in range(NESTED_SHELLS):
        command = f"sh -c {shlex.quote(command)}"
    return command


def claude_with(helpers: list[tuple[list[str], str]]) -> list[str]:
    """A process that starts the helpers as its own children, says so once each runs, and waits, as Claude Code does
    between turns."""
    return [sys.executable, "-c", CLAUDE_STAND_IN, json.dumps(helpers)]


def wait_for_grandchild(pid: int) -> int:
    """Wait until a child of the process has a child of its own, as a shell does once its program starts, and give
    that child's id; a test that never sees one fails rather than reading the terminal too early (review,
    2026-12-21)."""
    deadline = time.monotonic() + GRANDCHILD_WAIT_SECONDS

    while time.monotonic() < deadline:
        parents = _read_parents()
        found = [child for child, parent in parents.items() if parent == pid and child in parents.values()]

        if found:
            return found[0]
        time.sleep(GRANDCHILD_POLL_SECONDS)
    raise AssertionError(f"process {pid} started no grandchild within {GRANDCHILD_WAIT_SECONDS} seconds")


def _read_parents() -> dict[int, int]:
    rows = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, check=True).stdout

    return {int(child): int(parent) for child, parent in (row.split() for row in rows.splitlines())}


def append_entry(config_directory: Path, session_id: str, entry: dict[str, Any]) -> None:
    path = config_directory / TRANSCRIPT_FOLDER / f"{session_id}.jsonl"

    with path.open("a", encoding=ENCODING) as stream:
        stream.write(json.dumps(entry) + "\n")


def register_plugin_servers(config_directory: Path, plugin: Path) -> None:
    """An installed plugin with a connection server in its `.mcp.json` and a language server in its manifest, as the
    Svelte and Pyright plugins register theirs."""
    servers = {"mcpServers": {"fake": {"type": "stdio", "command": "npx", "args": ["-y", "@example/fake-mcp"]}}}
    manifest = {"name": "fake", "lspServers": {"fake": {"command": "fake-langserver", "args": ["--stdio"]}}}
    installed = {"version": 2, "plugins": {"fake@local": [{"scope": "user", "installPath": str(plugin)}]}}
    records = config_directory / "plugins"

    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".mcp.json").write_text(json.dumps(servers), encoding=ENCODING)
    (plugin / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest), encoding=ENCODING)
    records.mkdir(exist_ok=True)
    (records / "installed_plugins.json").write_text(json.dumps(installed), encoding=ENCODING)


def copy_helper_program(target: Path) -> None:
    """Make a program that sleeps under a helper's name. A helper such as gitstatusd is not Apple-signed, and macOS
    ends a plain copy of an Apple-signed program as it starts (Mac run, 2026-12-14), so on macOS the helper is built
    from source, which the compiler signs for this computer alone; elsewhere `sleep` is copied."""
    if sys.platform == MACOS_PLATFORM:
        subprocess.run(
            [*HELPER_BUILD_COMMAND, str(target)], input=HELPER_SOURCE, text=True, check=True, capture_output=True
        )
    else:
        shutil.copy(SLEEP_PROGRAM, target)


def write_entries(path: Path, entries: list[dict[str, Any]]) -> None:
    """Append the transcript lines, making its folder as Claude Code does."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding=ENCODING) as stream:
        stream.writelines(json.dumps(entry) + "\n" for entry in entries)


@contextlib.contextmanager
def terminal_session(script: str, folder: Path) -> Iterator[None]:
    """A shell script in a pseudo-terminal of its own, without any Orca handle, as macOS shows a terminal's shell while
    hiding its handle (Mac, 2026-12-29: login, then zsh, on one terminal device); the block begins once the script
    writes "started" and its process id. Ending the session's group ends what the script started. A shell reading
    commands from the terminal stays out of interactive mode, since macOS holds a killed interactive shell until its
    prompt is read (probe, 2026-12-29)."""
    environment = {name: value for name, value in os.environ.items() if name != ORCA_HANDLE_VARIABLE}
    controller, device = os.openpty()
    written = b""

    try:
        subprocess.run(
            [sys.executable, "-c", TERMINAL_TAKER, f"echo {TERMINAL_STARTED_MARK.decode()} $$; {script}"],
            cwd=folder,
            env=environment,
            stdin=device,
            stdout=device,
            stderr=device,
            check=True,
        )
        os.close(device)
        written = read_started_line(controller)
        yield
    finally:
        with contextlib.suppress(OSError):
            os.close(device)
        if written:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(int(written.split()[1]), signal.SIGKILL)
        os.close(controller)


def read_started_line(controller: int) -> bytes:
    """The script's first line; a closed terminal reads empty on macOS and raises OSError on Linux."""
    written = b""

    while not written.endswith(b"\n"):
        read = os.read(controller, TERMINAL_READ_BYTES)

        if read:
            written += read
        else:
            raise AssertionError(f"the terminal's script ended before it started: {written!r}")
    return written


def list_running_commands() -> set[str]:
    listing = subprocess.run(LIST_COMMANDS, capture_output=True, text=True, check=True)

    return {line.strip() for line in listing.stdout.splitlines()}


def wait_for_program(command: list[str]) -> None:
    """Wait until a process runs the command itself, not a shell whose script names it (review of the code, 2026-12-29),
    failing a test that never sees it rather than reading too early."""
    deadline = time.monotonic() + HELPER_START_SECONDS
    line = " ".join(command)

    while line not in list_running_commands():
        if time.monotonic() > deadline:
            raise AssertionError(f"{line} did not start")
        else:
            time.sleep(HELPER_POLL_SECONDS)


class OwnerGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = OwnerWorld()
        self.addCleanup(self.world.close)
        self.world.write(self.world.original, ".gitignore", ".claude/worktrees/\nbuild/\n")
        self.world.git(self.world.original, "commit", "-q", "-am", "Chore: ignore build output")
        self.world.git(self.world.original, "push", "-q", "origin", BASE)
        self.worktree = self.world.add_worktree_as(OWNER, "task-a")

    def test_worktree_add_records_its_owner(self) -> None:
        owner = self.world.read_owner(self.worktree)

        self.assertEqual(owner["owner"]["appSession"], OWNER.app)
        self.assertEqual(owner["method"], "created")
        self.assertEqual(owner["title"], OWNER.title)

    def test_file_tools_write_only_for_the_owner(self) -> None:
        cases = [
            ("Edit", {"file_path": str(self.worktree / "README.md")}),
            ("Write", {"file_path": str(self.worktree / "new" / "file.txt")}),
            ("NotebookEdit", {"notebook_path": str(self.worktree / "book.ipynb")}),
            ("Write", {"file_path": str(self.worktree / "build" / "ignored.txt")}),
        ]

        for tool, tool_input in cases:
            with self.subTest(tool=tool, path=next(iter(tool_input.values()))):
                self.assertEqual(self.world.decide(OWNER, tool, tool_input, self.world.root), PASS)
                self.assertEqual(self.world.decide(OTHER, tool, tool_input, self.world.root), DENY)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)

    def test_other_sessions_shell_writes_are_refused(self) -> None:
        commands = [
            "echo x > README.md",
            "sed -i '' s/seed/x/ README.md",
            "touch notes.txt",
            "rm README.md",
            "git add README.md",
            "git commit -m x",
            "git restore README.md",
            "git stash",
            "npm test",
            "make",
            "uv run pytest",
            "python3 tools/format.py",
            "./run.sh",
            "codex exec --full-auto 'fix the tests'",
            "codex exec 'fix the tests'",
            "python3 ~/.claude/scripts/claude-commit.py 'Fix: x' README.md",
            "[[ -n x ]]>README.md",
            "[[ -n a # '\n]]\ntouch notes.txt\n# ' ]]",
            "set -x; true",
            "set -A 'a[$(touch notes.txt)]' x",
            'a=cat; set -A a touch; "$a" notes.txt',
            ": $(( $(touch notes.txt) ))",
            '(( "(" )); touch notes.txt',
            '(( ${y:-"{"} )); touch notes.txt; # }',
            ": $(( '))$(touch notes.txt)' ))",
            ": $[ '$(touch notes.txt)' ]",
            "x='a[$(touch notes.txt)]'; : $((x))",
            "x='a[$(touch notes.txt)]'; [[ $x -eq 0 ]]",
            "read 'a[$(touch notes.txt)]' <<< 1",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.worktree), DENY)
                self.assertEqual(self.world.bash(OWNER, command, self.worktree), PASS)

    def test_commands_from_elsewhere_that_touch_the_folder_are_refused(self) -> None:
        folder = shlex.quote(str(self.worktree))
        commands = [
            f"echo x > {folder}/README.md",
            f"cp /etc/hosts {folder}/hosts",
            f"git -C {folder} add README.md",
            f"codex exec -C {folder} --full-auto 'fix it'",
            f"python3 -c \"open('{self.worktree}/x.txt', 'w').write('x')\"",
            f"cd {folder} && npm run build",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), DENY)

    def test_other_sessions_may_read_the_folder(self) -> None:
        folder = shlex.quote(str(self.worktree))
        commands = [
            (f"cat {folder}/README.md", self.world.root),
            (f"git -C {folder} status", self.world.root),
            (f"git -C {folder} diff --stat", self.world.root),
            (f"git -C {folder} log --oneline -3", self.world.root),
            (f"grep -rn seed {folder}", self.world.root),
            (f"sed -n 1,5p {folder}/README.md", self.world.root),
            (f"head -3 {folder}/README.md | wc -l", self.world.root),
            (f"cp {folder}/README.md {self.world.root}/copy.txt", self.world.root),
            (f"codex exec -s read-only -C {folder} 'review the diff'", self.world.root),
            ("ls && git status && git log -1", self.worktree),
            ("gh pr view 3", self.worktree),
            ("git worktree list", self.worktree),
            ("set -e; cat README.md", self.worktree),
            ("set -euo pipefail; [[ -n x && ( . -ef / ) ]] && git status", self.worktree),
        ]

        for command, cwd in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, cwd), PASS)

    def test_terminal_tab_commands_are_judged_by_their_paths(self) -> None:
        tool_input = {"command": f"echo x > {self.worktree}/notes.txt", "tab_id": "2"}
        reading = {"command": f"cat {self.worktree}/README.md", "tab_id": "2"}

        self.assertEqual(self.world.decide(OTHER, "mcp__terminal__run_in_terminal", tool_input, self.world.root), DENY)
        self.assertEqual(self.world.decide(OTHER, "mcp__terminal__run_in_terminal", reading, self.world.root), PASS)
        self.assertEqual(self.world.decide(OWNER, "mcp__terminal__run_in_terminal", tool_input, self.world.root), PASS)

    def test_orca_calls_that_write_no_folder_pass_a_folder_another_session_owns(self) -> None:
        """Orca's message, terminal, and folder listing calls write no file in the folder they name, a message whose
        text names a folder with uncommitted changes included (2026-12-06 22:11), and a terminal that only reopens a
        conversation leaves its writes to that session's own guard (decision 2026-12-06)."""
        folder = f"path:{self.worktree}"
        commands = [
            f"orca terminal create --worktree '{folder}' --command \"claude --resume {RESUMED_SESSION} 'go on'\" --json",
            f"orca orchestration send --to term_x --subject s --body 'see {self.worktree}/a.md'",
            f"orca orchestration send --to term_x --subject s --body '{self.worktree} 폴더에 바뀐 파일이 있습니다'",
            f"orca worktree show --worktree '{folder}' --json",
        ]

        self.world.write(self.worktree, LEFT_FILE, "left behind\n")

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), PASS)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)

    def test_a_brief_naming_another_sessions_folder_is_not_a_use_of_it(self) -> None:
        """A new agent's prompt and a worktree's comment are text Orca passes on, and a launch given --worktree starts
        its agent only there, so a brief naming a folder another session owns passes, while starting an agent in that
        folder, by --worktree or from inside it, stays refused (2026-12-11, cases from two project masters; a body
        quoting a review command stalled two sends for two hours the same day)."""
        elsewhere = f"path:{self.world.root}"
        brief = f"read {self.worktree}/a.md"
        review = (
            f"python3 ~/.claude/skills/outside-review/run-review.py --brief {self.worktree}/b.md --root {self.worktree}"
        )
        passing = [
            f"orca agent launch --agent claude --worktree '{elsewhere}' --surface terminal --prompt '{brief}'",
            f"orca worktree create --name n --agent claude --surface terminal --prompt '{brief}' --comment '{brief}'",
            f"orca orchestration send --to term_x --subject '{brief}' --body \"$(cat notes.md)\"",
            f"orca orchestration send --to term_x --subject s --body 'run {review} then reply'",
        ]
        relative = os.path.relpath(self.worktree, self.world.root)
        refused = [
            (f"orca agent launch --agent claude --worktree 'path:{self.worktree}' --prompt p", self.world.root),
            (f"orca agent launch --agent claude --worktree 'id:repo::{self.worktree}' --prompt p", self.world.root),
            (f"orca agent launch --agent claude --worktree 'path:{relative}' --prompt p", self.world.root),
            ("orca agent launch --agent claude --worktree name:task-a --prompt p", self.world.root),
            ("orca agent launch --agent claude --prompt p", self.worktree),
            ("orca agent launch --agent claude --worktree current --prompt p", self.worktree),
            ("orca agent launch --agent claude --worktree active --prompt p", self.worktree),
            (f"orca agent launch --agent claude --worktree '{elsewhere}' --worktree current --prompt p", self.worktree),
        ]

        self.world.show_workspace_folder("name:task-a", self.worktree)
        self.world.write(self.worktree, LEFT_FILE, "left behind\n")

        for command in passing:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), PASS)
        for command, cwd in refused:
            with self.subTest(command=command, cwd=cwd):
                self.assertEqual(self.world.bash(OTHER, command, cwd), DENY)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)

    def test_a_launch_whose_folder_cannot_be_read_is_asked(self) -> None:
        """A workspace named by a word known only when the line runs, a selector Orca cannot place, or a launch that
        variables send to another computer or workspace may start the agent in another session's folder, so the user
        is asked (review, 2026-12-11)."""
        commands = [
            'orca agent launch --agent claude --worktree "$W" --prompt p',
            "orca agent launch --agent claude --worktree name:unknown --prompt p",
            "ORCA_ENVIRONMENT=mac orca agent launch --agent claude --prompt p",
            "ORCA_WORKTREE_ID=other orca agent launch --agent claude --worktree current --prompt p",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)

    def terminal(self, name: str) -> str:
        """A terminal handle no other test's world uses, since the guard reads the handles of every process here."""
        return f"term_{name}_{self.world.root.name}"

    def test_closing_terminals_where_a_program_works_asks_others(self) -> None:
        """A terminal in which, or in whose folder, a program is at work, such as a dev server or a session, is asked
        about whether the call names its folder, its handle, or neither, when Orca closes the active pane of the
        workspace it runs in, which may be any of its terminals; the folder's own session closes its terminals as
        before (review, 2026-12-07)."""
        self.world.use_new_processes()
        dev = self.terminal("dev")
        commands = [
            f"orca terminal close --worktree 'path:{self.worktree}' --all",
            f"orca terminal stop --worktree 'path:{self.worktree}'",
            f"orca terminal close --terminal {dev} --tab",
            f"cd {self.worktree} && orca terminal close",
            f"cd {self.worktree} && orca terminal close --worktree current --all",
        ]

        self.world.show_terminals([terminal_row(dev, self.worktree)])
        with working_process(WORKING_PROGRAM, self.worktree, dev):
            for command in commands:
                with self.subTest(command=command):
                    self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)
                    self.assertEqual(self.world.bash(OWNER, command, self.world.root), PASS)

    def test_closing_a_terminal_that_shows_only_an_idle_shell_passes(self) -> None:
        """A tab whose program ended leaves its shell waiting with nothing under it, so closing it stops nothing; on macOS,
        which hides the shell's handle, the tab cannot be seen and is asked about."""
        lost = self.terminal("lost")
        command = f"orca terminal close --worktree 'path:{self.worktree}' --all"

        self.world.show_terminals([terminal_row(lost, self.worktree)])
        with working_process(IDLE_SHELL, self.worktree, lost):
            self.assertEqual(self.world.bash(OTHER, command, self.world.root), IDLE_SHELL_DECISION)

    def test_programs_other_terminals_run_in_the_folder_leave_an_idle_tab_closable(self) -> None:
        """Closing a terminal ends only the processes under its shell, so a dev server no terminal runs and a session in
        another terminal, both working in its folder, do not make closing a tab whose program ended ask (2026-12-14: two
        such closes asked, and each dialog stopped a master for two hours)."""
        lost = self.terminal("lost")
        other = self.terminal("other")
        command = f"orca terminal close --terminal {lost}"
        closing_other = f"orca terminal close --terminal {other}"

        self.world.show_terminals([terminal_row(lost, self.worktree), terminal_row(other, self.worktree)])
        with working_process(IDLE_SHELL, self.worktree, lost), working_process(WORKING_PROGRAM, self.worktree, other):
            with working_process(WORKING_PROGRAM, self.worktree):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), IDLE_SHELL_DECISION)
                self.assertEqual(self.world.bash(OTHER, closing_other, self.world.root), ASK)

    def test_a_program_under_an_idle_tabs_shell_makes_closing_ask_without_the_tabs_handle(self) -> None:
        """Closing ends every process under the shell, one started with the handle removed included, so the guard finds
        them under the shell rather than by the handle (review, 2026-12-14)."""
        lost = self.terminal("lost")
        shell = ["sh", "-c", f"env -u {ORCA_HANDLE_VARIABLE} {shlex.join(ANNOUNCING_PROGRAM)}; true"]

        self.world.show_terminals([terminal_row(lost, self.worktree)])
        with started_working_process(shell, self.worktree, lost):
            self.assertEqual(self.world.bash(OTHER, f"orca terminal close --terminal {lost}", self.world.root), ASK)

    def test_a_connected_tab_where_only_a_resident_helper_is_seen_is_asked_about(self) -> None:
        """macOS hides an Apple-signed shell's terminal handle while it shows a helper's, such as gitstatusd's, so a
        connected terminal where only a helper is seen has a shell, and maybe programs under it, that cannot be seen,
        while a disconnected one has no shell to hide (review, 2026-12-14)."""
        lost = self.terminal("lost")
        helper = self.world.root / HELPER_PROGRAM_NAME
        command = f"orca terminal close --terminal {lost}"

        copy_helper_program(helper)
        with working_process([str(helper), "60"], self.worktree, lost):
            self.world.show_terminals([terminal_row(lost, self.worktree)])
            connected = self.world.bash(OTHER, command, self.world.root)
            self.world.show_terminals([terminal_row(lost, self.worktree, connected=False)])
            disconnected = self.world.bash(OTHER, command, self.world.root)
        self.assertEqual((connected, disconnected), (ASK, PASS))

    def test_a_terminal_whose_pane_is_gone_while_its_program_runs_is_asked_about(self) -> None:
        """Orca lists a terminal as orphaned when its pane is gone while its process still runs, as after its window
        restarts, and closing the workspace's terminals ends it too (review, 2026-12-07: such a terminal was skipped)."""
        dev = self.terminal("dev")
        commands = [
            f"orca terminal close --worktree 'path:{self.worktree}' --all",
            f"orca terminal close --terminal {dev}",
        ]

        self.world.show_terminals([terminal_row(dev, self.worktree, orphaned=True)])
        with working_process(WORKING_PROGRAM, self.world.root, dev):
            for command in commands:
                with self.subTest(command=command):
                    self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)
        with working_process(IDLE_SHELL, self.world.root, dev):
            self.assertEqual(self.world.bash(OTHER, commands[0], self.world.root), IDLE_SHELL_DECISION)

    def test_a_program_that_works_outside_its_terminals_folder_is_still_seen(self) -> None:
        """A terminal's programs hold its handle wherever they work, as a server started after `cd /tmp` does (review,
        2026-12-07: such a server was closed without a question)."""
        dev = self.terminal("dev")
        command = f"orca terminal close --terminal {dev}"

        self.world.show_terminals([terminal_row(dev, self.worktree)])
        with working_process(WORKING_PROGRAM, self.world.root, dev):
            self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)
        with working_process(IDLE_SHELL, self.world.root, dev):
            self.assertEqual(self.world.bash(OTHER, command, self.world.root), IDLE_SHELL_DECISION)

    def test_a_close_that_may_reach_another_computer_is_asked_about(self) -> None:
        """A handle this computer's Orca does not list and does not say is gone, and a close after the line changes
        where Orca acts, were let through as nothing to close before (review, 2026-12-11)."""
        dev = self.terminal("dev")
        commands = [
            "orca terminal close --terminal term_elsewhere",
            f"export ORCA_ENVIRONMENT=laptop; orca terminal close --terminal {dev}",
            f"env -u ORCA_WORKTREE_ID orca terminal close --terminal {dev}",
            f'env -u "$X" orca terminal close --terminal {dev}',
            f"orca --terminal terminal close --terminal {dev}",
            f"ORCA_CLI_CWD=/elsewhere orca terminal close --terminal {dev}",
            f"orca terminal close --host mac --terminal {dev}",
            "orca-ide terminal close --terminal term_elsewhere",
            f"orca terminal close --terminal {dev} --terminal --tab",
        ]

        self.world.show_terminals([terminal_row(dev, self.worktree, connected=False)])
        for handle in ("term_elsewhere", "terminal"):
            self.world.answer_terminal_show(handle, "runtime_unavailable")
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)
        self.assertEqual(
            self.world.bash(OTHER, f"orca terminal close --environment local --terminal {dev}", self.world.root), PASS
        )

    def test_a_terminal_orca_says_is_gone_closes_without_asking(self) -> None:
        """A task tab that closed itself after its result leaves its handle out of the list, and its starter's own close
        of it stops nothing once Orca answers that no live terminal holds the handle (2026-12-14: such a close asked
        and stopped a master); a handle Orca shows, as one started after the list was read, or answers anything else
        for, is still asked about."""
        gone = self.terminal("gone")
        commands = [f"orca terminal close --terminal {gone}", f"orca terminal close --terminal {gone} --tab"]
        answers = [(None, PASS), ("terminal_not_found", PASS), ("", ASK), ("runtime_unavailable", ASK)]

        self.world.show_terminals([])
        for code, expected in answers:
            if code is not None:
                self.world.answer_terminal_show(gone, code)
            for command in commands:
                with self.subTest(code=code, command=command):
                    self.assertEqual(self.world.bash(OTHER, command, self.world.root), expected)

    def test_a_terminal_where_only_a_shell_and_a_helper_rest_on_its_device_closes(self) -> None:
        """macOS hides the handle of a terminal's shell, and the helper that shows it, such as gitstatusd, may run under
        a shell that has ended, so the shell is found by the terminal device the helper runs on (2026-12-29: 8 of 8 Orca
        terminals on the Mac), and a tab where it waits at its prompt closes (2026-12-11: the user asked that such empty
        tabs be closed); a program at work on that device, a shell running a script, and a program whose parent ended
        are asked about."""
        lost = self.terminal("lost")
        helper = self.world.root / HELPER_PROGRAM_NAME
        command = f"orca terminal close --terminal {lost}"
        helper_command = [str(helper), "60"]
        start_helper = f"(env {ORCA_HANDLE_VARIABLE}={lost} {shlex.join(helper_command)} &)"
        cases = [
            ("exec sh 2>/dev/null", PASS),
            (f"exec {shlex.join(WORKING_PROGRAM)}", ASK),
            ("exec sh -c 'read line'", ASK),
            (f"({shlex.join(WORKING_PROGRAM)} &); exec sh 2>/dev/null", ASK),
        ]

        copy_helper_program(helper)
        self.world.show_terminals([terminal_row(lost, self.worktree)])
        for rest, expected in cases:
            with self.subTest(rest=rest), terminal_session(f"{start_helper}; {rest}", self.worktree):
                wait_for_program(helper_command)
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), expected)

    def test_a_routing_name_in_another_programs_words_is_not_asked_about(self) -> None:
        """A routing variable's name in a program's argument, or in a value given to another name, changes nothing, so
        the Orca call beside it is judged on its own (2026-12-14, after such lines stalled a master tab on 2026-12-12
        and 2026-12-14)."""
        commands = [
            "python3 -c 'print(1)' '$ORCA_TERMINAL_HANDLE'; orca terminal list --json",
            "export BODY='use $ORCA_TERMINAL_HANDLE'; orca terminal list --json",
        ]
        rerouting = "export ORCA_ENVIRONMENT=laptop; orca terminal list --json"

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), PASS)
        self.assertEqual(self.world.bash(OTHER, rerouting, self.world.root), ASK)

    def test_a_terminal_whose_programs_cannot_be_seen_is_asked_about(self) -> None:
        """A terminal on another computer, and one Orca holds a process for while no process here holds its handle,
        cannot be seen; one Orca holds no process for has nothing to stop (review, 2026-12-07)."""
        gone = self.terminal("gone")
        command = f"orca terminal close --terminal {gone}"
        cases = [
            (terminal_row(gone, self.worktree), ASK),
            (terminal_row(gone, self.worktree, host="ssh-laptop"), ASK),
            (terminal_row(gone, self.worktree, connected=False), PASS),
        ]

        for row, expected in cases:
            with self.subTest(row=row):
                self.world.show_terminals([row])
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), expected)

    def test_a_parent_closes_its_childs_tab_without_asking_only_while_the_child_waits(self) -> None:
        """The session whose brief names the caller as its starter is the caller's to close while its Claude Code
        process waits between turns and nothing it started still runs; with a program it left in the background, or
        when its state cannot be read, the caller asks, and so does another session; in the middle of a turn the close
        is refused (reviews, 2026-12-07: a child at work, and a waiting child's background program, were closed without
        a question; 2026-12-17 11:44: a child at work was closed through the same dialog as finished ones)."""
        child_terminal = self.terminal("child")
        command = f"orca terminal close --terminal {child_terminal}"

        self.world.show_terminals([terminal_row(child_terminal, self.worktree, agent="claude")])
        self.world.write_brief(OWNER, OTHER)
        with working_process(WORKING_PROGRAM, self.worktree, child_terminal) as child:
            self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)
            running = self.world.write_running_session(OWNER.cli, IDLE_STATE, child.pid)
            self.assertEqual(self.world.bash(OTHER, command, self.world.root), PASS)
            self.assertEqual(self.world.bash(THIRD, command, self.world.root), ASK)
            self.world.write_running_session(OWNER.cli, "busy", child.pid)
            self.assertEqual(self.world.bash(OTHER, command, self.world.root), DENY)
            running.write_text("{not json", encoding=ENCODING)
            self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)
        with working_process(BACKGROUND_PROGRAM, self.worktree, child_terminal) as child:
            self.world.write_running_session(OWNER.cli, IDLE_STATE, child.pid)
            self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)

    def test_a_parent_closes_its_finished_childs_tab_beside_claude_codes_own_helpers(self) -> None:
        """A child waiting between turns keeps Claude Code's sleep guard and its plugins' connection and language
        servers as its own children; they hold no work of its, so its starter closes the tab without a question, in a
        task worktree and in the original checkout, which has no owner record to find the child by (2026-12-17: 13 of 17
        dialogs on the Mac were such closes). Another session, and a server no setting registers, still ask."""
        child_terminal = self.terminal("child")
        command = f"orca terminal close --terminal {child_terminal}"

        register_plugin_servers(self.world.config_directory, self.world.root / "plugin")
        self.world.write_brief(OWNER, OTHER)
        for folder in (self.worktree, self.world.original):
            with self.subTest(folder=folder):
                self.world.show_terminals([terminal_row(child_terminal, folder, agent="claude")])
                with started_working_process(claude_with(CLAUDE_HELPERS), folder, child_terminal) as child:
                    self.world.write_running_session(OWNER.cli, IDLE_STATE, child.pid)
                    self.assertEqual(self.world.bash(OTHER, command, self.world.root), PASS)
                    self.assertEqual(self.world.bash(THIRD, command, self.world.root), ASK)
        unregistered = claude_with([*CLAUDE_HELPERS, UNREGISTERED_SERVER_HELPER])

        with started_working_process(unregistered, self.worktree, child_terminal) as child:
            self.world.write_running_session(OWNER.cli, IDLE_STATE, child.pid)
            self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)

    def test_a_program_a_finished_child_started_through_a_shell_is_asked_about(self) -> None:
        """Claude Code's shell tool runs a command under a shell, so a program there is the child's work even when its
        command line names a registered server, as a dev server or a test run left in the background would."""
        child_terminal = self.terminal("child")
        command = f"orca terminal close --terminal {child_terminal}"

        register_plugin_servers(self.world.config_directory, self.world.root / "plugin")
        self.world.write_brief(OWNER, OTHER)
        self.world.show_terminals([terminal_row(child_terminal, self.world.original, agent="claude")])
        stand_in = claude_with([*CLAUDE_HELPERS, SHELL_TOOL_SERVER])

        with started_working_process(stand_in, self.world.original, child_terminal) as child:
            wait_for_grandchild(child.pid)
            self.world.write_running_session(OWNER.cli, IDLE_STATE, child.pid)
            self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)

    def test_a_tab_whose_claude_code_is_mid_turn_is_not_closed(self) -> None:
        """A Claude Code session in a turn, waiting for a script's result, waiting at a dialog, or running a command the
        user typed is at work whoever started it, in the caller's own task worktree too, so the close is refused rather
        than asked with the same dialog as a finished tab's (2026-12-17 11:44: such a tab, holding a lock and unsaved
        changes, was closed after the dialog was approved); a status nothing here knows is asked about (review,
        2026-12-21)."""
        child_terminal = self.terminal("child")
        command = f"orca terminal close --terminal {child_terminal}"

        self.world.write_brief(OWNER, OTHER)
        self.world.show_terminals([terminal_row(child_terminal, self.world.original, agent="claude")])
        with started_working_process(claude_with([SLEEP_GUARD_HELPER]), self.world.original, child_terminal) as child:
            for status in ("busy", "waiting", "shell"):
                with self.subTest(status=status):
                    self.world.write_running_session(OWNER.cli, status, child.pid)
                    self.assertEqual(self.world.bash(OTHER, command, self.world.root), DENY)
                    self.assertEqual(self.world.bash(THIRD, command, self.world.root), DENY)
            self.world.write_running_session(OWNER.cli, "ready", child.pid)
            self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)
            transcript = self.world.config_directory / TRANSCRIPT_FOLDER / f"{OWNER.cli}.jsonl"
            transcript.unlink()
            self.world.write_running_session(OWNER.cli, "busy", child.pid)
            self.assertEqual(self.world.bash(OTHER, command, self.world.root), DENY)
        self.world.show_terminals([terminal_row(child_terminal, self.worktree, agent="claude")])
        with started_working_process(claude_with([SLEEP_GUARD_HELPER]), self.worktree, child_terminal) as child:
            self.world.write_running_session(THIRD.cli, "busy", child.pid)
            self.assertEqual(self.world.bash(OWNER, command, self.worktree), DENY)

    def test_a_tab_whose_turn_ended_while_background_work_runs_is_judged_by_that_work(self) -> None:
        """Claude Code keeps a session "busy" after its turn ends while background work it started still runs
        (2026-12-23: such a tab, idle at its prompt with a preview server running, was refused as mid-turn), so a close
        is asked about, as for any running program, once the transcript's last turn ended with no background agent
        counted and Orca shows the pane's own turn done; a background agent, a turn's end from a version that does not
        count them, a later prompt, a pane whose own turn Orca shows working, as when a turn's prompt has not reached
        the transcript yet, and a pane Orca does not list keep the close refused. Orca shows the pane working while the
        background work runs, its own turn done (Orca 1.4.323, 2026-12-29). The close is asked about in the caller's own
        task worktree too (review of the code, 2026-12-29)."""
        child_terminal = self.terminal("child")
        command = f"orca terminal close --terminal {child_terminal}"
        row = terminal_row(child_terminal, self.world.original, agent="claude")
        transcript = self.world.config_directory / TRANSCRIPT_FOLDER / f"{OWNER.cli}.jsonl"
        done = [agent_row(row, DONE_STATE, DONE_STATE)]
        steps = [
            ([FINISHED_ANSWER_ENTRY, AGENT_LEFT_ENTRY], done, DENY),
            ([PROMPT_ENTRY, FINISHED_ANSWER_ENTRY, TURN_END_ENTRY], [agent_row(row, WORKING_STATE, DONE_STATE)], ASK),
            ([], done, ASK),
            ([], [*done, agent_row(row, WORKING_STATE, WORKING_STATE)], DENY),
            ([COMPACT_SUMMARY_ENTRY], done, ASK),
            ([], [agent_row(row, WORKING_STATE, WORKING_STATE)], DENY),
            ([], [], DENY),
            ([PROMPT_ENTRY, FINISHED_ANSWER_ENTRY, OLD_TURN_END_ENTRY], done, DENY),
            ([PROMPT_ENTRY], done, DENY),
        ]

        self.world.write_brief(OWNER, OTHER)
        self.world.show_terminals([row])
        with started_working_process(claude_with([SLEEP_GUARD_HELPER]), self.world.original, child_terminal) as child:
            self.world.write_running_session(OWNER.cli, "busy", child.pid)
            for index, (entries, agents, expected) in enumerate(steps):
                write_entries(transcript, entries)
                self.world.show_agents(agents)
                with self.subTest(step=index):
                    self.assertEqual(self.world.bash(OTHER, command, self.world.root), expected)
        own_row = terminal_row(child_terminal, self.worktree, agent="claude")
        own_transcript = self.world.config_directory / TRANSCRIPT_FOLDER / f"{THIRD.cli}.jsonl"

        self.world.show_terminals([own_row])
        self.world.show_agents([agent_row(own_row, DONE_STATE, DONE_STATE)])
        write_entries(own_transcript, [PROMPT_ENTRY, FINISHED_ANSWER_ENTRY, TURN_END_ENTRY])
        with started_working_process(claude_with([SLEEP_GUARD_HELPER]), self.worktree, child_terminal) as child:
            self.world.write_running_session(THIRD.cli, "busy", child.pid)
            self.assertEqual(self.world.bash(OWNER, command, self.worktree), ASK)

    def test_a_finished_tab_started_to_lead_on_its_own_is_asked_about(self) -> None:
        """A session whose brief marks it as started to lead on its own, such as a new master, is not a task tab its
        starter may close, nor is one whose brief names no starter, such as a tab the user opened."""
        child_terminal = self.terminal("child")
        command = f"orca terminal close --terminal {child_terminal}"
        briefs = [f"{TOP_LEVEL_LINE.format(session=OTHER.cli)}\nbrief", "brief"]

        self.world.show_terminals([terminal_row(child_terminal, self.world.original, agent="claude")])
        for brief in briefs:
            with self.subTest(brief=brief):
                entry = {"type": "user", "message": {"role": "user", "content": brief}}

                write_transcript(self.world.config_directory, OWNER.cli, json.dumps(entry) + "\n")
                with working_process(WORKING_PROGRAM, self.world.original, child_terminal) as child:
                    self.world.write_running_session(OWNER.cli, IDLE_STATE, child.pid)
                    self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)

    def write_chain(self, *sessions: str) -> None:
        """Briefs in which each session names the next one as its starter, the last one at the top with a brief that
        names none, as a master's role tab starts task tabs. A session below the top that the desktop app keeps a
        record of is under the session its brief names there, and one between has closed, so the app has archived it."""
        known = {session.cli: session for session in (OWNER, OTHER, THIRD, FOURTH)}
        app_ids = {session.cli: session.app for session in known.values()}

        for session, starter in zip(sessions, sessions[1:]):
            write_transcript(self.world.config_directory, session, brief_entry(STARTER_LINE.format(session=starter)))
        write_transcript(self.world.config_directory, sessions[-1], brief_entry(""))
        for index, (name, starter) in enumerate(zip(sessions, sessions[1:])):
            if name in known:
                parent = {"sessionId": app_ids.get(starter, starter)}

                self.world.write_app_record(known[name], spawnedFrom=parent, isArchived=index > 0)

    def close_finished_tab(self, caller: Session) -> str:
        """Close a tab whose Claude Code, the owner's conversation, has finished its turn with only its helpers left."""
        handle = self.terminal("child")

        self.world.show_terminals([terminal_row(handle, self.world.original, agent="claude")])
        with started_working_process(claude_with([SLEEP_GUARD_HELPER]), self.world.original, handle) as child:
            self.world.write_running_session(OWNER.cli, IDLE_STATE, child.pid)
            return self.world.bash(caller, f"orca terminal close --terminal {handle}", self.world.root)

    def test_the_top_session_closes_a_finished_tab_below_a_closed_tab_it_started(self) -> None:
        """The session at the top of a chain, such as a project master, closes a finished task tab that a tab it started
        opened, two or three levels down, once the tabs between have closed (master's reading of the user's words,
        2026-12-22 01:39: "그리고 또갈래의 경우 마스터가 상위 세션인대 닫아도 되는거 안니가?"), also one started in a
        terminal, which the desktop app keeps no record of; a session outside
        the chain still asks, and so does one below the top: a terminal session whose brief names a starter, an app
        session under another one, also when resumed outside the app, and one whose brief cannot be read."""
        resumed_app = Session(None, FOURTH.cli, "")
        owner_record = self.world.home / RECORDS_PATH / "group" / "folder" / f"{OWNER.app}.json"
        long_prompt = {"type": "user", "message": {"role": "user", "content": "x" * PAST_HEAD_READ_LENGTH}}
        unreadable = json.dumps(long_prompt) + "\n"

        for chain in [(OWNER.cli, OTHER.cli, TERMINAL.cli), (OWNER.cli, OTHER.cli, THIRD.cli, TERMINAL.cli)]:
            with self.subTest(depth=len(chain) - 1):
                self.write_chain(*chain)
                self.assertEqual(self.close_finished_tab(TERMINAL), PASS)
                self.assertEqual(self.close_finished_tab(FOURTH), ASK)
        owner_record.unlink()
        self.assertEqual(self.close_finished_tab(TERMINAL), PASS)
        self.write_chain(OWNER.cli, OTHER.cli, TERMINAL.cli, FOURTH.cli)
        self.assertEqual(self.close_finished_tab(TERMINAL), ASK)
        self.write_chain(OWNER.cli, OTHER.cli, FOURTH.cli)
        self.world.write_app_record(FOURTH)
        self.assertEqual(self.close_finished_tab(FOURTH), PASS)
        self.assertEqual(self.close_finished_tab(resumed_app), PASS)
        self.world.write_app_record(FOURTH, spawnedFrom={"sessionId": THIRD.app})
        self.assertEqual(self.close_finished_tab(FOURTH), ASK)
        self.assertEqual(self.close_finished_tab(resumed_app), ASK)
        self.write_chain(OWNER.cli, OTHER.cli, TERMINAL.cli)
        for first in ("{not json\n", unreadable):
            with self.subTest(first=first[:10]):
                write_transcript(self.world.config_directory, TERMINAL.cli, first + brief_entry(""))
                self.assertEqual(self.close_finished_tab(TERMINAL), ASK)

    def test_a_tab_below_a_session_that_still_runs_is_asked_about(self) -> None:
        """A session between that is still open, between turns or not, closes its own tab (user words, 2026-12-22 01:39:
        "아니면 그 연 상위 새션이 직접 닫도록 하면되잖아"): one with a running-session file, one that keeps no such file
        but whose conversation a process resumes, an app session the app has not archived, and one whose state or
        record cannot be read; at depth three one open session is enough."""
        resumed = [sys.executable, "-c", "import time; time.sleep(300)", "--resume", OTHER.cli]
        record = self.world.home / RECORDS_PATH / "group" / "folder" / f"{OTHER.app}.json"

        self.write_chain(OWNER.cli, OTHER.cli, TERMINAL.cli)
        for status in ("idle", "busy", "ready"):
            with self.subTest(status=status):
                self.world.write_running_session(OTHER.cli, status)
                self.assertEqual(self.close_finished_tab(TERMINAL), ASK)
        broken = self.world.write_running_session(OTHER.cli, IDLE_STATE)
        broken.write_text("{not json", encoding=ENCODING)
        self.assertEqual(self.close_finished_tab(TERMINAL), ASK)
        broken.unlink()
        with working_process(resumed, self.world.original):
            self.assertEqual(self.close_finished_tab(TERMINAL), ASK)
        self.assertEqual(self.close_finished_tab(TERMINAL), PASS)
        self.world.write_app_record(OTHER, spawnedFrom={"sessionId": TERMINAL.cli})
        self.assertEqual(self.close_finished_tab(TERMINAL), ASK)
        self.world.archive(OTHER)
        record.chmod(0)
        self.addCleanup(record.chmod, 0o600)
        self.assertEqual(self.close_finished_tab(TERMINAL), ASK)
        record.chmod(0o600)
        self.write_chain(OWNER.cli, OTHER.cli, THIRD.cli, TERMINAL.cli)
        self.assertEqual(self.close_finished_tab(TERMINAL), PASS)
        self.world.write_running_session(THIRD.cli, IDLE_STATE)
        self.assertEqual(self.close_finished_tab(TERMINAL), ASK)

    def test_each_closing_condition_holds_below_the_top_sessions_tabs(self) -> None:
        """The conditions the user approved for a tab the caller started hold the same two and three levels down: the
        user's words, typed during a turn included, while another program's notice or a teammate's message is not, a
        waiting message, a role tab, an unknown state, a program other than a shell above Claude, an
        unregistered server, a registered server's name run through the shell tool, and a program left in the
        background ask, and a tab in the middle of a turn is refused."""
        handle = self.terminal("child")
        command = f"orca terminal close --terminal {handle}"
        queued_notice = {**make_typed_entry(ORCA_NOTICE.format(handle=handle)), "promptSource": "queued"}
        row = terminal_row(handle, self.world.original, agent="claude")
        stand_in = claude_with([SLEEP_GUARD_HELPER])
        runner = [sys.executable, "-c", RUNNER_STAND_IN, json.dumps(stand_in)]
        unregistered = claude_with([SLEEP_GUARD_HELPER, UNREGISTERED_SERVER_HELPER])
        shell_server = claude_with([*CLAUDE_HELPERS, SHELL_TOOL_SERVER])

        register_plugin_servers(self.world.config_directory, self.world.root / "plugin")
        for chain in [(OWNER.cli, OTHER.cli, TERMINAL.cli), (OWNER.cli, OTHER.cli, THIRD.cli, TERMINAL.cli)]:
            with self.subTest(depth=len(chain) - 1):
                self.world.show_terminals([row])
                self.write_chain(*chain)
                with started_working_process(stand_in, self.world.original, handle) as child:
                    self.world.write_running_session(OWNER.cli, IDLE_STATE, child.pid)
                    append_entry(self.world.config_directory, OWNER.cli, queued_notice)
                    append_entry(self.world.config_directory, OWNER.cli, make_teammate_entry())
                    self.assertEqual(self.world.bash(TERMINAL, command, self.world.root), PASS)
                    append_entry(self.world.config_directory, OWNER.cli, make_queued_entry("응 그렇게 해줘"))
                    self.assertEqual(self.world.bash(TERMINAL, command, self.world.root), ASK)
                    self.write_chain(*chain)
                    self.world.leave_unread_message(handle)
                    self.assertEqual(self.world.bash(TERMINAL, command, self.world.root), ASK)
                    self.world.leave_unread_message("term_other")
                    for status, expected in (("busy", DENY), ("waiting", DENY), ("shell", DENY), ("ready", ASK)):
                        self.world.write_running_session(OWNER.cli, status, child.pid)
                        self.assertEqual(self.world.bash(TERMINAL, command, self.world.root), expected)
                    self.world.write_running_session(OWNER.cli, IDLE_STATE, child.pid)
                    (self.world.original / "AGENTS.md").write_text(ROLE_RULES, encoding=ENCODING)
                    self.world.show_terminals([{**row, "title": ROLE_TITLE}])
                    self.assertEqual(self.world.bash(TERMINAL, command, self.world.root), ASK)
                    (self.world.original / "AGENTS.md").unlink()
                    self.world.show_terminals([row])
                for program in (runner, unregistered, shell_server):
                    with started_working_process(program, self.world.original, handle) as outer:
                        below = wait_for_grandchild(outer.pid) if program is not unregistered else outer.pid

                        self.world.write_running_session(
                            OWNER.cli, IDLE_STATE, below if program is runner else outer.pid
                        )
                        self.assertEqual(self.world.bash(TERMINAL, command, self.world.root), ASK)
                with working_process(BACKGROUND_PROGRAM, self.world.original, handle) as child:
                    self.world.write_running_session(OWNER.cli, IDLE_STATE, child.pid)
                    self.assertEqual(self.world.bash(TERMINAL, command, self.world.root), ASK)

    def test_a_chain_that_breaks_loops_runs_long_or_passes_another_master_is_asked_about(self) -> None:
        """A link whose conversation is gone, names no starter, or is recorded in two folders, a folder of transcripts
        that cannot be searched, a loop, a tab named as its own starter, a session that leads on its own by its brief or
        by a desktop-app record, the tab itself included, such as another project's master or a session detached from
        its starter in the app, a session the app puts under a session other than the one its brief names, also one
        level down, and more than six sessions between leave the tab asked about; an id in other letter
        case is the same session."""
        between = [f"cli-between-{number}" for number in range(7)]
        top_level = brief_entry(TOP_LEVEL_LINE.format(session=TERMINAL.cli))
        copy_folder = self.world.config_directory / "projects" / "aaa"
        closed_folder = self.world.config_directory / "projects" / "zzz"
        upper_starter = brief_entry(STARTER_LINE.format(session=TERMINAL.cli.upper()))
        detached = {"spawnedFrom": {"sessionId": TERMINAL.cli}, "lineageDetached": True}

        self.write_chain(OWNER.cli, OTHER.cli, TERMINAL.cli)
        (self.world.config_directory / TRANSCRIPT_FOLDER / f"{OTHER.cli}.jsonl").unlink()
        self.assertEqual(self.close_finished_tab(TERMINAL), ASK)
        write_transcript(self.world.config_directory, OTHER.cli, brief_entry(""))
        self.assertEqual(self.close_finished_tab(TERMINAL), ASK)
        self.write_chain(OWNER.cli, OTHER.cli, THIRD.cli, OTHER.cli)
        self.assertEqual(self.close_finished_tab(TERMINAL), ASK)
        self.write_chain(OWNER.cli, OWNER.cli)
        self.assertEqual(self.close_finished_tab(OWNER), ASK)
        self.write_chain(OWNER.cli, OTHER.cli, THIRD.cli, TERMINAL.cli)
        write_transcript(self.world.config_directory, THIRD.cli, top_level)
        self.assertEqual(self.close_finished_tab(TERMINAL), ASK)
        self.write_chain(OWNER.cli, OTHER.cli, TERMINAL.cli)
        self.world.write_app_record(OTHER, **detached, isArchived=True)
        self.assertEqual(self.close_finished_tab(TERMINAL), ASK)
        self.write_chain(OWNER.cli, OTHER.cli, TERMINAL.cli)
        self.world.write_app_record(OTHER, spawnedFrom={"sessionId": THIRD.app}, isArchived=True)
        self.assertEqual(self.close_finished_tab(TERMINAL), ASK)
        self.write_chain(OWNER.cli, OTHER.cli)
        self.world.write_app_record(OWNER, spawnedFrom={"sessionId": THIRD.app})
        self.assertEqual(self.close_finished_tab(OTHER), ASK)
        self.write_chain(OWNER.cli, OTHER.cli, TERMINAL.cli)
        self.world.write_app_record(OWNER, spawnedFrom={"sessionId": OTHER.app}, lineageDetached=True)
        self.assertEqual(self.close_finished_tab(TERMINAL), ASK)
        self.assertEqual(self.close_finished_tab(OTHER), ASK)
        self.write_chain(OWNER.cli, OTHER.cli, TERMINAL.cli)
        closed_folder.mkdir(parents=True)
        closed_folder.chmod(0)
        self.addCleanup(closed_folder.chmod, 0o700)
        self.assertEqual(self.close_finished_tab(TERMINAL), ASK)
        closed_folder.chmod(0o700)
        self.write_chain(OWNER.cli, OTHER.cli, TERMINAL.cli)
        copy_folder.mkdir(parents=True)
        (copy_folder / f"{OTHER.cli}.jsonl").write_text(brief_entry(""), encoding=ENCODING)
        self.assertEqual(self.close_finished_tab(TERMINAL), ASK)
        (copy_folder / f"{OTHER.cli}.jsonl").unlink()
        self.write_chain(OWNER.cli, OTHER.cli, TERMINAL.cli)
        write_transcript(self.world.config_directory, OTHER.cli, upper_starter)
        self.assertEqual(self.close_finished_tab(TERMINAL), PASS)
        self.write_chain(OWNER.cli, *between[:6], TERMINAL.cli)
        self.assertEqual(self.close_finished_tab(TERMINAL), PASS)
        self.write_chain(OWNER.cli, *between, TERMINAL.cli)
        self.assertEqual(self.close_finished_tab(TERMINAL), ASK)

    def test_a_link_that_cannot_be_read_never_weakens_a_refusal(self) -> None:
        """A close of two tabs, one in the middle of a turn and one below a session whose state cannot be read, is
        refused, rather than asked about as a whole (review, 2026-12-22)."""
        busy = self.terminal("busy")
        below = self.terminal("below")
        stand_in = claude_with([SLEEP_GUARD_HELPER])
        rows = [terminal_row(handle, self.world.original, agent="claude") for handle in (busy, below)]
        command = f"orca terminal close --worktree 'path:{self.world.original}' --all"

        self.world.show_terminals(rows)
        self.write_chain(OTHER.cli, THIRD.cli, TERMINAL.cli)
        with (
            started_working_process(stand_in, self.world.original, busy) as first,
            started_working_process(stand_in, self.world.original, below) as second,
        ):
            self.world.write_running_session(OWNER.cli, "busy", first.pid)
            self.world.write_running_session(OTHER.cli, IDLE_STATE, second.pid)
            self.world.write_running_session(THIRD.cli, IDLE_STATE).write_text("{not json", encoding=ENCODING)
            self.assertEqual(self.world.bash(TERMINAL, command, self.world.root), DENY)

    def test_a_closed_tabs_own_state_that_cannot_be_read_never_weakens_a_refusal(self) -> None:
        """A close of two tabs, one in the middle of a turn and one whose own session state cannot be read, is refused,
        and the unreadable one alone is still asked about, in the caller's own task worktree too (follow-up of
        2026-12-22: the second plan review of the descendant closes found the unreadable state asked first)."""
        busy = self.terminal("busy")
        broken = self.terminal("broken")
        stand_in = claude_with([SLEEP_GUARD_HELPER])
        rows = [terminal_row(handle, self.world.original, agent="claude") for handle in (busy, broken)]
        command = f"orca terminal close --worktree 'path:{self.world.original}' --all"

        self.world.show_terminals(rows)
        with (
            started_working_process(stand_in, self.world.original, busy) as first,
            started_working_process(stand_in, self.world.original, broken) as second,
        ):
            self.world.write_running_session(OWNER.cli, "busy", first.pid)
            state = self.world.write_running_session(OTHER.cli, IDLE_STATE, second.pid)
            state.write_text("{not json", encoding=ENCODING)
            self.assertEqual(self.world.bash(THIRD, command, self.world.root), DENY)
        self.world.show_terminals([terminal_row(broken, self.worktree, agent="claude")])
        with started_working_process(stand_in, self.worktree, broken) as only:
            self.world.write_running_session(THIRD.cli, IDLE_STATE, only.pid).write_text("{not json", encoding=ENCODING)
            self.assertEqual(self.world.bash(THIRD, f"orca terminal close --terminal {broken}", self.world.root), ASK)
            self.assertEqual(self.world.bash(OWNER, f"orca terminal close --terminal {broken}", self.worktree), ASK)

    def test_a_finished_child_the_user_wrote_in_or_with_mail_waiting_or_in_a_role_tab_is_asked_about(self) -> None:
        """The user approved closing a finished task tab without a question only when the user never wrote in it, no
        message waits for it, and it is no role tab (dialog survey, 2026-12-17, the question answered on
        2026-12-18); a notice Orca typed in is not the user's words (review, 2026-12-21: these three passed), nor is a
        teammate's message (2026-12-22: the design tab's close asked because of one); words the user typed during a turn
        are the user's though Claude Code records them only as a queued command (master's check, 2026-12-22)."""
        child_terminal = self.terminal("child")
        command = f"orca terminal close --terminal {child_terminal}"
        notice = ORCA_NOTICE.format(handle=child_terminal)
        queued_notice = {**make_typed_entry(notice), "promptSource": "queued"}
        cases = [
            ([queued_notice], PASS),
            ([queued_notice, make_teammate_entry()], PASS),
            ([queued_notice, make_queued_entry(notice)], PASS),
            ([queued_notice, make_queued_entry(f"{notice}\n/rename 작업 이름")], PASS),
            ([queued_notice, make_typed_entry("응 그렇게 해줘")], ASK),
            ([queued_notice, make_queued_entry("메모리별로 몇 개까지 돌릴 수 있는지도 알려줘")], ASK),
        ]

        self.world.show_terminals([terminal_row(child_terminal, self.world.original, agent="claude")])
        with started_working_process(claude_with([SLEEP_GUARD_HELPER]), self.world.original, child_terminal) as child:
            self.world.write_running_session(OWNER.cli, IDLE_STATE, child.pid)
            for number, (entries, expected) in enumerate(cases):
                with self.subTest(case=number):
                    self.world.write_brief(OWNER, OTHER)
                    for entry in entries:
                        append_entry(self.world.config_directory, OWNER.cli, entry)
                    self.assertEqual(self.world.bash(OTHER, command, self.world.root), expected)
            self.world.write_brief(OWNER, OTHER)
            self.world.leave_unread_message(child_terminal)
            self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)
            self.world.leave_unread_message("term_other")
            (self.world.original / "AGENTS.md").write_text(ROLE_RULES, encoding=ENCODING)
            role_row = terminal_row(child_terminal, self.world.original, agent="claude")

            self.world.show_terminals([{**role_row, "title": ROLE_TITLE}])
            self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)

    def test_a_finished_child_under_a_program_other_than_a_shell_is_asked_about(self) -> None:
        """A program that started the child's Claude Code, such as a runner or an editor, ends with the terminal and is
        not the child's to rest; only a shell with nothing but resting processes under it rests (review,
        2026-12-21)."""
        child_terminal = self.terminal("child")
        command = f"orca terminal close --terminal {child_terminal}"
        runner = [sys.executable, "-c", RUNNER_STAND_IN, json.dumps(claude_with([SLEEP_GUARD_HELPER]))]

        self.world.write_brief(OWNER, OTHER)
        self.world.show_terminals([terminal_row(child_terminal, self.world.original, agent="claude")])
        with started_working_process(runner, self.world.original, child_terminal) as outer:
            claude = wait_for_grandchild(outer.pid)

            self.world.write_running_session(OWNER.cli, IDLE_STATE, claude)
            self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)

    def test_a_servers_words_name_its_program_and_operands_never_a_launcher_alone(self) -> None:
        """A server is known by its program's name and its arguments other than options, an option's value included,
        while a launcher such as `npx` or `node` names no server by itself; a file wraps its table under
        `mcpServers` or `lspServers` (review, 2026-12-21: a bare `node` or an option's value matched other programs,
        and a wrapped language server was missed)."""
        hook = load_script("worktree-guard-hook")
        root = self.world.root / "plugin"
        cases = [
            ({"command": "my-mcp", "args": ["--transport", "stdio"]}, ("my-mcp", "stdio")),
            ({"command": "node", "args": ["--stdio"]}, None),
            ({"command": "npx", "args": ["-y", "@example/fake-mcp"]}, ("@example/fake-mcp",)),
            ({"command": "${CLAUDE_PLUGIN_ROOT}/bin/fake-server", "args": []}, ("fake-server",)),
            ({"command": "uvx", "args": ["${SERVER}"]}, None),
        ]
        wrapped = root / ".lsp.json"

        for server, expected in cases:
            with self.subTest(server=server):
                self.assertEqual(hook._find_server_words(server, root), expected)
        root.mkdir()
        wrapped.write_text(json.dumps({"lspServers": {"fake": {"command": "fake-langserver"}}}), encoding=ENCODING)
        self.assertEqual(hook._list_server_words(hook._read_server_table(wrapped), root), [("fake-langserver",)])

    def test_closing_the_callers_own_terminal_passes(self) -> None:
        """Closing the caller's own terminal by its handle, or with no handle when it is the only one where the call
        runs, ends only the caller."""
        own = self.terminal("self")
        dev = self.terminal("dev")

        self.world.show_terminals([terminal_row(own, self.worktree)])
        self.world.terminal_handle = own
        with working_process(WORKING_PROGRAM, self.worktree, own):
            self.assertEqual(self.world.bash(OTHER, f"orca terminal close --terminal {own}", self.world.root), PASS)
            self.assertEqual(self.world.bash(OTHER, "orca terminal close", self.worktree), PASS)
            rows = [terminal_row(own, self.worktree), terminal_row(dev, self.worktree)]

            self.world.show_terminals(rows)
            self.assertEqual(self.world.bash(OTHER, "orca terminal close", self.worktree), ASK)

    def test_closing_terminals_orca_cannot_list_asks(self) -> None:
        """Not knowing what a close would stop must not read as harmless: Orca not running, a call on another
        computer, a list Orca cut short, a command word known only when the line runs, or no workspace where it runs."""
        idle = self.terminal("idle")
        commands = [
            f"orca terminal close --terminal {idle}",
            "orca terminal close --worktree 'name:task-a' --all",
            f"orca terminal close --environment mac --terminal {idle}",
        ]
        closing_all = f"orca terminal close --worktree 'path:{self.worktree}' --all"

        self.world.break_orca()
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)
        self.world.show_terminals([terminal_row(idle, self.worktree)], truncated=True)
        self.assertEqual(self.world.bash(OWNER, closing_all, self.world.root), ASK)
        self.world.show_terminals([terminal_row(idle, self.worktree)])
        for command in (f'orca terminal "$(cat verb.txt)" --terminal {idle}', "orca terminal close"):
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OWNER, command, self.world.root), ASK)

    def test_reopening_a_conversation_runs_it_only_once(self) -> None:
        """A conversation whose process still runs is refused, since it would run in two places; one whose state
        cannot be read, recorded where process ids differ from here, named on a running program's command line, or
        opening on another computer, is asked about; one that ended reopens without a question (decision 2026-12-07:
        "그리고 작업탭은 당연히 자동으로 열어야지 왜 확인창이 필요한거지?"; review, 2026-12-07)."""
        reopen = f"orca terminal create --worktree 'path:{self.worktree}' --command \"claude --resume {RESUMED_SESSION} 'go on'\""
        remote = f"orca terminal create --environment mac --command \"claude --resume {RESUMED_SESSION} 'go on'\""
        holder = [sys.executable, "-c", "import time; time.sleep(60)", "--resume", RESUMED_SESSION]
        ended = subprocess.Popen(["true"])

        ended.wait()
        self.assertEqual(self.world.bash(OTHER, reopen, self.world.root), PASS)
        left = self.world.write_running_session(RESUMED_SESSION, IDLE_STATE, ended.pid)
        self.assertEqual(self.world.bash(OTHER, reopen, self.world.root), PASS)
        left.unlink()
        running = self.world.write_running_session(RESUMED_SESSION, IDLE_STATE)
        self.assertEqual(self.world.bash(OTHER, reopen, self.world.root), DENY)
        running.write_text("{not json", encoding=ENCODING)
        self.assertEqual(self.world.bash(OTHER, reopen, self.world.root), ASK)
        running.unlink()
        self.assertEqual(self.world.bash(OTHER, remote, self.world.root), ASK)
        foreign = self.world.write_running_session(RESUMED_SESSION, "busy", ended.pid, pid_domain="linux:other:pid:[1]")
        self.assertEqual(self.world.bash(OTHER, reopen, self.world.root), ASK)
        foreign.unlink()
        with working_process(holder, self.world.root):
            self.assertEqual(self.world.bash(OTHER, reopen, self.world.root), ASK)
        self.world.show_workspace_host(self.worktree, "ssh-laptop")
        self.assertEqual(self.world.bash(OTHER, reopen, self.world.root), ASK)

    def test_orca_calls_that_run_other_programs_in_the_folder_are_still_judged(self) -> None:
        folder = f"path:{self.worktree}"
        commands = [
            f"orca terminal create --worktree '{folder}' --command 'rm -rf src'",
            f"orca terminal create --worktree '{folder}' --title t --keep-open --json",
            f"orca terminal create --worktree '{folder}' --command \"claude --settings s.json -p 'brief'\"",
            f"orca terminal create --worktree '{folder}' --command \"claude 'x' > {self.worktree}/out.txt\"",
            f"orca terminal create --worktree '{folder}' --command \"claude 'x'; rm {self.worktree}/a\"",
            f"orca worktree rm --worktree '{folder}'",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), DENY)

    def test_a_line_that_changes_where_orca_acts_keeps_the_refusals_its_calls_meet_here(self) -> None:
        """Math or a `${name:=value}` reaches Orca only when the name is already exported, and the hook reads a line
        both ways bash and zsh may, where one reading may leave the call here, so the call is still judged here as
        well as asked about whole, and a refusal it meets stays (reviews of the plan, 2026-12-27)."""
        folder = f"path:{self.worktree}"
        commands = [
            f"(( ORCA_ENVIRONMENT = 1 )); orca worktree rm --worktree '{folder}'",
            f": ${{ORCA_ENVIRONMENT:=laptop}}; orca worktree rm --worktree '{folder}'",
            f"(( $V = 1 )); orca worktree rm --worktree '{folder}'",
            f"(( a[0], ORCA_ENVIRONMENT[1] = 2 )); orca worktree rm --worktree '{folder}'",
            f'X[${{a:-"}}"]=1 ORCA_ENVIRONMENT=laptop; : }}; orca worktree rm --worktree \'{folder}\'',
            f"ORCA_ENVIRONMENT=laptop orca worktree rm --worktree '{folder}'",
        ]
        listing = "(( ORCA_ENVIRONMENT = 1 )); orca terminal list --json"

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), DENY)
        self.assertEqual(self.world.bash(OTHER, listing, self.world.root), ASK)

    def test_trashing_caches_in_another_sessions_folder_passes(self) -> None:
        """Caches that tools make again change nothing a session keeps, so moving them to the Trash is not a use of
        the folder (decision 2026-12-06: "그런건 알아서 하면되는거 아닌가?"); deleting them for good stays judged, since
        that decision answered a dialog about the Trash (review, 2026-12-07)."""
        (self.worktree / "pkg" / "__pycache__").mkdir(parents=True)
        (self.worktree / ".DS_Store").write_text("x", encoding=ENCODING)
        commands = [
            f"trash {self.worktree}/pkg/__pycache__",
            f"gio trash {self.worktree}/pkg/__pycache__ {self.worktree}/.DS_Store",
            f"trash-put -- {self.worktree}/.pytest_cache",
            f"cd {self.worktree} && trash-put -rv pkg/__pycache__",
        ]
        deleting = [f"rm -rf {self.worktree}/pkg/__pycache__", f"cd {self.worktree} && rm -rf pkg/__pycache__"]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), PASS)
        for command in deleting:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), DENY)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)

    def test_removing_anything_besides_caches_is_still_judged(self) -> None:
        """A file the folder keeps, a cache Git tracks, reached through a link or with its deletion already staged
        (review, 2026-12-11), a link named like a cache or one inside a cache followed by `..`, a call that writes more than caches or picks where the Trash is, or one whose paths only the shell's
        expansion decides stays the owner's."""
        kept = self.worktree / "kept" / "__pycache__"
        staged = self.worktree / "staged" / "__pycache__"
        link = self.worktree / "link"
        cache = self.worktree / "pkg" / "__pycache__"

        kept.mkdir(parents=True)
        staged.mkdir(parents=True)
        (kept / "keep.pyc").write_text("x", encoding=ENCODING)
        (staged / "keep.pyc").write_text("x", encoding=ENCODING)
        self.world.git(self.worktree, "add", "kept/__pycache__/keep.pyc", "staged/__pycache__/keep.pyc")
        self.world.git(self.worktree, "commit", "-q", "-m", "Chore: keep two cache files")
        self.world.git(self.worktree, "rm", "-q", "--cached", "staged/__pycache__/keep.pyc")
        (self.worktree / "alias").symlink_to(self.worktree / "kept")
        (self.worktree / "src" / "deep").mkdir(parents=True)
        link.mkdir()
        (link / "__pycache__").symlink_to(self.worktree / "src")
        cache.mkdir(parents=True)
        (cache / "out").symlink_to(self.worktree / "src" / "deep")
        commands = [
            f"rm {self.worktree}/.env",
            f"trash-put {self.worktree}/__pycache__/../src",
            f"trash {self.worktree}/kept/__pycache__",
            f"trash {self.worktree}/alias/__pycache__",
            f"trash {staged}",
            f"trash-put {self.worktree}/link/__pycache__/",
            f"trash-put {cache}/out/..",
            f"trash-put {self.worktree}/__pycache__ > {self.worktree}/out.txt",
            f"gio trash --empty {self.worktree}/__pycache__",
            f"trash-put --trash-dir {self.worktree}/src {self.worktree}/__pycache__",
            f"trash-put --trash-dir={self.worktree}/src {self.worktree}/__pycache__",
            f"cd {self.worktree} && trash-put */__pycache__",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), DENY)

    def test_the_cleanup_tool_is_not_asked_about_a_folder_whose_owner_left(self) -> None:
        """The cleanup tool removes a worktree only once its branch is merged and nothing in it is unsaved or in use, so
        the guard leaves a left folder to its checks; an open session's folder and a task given up stay the guard's
        (decision 2026-12-06)."""
        cleanup = f"python3 {SCRIPTS_DIRECTORY / 'worktree-cleanup.py'}"

        self.world.write(self.worktree, LEFT_FILE, "left behind\n")
        self.assertEqual(self.world.bash(OTHER, f"{cleanup} {self.worktree}", self.world.root), DENY)
        self.world.archive(OWNER)
        for command in (f"{cleanup} {self.worktree}", f"{cleanup} {self.worktree} --check"):
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), PASS)
        self.assertNotEqual(self.world.bash(OTHER, f"{cleanup} {self.worktree} --abandoned", self.world.root), PASS)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)

    def test_reading_jobs_and_the_cleanup_preview_pass_in_an_open_sessions_folder(self) -> None:
        """Listing jobs and the cleanup tool's `--check` only read, while `jobs -x` runs a command and `--` or another
        option may let the tool remove (review, 2026-12-11)."""
        cleanup = f"python3 {SCRIPTS_DIRECTORY / 'worktree-cleanup.py'}"
        reading = ["jobs", "jobs -lp", f"{cleanup} --check {self.worktree}", f"{cleanup} {self.worktree} --check"]
        other = [
            f"jobs -x touch {self.worktree}/a.txt",
            f"{cleanup} -- --check",
            f"{cleanup} --check --abandoned {self.worktree}",
            f"GIT_SSH_COMMAND=sh {cleanup} --check {self.worktree}",
            f"PYTHONPATH=/tmp {cleanup} --check {self.worktree}",
            f"{cleanup} $(cat args) --check",
        ]

        for command in reading:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.worktree), PASS)
        for command in other:
            with self.subTest(command=command):
                self.assertNotEqual(self.world.bash(OTHER, command, self.worktree), PASS)

    def test_a_command_the_guard_cannot_follow_is_refused(self) -> None:
        cases = [
            (f"echo x > {self.worktree}/notes.txt", self.world.root),
            (f"echo x > {self.world.root}/notes.txt", self.world.root),
            ("ls", self.worktree),
        ]

        for command, cwd in cases:
            with self.subTest(command=command):
                result = self.world.run_guard(OTHER, "Bash", {"command": nest(command)}, cwd)
                output = json.loads(result.stdout)["hookSpecificOutput"]

                self.assertEqual(output["permissionDecision"], DENY)
                self.assertIn("ExpansionLimitError", output["permissionDecisionReason"])

    def test_symbolic_links_into_the_folder_are_followed(self) -> None:
        link = self.world.root / "shortcut"

        link.symlink_to(self.worktree, target_is_directory=True)
        self.assertEqual(self.world.decide(OTHER, "Write", {"file_path": str(link / "x.txt")}, self.world.root), DENY)
        self.assertEqual(self.world.bash(OTHER, "echo x > shortcut/x.txt", self.world.root), DENY)

    def test_owner_files_are_never_written_by_tools(self) -> None:
        owner_file = self.world.owner_file(self.worktree)
        gaps_file = owner_file.with_name("claude-owner-gaps.jsonl")
        cases = [
            ("Write", {"file_path": str(owner_file), "content": "{}"}),
            ("Edit", {"file_path": str(owner_file)}),
            ("Write", {"file_path": str(gaps_file), "content": ""}),
            ("Bash", {"command": f"rm {shlex.quote(str(owner_file))}"}),
            ("Bash", {"command": f"echo '{{}}' > {shlex.quote(str(owner_file))}"}),
            ("Bash", {"command": f"mv {shlex.quote(str(owner_file))} /tmp/x"}),
        ]

        for tool, tool_input in cases:
            with self.subTest(tool=tool, tool_input=tool_input):
                self.assertEqual(self.world.decide(OWNER, tool, tool_input, self.world.root), DENY)
                self.assertEqual(self.world.decide(OTHER, tool, tool_input, self.world.root), DENY)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)

    def test_refusal_names_the_owner_and_the_ways_on(self) -> None:
        reason = self.world.reason(OTHER, "Write", {"file_path": str(self.worktree / "x.txt")}, self.world.root)

        self.assertIn(OWNER.title, reason)
        self.assertIn(OWNER.app, reason)
        self.assertIn("hand-over --to", reason)
        self.assertIn("take --from", reason)

    def test_subagents_and_a_resumed_session_count_as_the_owner(self) -> None:
        resumed = type(OWNER)(OWNER.app, "cli-owner-resumed", OWNER.title)
        tool_input = {"file_path": str(self.worktree / "x.txt")}

        self.assertEqual(self.world.decide(resumed, "Write", tool_input, self.world.root), PASS)

    def test_original_checkout_stays_read_only_for_everyone(self) -> None:
        tool_input = {"file_path": str(self.world.original / "README.md")}

        self.assertEqual(self.world.decide(OWNER, "Edit", tool_input, self.world.root), DENY)
        self.assertEqual(self.world.decide(OTHER, "Edit", tool_input, self.world.root), DENY)


class OwnerClaimTest(unittest.TestCase):
    """Worktrees made before owners were recorded, worktrees the app made, and abandoned ones."""

    def setUp(self) -> None:
        self.world = OwnerWorld()
        self.addCleanup(self.world.close)
        self.worktree = self.world.add_worktree("task-b")
        self.write_input = {"file_path": str(self.worktree / "x.txt")}

    def test_first_write_to_a_clean_unowned_folder_claims_it_without_asking(self) -> None:
        self.assertEqual(self.world.decide(OTHER, "Write", self.write_input, self.world.root), PASS)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OTHER.cli)
        self.assertEqual(self.world.read_owner(self.worktree)["method"], "first-write")
        self.assertEqual(self.world.decide(OWNER, "Write", self.write_input, self.world.root), DENY)

    def test_reading_does_not_claim(self) -> None:
        self.assertEqual(self.world.bash(OTHER, f"cat {self.worktree}/README.md", self.world.root), PASS)
        self.assertIsNone(self.world.read_owner(self.worktree))

    def test_first_write_to_a_folder_with_uncommitted_changes_asks_once(self) -> None:
        self.world.write(self.worktree, "left.txt", "left behind\n")
        self.assertEqual(self.world.decide(OTHER, "Write", self.write_input, self.world.root), ASK)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OTHER.cli)
        self.assertEqual(self.world.decide(OTHER, "Write", self.write_input, self.world.root), PASS)

    def test_an_asked_take_stays_noted_until_its_step_after_the_call_takes_the_folder(self) -> None:
        self.world.use_new_processes()
        gaps = self.world.git_directory(self.worktree) / GAPS_FILE_NAME

        self.world.write(self.worktree, "left.txt", "left behind\n")
        before = self.world.run_guard(OTHER, "Write", self.write_input, self.world.root)
        noted = gaps.read_text(encoding=ENCODING)

        self.world.run_guard(OTHER, "Write", self.write_input, self.world.root, POST_TOOL_USE, {})
        remaining = gaps.read_text(encoding=ENCODING) if gaps.exists() else ""

        self.assertEqual(json.loads(before.stdout)["hookSpecificOutput"]["permissionDecision"], ASK)
        self.assertIn(PENDING_TAKE_NOTE, noted)
        self.assertNotIn(PENDING_TAKE_NOTE, remaining)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OTHER.cli)

    def test_an_asked_take_stays_noted_when_its_step_after_the_call_fails(self) -> None:
        gaps = self.world.git_directory(self.worktree) / GAPS_FILE_NAME

        self.world.write(self.worktree, "left.txt", "left behind\n")
        self.world.run_guard(OTHER, "Write", self.write_input, self.world.root)
        self.world.owner_file(self.worktree).write_text("{broken", encoding=ENCODING)
        after = self.world.run_guard(OTHER, "Write", self.write_input, self.world.root, POST_TOOL_USE, {})

        self.assertEqual(after.returncode, 1)
        self.assertIn(PENDING_TAKE_NOTE, gaps.read_text(encoding=ENCODING))

    def test_an_asked_call_is_noted_in_every_folder_it_takes_not_only_the_one_it_asks_about(self) -> None:
        clean = self.world.add_worktree("task-clean")
        command = {"command": f"touch {clean / 'x.txt'} {self.worktree / 'x.txt'}"}

        self.world.write(self.worktree, "left.txt", "left behind\n")
        before = self.world.run_guard(OTHER, "Bash", command, self.world.root)
        noted = [self.world.git_directory(folder) / GAPS_FILE_NAME for folder in (clean, self.worktree)]

        self.assertEqual(json.loads(before.stdout)["hookSpecificOutput"]["permissionDecision"], ASK)
        for gaps in noted:
            with self.subTest(folder=gaps.parent.name):
                self.assertIn(PENDING_TAKE_NOTE, gaps.read_text(encoding=ENCODING))

    def test_a_take_whose_loss_cannot_be_recorded_after_the_call_stays_noted(self) -> None:
        """The owner record stays sound; only recording that another session took the folder first fails."""
        gaps = self.world.git_directory(self.worktree) / GAPS_FILE_NAME

        self.world.write(self.worktree, "left.txt", "left behind\n")
        self.world.run_guard(OTHER, "Write", self.write_input, self.world.root, tool_use_id="call-other")
        self.world.run_guard(THIRD, "Write", self.write_input, self.world.root, tool_use_id="call-third")
        self.world.run_guard(THIRD, "Write", self.write_input, self.world.root, POST_TOOL_USE, {}, "call-third")
        gaps.chmod(0o444)
        self.addCleanup(gaps.chmod, 0o644)
        after = self.world.run_guard(OTHER, "Write", self.write_input, self.world.root, POST_TOOL_USE, {}, "call-other")

        self.assertEqual(after.returncode, 1)
        self.assertEqual(self.world.read_owner_cli(self.worktree), THIRD.cli)
        self.assertIn(PENDING_TAKE_NOTE, gaps.read_text(encoding=ENCODING))
        self.assertIn(OTHER.app, gaps.read_text(encoding=ENCODING))

    def test_a_take_left_noted_after_another_session_won_stops_the_owners_commit_until_shown_once(self) -> None:
        """The note a failed step after the call leaves reaches the owner's real commit, which is refused for the gap
        while its owner record stays sound, and goes ahead once the guard's dialog has shown it."""
        self.world.use_new_processes()
        gaps = self.world.git_directory(self.worktree) / GAPS_FILE_NAME

        self.world.write(self.worktree, LEFT_FILE, "left behind\n")
        self.world.run_guard(OTHER, "Write", self.write_input, self.world.root, tool_use_id="call-other")
        self.world.run_guard(THIRD, "Write", self.write_input, self.world.root, tool_use_id="call-third")
        self.world.run_guard(THIRD, "Write", self.write_input, self.world.root, POST_TOOL_USE, {}, "call-third")
        gaps.chmod(0o444)
        self.world.run_guard(OTHER, "Write", self.write_input, self.world.root, POST_TOOL_USE, {}, "call-other")
        gaps.chmod(0o644)
        refused, decision, accepted = self.commit_through_gap_dialog(THIRD)

        self.assertEqual(refused.returncode, GAPS_EXIT, refused.stdout + refused.stderr)
        self.assertIn(PENDING_TAKE_NOTE, refused.stdout + refused.stderr)
        self.assertEqual(decision, ASK)
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)

    def test_a_declined_take_stays_noted_and_the_next_owners_commit_asks_about_it_once(self) -> None:
        """A call the user declined never ran its step after the call, so its note says it may not have run."""
        self.world.write(self.worktree, LEFT_FILE, "left behind\n")
        declined = self.world.run_guard(OTHER, "Write", self.write_input, self.world.root, tool_use_id="call-other")
        taken = self.world.decide(THIRD, "Write", self.write_input, self.world.root)
        refused, decision, accepted = self.commit_through_gap_dialog(THIRD)

        self.assertEqual(json.loads(declined.stdout)["hookSpecificOutput"]["permissionDecision"], ASK)
        self.assertEqual(taken, ASK)
        self.assertEqual(refused.returncode, GAPS_EXIT, refused.stdout + refused.stderr)
        self.assertIn("one may not have run", refused.stdout + refused.stderr)
        self.assertIn(PENDING_TAKE_NOTE, refused.stdout + refused.stderr)
        self.assertEqual(decision, ASK)
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)

    def commit_through_gap_dialog(
        self, session: Session
    ) -> tuple[subprocess.CompletedProcess[str], str, subprocess.CompletedProcess[str]]:
        """The owner's commit, the guard's dialog for --accept-gaps, and the commit the dialog lets through."""
        refused = self.world.run_commit(session, self.worktree, COMMIT_MESSAGE, LEFT_FILE)
        decision = self.world.bash(session, ACCEPT_GAPS_COMMAND, self.worktree)
        accepted = self.world.run_commit(session, self.worktree, "--accept-gaps", COMMIT_MESSAGE, LEFT_FILE)

        return refused, decision, accepted

    def test_a_folder_whose_changes_git_cannot_list_is_refused_rather_than_asked_about(self) -> None:
        (self.world.git_directory(self.worktree) / "index").write_text("garbage", encoding=ENCODING)
        result = self.world.run_guard(OTHER, "Write", self.write_input, self.world.root)
        output = json.loads(result.stdout)["hookSpecificOutput"]

        self.assertEqual(output["permissionDecision"], DENY)
        self.assertIn("GitReadError", output["permissionDecisionReason"])
        self.assertIsNone(self.world.read_owner(self.worktree))

    def test_declined_claim_leaves_the_folder_unowned(self) -> None:
        self.world.write(self.worktree, "left.txt", "left behind\n")
        result = self.world.run_guard(OTHER, "Write", self.write_input, self.world.root)

        self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"], ASK)
        self.assertIsNone(self.world.read_owner(self.worktree))

    def test_the_session_the_app_made_the_folder_for_claims_it_without_asking(self) -> None:
        self.world.write(self.worktree, "left.txt", "written before the record\n")
        self.world.write_app_record(OTHER, worktreePath=str(self.worktree), cwd=str(self.worktree))
        self.assertEqual(self.world.decide(OTHER, "Write", self.write_input, self.world.root), PASS)
        self.assertEqual(self.world.read_owner(self.worktree)["method"], "app-worktree")

    def test_session_start_in_the_folder_the_app_made_claims_it(self) -> None:
        self.world.use_new_processes()
        self.world.write_app_record(OTHER, worktreePath=str(self.worktree), cwd=str(self.worktree))
        self.world.run_guard(OTHER, "", {}, self.worktree, SESSION_START)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OTHER.cli)

    def test_session_start_elsewhere_claims_nothing(self) -> None:
        self.world.run_guard(OTHER, "", {}, self.worktree, SESSION_START)
        self.assertIsNone(self.world.read_owner(self.worktree))

    def test_enter_worktree_records_its_owner(self) -> None:
        response = {"worktreePath": str(self.worktree), "message": f"Switched to {self.worktree}"}

        self.world.run_guard(OTHER, "EnterWorktree", {"name": "task-b"}, self.worktree, POST_TOOL_USE, response)
        self.assertEqual(self.world.read_owner(self.worktree)["method"], "created")
        self.assertEqual(self.world.read_owner_cli(self.worktree), OTHER.cli)

    def test_a_clean_folder_whose_owner_left_is_taken_without_asking(self) -> None:
        self.world.write_owner(self.worktree, OWNER)
        self.world.archive(OWNER)
        self.assertEqual(self.world.decide(OTHER, "Write", self.write_input, self.world.root), PASS)
        owner = self.world.read_owner(self.worktree)

        self.assertEqual(owner["owner"]["cliSession"], OTHER.cli)
        self.assertEqual(owner["previous"]["appSession"], OWNER.app)
        self.assertEqual(owner["method"], "taken-over")

    def test_a_folder_whose_owner_left_changes_behind_asks(self) -> None:
        self.world.write_owner(self.worktree, OWNER)
        self.world.archive(OWNER)
        self.world.write(self.worktree, "left.txt", "left behind\n")
        self.assertEqual(self.world.decide(OTHER, "Write", self.write_input, self.world.root), ASK)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OTHER.cli)

    def test_xargs_file_commands_claim_free_folders_and_ask_in_changed_ones(self) -> None:
        """A file command `xargs` gives words may change any file in its folder, so it claims a clean free folder and
        asks in a free one with changes, as `rm "$x"` does, and in one whose owner left with changes it asks without
        taking it, as a program that may write there does (review of the code, 2026-12-28)."""
        command = "echo x | xargs rm"
        free = self.world.add_worktree("free")
        changed = self.world.add_worktree("changed")
        left = self.world.add_worktree("left")

        self.world.write(changed, LEFT_FILE, "left behind\n")
        self.world.write_owner(left, OWNER)
        self.world.archive(OWNER)
        self.world.write(left, LEFT_FILE, "left behind\n")
        self.assertEqual(self.world.bash(OTHER, command, free), PASS)
        self.assertEqual(self.world.read_owner_cli(free), OTHER.cli)
        self.assertEqual(self.world.bash(OTHER, command, changed), ASK)
        self.assertEqual(self.world.bash(OTHER, command, left), ASK)
        self.assertEqual(self.world.read_owner_cli(left), OWNER.cli)

    def test_a_program_naming_a_folder_whose_owner_left_changes_asks_without_taking_it(self) -> None:
        command = f"python3 -c \"open('{self.worktree}/x.txt', 'w').write('x')\""
        gaps = self.world.git_directory(self.worktree) / GAPS_FILE_NAME
        write_file = functools.partial(self.world.write, self.worktree, "x.txt", "x")

        self.world.write_owner(self.worktree, OWNER)
        self.world.archive(OWNER)
        self.world.write(self.worktree, LEFT_FILE, "left behind\n")
        self.assertEqual(self.world.bash(OTHER, command, self.world.root, write_file), ASK)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)
        self.assertIn(GUESSED_WRITE_NOTE, gaps.read_text(encoding=ENCODING))
        self.assertNotIn(PENDING_GUESSED_NOTE, gaps.read_text(encoding=ENCODING))

    def test_an_approved_program_that_may_go_on_writing_still_leaves_a_gap(self) -> None:
        """A call in the background or in another terminal may write after its step, so a folder unchanged at that
        step proves nothing about it (review, 2026-12-07)."""
        reading = f"python3 -c \"print(open('{self.worktree}/left.txt').read())\""
        tool_input = {"command": reading}
        gaps = self.world.git_directory(self.worktree) / GAPS_FILE_NAME
        cases = [
            ({"command": f"{reading} &"}, {}),
            ({"command": f"nohup {reading}"}, {}),
            ({"command": f"ssh -fN host cat {self.worktree}/left.txt"}, {}),
            ({"command": f"docker run -d image cat {self.worktree}/left.txt"}, {}),
            ({"command": f"at -f {self.worktree}/left.txt now"}, {}),
            ({**tool_input, "run_in_background": True}, {}),
            (tool_input, {"backgroundTaskId": "task-1"}),
        ]

        self.world.write_owner(self.worktree, OWNER)
        self.world.archive(OWNER)
        self.world.write(self.worktree, LEFT_FILE, "left behind\n")
        for index, (call_input, response) in enumerate(cases):
            with self.subTest(call_input=call_input, response=response):
                call_id = f"{OTHER_CALL}-{index}"
                before = self.world.run_guard(OTHER, "Bash", call_input, self.world.root, tool_use_id=call_id)
                self.world.run_guard(OTHER, "Bash", call_input, self.world.root, POST_TOOL_USE, response, call_id)

                self.assertIn('"ask"', before.stdout)
                self.assertEqual(gaps.read_text(encoding=ENCODING).count(GUESSED_WRITE_NOTE), index + 1)

    def test_an_approved_program_that_changed_nothing_a_commit_takes_leaves_no_gap(self) -> None:
        command = f"python3 -c \"print(open('{self.worktree}/left.txt').read())\""
        gaps = self.world.git_directory(self.worktree) / GAPS_FILE_NAME

        self.world.write_owner(self.worktree, OWNER)
        self.world.archive(OWNER)
        self.world.write(self.worktree, LEFT_FILE, "left behind\n")
        self.assertEqual(self.world.bash(OTHER, command, self.world.root), ASK)
        self.assertNotIn(GUESSED_WRITE_NOTE, gaps.read_text(encoding=ENCODING) if gaps.exists() else "")
        self.assertNotIn(PENDING_GUESSED_NOTE, gaps.read_text(encoding=ENCODING) if gaps.exists() else "")

    def test_a_failed_call_settles_its_note_like_a_finished_one(self) -> None:
        """Claude Code runs PostToolUseFailure, not PostToolUse, after a call that fails (2.1.337)."""
        gaps = self.world.git_directory(self.worktree) / GAPS_FILE_NAME

        self.world.write(self.worktree, LEFT_FILE, "left behind\n")
        before = self.world.run_guard(OTHER, "Write", self.write_input, self.world.root)
        self.world.run_guard(OTHER, "Write", self.write_input, self.world.root, POST_TOOL_USE_FAILURE, {})

        self.assertEqual(json.loads(before.stdout)["hookSpecificOutput"]["permissionDecision"], ASK)
        self.assertNotIn(PENDING_TAKE_NOTE, gaps.read_text(encoding=ENCODING) if gaps.exists() else "")
        self.assertEqual(self.world.read_owner_cli(self.worktree), OTHER.cli)

    def test_a_call_the_transcript_shows_turned_down_is_not_asked_about_at_the_commit(self) -> None:
        """A call whose dialog got no, timed out, or a hook's refusal never ran, and Claude Code records that on its
        result line (2.1.337, transcripts read 2026-12-06)."""
        transcript = self.world.root / "other.jsonl"

        self.world.write(self.worktree, LEFT_FILE, "left behind\n")
        self.world.run_guard(
            OTHER, "Write", self.write_input, self.world.root, tool_use_id=OTHER_CALL, transcript=transcript
        )
        write_result_line(transcript, OTHER_CALL, REJECT)
        self.assertEqual(self.world.decide(THIRD, "Write", self.write_input, self.world.root), ASK)
        committed = self.world.run_commit(THIRD, self.worktree, COMMIT_MESSAGE, LEFT_FILE)

        self.assertEqual(committed.returncode, 0, committed.stdout + committed.stderr)

    def test_a_turned_down_gap_moves_to_the_settled_record_with_its_reason(self) -> None:
        """Once read, the fact stays: a transcript removed later cannot make the gap ask again (review, 2026-12-07)."""
        transcript = self.world.root / "other.jsonl"
        settled = self.world.git_directory(self.worktree) / SETTLED_GAPS_FILE_NAME

        self.world.write(self.worktree, LEFT_FILE, "left behind\n")
        self.world.run_guard(
            OTHER, "Write", self.write_input, self.world.root, tool_use_id=OTHER_CALL, transcript=transcript
        )
        write_result_line(transcript, OTHER_CALL, REJECT)
        self.assertEqual(self.world.decide(THIRD, "Write", self.write_input, self.world.root), ASK)
        self.world.run_commit(THIRD, self.worktree, COMMIT_MESSAGE, LEFT_FILE)
        transcript.unlink()

        gaps = self.world.git_directory(self.worktree) / GAPS_FILE_NAME

        self.assertIn("turned down before it ran", settled.read_text(encoding=ENCODING))
        self.assertNotIn(OTHER_CALL, gaps.read_text(encoding=ENCODING) if gaps.exists() else "")

    def test_an_old_gap_whose_command_reads_again_as_harmless_is_not_asked_about(self) -> None:
        """Gaps noted before today's readers are read again from the transcript: a command that only reads, writes no
        folder, or removes caches Git does not track no longer asks (request of 2026-12-06)."""
        commands = [
            "orca orchestration send --to term_x --body 'see {folder}/a.md'",
            "cat {folder}/" + LEFT_FILE,
            "gio trash {folder}/__pycache__",
            "ls {folder}",
            "git -C {folder} status",
            "git -C {folder} log -1",
            "git -C {folder} diff",
        ]

        for index, command in enumerate(commands):
            with self.subTest(command=command):
                committed = self.commit_over_old_gap(index, command)

                self.assertEqual(committed.returncode, 0, committed.stdout + committed.stderr)

    def test_an_old_gap_whose_command_writes_still_asks(self) -> None:
        commands = [
            "cp {folder}/" + LEFT_FILE + " {folder}/copy.txt",
            "cat {folder}/" + LEFT_FILE + " > {folder}/copy.txt",
            "rm {folder}/.env",
            "python3 build.py",
        ]

        for index, command in enumerate(commands):
            with self.subTest(command=command):
                committed = self.commit_over_old_gap(index, command)

                self.assertEqual(committed.returncode, GAPS_EXIT, committed.stdout + committed.stderr)

    def commit_over_old_gap(self, index: int, command: str) -> subprocess.CompletedProcess[str]:
        """A third session's commit over the gap another session's call left, whose command the transcript records."""
        worktree = self.world.add_worktree(f"task-old-{index}")
        write_input = {"file_path": str(worktree / "x.txt")}
        transcript = self.world.root / "other.jsonl"
        call_id = f"{OTHER_CALL}-{index}"

        self.world.write(worktree, LEFT_FILE, "left behind\n")
        self.world.run_guard(OTHER, "Write", write_input, self.world.root, tool_use_id=call_id, transcript=transcript)
        write_call_line(transcript, call_id, command.format(folder=worktree), self.world.root)
        self.assertEqual(self.world.decide(THIRD, "Write", write_input, self.world.root), ASK)
        return self.world.run_commit(THIRD, worktree, COMMIT_MESSAGE, LEFT_FILE)

    def test_a_call_the_transcript_shows_approved_is_still_asked_about_at_the_commit(self) -> None:
        transcript = self.world.root / "other.jsonl"

        self.world.write(self.worktree, LEFT_FILE, "left behind\n")
        self.world.run_guard(
            OTHER, "Write", self.write_input, self.world.root, tool_use_id=OTHER_CALL, transcript=transcript
        )
        write_result_line(transcript, OTHER_CALL, ACCEPT)
        self.assertEqual(self.world.decide(THIRD, "Write", self.write_input, self.world.root), ASK)
        committed = self.world.run_commit(THIRD, self.worktree, COMMIT_MESSAGE, LEFT_FILE)

        self.assertEqual(committed.returncode, GAPS_EXIT, committed.stdout + committed.stderr)

    def test_reopening_a_tab_whose_session_ended_neither_asks_nor_takes_the_folder(self) -> None:
        """Closing a lost tab and opening it again with the same conversation harms no one (decisions 2026-12-06)."""
        folder = f"path:{self.worktree}"
        command = (
            f"orca terminal close --worktree '{folder}' --all && orca terminal create --worktree '{folder}' "
            f"--keep-open --command \"claude --resume {RESUMED_SESSION} 'go on'\" --json"
        )
        gaps = self.world.git_directory(self.worktree) / GAPS_FILE_NAME

        self.world.write_owner(self.worktree, OWNER)
        self.world.archive(OWNER)
        self.world.write(self.worktree, LEFT_FILE, "left behind\n")
        self.assertEqual(self.world.bash(OTHER, command, self.world.root), PASS)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)
        self.assertFalse(gaps.exists() and gaps.read_text(encoding=ENCODING).strip())

    def test_reopening_the_conversation_that_owned_a_left_folder_neither_asks_nor_takes_it(self) -> None:
        """The tab reopening tool opens the folder's own owner again there, under its own guards, and refuses a
        conversation still running, so another session's reopen is no write of its own; an owner still open or running
        again under a new process, another conversation, words known only when the line runs, other options, a
        variable set on the line, a Python or a copy of the tool elsewhere, and a write beside it keep the folder the
        guard's (follow-up of 2026-12-11; review of the plan, 2026-12-28)."""
        reopen = f"python3 {SCRIPTS_DIRECTORY / 'tab-revive.py'} reopen"
        folder = shlex.quote(str(self.worktree))
        passing = [
            (f"{reopen} {REOPENED.cli} --cwd {folder} --no-bypass --model opus --effort high", self.world.root),
            (f"{reopen} {REOPENED.cli.upper()}", self.worktree),
        ]
        kept = [
            (f"{reopen} {RESUMED_SESSION} --cwd {folder} --no-bypass --model opus --effort high", self.world.root),
            (f"{reopen} {RESUMED_SESSION}", self.worktree),
            (f"{reopen} $(cat id) --cwd {folder}", self.world.root),
            (f"{reopen} {REOPENED.cli} $OPTIONS --cwd {folder}", self.world.root),
            (f"python3 ./tab-revive.py reopen {REOPENED.cli}", self.worktree),
            (f"{reopen} {REOPENED.cli} --bypass", self.worktree),
            (f"{reopen} {REOPENED.cli} --b", self.worktree),
            (f"{reopen} {REOPENED.cli} --cwd=x", self.worktree),
            (f"TAB_REVIVE_STATE_DIR={folder} {reopen} {REOPENED.cli}", self.world.root),
            (f"PYTHONPATH=./lib {reopen} {REOPENED.cli}", self.worktree),
            (f"./bin/{reopen} {REOPENED.cli}", self.worktree),
            (f"sudo -u other {reopen} {REOPENED.cli}", self.worktree),
            (f"{reopen} {REOPENED.cli} > {folder}/{LEFT_FILE}", self.world.root),
        ]

        self.world.write_owner(self.worktree, REOPENED)
        self.world.write_app_record(REOPENED)
        self.world.write(self.worktree, LEFT_FILE, "left behind\n")
        self.assertEqual(self.world.bash(OTHER, passing[1][0], self.worktree), DENY)
        self.world.archive(REOPENED)
        for command, cwd in passing:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, cwd), PASS)
        self.assertEqual(self.world.read_owner_cli(self.worktree), REOPENED.cli)
        self._check_running_owner_stays_refused(passing[1][0])
        for command, cwd in kept:
            with self.subTest(command=command):
                self.assertNotEqual(self.world.bash(OTHER, command, cwd), PASS)

    def _check_running_owner_stays_refused(self, command: str) -> None:
        running = self.world.write_running_session(REOPENED.cli, IDLE_STATE)

        try:
            self.assertNotEqual(self.world.bash(OTHER, command, self.worktree), PASS)
        finally:
            running.unlink(missing_ok=True)

    def test_a_program_naming_a_clean_folder_whose_owner_left_neither_asks_nor_takes_it(self) -> None:
        command = f"python3 -c \"print(open('{self.worktree}/README.md').read())\""

        self.world.write_owner(self.worktree, OWNER)
        self.world.archive(OWNER)
        self.assertEqual(self.world.bash(OTHER, command, self.world.root), PASS)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)

    def test_git_reads_in_a_folder_whose_owner_left_neither_ask_nor_take_it(self) -> None:
        self.world.write_owner(self.worktree, OWNER)
        self.world.archive(OWNER)
        self.world.write(self.worktree, LEFT_FILE, "left behind\n")
        reads = [
            "git cherry -v main",
            "git for-each-ref refs/heads",
            "git show-ref --heads",
            "git name-rev HEAD",
            "git config --get-regexp remote",
            "git config --list",
            "git config get user.name",
            "git clean -n",
            "git stash list",
            "git apply --stat patch.diff",
        ]

        for command in reads:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.worktree), PASS)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)

    def test_reflog_lists_read_and_its_other_actions_write(self) -> None:
        """`git reflog` with no action, a reading action, or only options and their numbers shows the log; any other
        first word may expire, delete, drop, or write entries, and a git from elsewhere, a variable set on the line, or
        an option that places Git's programs may run anything (follow-up of 2026-12-06; reviews of the plan and the
        code, 2026-12-28)."""
        reads = [
            "git reflog",
            "git reflog -n 5",
            "git reflog -12 --date=iso",
            "git reflog show HEAD",
            "git reflog list",
            "git reflog exists refs/heads/main",
        ]
        writes = [
            "git reflog expire --expire=now --all",
            "git reflog delete HEAD@{1}",
            "git reflog drop main",
            "git reflog write main HEAD HEAD x",
            "git reflog HEAD",
            "git -c core.pager=x reflog",
            "git reflog $ACTION",
            "git reflog show $X",
            "printf 'expire\\n' | xargs git reflog",
            "./git reflog",
            "git --exec-path=./x reflog",
            "PAGE=x git --config-env=core.pager=PAGE reflog",
            "export GIT_PAGER=x; git reflog",
            "GIT_EXEC_PATH=./x git reflog",
            "hash -p ./g git; git reflog",
            "git -c color.ui=$X -c color.ui=never reflog",
        ]

        self.world.write_owner(self.worktree, OWNER)
        for command in reads:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.worktree), PASS)
        for command in writes:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.worktree), DENY)

    def test_git_config_writes_still_count_as_writes(self) -> None:
        self.world.write_owner(self.worktree, OWNER)
        writes = (
            "git config user.name x",
            "git config set user.name x",
            "git config --unset user.name",
            "git config --show-scope user.name example",
            "git config core.pager -R",
            "git config edit",
            "git config --file --list user.name example",
            "git clean -fd",
            "git clean -n -i",
            "git apply --stat --apply patch.diff",
        )

        for command in writes:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.worktree), DENY)

    def test_the_owner_a_record_names_by_the_start_of_its_id_writes_in_its_folder(self) -> None:
        """A record written before 2026-12-14 may hold only the first characters of the owner's id; the owner still
        writes there (2026-12-14: such a record stopped the owner's cleanup of its own folder)."""
        command = f"touch {self.worktree}/a.txt"

        self.world.write_transcript(WHOLE_ID_SESSION.cli)
        self.world.write_owner(self.worktree, Session(None, WHOLE_ID_SESSION.cli[:8], ""))
        self.assertEqual(self.world.bash(WHOLE_ID_SESSION, command, self.worktree), PASS)
        self.assertEqual(self.world.bash(OTHER, command, self.worktree), DENY)

    def test_a_record_holding_the_start_of_several_ids_names_no_owner(self) -> None:
        start = WHOLE_ID_SESSION.cli[:8]
        sessions = (WHOLE_ID_SESSION, Session(None, make_twin_session_id(start), ""))
        command = f"touch {self.worktree}/a.txt"

        for session in sessions:
            self.world.write_transcript(session.cli)
        self.world.write_owner(self.worktree, Session(None, start, ""))
        for session in sessions:
            with self.subTest(session=session.cli):
                self.assertEqual(self.world.bash(session, command, self.worktree), DENY)

    def test_a_call_not_known_to_read_or_write_does_not_take_a_clean_folder_whose_owner_left(self) -> None:
        self.world.write_owner(self.worktree, OWNER)
        self.world.archive(OWNER)
        for command in ("python3 tools/gen.py", "git notes add -m x"):
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.worktree), PASS)
                self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)

    def test_a_call_not_known_to_read_or_write_asks_about_changes_left_without_taking(self) -> None:
        self.world.write_owner(self.worktree, OWNER)
        self.world.archive(OWNER)
        self.world.write(self.worktree, LEFT_FILE, "left behind\n")
        self.assertEqual(self.world.bash(OTHER, "python3 tools/gen.py", self.worktree), ASK)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)

    def test_a_known_git_write_takes_a_clean_folder_whose_owner_left(self) -> None:
        self.world.write_owner(self.worktree, OWNER)
        self.world.archive(OWNER)
        self.assertEqual(self.world.bash(OTHER, "git add README.md", self.worktree), PASS)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OTHER.cli)

    def test_a_program_naming_an_unowned_folder_does_not_claim_it(self) -> None:
        self.assertEqual(self.world.bash(OTHER, f"python3 tools/gen.py --out {self.worktree}/x", self.world.root), PASS)
        self.assertIsNone(self.world.read_owner(self.worktree))

    def test_an_owner_whose_state_is_unknown_keeps_the_folder(self) -> None:
        self.world.write_owner(self.worktree, TERMINAL)
        self.assertEqual(self.world.decide(OTHER, "Write", self.write_input, self.world.root), DENY)

    def test_a_terminal_owner_whose_process_ended_has_left(self) -> None:
        self.world.write_owner(self.worktree, TERMINAL, {"pid": 999_999, "started": ended_process_start()})
        self.assertEqual(self.world.decide(OTHER, "Write", self.write_input, self.world.root), PASS)
        self.assertEqual(self.world.read_owner_cli(self.worktree), OTHER.cli)

    def test_four_sessions_in_turn_as_in_the_personal_website_worktree(self) -> None:
        """One worktree, four sessions one after another: each writes only while it is the owner."""
        worktree = self.world.add_worktree_as(OWNER, "pr-workflow")
        write = {"file_path": str(worktree / "page.html")}

        self.assertEqual(self.world.decide(OWNER, "Write", write, self.world.root), PASS)
        self.world.write(worktree, "page.html", "first page\n")
        self.world.git(worktree, "add", "-A")
        self.world.git(worktree, "commit", "-q", "-m", "Feat: first page")
        self.world.archive(OWNER)
        self.assertEqual(self.world.decide(OTHER, "Write", write, self.world.root), PASS)
        self.assertEqual(self.world.decide(THIRD, "Write", write, self.world.root), DENY)
        self.world.write(worktree, "page.html", "a draft the second session left\n")
        self.world.archive(OTHER)
        self.assertEqual(self.world.decide(THIRD, "Write", write, self.world.root), ASK)
        self.assertEqual(self.world.decide(FOURTH, "Write", write, self.world.root), DENY)
        self.assertEqual(self.world.read_owner_cli(worktree), THIRD.cli)

    def test_owner_commands_ask_only_where_the_plan_says(self) -> None:
        folder_owner = FOLDER_OWNER_COMMAND

        self.world.write_owner(self.worktree, OWNER)
        self.assertEqual(self.world.bash(OTHER, f"{folder_owner} take --from {OWNER.app}", self.worktree), ASK)
        self.assertEqual(self.world.bash(OWNER, f"{folder_owner} hand-over --to {OTHER.app}", self.worktree), PASS)
        self.assertEqual(self.world.bash(OTHER, f"{folder_owner} show", self.worktree), PASS)

    def test_adopt_in_a_task_worktree_asks_while_the_owner_is_open(self) -> None:
        adopt = f"{SESSION_WRITES_COMMAND} adopt --from {OWNER.app} README.md"

        self.world.write_owner(self.worktree, OWNER)
        self.assertEqual(self.world.bash(OTHER, adopt, self.worktree), ASK)
        self.world.archive(OWNER)
        self.assertEqual(self.world.bash(OTHER, adopt, self.worktree), PASS)

    def test_a_guard_failure_refuses_the_call_and_leaves_no_gap(self) -> None:
        relative = {"file_path": str(self.worktree.relative_to(self.world.original) / "x.txt")}

        self.world.owner_file(self.worktree).write_text("{broken", encoding=ENCODING)
        for tool_input, cwd in [(self.write_input, self.world.root), (relative, self.world.original)]:
            with self.subTest(cwd=cwd):
                result = self.world.run_guard(OTHER, "Write", tool_input, cwd)
                output = json.loads(result.stdout)["hookSpecificOutput"]

                self.assertEqual(output["permissionDecision"], DENY)
                self.assertIn("OwnerFileError", output["permissionDecisionReason"])
                self.assertIn("worktree-guard-hook", result.stderr)
        self.assertFalse((self.world.git_directory(self.worktree) / GAPS_FILE_NAME).exists())

    def test_worktree_with_the_same_name_after_cleanup_starts_unowned(self) -> None:
        worktree = self.world.add_worktree_as(OWNER, "again")

        self.world.git(self.world.original, "worktree", "remove", str(worktree))
        self.world.git(self.world.original, "branch", "-D", "again")
        self.world.git(self.world.original, "worktree", "add", "-q", "-b", "again", str(worktree), f"origin/{BASE}")
        self.assertIsNone(self.world.read_owner(worktree))



class ReviewedBypassTest(unittest.TestCase):
    """Ways the independent review found past the guard, each refused now, and reads it refused that now pass."""

    def setUp(self) -> None:
        self.world = OwnerWorld()
        self.addCleanup(self.world.close)
        self.worktree = self.world.add_worktree_as(OWNER, "task-a")
        self.folder = shlex.quote(str(self.worktree))

    def test_every_spelling_of_a_takeover_asks(self) -> None:
        commands = [
            (f"{FOLDER_OWNER_COMMAND} take --from={OWNER.app}", self.worktree),
            (f"{FOLDER_OWNER_COMMAND} take {self.folder} --from {OWNER.app}", self.world.root),
            (f"{FOLDER_OWNER_COMMAND} take --from {OWNER.app} {self.folder}", self.world.root),
        ]

        for command, cwd in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, cwd), ASK)

    def test_an_owner_command_still_has_its_writes_judged(self) -> None:
        commands = [
            f"{FOLDER_OWNER_COMMAND} show > {self.folder}/a",
            f"{FOLDER_OWNER_COMMAND} show > {shlex.quote(str(self.world.original))}/README.md",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), DENY)

    def test_a_script_named_like_an_owner_command_is_any_program(self) -> None:
        command = f"python3 {self.world.root}/folder_owner.py take --from {OWNER.app}"

        self.assertEqual(self.world.bash(OTHER, command, self.worktree), DENY)

    def test_readers_that_run_or_write_through_an_option_are_refused(self) -> None:
        commands = [
            f"rg --pre /bin/sh needle {self.folder}/a",
            f"git -C {self.folder} grep -O/bin/sh needle -- a",
            f"codex exec -s read-only -C {self.folder} -o {self.folder}/a review",
            f"rsync --remove-source-files {self.folder}/README.md {self.world.root}/copy/",
            f"GH_PAGER=/bin/sh gh pr view 3 -R {self.folder}",
            f"git -C {self.folder} -ccore.pager=/bin/sh log",
            f"GIT_CONFIG_COUNT=1 git -C {self.folder} log",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), DENY)

    def test_commands_that_hide_where_they_write_are_refused_when_they_name_the_folder(self) -> None:
        git_folder = shlex.quote(str(self.world.git_directory(self.worktree)))
        commands = [
            (f'out={self.folder}/a; echo x > "$out"', self.world.root),
            (f'cd "$(printf {self.folder})"; touch a', self.world.root),
            (f"GIT_WORK_TREE={self.folder} GIT_DIR={git_folder} git reset --hard", self.world.root),
            ("(cd /tmp); touch a", self.worktree),
        ]

        for command, cwd in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, cwd), DENY)

    def test_calls_after_a_cd_the_guard_cannot_follow_are_judged_where_it_may_go(self) -> None:
        """After a `cd` the guard cannot follow, a call runs where that `cd` may go: under the literal part of its
        target, or for one that starts unknown, the folder it ran in. Another session's writes there are refused as
        for a folder the command names, the owner's pass, and a guess never claims a folder."""
        relative = os.path.relpath(self.worktree, self.world.root)
        unowned = self.world.add_worktree("task-c")
        unowned_command = f'cd {os.path.relpath(unowned, self.world.root)} && cd "$(pwd)" && touch a'
        commands = [
            f'cd {relative} && cd "$(pwd)" && echo x > notes.txt',
            f'cd {relative} && cd "$(pwd)" && make',
            f'cd {relative} && cd "$(pwd)" && git reset --hard',
            f'cd "{relative}/$D" && touch a',
            f'cd "$D"; touch {relative}/a',
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), DENY)
                self.assertEqual(self.world.bash(OWNER, command, self.world.root), PASS)
        self.assertEqual(self.world.bash(OTHER, unowned_command, self.world.root), PASS)
        self.assertIsNone(self.world.read_owner(unowned))

    def test_a_guessed_folder_follows_the_line_after_it(self) -> None:
        """A relative `cd`, a subshell, or another arm of an `if` after a `cd` the guard cannot follow moves, keeps,
        or adds to the folders the line most likely runs in."""
        relative = os.path.relpath(self.worktree, self.world.root)
        commands = [
            f'cd "$(pwd)"; cd {relative}; touch a',
            f'cd "$(pwd)"; cd {relative}; make',
            f'cd {relative}; cd "$(pwd)"; (cd /tmp; true); touch a',
            f'if true; then cd {relative}; cd "$(pwd)"; else cd /tmp; fi; touch a',
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), DENY)
                self.assertEqual(self.world.bash(OWNER, command, self.world.root), PASS)

    def test_an_owner_change_in_a_folder_the_line_hides_is_refused(self) -> None:
        """A change of owner needs the exact folder, so it is refused where the line hides it, also in a terminal tab
        that may have moved, but not where the command names the folder by its absolute path."""
        other = self.world.add_worktree_as(OTHER, "task-b")
        unowned = shlex.quote(str(self.world.add_worktree("task-c")))
        take = f"{FOLDER_OWNER_COMMAND} take --from {OWNER.app}"
        adopt = f"{SESSION_WRITES_COMMAND} adopt --from {OWNER.app} README.md"
        tab = {"command": f"{take} .", "tab_id": "2"}
        claim = {"command": f'cd "$D"; {FOLDER_OWNER_COMMAND} claim {unowned}'}

        for command in [f'cd "$(pwd)/../task-a"; {take}', f'cd "$(pwd)/../task-a"; {adopt}']:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, other), DENY)
        self.assertEqual(self.world.decide(OTHER, "mcp__terminal__run_in_terminal", tab, self.worktree), DENY)
        self.assertNotIn(
            "hides the folder it runs in", self.world.run_guard(OTHER, "Bash", claim, self.world.root).stdout
        )
        self.assertEqual(self.world.read_owner_cli(self.worktree), OWNER.cli)

    def test_a_guess_adds_no_second_question(self) -> None:
        """A guess may refuse but never asks, so a command naming a folder by its absolute path asks once, as it does
        without the `cd` before it."""
        left = self.world.add_worktree("task-c")

        self.world.write(left, "dirty.txt", "x")
        plain = self.world.run_guard(OTHER, "Bash", {"command": f"touch {left}/a"}, self.world.root)
        guessed = self.world.run_guard(OTHER, "Bash", {"command": f'cd "$(pwd)"; touch {left}/a'}, self.world.root)

        self.assertEqual(json.loads(plain.stdout)["hookSpecificOutput"]["permissionDecision"], ASK)
        self.assertEqual(json.loads(guessed.stdout), json.loads(plain.stdout))

    def test_paths_another_computer_uses_are_not_this_folder(self) -> None:
        """The words an ssh call runs on another computer, and an scp target there, name that computer's folders, so
        naming this folder in them uses nothing here; on this computer, or with ssh settings, a tag, a machine on the
        way, a search path or `hash` the line sets, a word that may stand for several, or anything else on the line
        that may change what the lookup reads, which may lead the name back here or run another program, they count as
        before (2026-12-16; review of the plan and the code, 2026-12-16 and 2026-12-17)."""
        commands = [
            (f"ssh {OTHER_ALIAS} ls {self.folder}", PASS),
            (f"ssh {OTHER_ALIAS} -p 2222 make -C {self.folder}", PASS),
            (f"scp {self.folder}/README.md {OTHER_ALIAS}:{self.folder}/a", PASS),
            (f"ssh localhost make -C {self.folder}", DENY),
            (f"ssh -o HostName=127.0.0.1 {OTHER_ALIAS} make -C {self.folder}", DENY),
            (f"ssh {OTHER_ALIAS} -F config make -C {self.folder}", DENY),
            (f"ssh -P tag {OTHER_ALIAS} make -C {self.folder}", DENY),
            (f"ssh -J {OTHER_ALIAS} localhost make -C {self.folder}", DENY),
            (f"ssh me@{OTHER_ALIAS} make -C {self.folder}", PASS),
            (f"scp /tmp/a localhost:{self.folder}/a", DENY),
            (f"PATH=/tmp:/usr/bin:/bin ssh -f {OTHER_ALIAS} {self.folder}/README.md", DENY),
            (f"declare -nx REF=PATH && REF=/tmp:/usr/bin:/bin && ssh -f {OTHER_ALIAS} {self.folder}/README.md", DENY),
            (f"hash -p /tmp/ssh ssh; ssh -f {OTHER_ALIAS} {self.folder}/README.md", DENY),
            (f"echo 'HostName 127.0.0.1' >> ~/.ssh/config; ssh {OTHER_ALIAS} ls {self.folder}", DENY),
            (f"ssh {OTHER_ALIAS} {{-v,-o}} HostName=127.0.0.1 rm -rf {self.folder}/README.md", DENY),
            (f"ssh {OTHER_ALIAS} rm -rf {self.folder}/*", DENY),
            (f"cd /tmp && ssh {OTHER_ALIAS} ls {self.folder} | grep x", PASS),
            (f"sudo ssh {OTHER_ALIAS} ls {self.folder}", DENY),
            (f"sudo scp /tmp/a {OTHER_ALIAS}:{self.folder}/a", DENY),
            (f"doas rsync -a /tmp/x/ {OTHER_ALIAS}:{self.folder}/a", DENY),
        ]

        write_fake_ssh(self.world.root / "bin")
        for command, expected in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), expected)

    def test_file_commands_given_words_by_xargs_use_the_folder_they_run_in(self) -> None:
        """A file command `xargs` adds words to may change any file in the folder it runs in, so after a `cd` into
        another session's worktree it is refused there, also after a relative one, while one in this session's own
        folder passes (reviews of the plan and the code, 2026-12-28)."""
        folder = shlex.quote(str(self.folder))
        name = shlex.quote(self.worktree.name)
        parent = self.worktree.parent

        self.assertEqual(self.world.bash(OTHER, f"cd {folder} && echo x | xargs rm", self.world.root), DENY)
        self.assertEqual(self.world.bash(OTHER, f"cd {name} && echo x | xargs rm", parent), DENY)
        self.assertEqual(self.world.bash(OTHER, f"cd {folder} && echo x | xargs cat", self.world.root), PASS)
        self.assertEqual(self.world.bash(OWNER, f"cd {folder} && echo x | xargs rm", self.world.root), PASS)

    def test_calls_the_guard_cannot_read_for_sure_still_use_this_folder(self) -> None:
        """An ssh option that a word known only when the line runs may hold, and an ssh, rsync, or scp from outside the
        system folders, which may be another program under that name, keep naming this folder a use of it (review of
        the plan v2, 2026-12-16)."""
        commands = [
            (f'read opt; ssh {OTHER_ALIAS} "$opt" {self.folder}/log', self.world.root),
            (f"/tmp/ssh -rf {OTHER_ALIAS} {self.folder}", self.world.root),
            (f"/tmp/scp README.md {OTHER_ALIAS}:x", self.worktree),
            (f"/tmp/rsync -rf README.md {OTHER_ALIAS}:x", self.worktree),
        ]

        write_fake_ssh(self.world.root / "bin")
        for command, cwd in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, cwd), DENY)

    def test_removing_a_folder_that_holds_the_worktree_or_its_record_is_refused(self) -> None:
        worktrees = shlex.quote(str(self.world.original / ".claude" / "worktrees"))
        git_folder = shlex.quote(str(self.world.git_directory(self.worktree)))
        commands = [
            f"rm -rf {worktrees}",
            f"rm {worktrees}/*/README.md",
            f"rm -rf {git_folder}",
            f"mv {worktrees} /tmp/elsewhere",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.world.root), DENY)

    def test_a_new_terminal_tab_is_judged_in_its_folder(self) -> None:
        tool_input = {"command": "echo x > a", "cwd": str(self.worktree)}

        self.assertEqual(self.world.decide(OTHER, "mcp__terminal__run_in_terminal", tool_input, self.world.root), DENY)

    def test_help_text_never_reaches_the_hook_output(self) -> None:
        command = f"{FOLDER_OWNER_COMMAND} --help; touch {self.folder}/a"

        self.assertEqual(self.world.bash(OTHER, command, self.world.root), DENY)

    def test_a_call_that_names_its_own_session_is_refused(self) -> None:
        commands = [
            f"CLAUDE_CODE_HOST_SESSION_ID={OWNER.app} {FOLDER_OWNER_COMMAND} hand-over --to {OTHER.app}",
            f"CLAUDE_CODE_SESSION_ID={OWNER.cli} python3 ~/.claude/scripts/claude-commit.py 'Fix: x' README.md",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.worktree), DENY)

    def test_reads_that_were_refused_now_pass(self) -> None:
        commands = [
            "/bin/cat README.md",
            "git branch --show-current",
            "codex exec -s read-only -c model_reasoning_effort=xhigh review",
            "git -c core.quotepath=false status",
        ]

        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.world.bash(OTHER, command, self.worktree), PASS)

    def test_a_worktree_add_naming_an_existing_folder_is_no_creation(self) -> None:
        """Only a folder missing before the call counts as made by it; an existing one follows the claim rules."""
        worktree = self.world.add_worktree("unowned")
        tool_input = {"command": f"true || git worktree add {shlex.quote(str(worktree))}"}

        self.world.write(worktree, "left.txt", "left behind\n")
        before = self.world.run_guard(OTHER, "Bash", tool_input, self.world.original)

        self.world.run_guard(OTHER, "Bash", tool_input, self.world.original, POST_TOOL_USE, {})
        self.assertEqual(json.loads(before.stdout)["hookSpecificOutput"]["permissionDecision"], ASK)
        self.assertNotEqual(self.world.read_owner(worktree)["method"], "created")

    def test_a_write_approved_after_another_session_claimed_the_folder_leaves_a_gap(self) -> None:
        worktree = self.world.add_worktree("unowned")
        write = {"file_path": str(worktree / "x.txt")}

        self.world.write(worktree, "left.txt", "left behind\n")
        first = self.world.run_guard(OTHER, "Write", write, self.world.root)

        self.world.run_guard(THIRD, "Write", write, self.world.root)
        self.world.run_guard(THIRD, "Write", write, self.world.root, POST_TOOL_USE, {})
        self.world.run_guard(OTHER, "Write", write, self.world.root, POST_TOOL_USE, {})
        gaps = (self.world.git_directory(worktree) / "claude-owner-gaps.jsonl").read_text(encoding=ENCODING)

        self.assertEqual(json.loads(first.stdout)["hookSpecificOutput"]["permissionDecision"], ASK)
        self.assertEqual(self.world.read_owner_cli(worktree), THIRD.cli)
        self.assertIn(OTHER.app, gaps)


class GuardFailureTest(unittest.TestCase):
    """Commands the guard once failed on, letting them through unjudged: words longer than a file name may be,
    link loops, and one call judged before and after it ran."""

    def setUp(self) -> None:
        self.world = OwnerWorld()
        self.addCleanup(self.world.close)
        self.worktree = self.world.add_worktree_as(OWNER, "task-c")

    def test_inline_programs_longer_than_a_file_name_neither_fail_nor_leave_gaps(self) -> None:
        programs = [shlex.quote(LONG_NAME_PROGRAM), shlex.quote(LONG_PATH_PROGRAM)]
        runners = ["python3 -c", "node -e", "docker run --rm image bash -e -c"]

        for runner in runners:
            for program in programs:
                with self.subTest(runner=runner, length=len(program)):
                    self.assertEqual(self.world.bash(OWNER, f"{runner} {program}", self.worktree), PASS)
        self.assertFalse((self.world.git_directory(self.worktree) / GAPS_FILE_NAME).exists())

    def test_another_sessions_long_inline_program_that_names_the_folder_is_refused(self) -> None:
        writer = f"open({str(self.worktree / 'notes.txt')!r}, 'w')\n"
        command = f"python3 -c {shlex.quote(LONG_NAME_PROGRAM + writer)}"

        self.assertEqual(self.world.bash(OTHER, command, self.world.root), DENY)

    def test_a_link_loop_neither_fails_nor_hides_a_write(self) -> None:
        loop = self.world.root / "loop"

        (self.world.root / "loop-a").symlink_to(self.world.root / "loop-b")
        (self.world.root / "loop-b").symlink_to(self.world.root / "loop-a")
        loop.symlink_to(self.world.root / "loop-a")
        self.assertEqual(self.world.bash(OWNER, f"touch {loop}/x", self.worktree), PASS)
        self.assertEqual(self.world.bash(OTHER, f"touch {loop}/x {self.worktree}/x", self.world.root), DENY)

    def test_removing_a_name_too_long_for_a_file_does_not_fail(self) -> None:
        self.assertEqual(self.world.bash(OWNER, f"rm -rf {'y' * 300}/z", self.worktree), PASS)

    def test_a_failure_after_a_call_shows_a_hook_error_and_leaves_no_gap(self) -> None:
        self.world.owner_file(self.worktree).write_text("{broken", encoding=ENCODING)
        command = {"command": f"echo x > {self.worktree / 'x.txt'}"}
        result = self.world.run_guard(OTHER, "Bash", command, self.world.root, POST_TOOL_USE, {})

        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("OwnerFileError", result.stderr)
        self.assertFalse((self.world.git_directory(self.worktree) / GAPS_FILE_NAME).exists())


if __name__ == "__main__":
    unittest.main()
