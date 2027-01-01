"""Disposable repositories for the merge, integration, and cleanup tool tests.

A world holds a bare repository standing in for the remote, the original
checkout cloned from it, worktrees for tasks, and a `gh` shim on PATH that
runs github_double.py against the bare repository. Git runs with a config
of its own, so the user's global settings and hooks never apply, and the
session running the tests passes none of its session ids or its Orca folder
on, so a tool under test sees a Claude session only where a test names one.
HOME is a folder of the world's own, so no tool reads the desktop app's real
session records.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

import github_double

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIRECTORY = REPOSITORY_ROOT / "scripts"
DOUBLE_SCRIPT = Path(__file__).resolve().parent / "github_double.py"
POLICY_FILE = ".agent-workflow.json"
BASE = "main"
PASSED_CHECK = {"name": "checks", "status": "completed", "conclusion": "success"}
ENCODING = "utf-8"
SESSION_VARIABLES = ("CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "ORCA_WORKTREE_ID")
PULL_HEAD_REF = "refs/pull/{number}/head"
APP_SUPPORT = Path("Library") / "Application Support" / "Claude"
RECORDS_FOLDER = APP_SUPPORT / "claude-code-sessions" / "group" / "folder"
GH_PROGRAM = "gh"
GH_HOSTS_FILE = "hosts.yml"
GH_HOSTS_TEXT = "github.com:\n    git_protocol: https\n    user: owner\n"
BIN_FOLDER = "bin"
EXECUTABLE_MODE = 0o755
PATH_VARIABLE = "PATH"
NULL_CHARACTER = "\x00"
CAPTURE_OUTPUT_OPTION = "capture_output"
CHECK_OPTION = "check"
CWD_OPTION = "cwd"
ENCODING_OPTION = "encoding"
STDIN_OPTION = "stdin"
TEXT_OPTION = "text"
TIMEOUT_OPTION = "timeout"
ENV_OPTION = "env"
ERRORS_OPTION = "errors"
PASS_FDS_OPTION = "pass_fds"
RUN_WITHIN_OPTIONS = frozenset(
    {CWD_OPTION, ENV_OPTION, STDIN_OPTION, TEXT_OPTION, ENCODING_OPTION, ERRORS_OPTION, PASS_FDS_OPTION}
)
IN_PROCESS_OPTIONS = frozenset(
    {
        CAPTURE_OUTPUT_OPTION,
        CHECK_OPTION,
        CWD_OPTION,
        ENCODING_OPTION,
        STDIN_OPTION,
        TEXT_OPTION,
        TIMEOUT_OPTION,
    }
)


def record_direct_workflow(checkout: Path) -> None:
    """Record the direct workflow where Git does not track it, so the commit wrapper commits in a disposable checkout."""
    exclude = subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"],
        env={name: value for name, value in os.environ.items() if not name.startswith("GIT_")},
        capture_output=True,
        text=True,
        encoding=ENCODING,
        check=True,
    )
    exclude_path = Path(exclude.stdout.strip())

    (checkout / POLICY_FILE).write_text(json.dumps({"mode": "direct", "base": BASE}), encoding=ENCODING)
    exclude_path.parent.mkdir(parents=True, exist_ok=True)
    with exclude_path.open("a", encoding=ENCODING) as exclude_file:
        exclude_file.write(f"\n{POLICY_FILE}\n")


def load_script(name: str) -> ModuleType:
    """Import a script whose file name has hyphens, with the scripts folder importable as the hooks have it."""
    add_scripts_path()
    path = SCRIPTS_DIRECTORY / f"{name}.py"
    specification = importlib.util.spec_from_file_location(name.replace("-", "_"), path)

    if specification is not None and specification.loader is not None:
        module = importlib.util.module_from_spec(specification)

        sys.modules[specification.name] = module
        specification.loader.exec_module(module)
        return module
    else:
        raise ImportError(f"Python cannot load {path} as a module")


def add_scripts_path() -> None:
    if str(SCRIPTS_DIRECTORY) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIRECTORY))


def make_scratch_root() -> str:
    """Claude Code's scratch root for this account, as the guards read it, made when missing, so a test's practice
    repositories and copies sit where the guards treat them as a session's own."""
    add_scripts_path()
    policy = importlib.import_module("workflow_policy")
    root = str(policy.SCRATCH_ROOT.format(uid=os.getuid()))

    os.makedirs(root, exist_ok=True)
    return root


