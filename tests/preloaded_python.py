"""Run Python scripts for the tests in processes forked from a Python that has already started and imported them.

Starting the system Python for a hook or the commit wrapper costs about 0.07 to 0.1 s, nearly all of it the
interpreter's start and the import of this repository's modules (this Mac, Python 3.9, 2026-12-23), and the shell
guard and folder-owner tests start such a process about 2,500 times; tests/test_shell_guard.py passed GitHub's ten
minutes for one test file on 2026-12-22.

PreloadedPython.run takes the arguments and options of subprocess.run. For a call it serves, a server process started
with the call's environment has imported the scripts once, and the call forks it: the fork runs the script from its
first line as __main__ with the call's standard streams, folder, environment, and arguments, and ends as Python ends,
so a test still sees one process per call with its own output and exit status. This is the standard library's
forkserver with modules loaded beforehand (multiprocessing.set_forkserver_preload), applied to whole scripts.

A fork starts from what its server did: the interpreter's start, which read the server's environment, and the imported
modules. So a server serves only calls whose environments equal its own apart from RUN_TIME_VARIABLES, which it starts
without, and while it imports it records what the imports read or change that a later call could see differently;
when they use any of it, that environment's calls run as new processes. PRELOADED_PYTHON_OFF=1 in the test's
environment runs every call as a new process.

Known differences from a new process: one hash seed per server, so string sets iterate in the same order in the calls
one server serves; the standard modules this helper and the server's imports loaded stay loaded; a -c program's empty
first path entry (the working folder) was not on the path when the server imported; the kernel's record of the
process's starting environment, which ps -E shows, is the server's, without RUN_TIME_VARIABLES; the objects the
server's imports made are never collected as cyclic garbage in a fork; and this repository's modules the scripts import
stay loaded too, so a -c program can import them without their folder on its path, and an attribute a program
replaces in one of them does not reach the names other loaded modules took from it when they were imported.
"""

from __future__ import annotations

import atexit
import builtins
import collections
import fcntl
import gc
import io
import itertools
import json
import locale
import os
import select
import selectors
import shutil
import signal
import socket
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import types
import warnings
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from importlib.abc import InspectLoader
from importlib.machinery import BuiltinImporter, SourceFileLoader
from pathlib import Path
from typing import Any, Final, NoReturn
from unittest import mock

RUN_TIME_VARIABLES = frozenset(
    {
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDE_CODE_HOST_SESSION_ID",
        "ORCA_TERMINAL_HANDLE",
        "GIT_INDEX_FILE",
        "GIT_COMMITTER_DATE",
        "STEADY_CLOCK_COMMIT_DATE",
    }
)
OFF_VARIABLE = "PRELOADED_PYTHON_OFF"
_PYTHON_PATH_VARIABLE = "PYTHONPATH"
_PROGRAM_OPTION = "-c"
_PROGRAM_FILE_NAME = "<string>"
_OPTION_PREFIX = "-"
_SCRIPT_SUFFIX = ".py"
_INPUT_OPTION = "input"
_ENVIRONMENT_OPTION = "env"
_FOLDER_OPTION = "cwd"
_CAPTURE_OPTION = "capture_output"
_TEXT_OPTION = "text"
_ENCODING_OPTION = "encoding"
_ERRORS_OPTION = "errors"
_TIMEOUT_OPTION = "timeout"
_SERVED_OPTIONS = frozenset(
    {
        _INPUT_OPTION,
        _ENVIRONMENT_OPTION,
        _FOLDER_OPTION,
        _CAPTURE_OPTION,
        _TEXT_OPTION,
        _ENCODING_OPTION,
        _ERRORS_OPTION,
        _TIMEOUT_OPTION,
    }
)
_STRICT_ERRORS = "strict"
_MAX_SERVERS = 4
_SERVER_STOP_SECONDS = 5.0
_SOCKET_PATH_LIMIT = 100
_SOCKET_FOLDER_PREFIX = "pp"
_SOCKET_NAME = "s{number}"
_READ_SIZE = 65536
_DESCRIPTOR_CARRIER = b"."
_KILL_REQUEST = b"k"
_LINE_END = b"\n"
_MESSAGE_ENCODING = "utf-8"
_PROBLEMS_KEY = "problems"
_FILES_KEY = "files"
_PROCESS_KEY = "pid"
_RETURN_CODE_KEY = "returncode"
_ARGUMENTS_KEY = "argv"
_FOLDER_KEY = "cwd"
_ENVIRONMENT_KEY = "env"
_MAIN_NAME = "__main__"
_PRELOAD_NAME = "_preloaded_script_{number}"
_SERVER_GONE = "the server ended before it reported its imports"
_STATUS_GONE = "the preloaded Python server stopped before the script's exit status reached the test"
_MODULE_SUFFIXES = (".py", ".pyc", ".pth", ".so")
_BYTECODE_FOLDER = "__pycache__"
_STANDARD_PATH_NAMES = ("stdlib", "platstdlib", "purelib", "platlib")
_OPEN_EVENT = "open"
_POPEN_EVENT = "subprocess.Popen"
_FOLDER_EVENTS = frozenset({"os.listdir", "os.scandir", "glob.glob"})
_PROCESS_EVENTS = frozenset(
    {"subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.forkpty"}
)
_WATCHED_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGPIPE, signal.SIGCHLD, signal.SIGHUP)
_HELPER_FRAME_FILES = frozenset(
    {os.path.abspath(__file__), "<frozen importlib._bootstrap>", "<frozen importlib._bootstrap_external>"}
)
_FORK_CHILD = 0
_STREAM_COUNT = 3
_COMPILE_MODE = "exec"
_READ_BINARY: Final = "rb"
_FIRST_FREE_DESCRIPTOR = 3
_WRITING_MODES = frozenset("wax+")

