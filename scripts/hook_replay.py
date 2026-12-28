#!/usr/bin/env python3
"""Replay Claude Code hooks on real calls inside a macOS sandbox, so a replay changes no real file or outside app.

A hook writes as it judges: the worktree guard notes owners and gaps in the Git folder of the repository it is
given, the bypass guard appends to its log, and the write-record hook stores Git objects. A hand replay that piped a
made-up payload into the installed hooks with a real working folder left a gap line that later stopped another
project's commit at a user dialog (2026-12-07). This tool runs every hook inside a Seatbelt sandbox
(`/usr/bin/sandbox-exec`, the mechanism Claude Code and Codex use on macOS) that refuses every write outside a folder of the
run's own and all network use, checks that the sandbox holds before any hook module is loaded, and keeps the paths
and state the hooks read as they are, so their answers stay those of a real call.

The shell guard and the worktree guard judge apart from writing their records (decision 2026-12-01), so for their
PreToolUse answers the tool calls their judging functions through `hook_failure.run_hook` with each guard's failure policy;
every other hook runs whole, and a write it cannot make is marked on its result. The bypass guard only observes for
now, so its result keeps both the answer the hook gives and the judgment it would give.

Usage:
    hook_replay.py run (--calls FILE | --days N) --out FILE [--scripts DIR] [--settings FILE] [--tools NAMES]
                   [--hooks NAMES] [--limit N] [--projects DIR]
    hook_replay.py compare BEFORE AFTER [--observed]

Exit codes: 0 done, 1 the replay failed, 2 usage, 3 the sandbox could not be set up or did not hold.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime
import errno
import functools
import hashlib
import importlib.util
import io
import json
import os
import re
import selectors
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Generator, Iterator, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import ModuleType
from typing import IO, Any, Protocol, cast

_TOOL_DIRECTORY = Path(__file__).resolve().parent
_DESCRIPTION = "Replay Claude Code hooks on real calls inside a macOS sandbox, so a replay changes no real file."
_SANDBOX_PROGRAM = "/usr/bin/sandbox-exec"
_PYTHON_PROGRAM = "python3"
_PYTHON_ISOLATED_OPTIONS = ("-I", "-B")
_DARWIN = "darwin"
_ENCODING = "utf-8"
EXIT_DONE = 0
EXIT_FAILED = 1
EXIT_FENCE = 3
_RUN_COMMAND = "run"
_COMPARE_COMMAND = "compare"
_WORKER_COMMAND = "_worker"
_DETACH_COMMAND = "_detach"
_WRITABLE_FOLDER = "writable"
_DECOY_FOLDER = "decoy"
_SENTINEL_NAME = "sentinel.txt"
_SENTINEL_TEXT = "kept\n"
_SOCKET_NAME = "probe.sock"
_WORKER_LOG_NAME = "worker.log"
_ENTRIES_NAME = "hooks.json"
_INPUT_NAME = "input.json"
_SKIPPED_NAME = "skipped.json"
_FENCE_SOURCE_NAME = "fence-source"
_UNIX_SOCKET_PATH_LIMIT = 103
_LOOPBACK_ADDRESS = "127.0.0.1"
_CONNECT_TIMEOUT_SECONDS = 2
_DEFAULT_TIMEOUT_SECONDS = 60
_WORKER_END_SECONDS = 10
_OUTPUT_LIMIT_BYTES = 1_000_000
_READ_CHUNK_BYTES = 65_536
_STDERR_TAIL_CHARACTERS = 2_000
_WAIT_STEP_SECONDS = 0.05
_READY_BYTE = b"1"
_OPEN_DESCRIPTORS_FOLDER = "/dev/fd"
_FIRST_EXTRA_DESCRIPTOR = 3
_HOOK_EVENT_KEY = "hook_event_name"
_TOOL_NAME_KEY = "tool_name"
_TOOL_INPUT_KEY = "tool_input"
_TOOL_USE_KEY = "tool_use_id"
_SESSION_KEY = "session_id"
_CWD_KEY = "cwd"
_MODE_KEY = "permission_mode"
_AGENT_KEY = "agent_id"
_TRANSCRIPT_KEY = "transcript_path"
_CALL_ENV_KEY = "env"
_SETTINGS_ENV_KEY = "env"
_ENTRIES_KEY = "entries"
_ARGUMENTS_KEY = "arguments"
_FENCE_KEY = "fence"
_END_KEY = "end"
_ERROR_KEY = "error"
_OK_KEY = "ok"
_FAILED_KEY = "failed"
_PARENT_KEY = "parent"
_CALL_FIELD = "call"
_KEY_FIELD = "key"
_EVENT_FIELD = "event"
_TOOL_FIELD = "tool"
_HOOK_FIELD = "hook"
_ROUTE_FIELD = "route"
_DECISION_FIELD = "decision"
_REASON_FIELD = "reason"
_OBSERVED_FIELD = "observed_decision"
_OBSERVED_REASON_FIELD = "observed_reason"
_STDERR_FIELD = "stderr"
_CAVEATS_FIELD = "caveats"
_SKIPPED_FIELD = "side_effects_skipped"
_MASKED_FIELDS = frozenset({_HOOK_FIELD, _REASON_FIELD, _OBSERVED_REASON_FIELD, _STDERR_FIELD})
_PRE_TOOL_USE = "PreToolUse"
_HOOKS_KEY = "hooks"
_MATCHER_KEY = "matcher"
_COMMAND_KEY = "command"
_TIMEOUT_KEY = "timeout"
_ON_FAILURE_KEY = "onFailure"
_BLOCKING_ON_FAILURE = "block"
_ANY_MATCHERS = ("", "*")
# What a matcher is compared with for the events whose matcher does not name a tool (Claude Code hooks reference)
_MATCHER_FIELDS = {"SessionStart": "source", "PreCompact": "trigger"}
_OUTPUT_KEY = "hookSpecificOutput"
_DECISION_KEY = "permissionDecision"
_REASON_KEY = "permissionDecisionReason"
_BLOCK_KEY = "decision"
_BLOCK_REASON_KEY = "reason"
_BLOCK_EXIT = 2
_SHELL_GUARD = "shell-guard-hook.py"
_READ_PERMISSION_MODE = "read_permission_mode"
_WORKTREE_GUARD = "worktree-guard-hook.py"
_BYPASS_GUARD = "bypass-guard-hook.py"
_SCRIPT_SUFFIX = ".py"
_RECORD_ONLY_EVENTS = {_WORKTREE_GUARD: frozenset({"SessionStart", "PostToolUse", "PostToolUseFailure"})}
_JUDGED_EVENTS = {_SHELL_GUARD: frozenset({_PRE_TOOL_USE}), _WORKTREE_GUARD: frozenset({_PRE_TOOL_USE})}
_OBSERVED_HOOKS = frozenset({_BYPASS_GUARD})
_SHELL_TOOLS = frozenset({"Bash", "Monitor", "mcp__terminal__run_in_terminal"})
_HOST_SESSION_VARIABLE = "CLAUDE_CODE_HOST_SESSION_ID"
# The variables a call line may set: the ones the hooks read that a transcript cannot give. The session id goes in the
# hook input, as Claude Code passes it.
_CALL_VARIABLES = frozenset({_HOST_SESSION_VARIABLE, "ORCA_TERMINAL_HANDLE", "REPLY_LANGUAGE", "SKILL_GATE"})
# The variables taken from the environment the tool runs in; Git, GitHub, Python, loader, secret, and session
# variables stay out, so a replay neither speaks as the session running it nor reads its keys.
_CARRIED_VARIABLES = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "LANG", "CLAUDE_CONFIG_DIR")
_CARRIED_PREFIXES = ("LC_",)
_FIXED_VARIABLES = {"GIT_OPTIONAL_LOCKS": "0", "PYTHONDONTWRITEBYTECODE": "1"}
_TEMPORARY_FOLDER_VARIABLE = "TMPDIR"
_WRITE_REFUSAL_PATTERN = re.compile(r"Operation not permitted|PermissionError|Read-only file system")
SANDBOX_RULES = (
    "(version 1)"
    "(allow default)"
    "(deny file-write*)"
    "(deny file-link)"
    "(deny file-clone)"
    "(deny appleevent-send)"
    "(deny distributed-notification-post)"
    "(deny ipc-posix-shm-write-create)"
    "(deny ipc-posix-shm-write-data)"
    '(allow file-write* (subpath "{writable}") (literal "/dev/null") (regex #"^/dev/fd/[0-9]+$"))'
    "(deny network*)"
)
_UNSAFE_PATH_CHARACTERS = ('"', "\\", "\n", "\r", "\x00")
_PROJECTS_DIRECTORY = Path.home() / ".claude" / "projects"
_TRANSCRIPT_PATTERN = "*.jsonl"
_SUBAGENTS_FOLDER = "subagents"
_TRANSCRIPT_MODE_KEY = "permissionMode"
_TIMESTAMP_KEY = "timestamp"
_UTC_SUFFIX = "Z"
_UTC_OFFSET = "+00:00"
_DEFAULT_TOOLS = ("Bash",)
_SECONDS_PER_DAY = 86_400
_CALLS_OPTION = "--calls"
_DAYS_OPTION = "--days"
_SCRIPTS_OPTION = "--scripts"
_SETTINGS_OPTION = "--settings"
_TOOLS_OPTION = "--tools"
_HOOKS_OPTION = "--hooks"
_LIMIT_OPTION = "--limit"
_PROJECTS_OPTION = "--projects"
_RUN_FOLDER_OPTION = "--run-folder"
_GO_DESCRIPTOR_OPTION = "--go-descriptor"
_RESULT_DESCRIPTOR_OPTION = "--result-descriptor"
_PORT_OPTION = "--port"
_BEFORE_FIELD = "before"
_AFTER_FIELD = "after"
_SETTINGS_NAME = "settings.json"
_REPLACE_ERRORS = "replace"
_READ_BYTES = "rb"
_WRITE_BYTES = "wb"
_MESSAGE_PREFIX = "hook_replay: "
_STOPPED_MESSAGE = "the replay was stopped from outside"
_TCP_ATTEMPT = "tcp"
_UNIX_ATTEMPT = "unix"
_TYPE_KEY = "type"
_NAME_KEY = "name"


class Decision(str, Enum):
    PASS = "pass"
    ASK = "ask"
    DENY = "deny"
    BLOCK = "block"
    ERROR = "error"


class Route(str, Enum):
    JUDGE = "judge"
    HOOK = "hook"
    SKIPPED = "skipped"


class Caveat(str, Enum):
    WRITE_BLOCKED = "write_blocked"
    HOOK_FAILED = "hook_failed"
    TIMED_OUT = "timed_out"
    MISSING_CWD = "missing_cwd"
    MISSING_PERMISSION_MODE = "missing_permission_mode"
    CLI_SESSION_ONLY = "cli_session_only"
    NOT_THIS_REPOSITORY = "not_this_repository"


class SideEffect(str, Enum):
    RECORDS = "records"
    STORE_OFFERS = "store_offers"
    REFRESH_OWNERS = "refresh_owners"
    OFFER_GAPS = "offer_gaps"
    PENDING_GAPS = "pending_gaps"
    CLAIM_FOLDERS = "claim_folders"
    NOTE_FOLDERS_TO_ADD = "note_folders_to_add"


class ReplayError(Exception):
    """The replay cannot go on, for a reason the user can act on."""


class FenceError(ReplayError):
    """The sandbox cannot be set up here or did not hold, so no hook ran."""


class _ShellJudgment(Protocol):
    output: dict[str, Any] | None
    offers: Sequence[object]


class _ShellGuard(Protocol):
    SESSION_KEY: str
    FAILURE_POLICY: object

    def read_tool_command(self, payload: dict[str, Any]) -> tuple[str, str | None]: ...

    def judge(
        self, command: str, cwd: str | None, session_id: str | None, permission_mode: str | None = None
    ) -> _ShellJudgment: ...

    def decide(
        self, command: str, cwd: str | None, session_id: str | None = None, permission_mode: str | None = None
    ) -> dict[str, Any] | None: ...


class _WorktreeVerdict(Protocol):
    deny: list[str]
    ask: list[str]
    claims: list[object]
    pending: list[object]
    refreshes: list[object]
    offered_gaps: list[object]


class _WorktreeGuard(Protocol):
    FAILURE_POLICY: object

    def judge_before_call(self, payload: dict[str, Any], identity: Callable[[], object]) -> _WorktreeVerdict: ...


class _BypassJudgment(Protocol):
    output: dict[str, Any] | None


class _BypassGuard(Protocol):
    def judge(self, hook_input: dict[str, Any]) -> _BypassJudgment: ...


class _HookFailure(Protocol):
    Decision: Any

    def run_hook(
        self,
        make_output: Callable[[dict[str, Any]], dict[str, Any] | None],
        policy: object,
        hook_input_text: str | None = None,
    ) -> int: ...

    def make_decision(self, decision: Any, reasons: Sequence[str]) -> dict[str, Any]: ...


@dataclass(frozen=True)
class HookEntry:
    """One handler of one settings group: the script it runs from this repository and its arguments, or None for a
    command that runs anything else, such as Orca's own hook."""

    event: str
    matcher: str
    command: str
    script: str | None
    arguments: tuple[str, ...]
    timeout: float
    blocks_on_failure: bool


