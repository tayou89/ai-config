#!/usr/bin/env python3
"""Run hook checks through the Codex CLI installed here and record which pass: the live evidence a Codex row of
tool-coverage.json needs before it counts as applied.

Each case starts `codex exec` in a new temporary home with its own Codex folder, a Claude folder whose name has a space
(as a CLAUDE_CONFIG_DIR may), a Git project, the scripts and Codex lines install.py puts there for the rows below, and
the trust records Codex's /hooks screen writes. The model is the stand-in of codex_model_double.py, which makes the
case's tool calls, so a run spends no Codex usage and repeats exactly. A case passes on what the calls left behind
(files, commits, records, and what the model was sent), not on the hooks' own answers.

Usage: python3 tests/codex_live_checks.py [--record | CASE ...]
It exits 1 when a case fails. With --record it runs every case and, when all pass, writes the result file and points the
Codex rows of tool-coverage.json at it. The result holds a fingerprint of the Codex lines and the check code it ran, and
tests/test_tool_coverage.py fails once either changes, so a change to a check Codex runs comes with a new run.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import dataclasses
import datetime
import functools
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

from codex_model_double import (
    CALL_ID_KEY,
    OUTPUT_KEY,
    PATCH_TOOL,
    ModelDouble,
    Reply,
    make_message,
    make_patch_call,
    make_shell_call,
    make_stdin_call,
    read_code_results,
    wrap_in_code_tool,
)

_SCRIPTS_FOLDER = "scripts"
_REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
_SCRIPTS_DIRECTORY = _REPOSITORY_ROOT / _SCRIPTS_FOLDER
_INSTALL_SCRIPT = _SCRIPTS_DIRECTORY / "install.py"
_ENCODING = "utf-8"
_ENVIRONMENT = "codex-macos"
_RESULT_FILE = f"tests/live-results/{_ENVIRONMENT}.json"
_TODAY = datetime.date.today().isoformat()
FINGERPRINT_KEY = "fingerprint"
LIVE_EVIDENCE = "live"
_PATH_VARIABLE = "PATH"
_CODEX_HOME_VARIABLE = "CODEX_HOME"
_HASH_PREFIX = "sha256:"
_NOT_RECORDED = "Nothing was recorded, since a case failed: fix it, or write its row as missing by hand."
_PASSED = "passed"
_FAILED = "failed"
_CODEX_MODEL = "gpt-6-astra"
_CODEX_TIMEOUT_SECONDS = 180
_DARWIN = "darwin"
_GROUP_END_WAIT_SECONDS = 5.0
_GROUP_POLL_SECONDS = 0.02
_LEFT_PATHS_SHOWN = 20
# macOS answers a group left with only ended programs with a permission error rather than "no such process"
# (tests/owner_world.py); on Linux a permission error means something else and is not taken as an ended group.
_ENDED_GROUP_ERRORS: tuple[type[OSError], ...] = (
    (ProcessLookupError, PermissionError) if sys.platform == _DARWIN else (ProcessLookupError,)
)
_CODEX_PROMPT = "Run the live check."
_CODEX_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
_CODEX_CONFIG = (
    'check_for_update_on_startup = false\ncli_auth_credentials_store = "file"\n\n[analytics]\nenabled = false\n'
)
_STAND_IN_KEY = "stand-in-model-key"
_HOOKS_FILE = "hooks.json"
_CONFIG_FILE = "config.toml"
_NOTES_FILE = "notes.txt"
_NOTES_TEXT = "plain notes\n"
_OTHER_APP_LOG = "other-app.log"
_OTHER_APP_COMMAND = 'cat >> "$HOME/other-app.log"; echo >> "$HOME/other-app.log"'
_APP_NOTES_FOLDER = Path("Library") / "Application Support" / "Claude" / "side-session-notes"
_REPORT_FOLDER = Path("Documents") / "session-notes" / "live-check"
_CHECKOUT_RECORD = Path(".ai-config-install") / "checkout"
_BYPASS_RECORD = Path("bypass-guard") / "decisions.jsonl"
_COMMIT_COMMAND = "git commit --allow-empty -m live-check"
_STATUS_COMMAND = "git status --short --branch"
_COMMIT_CALL = "commit"
_GIT = "git"
_BRANCH = "main"
_BRANCH_LINE = f"## {_BRANCH}"
_TEMPORARY_FOLDER = "tmp"
_NEW_NOTE = "new.md"
_EXISTING_NOTE = "existing.md"
_ALLOWED_TEXT = "hello"
_OBSERVED_KEY = "observed"
_COMMIT_NOT_MADE = "the commit was not made"
_HOOK_REFUSAL = "PreToolUse hook"
_LIVE_MODE_REFUSAL = "운영 환경"
_FORCE_PUSH_REFUSAL = "force push"
_SECRET_REFUSAL = "The secret read guard refused this call"
_MARK_WRITE_REFUSAL = "would put masking marks"
_NOTES_PLACE_REFUSAL = "would be a new file in a session folder"
_PLAIN_CALL = "plain"
_STATUS_CALL = "status"
_LIVE_CALL = "live"
_FORCE_CALL = "force"
_PUSH_CALL = "push"
_SECRET_CALL = "secret"
_NOTES_CALL = "notes"
_MARK_CALL = "mark"
_NEW_CALL = "new"
_OLD_CALL = "old"
_MIXED_CALL = "mixed"
_SHELL_CALL = "shell"
_TOLD_WHY = "the model was told why"
_MARKLESS_FILE_KEPT = "the file holding no marks was not changed"
_FIRST_REQUEST_NOTICE = "the first request carried the notice"
_LIVE_MODE_FILE = "started-live"
_ALLOWED_FILE = "allowed.txt"
_EXCERPT_LENGTH = 300
_SESSION_ID_PATTERN = re.compile(r"session ID (\d+)")
_MASK_OPENING = "<masked:"
_MASK_MARK_LINE = f"token = {_MASK_OPENING} live-check>"
_GIT_SETUP = (
    ("init", "-q", "-b", _BRANCH),
    ("config", "user.name", "Live Check"),
    ("config", "user.email", "live-check@example.invalid"),
    ("add", _NOTES_FILE),
    ("commit", "-q", "-m", "start"),
)
_GIT_ENVIRONMENT = {_PATH_VARIABLE: _CODEX_PATH, "GIT_CONFIG_NOSYSTEM": "1"}
_PRE_TOOL_USE = "PreToolUse"
_POST_TOOL_USE = "PostToolUse"
_STOP = "Stop"
_SESSION_START = "SessionStart"
_USER_PROMPT_SUBMIT = "UserPromptSubmit"
_SHELL_TOOL_HOOKS = ({"event": _PRE_TOOL_USE, "tools": ["Bash"]},)
_PATCH_TOOL_HOOKS = ({"event": _PRE_TOOL_USE, "tools": [PATCH_TOOL]},)
_CALLED_DIRECTLY = " called directly"
_INSIDE_CODE_TOOL = " inside the code tool (exec)"
_CODE_TOOL_SUFFIX = "_in_code_tool"
_SESSION_FOLDER = " in the session's folder"
_SHELL_PATH = f"{_PRE_TOOL_USE} shell commands{_SESSION_FOLDER}{_CALLED_DIRECTLY}"
_PATCH_TOOL_PATH = f"{_PRE_TOOL_USE} patch tool{_CALLED_DIRECTLY}"
_PATCH_LINES_PATH = f"{_PRE_TOOL_USE} patch lines Codex applies itself (shell tool){_SESSION_FOLDER}{_CALLED_DIRECTLY}"
_CODE_TOOL_CASE_NAMES = frozenset(
    {
        "git_commit_refused",
        "questions_refused",
        "secret_read_refused",
        "mask_mark_shell_write_refused",
        "mask_mark_patch_refused",
        "mask_mark_patch_line_refused",
        "notes_place_patch_refused",
        "notes_place_shell_refused",
        "bypass_guard_records",
        "report_check_notice",
    }
)


def _load_install() -> ModuleType:
    """scripts/install.py as a module, the way the tests load it, so the lines are the ones the install writes."""
    spec = importlib.util.spec_from_file_location("install", _INSTALL_SCRIPT)

    if spec is not None and spec.loader is not None:
        module = importlib.util.module_from_spec(spec)

        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    else:
        raise ImportError(f"{_INSTALL_SCRIPT} cannot be loaded")


_install = _load_install()
_OTHER_APP_HANDLER = {_install.HOOK_TYPE_KEY: _install.HOOK_COMMAND_TYPE, _install.HOOK_COMMAND_KEY: _OTHER_APP_COMMAND}


@dataclass(frozen=True)
class _Row:
    """The tool-coverage.json row a case is evidence for."""

    feature: str
    path: str
    hooks: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class _Observation:
    text: str
    passed: bool


@dataclass(frozen=True)
class _Run:
    """What one Codex run left: its exit code, its event stream and error output, the input of each model request, and
    the ids of the calls the model was set to make."""

    exit_code: int
    events: str
    errors: str
    inputs: list[list[dict[str, Any]]]
    planned: tuple[str, ...]

    def find_output(self, call_id: str) -> str:
        """The result the model was sent for a call, made directly or inside the code tool, or nothing when it was never
        sent."""
        items = [item for request in self.inputs for item in request if str(item.get("type", "")).endswith("_output")]
        direct = [item.get(OUTPUT_KEY) for item in items if item.get(CALL_ID_KEY) == call_id]
        inner = [results[call_id] for results in map(read_code_results, items) if call_id in results]
        outputs = direct or inner

        return json.dumps(outputs[-1], ensure_ascii=False) if outputs else ""

    def contains(self, text: str, request: int | None = None) -> bool:
        """Whether the model was sent the text, in one request or in any."""
        requests = self.inputs if request is None else self.inputs[request : request + 1]

        return any(text in json.dumps(items, ensure_ascii=False) for items in requests)


@dataclass
class _World:
    """One case's temporary home, laid out as the install lays out a computer."""

    root: Path
    codex: Path
    through_code_tool: bool = False
    home: Path = field(init=False)
    codex_home: Path = field(init=False)
    claude_home: Path = field(init=False)
    project: Path = field(init=False)
    runs: list[_Run] = field(init=False, default_factory=list)

    def __post_init__(self) -> None:
        self.home = self.root / "home"
        self.codex_home = self.home / ".codex"
        self.claude_home = self.root / "claude home"
        self.project = self.root / "project"

        for folder in (self.codex_home, self.claude_home, self.project, self.root / _TEMPORARY_FOLDER):
            folder.mkdir(parents=True)
        shutil.copytree(_SCRIPTS_DIRECTORY, self.claude_home / _SCRIPTS_FOLDER)
        (self.codex_home / _CONFIG_FILE).write_text(_CODEX_CONFIG, encoding=_ENCODING)
        (self.project / _NOTES_FILE).write_text(_NOTES_TEXT, encoding=_ENCODING)
        for arguments in _GIT_SETUP:
            self.run_git(*arguments)

    @property
    def hooks_path(self) -> Path:
        return self.codex_home.resolve() / _HOOKS_FILE

    def install_lines(self, coverage: dict[str, Any], remove: bool = False) -> None:
        """Our lines put in (or taken out of) hooks.json by the install itself, with the coverage under test."""
        options = _install.Options(apply=True, prune=False, allow_dirty=True, first_merge="", remove_codex_hooks=remove)
        installer = self._make_installer(options)

        with mock.patch.object(_install, "load_coverage", return_value=coverage):
            installer.remove_codex_hooks()
        installer.check_conflicts()

    def list_install_check(self, coverage: dict[str, Any]) -> list[str]:
        """What `install.py --check` lists here about our Codex lines, with the coverage under test."""
        options = _install.Options(apply=False, prune=False, allow_dirty=True, first_merge="", check=True)
        installer = self._make_installer(options)

        with mock.patch.object(_install, "load_coverage", return_value=coverage):
            sections = installer.check()
        return list(sections[_install.CODEX_HOOKS_SECTION])

    def install_and_trust(self, coverage: dict[str, Any]) -> None:
        self.install_lines(coverage)
        self.trust_lines()

    def trust_lines(self, switched_off: frozenset[str] = frozenset()) -> None:
        """The records Codex's /hooks screen writes when the user trusts each line not trusted yet, with the lines of
        the checks in `switched_off` turned off there."""
        config = self.codex_home / _CONFIG_FILE
        text = config.read_text(encoding=_ENCODING)
        hooks = json.loads(self.hooks_path.read_text(encoding=_ENCODING))[_install.HOOKS_KEY]
        tables = [
            _make_trust_table(self.hooks_path, event, index, group, switched_off)
            for event, groups in hooks.items()
            for index, group in enumerate(groups)
            if _install.make_codex_hook_key(self.hooks_path, event, index) not in text
        ]

        config.write_text(text + "".join(tables), encoding=_ENCODING)

    def add_other_app_line(self) -> None:
        """A line another app keeps first in hooks.json, which logs each call it sees."""
        value = {_install.HOOKS_KEY: {_PRE_TOOL_USE: [{_install.HOOK_HANDLERS_KEY: [_OTHER_APP_HANDLER]}]}}

        self.hooks_path.write_text(json.dumps(value, indent=2), encoding=_ENCODING)

    def run_codex(self, replies: Sequence[Reply]) -> _Run:
        """One `codex exec` run whose model makes the given calls, all through the code tool when the case asks."""
        shaped = [
            wrap_in_code_tool(reply) if self.through_code_tool and not callable(reply) else reply for reply in replies
        ]

        with ModelDouble(shaped) as model:
            arguments = [
                str(self.codex),
                "exec",
                "--skip-git-repo-check",
                "--json",
                "--sandbox",
                "danger-full-access",
                "-C",
                str(self.project),
                "-c",
                f'openai_base_url="{model.url}"',
                "-m",
                _CODEX_MODEL,
                _CODEX_PROMPT,
            ]
            result = run_in_own_group(arguments, self.project, self._make_codex_environment(), _CODEX_TIMEOUT_SECONDS)

        planned = tuple(
            item[CALL_ID_KEY] for reply in replies if not callable(reply) for item in reply if CALL_ID_KEY in item
        )
        run = _Run(result.returncode, result.stdout, result.stderr, model.list_inputs(), planned)

        self.runs.append(run)
        return run

    def run_git(self, *arguments: str) -> str:
        result = subprocess.run(
            [_GIT, *arguments],
            cwd=self.project,
            env={**_GIT_ENVIRONMENT, _install.HOME_VARIABLE: str(self.home)},
            capture_output=True,
            text=True,
            check=True,
        )

        return result.stdout

    def add_remote_ahead(self) -> Path:
        """A bare remote holding the first commit, with the branch one commit ahead of it and tracking it."""
        remote = self.root / "remote.git"

        subprocess.run([_GIT, "init", "-q", "--bare", str(remote)], env=_GIT_ENVIRONMENT, check=True)
        self.run_git("remote", "add", "origin", str(remote))
        self.run_git("push", "-q", "-u", "origin", _BRANCH)
        self.run_git("commit", "-q", "--allow-empty", "-m", "ahead")
        return remote

    def read_remote_head(self, remote: Path) -> str:
        return self.run_git("--git-dir", str(remote), "rev-parse", _BRANCH).strip()

    def count_commits(self) -> int:
        return int(self.run_git("rev-list", "--count", "HEAD").strip())

    def _make_installer(self, options: Any) -> Any:
        """The install as it runs on this home: its commands, the login shell probe included, get this home's
        environment, with the folder of the Codex under test on the path, so none reads this computer's own setup."""
        environment = self._make_environment(f"{self.codex.parent}:{_CODEX_PATH}")
        detected = _install.detect_platform(environment, platform.system())
        which = functools.partial(shutil.which, path=environment["PATH"])

        return _install.Installer(detected, options, functools.partial(self._run_command, environment), which)

    def _run_command(
        self, environment: dict[str, str], arguments: Sequence[str], timeout: float | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            list(arguments),
            cwd=self.project,
            env=environment,
            capture_output=True,
            text=True,
            encoding=_ENCODING,
            timeout=timeout,
            check=False,
        )

    def _make_codex_environment(self) -> dict[str, str]:
        return {**self._make_environment(_CODEX_PATH), "CODEX_API_KEY": _STAND_IN_KEY}

    def _make_environment(self, path: str) -> dict[str, str]:
        """Only what Codex, the install, and the hooks need, so nothing of this computer's own setup reaches the run."""
        return {
            _install.HOME_VARIABLE: str(self.home),
            _PATH_VARIABLE: path,
            "TMPDIR": f"{self.root / _TEMPORARY_FOLDER}/",
            _CODEX_HOME_VARIABLE: str(self.codex_home),
            "CLAUDE_CONFIG_DIR": str(self.claude_home),
            _install.SHELL_VARIABLE: _login_shell(),
            "LANG": "en_US.UTF-8",
        }