class WorkflowWorld:
    @staticmethod
    def _normalize_newlines(text: str) -> str:
        """Text mode of subprocess.run reads every line ending as a newline."""
        return text.replace("\r\n", "\n").replace("\r", "\n")

    @staticmethod
    def _make_run_options(seconds: float | None, options: dict[str, Any]) -> dict[str, Any] | None:
        """The subprocess.run options a command_deadline.run_within call stands for, or None when it passes one the
        shim must see (an environment, a decoding choice, open files) or starts a group of its own; run_within always
        passes every one of them."""
        if (
            options.keys() == RUN_WITHIN_OPTIONS
            and options[ENV_OPTION] is None
            and options[ERRORS_OPTION] is None
            and options[PASS_FDS_OPTION] in ((), [])
        ):
            return {
                CAPTURE_OUTPUT_OPTION: True,
                CWD_OPTION: options[CWD_OPTION],
                STDIN_OPTION: options[STDIN_OPTION],
                TEXT_OPTION: options[TEXT_OPTION],
                ENCODING_OPTION: options[ENCODING_OPTION],
                TIMEOUT_OPTION: seconds,
            }
        else:
            return None

    @staticmethod
    def _is_plain_gh_call(arguments: Any) -> bool:
        return (
            isinstance(arguments, (list, tuple))
            and len(arguments) > 0
            and all(isinstance(argument, str) and NULL_CHARACTER not in argument for argument in arguments)
            and arguments[0] == GH_PROGRAM
        )

    @staticmethod
    def _is_supported_call(options: dict[str, Any]) -> bool:
        cwd = options.get(CWD_OPTION)
        timeout = options.get(TIMEOUT_OPTION)

        return (
            options.keys() <= IN_PROCESS_OPTIONS
            and options.get(CAPTURE_OUTPUT_OPTION) is True
            and not options.get(CHECK_OPTION)
            and options.get(STDIN_OPTION) in (None, subprocess.DEVNULL)
            and options.get(ENCODING_OPTION) in (None, ENCODING)
            and (cwd is None or isinstance(cwd, (str, os.PathLike)))
            and (timeout is None or WorkflowWorld._is_positive_number(timeout))
        )

    @staticmethod
    def _is_positive_number(value: Any) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0

    def __init__(self, policy: dict[str, Any] | None):
        self._directory = tempfile.TemporaryDirectory()
        self.root = Path(self._directory.name).resolve()
        self.remote = self.root / "remote.git"
        self.original = self.root / "original"
        self.state_folder = self.root / "github"
        self.home = self.root / "home"
        self.gh_folder = self.home / ".config" / GH_PROGRAM
        self._shim = self.root / BIN_FOLDER / GH_PROGRAM
        self._shim_text = f'#!/bin/sh\nexec "{sys.executable}" "{DOUBLE_SCRIPT}" "$@"\n'
        self.environment = self._make_environment()
        self.state_folder.mkdir()
        self._write_shim()
        self.git(self.root, "init", "-q", "--bare", "-b", BASE, str(self.remote))
        self.git(self.root, "clone", "-q", str(self.remote), str(self.original))
        self.write(self.original, "README.md", "seed\n")
        self.write(self.original, ".gitignore", ".claude/worktrees/\n")
        if policy is not None:
            self.write(self.original, POLICY_FILE, json.dumps(policy))
        self.git(self.original, "add", "-A")
        self.git(self.original, "commit", "-q", "-m", "Chore: seed")
        self.git(self.original, "push", "-q", "origin", BASE)
        self.git(self.original, "remote", "set-head", "origin", BASE)
        self.save_state({"remote": str(self.remote), "pulls": {}, "checks": {}, "defaultChecks": [PASSED_CHECK]})

    def close(self) -> None:
        self._directory.cleanup()

    def add_worktree(self, branch: str) -> Path:
        path = self.original / ".claude" / "worktrees" / branch

        self.git(self.original, "worktree", "add", "-q", "-b", branch, str(path), f"origin/{BASE}")
        return path

    def commit_file(self, checkout: Path, name: str, text: str, message: str) -> str:
        self.write(checkout, name, text)
        self.git(checkout, "add", name)
        self.git(checkout, "commit", "-q", "-m", message)
        return self.git(checkout, "rev-parse", "HEAD")

    def push_base_commit(self, name: str, text: str) -> str:
        """Land a commit on the remote base branch directly, as another merge would."""
        helper = self.root / "helper"

        if not helper.exists():
            self.git(self.root, "clone", "-q", str(self.remote), str(helper))
        self.git(helper, "pull", "-q", "origin", BASE)
        commit = self.commit_file(helper, name, text, f"Feat: add {name}")
        self.git(helper, "push", "-q", "origin", BASE)
        return commit

    def open_pull_request(self, number: int, branch: str, checkout: Path) -> None:
        self.git(checkout, "push", "-q", "-u", "origin", branch)
        self.git(self.remote, "update-ref", PULL_HEAD_REF.format(number=number), f"refs/heads/{branch}")
        state = self.load_state()
        state["pulls"][str(number)] = {
            "head": branch,
            "base": BASE,
            "state": "OPEN",
            "isDraft": False,
            "mergeable": "MERGEABLE",
            "mergeCommit": None,
            "mergedHead": None,
        }
        self.save_state(state)

    def set_checks(self, commit: str, checks: list[dict[str, Any]]) -> None:
        state = self.load_state()

        state["checks"][commit] = checks
        self.save_state(state)

    def update_state(self, **values: Any) -> None:
        state = self.load_state()

        state.update(values)
        self.save_state(state)

    def load_state(self) -> dict[str, Any]:
        return dict(json.loads((self.state_folder / "state.json").read_text(encoding=ENCODING)))

    def save_state(self, state: dict[str, Any]) -> None:
        (self.state_folder / "state.json").write_text(json.dumps(state, indent=2), encoding=ENCODING)

    def list_gh_calls(self) -> list[list[str]]:
        path = self.state_folder / "calls.jsonl"
        lines = path.read_text(encoding=ENCODING).splitlines() if path.exists() else []

        return [json.loads(line)["argv"] for line in lines]

    def run_script(
        self,
        name: str,
        arguments: list[str],
        cwd: Path,
        environment: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPTS_DIRECTORY / f"{name}.py"), *arguments],
            cwd=cwd,
            env=environment or self.environment,
            capture_output=True,
            text=True,
            encoding=ENCODING,
            timeout=120,
            check=False,
        )

    def start_script(self, name: str, arguments: list[str], cwd: Path) -> subprocess.Popen[str]:
        """Start a tool in a process group of its own, so a test can stop it together with the checks it runs."""
        return subprocess.Popen(
            [sys.executable, str(SCRIPTS_DIRECTORY / f"{name}.py"), *arguments],
            cwd=cwd,
            env=self.environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding=ENCODING,
            start_new_session=True,
        )

    @contextlib.contextmanager
    def answer_gh_in_process(self) -> Iterator[None]:
        """Answer the gh commands of a tool running in this process with github_double in this process too.

        The shim on PATH starts a Python process for every call, most of the merge tool tests' time (2,102 calls took
        about 95 of their 162 seconds, measured 2026-12-21); github_double.main answers the same arguments from the
        same state, folder, and environment. Calls through command_deadline.run_within, which the tools use since
        2027-01-01, are answered too, read as the subprocess.run call they stand for (without this, every such call
        ran the shim, and a crash of the double went unseen). Only a call this can answer as the shim would is
        answered here: plain text arguments, the subprocess.run options the tools use (captured output, no check, no
        input but none or DEVNULL, UTF-8, a positive timeout, a folder), this world's unchanged shim first on PATH and
        its state folder in the environment, and no answer delay that a timeout could cut short; every other call runs
        the shim as a process. A crash of the double fails the test when the block ends, even when the code under test
        caught it. It changes the working folder and standard output of the whole process during a call, so use it only
        where one thread runs the tool.
        """
        add_scripts_path()
        deadline = importlib.import_module("command_deadline")
        real_run = subprocess.run
        real_run_ending_with = deadline._run_ending_with
        crashes: list[Exception] = []

        def run(arguments: Any, *positional: Any, **options: Any) -> Any:
            if self._is_answered_in_process(arguments, positional, options):
                return self._answer_gh(list(arguments), options, crashes)
            else:
                return real_run(arguments, *positional, **options)

        def run_ending_with(arguments: Any, seconds: float | None, end: Any, options: dict[str, Any]) -> Any:
            run_options = self._make_run_options(seconds, options)

            if (
                end is deadline._end_command
                and run_options is not None
                and self._is_answered_in_process(arguments, (), run_options)
            ):
                return self._answer_gh(list(arguments), run_options, crashes)
            else:
                return real_run_ending_with(arguments, seconds, end, options)

        with (
            mock.patch.object(subprocess, "run", run),
            mock.patch.object(deadline, "_run_ending_with", run_ending_with),
        ):
            try:
                yield
            finally:
                self._check_no_double_crash(crashes)

    def remote_tip(self) -> str:
        return self.git(self.remote, "rev-parse", f"refs/heads/{BASE}")

    def git(self, folder: Path, *arguments: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(folder), *arguments],
            env=self.environment,
            capture_output=True,
            text=True,
            encoding=ENCODING,
            check=False,
        )

        if result.returncode == 0:
            return result.stdout.strip()
        else:
            raise AssertionError(f"git {' '.join(arguments)} failed: {result.stderr}")

    def write(self, folder: Path, name: str, text: str) -> None:
        path = folder / name

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding=ENCODING)

    def _answer_gh(
        self,
        arguments: list[str],
        options: dict[str, Any],
        crashes: list[Exception],
    ) -> subprocess.CompletedProcess[Any]:
        """Text mode reads line endings as subprocess.run does; otherwise the answer is bytes, as from the shim."""
        stdout = io.StringIO()
        stderr = io.StringIO()
        cwd = options.get(CWD_OPTION)
        returncode = self._call_double(arguments[1:], os.getcwd() if cwd is None else cwd, stdout, stderr, crashes)
        output = stdout.getvalue()
        errors = stderr.getvalue()

        if options.get(TEXT_OPTION) or options.get(ENCODING_OPTION) is not None:
            return subprocess.CompletedProcess(
                arguments,
                returncode,
                self._normalize_newlines(output),
                self._normalize_newlines(errors),
            )
        else:
            return subprocess.CompletedProcess(arguments, returncode, output.encode(ENCODING), errors.encode(ENCODING))

    def _call_double(
        self,
        arguments: list[str],
        folder: str | os.PathLike[str],
        stdout: io.StringIO,
        stderr: io.StringIO,
        crashes: list[Exception],
    ) -> int:
        """A folder that does not exist raises FileNotFoundError as subprocess.run does, before the double runs. A crash
        is recorded before it goes on, so code under test that catches it cannot turn a broken double into a passing
        refusal."""
        earlier_folder = os.getcwd()

        os.chdir(folder)
        try:
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                return github_double.main(arguments)
        except Exception as error:
            crashes.append(error)
            raise
        finally:
            os.chdir(earlier_folder)

    def _make_environment(self) -> dict[str, str]:
        git_config = self.root / "gitconfig"
        environment = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith("GIT_") and name not in SESSION_VARIABLES
        }

        git_config.write_text("[user]\n\tname = Test\n\temail = test@example.com\n", encoding=ENCODING)
        self.home.mkdir()
        self.gh_folder.mkdir(parents=True)
        (self.gh_folder / GH_HOSTS_FILE).write_text(GH_HOSTS_TEXT, encoding=ENCODING)
        environment.update(
            {
                "HOME": str(self.home),
                "GH_CONFIG_DIR": str(self.gh_folder),
                "GIT_CONFIG_GLOBAL": str(git_config),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GITHUB_DOUBLE_STATE": str(self.state_folder),
                "PATH": f"{self.root / 'bin'}{os.pathsep}{environment.get('PATH', '')}",
            },
        )
        return environment

    def _write_shim(self) -> None:
        self._shim.parent.mkdir()
        self._shim.write_text(self._shim_text, encoding=ENCODING)
        self._shim.chmod(EXECUTABLE_MODE)

    def _has_answer_delay(self) -> bool:
        """A state that cannot be read counts as delayed, so the call runs as a process and fails there."""
        try:
            state = self.load_state()

            return any(state.get(key) for key in github_double.DELAY_KEYS)
        except (OSError, ValueError):
            return True

    def _is_answered_in_process(self, arguments: Any, positional: tuple[Any, ...], options: dict[str, Any]) -> bool:
        return (
            not positional
            and self._is_plain_gh_call(arguments)
            and self._is_supported_call(options)
            and self._is_world_double()
        )

    def _is_world_double(self) -> bool:
        return (
            os.environ.get(github_double.STATE_VARIABLE) == str(self.state_folder)
            and shutil.which(GH_PROGRAM, path=os.environ.get(PATH_VARIABLE)) == str(self._shim)
            and self._is_shim_unchanged()
            and not self._has_answer_delay()
        )

    def _is_shim_unchanged(self) -> bool:
        try:
            return self._shim.read_bytes() == self._shim_text.encode(ENCODING)
        except OSError:
            return False

    def _check_no_double_crash(self, crashes: list[Exception]) -> None:
        if crashes:
            first = crashes[0]

            raise AssertionError(f"github_double crashed while answering in this process: {first!r}") from first