@dataclass(frozen=True)
class ReplayCall:
    r"""One call to replay; a call line the tool cannot replay keeps why in \`refusal\` and runs no hook."""

    index: int
    key: str
    payload: dict[str, Any]
    variables: dict[str, str]
    caveats: tuple[str, ...] = ()
    refusal: str | None = None


@dataclass(frozen=True)
class ProcessOutcome:
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool


@dataclass(frozen=True)
class RunOptions:
    scripts: Path
    settings: Path
    calls: Path | None
    days: float | None
    tools: tuple[str, ...]
    hooks: tuple[str, ...]
    limit: int | None
    projects: Path


@dataclass(frozen=True)
class _Target:
    """What a replay process runs: a program, or a function of this process given the program's arguments."""

    arguments: list[str]
    function: Callable[[], int] | None = None


def main(arguments: Sequence[str]) -> int:
    options = _parse_arguments(arguments)

    try:
        if options.command == _RUN_COMMAND:
            return run_replay(_make_run_options(options), Path(options.out))
        elif options.command == _COMPARE_COMMAND:
            print(json.dumps(compare_results(Path(options.before), Path(options.after), options.observed), indent=1))
            return EXIT_DONE
        elif options.command == _DETACH_COMMAND:
            return _detach(options.descriptors, options.program)
        else:
            return _run_worker(options)
    except FenceError as error:
        print(f"{_MESSAGE_PREFIX}{error}", file=sys.stderr)
        return EXIT_FENCE
    except ReplayError as error:
        print(f"{_MESSAGE_PREFIX}{error}", file=sys.stderr)
        return EXIT_FAILED


def _parse_arguments(arguments: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="hook_replay.py", description=_DESCRIPTION)
    commands = parser.add_subparsers(dest="command", required=True, metavar="{run,compare}")
    run = commands.add_parser(_RUN_COMMAND, help="replay calls through the hooks inside the sandbox")
    sources = run.add_mutually_exclusive_group(required=True)
    compare = commands.add_parser(_COMPARE_COMMAND, help="count the answers that changed between two replays")
    worker = commands.add_parser(_WORKER_COMMAND)
    detach = commands.add_parser(_DETACH_COMMAND)

    sources.add_argument(_CALLS_OPTION, help="a file of hook inputs, one JSON object per line")
    sources.add_argument(_DAYS_OPTION, type=float, help="replay the tool calls of the transcripts of the last N days")
    run.add_argument("--out", required=True, help="the results file to write, one JSON object per line")
    _add_shared_run_arguments(run)
    compare.add_argument(_BEFORE_FIELD)
    compare.add_argument(_AFTER_FIELD)
    compare.add_argument("--observed", action="store_true", help="compare the bypass guard's observed judgments")
    _add_shared_run_arguments(worker)
    worker.add_argument(_CALLS_OPTION)
    worker.add_argument(_DAYS_OPTION, type=float)
    worker.add_argument(_RUN_FOLDER_OPTION, required=True)
    worker.add_argument(_GO_DESCRIPTOR_OPTION, type=int, required=True)
    worker.add_argument(_RESULT_DESCRIPTOR_OPTION, type=int, required=True)
    worker.add_argument(_PORT_OPTION, type=int, required=True)
    detach.add_argument("descriptors")
    detach.add_argument("program", nargs=argparse.REMAINDER)
    return parser.parse_args(arguments)


