"""A disposable repository with task worktrees, sessions, and app records for the folder-owner tests.

Each session is an app session (`local_…`) with a Claude Code id, or a
terminal session with a Claude Code id only. The app's session records are
written under a home folder of the world's own, so the hooks read them as
they read the real app's, and the sessions' variables never leak in from
the session running the tests.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import signal
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from preloaded_python import PreloadedPython
from steady_clock import SteadyClock
from workflow_world import BASE, ENCODING, SCRIPTS_DIRECTORY, WorkflowWorld, load_script

POLICY = {"mode": "pull-request", "base": BASE, "requiredChecks": ["checks"]}
HOST_SESSION_VARIABLE = "CLAUDE_CODE_HOST_SESSION_ID"
CLI_SESSION_VARIABLE = "CLAUDE_CODE_SESSION_ID"
CONFIG_DIRECTORY_VARIABLE = "CLAUDE_CONFIG_DIR"
INDEX_VARIABLE = "GIT_INDEX_FILE"
RECORDS_PATH = Path("Library") / "Application Support" / "Claude" / "claude-code-sessions"
GUARD_SCRIPT = SCRIPTS_DIRECTORY / "worktree-guard-hook.py"
COMMIT_WRAPPER = SCRIPTS_DIRECTORY / "claude-commit.py"
FOLDER_OWNER_SCRIPT = SCRIPTS_DIRECTORY / "folder_owner.py"
OWNER_FILE_NAME = "claude-owner.json"
GAPS_FILE_NAME = "claude-owner-gaps.jsonl"
PASS = "pass"
DENY = "deny"
ASK = "ask"
PRE_TOOL_USE = "PreToolUse"
POST_TOOL_USE = "PostToolUse"
SESSION_START = "SessionStart"
COMMIT_MESSAGE = "Fix: keep the task's notes in one place\n\n- one\n- two\n- three"
TOOL_USE_ID = "toolu_test_call"
FOLDER_OWNER_COMMAND = f"python3 {FOLDER_OWNER_SCRIPT}"
SESSION_WRITES_COMMAND = f"python3 {SCRIPTS_DIRECTORY / 'session_writes.py'}"
NOT_OWNER_EXIT = 12
GAPS_EXIT = 13
PS_START = "Thu Jan  1 00:00:00 1970"
BOOT_ID_FILE = Path("/proc/sys/kernel/random/boot_id")
ORCA_HANDLE_VARIABLE = "ORCA_TERMINAL_HANDLE"
TERMINALS_FILE_NAME = "orca-terminals.json"
STARTER_LINE = "[STARTED BY SESSION {session}]"
FAKE_ORCA = '''#!/usr/bin/env python3
"""Orca's terminal list for the tests: the rows in the world's file, or those of one workspace, named by a path: selector
or, as current, by the folder Orca runs in, which Orca 1.4.283 reports as selector_not_found outside any workspace."""
import json
import os
import sys
from pathlib import Path

world = Path(__file__).resolve().parent.parent
rows_file = world / "orca-terminals.json"
hosts_file = world / "orca-hosts.json"
paths_file = world / "orca-paths.json"
unread_file = world / "orca-unread.json"
show_codes_file = world / "orca-show-codes.json"
agents_file = world / "orca-agents.json"
arguments = sys.argv[1:]
selector = arguments[arguments.index("--worktree") + 1] if "--worktree" in arguments else "path:"
if arguments[:2] == ["worktree", "show"] and (world / "orca-stopped").exists():
    sys.exit(1)
elif arguments[:2] == ["worktree", "show"]:
    hosts = json.loads(hosts_file.read_text(encoding="utf-8")) if hosts_file.exists() else {}
    paths = json.loads(paths_file.read_text(encoding="utf-8")) if paths_file.exists() else {}
    shown = {"hostId": hosts.get(selector, "local"), **({"path": paths[selector]} if selector in paths else {})}
    print(json.dumps({"result": {"worktree": shown}}))
    sys.exit(0)
elif arguments[:2] == ["orchestration", "check"] and "--peek" in arguments:
    handle = arguments[arguments.index("--terminal") + 1]
    unread = json.loads(unread_file.read_text(encoding="utf-8")) if unread_file.exists() else []
    print(json.dumps({"ok": True, "result": {"messages": [{"id": "msg_unread"}] if handle in unread else []}}))
    sys.exit(0)
elif arguments[:2] == ["agent", "list"] and agents_file.exists():
    print(json.dumps({"ok": True, "result": {"agents": json.loads(agents_file.read_text(encoding="utf-8"))}}))
    sys.exit(0)
elif arguments[:2] == ["terminal", "show"] and rows_file.exists():
    handle = arguments[arguments.index("--terminal") + 1]
    rows = [row for row in json.loads(rows_file.read_text(encoding="utf-8"))["terminals"] if row["handle"] == handle]
    codes = json.loads(show_codes_file.read_text(encoding="utf-8")) if show_codes_file.exists() else {}
    code = codes.get(handle, "terminal_handle_stale")
    if rows or not code:
        print(json.dumps({"ok": True, "result": {"terminal": rows[0] if rows else {"handle": handle}}}))
        sys.exit(0)
    print(json.dumps({"ok": False, "error": {"code": code, "message": code}}))
    sys.exit(1)
elif arguments[:2] != ["terminal", "list"] or not rows_file.exists():
    sys.exit(1)
listing = json.loads(rows_file.read_text(encoding="utf-8"))
here = Path(os.getcwd()).resolve()
folders = [Path(row["worktreePath"]) for row in listing["terminals"]]
current = next((folder for folder in folders if folder == here or folder in here.parents), None)
if selector == "current" and current is not None:
    folder = str(current)
elif selector.startswith("path:"):
    folder = selector[len("path:"):]
else:
    sys.exit(1)
kept = [row for row in listing["terminals"] if not folder or Path(row["worktreePath"]) == Path(folder).resolve()]
print(json.dumps({"result": {**listing, "terminals": kept}}))
'''
HOSTS_FILE_NAME = "orca-hosts.json"
PATHS_FILE_NAME = "orca-paths.json"
UNREAD_FILE_NAME = "orca-unread.json"
SHOW_CODES_FILE_NAME = "orca-show-codes.json"
AGENTS_FILE_NAME = "orca-agents.json"
STOPPED_ORCA_FILE_NAME = "orca-stopped"
# Programs at work in a terminal run on Python rather than `sleep` or `sh`, since macOS hides the environment, and so
# the terminal handle, of Apple-signed programs such as sleep, sh, zsh, and their copies from `ps -E` while it shows
# Python's (Mac probe, macOS 27.0.1, 2026-12-11).
WORKING_PROGRAM = [sys.executable, "-c", "import time; time.sleep(60)"]
BACKGROUND_PROGRAM = [sys.executable, "-c", "import subprocess; subprocess.run(['sleep', '60'])"]
IDLE_SHELL = ["sh"]
SHELL_PROBE_VARIABLE = "OWNER_WORLD_SHELL_PROBE"
integration_commands = load_script("integration_commands")
SHELL_PROBE_SCRIPT = "echo started; read line"
RUNNING_SESSIONS_FOLDER = "sessions"


@functools.cache
def shows_shell_handles() -> bool:
    """Whether the guard can read an idle shell's terminal handle on this computer: macOS 27.0.1 hides the environment
    of Apple-signed programs such as sh from `ps -E` (Mac probe, 2026-12-11) while GitHub's macOS runners show it, so
    the computer running the tests is asked rather than guessed from its system. The shell says it started before it is
    read, since before that the process still holds this one's environment."""
    marker = str(os.getpid())
    environment = {**os.environ, SHELL_PROBE_VARIABLE: marker}
    shell = subprocess.Popen(
        ["sh", "-c", SHELL_PROBE_SCRIPT], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=environment
    )

    try:
        shell.stdout.readline()
        return integration_commands.read_process_variable(SHELL_PROBE_VARIABLE).get(shell.pid) == marker
    finally:
        shell.kill()
        shell.wait()