_ServerKey = tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Preload:
    """What a server's imports used that a fork could not share, and the files of this repository's modules they
    loaded, which a test reads for import-time work the recording cannot see."""

    problems: list[str]
    files: list[str]


class PreloadedPython:
    """subprocess.run for Python scripts, served by forks of servers that imported the given scripts once."""

    def __init__(self, scripts: Sequence[Path]) -> None:
        self._scripts = [os.path.abspath(script) for script in scripts]
        self._folder = tempfile.mkdtemp(prefix=_SOCKET_FOLDER_PREFIX)
        self._servers: collections.OrderedDict[_ServerKey, _Server] = collections.OrderedDict()
        self._unserved: set[_ServerKey] = set()
        self._lock = threading.Lock()
        self._numbers = itertools.count(1)
        self._is_closed = False
        atexit.register(self.close)

    def close(self) -> None:
        """Safe to call twice; a fork still running goes on, as a process would, and later calls run as new
        processes."""
        atexit.unregister(self.close)
        with self._lock:
            self._is_closed = True
            servers = list(self._servers.values())

            self._servers.clear()
        for server in servers:
            server.close()
        shutil.rmtree(self._folder, ignore_errors=True)

    def run(
        self,
        arguments: Any,
        *positional: Any,
        check: bool = False,
        **options: Any,
    ) -> subprocess.CompletedProcess[Any]:
        """As subprocess.run; a call this cannot serve as a fork, or whose server is gone before the script starts,
        runs as a new process."""
        served = self._connect(arguments, positional, options)

        if served is None:
            result = subprocess.run(arguments, *positional, check=False, **options)
        else:
            result = self._run_served(served, arguments, positional, options)
        if check:
            result.check_returncode()
        return result

    def read_preload(self, environment: Mapping[str, str] | None = None) -> Preload:
        """Start a server for the environment only to read its report."""
        server = _Server(self._scripts, _strip_run_time(os.environ if environment is None else environment))

        try:
            return server.start(self._make_path())
        finally:
            server.close()

    def _connect(self, arguments: Any, positional: tuple[Any, ...], options: dict[str, Any]) -> _Served | None:
        if self._is_served(arguments, positional, options):
            environment = options.get(_ENVIRONMENT_OPTION)
            key = _make_key(os.environ if environment is None else environment)
            server = self._take_server(key)

            return None if server is None else self._open_connection(key, server)
        else:
            return None

    def _open_connection(self, key: _ServerKey, server: _Server) -> _Served | None:
        connection = server.connect()

        if connection is None:
            self._forget_server(key, server)
            return None
        else:
            return _Served(key, server, connection)

    def _run_served(
        self,
        served: _Served,
        arguments: Any,
        positional: tuple[Any, ...],
        options: dict[str, Any],
    ) -> subprocess.CompletedProcess[Any]:
        """A server that dies while a connection waits in its queue leaves the call unstarted, so it runs as a new
        process instead."""
        try:
            return _run_on_server(served.connection, arguments, options)
        except _StartLostError:
            self._forget_server(served.key, served.server)
            return subprocess.run(arguments, *positional, check=False, **options)

    def _take_server(self, key: _ServerKey) -> _Server | None:
        """The key's server, started on first use; an environment whose imports a fork cannot share gets none."""
        with self._lock:
            if key not in self._servers and key not in self._unserved:
                self._add_server(key)
            server = self._servers.get(key)

            if server is not None:
                self._servers.move_to_end(key)
            return server

    def _add_server(self, key: _ServerKey) -> None:
        server = self._start_server(dict(key))

        if server is None:
            self._unserved.add(key)
        else:
            self._servers[key] = server
            self._close_oldest()

    def _forget_server(self, key: _ServerKey, server: _Server) -> None:
        """Only the server that failed is dropped, so a newer one another thread started for the key stays; the key
        gets a new server at its next call."""
        with self._lock:
            if self._servers.get(key) is server:
                del self._servers[key]
        server.close()

    def _start_server(self, environment: dict[str, str]) -> _Server | None:
        path = self._make_path()
        server = _Server(self._scripts, environment)

        if len(os.fsencode(path)) <= _SOCKET_PATH_LIMIT and self._is_started(server, path):
            return server
        else:
            server.close()
            return None

    def _is_started(self, server: _Server, path: str) -> bool:
        """A server that cannot start, as when the computer runs out of processes, leaves its calls to new ones."""
        try:
            return not server.start(path).problems
        except OSError:
            return False

    def _close_oldest(self) -> None:
        while len(self._servers) > _MAX_SERVERS:
            _, server = self._servers.popitem(last=False)

            server.close()

    def _make_path(self) -> str:
        return os.path.join(self._folder, _SOCKET_NAME.format(number=next(self._numbers)))

    def _is_served(self, arguments: Any, positional: tuple[Any, ...], options: dict[str, Any]) -> bool:
        environment = options.get(_ENVIRONMENT_OPTION)

        return (
            not self._is_closed
            and not os.environ.get(OFF_VARIABLE)
            and not positional
            and options.keys() <= _SERVED_OPTIONS
            and options.get(_CAPTURE_OPTION) is True
            and _is_input_matching(options)
            and _is_existing_folder(options.get(_FOLDER_OPTION))
            and _is_python_call(arguments, options.get(_FOLDER_OPTION))
            and _is_text_environment(os.environ if environment is None else environment)
            and _has_absolute_python_path(os.environ if environment is None else environment)
        )