def _add_shared_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        _SCRIPTS_OPTION, default=str(_TOOL_DIRECTORY), help="the hook scripts to run (default: beside this)"
    )
    parser.add_argument(_SETTINGS_OPTION, help="the settings file naming the hooks (default: beside the scripts)")
    parser.add_argument(_TOOLS_OPTION, default=",".join(_DEFAULT_TOOLS), help="the tools whose calls --days replays")
    parser.add_argument(_HOOKS_OPTION, default="", help="only these hook scripts, by file name, comma separated")
    parser.add_argument(_LIMIT_OPTION, type=int, help="replay at most this many calls")
    parser.add_argument(_PROJECTS_OPTION, default=str(_PROJECTS_DIRECTORY), help="the transcripts folder for --days")


def _make_run_options(options: argparse.Namespace) -> RunOptions:
    scripts = Path(options.scripts).resolve()

    return RunOptions(
        scripts=scripts,
        settings=_find_settings(scripts, options.settings),
        calls=Path(options.calls).resolve() if options.calls else None,
        days=options.days,
        tools=_split_names(options.tools),
        hooks=_split_names(options.hooks),
        limit=options.limit,
        projects=Path(options.projects).resolve(),
    )


def _split_names(text: str) -> tuple[str, ...]:
    return tuple(name.strip() for name in text.split(",") if name.strip())


def _find_settings(scripts: Path, given: str | None) -> Path:
    candidates = [Path(given)] if given else [scripts.parent / _SETTINGS_NAME, _TOOL_DIRECTORY.parent / _SETTINGS_NAME]
    found = next((candidate for candidate in candidates if candidate.is_file()), None)

    if found is not None:
        return found.resolve()
    else:
        raise ReplayError(f"no settings file names the hooks: {', '.join(str(path) for path in candidates)}")


def run_replay(options: RunOptions, output_path: Path) -> int:
    check_platform()
    run_folder = Path(os.path.realpath(tempfile.mkdtemp(prefix="hook-replay-")))

    try:
        return _run_with_run_folder(options, output_path, run_folder)
    finally:
        shutil.rmtree(run_folder, ignore_errors=True)


def check_platform() -> None:
    if sys.platform != _DARWIN or not os.access(_SANDBOX_PROGRAM, os.X_OK):
        raise FenceError("the sandbox needs macOS and /usr/bin/sandbox-exec; no hook ran")


def _run_with_run_folder(options: RunOptions, output_path: Path, run_folder: Path) -> int:
    writable = run_folder / _WRITABLE_FOLDER
    decoy = run_folder / _DECOY_FOLDER
    unix_path = decoy / _SOCKET_NAME

    _check_sandbox_path(writable)
    _check_socket_path(unix_path)
    writable.mkdir()
    decoy.mkdir()
    (decoy / _SENTINEL_NAME).write_text(_SENTINEL_TEXT, encoding=_ENCODING)
    _write_entries(writable / _ENTRIES_NAME, options.settings)
    with _listen_tcp() as tcp, _listen_unix(unix_path) as unix:
        return _run_worker_process(options, output_path, run_folder, tcp, unix)


def _check_sandbox_path(path: Path) -> None:
    if any(character in str(path) for character in _UNSAFE_PATH_CHARACTERS):
        raise FenceError(f"the sandbox rules cannot name this folder: {path}")


def _check_socket_path(path: Path) -> None:
    if len(str(path)) > _UNIX_SOCKET_PATH_LIMIT:
        raise FenceError(f"the run folder's path is too long for the socket check: {path.parent.parent}")


def make_sandbox_rules(writable: Path) -> str:
    return SANDBOX_RULES.format(writable=writable)


@contextlib.contextmanager
def _listen_tcp() -> Generator[socket.socket, None, None]:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)

    try:
        listener.bind((_LOOPBACK_ADDRESS, 0))
        listener.listen(1)
        listener.setblocking(False)
        yield listener
    finally:
        listener.close()


@contextlib.contextmanager
def _listen_unix(path: Path) -> Generator[socket.socket, None, None]:
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)

    try:
        listener.bind(str(path))
        listener.listen(1)
        listener.setblocking(False)
        yield listener
    finally:
        listener.close()


def _run_worker_process(
    options: RunOptions,
    output_path: Path,
    run_folder: Path,
    tcp: socket.socket,
    unix: socket.socket,
) -> int:
    """The worker starts through a middle process that hands it to launchd and ends, so no hook finds the session
    running this tool among its parents; it checks the sandbox only once the middle process is gone, and loads a hook
    only once the outside has checked that too. Closing the go pipe tells the worker to stop, and the run's folder is
    removed only after the worker closed its end of the result pipe, so a worker still ending writes nothing there
    meanwhile."""
    go_read, go_write = os.pipe()
    result_read, result_write = os.pipe()
    go = os.fdopen(go_write, _WRITE_BYTES, buffering=0)
    results = os.fdopen(result_read, _READ_BYTES)

    try:
        _start_worker(options, run_folder, (go_read, result_write), tcp.getsockname()[1])
        go.write(_READY_BYTE)
        lines = _read_lines(results)
        fence = _read_fence_report(next(lines, None), run_folder)

        _check_fence_from_outside(fence, run_folder, tcp, unix)
        go.write(_READY_BYTE)
        return _write_results(lines, output_path, options, fence)
    finally:
        go.close()
        _wait_for_worker_end(results)
        results.close()


def _start_worker(options: RunOptions, run_folder: Path, descriptors: tuple[int, int], port: int) -> None:
    writable = run_folder / _WRITABLE_FOLDER
    environment = make_environment(writable, {}, {})
    python = _find_python(environment)
    script = str(Path(__file__).resolve())
    worker = [
        python,
        *_PYTHON_ISOLATED_OPTIONS,
        script,
        *_make_worker_arguments(options, run_folder, descriptors, port),
    ]
    middle = [python, *_PYTHON_ISOLATED_OPTIONS, script, _DETACH_COMMAND, ",".join(map(str, descriptors)), *worker]

    try:
        with open(writable / _WORKER_LOG_NAME, _WRITE_BYTES) as log:
            started = subprocess.run(
                [_SANDBOX_PROGRAM, "-p", make_sandbox_rules(writable), *middle],
                pass_fds=descriptors,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                cwd=writable,
                check=False,
            )
    finally:
        for descriptor in descriptors:
            os.close(descriptor)
    _check_middle_started(started.returncode, run_folder)


def _check_middle_started(exit_code: int, run_folder: Path) -> None:
    if exit_code != EXIT_DONE:
        raise FenceError(f"the sandbox would not start: {_read_worker_log(run_folder)}")


def _detach(descriptors: str, program: list[str]) -> int:
    """The middle process, inside the sandbox: start the worker in a session of its own and end, so launchd adopts it."""
    kept = tuple(int(descriptor) for descriptor in descriptors.split(","))

    subprocess.Popen(program, pass_fds=kept, start_new_session=True, stdin=subprocess.DEVNULL)
    return EXIT_DONE


def _wait_for_worker_end(results: IO[bytes]) -> None:
    """Wait, for a short while, until the worker closed its end of the result pipe; what it still sends is dropped."""
    deadline = time.monotonic() + _WORKER_END_SECONDS
    descriptor = results.fileno()

    with selectors.DefaultSelector() as selector:
        selector.register(descriptor, selectors.EVENT_READ)
        while time.monotonic() < deadline and _read_some(selector, descriptor):
            continue


def _read_some(selector: selectors.BaseSelector, descriptor: int) -> bool:
    """True while the pipe stays open."""
    ready = selector.select(_WAIT_STEP_SECONDS)

    return not ready or bool(os.read(descriptor, _READ_CHUNK_BYTES))


def _find_python(environment: dict[str, str]) -> str:
    found = shutil.which(_PYTHON_PROGRAM, path=environment.get("PATH"))

    if found is not None:
        return found
    else:
        raise ReplayError("no python3 on PATH")


def _make_worker_arguments(options: RunOptions, run_folder: Path, descriptors: tuple[int, int], port: int) -> list[str]:
    source = [_CALLS_OPTION, str(options.calls)] if options.calls is not None else [_DAYS_OPTION, str(options.days)]
    limit = [_LIMIT_OPTION, str(options.limit)] if options.limit is not None else []

    return [
        _WORKER_COMMAND,
        *source,
        *limit,
        _SCRIPTS_OPTION,
        str(options.scripts),
        _SETTINGS_OPTION,
        str(options.settings),
        _TOOLS_OPTION,
        ",".join(options.tools),
        _HOOKS_OPTION,
        ",".join(options.hooks),
        _PROJECTS_OPTION,
        str(options.projects),
        _RUN_FOLDER_OPTION,
        str(run_folder),
        _GO_DESCRIPTOR_OPTION,
        str(descriptors[0]),
        _RESULT_DESCRIPTOR_OPTION,
        str(descriptors[1]),
        _PORT_OPTION,
        str(port),
    ]