def terminal_row(
    handle: str,
    folder: Path,
    agent: str | None = None,
    tab: str | None = None,
    orphaned: bool = False,
    connected: bool = True,
    host: str = "local",
) -> dict[str, Any]:
    """A terminal as `orca terminal list --json` shows it; an orphaned one has lost its pane while its process runs."""
    return {
        "handle": handle,
        "title": handle,
        "worktreePath": str(folder.resolve()),
        "connected": connected,
        "orphaned": orphaned,
        "agentIdentity": agent,
        "tabId": f"pty:{handle}" if orphaned else tab or f"tab-{handle}",
        "leafId": f"leaf-{handle}",
        "executionHostId": host,
    }


def agent_row(terminal: dict[str, Any], state: str, main_state: str) -> dict[str, Any]:
    """An agent as `orca agent list --json` shows it in the terminal's pane: its state with the subagents it runs, and
    its own turn's (Orca 1.4.323, 2026-12-29)."""
    return {
        "paneKey": f"{terminal['tabId']}:{terminal['leafId']}",
        "agent": "claude",
        "state": state,
        "mainAgentState": main_state,
    }


@contextlib.contextmanager
def working_process(argv: list[str], folder: Path, handle: str | None = None) -> Iterator[subprocess.Popen[bytes]]:
    """A program working in the folder for the length of the block, as a dev server, a session, or a shell would; with
    a handle, it runs in that Orca terminal, as every program a terminal starts holds its handle."""
    with _run_working_process(argv, folder, handle, subprocess.DEVNULL) as process:
        yield process