class _Server:
    """One server process, the socket it listens on, and the socket pair through which it reports and stops."""

    def __init__(self, scripts: list[str], environment: dict[str, str]) -> None:
        self._scripts = scripts
        self._environment = environment
        self._path = ""
        self._process: subprocess.Popen[bytes] | None = None
        self._control: socket.socket | None = None

    def start(self, path: str) -> Preload:
        """Start the server and read its report; a server that ends before it reports counts as one problem. The
        environment goes as a mapping that cannot change, so the steady clock's audit hook leaves it undated: the
        server is no commit, and each call carries its own date."""
        control, server_end = socket.socketpair()
        descriptor = server_end.fileno()

        self._path = path
        self._control = control
        with server_end:
            self._process = subprocess.Popen(
                [sys.executable, os.path.abspath(__file__), path, str(descriptor), *self._scripts],
                env=types.MappingProxyType(self._environment),
                cwd=os.path.dirname(path),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                pass_fds=[descriptor],
            )
        with control.makefile(_READ_BINARY) as reports:
            line = reports.readline()
        if line:
            report = json.loads(line)

            return Preload(
                [str(problem) for problem in report[_PROBLEMS_KEY]], [str(name) for name in report[_FILES_KEY]]
            )
        else:
            return Preload([_SERVER_GONE], [])

    def close(self) -> None:
        """Closing the control socket ends the server; safe to call twice."""
        if self._control is not None:
            self._control.close()
        if self._process is not None:
            try:
                self._process.wait(_SERVER_STOP_SECONDS)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
        if self._path:
            Path(self._path).unlink(missing_ok=True)

    def connect(self) -> socket.socket | None:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)

        try:
            connection.connect(self._path)
            return connection
        except OSError:
            connection.close()
            return None


class _StartLostError(RuntimeError):
    """The server ended before any supervisor took the call."""


@dataclass(frozen=True)
class _Served:
    """A call's server and its connection to it."""

    key: _ServerKey
    server: _Server
    connection: socket.socket


class _Streams:
    """Both ends of the fork's standard streams, each closed once: the fork's ends once sent, the test's by the
    exchange as it ends, and any left with the call. Without input the fork reads the test's own standard input, as
    a new process inherits it, so the test holds no end of it."""

    def __init__(self, stdin: int | None, stdout: int, stderr: int, child_ends: list[int]) -> None:
        self.stdin = stdin
        self.stdout = stdout
        self.stderr = stderr
        self.child_ends = child_ends
        self._open = {descriptor for descriptor in (stdin, stdout, stderr, *child_ends) if descriptor is not None}

    def close_child_ends(self) -> None:
        for descriptor in self.child_ends:
            self.close(descriptor)

    def close(self, descriptor: int) -> None:
        if descriptor in self._open:
            self._open.remove(descriptor)
            os.close(descriptor)

    def close_all(self) -> None:
        for descriptor in list(self._open):
            self.close(descriptor)


class _Replies:
    """The supervisor's reply lines, each read before a deadline."""

    def __init__(self, connection: socket.socket) -> None:
        self._connection = connection
        self._buffer = b""

    def read(self, deadline: float | None) -> dict[str, Any] | None:
        """The next reply, or None once the supervisor has closed the connection; past the deadline raises
        TimeoutError."""
        while _LINE_END not in self._buffer and self._receive(deadline):
            pass
        if _LINE_END in self._buffer:
            line, _, self._buffer = self._buffer.partition(_LINE_END)

            return dict(json.loads(line))
        else:
            return None

    def _receive(self, deadline: float | None) -> bool:
        remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
        readable, _, _ = select.select([self._connection], [], [], remaining)

        if readable:
            chunk = self._connection.recv(_READ_SIZE)

            self._buffer += chunk
            return bool(chunk)
        else:
            raise TimeoutError


@dataclass(frozen=True)
class _Call:
    """What a script's process receives: its request, its standard streams, the compiled scripts, and the pipe end
    whose closing tells its supervisor that it ended."""

    request: dict[str, Any]
    descriptors: list[int]
    codes: dict[str, tuple[bytes, types.CodeType]]
    exit_descriptor: int


class _CodeLoader(InspectLoader):
    """Runs a compiled script in a module, as the import system runs a module's code."""

    def __init__(self, code: types.CodeType) -> None:
        self._code = code

    def get_code(self, fullname: str) -> types.CodeType:
        return self._code

    def get_source(self, fullname: str) -> None:
        return None