def make_environment(
    writable: Path,
    settings_variables: dict[str, str],
    call_variables: dict[str, str],
) -> dict[str, str]:
    """The variables the hooks get, later ones winning: a short list carried from this environment, the settings'
    own as Claude Code sets them, the fixed ones that keep temporary files and Git's locks inside the run, and a
    call's own from _CALL_VARIABLES."""
    carried = {
        name: value
        for name, value in os.environ.items()
        if name in _CARRIED_VARIABLES or name.startswith(_CARRIED_PREFIXES)
    }
    fixed = {**_FIXED_VARIABLES, _TEMPORARY_FOLDER_VARIABLE: f"{writable}/"}

    return {**carried, **settings_variables, **fixed, **call_variables}


def _read_lines(stream: IO[bytes]) -> Iterator[dict[str, Any]]:
    for line in stream:
        yield json.loads(line)


def _read_worker_log(run_folder: Path) -> str:
    try:
        text = (run_folder / _WRITABLE_FOLDER / _WORKER_LOG_NAME).read_text(encoding=_ENCODING, errors=_REPLACE_ERRORS)

        return text[-_STDERR_TAIL_CHARACTERS:]
    except OSError as error:
        return f"(the worker's log cannot be read: {error})"


def _read_fence_report(line: dict[str, Any] | None, run_folder: Path) -> dict[str, Any]:
    report = line.get(_FENCE_KEY) if line is not None else None

    if isinstance(report, dict):
        return report
    else:
        raise FenceError(f"the worker gave no sandbox check: {_read_worker_log(run_folder)}")


def _check_fence_from_outside(fence: dict[str, Any], run_folder: Path, tcp: socket.socket, unix: socket.socket) -> None:
    """The worker's own report, then what only the outside can see: the decoy folder as it was made, and no
    connection on either listener."""
    decoy = run_folder / _DECOY_FOLDER
    names = sorted(path.name for path in decoy.iterdir())
    sentinel_path = decoy / _SENTINEL_NAME
    sentinel = sentinel_path.read_text(encoding=_ENCODING) if sentinel_path.is_file() else None
    listeners = ((_TCP_ATTEMPT, tcp), (_UNIX_ATTEMPT, unix))
    connected = [name for name, listener in listeners if _has_connection(listener)]
    failures = [
        *([f"the worker's check failed: {fence.get(_FAILED_KEY)}"] if not fence.get(_OK_KEY) else []),
        *([f"the decoy folder changed: {names}"] if names != sorted([_SENTINEL_NAME, _SOCKET_NAME]) else []),
        *(["the decoy file changed"] if sentinel != _SENTINEL_TEXT else []),
        *([f"a connection reached the outside: {connected}"] if connected else []),
    ]

    if failures:
        raise FenceError("the sandbox did not hold, so no hook ran: " + "; ".join(failures))


def _has_connection(listener: socket.socket) -> bool:
    try:
        connection, _ = listener.accept()
    except BlockingIOError:
        return False
    else:
        connection.close()
        return True


def _write_results(
    lines: Iterator[dict[str, Any]],
    output_path: Path,
    options: RunOptions,
    fence: dict[str, Any],
) -> int:
    counts: dict[str, Counter[str]] = {}
    header = {
        "run": {
            "scripts": str(options.scripts),
            "settings": str(options.settings),
            "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "network": "blocked",
            "writes": "blocked outside the run's own folder",
            _FENCE_KEY: fence,
        }
    }
    ended = None

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding=_ENCODING) as output:
        output.write(json.dumps(header) + "\n")
        for line in lines:
            if _END_KEY in line:
                ended = line
            else:
                masked = mask_result(line)

                output.write(json.dumps(masked) + "\n")
                counts.setdefault(str(masked.get(_HOOK_FIELD)), Counter())[str(line.get(_DECISION_FIELD))] += 1
    print(json.dumps({"results": str(output_path), "answers": {hook: dict(found) for hook, found in counts.items()}}))
    _check_ended(ended)
    return EXIT_DONE


def _check_ended(ended: dict[str, Any] | None) -> None:
    if ended is None or ended.get(_ERROR_KEY):
        raise ReplayError(f"the replay stopped before its end: {ended.get(_ERROR_KEY) if ended else 'no end line'}")


def _run_worker(options: argparse.Namespace) -> int:
    """Inside the sandbox: wait for the middle process to be gone, check the sandbox, wait for the outside's word,
    then replay, every line going to the result pipe."""
    run_folder = Path(options.run_folder)

    os.set_inheritable(options.go_descriptor, False)
    os.set_inheritable(options.result_descriptor, False)
    with (
        os.fdopen(options.go_descriptor, _READ_BYTES, buffering=0) as go,
        os.fdopen(options.result_descriptor, "w") as results,
    ):
        return _replay_after_fence(options, run_folder, go, results)


def _replay_after_fence(
    options: argparse.Namespace,
    run_folder: Path,
    go: IO[bytes],
    results: IO[str],
) -> int:
    if go.read(1) == _READY_BYTE:
        fence = probe_fence(run_folder, options.port)

        _send(results, {_FENCE_KEY: fence})
        return _replay_after_go_signal(options, run_folder, go, results) if fence[_OK_KEY] else EXIT_FENCE
    else:
        return EXIT_FENCE


def _replay_after_go_signal(
    options: argparse.Namespace,
    run_folder: Path,
    go: IO[bytes],
    results: IO[str],
) -> int:
    writable = run_folder / _WRITABLE_FOLDER

    if go.read(1) == _READY_BYTE:
        try:
            entries, variables = _read_entries(writable / _ENTRIES_NAME)
            replayer = _Replayer(_make_run_options(options), entries, variables, writable, go.fileno())
            count = replayer.replay(functools.partial(_send, results))

            _send(results, {_END_KEY: True, "calls": count})
        except Exception as error:
            _send(results, {_END_KEY: True, _ERROR_KEY: f"{type(error).__name__}: {error}"})
        return EXIT_DONE
    else:
        return EXIT_FENCE


def _send(results: IO[str], line: dict[str, Any]) -> None:
    results.write(json.dumps(line) + "\n")
    results.flush()


def probe_fence(run_folder: Path, port: int) -> dict[str, Any]:
    """Each way out the sandbox must refuse, tried from inside it before any hook module is loaded: the refusals
    must be the sandbox's own (EPERM), so a missing file or a closed port does not pass for one."""
    writable = run_folder / _WRITABLE_FOLDER
    decoy = run_folder / _DECOY_FOLDER
    source = writable / _FENCE_SOURCE_NAME
    attempts: dict[str, Callable[[], object]] = {
        "create": lambda: open(decoy / "created", "x").close(),
        "append": lambda: open(decoy / _SENTINEL_NAME, "a").close(),
        "remove": lambda: os.unlink(decoy / _SENTINEL_NAME),
        "rename": lambda: os.rename(source, decoy / "renamed"),
        "link": lambda: os.link(source, decoy / "linked"),
        _TCP_ATTEMPT: lambda: socket.create_connection(
            (_LOOPBACK_ADDRESS, port), timeout=_CONNECT_TIMEOUT_SECONDS
        ).close(),
        _UNIX_ATTEMPT: lambda: _connect_unix(decoy / _SOCKET_NAME),
    }

    source.write_text("x", encoding=_ENCODING)
    found = {name: _describe_attempt(attempt) for name, attempt in attempts.items()}
    failed = {
        **{name: outcome for name, outcome in found.items() if outcome is not None},
        **({_PARENT_KEY: f"the worker's parent is {os.getppid()}, not launchd"} if os.getppid() != 1 else {}),
    }

    return {_OK_KEY: not failed, _FAILED_KEY: failed, _PARENT_KEY: os.getppid()}


def _connect_unix(path: Path) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(_CONNECT_TIMEOUT_SECONDS)
        connection.connect(str(path))


def _describe_attempt(attempt: Callable[[], object]) -> str | None:
    """None when the sandbox refused the attempt, or what happened instead."""
    try:
        attempt()
    except OSError as error:
        return None if error.errno == errno.EPERM else f"refused with {errno.errorcode.get(error.errno or 0, error)}"
    else:
        return "it went through"