@contextlib.contextmanager
def started_working_process(
    argv: list[str], folder: Path, handle: str | None = None
) -> Iterator[subprocess.Popen[bytes]]:
    """A working program that writes a line once what it starts runs, as a shell whose child says so: the block begins
    after that line, so the guard never reads the shell before its child exists (review, 2026-12-14)."""
    with _run_working_process(argv, folder, handle, subprocess.PIPE) as process:
        process.stdout.readline()
        yield process


@contextlib.contextmanager
def _run_working_process(
    argv: list[str], folder: Path, handle: str | None, output: int
) -> Iterator[subprocess.Popen[bytes]]:
    """The program runs in a process group of its own, so ending the group at the end of the block also ends what it
    started, such as a shell's child, which killing the program alone would leave running (review, 2026-12-14). macOS
    answers a group whose programs have all ended with a permission error rather than "no such process" (Mac run,
    2026-12-14), so both mean nothing is left to end."""
    environment = {name: value for name, value in os.environ.items() if name != ORCA_HANDLE_VARIABLE}

    if handle is not None:
        environment[ORCA_HANDLE_VARIABLE] = handle
    process = subprocess.Popen(
        argv,
        cwd=folder,
        env=environment,
        stdin=subprocess.PIPE,
        stdout=output,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    try:
        yield process
    finally:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        for stream in (process.stdin, process.stdout):
            if stream is not None:
                stream.close()


def ended_process_start() -> str:
    """A start in the form this computer's owner checks read, for a process id that no longer runs: Linux reads boot
    ticks from /proc, macOS reads `ps`."""
    if sys.platform.startswith("linux"):
        return f"linux-boot-ticks:{BOOT_ID_FILE.read_text(encoding=ENCODING).strip()}:1"
    else:
        return PS_START


@dataclass(frozen=True)
class Session:
    """A Claude session: `app` is its desktop-app id, None for a session run in a terminal."""

    app: str | None
    cli: str
    title: str


# The guards read the process table every test process on this computer shares, for a program that resumes a
# conversation, and the check runs parts of one test file at once (#257), so each test process names its sessions
# apart: a program one part started to resume OTHER made another part's top session ask before closing a tab
# (GitHub check, 2026-12-30).
_RUN_MARK = uuid.uuid4().hex[:8]
OWNER = Session("local_owner0001", f"cli-owner-0001-{_RUN_MARK}", "주인 세션")
OTHER = Session("local_other0002", f"cli-other-0002-{_RUN_MARK}", "다른 세션")
THIRD = Session("local_third0003", f"cli-third-0003-{_RUN_MARK}", "세 번째 세션")
FOURTH = Session("local_fourth004", f"cli-fourth-004-{_RUN_MARK}", "네 번째 세션")
TERMINAL = Session(None, f"cli-terminal-0005-{_RUN_MARK}", "")
# A terminal session whose id has the shape of Claude Code's, which a handover may name by its first characters; the
# rest of the id is this process's own, as the sessions above are.
WHOLE_ID_SESSION = Session(None, f"5e1c0a9b{str(uuid.uuid4())[8:]}", "")
TRANSCRIPT_FOLDER = Path("projects") / "world"
CALL_TRANSCRIPTS_FOLDER = "call-transcripts"
BACKGROUND_START = {"stdout": "", "stderr": "", "interrupted": False, "backgroundTaskId": "b1"}
HOOK_REFUSAL = {"decision": "reject", "source": "hook", "reasonType": "hook", "reasonCode": "hook:PreToolUse"}
USER_REFUSAL = {"decision": "reject", "source": "user_abort", "reasonCode": "unknown"}
CALL_RAN = {"decision": "accept", "source": "config", "reasonCode": "rule"}
UNKNOWN_ID_START = "0f0f0f0f"


def brief_entry(first_line: str) -> str:
    """A transcript line holding a brief whose first line is this one, or a brief without a starter line."""
    text = f"{first_line}\nbrief" if first_line else "brief"

    return json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n"


def write_transcript(config_directory: Path, session_id: str, text: str = "") -> None:
    """A transcript holding `text`, empty by default, as Claude Code keeps one for each conversation on this computer."""
    path = config_directory / TRANSCRIPT_FOLDER / f"{session_id}.jsonl"

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding=ENCODING)