class _ImportRecorder:
    """What the imports read or do beyond their own module files: a run-time variable or the whole environment, the
    working folder, another file or folder, or a process."""

    def __init__(self) -> None:
        self.problems: list[str] = []
        self._patches = ExitStack()
        self._module_folders = [os.path.abspath(entry) for entry in sys.path if entry]
        self._output = io.BytesIO()
        self._text_outputs: list[io.TextIOWrapper] = []
        self._warnings: list[warnings.WarningMessage] = []

    def start(self) -> None:
        """Output and warnings the imports print go once to the server, not to each call, so they count too."""
        environment_class = type(os.environ)

        for name, patched in (
            ("__getitem__", self._make_variable_reader(environment_class.__getitem__)),
            ("__iter__", self._make_environment_walker(environment_class.__iter__)),
            ("copy", self._make_environment_walker(environment_class.copy)),
        ):
            self._patches.enter_context(mock.patch.object(environment_class, name, patched))
        self._patches.enter_context(mock.patch.object(os, "getcwd", self._make_folder_reader(os.getcwd)))
        self._patches.enter_context(mock.patch.object(os, "getcwdb", self._make_folder_reader(os.getcwdb)))
        self._patches.enter_context(mock.patch.object(sys, "stdout", self._make_text_output()))
        self._patches.enter_context(mock.patch.object(sys, "stderr", self._make_text_output()))
        recorded = self._patches.enter_context(warnings.catch_warnings(record=True))

        self._warnings = recorded if recorded is not None else []
        _audit_listeners.append(self._record_event)

    def stop(self) -> None:
        output = self._output.getvalue()

        _audit_listeners.remove(self._record_event)
        self._patches.close()
        for text_output in self._text_outputs:
            text_output.detach()
        if output:
            self.problems.append(f"the imports printed {output!r}")
        for message in self._warnings:
            self.problems.append(f"the imports warned {message.message!s}")

    def _make_text_output(self) -> io.TextIOWrapper:
        """Kept, and detached at the end, so that collecting it does not close the shared buffer."""
        text_output = io.TextIOWrapper(self._output, encoding=_MESSAGE_ENCODING, write_through=True)

        self._text_outputs.append(text_output)
        return text_output

    def _make_variable_reader(self, read: Callable[[Any, Any], Any]) -> Callable[[Any, Any], Any]:
        def read_variable(environment: Any, name: Any) -> Any:
            if os.fsdecode(name) in RUN_TIME_VARIABLES:
                self.problems.append(f"the imports read {os.fsdecode(name)}")
            return read(environment, name)

        return read_variable

    def _make_environment_walker(self, walk: Callable[[Any], Any]) -> Callable[[Any], Any]:
        def walk_environment(environment: Any) -> Any:
            self.problems.append("the imports read the whole environment")
            return walk(environment)

        return walk_environment

    def _make_folder_reader(self, read: Callable[[], Any]) -> Callable[[], Any]:
        def read_folder() -> Any:
            self.problems.append("the imports read the working folder")
            return read()

        return read_folder

    def _record_event(self, event: str, arguments: tuple[Any, ...]) -> None:
        if event == _OPEN_EVENT and self._is_other_file(arguments[0], arguments[1]):
            self.problems.append(f"the imports opened {os.fsdecode(arguments[0])}")
        elif event in _FOLDER_EVENTS and not self._is_module_folder(arguments[0]):
            self.problems.append(f"the imports read the folder {arguments[0]!r}")
        elif event in _PROCESS_EVENTS:
            self.problems.append(f"the imports started a process ({event})")

    def _is_other_file(self, path: Any, mode: Any) -> bool:
        """The import system reads module files in the folders on the module path and reads and writes the bytecode
        cache; any other file, or a module file opened for writing, is the imports' own."""
        if isinstance(path, (str, bytes)):
            text = os.path.realpath(os.fsdecode(path))
            is_writing = isinstance(mode, str) and bool(_WRITING_MODES & set(mode))

            return not (
                _is_bytecode_file(text)
                or text.endswith(_MODULE_SUFFIXES)
                and not is_writing
                and self._is_module_folder(text)
                or os.path.isdir(text)
            )
        else:
            return False

    def _is_module_folder(self, path: Any) -> bool:
        """The import system lists the folders on the module path; any other folder is the imports' own reading."""
        if isinstance(path, (str, bytes, os.PathLike)):
            folder = os.path.abspath(os.fsdecode(path))

            return any(folder == entry or _is_in_folder(folder, entry) for entry in self._module_folders)
        else:
            return False


_audit_listeners: list[Callable[[str, tuple[Any, ...]], None]] = []


def _forward_audit_event(event: str, arguments: tuple[Any, ...]) -> None:
    for listener in _audit_listeners:
        listener(event, arguments)


def _make_key(environment: Mapping[str, str]) -> _ServerKey:
    return tuple(sorted(_strip_run_time(environment).items()))


def _strip_run_time(environment: Mapping[str, str]) -> dict[str, str]:
    return {name: value for name, value in environment.items() if name not in RUN_TIME_VARIABLES}


def _is_python_call(arguments: Any, folder: Any) -> bool:
    """This Python on a script file, or on a -c program, with plain text arguments and no start option."""
    if isinstance(arguments, (list, tuple)) and len(arguments) >= 2:
        texts = [os.fspath(argument) if isinstance(argument, (str, os.PathLike)) else None for argument in arguments]

        return (
            all(isinstance(text, str) and "\x00" not in text for text in texts)
            and texts[0] == sys.executable
            and (texts[1] == _PROGRAM_OPTION and len(texts) >= 3 or _is_script_file(texts[1], folder))
        )
    else:
        return False


def _is_script_file(path: str | None, folder: Any) -> bool:
    """A relative script path is read from the call's folder, as the new process would read it."""
    return (
        path is not None
        and not path.startswith(_OPTION_PREFIX)
        and path.endswith(_SCRIPT_SUFFIX)
        and os.path.isfile(os.path.join(os.fspath(folder) if folder is not None else os.getcwd(), path))
    )


def _is_input_matching(options: dict[str, Any]) -> bool:
    """Input of the type the call's mode takes; subprocess.run raises its own error for any other."""
    data = options.get(_INPUT_OPTION)

    if data is None:
        return True
    elif _is_text_mode(options):
        return isinstance(data, str)
    else:
        return isinstance(data, (bytes, bytearray, memoryview))


def _is_text_environment(environment: Mapping[Any, Any]) -> bool:
    return all(isinstance(name, str) and isinstance(value, str) for name, value in environment.items())