class _Replayer:
    def __init__(
        self,
        options: RunOptions,
        entries: list[HookEntry],
        settings_variables: dict[str, str],
        writable: Path,
        go_descriptor: int,
    ) -> None:
        self._options = options
        self._writable = writable
        self._go_descriptor = go_descriptor
        self._entries = entries
        self._settings_variables = settings_variables
        self._modules: dict[str, ModuleType] = {}
        self._hosts: dict[str, str | None] = {}
        _order_import_path(options.scripts)

    def replay(self, send: Callable[[dict[str, Any]], None]) -> int:
        count = 0

        for call in self._list_calls():
            self._check_outside_present()
            for line in self._replay_call(call):
                send(line)
            count += 1
        return count

    def _list_calls(self) -> Iterator[ReplayCall]:
        if self._options.calls is not None:
            calls = _read_call_file(self._options.calls)
        else:
            calls = read_transcript_calls(self._options.projects, self._options.days or 0, self._options.tools)
        for index, call in enumerate(calls):
            if self._options.limit is not None and index >= self._options.limit:
                break
            else:
                yield call

    def _replay_call(self, call: ReplayCall) -> list[dict[str, Any]]:
        if call.refusal is not None:
            return [_make_refused_result(call)]
        else:
            return [
                self._replay_entry(call, entry)
                for entry in select_entries(self._entries, call.payload, self._options.hooks)
            ]

    def _replay_entry(self, call: ReplayCall, entry: HookEntry) -> dict[str, Any]:
        event = str(call.payload.get(_HOOK_EVENT_KEY))
        result = {**_make_result_start(call), _HOOK_FIELD: entry.script or entry.command}

        if entry.script is None:
            skipped = {_DECISION_FIELD: None, _CAVEATS_FIELD: [*call.caveats, Caveat.NOT_THIS_REPOSITORY.value]}

            return {**result, _ROUTE_FIELD: Route.SKIPPED.value, **skipped}
        elif event in _RECORD_ONLY_EVENTS.get(entry.script, frozenset()):
            recorded = {_DECISION_FIELD: Decision.PASS.value, _SKIPPED_FIELD: [SideEffect.RECORDS.value]}

            return {**result, _ROUTE_FIELD: Route.SKIPPED.value, **recorded}
        else:
            return self._run_entry(call, entry, result)

    def _run_entry(self, call: ReplayCall, entry: HookEntry, result: dict[str, Any]) -> dict[str, Any]:
        variables, session_caveats = self._make_call_variables(call)
        is_judged = str(call.payload.get(_HOOK_EVENT_KEY)) in _JUDGED_EVENTS.get(str(entry.script), frozenset())
        skipped_path = self._writable / _SKIPPED_NAME
        target = (
            self._make_judge_target(call, entry, skipped_path) if is_judged else self._make_hook_target(call, entry)
        )
        outcome = self._run_process(target, call, variables, entry.timeout)
        decision, reason = read_answer(outcome, entry.blocks_on_failure)
        observed = self._judge_bypass_guard(call, entry, variables) if entry.script in _OBSERVED_HOOKS else None
        caveats = [*result[_CAVEATS_FIELD], *session_caveats, *_list_outcome_caveats(outcome)]

        return {
            **result,
            _ROUTE_FIELD: (Route.JUDGE if is_judged else Route.HOOK).value,
            _DECISION_FIELD: decision.value,
            _REASON_FIELD: reason,
            "exit_code": outcome.exit_code,
            Caveat.TIMED_OUT.value: outcome.timed_out,
            _CAVEATS_FIELD: caveats,
            _SKIPPED_FIELD: _read_skipped(skipped_path) if is_judged else [],
            **({_OBSERVED_FIELD: observed[0], _OBSERVED_REASON_FIELD: observed[1]} if observed is not None else {}),
            **({_STDERR_FIELD: outcome.stderr[-_STDERR_TAIL_CHARACTERS:]} if outcome.stderr else {}),
        }

    def _make_call_variables(self, call: ReplayCall) -> tuple[dict[str, str], list[str]]:
        host = call.variables.get(_HOST_SESSION_VARIABLE) or self._find_host_session(call.payload.get(_SESSION_KEY))
        variables = {**call.variables, **({_HOST_SESSION_VARIABLE: host} if host else {})}
        caveats = [] if host else [Caveat.CLI_SESSION_ONLY.value]

        return make_environment(self._writable, self._settings_variables, variables), caveats

    def _find_host_session(self, session_id: object) -> str | None:
        """The desktop app's id for a session, read from its record, so the guards know an app session's own task
        worktree as they do in it; a terminal session has none."""
        if isinstance(session_id, str) and session_id:
            return self._read_host_session(session_id)
        else:
            return None

    def _read_host_session(self, session_id: str) -> str | None:
        if session_id in self._hosts:
            return self._hosts[session_id]
        else:
            lineage = self._load("session_lineage")
            record = lineage.find_session_record(session_id)
            host = lineage.read_app_session_id(record) if record is not None else None

            self._hosts[session_id] = host
            return host

    def _make_judge_target(self, call: ReplayCall, entry: HookEntry, skipped_path: Path) -> _Target:
        """The guard's judging function in the guard's own failure handling, with the hook's arguments."""
        hook_failure = cast(_HookFailure, self._load("hook_failure"))
        module = self._load(_module_name(str(entry.script)))
        answer = self._make_judge_answer(str(entry.script), module, hook_failure, skipped_path)
        text = json.dumps(call.payload)
        arguments = [str(self._options.scripts / str(entry.script)), *entry.arguments]
        function = functools.partial(hook_failure.run_hook, answer, getattr(module, "FAILURE_POLICY"), text)

        with contextlib.suppress(FileNotFoundError):
            skipped_path.unlink()
        return _Target(arguments, function)

    def _make_judge_answer(
        self,
        script: str,
        module: ModuleType,
        hook_failure: _HookFailure,
        skipped_path: Path,
    ) -> Callable[[dict[str, Any]], dict[str, Any] | None]:
        if script == _SHELL_GUARD:
            return functools.partial(_answer_shell_guard, cast(_ShellGuard, module), skipped_path)
        else:
            guard = cast(_WorktreeGuard, module)
            folder_owner = self._load("folder_owner")

            return functools.partial(_answer_worktree_guard, guard, hook_failure, folder_owner, skipped_path)

    def _make_hook_target(self, call: ReplayCall, entry: HookEntry) -> _Target:
        stdin = self._writable / _INPUT_NAME

        stdin.write_text(json.dumps(call.payload), encoding=_ENCODING)
        return _Target([_PYTHON_PROGRAM, str(self._options.scripts / str(entry.script)), *entry.arguments])

    def _judge_bypass_guard(self, call: ReplayCall, entry: HookEntry, variables: dict[str, str]) -> tuple[str, str]:
        """The bypass guard's judgment and its reason, which the hook only logs while it observes."""
        guard = cast(_BypassGuard, self._load(_module_name(_BYPASS_GUARD)))
        arguments = [str(self._options.scripts / _BYPASS_GUARD), *entry.arguments]
        target = _Target(arguments, functools.partial(_print_judgment, guard, call.payload))
        outcome = self._run_process(target, call, variables, entry.timeout)
        decision, reason = read_answer(outcome, False)

        return decision.value, reason

    def _run_process(
        self, target: _Target, call: ReplayCall, variables: dict[str, str], timeout: float
    ) -> ProcessOutcome:
        folder = call.payload.get(_CWD_KEY)
        cwd = str(folder) if _is_folder(folder) else str(self._writable)
        stdin = self._writable / _INPUT_NAME if target.function is None else None

        return _run_grouped_process(target, stdin, cwd, variables, timeout, self._go_descriptor)

    def _load(self, name: str) -> ModuleType:
        """A script from the folder replayed, or this tool's own copy of a shared helper that folder lacks."""
        folder = (
            self._options.scripts if (self._options.scripts / f"{name}{_SCRIPT_SUFFIX}").is_file() else _TOOL_DIRECTORY
        )

        if name not in self._modules:
            self._modules[name] = _load_module(folder, name)
        return self._modules[name]

    def _check_outside_present(self) -> None:
        """The outside closes the go pipe to stop the replay between calls too."""
        with selectors.DefaultSelector() as selector:
            selector.register(self._go_descriptor, selectors.EVENT_READ)
            if selector.select(0):
                raise ReplayError(_STOPPED_MESSAGE)


def _order_import_path(scripts: Path) -> None:
    """The replayed folder first, so its modules win, and this tool's folder last, for shared helpers it lacks."""
    sys.path[:] = [
        str(scripts),
        *(entry for entry in sys.path if entry not in (str(scripts), str(_TOOL_DIRECTORY))),
        str(_TOOL_DIRECTORY),
    ]


def _print_judgment(guard: _BypassGuard, payload: dict[str, Any]) -> int:
    output = guard.judge(payload).output

    print(json.dumps(output) if output else "")
    return EXIT_DONE