def write_result_line(transcript: Path, call_id: str, decision: dict[str, str]) -> None:
    """The line Claude Code writes for a call's result, with how its permission step ended."""
    entry = {
        "type": "user",
        "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call_id, "content": ""}]},
        "permissionDecision": decision,
    }

    with transcript.open("a", encoding=ENCODING) as stream:
        stream.write(json.dumps(entry) + "\n")


def make_twin_session_id(start: str) -> str:
    """A whole id that begins with `start`, another session's first eight characters, so the two share that start."""
    return f"{start}-0000-4000-8000-000000000000"


class OwnerWorld:
    """A pull-request repository with its original checkout, a home folder holding app records, and helpers."""

    def __init__(self) -> None:
        self.world = WorkflowWorld(POLICY)
        self.root = self.world.root
        self.original = self.world.original
        self.home = self.root / "home"
        self.config_directory = self.root / "claude"
        self.config_directory.mkdir()
        (self.home / RECORDS_PATH / "group" / "folder").mkdir(parents=True)
        for session in (OWNER, OTHER, THIRD, FOURTH):
            self.write_app_record(session)
        self.bin = self.root / "orca-bin"
        self.bin.mkdir()
        (self.bin / "orca").write_text(FAKE_ORCA, encoding=ENCODING)
        (self.bin / "orca").chmod(0o755)
        self.terminal_handle: str | None = None
        self.show_terminals([])
        self.clock = SteadyClock()
        self.clock.update_environment(self.world.environment)
        self.clock.start()
        self._python = PreloadedPython([GUARD_SCRIPT, COMMIT_WRAPPER, FOLDER_OWNER_SCRIPT])
        self._run_script: Callable[..., subprocess.CompletedProcess[str]] = self._python.run

    def close(self) -> None:
        self._python.close()
        self.clock.stop()
        self.world.close()

    def use_new_processes(self) -> None:
        """Run the guard, the commit wrapper, and folder_owner as new processes from here on, so a test covers the
        scripts' own start."""
        self._run_script = subprocess.run

    def add_worktree(self, name: str) -> Path:
        return self.world.add_worktree(name)

    def git(self, folder: Path, *arguments: str) -> str:
        return self.world.git(folder, *arguments)

    def write(self, folder: Path, name: str, text: str) -> None:
        self.world.write(folder, name, text)

    def git_directory(self, worktree: Path) -> Path:
        return Path(self.git(worktree, "rev-parse", "--absolute-git-dir"))

    def owner_file(self, worktree: Path) -> Path:
        return self.git_directory(worktree) / OWNER_FILE_NAME

    def read_owner(self, worktree: Path) -> dict[str, Any] | None:
        path = self.owner_file(worktree)

        if path.exists():
            return json.loads(path.read_text(encoding=ENCODING))
        else:
            return None

    def read_owner_cli(self, worktree: Path) -> str | None:
        owner = self.read_owner(worktree)

        return owner["owner"]["cliSession"] if owner else None

    def write_owner(self, worktree: Path, session: Session, process: dict[str, Any] | None = None) -> None:
        """An owner record as folder_owner.py writes it, for states the hooks reach only over time."""
        record = {
            "format": 1,
            "owner": {"appSession": session.app, "cliSession": session.cli, "process": process},
            "title": session.title,
            "claimedAt": 1.0,
            "method": "created",
            "previous": None,
        }

        self.owner_file(worktree).write_text(json.dumps(record), encoding=ENCODING)

    def write_app_record(self, session: Session, **fields: Any) -> None:
        if session.app is not None:
            record = {
                "sessionId": session.app,
                "cliSessionId": session.cli,
                "title": session.title,
                "isArchived": False,
                "cwd": str(self.original),
                **fields,
            }
            path = self.home / RECORDS_PATH / "group" / "folder" / f"{session.app}.json"

            path.write_text(json.dumps(record), encoding=ENCODING)

    def archive(self, session: Session) -> None:
        self.write_app_record(session, isArchived=True)

    def show_terminals(self, rows: list[dict[str, Any]], truncated: bool = False) -> None:
        """The terminals the world's Orca lists; a truncated list holds only part of them, as with --limit."""
        listing = {"terminals": rows, "totalCount": len(rows) + int(truncated), "truncated": truncated}

        (self.root / TERMINALS_FILE_NAME).write_text(json.dumps(listing), encoding=ENCODING)

    def show_agents(self, rows: list[dict[str, Any]]) -> None:
        """The agents the world's Orca lists; without them Orca cannot list agents."""
        (self.root / AGENTS_FILE_NAME).write_text(json.dumps(rows), encoding=ENCODING)

    def answer_terminal_show(self, handle: str, code: str) -> None:
        """What `orca terminal show` answers for a handle the list leaves out: an error code, or, when empty, a
        terminal, as one started after the list was read. Without an answer it says no live terminal holds the handle,
        as Orca 1.4.323 does (2026-12-29)."""
        path = self.root / SHOW_CODES_FILE_NAME
        codes = json.loads(path.read_text(encoding=ENCODING)) if path.exists() else {}

        path.write_text(json.dumps({**codes, handle: code}), encoding=ENCODING)

    def leave_unread_message(self, handle: str) -> None:
        """A message Orca holds for the terminal that its agent has not read yet."""
        (self.root / UNREAD_FILE_NAME).write_text(json.dumps([handle]), encoding=ENCODING)

    def show_workspace_host(self, folder: Path, host: str) -> None:
        """The computer that runs the workspace at the folder, as `orca worktree show` reports it."""
        (self.root / HOSTS_FILE_NAME).write_text(json.dumps({f"path:{folder}": host}), encoding=ENCODING)

    def show_workspace_folder(self, selector: str, folder: Path) -> None:
        """The folder of the workspace a selector names, as `orca worktree show` reports it."""
        (self.root / PATHS_FILE_NAME).write_text(json.dumps({selector: str(folder)}), encoding=ENCODING)

    def write_running_session(
        self,
        session_id: str,
        status: str,
        pid: int | None = None,
        pid_domain: str | None = None,
    ) -> Path:
        """The file Claude Code keeps while a process runs the conversation, here the test's own process, which runs as
        long as the test; a file without a start time counts as the same process, and one without a process-id space
        as written here."""
        process = os.getpid() if pid is None else pid
        record = {"pid": process, "sessionId": session_id, "status": status, "kind": "interactive"}

        if pid_domain is not None:
            record["pidDomain"] = pid_domain
        path = self.config_directory / RUNNING_SESSIONS_FOLDER / f"{process}.json"

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record), encoding=ENCODING)
        return path

    def break_orca(self) -> None:
        """Orca can no longer list terminals or show workspaces, as when it is not running."""
        (self.root / TERMINALS_FILE_NAME).unlink()
        (self.root / STOPPED_ORCA_FILE_NAME).touch()

    def write_brief(self, session: Session, starter: Session) -> None:
        """A transcript whose first prompt is a brief that names the session that started this one, and, for a session
        the desktop app keeps, a record that puts it under that one, since an app record that puts it under none says
        it leads on its own."""
        write_transcript(self.config_directory, session.cli, brief_entry(STARTER_LINE.format(session=starter.cli)))
        self.write_app_record(session, spawnedFrom={"sessionId": starter.app or starter.cli})

    def write_transcript(self, session_id: str) -> None:
        write_transcript(self.config_directory, session_id)

    def make_call_transcript(self, session: Session) -> Path:
        """An empty transcript outside the config folder, as Claude Code names one in every hook input, so the guard can
        keep a dialog with its call while no lookup by session id finds it."""
        path = self.root / CALL_TRANSCRIPTS_FOLDER / f"{session.cli}.jsonl"

        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def environment(self, session: Session | None) -> dict[str, str]:
        removed = (HOST_SESSION_VARIABLE, CLI_SESSION_VARIABLE, INDEX_VARIABLE, ORCA_HANDLE_VARIABLE)
        environment = {name: value for name, value in self.world.environment.items() if name not in removed}
        search_path = f"{self.bin}{os.pathsep}{environment.get('PATH', os.defpath)}"

        environment.update({"HOME": str(self.home), CONFIG_DIRECTORY_VARIABLE: str(self.config_directory)})
        environment["PATH"] = search_path
        if self.terminal_handle is not None:
            environment[ORCA_HANDLE_VARIABLE] = self.terminal_handle
        if session is not None:
            environment[CLI_SESSION_VARIABLE] = session.cli
        if session is not None and session.app is not None:
            environment[HOST_SESSION_VARIABLE] = session.app
        return environment

    def run_guard(
        self,
        session: Session,
        tool_name: str,
        tool_input: dict[str, Any],
        cwd: Path,
        event: str = PRE_TOOL_USE,
        tool_response: dict[str, Any] | None = None,
        tool_use_id: str = TOOL_USE_ID,
        transcript: Path | None = None,
        agent_id: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Run the folder guard on a call, in a subagent when `agent_id` names one."""
        payload = {
            "hook_event_name": event,
            "session_id": session.cli,
            "tool_use_id": tool_use_id,
            "tool_name": tool_name,
            "tool_input": tool_input,
            "cwd": str(cwd),
        }

        if tool_response is not None:
            payload["tool_response"] = tool_response
        if agent_id is not None:
            payload["agent_id"] = agent_id
        payload["transcript_path"] = str(transcript if transcript is not None else self.make_call_transcript(session))
        return self._run_script(
            [sys.executable, str(GUARD_SCRIPT)],
            input=json.dumps(payload),
            env=self.environment(session),
            capture_output=True,
            text=True,
            encoding=ENCODING,
            check=False,
        )

    def decide(
        self,
        session: Session,
        tool_name: str,
        tool_input: dict[str, Any],
        cwd: Path,
        run: Callable[[], object] | None = None,
    ) -> str:
        """The guard's PreToolUse decision; a call it lets through runs, doing what `run` does to the files, so its
        PostToolUse step runs too."""
        result = self.run_guard(session, tool_name, tool_input, cwd)
        decision = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] if result.stdout.strip() else PASS

        if result.stderr:
            raise AssertionError(f"the guard wrote to stderr: {result.stderr}")
        elif decision == DENY:
            return decision
        else:
            if run is not None:
                run()
            self.run_guard(session, tool_name, tool_input, cwd, POST_TOOL_USE, {})
            return decision

    def reason(self, session: Session, tool_name: str, tool_input: dict[str, Any], cwd: Path) -> str:
        result = self.run_guard(session, tool_name, tool_input, cwd)

        return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]

    def bash(self, session: Session, command: str, cwd: Path, run: Callable[[], object] | None = None) -> str:
        return self.decide(session, "Bash", {"command": command}, cwd, run)

    def run_commit(
        self, session: Session | None, worktree: Path, *arguments: str
    ) -> subprocess.CompletedProcess[str]:
        return self._run_script(
            [sys.executable, str(COMMIT_WRAPPER), *arguments],
            cwd=worktree,
            env=self.environment(session),
            capture_output=True,
            text=True,
            encoding=ENCODING,
            timeout=120,
            check=False,
        )

    def run_folder_owner(self, session: Session, cwd: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
        return self._run_script(
            [sys.executable, str(FOLDER_OWNER_SCRIPT), *arguments],
            cwd=cwd,
            env=self.environment(session),
            capture_output=True,
            text=True,
            encoding=ENCODING,
            timeout=60,
            check=False,
        )

    def add_worktree_as(self, session: Session, name: str) -> Path:
        """Add a worktree the way a session does, so the guard's step after the command records its owner."""
        path = self.original / ".claude" / "worktrees" / name
        tool_input = {"command": f"git worktree add -q -b {name} {path} origin/{BASE}"}

        self.run_guard(session, "Bash", tool_input, self.original)
        self.git(self.original, "worktree", "add", "-q", "-b", name, str(path), f"origin/{BASE}")
        self.run_guard(session, "Bash", tool_input, self.original, POST_TOOL_USE, {})
        return path