def _is_existing_folder(folder: Any) -> bool:
    """A folder that does not exist makes subprocess.run raise before any process starts, so that call runs there."""
    return folder is None or isinstance(folder, (str, os.PathLike)) and os.path.isdir(folder)


def _has_absolute_python_path(environment: Mapping[str, str]) -> bool:
    """A relative PYTHONPATH entry is read from the folder the process starts in, which differs between the server
    and the call."""
    entries = environment.get(_PYTHON_PATH_VARIABLE, "").split(os.pathsep)

    return all(os.path.isabs(entry) for entry in entries if entry)


def _run_on_server(
    connection: socket.socket, arguments: Any, options: dict[str, Any]
) -> subprocess.CompletedProcess[Any]:
    """One call: every descriptor it opens is closed on every way out, and one deadline covers the outputs and the
    exit status, as subprocess.run's timeout does."""
    data = _encode_input(options)
    timeout = options.get(_TIMEOUT_OPTION)
    deadline = None if timeout is None else time.monotonic() + timeout

    with ExitStack() as stack:
        stack.enter_context(connection)
        request = {
            _ARGUMENTS_KEY: [os.fspath(argument) for argument in arguments[1:]],
            _FOLDER_KEY: os.path.abspath(os.fspath(options.get(_FOLDER_OPTION) or os.getcwd())),
            _ENVIRONMENT_KEY: _announce_start(arguments, options),
        }
        streams = _open_streams(options.get(_INPUT_OPTION) is not None, stack)
        replies = _Replies(connection)

        _start_call(connection, request, streams, replies)
        return _finish_call(arguments, options, connection, replies, streams, data, deadline)


def _start_call(connection: socket.socket, request: dict[str, Any], streams: _Streams, replies: _Replies) -> None:
    """The supervisor answers with the process number once it has read the whole request, so a kill request sent
    after this cannot be read as part of the request. A connection the server ends before that answer reached no
    supervisor, since only the server's own end, not its supervisors', takes calls from the queue."""
    try:
        _send_request(connection, request, streams)
        reply = replies.read(None)
    except ConnectionError as error:
        raise _StartLostError(_STATUS_GONE) from error
    if reply is None:
        raise _StartLostError(_STATUS_GONE)
    else:
        reply[_PROCESS_KEY]


def _open_streams(is_input_given: bool, stack: ExitStack) -> _Streams:
    """The pipes, closed again if one of them cannot be made."""
    created: list[int] = []

    try:
        created.extend(os.pipe())
        created.extend(os.pipe())
        created.extend(os.pipe() if is_input_given else (_duplicate_standard_input(),))
    except BaseException:
        for descriptor in created:
            os.close(descriptor)
        raise
    stdout_read, stdout_write, stderr_read, stderr_write, stdin_read, *stdin_write = created
    streams = _Streams(
        stdin_write[0] if stdin_write else None, stdout_read, stderr_read, [stdin_read, stdout_write, stderr_write]
    )

    stack.callback(streams.close_all)
    return streams


def _duplicate_standard_input() -> int:
    """The test's standard input for the fork; a test without one gives the fork an empty input."""
    try:
        return os.dup(0)
    except OSError:
        return os.open(os.devnull, os.O_RDONLY)


def _announce_start(arguments: Any, options: dict[str, Any]) -> dict[str, str]:
    """subprocess raises this audit event before it copies the environment for a new process, and audit hooks such as
    the steady clock's date the commits there, so the fork gets the environment a new process would."""
    given = options.get(_ENVIRONMENT_OPTION)

    sys.audit(_POPEN_EVENT, arguments[0], list(arguments), options.get(_FOLDER_OPTION), given)
    return {os.fsdecode(name): os.fsdecode(value) for name, value in (os.environ if given is None else given).items()}


def _send_request(connection: socket.socket, request: dict[str, Any], streams: _Streams) -> None:
    """The descriptors go with one byte and the request follows as a line, since a stream socket keeps no message
    boundaries and a whole environment outgrows one send."""
    try:
        socket.send_fds(connection, [_DESCRIPTOR_CARRIER], streams.child_ends)
    finally:
        streams.close_child_ends()
    connection.sendall(json.dumps(request).encode(_MESSAGE_ENCODING) + _LINE_END)


def _finish_call(
    arguments: Any,
    options: dict[str, Any],
    connection: socket.socket,
    replies: _Replies,
    streams: _Streams,
    data: bytes,
    deadline: float | None,
) -> subprocess.CompletedProcess[Any]:
    """Write the input and read both outputs to their end, then wait for the exit status, as subprocess.run does. On
    a timeout the supervisor kills the process before it reaps it, so no other process can hold its number yet."""
    timeout = options.get(_TIMEOUT_OPTION)

    try:
        output, errors = _exchange(streams, data, deadline, timeout)
        return_code = _read_return_code(replies, deadline, timeout)
    except subprocess.TimeoutExpired as expired:
        _kill_after_timeout(connection, replies)
        raise subprocess.TimeoutExpired(arguments, expired.timeout, expired.output, expired.stderr) from None
    return subprocess.CompletedProcess(
        arguments,
        return_code,
        _decode_output(output, options),
        _decode_output(errors, options),
    )


def _read_return_code(replies: _Replies, deadline: float | None, timeout: float | None) -> int:
    """A process that closed its outputs early still has the time left to end, after which the timeout comes
    without output, as from subprocess.run's wait."""
    try:
        reply = replies.read(deadline)
    except TimeoutError:
        raise subprocess.TimeoutExpired([], timeout or 0.0) from None
    except ConnectionError as error:
        raise RuntimeError(_STATUS_GONE) from error
    if reply is None:
        raise RuntimeError(_STATUS_GONE)
    else:
        return int(reply[_RETURN_CODE_KEY])