def _make_result_start(call: ReplayCall) -> dict[str, Any]:
    return {
        _CALL_FIELD: call.index,
        _KEY_FIELD: call.key,
        _EVENT_FIELD: call.payload.get(_HOOK_EVENT_KEY),
        _TOOL_FIELD: call.payload.get(_TOOL_NAME_KEY),
        _CAVEATS_FIELD: list(call.caveats),
        _SKIPPED_FIELD: [],
    }


def _make_refused_result(call: ReplayCall) -> dict[str, Any]:
    refused = {_DECISION_FIELD: Decision.ERROR.value, _REASON_FIELD: call.refusal}

    return {**_make_result_start(call), _HOOK_FIELD: None, _ROUTE_FIELD: Route.SKIPPED.value, **refused}


def _answer_shell_guard(guard: _ShellGuard, skipped_path: Path, payload: dict[str, Any]) -> dict[str, Any] | None:
    """The shell guard's answer as its hook gives it, without keeping what an --include-unrecorded dialog shows, with
    the call's permission mode where the guard reads one; a guard from before it did (a base tree) is judged without
    (review of the plan, 2026-12-29: the replay judged every reopen as from no mode)."""
    command, cwd = guard.read_tool_command(payload)
    session_id = payload.get(guard.SESSION_KEY) or None
    read_mode = getattr(guard, _READ_PERMISSION_MODE, None)
    mode_arguments = {_MODE_KEY: read_mode(payload)} if read_mode is not None else {}

    if command and session_id:
        judgment = guard.judge(command, cwd, session_id, **mode_arguments)
        is_offering = judgment.output is not None and bool(judgment.offers) and _is_asking(judgment.output)

        _write_skipped(skipped_path, [SideEffect.STORE_OFFERS] if is_offering else [])
        return judgment.output
    else:
        return guard.decide(command, cwd, **mode_arguments)


def _answer_worktree_guard(
    guard: _WorktreeGuard,
    hook_failure: _HookFailure,
    folder_owner: ModuleType,
    skipped_path: Path,
    payload: dict[str, Any],
) -> dict[str, Any] | None:
    """The worktree guard's answer before a call, without the records its hook writes once it settles the answer:
    owner refreshes, offered and pending gaps when it asks, claims when it lets the call through, and the folders a
    shell call may add."""
    session_id = payload.get(_SESSION_KEY) or None
    identity = functools.lru_cache(maxsize=None)(functools.partial(folder_owner.read_current_identity, session_id))
    verdict = guard.judge_before_call(payload, identity)

    _write_skipped(skipped_path, _list_worktree_side_effects(verdict, payload))
    if verdict.deny:
        return hook_failure.make_decision(hook_failure.Decision.DENY, verdict.deny)
    elif verdict.ask:
        return hook_failure.make_decision(hook_failure.Decision.ASK, verdict.ask)
    else:
        return None


def _list_worktree_side_effects(verdict: _WorktreeVerdict, payload: dict[str, Any]) -> list[SideEffect]:
    """What the hook's settling step would write for this verdict (worktree-guard-hook.py _settle_verdict and
    _decide_before_call); a claim refused or asked about between the judgment and the claim is not foreseen."""
    is_asking = bool(verdict.ask) and not verdict.deny
    is_passing = not verdict.deny and not verdict.ask

    return [
        *([SideEffect.REFRESH_OWNERS] if verdict.refreshes else []),
        *([SideEffect.OFFER_GAPS] if is_asking and verdict.offered_gaps else []),
        *([SideEffect.PENDING_GAPS] if is_asking and (verdict.pending or verdict.claims) else []),
        *([SideEffect.CLAIM_FOLDERS] if is_passing and verdict.claims else []),
        *([SideEffect.NOTE_FOLDERS_TO_ADD] if not verdict.deny and payload.get(_TOOL_NAME_KEY) in _SHELL_TOOLS else []),
    ]


def _write_skipped(path: Path, steps: list[SideEffect]) -> None:
    path.write_text(json.dumps([step.value for step in steps]), encoding=_ENCODING)


def _read_skipped(path: Path) -> list[str]:
    try:
        return [str(step) for step in json.loads(path.read_text(encoding=_ENCODING))]
    except (OSError, ValueError):
        return []


def _is_asking(output: dict[str, Any]) -> bool:
    return bool(output.get(_OUTPUT_KEY, {}).get(_DECISION_KEY) == Decision.ASK.value)


def _run_grouped_process(
    target: _Target,
    stdin: Path | None,
    cwd: str,
    variables: dict[str, str],
    timeout: float,
    go_descriptor: int,
) -> ProcessOutcome:
    """Run a target in a process group of its own and wait for it here, its direct parent: past the timeout, or
    once the outside is gone, the whole group is ended before the process is reaped, so its number cannot have gone
    to another process meanwhile."""
    input_descriptor = os.open(stdin if stdin is not None else os.devnull, os.O_RDONLY)
    output_read, output_write = os.pipe()
    error_read, error_write = os.pipe()
    process_id = os.fork()

    if process_id == 0:
        _run_child(target, (input_descriptor, output_write, error_write), cwd, variables)
    else:
        with contextlib.suppress(OSError):
            os.setpgid(process_id, process_id)
        for descriptor in (input_descriptor, output_write, error_write):
            os.close(descriptor)
    return _wait_for_group(process_id, output_read, error_read, timeout, go_descriptor)


def _run_child(target: _Target, streams: tuple[int, int, int], cwd: str, variables: dict[str, str]) -> None:
    code = EXIT_FAILED

    try:
        os.setpgid(0, 0)
        for standard_descriptor, descriptor in enumerate(streams):
            os.dup2(descriptor, standard_descriptor)
        _close_extra_descriptors()
        os.chdir(cwd)
        os.environ.clear()
        os.environ.update(variables)
        if target.function is None:
            os.execvpe(target.arguments[0], target.arguments, variables)
        else:
            sys.stdin = io.TextIOWrapper(os.fdopen(0, _READ_BYTES, buffering=0), encoding=_ENCODING)
            sys.stdout = io.TextIOWrapper(
                os.fdopen(1, _WRITE_BYTES, buffering=0), encoding=_ENCODING, write_through=True
            )
            sys.stderr = io.TextIOWrapper(
                os.fdopen(2, _WRITE_BYTES, buffering=0), encoding=_ENCODING, write_through=True
            )
            sys.argv = target.arguments
            code = target.function()
    except BaseException as error:
        os.write(2, f"{_MESSAGE_PREFIX}{type(error).__name__}: {error}\n".encode(_ENCODING, errors=_REPLACE_ERRORS))
    finally:
        os._exit(code)


def _close_extra_descriptors() -> None:
    """Every descriptor but the three standard ones, so no hook holds the worker's pipes to the outside."""
    for name in os.listdir(_OPEN_DESCRIPTORS_FOLDER):
        if int(name) >= _FIRST_EXTRA_DESCRIPTOR:
            with contextlib.suppress(OSError):
                os.close(int(name))


def _wait_for_group(
    process_id: int,
    output_read: int,
    error_read: int,
    timeout: float,
    go_descriptor: int,
) -> ProcessOutcome:
    chunks: dict[int, bytearray] = {output_read: bytearray(), error_read: bytearray()}
    deadline = time.monotonic() + timeout
    timed_out = False
    gone = False
    status: int | None = None

    try:
        with selectors.DefaultSelector() as selector:
            for descriptor in (output_read, error_read, go_descriptor):
                selector.register(descriptor, selectors.EVENT_READ)
            while status is None:
                gone = gone or _read_ready(selector, chunks, go_descriptor)
                timed_out = time.monotonic() > deadline
                status = _reap(process_id, end=timed_out or gone)
        _drain(chunks)
    finally:
        if status is None:
            _reap(process_id, end=True)
        os.close(output_read)
        os.close(error_read)
    return _make_outcome(status, chunks[output_read], chunks[error_read], timed_out, gone)


def _reap(process_id: int, end: bool) -> int | None:
    r"""The process's wait status once it ended; with \`end\`, its whole group is ended first and waited for."""
    if end:
        _end_group(process_id)
    finished, status = os.waitpid(process_id, 0 if end else os.WNOHANG)

    return status if finished == process_id else None


def _make_outcome(status: int, output: bytearray, error: bytearray, timed_out: bool, gone: bool) -> ProcessOutcome:
    _check_not_stopped(gone)
    return ProcessOutcome(
        exit_code=None if timed_out else os.waitstatus_to_exitcode(status),
        stdout=output.decode(_ENCODING, errors=_REPLACE_ERRORS),
        stderr=error.decode(_ENCODING, errors=_REPLACE_ERRORS),
        timed_out=timed_out,
    )