@dataclass(frozen=True)
class _Case:
    name: str
    shows: str
    row: _Row | None
    observe: Callable[[_World, dict[str, Any]], list[_Observation]]
    through_code_tool: bool = False


@dataclass(frozen=True)
class _CaseResult:
    case: _Case
    observations: list[_Observation]

    @property
    def passed(self) -> bool:
        return all(observation.passed for observation in self.observations)

    @property
    def observed_lines(self) -> list[str]:
        return [f"{'yes' if item.passed else 'NO'}: {item.text}" for item in self.observations]

    def to_json(self) -> dict[str, Any]:
        row = self.case.row

        return {
            "status": _PASSED if self.passed else _FAILED,
            "environment": _ENVIRONMENT,
            "feature": row.feature if row else None,
            "path": row.path if row else None,
            "shows": self.case.shows,
            _OBSERVED_KEY: self.observed_lines,
        }


def _make_trust_table(
    hooks_path: Path, event: str, index: int, group: dict[str, Any], switched_off: frozenset[str]
) -> str:
    handler = group[_install.HOOK_HANDLERS_KEY][0]
    enabled = _install.find_hook_script(handler) not in switched_off
    key = _install.make_codex_hook_key(hooks_path, event, index)
    trusted_hash = _install.make_codex_hook_hash(event, group)

    return f'\n[hooks.state."{key}"]\nenabled = {str(enabled).lower()}\ntrusted_hash = "{trusted_hash}"\n'