def _kill_after_timeout(connection: socket.socket, replies: _Replies) -> None:
    """A supervisor whose process already ended has closed the connection, and the kill is then the no-op
    subprocess's kill of an ended process is; otherwise its last reply comes once the killed process is reaped."""
    try:
        connection.sendall(_KILL_REQUEST)
        replies.read(None)
    except ConnectionError:
        pass


def _exchange(streams: _Streams, data: bytes, deadline: float | None, timeout: float | None) -> tuple[bytes, bytes]:
    """subprocess's POSIX communicate: write the input and read both outputs until each pipe closes."""
    selector = selectors.DefaultSelector()
    chunks: dict[int, list[bytes]] = {streams.stdout: [], streams.stderr: []}

    try:
        _register_streams(selector, streams, data)
        _move_data(selector, streams, data, chunks, deadline, timeout)
    finally:
        selector.close()
    return b"".join(chunks[streams.stdout]), b"".join(chunks[streams.stderr])


def _register_streams(selector: selectors.BaseSelector, streams: _Streams, data: bytes) -> None:
    if streams.stdin is not None and data:
        os.set_blocking(streams.stdin, False)
        selector.register(streams.stdin, selectors.EVENT_WRITE)
    elif streams.stdin is not None:
        streams.close(streams.stdin)
    selector.register(streams.stdout, selectors.EVENT_READ)
    selector.register(streams.stderr, selectors.EVENT_READ)


def _move_data(
    selector: selectors.BaseSelector,
    streams: _Streams,
    data: bytes,
    chunks: dict[int, list[bytes]],
    deadline: float | None,
    timeout: float | None,
) -> None:
    written = 0

    while selector.get_map():
        remaining = None if deadline is None else deadline - time.monotonic()

        _check_time_left(remaining, chunks, streams, timeout)
        for key, _ in selector.select(remaining):
            if key.fd == streams.stdin:
                written = _write_input(selector, streams, key.fd, data, written)
            else:
                _read_output(selector, streams, key.fd, chunks[key.fd])


def _check_time_left(
    remaining: float | None,
    chunks: dict[int, list[bytes]],
    streams: _Streams,
    timeout: float | None,
) -> None:
    """The output read so far goes with the timeout, as subprocess's POSIX communicate gives it."""
    if remaining is not None and remaining <= 0:
        output = b"".join(chunks[streams.stdout]) or None
        errors = b"".join(chunks[streams.stderr]) or None

        raise subprocess.TimeoutExpired([], timeout or 0.0, output, errors)


def _write_input(
    selector: selectors.BaseSelector, streams: _Streams, descriptor: int, data: bytes, written: int
) -> int:
    """A pipe's buffer size at a time, as subprocess writes; a reader that closed its end ends the input, as
    subprocess ignores a broken pipe while it writes."""
    try:
        written += os.write(descriptor, data[written : written + select.PIPE_BUF])
    except BlockingIOError:
        pass
    except BrokenPipeError:
        written = len(data)
    if written >= len(data):
        selector.unregister(descriptor)
        streams.close(descriptor)
    return written


def _read_output(selector: selectors.BaseSelector, streams: _Streams, descriptor: int, chunks: list[bytes]) -> None:
    chunk = os.read(descriptor, _READ_SIZE)

    if chunk:
        chunks.append(chunk)
    else:
        selector.unregister(descriptor)
        streams.close(descriptor)


def _encode_input(options: dict[str, Any]) -> bytes:
    data = options.get(_INPUT_OPTION)

    if data is None:
        return b""
    elif isinstance(data, str):
        return data.encode(_read_text_encoding(options), options.get(_ERRORS_OPTION) or _STRICT_ERRORS)
    else:
        return bytes(data)


def _decode_output(data: bytes, options: dict[str, Any]) -> Any:
    """Text mode decodes and turns every line ending into a newline, as subprocess.run's text mode does."""
    if _is_text_mode(options):
        text = data.decode(_read_text_encoding(options), options.get(_ERRORS_OPTION) or _STRICT_ERRORS)

        return text.replace("\r\n", "\n").replace("\r", "\n")
    else:
        return data


def _is_text_mode(options: dict[str, Any]) -> bool:
    return (
        bool(options.get(_TEXT_OPTION))
        or options.get(_ENCODING_OPTION) is not None
        or options.get(_ERRORS_OPTION) is not None
    )


def _read_text_encoding(options: dict[str, Any]) -> str:
    return str(options.get(_ENCODING_OPTION) or locale.getpreferredencoding(False))


def _serve(path: str, control_descriptor: int, scripts: list[str]) -> _Call:
    """Import the scripts while recording what the imports use, report it, then fork for each call until the test
    closes the control socket. Returns only in a script's process, which runs the script at this file's top level so
    that Python itself ends it. The socket listens before the report, so a call right after it connects. The imported
    objects are moved out of the collector's reach first, as the gc module
    advises before forking: otherwise each fork's collections, the one at its end included, copy every page they
    touch, which took 11 of a call's 14 ms (this Mac, 2026-12-23)."""
    control = socket.socket(fileno=control_descriptor)
    problems, files, codes = _preload(scripts)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)

    sys.stdout.flush()
    sys.stderr.flush()
    gc.collect()
    gc.freeze()
    listener.bind(path)
    listener.listen()
    control.sendall(json.dumps({_PROBLEMS_KEY: problems, _FILES_KEY: files}).encode(_MESSAGE_ENCODING) + _LINE_END)
    if problems:
        os._exit(0)
    else:
        return _accept_calls(listener, control, codes)