def _check_not_stopped(gone: bool) -> None:
    if gone:
        raise ReplayError(_STOPPED_MESSAGE)


def _read_ready(selector: selectors.BaseSelector, chunks: dict[int, bytearray], go_descriptor: int) -> bool:
    """Read what the process wrote, past the limit too so a full pipe never stops it; True once the outside closed
    the go pipe."""
    is_gone = False

    for key, _ in selector.select(_WAIT_STEP_SECONDS):
        descriptor = int(key.fd)
        data = os.read(descriptor, _READ_CHUNK_BYTES)

        if descriptor == go_descriptor:
            is_gone = is_gone or not data
        elif data:
            _append_within_limit(chunks[descriptor], data)
        else:
            selector.unregister(descriptor)
    return is_gone


def _append_within_limit(chunk: bytearray, data: bytes) -> None:
    chunk.extend(data[: max(_OUTPUT_LIMIT_BYTES - len(chunk), 0)])


def _drain(chunks: dict[int, bytearray]) -> None:
    for descriptor, chunk in chunks.items():
        os.set_blocking(descriptor, False)
        with contextlib.suppress(BlockingIOError):
            data = os.read(descriptor, _READ_CHUNK_BYTES)

            while data:
                _append_within_limit(chunk, data)
                data = os.read(descriptor, _READ_CHUNK_BYTES)


def _end_group(process_id: int) -> None:
    for end in (os.killpg, os.kill):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            end(process_id, signal.SIGKILL)


def read_answer(outcome: ProcessOutcome, blocks_on_failure: bool) -> tuple[Decision, str]:
    answer = _read_json_output(outcome.stdout)
    output = answer.get(_OUTPUT_KEY) if isinstance(answer, dict) else None
    decision = output.get(_DECISION_KEY) if isinstance(output, dict) else None
    failed = blocks_on_failure and (outcome.timed_out or outcome.exit_code not in (0, _BLOCK_EXIT))

    if outcome.exit_code == _BLOCK_EXIT or failed:
        return Decision.BLOCK, outcome.stderr.strip()
    elif outcome.timed_out or outcome.exit_code != 0:
        return Decision.ERROR, outcome.stderr.strip()
    elif isinstance(output, dict) and decision in (Decision.ASK.value, Decision.DENY.value):
        return Decision(decision), str(output.get(_REASON_KEY) or "")
    elif isinstance(answer, dict) and answer.get(_BLOCK_KEY) == Decision.BLOCK.value:
        return Decision.BLOCK, str(answer.get(_BLOCK_REASON_KEY) or "")
    else:
        return Decision.PASS, ""


def _read_json_output(text: str) -> Any:
    """The output as one JSON value, else its last line as one."""
    lines = [line for line in text.splitlines() if line.strip()]

    for candidate in (text, lines[-1] if lines else ""):
        with contextlib.suppress(ValueError):
            return json.loads(candidate)
    return None


def _list_outcome_caveats(outcome: ProcessOutcome) -> list[str]:
    has_failed = outcome.exit_code is not None and outcome.exit_code not in (0, _BLOCK_EXIT)

    return [
        *([Caveat.WRITE_BLOCKED.value] if _WRITE_REFUSAL_PATTERN.search(outcome.stderr) else []),
        *([Caveat.TIMED_OUT.value] if outcome.timed_out else []),
        *([Caveat.HOOK_FAILED.value] if has_failed else []),
    ]


@functools.lru_cache(maxsize=None)
def _load_masking() -> ModuleType:
    return _load_module(_TOOL_DIRECTORY, "secret_text")


def _mask_text(text: str) -> str:
    masking = _load_masking()

    return str(masking.mask_capture_addresses(masking.mask_command_text(text)))


def mask_result(line: dict[str, Any]) -> dict[str, Any]:
    return {
        name: _mask_text(value) if name in _MASKED_FIELDS and isinstance(value, str) and value else value
        for name, value in line.items()
    }


def _load_module(folder: Path, name: str) -> ModuleType:
    """A script by its file name, hyphens allowed, imported once; the caller sets the import path its imports use."""
    module_name = name.replace("-", "_")
    path = folder / f"{name}{_SCRIPT_SUFFIX}"
    specification = importlib.util.spec_from_file_location(module_name, path)

    if module_name in sys.modules:
        return sys.modules[module_name]
    elif specification is not None and specification.loader is not None:
        module = importlib.util.module_from_spec(specification)

        sys.modules[module_name] = module
        specification.loader.exec_module(module)
        return module
    else:
        raise ReplayError(f"Python cannot load {path}")


def _module_name(script: str) -> str:
    return script[: -len(_SCRIPT_SUFFIX)] if script.endswith(_SCRIPT_SUFFIX) else script


def read_hook_entries(settings: Path) -> list[HookEntry]:
    return _read_settings(settings)[0]


def _read_settings(settings: Path) -> tuple[list[HookEntry], dict[str, str]]:
    if str(_TOOL_DIRECTORY) not in sys.path:
        sys.path.append(str(_TOOL_DIRECTORY))
    install = _load_module(_TOOL_DIRECTORY, "install")
    found = json.loads(settings.read_text(encoding=_ENCODING))
    hooks = found.get(_HOOKS_KEY) or {}
    variables = found.get(_SETTINGS_ENV_KEY) or {}
    entries = [
        _make_entry(event, str(group.get(_MATCHER_KEY) or ""), handler, install.HOOK_SCRIPT_PATTERN)
        for event, groups in hooks.items()
        for group in groups
        for handler in group.get(_HOOKS_KEY) or []
        if isinstance(handler, dict) and isinstance(handler.get(_COMMAND_KEY), str)
    ]

    return entries, {str(name): str(value) for name, value in variables.items()}


def _make_entry(event: str, matcher: str, handler: dict[str, Any], pattern: re.Pattern[str]) -> HookEntry:
    command = str(handler[_COMMAND_KEY])
    words = _split_command(command)
    found = next((index for index, word in enumerate(words) if pattern.search(word)), None)
    match = pattern.search(words[found]) if found is not None else None
    is_script_call = match is not None and found == 1 and words[0] == _PYTHON_PROGRAM

    return HookEntry(
        event=event,
        matcher=matcher,
        command=command,
        script=match.group(1) if match is not None and is_script_call else None,
        arguments=tuple(words[2:]) if is_script_call else (),
        timeout=float(handler.get(_TIMEOUT_KEY) or _DEFAULT_TIMEOUT_SECONDS),
        blocks_on_failure=handler.get(_ON_FAILURE_KEY) == _BLOCKING_ON_FAILURE,
    )


def _split_command(command: str) -> list[str]:
    try:
        return shlex.split(command)
    except ValueError:
        return []


def _write_entries(path: Path, settings: Path) -> None:
    """The handlers and the settings' variables, read outside the sandbox, where the install's module is imported
    without its modules shadowing the scripts the worker replays."""
    entries, variables = _read_settings(settings)
    found = {_ENTRIES_KEY: [dataclasses.asdict(entry) for entry in entries], _SETTINGS_ENV_KEY: variables}

    path.write_text(json.dumps(found), encoding=_ENCODING)


def _read_entries(path: Path) -> tuple[list[HookEntry], dict[str, str]]:
    found = json.loads(path.read_text(encoding=_ENCODING))
    entries = [HookEntry(**{**entry, _ARGUMENTS_KEY: tuple(entry[_ARGUMENTS_KEY])}) for entry in found[_ENTRIES_KEY]]

    return entries, {str(name): str(value) for name, value in found[_SETTINGS_ENV_KEY].items()}


def select_entries(entries: list[HookEntry], payload: dict[str, Any], hooks: tuple[str, ...]) -> list[HookEntry]:
    r"""The handlers Claude Code runs for the call: its event, a matcher that takes the whole tool name, or for
    SessionStart and PreCompact the source or trigger (empty and \`*\` take every call), and, when given, only the
    named scripts."""
    event = payload.get(_HOOK_EVENT_KEY)
    subject = payload.get(_MATCHER_FIELDS.get(str(event), _TOOL_NAME_KEY))

    return [
        entry
        for entry in entries
        if entry.event == event
        and (entry.matcher in _ANY_MATCHERS or _matches(entry.matcher, subject))
        and (not hooks or entry.script in hooks)
    ]


def _matches(matcher: str, subject: object) -> bool:
    try:
        return isinstance(subject, str) and re.fullmatch(matcher, subject) is not None
    except re.error:
        return matcher == subject