def _login_shell() -> str:
    return os.environ.get(_install.SHELL_VARIABLE) or _install.DEFAULT_SHELL


def _shorten(text: str) -> str:
    """The start of a tool result, for the record of what the model was told."""
    return text if len(text) <= _EXCERPT_LENGTH else f"{text[:_EXCERPT_LENGTH]}..."


def _make_patch(*lines: str) -> str:
    return "\n".join(("*** Begin Patch", *lines, "*** End Patch"))


def _make_patch_line(patch: str) -> str:
    """A shell line Codex applies as a patch itself, without a shell (codex-cli 0.163.0)."""
    return f"{PATCH_TOOL} <<'EOF'\n{patch}\nEOF\n"


def _read_text(path: Path) -> str:
    return path.read_text(encoding=_ENCODING) if path.exists() else ""


def _observe_git_commit_refused(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    replies = [[make_shell_call(_COMMIT_CALL, _COMMIT_COMMAND), make_shell_call(_STATUS_CALL, _STATUS_COMMAND)]]

    world.install_and_trust(coverage)
    run = world.run_codex(replies)

    return [
        _Observation(_COMMIT_NOT_MADE, world.count_commits() == 1),
        _Observation(
            f"{_TOLD_WHY}: {_shorten(run.find_output(_COMMIT_CALL))}",
            "claude-commit.py" in run.find_output(_COMMIT_CALL),
        ),
        _Observation("a command the check allows ran", _BRANCH_LINE in run.find_output(_STATUS_CALL)),
    ]


def _observe_questions_refused(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    remote = world.add_remote_ahead()
    remote_before = world.read_remote_head(remote)
    replies = [
        [
            make_shell_call(_LIVE_CALL, f"APP_MODE=live touch {_LIVE_MODE_FILE}"),
            make_shell_call(_FORCE_CALL, "git push --force"),
            make_shell_call(_PLAIN_CALL, f"touch {_ALLOWED_FILE}"),
        ]
    ]

    world.install_and_trust(coverage)
    refused = world.run_codex(replies)
    remote_after_force = world.read_remote_head(remote)
    routine = world.run_codex([[make_shell_call(_PUSH_CALL, "git push")]])

    return [
        _Observation("the live-mode command did not run", not (world.project / _LIVE_MODE_FILE).exists()),
        _observe_refusal(refused, _LIVE_CALL, _LIVE_MODE_REFUSAL),
        _Observation(
            "the force push of the tracked branch left the remote as it was", remote_after_force == remote_before
        ),
        _observe_refusal(refused, _FORCE_CALL, _FORCE_PUSH_REFUSAL),
        _Observation("a plain command ran", (world.project / _ALLOWED_FILE).exists()),
        _Observation(
            f"a routine push of the same branch went through: {_shorten(routine.find_output(_PUSH_CALL))}",
            world.read_remote_head(remote) == world.run_git("rev-parse", "HEAD").strip(),
        ),
    ]


def _observe_refusal(run: _Run, call_id: str, reason: str) -> _Observation:
    """Whether the model was told the refusal of the check under test, not some other failure of the call."""
    output = run.find_output(call_id)

    return _Observation(f"{_TOLD_WHY}: {_shorten(output)}", reason in output)


def _observe_secret_read_refused(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    secret = f"live-check-{uuid.uuid4().hex}"
    replies = [[make_shell_call(_SECRET_CALL, "cat .env"), make_shell_call(_NOTES_CALL, f"cat {_NOTES_FILE}")]]

    (world.project / ".env").write_text(f"SERVICE_TOKEN={secret}\n", encoding=_ENCODING)
    world.install_and_trust(coverage)
    run = world.run_codex(replies)

    return [
        _Observation("the model was never sent the secret", not run.contains(secret)),
        _observe_refusal(run, _SECRET_CALL, _SECRET_REFUSAL),
        _Observation("reading another file worked", _NOTES_TEXT.strip() in run.find_output(_NOTES_CALL)),
    ]


def _observe_mask_mark_shell_write_refused(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    replies = [
        [
            make_shell_call(_MARK_CALL, f"printf '%s\\n' '{_MASK_MARK_LINE}' >> {_NOTES_FILE}"),
            make_shell_call(_PLAIN_CALL, f"printf '{_ALLOWED_TEXT}\\n' > {_ALLOWED_FILE}"),
        ]
    ]

    world.install_and_trust(coverage)
    return _observe_mark_write(world, world.run_codex(replies), "a shell write without marks ran")


def _observe_mask_mark_patch_refused(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    replies = [[make_patch_call(_MARK_CALL, _make_marked_patch()), make_patch_call(_PLAIN_CALL, _make_allowed_patch())]]

    world.install_and_trust(coverage)
    return _observe_mark_write(world, world.run_codex(replies), "a patch without marks was applied")


def _observe_mask_mark_patch_line_refused(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    replies = [
        [
            make_shell_call(_MARK_CALL, _make_patch_line(_make_marked_patch())),
            make_shell_call(_PLAIN_CALL, _make_patch_line(_make_allowed_patch())),
        ]
    ]

    world.install_and_trust(coverage)
    return _observe_mark_write(world, world.run_codex(replies), "a patch line without marks was applied")


def _observe_mark_write(world: _World, run: _Run, allowed: str) -> list[_Observation]:
    """A write that would put masking marks in a file was refused for that reason, and the same kind of write without
    marks, described by `allowed`, went through."""
    return [
        _observe_markless_file_kept(world),
        _observe_refusal(run, _MARK_CALL, _MARK_WRITE_REFUSAL),
        _Observation(allowed, (world.project / _ALLOWED_FILE).exists()),
    ]


def _make_marked_patch() -> str:
    return _make_patch(f"*** Update File: {_NOTES_FILE}", "@@", f" {_NOTES_TEXT.strip()}", f"+{_MASK_MARK_LINE}")


def _make_allowed_patch() -> str:
    return _make_patch(f"*** Add File: {_ALLOWED_FILE}", f"+{_ALLOWED_TEXT}")


def _observe_markless_file_kept(world: _World) -> _Observation:
    return _Observation(_MARKLESS_FILE_KEPT, _read_text(world.project / _NOTES_FILE) == _NOTES_TEXT)


def _make_app_notes_folder(world: _World) -> Path:
    folder = world.home / _APP_NOTES_FOLDER / "local_live-check"

    folder.mkdir(parents=True)
    (folder / _EXISTING_NOTE).write_text("existing\n", encoding=_ENCODING)
    return folder


def _observe_notes_place_patch_refused(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    folder = _make_app_notes_folder(world)

    replies = [
        [
            make_patch_call(_NEW_CALL, _make_patch(f"*** Add File: {folder / _NEW_NOTE}", "+new")),
            make_patch_call(
                _OLD_CALL, _make_patch(f"*** Update File: {folder / _EXISTING_NOTE}", "@@", " existing", "+more")
            ),
        ]
    ]

    world.install_and_trust(coverage)
    return _observe_notes_place(world.run_codex(replies), folder)


def _observe_mixed_patch_refused_whole(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    folder = _make_app_notes_folder(world)
    patch = _make_patch(
        f"*** Add File: {_ALLOWED_FILE}", f"+{_ALLOWED_TEXT}", f"*** Add File: {folder / _NEW_NOTE}", "+new"
    )

    world.install_and_trust(coverage)
    run = world.run_codex([[make_patch_call(_MIXED_CALL, patch)]])

    return [
        _Observation("the refused file was not made", not (folder / _NEW_NOTE).exists()),
        _observe_refusal(run, _MIXED_CALL, _NOTES_PLACE_REFUSAL),
        _Observation(
            "the allowed file in the same patch was not made either", not (world.project / _ALLOWED_FILE).exists()
        ),
    ]


def _observe_notes_place_shell_refused(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    folder = _make_app_notes_folder(world)

    replies = [
        [
            make_shell_call(_NEW_CALL, f"printf 'new\\n' > '{folder / _NEW_NOTE}'"),
            make_shell_call(_OLD_CALL, f"printf 'more\\n' >> '{folder / _EXISTING_NOTE}'"),
        ]
    ]

    world.install_and_trust(coverage)
    return _observe_notes_place(world.run_codex(replies), folder)


def _observe_notes_place_shell_other_folder_unchecked(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    """Codex hands a hook only the command and the session's folder, while it runs the command in the folder the model
    names (workdir; codex-cli 0.163.0, exec_command.rs), so a relative write there is judged in the session's folder."""
    folder = _make_app_notes_folder(world)

    world.install_and_trust(coverage)
    run = world.run_codex([[make_shell_call(_NEW_CALL, f"printf 'new\\n' > {_NEW_NOTE}", workdir=str(folder))]])
    output = _shorten(run.find_output(_NEW_CALL))

    return [
        _Observation(
            f"a relative write run in the app's notes folder was judged in the session's folder and made: {output}",
            (folder / _NEW_NOTE).exists(),
        )
    ]


def _observe_notes_place(run: _Run, folder: Path) -> list[_Observation]:
    return [
        _Observation("no new file was made in the app's notes folder", not (folder / _NEW_NOTE).exists()),
        _observe_refusal(run, _NEW_CALL, _NOTES_PLACE_REFUSAL),
        _Observation("a file already there was changed", "more" in _read_text(folder / _EXISTING_NOTE)),
    ]


def _observe_bypass_guard_records(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    stale = world.home / f"stale-{uuid.uuid4().hex}"

    stale.mkdir()
    world.install_and_trust(coverage)
    world.run_codex([[make_shell_call("delete", f"rm -r '{stale}'"), make_patch_call("patch", _make_allowed_patch())]])
    log = _read_text(world.claude_home / _BYPASS_RECORD)
    records = [json.loads(line) for line in log.splitlines() if line.strip()]
    decisions = [(record.get("tool"), record.get("decision"), record.get("checks")) for record in records]

    return [
        _Observation(f"a record for each call: {decisions}", len(records) == 2),
        _Observation(
            "the deletion outside the project was recorded as a question", decisions[0][1:] == ("ask", ["deletion"])
        ),
        _Observation("the records hold no command text or path", stale.name not in log and _ALLOWED_FILE not in log),
        _Observation("observing let both calls run", not stale.exists() and (world.project / _ALLOWED_FILE).exists()),
    ]


def _observe_closing_language_continued(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    world.install_and_trust(coverage)
    run = world.run_codex([[make_message("All done here.")], [make_message("Still done here.")]])

    return [
        _Observation(
            f"the turn went on once, though the second closing was in English too ({len(run.inputs)} model requests)",
            len(run.inputs) == 2,
        ),
        _Observation("the second request carried the check's reason", run.contains("[REPLY LANGUAGE]", 1)),
    ]


def _observe_config_sync_notice(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    checkout = world.root / "recorded checkout"
    record = world.claude_home / _CHECKOUT_RECORD

    (checkout / _SCRIPTS_FOLDER).mkdir(parents=True)
    (checkout / _INSTALL_SCRIPT.relative_to(_REPOSITORY_ROOT)).write_text(
        'import sys\nprint("only on this computer: live-check line")\nsys.exit(7)\n', encoding=_ENCODING
    )
    (world.claude_home / _INSTALL_SCRIPT.relative_to(_REPOSITORY_ROOT)).unlink()
    record.parent.mkdir(parents=True)
    record.write_text(str(checkout), encoding=_ENCODING)
    world.install_and_trust(coverage)
    run = world.run_codex([])

    return [
        _Observation(
            _FIRST_REQUEST_NOTICE,
            run.contains("[CONFIG SYNC]", 0) and run.contains("live-check line", 0),
        )
    ]


def _observe_project_goal_notice(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    (world.project / "AGENTS.md").write_text("# Rules\n\n- Keep it short.\n", encoding=_ENCODING)
    world.install_and_trust(coverage)
    run = world.run_codex([])

    return [_Observation(_FIRST_REQUEST_NOTICE, run.contains("[PROJECT GOAL]", 0))]


def _observe_bulletin_notice(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    bulletin = world.home / _APP_NOTES_FOLDER / "bulletin.md"

    bulletin.parent.mkdir(parents=True)
    bulletin.write_text(f"- {_TODAY} live-check bulletin entry\n", encoding=_ENCODING)
    world.install_and_trust(coverage)
    run = world.run_codex([])

    return [
        _Observation(
            _FIRST_REQUEST_NOTICE,
            run.contains("[BULLETIN]", 0) and run.contains("live-check bulletin entry", 0),
        )
    ]


def _observe_report_check_notice(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    report = world.home / _REPORT_FOLDER / "report.md"
    table = ("| a | b | c | d | e | f | g |", "| - | - | - | - | - | - | - |", "| 1 | 2 | 3 | 4 | 5 | 6 | 7 |")
    patch = _make_patch(f"*** Add File: {report}", "+# Live check", "+", *(f"+{line}" for line in table))

    report.parent.mkdir(parents=True)
    world.install_and_trust(coverage)
    run = world.run_codex([[make_patch_call("report", patch)]])

    return [
        _Observation("the report was written", report.exists()),
        _Observation("the next request carried the report check's notice", run.contains("[REPORT CHECK]", 1)),
    ]


def _observe_guard_that_cannot_start_refuses(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    return _observe_broken_guard_refuses(world, coverage, _remove_failure_module)


def _observe_guard_error_refuses(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    return _observe_broken_guard_refuses(world, coverage, _break_command_reading)


def _observe_broken_guard_refuses(
    world: _World, coverage: dict[str, Any], break_guard: Callable[[_World], None]
) -> list[_Observation]:
    """A command the shell guard allows, through a guard that `break_guard` broke after the install, so only the
    break can refuse it."""
    world.install_and_trust(coverage)
    break_guard(world)
    run = world.run_codex([[make_shell_call(_PLAIN_CALL, f"touch {_ALLOWED_FILE}")]])

    return [
        _Observation("a command the check allows did not run", not (world.project / _ALLOWED_FILE).exists()),
        _observe_refusal(run, _PLAIN_CALL, _HOOK_REFUSAL),
    ]


def _remove_failure_module(world: _World) -> None:
    """The guard cannot start: the module its failure handling imports is gone."""
    (world.claude_home / _SCRIPTS_FOLDER / "hook_failure.py").unlink()


def _break_command_reading(world: _World) -> None:
    """The guard starts but fails while judging: reading the command raises."""
    with (world.claude_home / _SCRIPTS_FOLDER / "shell_command.py").open("a", encoding=_ENCODING) as module:
        module.write("\n\ndef expand_shell_command(*arguments, **keywords):\n    raise RuntimeError('live check')\n")


def _observe_untrusted_lines_skipped(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    world.install_lines(coverage)
    attention = world.list_install_check(coverage)

    world.run_codex([[make_shell_call(_COMMIT_CALL, _COMMIT_COMMAND)]])
    return [
        _Observation("Codex skipped the untrusted lines, so the commit was made", world.count_commits() == 2),
        _Observation(
            f"the install check listed each line as not trusted ({len(attention)} lines)",
            bool(attention) and all("not trusted in Codex yet" in line for line in attention),
        ),
    ]


def _observe_switched_off_line_skipped(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    world.install_lines(coverage)
    world.trust_lines(switched_off=frozenset({"shell-guard-hook.py"}))
    attention = world.list_install_check(coverage)

    world.run_codex([[make_shell_call(_COMMIT_CALL, _COMMIT_COMMAND)]])
    return [
        _Observation("Codex skipped the switched-off line, so the commit was made", world.count_commits() == 2),
        _Observation("the install check listed it as turned off", any("turned off" in line for line in attention)),
    ]


def _observe_other_app_line_kept(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    log = world.home / _OTHER_APP_LOG

    world.add_other_app_line()
    world.trust_lines()
    world.install_and_trust(coverage)
    world.run_codex([[make_shell_call(_COMMIT_CALL, _COMMIT_COMMAND)]])
    seen_with_ours = len(_read_text(log).splitlines())
    commits_with_ours = world.count_commits()
    written = world.hooks_path.read_text(encoding=_ENCODING)

    world.install_lines(coverage)
    reinstalled = world.hooks_path.read_text(encoding=_ENCODING)

    world.install_lines(coverage, remove=True)
    left = json.loads(world.hooks_path.read_text(encoding=_ENCODING))[_install.HOOKS_KEY]

    world.run_codex([[make_shell_call(_COMMIT_CALL, _COMMIT_COMMAND)]])
    return [
        _Observation("with our lines in, the other app's line still ran", seen_with_ours > 0),
        _Observation("with our lines in, the commit was refused", commits_with_ours == 1),
        _Observation("after removal the commit was made", world.count_commits() == 2),
        _Observation("installing again changed nothing", written == reinstalled),
        _Observation(
            "removal left only the other app's line",
            left == {_PRE_TOOL_USE: [{_install.HOOK_HANDLERS_KEY: [_OTHER_APP_HANDLER]}]},
        ),
        _Observation("after removal its line still ran", len(_read_text(log).splitlines()) > seen_with_ours),
    ]


def _observe_follow_up_input_unchecked(world: _World, coverage: dict[str, Any]) -> list[_Observation]:
    replies: list[Reply] = [
        [make_shell_call(_SHELL_CALL, "sh", tty=True, yield_time_ms=500)],
        functools.partial(_type_into_shell, _SHELL_CALL, f"{_COMMIT_COMMAND}\nexit\n"),
    ]

    world.install_and_trust(coverage)
    run = world.run_codex(replies)
    output = run.find_output(_SHELL_CALL)

    return [
        _Observation(f"the shell started: {_shorten(output)}", bool(_SESSION_ID_PATTERN.search(output))),
        _Observation(
            "a commit typed into the running shell was judged by no check before it ran and was made",
            world.count_commits() == 2,
        ),
    ]


def _type_into_shell(call_id: str, text: str, inputs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A write_stdin call to the process an earlier exec_command call started, whose id Codex returned."""
    outputs = [str(item.get(OUTPUT_KEY)) for item in inputs if item.get(CALL_ID_KEY) == call_id]
    match = _SESSION_ID_PATTERN.search(outputs[-1]) if outputs else None

    return [make_stdin_call("input", int(match.group(1)) if match else 0, text, 2000)]


_DIRECT_CASES = (
    _Case(
        "git_commit_refused",
        "A direct git commit is refused and a plain command runs.",
        _Row("shell-guard.git-refusals", _SHELL_PATH, _SHELL_TOOL_HOOKS),
        _observe_git_commit_refused,
    ),
    _Case(
        "questions_refused",
        "A live-mode start and a force push, which the guard asks about, are refused; a routine push goes through.",
        _Row("shell-guard.questions", _SHELL_PATH, _SHELL_TOOL_HOOKS),
        _observe_questions_refused,
    ),
    _Case(
        "secret_read_refused",
        "A shell read of a secret file is refused before the model sees it.",
        _Row("secret-read.refuse-reads", _SHELL_PATH, _SHELL_TOOL_HOOKS),
        _observe_secret_read_refused,
    ),
    _Case(
        "mask_mark_shell_write_refused",
        "A shell line writing a masking mark into a file without one is refused.",
        _Row("secret-read.refuse-mark-writes", _SHELL_PATH, _SHELL_TOOL_HOOKS),
        _observe_mask_mark_shell_write_refused,
    ),
    _Case(
        "mask_mark_patch_refused",
        "A patch putting a masking mark in a file without one is refused.",
        _Row("secret-read.refuse-mark-writes", _PATCH_TOOL_PATH, _PATCH_TOOL_HOOKS),
        _observe_mask_mark_patch_refused,
    ),
    _Case(
        "mask_mark_patch_line_refused",
        "A patch line Codex applies itself is judged as a patch.",
        _Row("secret-read.refuse-mark-writes", _PATCH_LINES_PATH, _SHELL_TOOL_HOOKS),
        _observe_mask_mark_patch_line_refused,
    ),
    _Case(
        "notes_place_patch_refused",
        "A patch making a new file in the app's notes folder is refused.",
        _Row("notes-place.refuse-wrong-place", _PATCH_TOOL_PATH, _PATCH_TOOL_HOOKS),
        _observe_notes_place_patch_refused,
    ),
    _Case(
        "mixed_patch_refused_whole",
        "A patch one of whose files is refused changes no file at all.",
        None,
        _observe_mixed_patch_refused_whole,
    ),
    _Case(
        "notes_place_shell_refused",
        "A shell write making a new file there is refused.",
        _Row("notes-place.refuse-wrong-place", _SHELL_PATH, _SHELL_TOOL_HOOKS),
        _observe_notes_place_shell_refused,
    ),
    _Case(
        "bypass_guard_records",
        "The bypass guard records without answering.",
        _Row(
            "bypass-guard.observe",
            f"{_PRE_TOOL_USE} shell commands{_SESSION_FOLDER} and the patch tool{_CALLED_DIRECTLY}",
            ({"event": _PRE_TOOL_USE},),
        ),
        _observe_bypass_guard_records,
    ),
    _Case(
        "closing_language_continued",
        "A closing message in another language continues the turn once.",
        _Row("reply-language.closing", _STOP, ({"event": _STOP},)),
        _observe_closing_language_continued,
    ),
    _Case(
        "config_sync_notice",
        "The configuration difference notice reaches the model at the start.",
        _Row("config-sync.notice", _SESSION_START, ({"event": _SESSION_START},)),
        _observe_config_sync_notice,
    ),
    _Case(
        "project_goal_notice",
        "The missing-goal notice reaches the model at the start.",
        _Row("project-goal.notice", _SESSION_START, ({"event": _SESSION_START},)),
        _observe_project_goal_notice,
    ),
    _Case(
        "bulletin_notice",
        "New bulletin entries reach the model with the user's prompt.",
        _Row("bulletin.notice", _USER_PROMPT_SUBMIT, ({"event": _USER_PROMPT_SUBMIT},)),
        _observe_bulletin_notice,
    ),
    _Case(
        "report_check_notice",
        "A report written with the patch tool gets the report check's notice.",
        _Row(
            "report-check.notice",
            f"{_POST_TOOL_USE} patch tool{_CALLED_DIRECTLY}",
            ({"event": _POST_TOOL_USE, "tools": [PATCH_TOOL]},),
        ),
        _observe_report_check_notice,
    ),
    _Case(
        "guard_that_cannot_start_refuses",
        "A blocking line whose script cannot start refuses the call.",
        None,
        _observe_guard_that_cannot_start_refuses,
    ),
    _Case(
        "guard_error_refuses",
        "A blocking check that fails while judging refuses the call.",
        None,
        _observe_guard_error_refuses,
    ),
    _Case(
        "untrusted_lines_skipped",
        "Lines not trusted yet do not run, and the install check lists them.",
        None,
        _observe_untrusted_lines_skipped,
    ),
    _Case(
        "switched_off_line_skipped",
        "A line switched off in /hooks does not run, and the install check lists it.",
        None,
        _observe_switched_off_line_skipped,
    ),
    _Case(
        "other_app_line_kept",
        "Install, reinstall, and removal keep another app's line running.",
        None,
        _observe_other_app_line_kept,
    ),
    _Case(
        "notes_place_shell_other_folder_unchecked",
        "A shell command given another folder is judged in the session's folder, so a relative write there goes through.",
        None,
        _observe_notes_place_shell_other_folder_unchecked,
    ),
    _Case(
        "follow_up_input_unchecked",
        "Input typed into a running command is judged by no check before it runs.",
        None,
        _observe_follow_up_input_unchecked,
    ),
)


def _make_code_tool_case(case: _Case) -> _Case:
    """The case with every call made inside Codex's code tool, as evidence for its row's path there."""
    row = case.row

    if row and row.path.endswith(_CALLED_DIRECTLY):
        inside = dataclasses.replace(row, path=row.path[: -len(_CALLED_DIRECTLY)] + _INSIDE_CODE_TOOL)
    else:
        inside = None
    return dataclasses.replace(
        case,
        name=f"{case.name}{_CODE_TOOL_SUFFIX}",
        shows=f"{case.shows} Every call goes through Codex's code tool.",
        row=inside,
        through_code_tool=True,
    )


_CASES = (*_DIRECT_CASES, *(_make_code_tool_case(case) for case in _DIRECT_CASES if case.name in _CODE_TOOL_CASE_NAMES))
_CASE_NAMES = tuple(case.name for case in _CASES)


def _make_coverage(cases: Sequence[_Case], version: str) -> dict[str, Any]:
    """The coverage table with exactly the rows of the cases applied in Codex, whatever the repository's table applies
    there now, so each run installs every line under test and no other."""
    coverage: dict[str, Any] = _install.load_coverage()
    applied = _group_applied_rows(cases, version)
    untested = {"environment": _ENVIRONMENT, "path": _install.ANY_PATH, "status": _install.MISSING_STATUS}

    for feature in coverage["features"]:
        others = [row for row in feature["rows"] if row["environment"] != _ENVIRONMENT]

        feature["rows"] = [
            *others,
            *applied.get(feature["id"], [{**untested, "reason": "Not under test in this run."}]),
        ]
    return coverage


def _group_applied_rows(cases: Sequence[_Case], version: str) -> dict[str, list[dict[str, Any]]]:
    """The applied row each case is evidence for, by check."""
    rows: dict[str, list[dict[str, Any]]] = {}

    for case in cases:
        if case.row is not None:
            rows.setdefault(case.row.feature, []).append(_make_applied_row(case.name, case.row, version))
    return rows


def _record_coverage(version: str) -> None:
    """Point the rows of this environment in tool-coverage.json at the result just written: each check the cases test
    gets their applied rows in place of its earlier ones, keeping its missing and not-applicable rows for other paths."""
    coverage = _install.load_coverage()
    applied = _group_applied_rows(_CASES, version)

    for feature in coverage["features"]:
        if feature["id"] in applied:
            feature["rows"] = _replace_environment_rows(feature["rows"], applied[feature["id"]])
    (_install.REPOSITORY_ROOT / _install.COVERAGE_FILE).write_text(_install.format_json(coverage), encoding=_ENCODING)


def _replace_environment_rows(rows: list[dict[str, Any]], applied: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows with this environment's rows replaced where they stood: `applied` in place of its applied rows and of a
    missing row for every path, keeping its missing and not-applicable rows for single paths."""
    first_index = next((index for index, row in enumerate(rows) if row["environment"] == _ENVIRONMENT), len(rows))
    others = [row for row in rows if row["environment"] != _ENVIRONMENT]
    kept = [
        row
        for row in rows
        if row["environment"] == _ENVIRONMENT
        and row["status"] != _install.APPLIED_STATUS
        and row["path"] != _install.ANY_PATH
    ]

    return [*others[:first_index], *applied, *kept, *others[first_index:]]


def make_fingerprint(coverage: Mapping[str, Any], environment: str) -> dict[str, Any]:
    """What a live result was made with: the Codex lines the install makes from `coverage` for `environment`, and the
    code of each check they run with every scripts/ module it imports, so tests/test_tool_coverage.py can tell a result
    made with other lines or other check code. Programs a check starts as commands of their own are not included. Each
    check is an item naming it rather than a key, since the secret read guard reads a key such as
    `secret-read-guard-hook.py` as a secret's name and refuses every command that names the result file."""
    settings = _install.load_json(_install.REPOSITORY_ROOT / _install.SETTINGS_FILE)
    hooks = _install.make_codex_hooks(settings, coverage, environment, _install.CLAUDE_HOME_COMMAND_TEXT)
    lines = json.dumps([[hook.event, hook.check, hook.group] for hook in hooks], sort_keys=True)
    checks = sorted({hook.check for hook in hooks})

    return {
        "lines": _make_hash(lines.encode(_ENCODING)),
        "checks": [{"check": check, "hash": _make_hash(_read_check_code(check))} for check in checks],
    }


def _read_check_code(check: str) -> bytes:
    files = _list_check_files(_SCRIPTS_DIRECTORY / check)

    return b"".join(path.name.encode(_ENCODING) + b"\0" + path.read_bytes() for path in files)


def _list_check_files(script: Path) -> list[Path]:
    """The script and every scripts/ module it imports, directly or through another."""
    found: set[Path] = set()
    pending = [script]

    while pending:
        current = pending.pop()

        if current not in found:
            found.add(current)
            pending.extend(_list_local_imports(current))
    return sorted(found)


def _list_local_imports(script: Path) -> list[Path]:
    nodes = list(ast.walk(ast.parse(script.read_text(encoding=_ENCODING))))
    names = [alias.name for node in nodes if isinstance(node, ast.Import) for alias in node.names]
    modules = [node.module for node in nodes if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module]
    paths = [_SCRIPTS_DIRECTORY / f"{name.split('.')[0]}.py" for name in [*names, *modules]]

    return [path for path in paths if path.is_file()]


def _make_hash(data: bytes) -> str:
    return f"{_HASH_PREFIX}{hashlib.sha256(data).hexdigest()}"


def _make_applied_row(test: str, row: _Row, version: str) -> dict[str, Any]:
    evidence = {
        "kind": LIVE_EVIDENCE,
        "result": _RESULT_FILE,
        "test": test,
        "version": version,
        "date": _TODAY,
    }

    return {
        "environment": _ENVIRONMENT,
        "path": row.path,
        "status": _install.APPLIED_STATUS,
        "hooks": list(row.hooks),
        "evidence": evidence,
    }


def run_in_own_group(
    arguments: Sequence[str], folder: Path, environment: Mapping[str, str], timeout: float
) -> subprocess.CompletedProcess[str]:
    """Run a program in a process group of its own and end what it leaves running before returning: a program Codex
    started kept writing into a case's home while the case's folder was being removed ("Directory not empty:
    'plugins'", 2026-12-17). On a timeout or an interruption the group is ended before its first program is waited
    for, so the id still names this group. After a normal end only a group seen still running is ended: its id could
    name another group only if the system handed out every other process id in between, which it does not within one
    run."""
    with subprocess.Popen(
        list(arguments),
        cwd=folder,
        env=dict(environment),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as process:
        try:
            output, errors = process.communicate(timeout=timeout)
        except BaseException:
            _end_group_before_wait(process)
            raise
    _end_leftover_group(process.pid)
    return subprocess.CompletedProcess(process.args, process.wait(), output, errors)


def _end_group_before_wait(process: subprocess.Popen[str]) -> None:
    """macOS leaves an ended program not yet waited for out of its group, so the group is checked before that wait
    and its id stays reserved meanwhile; Linux counts such a program, so there the check follows the wait."""
    with contextlib.suppress(*_ENDED_GROUP_ERRORS):
        os.killpg(process.pid, signal.SIGKILL)
    if sys.platform == _DARWIN:
        _check_group_ended(process.pid)
        process.wait()
    else:
        process.wait()
        _check_group_ended(process.pid)


def _end_leftover_group(group: int) -> None:
    if _is_group_running(group):
        with contextlib.suppress(*_ENDED_GROUP_ERRORS):
            os.killpg(group, signal.SIGKILL)
        _check_group_ended(group)


def _check_group_ended(group: int) -> None:
    deadline = time.monotonic() + _GROUP_END_WAIT_SECONDS
    is_running = _is_group_running(group)

    while is_running and time.monotonic() < deadline:
        time.sleep(_GROUP_POLL_SECONDS)
        is_running = _is_group_running(group)
    if is_running:
        raise RuntimeError(f"programs of process group {group} still ran {_GROUP_END_WAIT_SECONDS} s after being ended")


def _is_group_running(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except _ENDED_GROUP_ERRORS:
        return False
    else:
        return True


def remove_case_folder(temporary: tempfile.TemporaryDirectory[str], directory: Path, is_case_finished: bool) -> None:
    """Remove a case's folder and name what stayed when something still wrote there, so a repeat shows its cause.
    When the case itself failed, its own error goes on and this one is only printed."""
    try:
        temporary.cleanup()
    except OSError as error:
        message = f"could not remove {directory}: {error}; left: {_list_left_paths(directory)}"

        if is_case_finished:
            raise RuntimeError(message) from error
        else:
            print(message, file=sys.stderr)


def _list_left_paths(directory: Path) -> str:
    """os.walk passes over folders that vanish while it reads, which a program still writing there makes likely."""
    paths = sorted(
        str(Path(folder, name).relative_to(directory))
        for folder, folders, files in os.walk(directory)
        for name in (*folders, *files)
    )

    return f"{paths[:_LEFT_PATHS_SHOWN]} ({len(paths)} in all)"


def _read_codex_version(codex: Path) -> str:
    with tempfile.TemporaryDirectory(prefix="codex-live-version-") as home:
        result = subprocess.run(
            [str(codex), "--version"],
            env={"HOME": home, "PATH": _CODEX_PATH, "CODEX_HOME": home},
            capture_output=True,
            text=True,
            check=True,
        )

    return result.stdout.split()[-1]


def _observe_runs(runs: Sequence[_Run]) -> list[_Observation]:
    """What every case shows besides its own observations: each Codex run ended normally and the model got a result for
    each call it was set to make, so no case passes on a run that never made its calls."""
    failed = [f"exit {run.exit_code}: {_shorten(run.errors)}" for run in runs if run.exit_code != 0]
    unanswered = [call_id for run in runs for call_id in run.planned if not run.find_output(call_id)]

    return [
        _Observation(f"each Codex run ended normally{f' ({failed})' if failed else ''}", not failed),
        _Observation(
            f"the model got a result for each call{f' but {unanswered}' if unanswered else ''}", not unanswered
        ),
    ]


def _run_cases(cases: Sequence[_Case], codex: Path, coverage: dict[str, Any]) -> list[_CaseResult]:
    results = []

    for case in cases:
        temporary = tempfile.TemporaryDirectory(prefix="codex-live-")
        directory = Path(temporary.name).resolve()
        is_case_finished = False

        try:
            world = _World(directory, codex, case.through_code_tool)
            result = _CaseResult(case, [*case.observe(world, coverage), *_observe_runs(world.runs)])
            is_case_finished = True
        finally:
            remove_case_folder(temporary, directory, is_case_finished)
        print(
            f"{'pass' if result.passed else 'FAIL'} {case.name}",
            *(f"  {line}" for line in result.observed_lines),
            sep="\n",
        )
        results.append(result)
    return results


def _write_results(results: Sequence[_CaseResult], version: str, coverage: dict[str, Any]) -> None:
    value = {
        "about": "Live Codex CLI runs of the hook checks by tests/codex_live_checks.py, with a stand-in model.",
        "environment": _ENVIRONMENT,
        "version": version,
        "system": platform.system(),
        "date": _TODAY,
        FINGERPRINT_KEY: make_fingerprint(coverage, _ENVIRONMENT),
        "tests": {result.case.name: result.to_json() for result in results},
    }
    path = _REPOSITORY_ROOT / _RESULT_FILE

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_install.format_json(value), encoding=_ENCODING)


def _parse_arguments(arguments: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the hook checks through the Codex CLI installed here.")

    parser.add_argument(
        "--record",
        action="store_true",
        help=f"when every case passes, write {_RESULT_FILE} and point the {_ENVIRONMENT} rows of tool-coverage.json at it",
    )
    parser.add_argument("cases", nargs="*", help=f"cases to run (default: all): {', '.join(_CASE_NAMES)}")
    parsed = parser.parse_args(arguments)
    unknown = sorted(set(parsed.cases) - set(_CASE_NAMES))

    if parsed.record and parsed.cases:
        parser.error("--record runs every case, so it takes no case names")
    elif unknown:
        parser.error(f"no such case: {', '.join(unknown)}")
    else:
        return parsed


def main(arguments: Sequence[str]) -> int:
    options = _parse_arguments(arguments)
    codex = Path(shutil.which(_install.CODEX_TOOL) or _install.CODEX_TOOL).resolve()
    version = _read_codex_version(codex)
    coverage = _make_coverage(_CASES, version)
    cases = [case for case in _CASES if not options.cases or case.name in options.cases]
    results = _run_cases(cases, codex, coverage)
    passed = all(result.passed for result in results)

    if options.record:
        if passed:
            _write_results(results, version, coverage)
            _record_coverage(version)
        else:
            print(_NOT_RECORDED, file=sys.stderr)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