def _preload(scripts: list[str]) -> tuple[list[str], list[str], dict[str, tuple[bytes, types.CodeType]]]:
    """Import each script as a module without running its main, then forget the scripts themselves, so every call
    runs its script from the first line while the modules they import stay loaded. An import that fails ends the
    server with its traceback, which the test reads as a server that serves nothing."""
    sys.path[0] = os.path.dirname(os.path.realpath(scripts[0]))
    sys.addaudithook(_forward_audit_event)
    loaded_before = set(sys.modules)
    state_before = _read_process_state()
    recorder = _ImportRecorder()

    recorder.start()
    try:
        for number, script in enumerate(scripts):
            _import_script(_PRELOAD_NAME.format(number=number), script)
    finally:
        recorder.stop()
    for number in range(len(scripts)):
        sys.modules.pop(_PRELOAD_NAME.format(number=number))
    problems = [*recorder.problems, *_list_state_changes(state_before)]
    files = _list_own_files(set(sys.modules) - loaded_before)

    return problems, files, {script: _compile_script(script) for script in scripts}


def _import_script(name: str, script: str) -> None:
    module = types.ModuleType(name)

    module.__file__ = script
    sys.modules[name] = module
    SourceFileLoader(name, script).exec_module(module)


def _compile_script(script: str) -> tuple[bytes, types.CodeType]:
    source = Path(script).read_bytes()

    return source, compile(source, script, _COMPILE_MODE, dont_inherit=True)


def _read_process_state() -> dict[str, Any]:
    """What an import could change that a fork would start with though a new process would not."""
    return {
        "the environment": dict(os.environ.items()),
        "the import path": list(sys.path),
        "the warning filters": list(warnings.filters),
        "the exception hook": sys.excepthook,
        "the signal handlers": [signal.getsignal(number) for number in _WATCHED_SIGNALS],
        "the arguments": list(sys.argv),
        "the threads": threading.active_count(),
        "the exit functions": atexit._ncallbacks(),
    }


def _list_state_changes(before: dict[str, Any]) -> list[str]:
    after = _read_process_state()

    return [f"the imports changed {name}" for name, value in before.items() if after[name] != value]


def _list_own_files(names: set[str]) -> list[str]:
    standard = tuple(os.path.realpath(sysconfig.get_paths()[name]) + os.sep for name in _STANDARD_PATH_NAMES)
    files = [getattr(sys.modules[name], "__file__", None) for name in names]

    return sorted(
        {
            os.path.realpath(file)
            for file in files
            if isinstance(file, str) and not os.path.realpath(file).startswith(standard)
        }
    )


def _is_bytecode_file(path: str) -> bool:
    return _BYTECODE_FOLDER in Path(path).parts or _is_in_folder(path, sys.pycache_prefix)


def _is_in_folder(path: str, folder: str | None) -> bool:
    return folder is not None and path.startswith(os.path.realpath(folder) + os.sep)


def _accept_calls(
    listener: socket.socket, control: socket.socket, codes: dict[str, tuple[bytes, types.CodeType]]
) -> _Call:
    """Serve until the control socket closes; the poll selector holds no descriptor a fork would share."""
    selector = selectors.PollSelector()
    call = None

    selector.register(listener, selectors.EVENT_READ)
    selector.register(control, selectors.EVENT_READ)
    while call is None:
        call = _take_event(selector, listener, control, codes)
        _reap_supervisors()
    return call


def _take_event(
    selector: selectors.BaseSelector,
    listener: socket.socket,
    control: socket.socket,
    codes: dict[str, tuple[bytes, types.CodeType]],
) -> _Call | None:
    """One ready socket: a closed control socket ends the server, and a call starts a supervisor; returns a call only
    in the script's process."""
    key, _ = selector.select()[0]
    connection = _accept(listener) if key.fileobj is listener else None

    if key.fileobj is control and not _read_control(control):
        os._exit(0)
    elif connection is not None:
        if os.fork() == _FORK_CHILD:
            selector.close()
            listener.close()
            control.close()
            return _supervise(connection, codes)
        else:
            connection.close()
            return None
    else:
        return None


def _accept(listener: socket.socket) -> socket.socket | None:
    """A connection whose test went away before it was taken is skipped."""
    try:
        return listener.accept()[0]
    except OSError:
        return None


def _read_control(control: socket.socket) -> bytes:
    """Empty once the test has closed its end, also by ending."""
    try:
        return control.recv(_READ_SIZE)
    except ConnectionError:
        return b""


def _reap_supervisors() -> None:
    try:
        while os.waitpid(-1, os.WNOHANG)[0] > 0:
            pass
    except ChildProcessError:
        pass


def _supervise(connection: socket.socket, codes: dict[str, tuple[bytes, types.CodeType]]) -> _Call:
    """Fork the script's process and report its number and exit status; returns only in the script's process. The
    supervisor reaps its child only after the pipe the child holds closes, and kills it only before that."""
    is_script = False

    try:
        _, descriptors, _, _ = socket.recv_fds(connection, len(_DESCRIPTOR_CARRIER), _STREAM_COUNT)
        with connection.makefile(_READ_BINARY) as requests:
            request = json.loads(requests.readline())
        exit_read, exit_write = os.pipe()

        _check_stream_count(descriptors)
        child = os.fork()
        is_script = child == _FORK_CHILD

        if not is_script:
            for descriptor in (*descriptors, exit_write):
                os.close(descriptor)
            _report_status(connection, child, exit_read)
    finally:
        if not is_script:
            os._exit(0)
    os.close(exit_read)
    connection.close()
    return _Call(request, descriptors, codes, exit_write)