def _read_call_file(path: Path) -> Iterator[ReplayCall]:
    with path.open(encoding=_ENCODING) as lines:
        for index, line in enumerate(line for line in lines if line.strip()):
            yield _read_call_line(index, line)


def _read_call_line(index: int, line: str) -> ReplayCall:
    try:
        found = json.loads(line)
    except ValueError as error:
        found = error
    if isinstance(found, dict):
        return make_call(index, found)
    else:
        key = hashlib.sha256(line.encode(_ENCODING)).hexdigest()

        return ReplayCall(index, key, {}, {}, refusal="the line is not one JSON object")


def make_call(index: int, line: dict[str, Any]) -> ReplayCall:
    r"""A call line is a hook input, with an optional \`env\` of _CALL_VARIABLES only."""
    payload = {name: value for name, value in line.items() if name != _CALL_ENV_KEY}
    variables = line.get(_CALL_ENV_KEY) or {}
    call = ReplayCall(index, _make_key(payload), payload, {}, _list_call_caveats(payload))
    event = payload.get(_HOOK_EVENT_KEY)

    if isinstance(variables, dict):
        return _check_call_parts(call, variables, event)
    else:
        return dataclasses.replace(call, refusal="the call's env is not an object")


def _check_call_parts(call: ReplayCall, variables: dict[Any, Any], event: object) -> ReplayCall:
    """The call with its variables, or with why it cannot be replayed."""
    unknown = sorted(set(variables) - _CALL_VARIABLES)

    if unknown:
        return dataclasses.replace(call, refusal=f"the call sets variables a call may not set: {', '.join(unknown)}")
    elif isinstance(event, str) and event:
        return dataclasses.replace(call, variables={str(name): str(value) for name, value in variables.items()})
    else:
        return dataclasses.replace(call, refusal="the call names no hook event")


def _make_key(payload: dict[str, Any]) -> str:
    tool_use = payload.get(_TOOL_USE_KEY)

    if isinstance(tool_use, str) and tool_use:
        return tool_use
    else:
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode(_ENCODING)).hexdigest()


def _list_call_caveats(payload: dict[str, Any]) -> tuple[str, ...]:
    return (
        *([Caveat.MISSING_CWD.value] if not _is_folder(payload.get(_CWD_KEY)) else []),
        *([Caveat.MISSING_PERMISSION_MODE.value] if not payload.get(_MODE_KEY) else []),
    )


def _is_folder(folder: object) -> bool:
    return isinstance(folder, str) and os.path.isdir(folder)


def read_transcript_calls(projects: Path, days: float, tools: tuple[str, ...]) -> Iterator[ReplayCall]:
    r"""The tool calls of the transcripts written in the last \`days\`, as the PreToolUse inputs Claude Code gave the
    hooks, read a line at a time; the permission mode is the last one recorded before the call, in a subagent's
    transcript its session's, since only the session's transcript records it."""
    since = time.time() - days * _SECONDS_PER_DAY
    paths = sorted(path for path in projects.rglob(_TRANSCRIPT_PATTERN) if _is_recent(path, since))
    timelines: dict[Path, list[tuple[float, str]]] = {}
    index = 0

    for path in paths:
        parent = _find_session_transcript(path)
        timeline = timelines.setdefault(parent, _read_mode_timeline(parent)) if parent is not None else []

        for payload in _read_transcript_payloads(path, since, tools, timeline):
            yield ReplayCall(index, _make_key(payload), payload, {}, _list_call_caveats(payload))
            index += 1


def _is_recent(path: Path, since: float) -> bool:
    try:
        return path.is_file() and path.stat().st_mtime >= since
    except OSError:
        return False


def _find_session_transcript(path: Path) -> Path | None:
    r"""The session's transcript for a subagent's (\`<session>/subagents/agent-*.jsonl\`), else None."""
    if path.parent.name == _SUBAGENTS_FOLDER:
        return path.parent.parent.with_suffix(".jsonl")
    else:
        return None


def _read_mode_timeline(path: Path) -> list[tuple[float, str]]:
    return [
        (_read_time(entry), str(entry[_TRANSCRIPT_MODE_KEY]))
        for entry in _read_transcript_entries(path)
        if entry.get(_TRANSCRIPT_MODE_KEY)
    ]


def _read_transcript_entries(path: Path) -> Iterator[dict[str, Any]]:
    """The transcript's entries, skipping lines that are not one JSON object, such as a last line still being
    written; a transcript removed or unreadable meanwhile gives what was read."""
    with contextlib.suppress(OSError), path.open(encoding=_ENCODING, errors=_REPLACE_ERRORS) as lines:
        for line in lines:
            entry = _read_json_line(line)

            if isinstance(entry, dict):
                yield entry


def _read_transcript_payloads(
    path: Path,
    since: float,
    tools: tuple[str, ...],
    session_modes: list[tuple[float, str]],
) -> Iterator[dict[str, Any]]:
    mode: str | None = None

    for entry in _read_transcript_entries(path):
        moment = _read_time(entry)
        mode = entry.get(_TRANSCRIPT_MODE_KEY) or mode

        if moment >= since:
            yield from _list_entry_payloads(entry, path, mode or _find_mode(session_modes, moment), tools)


def _find_mode(timeline: list[tuple[float, str]], moment: float) -> str | None:
    earlier = [mode for recorded, mode in timeline if recorded <= moment]

    return earlier[-1] if earlier else None


def _read_json_line(line: str) -> Any:
    try:
        return json.loads(line)
    except ValueError:
        return None


def _read_time(entry: dict[str, Any]) -> float:
    stamp = entry.get(_TIMESTAMP_KEY)

    try:
        parsed = datetime.datetime.fromisoformat(str(stamp).replace(_UTC_SUFFIX, _UTC_OFFSET)) if stamp else None
    except ValueError:
        parsed = None
    if parsed is None:
        return 0.0
    else:
        return (parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=datetime.timezone.utc)).timestamp()


def _list_entry_payloads(
    entry: dict[str, Any],
    path: Path,
    mode: str | None,
    tools: tuple[str, ...],
) -> list[dict[str, Any]]:
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    blocks = content if entry.get(_TYPE_KEY) == "assistant" and isinstance(content, list) else []

    return [
        {
            _HOOK_EVENT_KEY: _PRE_TOOL_USE,
            _SESSION_KEY: entry.get("sessionId"),
            _TRANSCRIPT_KEY: str(path),
            _CWD_KEY: entry.get(_CWD_KEY),
            _TOOL_NAME_KEY: block.get(_NAME_KEY),
            _TOOL_INPUT_KEY: block.get("input") or {},
            _TOOL_USE_KEY: block.get("id"),
            **({_MODE_KEY: mode} if mode else {}),
            **({_AGENT_KEY: entry["agentId"]} if entry.get("agentId") else {}),
        }
        for block in blocks
        if isinstance(block, dict) and block.get(_TYPE_KEY) == "tool_use" and block.get(_NAME_KEY) in tools
    ]


def compare_results(before: Path, after: Path, observed: bool) -> dict[str, Any]:
    """Keyed by call, event, and hook."""
    earlier = _read_answers(before, observed)
    later = _read_answers(after, observed)
    shared = sorted(set(earlier) & set(later))
    changed = [
        {
            _KEY_FIELD: key,
            _EVENT_FIELD: event,
            _HOOK_FIELD: hook,
            _BEFORE_FIELD: earlier[(key, event, hook)],
            _AFTER_FIELD: answer,
        }
        for key, event, hook in shared
        for answer in [later[(key, event, hook)]]
        if earlier[(key, event, hook)] != answer
    ]
    counts = Counter(f"newly {line[_AFTER_FIELD]}" for line in changed)

    return {
        "compared": len(shared),
        "changed": dict(counts),
        "only_before": len(set(earlier) - set(later)),
        "only_after": len(set(later) - set(earlier)),
        "lines": changed,
    }


def _read_answers(path: Path, observed: bool) -> dict[tuple[str, str, str], str | None]:
    field_name = _OBSERVED_FIELD if observed else _DECISION_FIELD
    answers: dict[tuple[str, str, str], str | None] = {}

    with path.open(encoding=_ENCODING) as lines:
        for line in lines:
            entry = json.loads(line)

            if _KEY_FIELD in entry and (not observed or field_name in entry):
                key = (str(entry[_KEY_FIELD]), str(entry.get(_EVENT_FIELD)), str(entry[_HOOK_FIELD]))

                answers[key] = entry.get(field_name)
    return answers


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