def _check_stream_count(descriptors: list[int]) -> None:
    """A request without all three streams starts nothing; the test sees the call unstarted."""
    if len(descriptors) != _STREAM_COUNT:
        raise ValueError(descriptors)


def _report_status(connection: socket.socket, child: int, exit_read: int) -> None:
    connection.sendall(json.dumps({_PROCESS_KEY: child}).encode(_MESSAGE_ENCODING) + _LINE_END)
    _wait_for_exit(connection, child, exit_read)
    _, status = os.waitpid(child, 0)

    try:
        connection.sendall(
            json.dumps({_RETURN_CODE_KEY: os.waitstatus_to_exitcode(status)}).encode(_MESSAGE_ENCODING) + _LINE_END
        )
    except BrokenPipeError:
        pass


def _wait_for_exit(connection: socket.socket, child: int, exit_read: int) -> None:
    """Until the child's pipe closes, a kill request from the test kills it; a test that went away leaves it to end
    on its own, as a process outlives the one that started it."""
    watched: list[Any] = [connection, exit_read]

    while exit_read in watched:
        readable, _, _ = select.select(watched, [], [])

        if exit_read in readable and not os.read(exit_read, _READ_SIZE):
            watched.remove(exit_read)
        elif connection in readable:
            _read_kill_request(connection, child, watched)


def _read_kill_request(connection: socket.socket, child: int, watched: list[Any]) -> None:
    data = connection.recv(_READ_SIZE)

    if _KILL_REQUEST in data:
        os.kill(child, signal.SIGKILL)
    elif not data:
        watched.remove(connection)


def _run_call(call: _Call) -> None:
    """The script's process: the call's streams, folder, and environment, then the script as python runs it. An
    exception the script leaves leaves this function too, so Python prints and ends as it would; the printed
    traceback starts at the script's own first frame. The streams first move above the standard numbers, so one that
    arrived as such a number is not overwritten before it is placed."""
    moved = [fcntl.fcntl(descriptor, fcntl.F_DUPFD, _FIRST_FREE_DESCRIPTOR) for descriptor in call.descriptors]

    for descriptor in call.descriptors:
        os.close(descriptor)
    for target, descriptor in enumerate(moved):
        os.dup2(descriptor, target)
        os.close(descriptor)
    os.chdir(call.request[_FOLDER_KEY])
    os.environ.clear()
    os.environ.update(call.request[_ENVIRONMENT_KEY])
    main, loader = _compile_main(call)

    sys.modules[_MAIN_NAME] = main
    try:
        loader.exec_module(main)
    except BaseException:
        sys.excepthook = _make_trimmed_hook(sys.excepthook)
        raise


def _compile_main(call: _Call) -> tuple[types.ModuleType, _CodeLoader]:
    try:
        return _make_main(call.request[_ARGUMENTS_KEY], call.codes)
    except SyntaxError:
        _replace_with_new_python(call)


def _replace_with_new_python(call: _Call) -> NoReturn:
    """Python reports a syntax error in a script file from the file as it reads it, with line numbers that compiling
    the bytes can give differently (3.9), so a script that does not compile becomes a new Python in this process,
    which keeps the pipe whose closing tells its supervisor it ended."""
    os.set_inheritable(call.exit_descriptor, True)
    os.execv(sys.executable, [sys.executable, *call.request[_ARGUMENTS_KEY]])


def _make_main(
    arguments: list[str], codes: dict[str, tuple[bytes, types.CodeType]]
) -> tuple[types.ModuleType, _CodeLoader]:
    """__main__, the arguments, and the first path entry, as python sets them for a script or a -c program."""
    main = types.ModuleType(_MAIN_NAME)

    main.__dict__.update({"__annotations__": {}, "__builtins__": builtins})
    if arguments[0] == _PROGRAM_OPTION:
        sys.argv = [_PROGRAM_OPTION, *arguments[2:]]
        sys.path[0] = ""
        main.__loader__ = BuiltinImporter
        return main, _CodeLoader(compile(arguments[1], _PROGRAM_FILE_NAME, _COMPILE_MODE, dont_inherit=True))
    else:
        script = os.path.abspath(arguments[0])

        sys.argv = list(arguments)
        sys.path[0] = os.path.dirname(os.path.realpath(script))
        vars(main).update({"__file__": script, "__cached__": None, "__loader__": SourceFileLoader(_MAIN_NAME, script)})
        return main, _CodeLoader(_read_script_code(script, codes))


def _read_script_code(script: str, codes: dict[str, tuple[bytes, types.CodeType]]) -> types.CodeType:
    """The server's compiled code while the file still holds the bytes it compiled, as python compiles the file."""
    source = Path(script).read_bytes()
    cached = codes.get(script)

    if cached is not None and cached[0] == source:
        return cached[1]
    else:
        return compile(source, script, _COMPILE_MODE, dont_inherit=True)


def _make_trimmed_hook(hook: Callable[..., Any]) -> Callable[..., Any]:
    def print_exception(kind: type[BaseException], error: BaseException, trace: types.TracebackType | None) -> None:
        while trace is not None and trace.tb_frame.f_code.co_filename in _HELPER_FRAME_FILES:
            trace = trace.tb_next
        hook(kind, error.with_traceback(trace), trace)

    return print_exception


if __name__ == "__main__":
    _run_call(_serve(sys.argv[1], int(sys.argv[2]), sys.argv[3:]))
