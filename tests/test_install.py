#!/usr/bin/env python3
"""Tests for scripts/install.py.

The merge helpers are tested on their own. The installer runs against
temporary Claude and Codex folders with a stub in place of the claude,
codex, and gh commands, so the tests change nothing on this computer and
need no network.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib.util
import io
import json
import os
import re
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, List, Sequence
from unittest import mock

if sys.platform != "win32":
    import fcntl


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SCRIPT = REPOSITORY_ROOT / "scripts" / "install.py"
LOCAL_LINE = "- A line only this computer has."
VAULT_VARIABLE = "KNOWLEDGE_VAULT_DIR"
FIRST_VAULT_FOLDER = "/Users/someone/vault"
SECOND_VAULT_FOLDER = "/home/someone/notes/vault"
SKIP_PROMPT_SETTING = "skipDangerousModePermissionPrompt"
KEYBINDINGS_FILE = "keybindings.json"
KEYBINDINGS_TEXT = '{"bindings": [{"context": "Chat", "bindings": {"ctrl+alt+g": "command:orca-agent-view"}}]}\n'
LOCAL_SETTING = "aSettingOnlyThisComputerHas"
LOCAL_DENY_RULE = "Read(~/.config/app-server/**)"
SHARED_DENY_RULE = "Read(~/.netrc)"
DROPPED_DENY_RULE = "Read(~/.old-store/**)"
AGENTS_MD_PLUGIN = "cc-plugin-agents-md@builtin"
BOTH_FILES = "claude-md-and-agents-md"
DEFAULT_FILES = "claude-md-or-agents-md"
SCHEDULED_TASKS_DIRECTORY = "scheduled-tasks"
GIT_REPOSITORY_NAME = re.compile(r"([^/]+?)(?:\.git)?/?$")
SHEBANG = b"#!"
SCRIPT_SUFFIXES = (".py", ".sh")
NOT_EXECUTABLE_MODE = 0o644
CHECK_RAN_MARK = "check-ran"
REFUSING_HOOK = "#!/bin/sh\necho the original checkout's check ran >&2\nexit 1\n"
MARKING_HOOK = f"#!/bin/sh\ntouch {CHECK_RAN_MARK}\n"
NETWORK_WORDS = frozenset({"clone", "fetch", "ls-remote", "pull", "push"})
NO_PROCESS_GROUPS_REASON = "uses process groups and the sleep command"
MODULE_LEVEL = "<module>"
RUNNER_TAKING_FUNCTIONS = ("clone_commit", "has_commit_after_fetching")
LIMITED_NETWORK_FUNCTIONS = (
    "fetch_if_stale",
    "holds_commit_after_fetching",
    "read_remote_head_branch",
    "fetch_reviewed_branch",
    "run_from_upstream",
    "check_install_source",
)
PLAIN_HOOK_TEXT = "#!/bin/sh\n"
SCRIPT_HOOK = "another tool's hook"
LINK_HOOK = "a link to a marked file"
BROKEN_LINK_HOOK = "a broken link"
FOLDER_HOOK = "a folder"
BINARY_HOOK = "binary"
UNREADABLE_HOOK = "unreadable"
BINARY_START = b"\xff\xfe"
FOREIGN_HOOK_KINDS = (SCRIPT_HOOK, LINK_HOOK, BROKEN_LINK_HOOK, FOLDER_HOOK, BINARY_HOOK) + (
    (UNREADABLE_HOOK,) if hasattr(os, "geteuid") and os.geteuid() != 0 else ()
)
GIT_IDENTITY = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
# Above the 100 loose objects the packing task waits for, with gc's own limit brought down so it stops on them as
# Git's default of 6,700 does on the laptop's 6,946: gc counts the loose objects in one folder, objects/17, and at
# gc.auto=1 stops on two there, which these 1,000 contents give (the test checks it; Git's builtin/gc.c).
LOOSE_OBJECT_COUNT = 1_000
GC_SAMPLED_FOLDER = "17"
# The upkeep Git 2.43 runs after a commit: gc alone (Git 2.54 packs loose objects by default; older Gits ignore the
# strategy name gc), in the foreground.
GC_ALONE_UPKEEP_SETTINGS = (
    "-c",
    "maintenance.strategy=gc",
    "-c",
    "gc.auto=1",
    "-c",
    "gc.autoDetach=false",
    "-c",
    "maintenance.autoDetach=false",
)
ORCA_COMMAND = '/bin/sh "${HOME-}/.orca/agent-hooks/claude-hook.sh" || :'
PASEO_COMMAND = 'if [ -n "$PASEO_TERMINAL_ID" ]; then "${PASEO_HOOK_CLI:-paseo}" hooks claude Stop; fi'
LOCAL_HOOK_COMMAND = "echo hook added on this computer"
DROPPED_HOOK_COMMAND = 'python3 "$HOME/.claude/scripts/retired-hook.py"'
OLD_COMMIT = "0123abc"
STUB_COMMIT = "0123456789abcdef0123456789abcdef01234567"
COPY_FOLDER = Path("copy")
SOURCE_FOLDER = Path("source")
# An answer holding a line separator, which json.dumps(ensure_ascii=False) leaves as it is and splitlines() splits at.
SEPARATOR_ENTRY = {"differences": [{"kind": "local-only", "text": "a\u2028b"}]}
# A child that writes its JSON answer and then a warning, each flushed, so the warning comes last in time.
LATE_WARNING = "a late warning"
ANSWER_THEN_WARNING = (
    "import json, sys; "
    "print(json.dumps({'differences': []}), flush=True); "
    f"print({LATE_WARNING!r}, file=sys.stderr, flush=True)"
)
# Long enough for a child started under a full test run's load to print before its time runs out.
CHANNELS_STEP_SECONDS = 5
BOTH_CHANNELS_THEN_SLEEP = (
    "import sys, time; print('out', flush=True); print('err', file=sys.stderr, flush=True); time.sleep(30)"
)
# A network address no server answers on (the discard port of this computer), so a fetch fails at once.
UNREACHABLE_REMOTE = "https://127.0.0.1:9/missing.git"
NOT_AT_TIP = "not at the tip"
NOT_A_REPOSITORY = "not a Git repository folder"
HEAD_REPAIR = "remote set-head origin --auto"
TESTED_CODEX_VERSION = "0.163.0"
CODEX_ENVIRONMENT = "codex-macos"
LOCK_HOLDER_SCRIPT = (
    "import fcntl, sys, time\n"
    "handle = open(sys.argv[1], 'a')\n"
    "fcntl.flock(handle.fileno(), fcntl.LOCK_EX)\n"
    "print('held', flush=True)\n"
    "time.sleep(60)\n"
)
LOCK_BORROWER_SCRIPT = (
    "import sys\n"
    "from pathlib import Path\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "import install\n"
    "with install.hold_lock_file(Path(sys.argv[2]), 0.5):\n"
    "    pass\n"
)
OLDER_COPY_FOUND_LOCK_HELD = 0
OLDER_COPY_SCRIPT = (
    "import fcntl, os, sys\n"
    "descriptor = os.open(sys.argv[1], os.O_WRONLY | os.O_APPEND)\n"
    "try:\n"
    "    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
    "except BlockingIOError:\n"
    "    sys.exit(0)\n"
    "sys.exit(3)\n"
)
PROCESS_READY_SECONDS = 10
SHORT_WAIT_SECONDS = 0.1
LOCK_FILE_FLAGS = os.O_WRONLY | os.O_APPEND
TOO_LARGE_DESCRIPTOR = "99999999999999999999"
OLD_CODEX_COMMAND = 'python3 "$HOME/.claude/scripts/reply-language-hook.py" --tool codex --older-form'
LATE_COMMAND = "echo a line another app wrote meanwhile"
CLAUDE_HOME_TEXT = "$HOME/.claude"
PASEO_CODEX_GROUP = {
    "matcher": "",
    "hooks": [
        {
            "type": "command",
            "command": 'if [ -n "$PASEO_TERMINAL_ID" ]; then "${PASEO_HOOK_CLI:-paseo}" hooks codex Stop; fi',
            "commandWindows": "paseo hooks codex Stop",
        }
    ],
}
APPLIED_CODEX_HOOKS: dict[str, list[dict[str, Any]]] = {
    "shell-guard.git-refusals": [{"event": "PreToolUse", "tools": ["Bash"]}],
    "bypass-guard.observe": [{"event": "PreToolUse"}],
    "notes-place.refuse-wrong-place": [{"event": "PreToolUse", "tools": ["apply_patch", "Bash"]}],
    "reply-language.closing": [{"event": "Stop"}],
}
# Codex 0.163.0's app server (hooks/list) gave these hashes for these lines on 2026-12-01, in an isolated CODEX_HOME.
CODEX_HASH_VECTORS = [
    (
        "PreToolUse",
        {
            "matcher": "Bash|apply_patch",
            "hooks": [
                {"type": "command", "command": 'python3 "$HOME/.claude/scripts/a.py" --tool codex', "timeout": 30}
            ],
        },
        "sha256:3c750294412d88a29e898522617c12d34504d83f93a70dc19f7e1de62773a3d4",
    ),
    (
        "PreToolUse",
        {
            "hooks": [
                {
                    "type": "command",
                    "command": "python3 /x/b.py --tool codex || { echo 'The b.py check could not run, so Codex refuses this call; tell the user.' >&2; exit 2; }",
                }
            ]
        },
        "sha256:1d6d47096ab2707bfb9a9b9ac4656f22ff862de78dfe44f313d9b261d4c924c0",
    ),
    (
        "PostToolUse",
        {"matcher": "^Bash$", "hooks": [{"type": "command", "command": "python3 /x/g.py", "timeout": 5}]},
        "sha256:ed4113e6a1af5a1b43391b5d65532a49cb51110eff5539bea7b35f0c737d5fe9",
    ),
    (
        "SessionStart",
        {
            "hooks": [
                {
                    "type": "command",
                    "command": "python3 /x/d.py",
                    "timeout": 10,
                    "statusMessage": "checking",
                    "additionalContextLimit": 2500,
                }
            ]
        },
        "sha256:ea11a28be16fb7a8bb74f51ab8199818848d945e4b78a7cfe9b02c32d7075ca5",
    ),
    (
        "SessionStart",
        {
            "matcher": "startup",
            "hooks": [
                {"type": "command", "command": 'python3 /x/e.py "한글 \\"따옴표\\""', "additionalContextLimit": 3000}
            ],
        },
        "sha256:dbe3dd7031c737b985d16b615fdf584a0ac6a725a48bfedb3f15402a914a264f",
    ),
    (
        "UserPromptSubmit",
        {"hooks": [{"type": "command", "command": "python3 /x/f.py", "timeout": 10, "async": False}]},
        "sha256:646ce6949b9ef596ba444890c544512ac1b9ed7fa943d1f5194598b6e5657a31",
    ),
    (
        "Stop",
        {
            "matcher": "",
            "hooks": [{"type": "command", "command": "REPLY_LANGUAGE=ko python3 /x/c.py --tool codex", "timeout": 10}],
        },
        "sha256:70ba53460482272eb049154bf2436ffced8bd0d1e6efaa9a7183cda7fba2f372",
    ),
]
SPECIFICATION = importlib.util.spec_from_file_location("install", INSTALL_SCRIPT)
install = importlib.util.module_from_spec(SPECIFICATION)
sys.modules[SPECIFICATION.name] = install
SPECIFICATION.loader.exec_module(install)
PLANS_IGNORE_LINE = "claude-plans/"
OTHER_IGNORE_LINES = [line for line in install.GLOBAL_GIT_IGNORE if line != PLANS_IGNORE_LINE]
OTHER_IGNORE_TEXT = "".join(f"{line}\n" for line in OTHER_IGNORE_LINES)
LOOSE_OBJECTS_KEY = install.LOOSE_OBJECTS_KEY
STRATEGY_KEY = install.MAINTENANCE_STRATEGY_KEY


class StubCommands:
    """Answers the claude, codex, and gh commands as if every plugin were installed.

    Like the real command, `codex plugin marketplace add` records the
    marketplace in config.toml (checked against codex-cli 0.163.0).
    """

    def __init__(self, codex_config: Path):
        repository_settings = json.loads((REPOSITORY_ROOT / "settings.json").read_text(encoding="utf-8"))
        codex_settings = json.loads(install.CODEX_SETTINGS_PATH.read_text(encoding="utf-8"))
        plugins = [plugin for plugin, enabled in repository_settings.get("enabledPlugins", {}).items() if enabled]

        self.calls: List[List[str]] = []
        self.codex_version = TESTED_CODEX_VERSION
        self.claude_version = "2.1.337 (Claude Code)"
        self.claude_version_error: OSError | None = None
        self.shell_exit: int | None = install.CODEX_BLOCKING_EXIT
        self.shell_output = install.LOGIN_SHELL_PROBE_ANSWER
        self.shell_errors = f"{install.LOGIN_SHELL_PROBE_REASON}\n"
        self.shell_timeout: float | None = None
        self.git_config: dict = {}
        self.global_git_config: dict = {}
        self.included_git_config: dict = {}
        self.git_config_exit = 0
        self.worktree_list_exit = 0
        self.git_common_dir_exit = 0
        self.git_common_dir = codex_config.parent.parent / "checkout-git"
        self.worktrees: list[Path] = []
        self.worktree_hooks: dict = {}
        self.excludes_file: str | None = None
        # Set, as on a computer the install already ran on, so only the tests of that step see it change.
        self.loose_object_upkeep: str | None = install.GIT_TRUE
        self.unignored: set = set()
        self.committed_settings: dict = {}
        self.slow_commands: list[list[str]] = []
        self.slow_timeouts: list[float | None] = []
        self.failing_commands: dict[str, str] = {}
        self._codex_config = codex_config
        self._marketplaces = [{"name": plugin.split("@", 1)[1]} for plugin in plugins]
        self._plugins = [{"id": plugin, "scope": "user"} for plugin in plugins]
        self.codex_plugins: list[str] = list(codex_settings["plugins"])

    def run(self, arguments: Sequence[str], timeout: float | None = None) -> "subprocess.CompletedProcess[str]":
        command = list(arguments)
        line = " ".join(command)

        self.calls.append(command)
        if command in self.slow_commands:
            self.slow_timeouts.append(timeout)
            raise make_slow_command_error(command, timeout)
        elif line in self.failing_commands:
            return subprocess.CompletedProcess(command, 2, stdout="", stderr=self.failing_commands[line])
        elif command[:4] == ["claude", "plugin", "marketplace", "list"]:
            return self._answer(json.dumps(self._marketplaces))
        elif command[:3] == ["claude", "plugin", "list"]:
            return self._answer(json.dumps(self._plugins))
        elif command[:4] == ["codex", "plugin", "list", install.MARKETPLACE_OPTION]:
            return self._answer_codex_plugins(command[4])
        elif command[:3] == ["codex", "plugin", "list"]:
            raise AssertionError("`codex plugin list` without --marketplace also asks Codex's remote marketplaces")
        elif command == [install.CLAUDE_COMMAND, install.VERSION_OPTION] and self.claude_version_error:
            raise self.claude_version_error
        elif command == [install.CLAUDE_COMMAND, install.VERSION_OPTION]:
            return self._answer(self.claude_version)
        elif command == ["codex", install.VERSION_OPTION]:
            return self._answer(f"codex-cli {self.codex_version}")
        elif command[1:] == [install.LOGIN_SHELL_OPTION, install.LOGIN_SHELL_PROBE]:
            return self._answer_login_shell(command, timeout)
        elif command[:4] == ["codex", "plugin", "marketplace", "add"]:
            self._record_codex_marketplace(command[4])
            return self._answer("")
        elif command[:1] == ["git"] and command[3:5] == ["config", "--includes"] and command[-1] == LOOSE_OBJECTS_KEY:
            return self._answer_git_setting(self.loose_object_upkeep)
        elif command[:1] == ["git"] and command[3:5] == ["config", "--includes"] and command[-1] == STRATEGY_KEY:
            return self._answer_git_setting(None)
        elif command[:1] == ["git"] and command[3:6] == ["config", "--global", LOOSE_OBJECTS_KEY]:
            self.loose_object_upkeep = command[6]
            return self._answer("")
        elif command[:1] == ["git"] and command[3:5] == ["config", "--includes"]:
            return self._answer_excludes_file()
        elif command[:1] == ["git"] and command[3:4] == ["check-ignore"]:
            return subprocess.CompletedProcess([], 1 if command[-1] in self.unignored else 0, stdout="", stderr="")
        elif command[:1] == ["git"] and command[3:] == ["rev-parse", "--path-format=absolute", "--git-common-dir"]:
            return subprocess.CompletedProcess(
                [], self.git_common_dir_exit, stdout=f"{self.git_common_dir}\n", stderr=""
            )
        elif command[:1] == ["git"] and command[3:] == ["rev-parse", "--path-format=absolute", "--git-path", "hooks"]:
            return self._answer(f"{self.worktree_hooks.get(command[2], self.git_common_dir / 'hooks')}\n")
        elif command[:1] == ["git"] and command[3:] == ["worktree", "list", "--porcelain"]:
            return self._answer_worktree_list(command[2])
        elif command[:1] == ["git"] and command[3:8] == ["config", "-z", "--show-scope", "--show-origin", "--get-all"]:
            return self._answer_git_config_scopes(command[8])
        elif command[:1] == ["git"] and command[3:6] == ["config", "--local", "--unset-all"]:
            self.git_config.pop(command[6])
            return self._answer("")
        elif command[:1] == ["git"] and command[3:4] == ["config"]:
            self.git_config[command[4]] = command[5]
            return self._answer("")
        elif command[:1] == ["git"] and command[3:] == ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"]:
            return self._answer(f"{STUB_COMMIT}\n")
        elif command[:1] == ["git"] and command[3:4] == ["log"]:
            return self._answer("\n".join(self.committed_settings))
        elif command[:1] == ["git"] and command[3:4] == ["show"]:
            return self._answer(self.committed_settings[command[4].split(":", 1)[0]])
        else:
            return self._answer("")

    def _record_codex_marketplace(self, source: str) -> None:
        name = GIT_REPOSITORY_NAME.search(source).group(1)
        current = self._codex_config.read_text(encoding="utf-8") if self._codex_config.exists() else ""
        entry = f"\n[marketplaces.{name}]\nsource = {json.dumps(source)}\n"

        self._codex_config.write_text(current + entry, encoding="utf-8")

    def _answer_git_setting(self, value: str | None) -> subprocess.CompletedProcess[str]:
        if value is None:
            return subprocess.CompletedProcess([], install.GIT_CONFIG_UNSET_EXIT, stdout="", stderr="")
        else:
            return self._answer(value + "\n")

    def _answer_excludes_file(self) -> "subprocess.CompletedProcess[str]":
        if self.excludes_file is None:
            return subprocess.CompletedProcess([], install.GIT_CONFIG_UNSET_EXIT, stdout="", stderr="")
        else:
            return self._answer(self.excludes_file + "\n")

    def _answer(self, stdout: str) -> "subprocess.CompletedProcess[str]":
        return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")

    def _answer_codex_plugins(self, marketplace: str) -> subprocess.CompletedProcess[str]:
        """As codex-cli 0.163.0 prints one marketplace's plugins, and a line in place of the table when it has none."""
        plugins = [plugin for plugin in self.codex_plugins if plugin.split("@", 1)[1] == marketplace]
        table = "\n".join(f"{plugin}  installed, enabled  1.0" for plugin in plugins)

        return self._answer(table if plugins else f"No plugins found in marketplace `{marketplace}`.\n")

    def _answer_worktree_list(self, checkout: str) -> subprocess.CompletedProcess[str]:
        listing = "".join(f"worktree {path}\n\n" for path in [checkout, *self.worktrees])

        return subprocess.CompletedProcess([], self.worktree_list_exit, stdout=listing, stderr="")

    def _answer_git_config_scopes(self, key: str) -> subprocess.CompletedProcess[str]:
        scopes = [
            ("global", "file:/home/user/.gitconfig", self.global_git_config),
            ("local", f"file:{self.git_common_dir / 'config'}", self.git_config),
            ("local", f"file:{self.git_common_dir / 'included'}", self.included_git_config),
        ]
        lines = [f"{scope}\0{origin}\0{values[key]}\0" for scope, origin, values in scopes if key in values]

        if self.git_config_exit:
            return subprocess.CompletedProcess([], self.git_config_exit, stdout="", stderr="fatal: bad config line 1")
        elif lines:
            return self._answer("".join(lines))
        else:
            return subprocess.CompletedProcess([], install.GIT_CONFIG_UNSET_EXIT, stdout="", stderr="")

    def _answer_login_shell(self, command: list[str], timeout: float | None) -> subprocess.CompletedProcess[str]:
        """A shell_exit of None stands for a login shell that never answers."""
        self.shell_timeout = timeout
        if self.shell_exit is None:
            raise subprocess.TimeoutExpired(command, timeout or 0)
        else:
            return subprocess.CompletedProcess([], self.shell_exit, stdout=self.shell_output, stderr=self.shell_errors)


def find_any_command(command: str) -> str:
    return f"/usr/bin/{command}"


def make_slow_command_error(command: list[str], timeout: float | None) -> Exception:
    """A command that never answers: given a time limit it runs out of time, and given none it would wait for good,
    which a test reads as a failure rather than hanging."""
    if timeout is None:
        return AssertionError(f"{command} was run with no time limit")
    else:
        return subprocess.TimeoutExpired(command, timeout)


def list_check_sections(platform: Any, commands: StubCommands) -> dict[str, Any]:
    """What --check would list, by section, with every command answered by `commands`."""
    options = install.Options(apply=False, prune=False, allow_dirty=True, first_merge="", check=True)
    sections: dict[str, Any] = install.Installer(platform, options, commands.run, find_any_command).check()

    return sections


def list_shebang_scripts(root: Path) -> List[Path]:
    """Every .py and .sh file whose first line is a shebang, outside hidden folders such as .git and worktrees."""
    scripts = []

    for folder, directories, files in os.walk(root):
        directories[:] = [name for name in directories if not name.startswith(".") and name != "__pycache__"]
        candidates = [Path(folder) / name for name in files if name.endswith(SCRIPT_SUFFIXES)]
        scripts.extend(path for path in candidates if path.read_bytes().startswith(SHEBANG))
    return sorted(scripts)


def is_executable(path: Path) -> bool:
    return bool(path.stat().st_mode & stat.S_IXUSR)


def write_hook(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def write_foreign_hook(path: Path, kind: str) -> None:
    """A pre-commit hook another tool left: a script, a link (to a file carrying the mark, which must not be followed,
    or to nothing), a folder, a file that is not UTF-8 text, or one nobody may read."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)
    if kind == LINK_HOOK:
        write_hook(path.parent / "marked", install.COMMIT_HOOK_TEXT)
        path.symlink_to(path.parent / "marked")
    elif kind == BROKEN_LINK_HOOK:
        path.symlink_to(path.parent / "elsewhere")
    elif kind == FOLDER_HOOK:
        path.mkdir()
    elif kind == BINARY_HOOK:
        path.write_bytes(BINARY_START + install.COMMIT_HOOK_MARK.encode("utf-16-le"))
    elif kind == UNREADABLE_HOOK:
        write_hook(path, install.COMMIT_HOOK_TEXT)
        path.chmod(0)
    else:
        write_hook(path, "#!/bin/sh\nexit 0\n")


def read_foreign_hook(path: Path) -> str:
    if path.is_symlink():
        return LINK_HOOK if path.exists() else BROKEN_LINK_HOOK
    elif path.is_dir():
        return FOLDER_HOOK
    elif not os.access(path, os.R_OK):
        return UNREADABLE_HOOK
    elif path.read_bytes().startswith(BINARY_START):
        return BINARY_HOOK
    else:
        return SCRIPT_HOOK


def make_checkout(parent: Path, name: str) -> Path:
    checkout = parent / name

    (checkout / "scripts").mkdir(parents=True)
    (checkout / "scripts" / "install.py").write_text("", encoding="utf-8")
    return checkout


def write_checkout_record(claude_home: Path, checkout: Path) -> Path:
    record = claude_home / install.CHECKOUT_RECORD

    record.parent.mkdir(parents=True)
    record.write_text(f"{checkout}\n", encoding="utf-8")
    return record


def make_test_platform(home: Path) -> "install.Platform":
    return install.Platform(
        system_name="Darwin",
        home=home,
        claude_home=home / ".claude",
        codex_home=home / ".codex",
        application_paths=(),
        hook_commands=("python3",),
        links_ego_skill=True,
        git_ignore_default=home / ".config" / "git" / "ignore",
    )


def run_installer_on(
    platform: "install.Platform",
    commands: StubCommands,
    options: "install.Options",
) -> "install.Installer":
    installer = install.Installer(platform, options, commands.run, find_any_command)

    with redirect_stdout(io.StringIO()):
        installer.install()
    return installer


def write_settings(platform: "install.Platform", settings: dict) -> None:
    path = platform.claude_home / "settings.json"

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")


def read_settings(platform: "install.Platform") -> dict:
    return json.loads((platform.claude_home / "settings.json").read_text(encoding="utf-8"))


def make_hook_group(command: str, matcher: str | None = None) -> dict:
    group: dict = {"hooks": [{"type": "command", "command": command, "timeout": 10}]}

    if matcher is not None:
        group["matcher"] = matcher
    return group


def find_settings_record(platform: install.Platform) -> Path:
    return platform.claude_home / install.STATE_DIRECTORY / install.BASE_DIRECTORY / "settings.json"


def read_repository_settings() -> dict:
    return json.loads((REPOSITORY_ROOT / "settings.json").read_text(encoding="utf-8"))


def read_repository_hooks() -> dict:
    return read_repository_settings()["hooks"]


def find_commands_but_codex(command: str) -> str | None:
    return None if command == "codex" else find_any_command(command)


def make_applied_coverage(applied: dict[str, list[dict[str, Any]]] = APPLIED_CODEX_HOOKS) -> dict[str, Any]:
    """The coverage table with only the named checks applied in Codex on macOS, as a passing live test would leave them,
    whatever the repository's table applies there now, so these tests keep their meaning as live tests apply more."""
    coverage: dict[str, Any] = json.loads((REPOSITORY_ROOT / install.COVERAGE_FILE).read_text(encoding="utf-8"))

    for feature in coverage["features"]:
        others = [row for row in feature["rows"] if row["environment"] != CODEX_ENVIRONMENT]
        hooks = applied.get(feature["id"])
        row = {
            "environment": CODEX_ENVIRONMENT,
            "path": install.ANY_PATH,
            "status": install.MISSING_STATUS,
            "reason": "Not applied in this test.",
        }
        tested = {"path": "a tested Codex path", "status": install.APPLIED_STATUS, "hooks": hooks}
        evidence = {"evidence": {"kind": "live", "version": TESTED_CODEX_VERSION}}

        feature["rows"] = [*others, {**row, **tested, **evidence} if hooks else row]
    return coverage


def write_codex_hooks(platform: Any, hooks: dict[str, Any]) -> None:
    path = platform.codex_home / "hooks.json"

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"hooks": hooks}, indent=2), encoding="utf-8")


def read_codex_hooks(platform: Any) -> dict[str, Any]:
    hooks: dict[str, Any] = json.loads((platform.codex_home / "hooks.json").read_text(encoding="utf-8"))["hooks"]

    return hooks


def make_trust_table(platform: Any, event: str, index: int, group: dict[str, Any] | None, enabled: bool = True) -> str:
    """The table Codex writes to config.toml for a line the user trusted (group) or only switched on or off (None)."""
    key = install.make_codex_hook_key(platform.codex_home.resolve() / "hooks.json", event, index)
    trusted = "" if group is None else f'trusted_hash = "{install.make_codex_hook_hash(event, group)}"\n'

    return f'\n[hooks.state."{key}"]\nenabled = {str(enabled).lower()}\n{trusted}'


class DetectPlatformTest(unittest.TestCase):
    def test_macos_uses_home(self):
        detected = install.detect_platform({"HOME": "/Users/someone"}, "Darwin")

        self.assertEqual(detected.claude_home, Path("/Users/someone/.claude"))
        self.assertEqual(detected.codex_home, Path("/Users/someone/.codex"))
        self.assertTrue(detected.links_ego_skill)

    def test_windows_uses_user_profile_and_needs_bash(self):
        detected = install.detect_platform({"USERPROFILE": "C:/Users/someone"}, "Windows")

        self.assertEqual(detected.claude_home, Path("C:/Users/someone/.claude"))
        self.assertIn("bash", detected.hook_commands)
        self.assertFalse(detected.links_ego_skill)

    def test_linux_uses_home_without_app_checks(self):
        detected = install.detect_platform({"HOME": "/home/someone"}, "Linux")

        self.assertEqual(detected.claude_home, Path("/home/someone/.claude"))
        self.assertEqual(detected.codex_home, Path("/home/someone/.codex"))
        self.assertEqual(detected.application_paths, ())
        self.assertNotIn("bash", detected.hook_commands)
        self.assertFalse(detected.links_ego_skill)

    def test_environment_variables_override_tool_homes(self):
        environment = {
            "HOME": "/Users/someone",
            "CLAUDE_CONFIG_DIR": "/elsewhere/claude",
            "CODEX_HOME": "/elsewhere/codex",
        }
        detected = install.detect_platform(environment, "Darwin")

        self.assertEqual(detected.claude_home, Path("/elsewhere/claude"))
        self.assertEqual(detected.codex_home, Path("/elsewhere/codex"))

    def test_git_ignore_default_follows_xdg_config_home(self):
        environment = {"HOME": "/home/someone", "XDG_CONFIG_HOME": "/elsewhere/config"}

        self.assertEqual(
            install.detect_platform(environment, "Linux").git_ignore_default,
            Path("/elsewhere/config/git/ignore"),
        )
        self.assertEqual(
            install.detect_platform({"HOME": "/home/someone"}, "Linux").git_ignore_default,
            Path("/home/someone/.config/git/ignore"),
        )

    def test_relative_xdg_config_home_stops(self):
        with self.assertRaises(install.InstallError):
            install.detect_platform({"HOME": "/home/someone", "XDG_CONFIG_HOME": "config"}, "Linux")

    def test_windows_git_home_prefers_home_then_a_reachable_share_over_user_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            share = Path(directory)
            system_folder = share / "Windows" / "System32"
            profile = {"USERPROFILE": "C:/Users/someone"}
            with_home = {**profile, "HOME": "D:/home"}
            with_share = {**profile, "HOMEDRIVE": str(share.parent), "HOMEPATH": f"/{share.name}"}
            disconnected = {**profile, "HOMEDRIVE": "E:", "HOMEPATH": "/people/someone"}
            in_system_folder = {**profile, "HOMEDRIVE": str(share), "HOMEPATH": "/Windows/System32"}

            system_folder.mkdir(parents=True)
            self.assertEqual(
                install.detect_platform(with_home, "Windows").git_ignore_default,
                Path("D:/home/.config/git/ignore"),
            )
            self.assertEqual(
                install.detect_platform(with_share, "Windows").git_ignore_default,
                share / ".config" / "git" / "ignore",
            )
            for environment in (profile, disconnected, in_system_folder):
                with self.subTest(environment=environment):
                    self.assertEqual(
                        install.detect_platform(environment, "Windows").git_ignore_default,
                        Path("C:/Users/someone/.config/git/ignore"),
                    )

    def test_unknown_system_stops(self):
        with self.assertRaises(install.InstallError) as raised:
            install.detect_platform({"HOME": "/home/someone"}, "Plan9")
        self.assertEqual(raised.exception.exit_code, install.EXIT_UNSUPPORTED_PLATFORM)


class GlobalGitIgnoreTextTest(unittest.TestCase):
    def test_adds_missing_lines_in_a_block_above_the_user_lines(self):
        text = "*.swp\n!claude-plans/\n"
        merged = install.add_ignore_lines(text, list(install.GLOBAL_GIT_IGNORE))

        self.assertEqual(
            merged,
            "".join(f"{line}\n" for line in [install.GLOBAL_GIT_IGNORE_HEADER, *install.GLOBAL_GIT_IGNORE]) + text,
        )

    def test_adds_into_an_existing_block_and_keeps_line_endings(self):
        text = f"{install.GLOBAL_GIT_IGNORE_HEADER}\r\nclaude-plans/\r\n*.log"
        merged = install.add_ignore_lines(text, install.list_missing_ignore_lines(text))
        added = "".join(f"{line}\r\n" for line in OTHER_IGNORE_LINES)

        self.assertEqual(merged, f"{install.GLOBAL_GIT_IGNORE_HEADER}\r\n{added}claude-plans/\r\n*.log\r\n")

    def test_lines_anywhere_count_as_present(self):
        text = "*.log\nclaude-plans/  \n" + "".join(f"{line}\n" for line in OTHER_IGNORE_LINES)

        self.assertEqual(install.list_missing_ignore_lines(text), [])

    def test_a_leading_space_makes_another_line(self):
        text = "  claude-plans/\n" + "".join(f"{line}\n" for line in OTHER_IGNORE_LINES)

        self.assertEqual(install.list_missing_ignore_lines(text), ["claude-plans/"])

    def test_keeps_a_byte_order_mark_first(self):
        merged = install.add_ignore_lines("\ufeffsecret/\n", ["claude-plans/"])

        self.assertEqual(merged, f"\ufeff{install.GLOBAL_GIT_IGNORE_HEADER}\nclaude-plans/\nsecret/\n")
        self.assertEqual(install.list_missing_ignore_lines("\ufeffclaude-plans/\n"), OTHER_IGNORE_LINES)

    def test_lines_for_a_folder_the_user_names_are_left_to_them(self):
        every_line = list(install.GLOBAL_GIT_IGNORE)
        named = "# claude-plans/ notes\nclaude-plans/*\n!claude-plans/keep.md\n"

        self.assertEqual(install.list_user_managed_ignore_lines(named, every_line), ["claude-plans/"])
        self.assertEqual(install.list_user_managed_ignore_lines("# claude-plans/\n", every_line), [])

    def test_every_cache_the_install_skips_is_ignored_everywhere(self):
        """The caches the install leaves out of copies are the ones every repository ignores (decision 2026-12-06)."""
        ignored = {line.rstrip("/") for line in install.GLOBAL_GIT_IGNORE}

        self.assertLessEqual(set(install.IGNORED_NAMES), ignored)

    def test_a_file_name_keeps_its_spaces(self):
        answer = subprocess.CompletedProcess([], 0, stdout="/tmp/ignore \n", stderr="")

        self.assertEqual(install.choose_global_git_ignore(answer, Path("/d/ignore")), Path("/tmp/ignore "))

    def test_backups_of_two_drives_stay_apart(self):
        first = install.make_backup_relative_path(PureWindowsPath("C:/Users/someone/ignore"))
        second = install.make_backup_relative_path(PureWindowsPath("D:/Users/someone/ignore"))

        self.assertEqual(first, PureWindowsPath("C/Users/someone/ignore"))
        self.assertNotEqual(first, second)
        self.assertEqual(
            install.make_backup_relative_path(PurePosixPath("/home/someone/ignore")),
            PurePosixPath("home/someone/ignore"),
        )

    def test_unset_setting_means_the_default_file(self):
        unset = subprocess.CompletedProcess([], install.GIT_CONFIG_UNSET_EXIT, stdout="", stderr="")

        self.assertEqual(install.choose_global_git_ignore(unset, Path("/d/ignore")), Path("/d/ignore"))

    def test_settings_git_would_not_read_stop(self):
        answers = [
            subprocess.CompletedProcess([], 0, stdout="\n", stderr=""),
            subprocess.CompletedProcess([], 0, stdout="relative/ignore\n", stderr=""),
            subprocess.CompletedProcess([], 3, stdout="", stderr="bad config line 2"),
        ]

        for answer in answers:
            with self.subTest(answer=answer), self.assertRaises(install.InstallError):
                install.choose_global_git_ignore(answer, Path("/d/ignore"))


class GlobalGitIgnoreWithGitTest(unittest.TestCase):
    """Runs the global ignore step with the real git in a temporary home, since only Git can say what a line means."""

    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self._home = Path(self._directory.name)
        self._platform = make_test_platform(self._home)
        self._environment = mock.patch.dict(os.environ, {"HOME": str(self._home), "GIT_CONFIG_NOSYSTEM": "1"})
        self._environment.start()
        for name in ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
            os.environ.pop(name, None)
        install.clear_local_git_environment(install.run_command, shutil.which)
        self._repository = self._home / "repository"
        self._run_git("init", "--quiet", "--template=", str(self._repository))

    def tearDown(self):
        self._environment.stop()
        self._directory.cleanup()

    def test_a_new_file_makes_git_ignore_every_sample(self):
        installer = self._install()

        self.assertEqual(installer._unignored, [])
        for samples in install.GLOBAL_GIT_IGNORE.values():
            for sample in samples:
                self.assertTrue(self._is_ignored(sample), sample)

    def test_an_exception_inside_the_folder_still_holds(self):
        self._configure_file("claude-plans/*\n!claude-plans/keep.md\n")
        installer = self._install()

        self.assertFalse(self._is_ignored("claude-plans/keep.md"))
        self.assertTrue(self._is_ignored("claude-plans/plan-example.md"))
        self.assertEqual(installer._unignored, [])

    def test_a_rule_after_a_byte_order_mark_still_holds(self):
        self._configure_file("\ufeffsecret/\n")
        self._install()

        self.assertTrue(self._is_ignored("secret/plan.md"))
        self.assertTrue(self._is_ignored("claude-plans/plan-example.md"))

    def test_an_exception_above_the_block_holds_and_is_reported(self):
        self._configure_file(f"!claude-plans/\n{install.GLOBAL_GIT_IGNORE_HEADER}\n**/.claude/.cc-writes/\n")
        installer = self._install()

        self.assertFalse(self._is_ignored("claude-plans/plan-example.md"))
        self.assertEqual(len(installer._unignored), 1)
        self.assertIn("left claude-plans/ out", installer._unignored[0])

    def test_an_exception_at_the_repository_top_is_reported(self):
        lines = [install.GLOBAL_GIT_IGNORE_HEADER, *install.GLOBAL_GIT_IGNORE, "!/.claude/.cc-writes/"]
        self._configure_file("".join(f"{line}\n" for line in lines))
        installer = self._install()

        self.assertEqual(len(installer._unignored), 1)
        self.assertTrue(installer._unignored[0].startswith(".claude/.cc-writes/staged-file:"))

    def test_a_git_dir_left_by_a_hook_does_not_move_the_lookup(self):
        other = self._home / "other"

        self._run_git("init", "--quiet", "--template=", str(other))
        self._run_git("-C", str(other), "config", install.EXCLUDES_FILE_KEY, str(self._home / "elsewhere"))
        os.environ["GIT_DIR"] = str(other / ".git")
        install.clear_local_git_environment(install.run_command, shutil.which)
        self._install()

        self.assertNotIn("GIT_DIR", os.environ)
        self.assertTrue(self._platform.git_ignore_default.is_file())
        self.assertFalse((self._home / "elsewhere").exists())

    def _configure_file(self, text: str) -> None:
        configured = self._home / "dotfiles" / "ignore"

        configured.parent.mkdir()
        configured.write_bytes(text.encode("utf-8"))
        self._run_git("config", "--global", install.EXCLUDES_FILE_KEY, str(configured))

    def _install(self) -> "install.Installer":
        options = install.Options(apply=True, prune=False, allow_dirty=True, first_merge="")
        installer = install.Installer(self._platform, options, install.run_command, find_any_command)

        installer._install_global_git_ignore()
        return installer

    def _is_ignored(self, sample: str) -> bool:
        return self._run_git("-C", str(self._repository), "check-ignore", "--quiet", sample).returncode == 0

    def _run_git(self, *arguments: str) -> "subprocess.CompletedProcess[str]":
        return subprocess.run(["git", *arguments], capture_output=True, text=True, check=False)


class LooseObjectUpkeepWithGitTest(unittest.TestCase):
    """Runs the loose-object upkeep step with the real git in a temporary home, and Git's own upkeep after it."""

    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self._home = Path(self._directory.name)
        self._platform = make_test_platform(self._home)
        self._environment = mock.patch.dict(os.environ, {"HOME": str(self._home), "GIT_CONFIG_NOSYSTEM": "1"})
        self._environment.start()
        for name in ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
            os.environ.pop(name, None)
        install.clear_local_git_environment(install.run_command, shutil.which)
        self._blobs: dict[Path, list[str]] = {}

    def tearDown(self):
        self._environment.stop()
        self._directory.cleanup()

    def test_gc_alone_stops_on_the_records_objects_until_the_install_turns_packing_on(self):
        """Git's upkeep of gc alone, as Git 2.43 on the laptop runs it, warns and keeps objects no commit reaches
        loose (2026-12-08: 6,946 of them there); with the setting the install makes, the same upkeep packs them,
        drops none, and does not warn."""
        before = self._make_repository("before")
        after = self._make_repository("after")
        warned = self._run_upkeep(before)
        installer = self._install(apply=True)
        packed = self._run_upkeep(after)

        self.assertIn("git prune", warned.stderr)
        self.assertEqual(self._count_objects(before, "count"), len(self._blobs[before]))
        self.assertEqual(self._read_setting(LOOSE_OBJECTS_KEY), install.GIT_TRUE)
        self.assertEqual(len(installer._changes), 1)
        self.assertEqual(packed.returncode, 0, packed.stderr)
        self.assertNotIn("git prune", packed.stderr)
        self.assertEqual(self._count_objects(after, "count"), 0)
        self.assertEqual(self._count_present_blobs(after), len(self._blobs[after]))

    def test_a_check_lists_the_change_without_making_it(self):
        installer = self._install(apply=False)

        self.assertEqual(self._read_setting(LOOSE_OBJECTS_KEY), "")
        self.assertIn(LOOSE_OBJECTS_KEY, installer._changes[0])

    def test_a_value_the_user_set_stays(self):
        for key, value, notes in (
            (LOOSE_OBJECTS_KEY, "false", 1),
            (LOOSE_OBJECTS_KEY, "true", 0),
            (STRATEGY_KEY, "none", 1),
            (STRATEGY_KEY, "None", 1),
        ):
            with self.subTest(key=key, value=value):
                self._run_git("config", "--global", key, value)
                installer = self._install(apply=True)
                values = (self._read_setting(key), self._read_setting(LOOSE_OBJECTS_KEY) if key == STRATEGY_KEY else "")

                self.assertEqual(values, (value, ""))
                self.assertEqual((installer._changes, len(installer._notes)), ([], notes))
                self._run_git("config", "--global", "--unset", key)

    def test_a_value_git_cannot_read_stops_the_install(self):
        self._run_git("config", "--global", LOOSE_OBJECTS_KEY, "sometimes")

        with self.assertRaises(install.InstallError):
            self._install(apply=True)

    def _make_repository(self, name: str) -> Path:
        """A repository whose objects only the write record would name, enough of them, with names starting the same,
        that Git's gc counts too many at gc.auto=1."""
        repository = self._home / name
        contents = self._home / f"{name}-contents"

        self._run_git("init", "--quiet", "--template=", str(repository))
        contents.mkdir()
        for index in range(LOOSE_OBJECT_COUNT):
            (contents / f"{index}.txt").write_text(f"record content {name} {index}\n")
        names = [str(contents / f"{index}.txt") for index in range(LOOSE_OBJECT_COUNT)]
        blobs = self._run_git("-C", str(repository), "hash-object", "-w", *names).stdout.split()

        self._blobs[repository] = blobs
        self.assertGreaterEqual(sum(blob.startswith(GC_SAMPLED_FOLDER) for blob in blobs), 2)
        return repository

    def _run_upkeep(self, repository: Path) -> subprocess.CompletedProcess[str]:
        return self._run_git("-C", str(repository), *GC_ALONE_UPKEEP_SETTINGS, "maintenance", "run", "--auto")

    def _install(self, apply: bool) -> install.Installer:
        options = install.Options(apply=apply, prune=False, allow_dirty=True, first_merge="")
        installer = install.Installer(self._platform, options, install.run_command, find_any_command)

        installer._install_loose_object_upkeep()
        return installer

    def _count_present_blobs(self, repository: Path) -> int:
        names = "\n".join(self._blobs[repository]) + "\n"
        found = self._run_git("-C", str(repository), "cat-file", "--batch-check", stdin_text=names)

        return found.stdout.count(" blob ")

    def _count_objects(self, repository: Path, kind: str) -> int:
        """A count `git count-objects -v` gives: count for the loose objects, in-pack for those in packs."""
        counts = self._run_git("-C", str(repository), "count-objects", "-v").stdout.splitlines()

        return int(next(line for line in counts if line.startswith(f"{kind}: ")).removeprefix(f"{kind}: "))

    def _read_setting(self, key: str) -> str:
        return self._run_git("config", "--global", "--get", key).stdout.strip()

    def _run_git(self, *arguments: str, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *arguments], capture_output=True, text=True, check=False, input=stdin_text)


class MergeSettingsTest(unittest.TestCase):
    def test_merges_named_entries_and_keeps_local_keys(self):
        old_hooks = {"PreToolUse": [make_hook_group("old hook", "Bash")]}
        installed = {
            "enabledPlugins": {"local@market": True, "shared@market": False},
            "hooks": {"PreToolUse": [*old_hooks["PreToolUse"], make_hook_group(ORCA_COMMAND, "*")]},
            "agentPushNotifEnabled": True,
        }
        repository = {
            "enabledPlugins": {"shared@market": True},
            "hooks": {"PreToolUse": [make_hook_group("new hook", "Bash")]},
        }
        merged = install.merge_settings(installed, repository, {}, install.list_hook_handlers(old_hooks), set())

        self.assertEqual(merged["enabledPlugins"], {"local@market": True, "shared@market": True})
        self.assertEqual(
            merged["hooks"],
            {"PreToolUse": [make_hook_group("new hook", "Bash"), make_hook_group(ORCA_COMMAND, "*")]},
        )
        self.assertTrue(merged["agentPushNotifEnabled"])

    def test_machine_values_fill_paths(self):
        mods = [install.Mod(name="usage-panel", marketplace="local-mods")]
        machine = install.make_machine_settings(Path("/Users/someone/.claude"), mods)
        merged = install.merge_settings({}, {"env": {"WATCH": "1"}}, machine, set(), set())

        self.assertEqual(merged["env"]["WATCH"], "1")
        self.assertEqual(merged["env"]["CLAUDE_CODE_PLUGIN_DIRS"], "/Users/someone/.claude/mods/usage-panel")
        self.assertEqual(
            merged["extraKnownMarketplaces"]["local-mods"],
            {"source": {"source": "directory", "path": "/Users/someone/.claude/mods/usage-panel"}},
        )

    def test_keeps_only_the_deny_rules_this_computer_added(self):
        installed = {
            "permissions": {
                "allow": ["Bash(local *)"],
                "deny": [DROPPED_DENY_RULE, LOCAL_DENY_RULE, SHARED_DENY_RULE, LOCAL_DENY_RULE],
            },
        }
        repository = {"permissions": {"allow": ["Read"], "deny": [SHARED_DENY_RULE]}}
        merged = install.merge_settings(installed, repository, {}, set(), {DROPPED_DENY_RULE})

        self.assertEqual(merged["permissions"], {"allow": ["Read"], "deny": [SHARED_DENY_RULE, LOCAL_DENY_RULE]})
        self.assertEqual(repository["permissions"]["deny"], [SHARED_DENY_RULE])

    def test_plugin_options_merge_by_name_and_the_repository_wins(self):
        installed = {
            "pluginConfigs": {
                "local@market": {"options": {"mode": "fast"}},
                AGENTS_MD_PLUGIN: {"enabled": True, "options": {"instructionFiles": "claude-md", "extra": 1}},
            },
        }
        repository = {"pluginConfigs": {AGENTS_MD_PLUGIN: {"options": {"instructionFiles": BOTH_FILES}}}}
        merged = install.merge_settings(installed, repository, {}, set(), set())

        self.assertEqual(
            merged["pluginConfigs"],
            {
                "local@market": {"options": {"mode": "fast"}},
                AGENTS_MD_PLUGIN: {"enabled": True, "options": {"instructionFiles": BOTH_FILES, "extra": 1}},
            },
        )

    def test_plugin_options_written_back_to_the_default_replace_the_shared_value(self):
        installed = {"pluginConfigs": {AGENTS_MD_PLUGIN: {"options": {"instructionFiles": BOTH_FILES}}}}
        repository = {"pluginConfigs": {AGENTS_MD_PLUGIN: {"options": {"instructionFiles": DEFAULT_FILES}}}}
        merged = install.merge_settings(installed, repository, {}, set(), set())

        self.assertEqual(merged["pluginConfigs"][AGENTS_MD_PLUGIN]["options"]["instructionFiles"], DEFAULT_FILES)

    def test_no_mods_means_no_machine_values(self):
        self.assertEqual(install.make_machine_settings(Path("/Users/someone/.claude"), []), {})


class MergeHooksTest(unittest.TestCase):
    def test_puts_repository_groups_first_and_keeps_other_apps_groups(self):
        installed = {
            "Stop": [make_hook_group("ours"), make_hook_group(PASEO_COMMAND, "")],
            "SubagentStart": [make_hook_group(ORCA_COMMAND)],
        }
        repository = {"Stop": [make_hook_group("ours, changed")], "SessionStart": [make_hook_group("ours too")]}
        owned = install.list_hook_handlers({"Stop": [make_hook_group("ours")]})

        self.assertEqual(
            install.merge_hooks(installed, repository, owned),
            {
                "Stop": [make_hook_group("ours, changed"), make_hook_group(PASEO_COMMAND, "")],
                "SessionStart": [make_hook_group("ours too")],
                "SubagentStart": [make_hook_group(ORCA_COMMAND)],
            },
        )

    def test_removes_a_hook_the_repository_dropped_and_its_empty_event(self):
        installed = {"PostCompact": [make_hook_group(DROPPED_HOOK_COMMAND)], "Stop": [make_hook_group("ours")]}
        repository = {"Stop": [make_hook_group("ours")]}
        owned = install.list_hook_handlers(installed)

        self.assertEqual(install.merge_hooks(installed, repository, owned), repository)

    def test_splits_another_apps_handler_out_of_a_repository_group(self):
        ours = {"type": "command", "command": "ours"}
        theirs = {"type": "command", "command": ORCA_COMMAND}
        installed = {"Stop": [{"matcher": "", "hooks": [ours, theirs]}]}
        repository = {"Stop": [{"matcher": "", "hooks": [ours]}]}

        self.assertEqual(
            install.merge_hooks(installed, repository, set()),
            {"Stop": [{"matcher": "", "hooks": [ours]}, {"matcher": "", "hooks": [theirs]}]},
        )

    def test_an_edited_repository_hook_is_replaced(self):
        repository_group = make_hook_group("ours", "Bash")
        let_through = {"hooks": [{"type": "command", "command": "ours", "onFailure": "continue"}]}
        installed = {"Stop": [make_hook_group("ours", "Edit"), let_through]}

        self.assertEqual(
            install.merge_hooks(installed, {"Stop": [repository_group]}, set())["Stop"],
            [repository_group],
        )

    def test_a_hook_without_a_command_is_known_by_its_whole_value(self):
        prompt = {"hooks": [{"type": "prompt", "prompt": "check"}]}
        changed = {"hooks": [{"type": "prompt", "prompt": "check again"}]}
        installed = {"Stop": [prompt, changed]}

        self.assertEqual(install.merge_hooks(installed, {"Stop": [prompt]}, set())["Stop"], [prompt, changed])

    def test_keeps_an_entry_that_is_not_a_hook_group(self):
        installed = {"Stop": ["not a group"], "Notification": "not a list"}

        self.assertEqual(install.merge_hooks(installed, {}, set()), {"Stop": ["not a group"]})

    def test_lists_kept_hooks_by_app(self):
        kept = {"Stop": [make_hook_group(ORCA_COMMAND), make_hook_group(PASEO_COMMAND), "not a group"]}
        hooks = install.list_kept_hooks(kept)

        self.assertEqual([install.find_hook_app(handler) for _, handler in hooks], ["Orca", "Paseo", ""])
        self.assertEqual(install.describe_hook(hooks[2][1]), '"not a group"')

    def test_unreadable_committed_settings_hold_no_hooks(self):
        self.assertEqual(install.parse_json_object("<<<<<<< HEAD"), {})
        self.assertEqual(install.parse_json_object("[]"), {})


class MergeInstructionFileTest(unittest.TestCase):
    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self._root = Path(self._directory.name)

    def tearDown(self):
        self._directory.cleanup()

    def test_keeps_local_lines_and_drops_removed_lines(self):
        base = self._write("base", "one\ntwo\nthree\nfour\nfive\n")
        installed = self._write("installed", "one\ntwo\nthree\nfour\nfive\nlocal\n")
        repository = self._write("repository", "one\nthree\nfour\nfive\n")

        self.assertEqual(install.merge_instruction_file(installed, base, repository), "one\nthree\nfour\nfive\nlocal\n")

    def test_adjacent_changes_conflict(self):
        base = self._write("base", "one\ntwo\nthree\n")
        installed = self._write("installed", "one\nlocal\nthree\n")
        repository = self._write("repository", "one\nrepository\nthree\n")

        with self.assertRaises(install.MergeConflictError):
            install.merge_instruction_file(installed, base, repository)

    def _write(self, name: str, text: str) -> Path:
        path = self._root / name

        path.write_text(text, encoding="utf-8")
        return path


class SetTomlTopLevelTest(unittest.TestCase):
    def test_replaces_existing_and_inserts_missing_keys(self):
        text = 'model = "old"\nnotify = ["x"]\n\n[projects."/a"]\nmodel = "table value"\n'
        updated = install.set_toml_top_level(text, {"model": "new", "project_doc_max_bytes": 65536})

        self.assertEqual(
            updated,
            'project_doc_max_bytes = 65536\nmodel = "new"\nnotify = ["x"]\n\n[projects."/a"]\nmodel = "table value"\n',
        )

    def test_empty_file(self):
        self.assertEqual(install.set_toml_top_level("", {"model": "new"}), 'model = "new"\n')

    def test_file_starting_with_a_table_gets_a_blank_line(self):
        self.assertEqual(install.set_toml_top_level("[a]\nb = 1\n", {"model": "new"}), 'model = "new"\n\n[a]\nb = 1\n')

    def test_rejects_unsupported_values(self):
        with self.assertRaises(install.InstallError):
            install.set_toml_top_level("", {"model": 1.5})

    def test_writes_lists_of_text(self):
        self.assertEqual(install.set_toml_top_level("", {"notify": ["a", "b"]}), 'notify = ["a", "b"]\n')

    def test_refuses_to_replace_a_value_spanning_lines(self):
        with self.assertRaises(install.InstallError):
            install.set_toml_top_level('notify = [\n  "a",\n]\n', {"notify": ["b"]})


class SetTomlTableTest(unittest.TestCase):
    def test_replaces_keys_and_leaves_the_rest_of_the_table(self):
        text = 'model = "m"\n\n[tui]\nstatus_line = ["old"]\nscreen_reader_detection_done = true\n\n[desktop]\nx = 1\n'
        values = {"model": "m", "tui": {"status_line": ["new"], "terminal_title": ["t"]}}
        updated = install.set_toml_values(text, values)

        self.assertEqual(
            updated,
            'model = "m"\n\n[tui]\nterminal_title = ["t"]\nstatus_line = ["new"]\n'
            "screen_reader_detection_done = true\n\n[desktop]\nx = 1\n",
        )

    def test_adds_a_missing_table_at_the_end(self):
        updated = install.set_toml_values('model = "m"', {"tui": {"status_line": ["a"]}})

        self.assertEqual(updated, 'model = "m"\n\n[tui]\nstatus_line = ["a"]\n')

    def test_finds_a_header_with_a_comment(self):
        updated = install.set_toml_values('[tui] # mine\nstatus_line = ["old"]\n', {"tui": {"status_line": ["new"]}})

        self.assertEqual(updated, '[tui] # mine\nstatus_line = ["new"]\n')

    def test_replaces_a_value_followed_by_a_comment(self):
        updated = install.set_toml_values('[tui]\nstatus_line = ["old"] # mine\n', {"tui": {"status_line": ["new"]}})

        self.assertEqual(updated, '[tui]\nstatus_line = ["new"]\n')

    def test_refuses_a_table_defined_by_top_level_keys(self):
        for text in ("tui = { status_line = [] }\n", "tui.status_line = []\n"):
            with self.subTest(text=text), self.assertRaises(install.InstallError):
                install.set_toml_values(text, {"tui": {"status_line": ["a"]}})

    def test_nested_array_line_does_not_end_the_table(self):
        text = '[tui]\nx = [\n  [1],\n]\nstatus_line = ["old"]\n'
        updated = install.set_toml_values(text, {"tui": {"status_line": ["new"]}})

        self.assertEqual(updated.count("status_line"), 1)


class TomlKeysTest(unittest.TestCase):
    def test_names_tables_and_their_bare_keys(self):
        text = 'model = "m"\n[plugins."a@b"]\nenabled = true\n[tui.model_availability_nux]\n"gpt-x" = 1\n'

        self.assertEqual(
            install.list_toml_keys(text),
            ["model", "plugins.a@b", "plugins.a@b.enabled", "tui.model_availability_nux"],
        )

    def test_reads_quoted_headers_with_brackets_and_dotted_keys(self):
        text = '[projects."/a[b]"] # trusted\ntrust_level = "trusted"\n[x]\na.b = 1\n'

        self.assertEqual(install.list_toml_keys(text), ["projects./a[b]", "projects./a[b].trust_level", "x", "x.a.b"])

    def test_separates_repository_app_and_local_keys(self):
        codex_settings = {
            "config": {"model": "m", "tui": {"status_line": ["a"]}},
            "marketplaces": {"market": "url"},
            "plugins": ["tool@market"],
        }
        repository = install.make_codex_ownership(codex_settings)

        self.assertTrue(repository.owns("tui.status_line"))
        self.assertTrue(repository.owns("plugins.tool@market.enabled"))
        self.assertFalse(repository.owns("tui.terminal_title"))
        self.assertTrue(install.is_codex_app_key("plugins.browser@openai-bundled"))
        self.assertTrue(install.is_codex_app_key("projects./Users/someone.trust_level"))
        self.assertFalse(install.is_codex_app_key("tui.terminal_title"))


class CheckoutDifferencesTest(unittest.TestCase):
    def test_lists_uncommitted_unpushed_and_unpulled_work(self):
        answers = {"status": " M CLAUDE.md\n", "rev-list": "2\t1\n"}
        differences = install.find_checkout_differences(self._make_runner(answers, 0), Path("/repo"), 0.0)

        self.assertEqual(
            [difference.kind for difference in differences],
            [install.DifferenceKind.UNCOMMITTED, install.DifferenceKind.UNPUSHED, install.DifferenceKind.UNPULLED],
        )

    def test_clean_checkout_has_no_differences(self):
        answers = {"status": "", "rev-list": "0\t0\n"}

        self.assertEqual(install.find_checkout_differences(self._make_runner(answers, 0), Path("/repo"), 0.0), [])

    def test_missing_upstream_is_reported(self):
        answers = {"status": "", "rev-list": ""}

        differences = install.find_checkout_differences(self._make_runner(answers, 128), Path("/repo"), 0.0)

        self.assertEqual([difference.kind for difference in differences], [install.DifferenceKind.NO_UPSTREAM])

    def _make_runner(self, answers: dict, rev_list_code: int):
        def run(arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
            command = arguments[3] if len(arguments) > 3 else ""
            code = rev_list_code if command == "rev-list" else 0

            return subprocess.CompletedProcess([], code, stdout=answers.get(command, ""), stderr="")

        return run


class FetchIfStaleTest(unittest.TestCase):
    """The last fetch counts as recent only within the hour either way, so a clock that stepped back does not hold off
    the next fetch for as long as the step."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()

        self.addCleanup(directory.cleanup)
        self._git_directory = Path(directory.name)
        self._fetch_head = self._git_directory / install.FETCH_HEAD_FILE
        self._fetch_head.write_text("", encoding="utf-8")
        self._fetched_at = self._fetch_head.stat().st_mtime
        self._commands: list[list[str]] = []

    def test_fetches_when_the_last_fetch_is_over_an_hour_old(self) -> None:
        self.assertTrue(self._fetches(now=self._fetched_at + install.FETCH_INTERVAL_SECONDS + 1))

    def test_skips_a_fetch_made_within_the_hour(self) -> None:
        self.assertFalse(self._fetches(now=self._fetched_at + 60))

    def test_fetches_when_the_last_fetch_is_over_an_hour_ahead_of_the_clock(self) -> None:
        self.assertTrue(self._fetches(now=self._fetched_at - install.FETCH_INTERVAL_SECONDS - 1))

    def test_skips_a_fetch_a_little_ahead_of_the_clock(self) -> None:
        self.assertFalse(self._fetches(now=self._fetched_at - 1))

    def _fetches(self, now: float) -> bool:
        install.fetch_if_stale(self._run, "/repo", now)
        return any("fetch" in command for command in self._commands)

    def _run(self, arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        self._commands.append(list(arguments))
        return subprocess.CompletedProcess(list(arguments), 0, stdout=f"{self._git_directory}\n", stderr="")


class CheckJsonTest(unittest.TestCase):
    """--check=json is what programs judge by, such as the laptop's settings-install job (2026-12-02 rollback)."""

    SECTIONS = {
        install.NOT_INSTALLED_SECTION: ["copy scripts/a.py -> /home/x/.claude/scripts/a.py"],
        install.CODEX_HOOKS_SECTION: ["untrusted line"],
        install.LOCAL_ONLY_SECTION: ["/home/x/.claude/settings.json: env.X"],
        install.MISSING_COMMANDS_SECTION: ["Command `codex` is missing"],
        install.CLAUDE_SHELL_SECTION: ["`python3` is a function in the snapshot"],
        install.TRASH_GIT_SECTION: ["/home/x/.Trash/.git: a Git folder sits at the top of the Trash"],
    }
    CHECKOUT = [install.Difference(install.DifferenceKind.UNPULLED, "1 commits on the remote are not pulled into /r")]

    def test_json_names_each_difference_by_kind(self):
        differences = [*self.CHECKOUT, *install.list_installer_differences(self.SECTIONS)]
        output = io.StringIO()

        with redirect_stdout(output):
            install.print_check_json(differences)
        self.assertEqual(
            json.loads(output.getvalue()),
            {
                "differences": [
                    {"kind": "unpulled", "text": "1 commits on the remote are not pulled into /r"},
                    {"kind": "not-installed", "text": "copy scripts/a.py -> /home/x/.claude/scripts/a.py"},
                    {"kind": "codex-hooks", "text": "untrusted line"},
                    {"kind": "local-only", "text": "/home/x/.claude/settings.json: env.X"},
                    {"kind": "missing-commands", "text": "Command `codex` is missing"},
                    {"kind": "claude-shell", "text": "`python3` is a function in the snapshot"},
                    {"kind": "trash-git", "text": "/home/x/.Trash/.git: a Git folder sits at the top of the Trash"},
                ],
            },
        )

    def test_json_leaves_out_the_hook_counts_for_people(self):
        output = io.StringIO()

        with redirect_stdout(output):
            install.print_check_json([])
        self.assertEqual(json.loads(output.getvalue()), {"differences": []})
        self.assertNotIn(install.COVERAGE_HEADING, output.getvalue())

    def test_report_for_people_keeps_its_sections_in_order(self):
        differences = [*self.CHECKOUT, *install.list_installer_differences(self.SECTIONS)]

        self.assertEqual(
            list(install.group_differences(differences)),
            [
                install.CHECKOUT_SECTION,
                install.NOT_INSTALLED_SECTION,
                install.CODEX_HOOKS_SECTION,
                install.LOCAL_ONLY_SECTION,
                install.MISSING_COMMANDS_SECTION,
                install.CLAUDE_SHELL_SECTION,
                install.TRASH_GIT_SECTION,
            ],
        )

    def test_kind_names_stay_as_programs_read_them(self):
        self.assertEqual(
            {kind.value for kind in install.DifferenceKind},
            {
                "uncommitted",
                "unpushed",
                "unpulled",
                "no-upstream",
                "not-installed",
                "codex-hooks",
                "local-only",
                "missing-commands",
                "claude-shell",
                "trash-git",
            },
        )

    def test_every_kind_has_a_section_for_people(self):
        self.assertEqual(set(install.KIND_HEADINGS), set(install.DifferenceKind))

    def test_check_alone_keeps_the_report_for_people(self):
        options = install.parse_options(["--check"])

        self.assertTrue(options.check)
        self.assertFalse(options.json_output)

    def test_check_takes_json(self):
        options = install.parse_options(["--check=json"])

        self.assertTrue(options.check)
        self.assertTrue(options.json_output)

    def test_check_refuses_an_unknown_format(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            install.parse_options(["--check=yaml"])


class RegistrationTest(unittest.TestCase):
    def test_repository_entries_are_registered(self):
        install.check_registered_entries(REPOSITORY_ROOT)

    def test_unregistered_script_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scripts").mkdir()
            (root / "scripts" / "new-tool.py").write_text("", encoding="utf-8")
            with self.assertRaises(install.InstallError) as raised:
                install.check_registered_entries(root)
            self.assertEqual(raised.exception.exit_code, install.EXIT_UNREGISTERED)

    def test_tool_caches_are_not_scripts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            for cache in (".mypy_cache", ".ruff_cache", ".pytest_cache"):
                (root / "scripts" / cache).mkdir(parents=True)
            install.check_registered_entries(root)

    def test_each_script_is_installed_after_the_scripts_it_imports(self) -> None:
        order = list(install.RUNTIME_SCRIPTS)
        late = [
            f"{script} imports {imported}"
            for script in order
            for imported in list_imported_scripts(REPOSITORY_ROOT / "scripts" / script, set(order))
            if order.index(imported) > order.index(script)
        ]

        self.assertEqual(late, [])


def list_imported_scripts(script: Path, scripts: set[str]) -> list[str]:
    """The scripts among `scripts` that a Python script imports from beside it by an import statement; a script
    loaded by its path, as a hyphenated name must be, is not seen, and none in scripts/ loads another so."""
    if script.suffix == ".py":
        tree = ast.parse(script.read_text(encoding="utf-8"))
        modules = [alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names]
        modules += [node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module]

        return [f"{module}.py" for module in modules if f"{module}.py" in scripts]
    else:
        return []


class ScriptModeTest(unittest.TestCase):
    def test_every_script_with_a_shebang_is_executable(self):
        scripts = list_shebang_scripts(REPOSITORY_ROOT)
        not_executable = [path.relative_to(REPOSITORY_ROOT).as_posix() for path in scripts if not is_executable(path)]

        self.assertIn(REPOSITORY_ROOT / "scripts" / "pr-merge.py", scripts)
        self.assertEqual(not_executable, [])


class CopyIntoPlaceTest(unittest.TestCase):
    def test_the_copy_replaces_the_file_whole_and_leaves_no_partial_file(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "source.py"
            destination = folder / "installed" / "hook.py"

            source.write_text("new\n", encoding="utf-8")
            source.chmod(0o755)
            destination.parent.mkdir()
            destination.write_text("old\n", encoding="utf-8")
            install.copy_into_place(source, destination)
            self.assertEqual(destination.read_text(encoding="utf-8"), "new\n")
            self.assertTrue(os.access(destination, os.X_OK))
            self.assertEqual([path.name for path in destination.parent.iterdir()], ["hook.py"])


class WriteTextTest(unittest.TestCase):
    def test_writing_keeps_a_link_and_the_file_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "target.json"
            link = Path(directory) / "link.json"

            target.write_text("old\n", encoding="utf-8")
            target.chmod(0o640)
            link.symlink_to(target)
            install.write_text(link, "new\n")
            self.assertTrue(link.is_symlink())
            self.assertEqual(target.read_text(encoding="utf-8"), "new\n")
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
            self.assertEqual(sorted(path.name for path in Path(directory).iterdir()), ["link.json", "target.json"])

    def test_a_new_file_gets_the_usual_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "folder" / "new.json"
            mask = os.umask(0)

            os.umask(mask)
            install.write_text(path, "new\n")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o666 & ~mask)

    def test_a_file_changed_before_the_rename_keeps_the_change(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hooks.json"

            path.write_text("changed\n", encoding="utf-8")
            self.assertFalse(install.write_text_if_unchanged(path, "ours\n", "read\n"))
            self.assertEqual(path.read_text(encoding="utf-8"), "changed\n")
            self.assertEqual([entry.name for entry in Path(directory).iterdir()], ["hooks.json"])


class TrashGitTest(unittest.TestCase):
    """A Git folder moved under its own name to the top of a trash makes the whole trash one Git working tree
    (2026-12-06); --check names it without failing, on real folders in a home made here."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()

        self.addCleanup(directory.cleanup)
        self._home = Path(directory.name)
        self._trash = self._home / install.MACOS_TRASH_NAME
        self._trash.mkdir()

    def test_trash_folders_follow_each_system(self) -> None:
        home = Path("/home/x")
        linux_default = home / ".local" / "share" / "Trash"
        cases = {
            "macOS": (install.SYSTEM_MACOS, {"HOME": str(home)}, (home / ".Trash",)),
            "Linux": (install.SYSTEM_LINUX, {"HOME": str(home)}, (linux_default, linux_default / "files")),
            "Linux data home": (
                install.SYSTEM_LINUX,
                {"HOME": str(home), "XDG_DATA_HOME": "/data"},
                (Path("/data/Trash"), Path("/data/Trash/files")),
            ),
            "Linux relative data home": (
                install.SYSTEM_LINUX,
                {"HOME": str(home), "XDG_DATA_HOME": "data"},
                (linux_default, linux_default / "files"),
            ),
            "Windows": (install.SYSTEM_WINDOWS, {"USERPROFILE": str(home)}, ()),
        }

        for name, (system_name, environment, folders) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(install.detect_platform(environment, system_name).trash_folders, folders)

    def test_check_lists_both_linux_trash_tops_apart_from_this_computer_data_home(self) -> None:
        """--check reads the folders the platform names, not this computer's own `XDG_DATA_HOME`."""
        host_data = self._home / "host-data"
        trash = self._home / ".local" / "share" / install.FREEDESKTOP_TRASH_NAME
        entries = [
            trash / install.GIT_DIRECTORY_NAME,
            trash / install.FREEDESKTOP_TRASH_ITEMS / install.GIT_DIRECTORY_NAME,
        ]
        platform = install.detect_platform({"HOME": str(self._home)}, install.SYSTEM_LINUX)

        (host_data / install.FREEDESKTOP_TRASH_NAME / install.GIT_DIRECTORY_NAME).mkdir(parents=True)
        for entry in entries:
            entry.mkdir(parents=True)
        with mock.patch.dict(os.environ, {install.XDG_DATA_HOME_VARIABLE: str(host_data)}):
            sections = list_check_sections(platform, StubCommands(platform.codex_home / "config.toml"))
        self.assertEqual(
            sections[install.TRASH_GIT_SECTION], [install.TRASH_GIT_LINE.format(path=entry) for entry in entries]
        )

    def test_git_folder_file_and_broken_link_at_the_top_are_named(self) -> None:
        git_entry = self._trash / install.GIT_DIRECTORY_NAME
        makers = {
            "folder": git_entry.mkdir,
            "file": lambda: git_entry.write_text("gitdir: /nonexistent/worktrees/old\n", encoding="utf-8"),
            "broken link": lambda: git_entry.symlink_to(self._home / "missing"),
        }

        for name, make in makers.items():
            with self.subTest(entry=name):
                make()
                self.assertEqual(self._list_entries(), [install.TRASH_GIT_LINE.format(path=git_entry)])
                remove_path(git_entry)

    def test_trashed_repository_and_empty_trash_are_not_named(self) -> None:
        (self._trash / "old-project" / install.GIT_DIRECTORY_NAME).mkdir(parents=True)
        self.assertEqual(self._list_entries(), [])

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "root reads any folder, and Windows ignores the mode")
    def test_trash_this_run_may_not_read_finds_nothing(self) -> None:
        (self._trash / install.GIT_DIRECTORY_NAME).mkdir()
        self._trash.chmod(0)
        self.addCleanup(self._trash.chmod, 0o700)
        self.assertEqual(self._list_entries(), [])

    def test_kind_never_fails_a_check(self) -> None:
        step = install.StepResult(exit_code=install.EXIT_DIFFERENCES_FOUND, timed_out=False, output="")
        entries = [(install.DifferenceKind.TRASH_GIT.value, "a line")]

        self.assertNotIn(install.DifferenceKind.TRASH_GIT.value, install.FAILING_KINDS)
        self.assertEqual(install.judge_check(step, entries), install.CheckVerdict.PASSED)

    def _list_entries(self) -> list[str]:
        options = install.Options(apply=False, prune=False, allow_dirty=True, first_merge="")
        platform = dataclasses.replace(make_test_platform(self._home), trash_folders=(self._trash,))
        installer = install.Installer(platform, options, install.run_command, find_any_command)

        return installer._list_trash_git_entries()


def remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        path.rmdir()
    else:
        path.unlink()


class LoginShellProbeTest(unittest.TestCase):
    """The probe as a real shell runs it, behind a startup that may get in the way."""

    def test_a_startup_that_prints_or_drops_an_answer_or_a_reason_fails_it(self) -> None:
        options = install.Options(apply=False, prune=False, allow_dirty=True, first_merge="")
        cases = {"": True, "exec >/dev/null": False, "exec 2>/dev/null": False, "echo Welcome back": False}

        for startup, works in cases.items():
            with self.subTest(startup=startup), tempfile.TemporaryDirectory() as directory:
                shell = Path(directory) / "shell"
                platform = dataclasses.replace(make_test_platform(Path(directory)), login_shell=str(shell))
                installer = install.Installer(platform, options, install.run_command, find_any_command)

                shell.write_text(f'#!/bin/sh\n{startup}\nexec /bin/sh -c "$2"\n', encoding="utf-8")
                shell.chmod(0o755)
                self.assertEqual(installer._list_login_shell_problems() == [], works)


@unittest.skipUnless(
    sys.platform != "win32" and shutil.which("zsh") and shutil.which("bash"),
    "the probe runs the real zsh and bash in a process group of its own",
)
class ClaudeShellSnapshotTest(unittest.TestCase):
    """The probe as the real shells run it, on snapshots written here: a person's function or alias that fails in
    Claude Code's shell while the command itself works is reported, and nothing else is (2026-12-17: python3 exited
    127 in every new session because the snapshot dropped the helper its function called)."""

    BROKEN_FUNCTION = 'python3 () {\n\t_run_everyday_python_command python3 "$@"\n}\n'
    SLEEP = f"'{sys.executable}' -c 'import time; time.sleep(30)'"

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()

        self.addCleanup(directory.cleanup)
        self._home = Path(directory.name)
        self._snapshots = self._home / ".claude" / install.CLAUDE_SHELL_SNAPSHOTS_DIRECTORY
        self._commands = self._home / "bin"
        self._snapshots.mkdir(parents=True)
        self._commands.mkdir()
        for command in ("python3", "git"):
            self._write_command(command)

    def test_a_function_whose_helper_the_snapshot_dropped_is_reported(self) -> None:
        self._write_snapshot("snapshot-zsh-1.sh", self.BROKEN_FUNCTION)
        problems = self._check()

        self.assertEqual(len(problems), 1)
        self.assertIn("`python3` is a function in Claude Code's zsh shell snapshot and exits 127", problems[0])
        self.assertIn("~/.zshrc", problems[0])
        self.assertNotIn(install.DifferenceKind.CLAUDE_SHELL.value, install.FAILING_KINDS)

    def test_a_broken_alias_is_reported_in_zsh_and_bash(self) -> None:
        for name, shell in (("snapshot-zsh-1.sh", "zsh"), ("snapshot-bash-1.sh", "bash")):
            with self.subTest(shell=shell):
                self._remove_snapshots()
                self._write_snapshot(name, "alias python3='_run_everyday_python_command python3'\n")
                problems = self._check()

                self.assertEqual(len(problems), 1)
                self.assertIn(f"`python3` is an alias in Claude Code's {shell} shell snapshot", problems[0])

    def test_a_bash_snapshot_is_run_by_bash(self) -> None:
        self._write_snapshot("snapshot-bash-1.sh", self.BROKEN_FUNCTION)
        self.assertIn("bash shell snapshot and exits 127", self._check()[0])

    def test_any_failing_exit_counts_and_every_command_is_still_tried(self) -> None:
        self._write_snapshot("snapshot-zsh-1.sh", "python3 () { exit 1; }\ngit () { return 3; }\n")
        problems = self._check()

        self.assertEqual(len(problems), 2)
        self.assertIn("`git` is a function", problems[0])
        self.assertIn("exits 3", problems[0])
        self.assertIn("`python3` is a function", problems[1])
        self.assertIn("exits 1", problems[1])

    def test_options_output_and_failures_in_the_snapshot_do_not_stop_the_probe(self) -> None:
        noise = "echo noise\necho more noise >&2\nunalias not_an_alias\nfalse\n"
        options = "set -e\nset -u\n"

        for name in ("snapshot-zsh-1.sh", "snapshot-bash-1.sh"):
            with self.subTest(snapshot=name):
                self._remove_snapshots()
                self._write_snapshot(name, noise + self.BROKEN_FUNCTION + options)
                problems = self._check()

                self.assertEqual(len(problems), 1)
                self.assertIn("exits 127", problems[0])

    def test_what_the_snapshot_sets_cannot_change_the_probe(self) -> None:
        """Code review of 2026-12-22: the snapshot shared the probe's arguments, names, and traps, so `set --` hid
        every command, a read-only name or an alias broke the loop, and a trap's output read as a problem."""
        changes = {
            "arguments": "set --\nshift\n",
            "read-only names": "readonly name=x kind=x trial=x code=0\n",
            "aliases": "alias builtin='echo noise' eval='echo noise' printf='echo noise'\n",
            "traps": "trap 'echo trapped' EXIT DEBUG ERR\n",
            "zsh trap functions": "TRAPEXIT () { echo trapped; }\nTRAPDEBUG () { echo trapped; }\n",
            "traps in functions": "set -o errtrace -o functrace\ntrap 'echo trapped' ERR DEBUG RETURN\n",
            "zsh options": "setopt err_return\n",
        }

        for label, change in changes.items():
            for name in ("snapshot-zsh-1.sh", "snapshot-bash-1.sh"):
                with self.subTest(change=label, snapshot=name):
                    self._remove_snapshots()
                    self._write_snapshot(name, self.BROKEN_FUNCTION + change)
                    problems = self._check()

                    self.assertEqual(len(problems), 1)
                    self.assertIn("`python3` is a function", problems[0])

    def test_a_working_function_or_a_command_missing_anyway_is_not_reported(self) -> None:
        working = 'python3 () {\n\tcommand python3 "$@"\n}\n'
        missing_anyway = 'node () {\n\t_missing_helper node "$@"\n}\n'

        self._write_snapshot("snapshot-zsh-1.sh", working + missing_anyway)
        self.assertEqual(self._check(), [])

    def test_no_snapshot_folder_no_snapshot_or_only_empty_ones_or_links_are_not_checked(self) -> None:
        target = self._home / "elsewhere.sh"

        self.assertEqual(self._check(), [])
        (self._snapshots / "snapshot-zsh-2.sh").write_text("", encoding="utf-8")
        target.write_text(self.BROKEN_FUNCTION, encoding="utf-8")
        (self._snapshots / "snapshot-zsh-3.sh").symlink_to(target)
        self.assertEqual(self._check(), [])
        shutil.rmtree(self._snapshots)
        self.assertEqual(self._check(), [])

    def test_the_newest_snapshot_with_content_is_the_one_checked(self) -> None:
        self._write_snapshot("snapshot-zsh-old.sh", self.BROKEN_FUNCTION, age=60)
        self._write_snapshot("snapshot-zsh-new.sh", 'python3 () {\n\tcommand python3 "$@"\n}\n', age=30)
        (self._snapshots / "snapshot-zsh-empty.sh").write_text("", encoding="utf-8")
        self.assertEqual(self._check(), [])

    def test_two_snapshots_with_other_names_give_the_same_lines(self) -> None:
        self._write_snapshot("snapshot-zsh-1111.sh", self.BROKEN_FUNCTION)
        first = self._check()

        (self._snapshots / "snapshot-zsh-1111.sh").unlink()
        self._write_snapshot("snapshot-zsh-2222.sh", self.BROKEN_FUNCTION)
        self.assertEqual(self._check(), first)

    def test_a_startup_file_changed_after_the_snapshot_is_noted_through_a_link(self) -> None:
        target = self._home / "settings" / "zshrc"

        target.parent.mkdir()
        target.write_text("# broken\n", encoding="utf-8")
        (self._home / ".zshrc").symlink_to(target)
        os.utime(self._home / ".zshrc", (0, 0), follow_symlinks=False)
        self._write_snapshot("snapshot-zsh-1.sh", self.BROKEN_FUNCTION, age=60)
        problems = self._check()

        self.assertEqual(len(problems), 2)
        self.assertIn("~/.zshrc changed after Claude Code took this snapshot", problems[1])
        self.assertIn("may give another result", problems[1])

    def test_a_newer_startup_file_alone_is_not_reported(self) -> None:
        self._write_snapshot("snapshot-zsh-1.sh", 'python3 () {\n\tcommand python3 "$@"\n}\n', age=60)
        (self._home / ".zshrc").write_text("# changed\n", encoding="utf-8")
        self.assertEqual(self._check(), [])

    def test_a_process_the_snapshot_leaves_gets_no_lock_and_is_ended(self) -> None:
        record = self._home / "record"
        held = (self._home / "lock").open("a", encoding="utf-8")
        descriptor = held.fileno()
        variables = (install.INSTALL_LOCK_VARIABLE, install.INTEGRATION_LOCK_VARIABLE, install.AUTO_INSTALL_RUN_VARIABLE)
        names = " ".join(f"${{{variable}:-none}}" for variable in variables)
        body = f"echo \"{names}\" > '{record}'\n{{ : >&{descriptor}; }} 2>/dev/null && echo open >> '{record}' || echo closed >> '{record}'\n{self.SLEEP} &\necho $! >> '{record}'\n"
        environment = dict.fromkeys(variables, str(descriptor))

        self.addCleanup(held.close)
        os.set_inheritable(descriptor, True)
        self._write_snapshot("snapshot-zsh-1.sh", body + self.BROKEN_FUNCTION)
        with mock.patch.dict(os.environ, environment):
            started = time.monotonic()
            problems = self._check()
            elapsed = time.monotonic() - started
        values, lock, process = record.read_text(encoding="utf-8").splitlines()

        self.assertEqual(values, "none none none")
        self.assertEqual(lock, "closed")
        self.assertEqual(len(problems), 1)
        self.assertLess(elapsed, 10)
        self.assertFalse(self._is_running(int(process)))

    def test_a_snapshot_that_runs_too_long_is_not_checked_and_is_ended(self) -> None:
        record = self._home / "record"

        self._write_snapshot("snapshot-zsh-1.sh", f"{self.SLEEP} &\necho $! > '{record}'\nwait\n" + self.BROKEN_FUNCTION)
        with mock.patch.object(install, "CLAUDE_SHELL_TIMEOUT_SECONDS", 0.5):
            started = time.monotonic()
            problems = self._check()
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(problems, ["Could not check Claude Code's zsh shell snapshot: it did not finish within 0.5 seconds"])
        self.assertFalse(self._is_running(int(record.read_text(encoding="utf-8"))))

    def test_a_snapshot_that_ends_the_shell_is_not_checked(self) -> None:
        self._write_snapshot("snapshot-zsh-1.sh", "exit 0\n" + self.BROKEN_FUNCTION, age=60)
        (self._home / ".zshrc").write_text("# changed\n", encoding="utf-8")
        self.assertEqual(
            self._check(),
            [
                "Could not check Claude Code's zsh shell snapshot: it ended the shell before the check finished",
                "~/.zshrc changed after Claude Code took this snapshot, so a session started now may give another result",
            ],
        )

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "root reads any file")
    def test_an_unreadable_snapshot_is_said_and_a_removed_one_is_skipped(self) -> None:
        path = self._snapshots / "snapshot-zsh-1.sh"
        removed = install.FoundSnapshot(self._snapshots / "snapshot-zsh-2.sh", time.time(), install.CLAUDE_SNAPSHOT_SHELLS[0])

        self._write_snapshot(path.name, self.BROKEN_FUNCTION)
        path.chmod(0)
        self.addCleanup(path.chmod, 0o600)
        self.assertEqual(self._check(), ["Could not check Claude Code's zsh shell snapshot: the snapshot could not be read"])
        with mock.patch.object(install, "find_newest_snapshot", return_value=removed):
            self.assertEqual(self._check(), [])

    def test_output_the_probe_does_not_write_is_not_read_as_a_problem(self) -> None:
        shell = install.CLAUDE_SNAPSHOT_SHELLS[0]
        line = f"{install.CLAUDE_SHELL_PROBE_PROBLEM}\tpython3\tfunction\t127"

        self.assertEqual(len(install.parse_snapshot_problems([line], shell) or []), 1)
        self.assertIsNone(install.parse_snapshot_problems([line, "noise"], shell))
        self.assertIsNone(install.parse_snapshot_problems([line.replace("127", "")], shell))

    def test_a_missing_or_failing_shell_is_said_and_windows_is_left_out(self) -> None:
        self._write_snapshot("snapshot-zsh-1.sh", self.BROKEN_FUNCTION)
        missing = self._check(which=lambda command: None)
        windows = self._check(system_name=install.SYSTEM_WINDOWS)

        with mock.patch.object(install, "run_isolated_command", side_effect=OSError):
            failing = self._check()
        self.assertEqual(missing, ["Could not check Claude Code's zsh shell snapshot: `zsh` is not found"])
        self.assertEqual(failing, ["Could not check Claude Code's zsh shell snapshot: `zsh` did not start"])
        self.assertEqual(windows, [])

    def test_the_snapshot_folder_is_the_one_the_shell_guard_reads(self) -> None:
        """Read from the source, since shell_command.py needs the other scripts on the import path to load."""
        tree = ast.parse(SHELL_COMMAND_SCRIPT.read_text(encoding="utf-8"))
        values = [
            ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and [target.id for target in node.targets if isinstance(target, ast.Name)] == ["SNAPSHOT_DIRECTORY_NAME"]
        ]

        self.assertEqual(values, [install.CLAUDE_SHELL_SNAPSHOTS_DIRECTORY])

    def _check(self, which: Callable[[str], object] = find_any_command, system_name: str = "Darwin") -> list[str]:
        options = install.Options(apply=False, prune=False, allow_dirty=True, first_merge="", check=True)
        platform = dataclasses.replace(make_test_platform(self._home), system_name=system_name)
        installer = install.Installer(platform, options, install.run_command, which)

        return installer._list_claude_shell_problems()

    def _remove_snapshots(self) -> None:
        for snapshot in self._snapshots.iterdir():
            snapshot.unlink()

    def _write_snapshot(self, name: str, body: str, age: float = 0) -> None:
        path = self._snapshots / name
        modified = time.time() - age

        path.write_text(f"# Snapshot file\nunalias -a 2>/dev/null || true\nexport PATH='{self._commands}'\n{body}", encoding="utf-8")
        os.utime(path, (modified, modified))

    def _write_command(self, name: str) -> None:
        path = self._commands / name

        path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        path.chmod(0o755)

    def _is_running(self, process: int) -> bool:
        try:
            os.kill(process, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        else:
            return True


class InstallerTest(unittest.TestCase):
    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self._platform = make_test_platform(Path(self._directory.name))
        self._commands = StubCommands(self._platform.codex_home / "config.toml")
        coverage_patch = mock.patch.object(install, "load_coverage", return_value=make_applied_coverage({}))

        coverage_patch.start()
        self.addCleanup(coverage_patch.stop)

    def tearDown(self):
        self._directory.cleanup()

    def test_second_run_changes_nothing(self):
        first = self._run_installer(apply=True)
        second = self._run_installer(apply=True)

        self.assertTrue(first._changes)
        self.assertEqual(second._changes, [])
        self.assertTrue((self._platform.claude_home / "CLAUDE.md").is_file())
        self.assertTrue((self._platform.codex_home / "config.toml").is_file())

    def test_supported_claude_gets_no_instruction_file_note(self):
        installer = self._run_installer(apply=False)

        self.assertFalse(any("AGENTS.md" in note for note in installer._notes))

    def test_old_claude_gets_an_update_note(self):
        notes = {}

        for version in ("2.1.276", "2.1.284", "unknown"):
            self._commands.claude_version = version
            notes[version] = " ".join(self._run_installer(apply=False)._notes)
        self.assertIn("cannot read AGENTS.md itself", notes["2.1.276"])
        self.assertIn("ignores the AGENTS.md setting", notes["2.1.284"])
        self.assertIn("version could not be read", notes["unknown"])

    def test_turned_off_agents_md_support_gets_a_note(self):
        settings = self._platform.claude_home / "settings.json"

        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"enabledPlugins": {AGENTS_MD_PLUGIN: False}}), encoding="utf-8")
        installer = self._run_installer(apply=False)

        self.assertTrue(any("support is turned off" in note for note in installer._notes))

    def test_the_current_plugin_name_decides_over_the_old_one(self):
        settings = self._platform.claude_home / "settings.json"
        cases = (({AGENTS_MD_PLUGIN: True, "agents-md@builtin": False}, False), ({"agents-md@builtin": False}, True))

        settings.parent.mkdir(parents=True)
        for plugins, warned in cases:
            with self.subTest(plugins=plugins):
                settings.write_text(json.dumps({"enabledPlugins": plugins}), encoding="utf-8")
                notes = self._run_installer(apply=False)._notes

                self.assertEqual(any("support is turned off" in note for note in notes), warned)

    def test_codex_plugins_are_read_from_their_own_marketplaces_only(self):
        """Without --marketplace Codex also asks its remote marketplaces, which did not answer for over 300 seconds on
        2026-12-27 and cut off the scheduled install's preview."""
        codex_settings = json.loads(install.CODEX_SETTINGS_PATH.read_text(encoding="utf-8"))
        marketplaces = install.list_plugin_marketplaces(codex_settings["plugins"])
        installer = self._run_installer(apply=False)
        reads = [call for call in self._commands.calls if call[:3] == ["codex", "plugin", "list"]]

        self.assertEqual(
            reads, [["codex", "plugin", "list", install.MARKETPLACE_OPTION, name] for name in marketplaces]
        )
        self.assertFalse(any(change.startswith("run codex plugin add") for change in installer._changes))

    def test_a_marketplace_listing_no_plugins_plans_adding_them(self):
        """A marketplace Codex has not added lists no plugins the same way and exits 0, also in a Codex folder that never
        signed in (codex-cli 0.163.0, 2026-12-27)."""
        self._commands.codex_plugins = []
        installer = self._run_installer(apply=False)

        self.assertIn("run codex plugin marketplace upgrade", installer._changes)
        self.assertIn("run codex plugin add taste-skill@taste-skill", installer._changes)

    def test_plugin_statuses_are_read_once_per_marketplace(self):
        self._commands.codex_plugins = ["b@first"]
        installer = self._run_installer(apply=False)
        statuses = installer._read_codex_plugin_statuses(["c@second", "b@first", "a@first"])
        reads = [
            call[4]
            for call in self._commands.calls
            if call[:4] == ["codex", "plugin", "list", install.MARKETPLACE_OPTION]
        ]

        self.assertEqual(statuses, {"b@first": install.CODEX_INSTALLED_STATUS})
        self.assertEqual(reads[-2:], ["first", "second"])

    def test_plugin_statuses_tell_installed_from_not_installed(self):
        listing = "PLUGIN  STATUS  VERSION  SOURCE\na@m  installed, enabled  1.0  x\nb@m  not installed  1.0  x\n"
        options = install.Options(apply=False, prune=False, allow_dirty=True, first_merge="", leave_checkout=True)

        def read(arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(list(arguments), 0, stdout=listing, stderr="")

        installer = install.Installer(self._platform, options, self._commands.run, find_any_command, read)

        self.assertEqual(
            installer._read_codex_plugin_statuses(["a@m", "b@m"]),
            {"a@m": install.CODEX_INSTALLED_STATUS, "b@m": "not installed"},
        )

    def test_reads_of_other_tools_go_through_the_read_runner(self):
        writes: list[list[str]] = []
        options = install.Options(apply=False, prune=False, allow_dirty=True, first_merge="")

        def run_writes(arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
            writes.append(list(arguments))
            return self._commands.run(arguments, timeout)

        installer = install.Installer(self._platform, options, run_writes, find_any_command, self._commands.run)

        with redirect_stdout(io.StringIO()):
            installer.install()
        reads = [command for command in self._commands.calls if command not in writes]

        self.assertIn([install.CLAUDE_COMMAND, install.VERSION_OPTION], reads)
        self.assertIn([install.CODEX_TOOL, "plugin", "list", install.MARKETPLACE_OPTION, "taste-skill"], reads)
        self.assertIn(["gh", "auth", "status"], reads)
        self.assertFalse(
            [command for command in writes if command[-1] == install.VERSION_OPTION or "list" in command[:3]]
        )

    def test_a_codex_plugin_list_that_fails_stops_the_install_naming_it(self):
        """Guessing `not installed` from a failed read would run plugin commands on a Codex that cannot list them."""
        command = f"codex plugin list {install.MARKETPLACE_OPTION} taste-skill"
        self._commands.failing_commands = {command: "error: unexpected argument '--marketplace' found"}

        with self.assertRaises(install.InstallError) as caught:
            self._run_installer(apply=False)
        self.assertEqual(caught.exception.exit_code, install.EXIT_COMMAND_FAILED)
        self.assertIn(f"`{command}` failed: error: unexpected argument", str(caught.exception))

    def test_a_plugin_list_that_does_not_answer_stops_the_install_naming_it(self):
        commands = (
            ["claude", "plugin", "marketplace", "list", "--json"],
            ["claude", "plugin", "list", "--json"],
            ["codex", "plugin", "list", install.MARKETPLACE_OPTION, "taste-skill"],
        )

        for command in commands:
            with self.subTest(command=command):
                self._commands.slow_commands = [command]
                with self.assertRaises(install.InstallError) as caught:
                    self._run_installer(apply=False)
                self.assertEqual(caught.exception.exit_code, install.EXIT_COMMAND_FAILED)
                self.assertIn(f"`{' '.join(command)}` failed: it took longer than 30 seconds", str(caught.exception))

    def test_a_github_sign_in_check_that_does_not_answer_is_named_unknown(self):
        self._commands.slow_commands = [["gh", "auth", "status"]]
        notes = self._run_installer(apply=False)._notes

        self.assertIn(
            "Whether GitHub CLI is signed in is unknown: `gh auth status` did not answer within 30 seconds.",
            notes,
        )
        self.assertFalse(any("is not signed in" in note for note in notes))

    def test_a_claude_version_read_that_does_not_answer_is_a_note(self):
        self._commands.slow_commands = [[install.CLAUDE_COMMAND, install.VERSION_OPTION]]
        installer = self._run_installer(apply=False)

        self.assertTrue(any("version could not be read" in note for note in installer._notes))
        self.assertEqual(set(self._commands.slow_timeouts), {install.TOOL_VERSION_SECONDS})

    def test_hook_coverage_shows_a_version_read_that_does_not_answer_as_unknown(self):
        self._commands.slow_commands = [[install.CODEX_TOOL, install.VERSION_OPTION]]
        options = install.Options(apply=False, prune=False, allow_dirty=True, first_merge="", check=True)
        installer = install.Installer(self._platform, options, self._commands.run, find_any_command)
        summaries = " ".join(summary for summary, _ in installer.list_hook_coverage())

        self.assertIn(install.UNKNOWN_VERSION, summaries)
        self.assertEqual(set(self._commands.slow_timeouts), {install.TOOL_VERSION_SECONDS})

    def test_each_version_is_read_once_per_run(self):
        """--check reads Claude's and Codex's versions twice and has 12 seconds in all after a catch-up."""
        options = install.Options(apply=False, prune=False, allow_dirty=True, first_merge="", check=True)
        installer = install.Installer(self._platform, options, self._commands.run, find_any_command)

        installer.list_hook_coverage()
        installer.list_instruction_file_notes()
        installer.list_hook_coverage()
        self.assertEqual(self._commands.calls.count([install.CODEX_TOOL, install.VERSION_OPTION]), 1)
        self.assertEqual(self._commands.calls.count([install.CLAUDE_COMMAND, install.VERSION_OPTION]), 1)

    def test_failed_version_lookup_is_a_note(self):
        self._commands.claude_version_error = OSError("no claude")
        installer = self._run_installer(apply=False)

        self.assertTrue(any("version could not be read" in note for note in installer._notes))

    def test_check_shows_the_note_without_a_difference(self):
        self._commands.claude_version = "2.1.200"
        sections = list_check_sections(self._platform, self._commands)
        notes = self._run_installer(apply=False).list_instruction_file_notes()

        self.assertFalse(any("Claude Code" in line for lines in sections.values() for line in lines))
        self.assertTrue(any("cannot read AGENTS.md" in note for note in notes))

    def test_install_ends_by_fast_forwarding_the_checkout_and_the_check_does_not(self):
        with mock.patch.object(install.Installer, "_fast_forward_checkout") as fast_forward:
            self._run_installer(apply=True)
            list_check_sections(self._platform, self._commands)
        self.assertEqual(fast_forward.call_count, 1)

    def test_gemini_reviewer_agent_is_installed_and_the_user_files_beside_it_stay(self):
        agents = self._platform.home / ".gemini" / "config" / "agents"
        own_agent = agents / "my-agent.md"

        agents.mkdir(parents=True)
        own_agent.write_text("mine", encoding="utf-8")
        self._run_installer(apply=True)
        installed = agents / "outside-reviewer.md"
        source = install.GEMINI_SOURCE_DIRECTORY / "config" / "agents" / "outside-reviewer.md"

        self.assertEqual(installed.read_text(encoding="utf-8"), source.read_text(encoding="utf-8"))
        self.assertEqual(own_agent.read_text(encoding="utf-8"), "mine")
        installed.write_text("changed", encoding="utf-8")
        not_installed = list_check_sections(self._platform, self._commands)[install.NOT_INSTALLED_SECTION]

        self.assertTrue(any("outside-reviewer.md" in line for line in not_installed))

    def test_dry_run_writes_nothing(self):
        installer = self._run_installer(apply=False)

        self.assertTrue(installer._changes)
        self.assertFalse(self._platform.claude_home.exists())

    def test_creates_the_default_git_ignore_file_once(self):
        default = self._platform.git_ignore_default
        dry_run = self._run_installer(apply=False)
        created_by_dry_run = default.exists()
        applied = self._run_installer(apply=True)
        again = self._run_installer(apply=True)
        expected = "".join(f"{line}\n" for line in [install.GLOBAL_GIT_IGNORE_HEADER, *install.GLOBAL_GIT_IGNORE])

        self.assertFalse(created_by_dry_run)
        self.assertIn(["git", "init", "--quiet", "--template="], [call[:4] for call in self._commands.calls])
        self.assertTrue(any(str(default) in change for change in dry_run._changes))
        self.assertTrue(any(str(default) in change for change in applied._changes))
        self.assertEqual(default.read_text(encoding="utf-8"), expected)
        self.assertFalse(any(str(default) in change for change in again._changes))

    def test_adds_to_the_configured_file_and_keeps_its_lines(self):
        configured = Path(self._directory.name) / "dotfiles" / "gitignore"
        link = Path(self._directory.name) / ".gitignore_global"

        configured.parent.mkdir()
        configured.write_text("*.swp\nclaude-plans/\n", encoding="utf-8")
        link.symlink_to(configured)
        self._commands.excludes_file = str(link)
        self._run_installer(apply=True)
        backup_pattern = f"*/{install.GLOBAL_GIT_IGNORE_BACKUP}/**/.gitignore_global"
        backups = list((self._platform.claude_home / "backups").glob(backup_pattern))

        self.assertTrue(link.is_symlink())
        self.assertEqual(
            configured.read_text(encoding="utf-8"),
            f"{install.GLOBAL_GIT_IGNORE_HEADER}\n{OTHER_IGNORE_TEXT}*.swp\nclaude-plans/\n",
        )
        self.assertEqual([backup.read_text(encoding="utf-8") for backup in backups], ["*.swp\nclaude-plans/\n"])
        self.assertFalse(self._platform.git_ignore_default.exists())

    def test_check_reports_missing_lines_without_writing(self):
        changes = self._check()[install.NOT_INSTALLED_SECTION]

        self.assertTrue(any("claude-plans/" in change for change in changes))
        self.assertFalse(self._platform.git_ignore_default.exists())

    def test_check_reports_an_unset_upkeep_setting_without_writing(self):
        self._commands.loose_object_upkeep = None
        changes = self._check()[install.NOT_INSTALLED_SECTION]

        self.assertTrue(any(LOOSE_OBJECTS_KEY in change for change in changes))
        self.assertIsNone(self._commands.loose_object_upkeep)

    def test_check_reports_a_line_the_user_overrides(self):
        self._run_installer(apply=True)
        self._commands.unignored = set(install.GLOBAL_GIT_IGNORE["claude-plans/"])
        changes = self._check()[install.NOT_INSTALLED_SECTION]

        self.assertEqual(len(changes), 1)
        self.assertIn("although", changes[0])

    def test_leaves_out_a_line_for_a_folder_the_user_names_and_reports_it(self):
        configured = Path(self._directory.name) / "gitignore"

        configured.write_text("!claude-plans/keep.md\n", encoding="utf-8")
        self._commands.excludes_file = str(configured)
        self._commands.unignored = set(install.GLOBAL_GIT_IGNORE["claude-plans/"])
        installer = self._run_installer(apply=True)

        self.assertEqual(
            configured.read_text(encoding="utf-8"),
            f"{install.GLOBAL_GIT_IGNORE_HEADER}\n{OTHER_IGNORE_TEXT}!claude-plans/keep.md\n",
        )
        self.assertEqual(len(installer._unignored), 1)
        self.assertIn("left claude-plans/ out", installer._unignored[0])

    def test_unreadable_or_unwritable_file_stops_with_a_plain_message(self):
        configured = Path(self._directory.name) / "gitignore"
        denied = PermissionError(13, "Permission denied", str(configured))

        configured.write_text("*.swp\n", encoding="utf-8")
        self._commands.excludes_file = str(configured)

        for function, words in (("decode_ignore_text", "unchanged"), ("write_text", "copy from before")):
            with self.subTest(function=function), mock.patch.object(install, function, side_effect=denied):
                with self.assertRaises(install.InstallError) as raised:
                    self._run_installer(apply=True)
                self.assertIn(words, str(raised.exception))
        self.assertEqual(configured.read_text(encoding="utf-8"), "*.swp\n")

    def test_broken_link_or_folder_stops(self):
        link = Path(self._directory.name) / "missing-target"
        folder = Path(self._directory.name) / "a-folder"

        link.symlink_to(Path(self._directory.name) / "nowhere")
        folder.mkdir()

        for path in (link, folder):
            self._commands.excludes_file = str(path)
            with self.subTest(path=path), self.assertRaises(install.InstallError):
                self._run_installer(apply=True)

    def test_links_commit_check(self):
        """Claude Code rewrote the relative core.hooksPath the install once set into an absolute one (2026-12-27)."""
        checkout = self._run_installer(apply=False)._checkout
        link = self._find_commit_hook_link()

        for value in (str(checkout / install.COMMIT_HOOKS_DIRECTORY), install.COMMIT_HOOKS_DIRECTORY, ".githooks/"):
            with self.subTest(value):
                self._commands.git_config = {install.HOOKS_PATH_KEY: value}
                dry_run = self._run_installer(apply=False)
                applied = self._run_installer(apply=True)
                again = self._run_installer(apply=True)

                self.assertTrue(any(install.HOOKS_PATH_KEY in change for change in dry_run._changes))
                self.assertEqual(link.read_text(encoding="utf-8"), install.COMMIT_HOOK_TEXT)
                self.assertTrue(is_executable(link))
                self.assertEqual(self._commands.git_config, {})
                self.assertEqual(applied._conflicts, [])
                self.assertFalse(
                    [change for change in again._changes if str(link) in change or install.HOOKS_PATH_KEY in change]
                )
                self.assertEqual(self._check()[install.NOT_INSTALLED_SECTION], [])

    def test_commit_check_rewrites_an_older_link(self):
        link = self._find_commit_hook_link()

        self._run_installer(apply=True)
        link.write_text(f"#!/bin/sh\n{install.COMMIT_HOOK_MARK}: an older link\nexit 0\n", encoding="utf-8")
        applied = self._run_installer(apply=True)

        self.assertEqual(len([change for change in applied._changes if str(link) in change]), 1)
        self.assertEqual(link.read_text(encoding="utf-8"), install.COMMIT_HOOK_TEXT)

    def test_commit_check_link_gets_its_execute_bits_back(self):
        link = self._find_commit_hook_link()

        self._run_installer(apply=True)
        link.chmod(NOT_EXECUTABLE_MODE)
        dry_run = self._run_installer(apply=False)
        applied = self._run_installer(apply=True)

        self.assertEqual([change for change in dry_run._changes if str(link) in change], dry_run._changes)
        self.assertEqual(len(applied._changes), 1)
        self.assertTrue(is_executable(link))

    def test_commit_check_leaves_a_hook_it_did_not_write(self):
        """Removing the old core.hooksPath then would run that hook instead of the check (review, 2026-12-27)."""
        hooks_path = str(self._run_installer(apply=False)._checkout / install.COMMIT_HOOKS_DIRECTORY)
        link = self._find_commit_hook_link()

        self._commands.git_config[install.HOOKS_PATH_KEY] = hooks_path
        link.parent.mkdir(parents=True)
        for kind in FOREIGN_HOOK_KINDS:
            with self.subTest(kind):
                write_foreign_hook(link, kind)
                not_installed = self._check()[install.NOT_INSTALLED_SECTION]

                with self.assertRaises(install.InstallError):
                    self._run_installer(apply=True).check_conflicts()
                self.assertEqual(len([line for line in not_installed if str(link) in line]), 1)
                self.assertEqual(self._commands.git_config, {install.HOOKS_PATH_KEY: hooks_path})
                self.assertEqual(read_foreign_hook(link), kind)

    def test_commit_check_stops_at_any_other_hooks_path(self):
        """Git would skip the link, and removing the local value would let another scope's take over unseen."""
        old = str(self._run_installer(apply=False)._checkout / install.COMMIT_HOOKS_DIRECTORY)
        cases = {
            "global": ({install.HOOKS_PATH_KEY: old}, {install.HOOKS_PATH_KEY: "/elsewhere/hooks"}, {}),
            "another local folder": ({install.HOOKS_PATH_KEY: "/elsewhere/hooks"}, {}, {}),
            "empty": ({install.HOOKS_PATH_KEY: ""}, {}, {}),
            "an included file": ({}, {}, {install.HOOKS_PATH_KEY: old}),
        }

        for name, (local, global_values, included) in cases.items():
            with self.subTest(name):
                self._commands.git_config = dict(local)
                self._commands.global_git_config = global_values
                self._commands.included_git_config = included
                not_installed = self._check()[install.NOT_INSTALLED_SECTION]

                with self.assertRaises(install.InstallError):
                    self._run_installer(apply=True).check_conflicts()
                self.assertEqual(len([line for line in not_installed if install.HOOKS_PATH_KEY in line]), 1)
                self.assertNotIn("  ", not_installed[0])
                self.assertEqual(self._commands.git_config, local)
                self.assertFalse(self._find_commit_hook_link().exists())

    def test_commit_check_stops_when_git_cannot_read_its_settings(self):
        for name in ("git_config_exit", "git_common_dir_exit"):
            with self.subTest(name), mock.patch.object(self._commands, name, 3):
                with self.assertRaises(install.InstallError):
                    self._run_installer(apply=True).check_conflicts()
                self.assertFalse(self._find_commit_hook_link().exists())

    def test_commit_check_reads_only_whole_settings_entries(self):
        """Output Git ends otherwise than in whole entries is unread, not unset (Carbon review of #227, 2026-12-27)."""
        whole = "local\0file:.git/config\0.githooks\0"
        cases = {
            "whole": (whole, [install.HooksPath("local", "file:.git/config", ".githooks")]),
            "a missing field": ("local\0file:.git/config\0", None),
            "lines": ("local\tfile:.git/config\t.githooks\n", None),
            "an unended entry": (whole[:-1], None),
            "a cut second entry": (f"{whole}global", None),
        }

        for name, (stdout, expected) in cases.items():
            with self.subTest(name):
                run = mock.Mock(return_value=subprocess.CompletedProcess([], 0, stdout=stdout, stderr=""))

                self.assertEqual(install.read_hooks_paths(run, Path("checkout")), expected)

    def test_commit_check_writes_the_link_before_removing_the_old_setting(self):
        """So a commit meanwhile runs one check or the other, and a dry run touches neither (Carbon review,
        2026-12-27)."""
        checkout = self._run_installer(apply=False)._checkout
        link = self._find_commit_hook_link()
        value = str(checkout / install.COMMIT_HOOKS_DIRECTORY)
        run = self._commands.run
        link_at_removal: list[bool] = []

        def record(arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
            if list(arguments)[3:6] == ["config", "--local", "--unset-all"]:
                link_at_removal.append(is_executable(link))
            return run(arguments, timeout)

        self._commands.git_config = {install.HOOKS_PATH_KEY: value}
        dry_run = self._run_installer(apply=False)
        self.assertFalse(link.exists())
        self.assertEqual(self._commands.git_config, {install.HOOKS_PATH_KEY: value})
        with mock.patch.object(self._commands, "run", record):
            self._run_installer(apply=True)
        self.assertEqual(link_at_removal, [True])
        self.assertEqual(len([change for change in dry_run._changes if str(link) in change]), 1)

    def test_commit_check_names_hooks_the_old_setting_hid(self):
        """Removing core.hooksPath lets Git run every other hook in the shared folder (Carbon review, 2026-12-27)."""
        checkout = self._run_installer(apply=False)._checkout
        hooks = self._find_commit_hook_link().parent

        hooks.mkdir(parents=True)
        write_hook(hooks / "post-checkout", PLAIN_HOOK_TEXT)
        write_hook(hooks / "pre-push.sample", PLAIN_HOOK_TEXT)
        (hooks / "commit-msg").write_text(PLAIN_HOOK_TEXT, encoding="utf-8")
        self._commands.git_config = {install.HOOKS_PATH_KEY: str(checkout / install.COMMIT_HOOKS_DIRECTORY)}
        dry_run = self._run_installer(apply=False)
        applied = self._run_installer(apply=True)
        again = self._run_installer(apply=False)

        for installer in (dry_run, applied):
            self.assertEqual(len(installer._commit_check_problems), 1)
            self.assertIn("post-checkout", installer._commit_check_problems[0])
            self.assertNotIn("sample", installer._commit_check_problems[0])
            self.assertNotIn("commit-msg", installer._commit_check_problems[0])
            self.assertNotIn(install.COMMIT_HOOK_NAME, installer._commit_check_problems[0])
        self.assertEqual(again._commit_check_problems, [])

    def test_commit_check_names_a_worktree_whose_git_skips_the_link(self):
        root = Path(self._directory.name)
        worktree = root / "worktree"

        self._commands.worktrees = [worktree]
        self._commands.worktree_hooks = {str(worktree): root / "worktree-hooks"}
        self._run_installer(apply=True)
        not_installed = self._check()[install.NOT_INSTALLED_SECTION]

        self.assertEqual(len(not_installed), 1)
        self.assertIn(str(worktree), not_installed[0])

    def test_commit_check_names_worktrees_it_could_not_list(self):
        self._commands.worktree_list_exit = 128
        self._run_installer(apply=True)
        not_installed = self._check()[install.NOT_INSTALLED_SECTION]

        self.assertEqual(len(not_installed), 1)
        self.assertIn("could not list the worktrees", not_installed[0])

    def test_commit_check_names_hooks_the_link_never_runs(self):
        repository = Path(self._directory.name) / "repository"
        hooks = repository / install.COMMIT_HOOKS_DIRECTORY
        options = install.Options(apply=False, prune=False, allow_dirty=True, first_merge="")
        installer = install.Installer(self._platform, options, self._commands.run, find_any_command)

        hooks.mkdir(parents=True)
        for name in (install.COMMIT_HOOK_NAME, "commit-msg"):
            write_hook(hooks / name, PLAIN_HOOK_TEXT)
        with mock.patch.object(install, "REPOSITORY_ROOT", repository):
            installer._find_unlinked_repository_hooks()
        self.assertEqual(len(installer._commit_check_problems), 1)
        self.assertIn("commit-msg", installer._commit_check_problems[0])

    def test_commit_check_leaves_the_checkout_alone_with_leave_checkout(self):
        options = install.Options(apply=True, prune=False, allow_dirty=True, first_merge="", leave_checkout=True)

        run_installer_on(self._platform, self._commands, options)
        self.assertFalse(self._find_commit_hook_link().exists())
        self.assertFalse([call for call in self._commands.calls if install.HOOKS_PATH_KEY in call])

    def test_local_line_survives_a_refresh(self):
        self._run_installer(apply=True)
        instruction = self._platform.claude_home / "CLAUDE.md"
        instruction.write_text(instruction.read_text(encoding="utf-8") + LOCAL_LINE + "\n", encoding="utf-8")
        self._run_installer(apply=True)

        self.assertTrue(instruction.read_text(encoding="utf-8").endswith(LOCAL_LINE + "\n"))

    def test_claude_instruction_installs_from_a_name_claude_does_not_load_here(self) -> None:
        self._run_installer(apply=True)
        installed = self._platform.claude_home / install.CLAUDE_INSTRUCTION_FILE
        base = self._platform.claude_home / install.STATE_DIRECTORY / install.BASE_DIRECTORY

        self.assertEqual(
            installed.read_text(encoding="utf-8"),
            install.CLAUDE_INSTRUCTION_SOURCE.read_text(encoding="utf-8"),
        )
        self.assertTrue((base / install.CLAUDE_INSTRUCTION_FILE).is_file())
        self.assertFalse((base / install.CLAUDE_INSTRUCTION_SOURCE.name).exists())
        self.assertFalse(
            (install.REPOSITORY_ROOT / install.CLAUDE_INSTRUCTION_FILE).exists(),
            "a CLAUDE.md here loads a second time as this repository's project rules",
        )

    def test_unrecorded_difference_stops_until_chosen(self):
        instruction = self._platform.codex_home / "AGENTS.md"
        instruction.parent.mkdir(parents=True)
        instruction.write_text(LOCAL_LINE + "\n", encoding="utf-8")
        stopped = self._run_installer(apply=True)
        replaced = self._run_installer(apply=True, first_merge=install.FIRST_MERGE_USE_REPOSITORY)

        self.assertTrue(stopped._conflicts)
        self.assertFalse(replaced._conflicts)
        self.assertEqual(
            instruction.read_text(encoding="utf-8"),
            install.CODEX_INSTRUCTION_SOURCE.read_text(encoding="utf-8"),
        )

    def test_settings_keep_local_keys_and_get_machine_paths(self):
        settings = self._platform.claude_home / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"agentPushNotifEnabled": True}), encoding="utf-8")
        self._run_installer(apply=True)
        merged = json.loads(settings.read_text(encoding="utf-8"))

        self.assertTrue(merged["agentPushNotifEnabled"])
        for mod in install.find_mods(REPOSITORY_ROOT):
            expected = str(self._platform.claude_home / "mods" / mod.name)
            self.assertEqual(merged["extraKnownMarketplaces"][mod.marketplace]["source"]["path"], expected)

    def test_prune_moves_extra_rules_to_backups(self):
        extra = self._platform.claude_home / "rules" / "retired.md"
        extra.parent.mkdir(parents=True)
        extra.write_text("old rule\n", encoding="utf-8")
        kept = self._run_installer(apply=True)
        pruned = self._run_installer(apply=True, prune=True)

        self.assertTrue(any("retired.md" in line for line in kept._local_only))
        self.assertFalse(extra.exists())
        self.assertTrue(list((self._platform.claude_home / "backups").rglob("retired.md")))
        self.assertTrue(any("retired.md" in change for change in pruned._changes))

    def test_check_writes_nothing_and_lists_both_directions(self):
        self._run_installer(apply=True)
        skill = self._platform.claude_home / "skills" / "made-here" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("local skill\n", encoding="utf-8")
        settings = self._platform.claude_home / "settings.json"
        merged = json.loads(settings.read_text(encoding="utf-8"))
        merged["extraKnownMarketplaces"]["added-here"] = {"source": {"source": "github", "repo": "someone/market"}}
        merged["enabledPlugins"]["discord@claude-plugins-official"] = False
        settings.write_text(json.dumps(merged), encoding="utf-8")
        instruction = self._platform.claude_home / "CLAUDE.md"
        instruction.write_text(instruction.read_text(encoding="utf-8") + LOCAL_LINE + "\n", encoding="utf-8")
        before = settings.read_text(encoding="utf-8")
        calls_before = len(self._commands.calls)
        sections = self._check()
        local_only = "\n".join(sections[install.LOCAL_ONLY_SECTION])

        self.assertIn("made-here", local_only)
        self.assertIn("extraKnownMarketplaces.added-here", local_only)
        self.assertNotIn("discord", local_only)
        self.assertNotIn("local-mods", local_only)
        self.assertIn("CLAUDE.md: lines the repository does not have (1)", local_only)
        self.assertEqual(settings.read_text(encoding="utf-8"), before)
        self.assertFalse(any(call[0] in ("claude", "codex") for call in self._commands.calls[calls_before:]))

    def test_check_does_not_list_app_skills(self):
        self._run_installer(apply=True)
        for name in (install.EGO_SKILL_NAME, install.ASIDE_SKILL_NAME):
            app_skill = self._platform.claude_home / "skills" / name / "SKILL.md"
            app_skill.parent.mkdir(parents=True, exist_ok=True)
            app_skill.write_text("app skill\n", encoding="utf-8")
        local_only = "\n".join(self._check()[install.LOCAL_ONLY_SECTION])

        self.assertNotIn(install.EGO_SKILL_NAME, local_only)
        self.assertNotIn(install.ASIDE_SKILL_NAME, local_only)

    def test_check_after_install_finds_nothing(self):
        self._run_installer(apply=True)
        sections = self._check()

        self.assertEqual(
            sections,
            {
                install.NOT_INSTALLED_SECTION: [],
                install.CODEX_HOOKS_SECTION: [],
                install.LOCAL_ONLY_SECTION: [],
                install.MISSING_COMMANDS_SECTION: [],
                install.CLAUDE_SHELL_SECTION: [],
                install.TRASH_GIT_SECTION: [],
            },
        )

    def test_the_weekly_check_instructions_come_only_from_the_repository(self) -> None:
        """The installed instructions are the reviewed file, a hand edit shows as not installed and is backed up when
        the install puts the file back, and the app's other scheduled tasks are neither changed nor listed."""
        tasks = self._platform.claude_home / SCHEDULED_TASKS_DIRECTORY
        instructions = self._platform.claude_home / install.WEEKLY_CHECK_INSTRUCTION_FILE
        source = install.REPOSITORY_ROOT / install.WEEKLY_CHECK_INSTRUCTION_FILE
        other_task = tasks / "other-task" / "SKILL.md"
        note = instructions.parent / "note.md"

        self._run_installer(apply=True)
        other_task.parent.mkdir(parents=True)
        other_task.write_text("other\n", encoding="utf-8")
        note.write_text("note\n", encoding="utf-8")
        instructions.write_text("hand edit\n", encoding="utf-8")
        expected = f"copy {install.WEEKLY_CHECK_INSTRUCTION_FILE} -> {instructions}"
        sections = self._check()
        applied = self._run_installer(apply=True)
        listed = [line for section in sections.values() for line in section if SCHEDULED_TASKS_DIRECTORY in str(line)]
        backups = list((self._platform.claude_home / "backups").rglob("SKILL.md"))

        self.assertEqual(listed, [expected])
        self.assertEqual(applied._changes, [expected])
        self.assertEqual(instructions.read_bytes(), source.read_bytes())
        self.assertEqual(other_task.read_text(encoding="utf-8"), "other\n")
        self.assertEqual(note.read_text(encoding="utf-8"), "note\n")
        self.assertEqual([path.read_text(encoding="utf-8") for path in backups], ["hand edit\n"])

    def test_execute_bits_alone_are_reported_and_set(self):
        self._run_installer(apply=True)
        script = self._platform.claude_home / "scripts" / "claude-commit.py"
        content = script.read_bytes()
        script.chmod(NOT_EXECUTABLE_MODE)
        expected = f"mode scripts/claude-commit.py -> {script}"
        dry_run = self._run_installer(apply=False)
        not_installed = self._check()[install.NOT_INSTALLED_SECTION]
        applied = self._run_installer(apply=True)

        self.assertEqual(dry_run._changes, [expected])
        self.assertEqual(not_installed, [expected])
        self.assertEqual(applied._changes, [expected])
        self.assertTrue(is_executable(script))
        self.assertEqual(script.read_bytes(), content)
        self.assertEqual(self._run_installer(apply=True)._changes, [])

    def test_install_records_the_checkout(self):
        self._run_installer(apply=True)
        record = self._platform.claude_home / install.CHECKOUT_RECORD

        self.assertEqual(record.read_text(encoding="utf-8").strip(), str(REPOSITORY_ROOT))

    def test_install_from_another_copy_keeps_the_recorded_checkout(self):
        checkout = make_checkout(Path(self._directory.name), "checkout")
        record = write_checkout_record(self._platform.claude_home, checkout)
        installer = self._run_installer(apply=True)

        self.assertEqual(record.read_text(encoding="utf-8"), f"{checkout}\n")
        self.assertIn(
            ["git", "-C", str(checkout), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            self._commands.calls,
        )
        self.assertTrue(any("Kept the recorded checkout" in note for note in installer._notes))
        self.assertEqual(
            self._check(),
            {
                install.NOT_INSTALLED_SECTION: [],
                install.CODEX_HOOKS_SECTION: [],
                install.LOCAL_ONLY_SECTION: [],
                install.MISSING_COMMANDS_SECTION: [],
                install.CLAUDE_SHELL_SECTION: [],
                install.TRASH_GIT_SECTION: [],
            },
        )

    def test_dry_run_from_another_copy_lists_no_record_change(self):
        checkout = make_checkout(Path(self._directory.name), "checkout")
        record = write_checkout_record(self._platform.claude_home, checkout)
        installer = self._run_installer(apply=False)

        self.assertFalse(any(str(record) in change for change in installer._changes))

    def test_install_replaces_a_recorded_checkout_that_is_gone(self):
        record = write_checkout_record(self._platform.claude_home, Path(self._directory.name) / "moved-away")

        self._run_installer(apply=True)
        self.assertEqual(record.read_text(encoding="utf-8"), f"{REPOSITORY_ROOT}\n")

    def test_named_checkout_replaces_the_record(self):
        record = write_checkout_record(self._platform.claude_home, make_checkout(Path(self._directory.name), "old"))
        named = make_checkout(Path(self._directory.name), "new")
        installer = self._run_installer(apply=True, checkout=named)

        self.assertEqual(record.read_text(encoding="utf-8"), f"{named}\n")
        self.assertFalse(any("Kept the recorded checkout" in note for note in installer._notes))

    def test_check_reports_codex_skills_but_not_the_app_skills(self):
        self._run_installer(apply=True)
        for name in ("made-here", ".system"):
            (self._platform.codex_home / "skills" / name).mkdir(parents=True)
        local_only = "\n".join(self._check()[install.LOCAL_ONLY_SECTION])

        self.assertIn("made-here", local_only)
        self.assertNotIn(".system", local_only)

    def test_check_does_not_report_the_folder_claude_code_moves_removed_skills_to(self):
        self._run_installer(apply=True)
        for name in ("made-here", ".trash"):
            (self._platform.claude_home / "skills" / name).mkdir(parents=True)
        local_only = "\n".join(self._check()[install.LOCAL_ONLY_SECTION])

        self.assertIn("made-here", local_only)
        self.assertNotIn(".trash", local_only)

    def test_check_reports_a_codex_config_it_cannot_change(self):
        self._run_installer(apply=True)
        config = self._platform.codex_home / "config.toml"
        config.write_text('[tui]\nstatus_line = [\n  "a",\n]\n', encoding="utf-8")
        not_installed = "\n".join(self._check()[install.NOT_INSTALLED_SECTION])

        self.assertIn("spans several lines", not_installed)

    def test_repeated_local_line_is_counted(self):
        self._run_installer(apply=True)
        instruction = self._platform.claude_home / "CLAUDE.md"
        first_line = next(line for line in instruction.read_text(encoding="utf-8").splitlines() if line.strip())
        instruction.write_text(instruction.read_text(encoding="utf-8") + first_line + "\n", encoding="utf-8")
        local_only = "\n".join(self._check()[install.LOCAL_ONLY_SECTION])

        self.assertIn("CLAUDE.md: lines the repository does not have (1)", local_only)

    def test_codex_rules_keep_local_lines(self):
        self._run_installer(apply=True)
        rules = self._platform.codex_home / "rules" / "default.rules"
        rules.write_text(rules.read_text(encoding="utf-8") + "local rule\n", encoding="utf-8")
        self._run_installer(apply=True)

        self.assertTrue(rules.read_text(encoding="utf-8").endswith("local rule\n"))
        self.assertIn(
            "default.rules: lines the repository does not have (1)",
            "\n".join(self._check()[install.LOCAL_ONLY_SECTION]),
        )

    def test_other_apps_hooks_survive_and_repository_hooks_install_unchanged(self):
        repository_hooks = read_repository_hooks()
        app_groups = {
            "Stop": [make_hook_group(PASEO_COMMAND, ""), make_hook_group(ORCA_COMMAND)],
            "SubagentStart": [make_hook_group(ORCA_COMMAND)],
        }
        installed_hooks = {event: [*repository_hooks.get(event, []), *groups] for event, groups in app_groups.items()}
        settings = self._platform.claude_home / "settings.json"

        write_settings(self._platform, {"hooks": installed_hooks})
        self._run_installer(apply=True)
        second = self._run_installer(apply=True)
        hooks = read_settings(self._platform)["hooks"]

        for event, groups in repository_hooks.items():
            self.assertEqual(hooks[event][: len(groups)], groups)
        for event, groups in app_groups.items():
            self.assertEqual(hooks[event][len(repository_hooks.get(event, [])) :], groups)
        self.assertFalse(any("settings.json" in change for change in second._changes))
        self.assertEqual(
            self._check(),
            {
                install.NOT_INSTALLED_SECTION: [],
                install.CODEX_HOOKS_SECTION: [],
                install.LOCAL_ONLY_SECTION: [
                    f"{settings}: hooks Orca added (2), kept by the install",
                    f"{settings}: hooks Paseo added (1), kept by the install",
                ],
                install.MISSING_COMMANDS_SECTION: [],
                install.CLAUDE_SHELL_SECTION: [],
                install.TRASH_GIT_SECTION: [],
            },
        )

    def test_hook_added_here_is_kept_and_reported(self):
        write_settings(self._platform, {"hooks": {"Notification": [make_hook_group(LOCAL_HOOK_COMMAND)]}})
        self._run_installer(apply=True)
        local_only = self._check()[install.LOCAL_ONLY_SECTION]
        expected = f"{self._platform.claude_home / 'settings.json'}: hooks.Notification {LOCAL_HOOK_COMMAND}"

        self.assertEqual(
            read_settings(self._platform)["hooks"]["Notification"][-1],
            make_hook_group(LOCAL_HOOK_COMMAND),
        )
        self.assertEqual([line for line in local_only if "hooks." in line], [expected])

    def test_deny_rule_added_here_is_kept_and_not_reported(self):
        write_settings(self._platform, {"permissions": {"deny": [LOCAL_DENY_RULE]}})
        self._run_installer(apply=True)
        second = self._run_installer(apply=True)
        deny = read_settings(self._platform)["permissions"]["deny"]

        self.assertEqual(deny[-1], LOCAL_DENY_RULE)
        self.assertEqual(deny[:-1], read_repository_settings()["permissions"]["deny"])
        self.assertFalse(any("settings.json" in change for change in second._changes))
        self.assertEqual(
            self._check(),
            {
                install.NOT_INSTALLED_SECTION: [],
                install.CODEX_HOOKS_SECTION: [],
                install.LOCAL_ONLY_SECTION: [],
                install.MISSING_COMMANDS_SECTION: [],
                install.CLAUDE_SHELL_SECTION: [],
                install.TRASH_GIT_SECTION: [],
            },
        )

    def test_recorded_deny_rules_the_repository_dropped_are_removed(self):
        self._run_installer(apply=True)
        settings = read_settings(self._platform)
        record = find_settings_record(self._platform)
        recorded = json.loads(record.read_text(encoding="utf-8"))

        settings["permissions"]["deny"].append(DROPPED_DENY_RULE)
        recorded["permissions"]["deny"].append(DROPPED_DENY_RULE)
        record.write_text(json.dumps(recorded), encoding="utf-8")
        write_settings(self._platform, settings)
        self._run_installer(apply=True)
        self.assertNotIn(DROPPED_DENY_RULE, read_settings(self._platform)["permissions"]["deny"])

    def test_without_a_record_a_deny_rule_from_the_history_stays(self):
        self._commands.committed_settings = {OLD_COMMIT: json.dumps({"permissions": {"deny": [DROPPED_DENY_RULE]}})}
        write_settings(self._platform, {"permissions": {"deny": [DROPPED_DENY_RULE]}})
        self._run_installer(apply=True)

        self.assertEqual(read_settings(self._platform)["permissions"]["deny"][-1], DROPPED_DENY_RULE)

    def test_first_install_removes_hooks_an_earlier_version_installed(self):
        old_hooks = {"PostCompact": [make_hook_group(DROPPED_HOOK_COMMAND)]}
        installed_hooks = {"PostCompact": [*old_hooks["PostCompact"], make_hook_group(ORCA_COMMAND)]}
        self._commands.committed_settings = {OLD_COMMIT: json.dumps({"hooks": old_hooks})}
        write_settings(self._platform, {"hooks": installed_hooks})
        self._run_installer(apply=True)
        record = find_settings_record(self._platform).read_text(encoding="utf-8")

        self.assertEqual(read_settings(self._platform)["hooks"]["PostCompact"], [make_hook_group(ORCA_COMMAND)])
        self.assertEqual(record, (REPOSITORY_ROOT / "settings.json").read_text(encoding="utf-8"))

    def test_recorded_hooks_the_repository_dropped_are_removed(self):
        dropped = {"PostCompact": [make_hook_group(DROPPED_HOOK_COMMAND)]}

        self._run_installer(apply=True)
        settings = read_settings(self._platform)

        settings["hooks"] = {**settings["hooks"], **dropped}
        find_settings_record(self._platform).write_text(
            json.dumps({"hooks": {**read_repository_hooks(), **dropped}}),
            encoding="utf-8",
        )
        write_settings(self._platform, settings)
        self._run_installer(apply=True)
        self.assertNotIn("PostCompact", read_settings(self._platform)["hooks"])

    def test_a_repository_hook_edited_here_is_set_back(self):
        repository_hooks = read_repository_hooks()
        edited_hooks = read_repository_hooks()
        guards = [handler for groups in edited_hooks.values() for group in groups for handler in group["hooks"]]

        for guard in guards:
            if guard.get("onFailure") == "block":
                guard["onFailure"] = "continue"
        write_settings(self._platform, {"hooks": edited_hooks})
        self._run_installer(apply=True)
        self.assertNotEqual(edited_hooks, repository_hooks)
        self.assertEqual(read_settings(self._platform)["hooks"], repository_hooks)
        self.assertEqual(
            self._check(),
            {
                install.NOT_INSTALLED_SECTION: [],
                install.CODEX_HOOKS_SECTION: [],
                install.LOCAL_ONLY_SECTION: [],
                install.MISSING_COMMANDS_SECTION: [],
                install.CLAUDE_SHELL_SECTION: [],
                install.TRASH_GIT_SECTION: [],
            },
        )

    def test_a_damaged_record_reads_the_history_instead(self):
        record = find_settings_record(self._platform)
        old_hooks = {"PostCompact": [make_hook_group(DROPPED_HOOK_COMMAND)]}
        repository = (REPOSITORY_ROOT / "settings.json").read_text(encoding="utf-8")

        self._commands.committed_settings = {OLD_COMMIT: json.dumps({"hooks": old_hooks})}
        write_settings(self._platform, {"hooks": old_hooks})
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text("{", encoding="utf-8")
        self._run_installer(apply=True)
        self.assertNotIn("PostCompact", read_settings(self._platform)["hooks"])
        self.assertEqual(record.read_text(encoding="utf-8"), repository)

    def test_codex_hooks_are_listed_and_their_trust_records_are_not(self):
        config = self._platform.codex_home / "config.toml"
        codex_hooks = self._platform.codex_home / "hooks.json"
        trust = '[hooks.state."/x/.codex/hooks.json:stop:0:0"]\nenabled = true\ntrusted_hash = "h"\n'
        groups = {"Stop": [make_hook_group(ORCA_COMMAND), make_hook_group(LOCAL_HOOK_COMMAND)]}

        self._run_installer(apply=True)
        config.write_text(config.read_text(encoding="utf-8") + trust, encoding="utf-8")
        codex_hooks.write_text(json.dumps({"hooks": groups}), encoding="utf-8")
        local_only = self._check()[install.LOCAL_ONLY_SECTION]

        self.assertEqual(
            [line for line in local_only if "hooks" in line],
            [
                f"{codex_hooks}: hooks.Stop {LOCAL_HOOK_COMMAND}",
                f"{codex_hooks}: hooks Orca added (1), kept by the install",
            ],
        )

    def test_dry_run_records_no_settings(self):
        self._run_installer(apply=False)

        self.assertFalse(find_settings_record(self._platform).exists())

    def test_a_vault_folder_setting_that_cannot_be_used_gets_a_note(self) -> None:
        """Any computer: an empty value, one that is not a full path, or a folder that is not there; a good folder gets
        none, and the notes stay out of what --check=json and the exit code read."""
        vault = Path(self._directory.name) / "vault"
        cases = [
            (str(vault), None),
            (str(vault / "gone"), "which is not a folder here"),
            ("~/vault", "not a full path"),
            ("", "is empty"),
        ]

        vault.mkdir()
        for value, expected in cases:
            with self.subTest(value=value):
                write_settings(self._platform, {"env": {VAULT_VARIABLE: value}})
                notes = self._list_vault_notes()
                listed = [line for section in self._check().values() for line in section if VAULT_VARIABLE in line]

                self.assertEqual(listed, [])
                if expected is None:
                    self.assertEqual(notes, [])
                else:
                    self.assertEqual(len(notes), 1)
                    self.assertIn(expected, notes[0])

    def test_a_vault_computer_without_the_setting_gets_a_note(self) -> None:
        """The agent's file and the state and vault folders each count, made as the kind of place they are."""
        self.assertEqual(self._list_vault_notes(), [])
        for marker in install.VAULT_COMPUTER_MARKERS:
            path = self._platform.home / marker
            is_file = path.suffix == ".plist"

            path.parent.mkdir(parents=True, exist_ok=True)
            with self.subTest(marker=marker):
                try:
                    if is_file:
                        path.touch()
                    else:
                        path.mkdir()
                    notes = self._list_vault_notes()
                finally:
                    if is_file:
                        path.unlink()
                    else:
                        path.rmdir()

                self.assertEqual(len(notes), 1)
                self.assertIn("is not set", notes[0])

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "needs folder permissions that apply to this user")
    def test_a_folder_the_system_refuses_is_not_judged(self) -> None:
        """A real refusal, a folder inside one this user cannot search, as macOS refuses a scheduled run the Desktop:
        the sign counts as absent and the setting's folder is left unjudged, on whichever Python runs the tests."""
        locked = Path(self._directory.name) / "locked"
        folder = locked / "vault"

        folder.mkdir(parents=True)
        locked.chmod(0)
        try:
            notes = install.describe_vault_folder_presence(folder, VAULT_VARIABLE)
            is_marked = install.is_present(folder)
        finally:
            locked.chmod(0o700)

        self.assertFalse(is_marked)
        self.assertEqual(len(notes), 1)
        self.assertIn("Could not check", notes[0])

    def test_check_shows_vault_notes_without_changing_its_result(self) -> None:
        """--check prints the note for people, while its exit code and --check=json stay what they are without the
        bad setting, since the scheduled install reads them."""
        self._run_installer(apply=True)
        settings = read_settings(self._platform)
        outputs = {False: self._run_check_here(json_output=False), True: self._run_check_here(json_output=True)}

        write_settings(self._platform, {**settings, "env": {**settings.get("env", {}), VAULT_VARIABLE: "~/vault"}})
        text_code, text = self._run_check_here(json_output=False)
        json_code, json_text = self._run_check_here(json_output=True)

        self.assertEqual(text_code, outputs[False][0])
        self.assertIn("not a full path", text)
        self.assertNotIn("not a full path", outputs[False][1])
        self.assertEqual((json_code, json_text), outputs[True])

    def _run_check_here(self, json_output: bool) -> tuple[int, str]:
        options = install.Options(
            apply=False,
            prune=False,
            allow_dirty=True,
            first_merge="",
            check=True,
            json_output=json_output,
            leave_checkout=True,
        )
        stdout = io.StringIO()

        run = mock.patch.object(install, "run_command", self._commands.run)
        which = mock.patch.object(install.shutil, "which", find_any_command)

        with run, which, redirect_stdout(stdout):
            code = install.check_here(self._platform, options, None, [])
        return code, stdout.getvalue()

    def test_vault_folder_setting_survives_and_is_not_reported(self):
        write_settings(self._platform, {"env": {VAULT_VARIABLE: FIRST_VAULT_FOLDER}})
        self._run_installer(apply=True)
        local_only = "\n".join(self._check()[install.LOCAL_ONLY_SECTION])

        self.assertEqual(read_settings(self._platform)["env"][VAULT_VARIABLE], FIRST_VAULT_FOLDER)
        self.assertNotIn(VAULT_VARIABLE, local_only)

    def test_per_computer_prompt_setting_and_keybindings_survive_and_are_not_reported(self):
        keybindings = self._platform.claude_home / KEYBINDINGS_FILE
        settings = self._platform.claude_home / "settings.json"

        write_settings(self._platform, {SKIP_PROMPT_SETTING: False, LOCAL_SETTING: True})
        keybindings.write_text(KEYBINDINGS_TEXT, encoding="utf-8")
        self._run_installer(apply=True, prune=True)
        self._run_installer(apply=True, prune=True)
        local_only = self._check()[install.LOCAL_ONLY_SECTION]

        self.assertIs(read_settings(self._platform)[SKIP_PROMPT_SETTING], False)
        self.assertEqual(keybindings.read_text(encoding="utf-8"), KEYBINDINGS_TEXT)
        self.assertEqual(local_only, [f"{settings}: {LOCAL_SETTING}"])

    def test_install_without_a_vault_folder_setting_adds_none(self):
        self._run_installer(apply=True)

        self.assertNotIn(VAULT_VARIABLE, read_settings(self._platform)["env"])
        self.assertEqual(
            self._check(),
            {
                install.NOT_INSTALLED_SECTION: [],
                install.CODEX_HOOKS_SECTION: [],
                install.LOCAL_ONLY_SECTION: [],
                install.MISSING_COMMANDS_SECTION: [],
                install.CLAUDE_SHELL_SECTION: [],
                install.TRASH_GIT_SECTION: [],
            },
        )

    def test_two_computers_keep_their_own_vault_folders(self):
        repository = json.loads((REPOSITORY_ROOT / "settings.json").read_text(encoding="utf-8"))
        other = make_test_platform(Path(self._directory.name) / "other")
        folders = {self._platform: FIRST_VAULT_FOLDER, other: SECOND_VAULT_FOLDER}
        options = install.Options(apply=True, prune=False, allow_dirty=True, first_merge="")

        for platform, folder in folders.items():
            write_settings(platform, {"env": {VAULT_VARIABLE: folder}})
            run_installer_on(platform, StubCommands(platform.codex_home / "config.toml"), options)
        self._run_installer(apply=True)
        for platform, folder in folders.items():
            self.assertEqual(read_settings(platform)["env"][VAULT_VARIABLE], folder)
        self.assertFalse(install.list_setting_names(repository) & set(install.PER_COMPUTER_SETTINGS))

    def test_scheduled_tasks_of_the_app_are_left_alone(self):
        task = self._platform.claude_home / SCHEDULED_TASKS_DIRECTORY / "weekly-review" / "SKILL.md"
        task.parent.mkdir(parents=True)
        task.write_text(LOCAL_LINE + "\n", encoding="utf-8")
        installer = self._run_installer(apply=True, prune=True)
        local_only = "\n".join(self._check()[install.LOCAL_ONLY_SECTION])

        self.assertEqual(task.read_text(encoding="utf-8"), LOCAL_LINE + "\n")
        other_changes = [
            change
            for change in installer._changes
            if SCHEDULED_TASKS_DIRECTORY in change and install.WEEKLY_CHECK_INSTRUCTION_FILE not in change
        ]

        self.assertEqual(other_changes, [])
        self.assertNotIn(SCHEDULED_TASKS_DIRECTORY, local_only)

    def _check(self) -> dict[str, Any]:
        return list_check_sections(self._platform, self._commands)

    def _list_vault_notes(self) -> list[str]:
        notes = self._run_installer(apply=False)._notes

        return [note for note in notes if VAULT_VARIABLE in note]

    def _run_installer(
        self,
        apply: bool,
        prune: bool = False,
        first_merge: str = "",
        checkout: Path | None = None,
    ) -> "install.Installer":
        options = install.Options(
            apply=apply,
            prune=prune,
            allow_dirty=True,
            first_merge=first_merge,
            checkout=checkout,
        )

        return run_installer_on(self._platform, self._commands, options)

    def _find_commit_hook_link(self) -> Path:
        return self._commands.git_common_dir / install.GIT_HOOKS_DIRECTORY / install.COMMIT_HOOK_NAME


class CodexHookHashTest(unittest.TestCase):
    def test_hash_is_the_one_codex_gives(self) -> None:
        for event, group, expected in CODEX_HASH_VECTORS:
            with self.subTest(event=event, group=group):
                self.assertEqual(install.make_codex_hook_hash(event, group), expected)

    def test_key_names_the_file_event_and_place(self) -> None:
        key = install.make_codex_hook_key(Path("/h/.codex/hooks.json"), "PreToolUse", 2)

        self.assertEqual(key, "/h/.codex/hooks.json:pre_tool_use:2:0")

    def test_states_are_read_as_codex_writes_them(self) -> None:
        text = (
            'model = "x"\n[hooks.state."/h/hooks.json:stop:0:0"]\nenabled = false\n\n'
            '[hooks.state."/h/hooks.json:pre_tool_use:1:0"]\nenabled = true\ntrusted_hash = "sha256:ab"\n'
            "[other]\nenabled = false\n"
        )

        self.assertEqual(
            install.read_codex_hook_states(text),
            {
                "/h/hooks.json:stop:0:0": {"enabled": False},
                "/h/hooks.json:pre_tool_use:1:0": {"enabled": True, "trusted_hash": "sha256:ab"},
            },
        )

    def test_states_codex_skips_are_left_out(self) -> None:
        for table in ['enabled = "false"\ntrusted_hash = "sha256:ab"', "enabled = 0", "trusted_hash = 5"]:
            with self.subTest(table=table):
                self.assertEqual(install.read_codex_hook_states(f'[hooks.state."k"]\n{table}\n'), {})

    def test_single_quoted_states_are_read(self) -> None:
        text = "[ hooks.state.' k ' ]\ntrusted_hash = 'sha256:ab'  # trusted in /hooks\n"

        self.assertEqual(install.read_codex_hook_states(text), {"k": {"trusted_hash": "sha256:ab"}})

    def test_states_in_another_form_are_not_guessed(self) -> None:
        texts = [
            'model = "x"\nhooks.state."k".trusted_hash = "sha256:ab"\n',
            '[hooks]\nstate = { "k" = { trusted_hash = "sha256:ab" } }\n',
            '[hooks.state]\n"k" = { trusted_hash = "sha256:ab" }\n',
            '[hooks.state."k"]\ntrusted_hash = """sha256:ab"""\n',
        ]

        for text in texts:
            with self.subTest(text=text):
                self.assertIsNone(install.read_codex_hook_states(text))


class CodexLinesTest(unittest.TestCase):
    def setUp(self) -> None:
        self._settings = json.loads((REPOSITORY_ROOT / "settings.json").read_text(encoding="utf-8"))

    def test_lines_run_the_settings_hooks_the_codex_way(self) -> None:
        hooks = install.make_codex_hooks(self._settings, make_applied_coverage(), CODEX_ENVIRONMENT, CLAUDE_HOME_TEXT)
        variables = self._settings["env"]
        shell_guard = 'python3 "$HOME/.claude/scripts/shell-guard-hook.py" --tool codex'
        refusal = "The shell-guard-hook.py check could not run, so Codex refuses this call; tell the user."
        reply_language = 'python3 "$HOME/.claude/scripts/reply-language-hook.py" --tool codex'

        self.assertEqual(
            [(hook.event, hook.check) for hook in hooks],
            [
                ("PreToolUse", "shell-guard-hook.py"),
                ("PreToolUse", "bypass-guard-hook.py"),
                ("PreToolUse", "notes-place-hook.py"),
                ("Stop", "reply-language-hook.py"),
            ],
        )
        self.assertEqual(
            hooks[0].group,
            {
                "matcher": "Bash",
                "hooks": [
                    {
                        "type": "command",
                        "command": f"{shell_guard} || {{ echo '{refusal}' >&2; exit 2; }}",
                        "timeout": 30,
                    }
                ],
            },
        )
        self.assertNotIn("matcher", hooks[1].group)
        self.assertEqual(hooks[2].group["matcher"], "Bash|apply_patch")
        self.assertTrue(hooks[2].command.startswith(f"SKILL_GATE={variables['SKILL_GATE']} python3 "))
        self.assertEqual(
            hooks[3].group,
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": f"REPLY_LANGUAGE={variables['REPLY_LANGUAGE']} {reply_language}",
                        "timeout": 10,
                    }
                ]
            },
        )

    def test_a_check_gets_the_refusing_ending_in_codex_only_when_one_of_its_features_answers_there(self) -> None:
        """Codex reads exit 2 as a refusal, so a check whose entry blocks on failure in Claude Code gets the refusing
        ending in Codex only when a feature applied there answers calls; one that only records or gives notices keeps
        a failed run a notice, as the bypass guard will once it enforces (review of its enforcing preparation,
        2026-12-05)."""
        bypass_guard = "bypass-guard-hook.py"
        unwrapped = f'python3 "$HOME/.claude/scripts/{bypass_guard}" --tool codex'
        ending = f"exit {install.CODEX_BLOCKING_EXIT}; }}"
        applied = {**APPLIED_CODEX_HOOKS, "shell-guard.questions": APPLIED_CODEX_HOOKS["shell-guard.git-refusals"]}
        cases = [("record", False), ("notice", False), ("ask", True), ("block", True)]

        for group in self._settings[install.HOOKS_KEY]["PreToolUse"]:
            for handler in group[install.HOOK_HANDLERS_KEY]:
                if bypass_guard in handler[install.HOOK_COMMAND_KEY]:
                    handler[install.HOOK_ON_FAILURE_KEY] = install.BLOCKING_ON_FAILURE
        for action, refuses in cases:
            with self.subTest(action=action):
                coverage = make_applied_coverage(applied)
                actions = {"bypass-guard.observe": action, "shell-guard.questions": "record"}

                for feature in coverage["features"]:
                    feature["action"] = actions.get(feature["id"], feature["action"])
                hooks = install.make_codex_hooks(self._settings, coverage, CODEX_ENVIRONMENT, CLAUDE_HOME_TEXT)
                commands = {hook.check: hook.command for hook in hooks}

                self.assertEqual(commands[bypass_guard].endswith(ending), refuses)
                self.assertEqual(commands[bypass_guard] == unwrapped, not refuses)
                self.assertTrue(commands["shell-guard-hook.py"].endswith(ending))

    def test_session_start_keeps_its_source_matcher(self) -> None:
        coverage = make_applied_coverage({"reply-language.reminders": [{"event": "SessionStart"}]})
        hooks = install.make_codex_hooks(self._settings, coverage, CODEX_ENVIRONMENT, CLAUDE_HOME_TEXT)

        self.assertEqual([(hook.event, hook.group.get("matcher")) for hook in hooks], [("SessionStart", "compact")])

    def test_an_applied_check_settings_json_does_not_run_stops_the_install(self) -> None:
        coverage = make_applied_coverage(
            {"shell-guard.git-refusals": [{"event": "PermissionRequest", "tools": ["Bash"]}]}
        )

        with self.assertRaises(install.InstallError):
            install.make_codex_hooks(self._settings, coverage, CODEX_ENVIRONMENT, CLAUDE_HOME_TEXT)

    def test_untested_environment_gets_no_lines(self) -> None:
        coverage = make_applied_coverage()

        self.assertEqual(install.make_codex_hooks(self._settings, coverage, "codex-linux", CLAUDE_HOME_TEXT), [])

    def test_a_moved_claude_folder_is_named_by_its_path_inside_the_double_quotes(self) -> None:
        home = Path("/Users/someone")
        platform = install.detect_platform({"HOME": str(home), "CLAUDE_CONFIG_DIR": '/tmp/a "b" $c'}, "Darwin")
        usual = install.detect_platform({"HOME": str(home)}, "Darwin")

        self.assertEqual(install.make_claude_home_text(usual), CLAUDE_HOME_TEXT)
        self.assertEqual(install.make_claude_home_text(platform), '/tmp/a \\"b\\" \\$c')


class CodexHooksInstallTest(unittest.TestCase):
    """Our Codex lines next to other apps' lines and their trust, as Codex 0.163.0 keeps them."""

    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self._platform = make_test_platform(Path(self._directory.name))
        self._commands = StubCommands(self._platform.codex_home / "config.toml")
        self._config = self._platform.codex_home / "config.toml"
        self._hooks_file = self._platform.codex_home / "hooks.json"
        self._other_hooks = {
            "PreToolUse": [make_hook_group(ORCA_COMMAND)],
            "Stop": [make_hook_group(ORCA_COMMAND), PASEO_CODEX_GROUP],
        }
        coverage_patch = mock.patch.object(install, "load_coverage", return_value=make_applied_coverage())

        coverage_patch.start()
        self.addCleanup(coverage_patch.stop)
        self.addCleanup(self._directory.cleanup)
        write_codex_hooks(self._platform, self._other_hooks)
        self._config.write_text(
            make_trust_table(self._platform, "PreToolUse", 0, self._other_hooks["PreToolUse"][0])
            + make_trust_table(self._platform, "Stop", 0, self._other_hooks["Stop"][0], enabled=False),
            encoding="utf-8",
        )
        self._other_states = self._read_states()
        self._ours = install.make_codex_hooks(
            json.loads((REPOSITORY_ROOT / "settings.json").read_text(encoding="utf-8")),
            make_applied_coverage(),
            CODEX_ENVIRONMENT,
            CLAUDE_HOME_TEXT,
        )

    def test_lines_follow_other_apps_and_leave_their_trust_alone(self) -> None:
        self._run()
        second = self._run()
        hooks = read_codex_hooks(self._platform)

        self.assertEqual(hooks["PreToolUse"], [*self._other_hooks["PreToolUse"], *self._our_groups("PreToolUse")])
        self.assertEqual(hooks["Stop"], [*self._other_hooks["Stop"], *self._our_groups("Stop")])
        self.assertEqual(self._read_states(), self._other_states)
        self.assertFalse(any("hooks.json" in change for change in second._changes))

    def test_dry_run_writes_neither_lines_nor_record(self) -> None:
        installer = self._run(apply=False)

        self.assertEqual(read_codex_hooks(self._platform), self._other_hooks)
        self.assertIn(f"write {self._hooks_file}", installer._changes)
        self.assertFalse(self._find_record().exists())

    def test_changed_line_is_replaced_where_it_stands(self) -> None:
        record = {"lines": [{"event": "Stop", "check": "reply-language-hook.py", "command": OLD_CODEX_COMMAND}]}

        write_codex_hooks(self._platform, {"Stop": [make_hook_group(OLD_CODEX_COMMAND), make_hook_group(ORCA_COMMAND)]})
        self._find_record().parent.mkdir(parents=True, exist_ok=True)
        self._find_record().write_text(json.dumps(record), encoding="utf-8")
        self._run()
        self.assertEqual(
            read_codex_hooks(self._platform)["Stop"], [*self._our_groups("Stop"), make_hook_group(ORCA_COMMAND)]
        )

    def test_removal_takes_out_only_our_lines(self) -> None:
        self._run()
        dry_run = self._run(apply=False, remove=True)

        self.assertIn(f"write {self._hooks_file}", dry_run._changes)
        self.assertNotEqual(read_codex_hooks(self._platform), self._other_hooks)
        self._run(remove=True)
        self.assertEqual(read_codex_hooks(self._platform), self._other_hooks)
        self.assertEqual(json.loads(self._find_record().read_text(encoding="utf-8")), {"lines": []})
        self.assertEqual(self._read_states(), self._other_states)

    def test_removal_that_would_move_another_line_stops(self) -> None:
        self._run()
        hooks = read_codex_hooks(self._platform)

        hooks["Stop"] = [hooks["Stop"][-1], *hooks["Stop"][:-1]]
        write_codex_hooks(self._platform, hooks)
        text = self._hooks_file.read_text(encoding="utf-8")
        installer = self._run(remove=True)

        with self.assertRaises(install.InstallError):
            installer.check_conflicts()
        self.assertEqual(self._hooks_file.read_text(encoding="utf-8"), text)

    def test_check_lists_what_keeps_our_lines_from_running(self) -> None:
        self._run()
        shell_guard, bypass_guard, notes_place, reply_language = self._ours
        tables = [
            make_trust_table(self._platform, "PreToolUse", 1, shell_guard.group),
            make_trust_table(self._platform, "PreToolUse", 2, None) + 'trusted_hash = "sha256:00"\n',
            make_trust_table(self._platform, "PreToolUse", 3, notes_place.group, enabled=False),
        ]

        self._config.write_text(self._config.read_text(encoding="utf-8") + "".join(tables), encoding="utf-8")
        lines = self._check()[install.CODEX_HOOKS_SECTION]

        self.assertEqual(len(lines), 3, lines)
        self.assertTrue(
            lines[0].startswith(f"hooks.json PreToolUse {bypass_guard.check}: changed since it was trusted")
        )
        self.assertTrue(lines[1].startswith(f"hooks.json PreToolUse {notes_place.check}: turned off"))
        self.assertTrue(lines[2].startswith(f"hooks.json Stop {reply_language.check}: not trusted in Codex yet"))

    def test_check_is_clean_once_every_line_is_trusted(self) -> None:
        self._run()
        self._trust_our_lines()
        sections = self._check()

        self.assertEqual(sections[install.NOT_INSTALLED_SECTION], [])
        self.assertEqual(sections[install.CODEX_HOOKS_SECTION], [])
        self.assertEqual(
            sections[install.LOCAL_ONLY_SECTION],
            [
                f"{self._hooks_file}: hooks Orca added (2), kept by the install",
                f"{self._hooks_file}: hooks Paseo added (1), kept by the install",
            ],
        )

    def test_check_lists_another_codex_version_and_a_login_shell_that_prints(self) -> None:
        self._run()
        self._trust_our_lines()
        self._commands.codex_version = "0.164.0"
        self._commands.shell_output = f"Welcome back\n{install.LOGIN_SHELL_PROBE_ANSWER}"
        lines = self._check()[install.CODEX_HOOKS_SECTION]

        self.assertEqual(len(lines), 2, lines)
        self.assertIn("Codex 0.164.0 is installed", lines[0])
        self.assertIn("/bin/sh, started as a login shell, prints text", lines[1])

    def test_check_lists_a_login_shell_that_drops_an_answer_or_a_reason(self) -> None:
        self._run()
        self._trust_our_lines()

        for output, errors in [("", install.LOGIN_SHELL_PROBE_REASON), (install.LOGIN_SHELL_PROBE_ANSWER, "")]:
            with self.subTest(output=output, errors=errors):
                self._commands.shell_output = output
                self._commands.shell_errors = errors
                lines = self._check()[install.CODEX_HOOKS_SECTION]

                self.assertEqual(len(lines), 1, lines)
                self.assertIn("drops a check's answer or reason", lines[0])

    def test_check_lists_an_unread_codex_version_and_a_login_shell_that_never_answers(self) -> None:
        self._run()
        self._trust_our_lines()
        self._commands.codex_version = ""
        self._commands.shell_exit = None
        lines = self._check()[install.CODEX_HOOKS_SECTION]

        self.assertEqual(len(lines), 2, lines)
        self.assertIn("Codex's version could not be read", lines[0])
        self.assertIn("is slow to start", lines[1])
        self.assertEqual(self._commands.shell_timeout, install.LOGIN_SHELL_TIMEOUT_SECONDS)

    def test_check_lists_a_codex_version_read_that_does_not_answer_as_unread(self) -> None:
        self._run()
        self._trust_our_lines()
        self._commands.slow_commands = [[install.CODEX_TOOL, install.VERSION_OPTION]]
        lines = self._check()[install.CODEX_HOOKS_SECTION]

        self.assertEqual(len(lines), 1, lines)
        self.assertIn("Codex's version could not be read", lines[0])
        self.assertEqual(set(self._commands.slow_timeouts), {install.TOOL_VERSION_SECONDS})

    def test_linux_takes_our_lines_out(self) -> None:
        self._run()
        self._run(platform=dataclasses.replace(self._platform, system_name="Linux"))
        self.assertEqual(read_codex_hooks(self._platform), self._other_hooks)

    def test_no_lines_where_codex_is_missing(self) -> None:
        self._run(which=find_commands_but_codex)
        self.assertEqual(read_codex_hooks(self._platform), self._other_hooks)

    def test_blank_hooks_file_reads_as_one_without_lines(self) -> None:
        self._hooks_file.write_text("\n", encoding="utf-8")
        installer = self._run()

        installer.check_conflicts()
        self.assertEqual(read_codex_hooks(self._platform)["Stop"], self._our_groups("Stop"))

    def test_unreadable_hooks_file_is_left_alone(self) -> None:
        for content in [b"{", "{}".encode("utf-16")]:
            with self.subTest(content=content):
                self._hooks_file.write_bytes(content)
                installer = self._run()

                with self.assertRaises(install.InstallError):
                    installer.check_conflicts()
                self.assertEqual(self._hooks_file.read_bytes(), content)

    def test_line_another_app_writes_at_the_last_moment_stays(self) -> None:
        copy_mode = install.copy_file_mode

        def write_late_line(source: Path, destination: Path) -> None:
            if source == self._hooks_file.resolve():
                hooks = read_codex_hooks(self._platform)

                hooks["Stop"].append(make_hook_group(LATE_COMMAND))
                write_codex_hooks(self._platform, hooks)
            copy_mode(source, destination)

        with mock.patch.object(install, "copy_file_mode", write_late_line):
            installer = self._run()
        with self.assertRaises(install.InstallError):
            installer.check_conflicts()
        self.assertEqual(
            read_codex_hooks(self._platform)["Stop"], [*self._other_hooks["Stop"], make_hook_group(LATE_COMMAND)]
        )
        self.assertFalse(self._find_record().exists())

    def test_lines_run_the_scripts_in_a_moved_claude_folder(self) -> None:
        claude_home = Path(self._directory.name) / 'moved "claude" $folder'
        script = claude_home / "scripts" / "reply-language-hook.py"
        environment = {**os.environ, "HOME": str(Path(self._directory.name) / "elsewhere")}

        self._run(platform=dataclasses.replace(self._platform, claude_home=claude_home))
        script.write_text('import sys\nprint("ran", *sys.argv[1:])\n', encoding="utf-8")
        command = read_codex_hooks(self._platform)["Stop"][-1]["hooks"][0]["command"]
        result = subprocess.run(
            ["/bin/sh", "-c", command], capture_output=True, text=True, env=environment, check=False
        )

        self.assertEqual(result.stdout, "ran --tool codex\n", result.stderr)

    def test_check_lists_a_hooks_file_codex_skips(self) -> None:
        self._run()
        self._trust_our_lines()
        text = self._hooks_file.read_text(encoding="utf-8")
        changes: list[tuple[str, Callable[[dict[str, Any]], None]]] = [
            ("top-level key 'version'", lambda value: value.update(version=1)),
            (
                "PreToolUse handler has no type",
                lambda value: value["hooks"]["PreToolUse"][0]["hooks"][0].update(type="x"),
            ),
            (
                "PreToolUse handler's timeout",
                lambda value: value["hooks"]["PreToolUse"][0]["hooks"][0].update(timeout="9"),
            ),
            ("Stop line is not shaped", lambda value: value["hooks"]["Stop"][0].update(matcher=5)),
        ]

        for expected, change in changes:
            with self.subTest(expected=expected):
                value = json.loads(text)

                change(value)
                self._hooks_file.write_text(json.dumps(value), encoding="utf-8")
                lines = self._check()[install.CODEX_HOOKS_SECTION]

                self.assertEqual(len(lines), 1, lines)
                self.assertIn(expected, lines[0])

    def test_check_reads_trust_as_codex_does(self) -> None:
        self._run()
        others = self._config.read_text(encoding="utf-8")
        ours = self._make_our_trust_tables()
        single_quoted = "\n".join(
            line.replace('"', "'") if line.startswith(("[hooks.state", "trusted_hash")) else line
            for line in ours.splitlines()
        )
        cases = [
            ("text in place of a boolean", others + ours.replace("enabled = true", 'enabled = "true"'), 4),
            ("a number in place of a boolean", others + ours.replace("enabled = true", "enabled = 1"), 4),
            ("single quotes", others + single_quoted + "\n", 0),
            ("dotted keys", f'hooks.state."x".trusted_hash = "sha256:00"\n{others}{ours}', 1),
        ]

        for name, text, count in cases:
            with self.subTest(name=name):
                self._config.write_text(text, encoding="utf-8")
                lines = self._check()[install.CODEX_HOOKS_SECTION]

                self.assertEqual(len(lines), count, lines)
                self.assertTrue(
                    all("not trusted in Codex yet" in line or "config.toml keeps" in line for line in lines)
                )

    def test_line_sharing_its_place_with_another_handler_stops_install_and_removal(self) -> None:
        self._run()
        hooks = read_codex_hooks(self._platform)
        record = self._find_record().read_text(encoding="utf-8")

        hooks["Stop"][-1]["hooks"].append({"type": "command", "command": LATE_COMMAND})
        write_codex_hooks(self._platform, hooks)
        text = self._hooks_file.read_text(encoding="utf-8")

        for remove in [False, True]:
            with self.subTest(remove=remove):
                installer = self._run(remove=remove)

                with self.assertRaises(install.InstallError):
                    installer.check_conflicts()
                self.assertEqual(self._hooks_file.read_text(encoding="utf-8"), text)
                self.assertEqual(self._find_record().read_text(encoding="utf-8"), record)

    def test_damaged_record_stops_install_and_removal(self) -> None:
        self._run()
        text = self._hooks_file.read_text(encoding="utf-8")

        for damaged in ["{", "[]", '{"lines": [{"event": "Stop"}]}']:
            for remove in [False, True]:
                with self.subTest(damaged=damaged, remove=remove):
                    self._find_record().write_text(damaged, encoding="utf-8")
                    installer = self._run(remove=remove)

                    with self.assertRaises(install.InstallError):
                        installer.check_conflicts()
                    self.assertEqual(self._hooks_file.read_text(encoding="utf-8"), text)

    def test_removal_works_from_the_record_when_the_repository_cannot_make_the_lines(self) -> None:
        broken = make_applied_coverage(
            {"shell-guard.git-refusals": [{"event": "PermissionRequest", "tools": ["Bash"]}]}
        )

        self._run()
        with mock.patch.object(install, "load_coverage", return_value=broken):
            installer = self._run(remove=True)
        installer.check_conflicts()
        self.assertEqual(read_codex_hooks(self._platform), self._other_hooks)

    def test_file_changed_during_the_merge_is_not_written(self) -> None:
        options = install.Options(apply=True, prune=False, allow_dirty=True, first_merge="")
        installer = install.Installer(self._platform, options, self._commands.run, find_any_command)
        text = self._hooks_file.read_text(encoding="utf-8")

        self.assertFalse(installer._write_codex_hooks(self._hooks_file, "{}", "what the merge read"))
        self.assertEqual(self._hooks_file.read_text(encoding="utf-8"), text)
        self.assertTrue(installer._conflicts)

    def _our_groups(self, event: str) -> list[Any]:
        return [hook.group for hook in self._ours if hook.event == event]

    def _trust_our_lines(self) -> None:
        self._config.write_text(
            self._config.read_text(encoding="utf-8") + self._make_our_trust_tables(), encoding="utf-8"
        )

    def _make_our_trust_tables(self) -> str:
        hooks = read_codex_hooks(self._platform)
        tables = [
            make_trust_table(self._platform, hook.event, hooks[hook.event].index(hook.group), hook.group)
            for hook in self._ours
        ]

        return "".join(tables)

    def _read_states(self) -> dict[str, Any]:
        states = install.read_codex_hook_states(self._config.read_text(encoding="utf-8"))

        self.assertIsNotNone(states)
        return dict(states or {})

    def _find_record(self) -> Path:
        record: Path = self._platform.codex_home / install.STATE_DIRECTORY / install.CODEX_HOOKS_RECORD

        return record

    def _check(self) -> dict[str, Any]:
        return list_check_sections(self._platform, self._commands)

    def _run(
        self,
        apply: bool = True,
        remove: bool = False,
        platform: Any = None,
        which: Callable[[str], str | None] = find_any_command,
    ) -> Any:
        options = install.Options(apply=apply, prune=False, allow_dirty=True, first_merge="", remove_codex_hooks=remove)
        installer = install.Installer(platform or self._platform, options, self._commands.run, which)

        with redirect_stdout(io.StringIO()):
            if remove:
                installer.remove_codex_hooks()
            else:
                installer.install()
        return installer


class ParseOptionsTest(unittest.TestCase):
    def test_from_upstream_keeps_the_install_options(self):
        options = install.parse_options(["--from-upstream", "--apply", "--prune"])

        self.assertTrue(options.from_upstream)
        self.assertTrue(options.apply)
        self.assertTrue(options.prune)

    def test_checkout_is_resolved(self):
        options = install.parse_options(["--checkout", str(REPOSITORY_ROOT / "scripts" / "..")])

        self.assertEqual(options.checkout, REPOSITORY_ROOT)

    def test_checkout_needs_the_install_script(self):
        with tempfile.TemporaryDirectory() as directory:
            self._assert_refused(["--checkout", directory])

    def test_check_takes_neither_from_upstream_nor_checkout(self):
        self._assert_refused(["--check", "--from-upstream"])
        self._assert_refused(["--check", "--checkout", str(REPOSITORY_ROOT)])

    def test_revision_needs_from_upstream(self):
        self._assert_refused(["--revision", "origin/main~1"])
        self.assertEqual(install.parse_options(["--from-upstream", "--revision", "abc"]).revision, "abc")

    def test_codex_hook_removal_changes_only_this_computer(self) -> None:
        self.assertTrue(install.parse_options(["--remove-codex-hooks", "--apply"]).remove_codex_hooks)
        self._assert_refused(["--remove-codex-hooks", "--check"])
        self._assert_refused(["--remove-codex-hooks", "--from-upstream"])

    def _assert_refused(self, arguments: list[str]) -> None:
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            install.parse_options(arguments)


class ResolveCheckoutTest(unittest.TestCase):
    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self._root = Path(self._directory.name)

    def tearDown(self):
        self._directory.cleanup()

    def test_named_checkout_comes_first(self):
        named = self._root / "named"
        recorded = make_checkout(self._root, "recorded")

        self.assertEqual(install.resolve_checkout(named, recorded, self._root), named)

    def test_recorded_checkout_stays_while_it_has_the_install_script(self):
        recorded = make_checkout(self._root, "recorded")

        self.assertEqual(install.resolve_checkout(None, recorded, self._root), recorded)

    def test_this_checkout_is_used_without_a_usable_record(self):
        self.assertEqual(install.resolve_checkout(None, self._root / "gone", self._root), self._root)
        self.assertEqual(install.resolve_checkout(None, None, self._root), self._root)


class FromUpstreamTest(unittest.TestCase):
    """Runs real git in temporary repositories, with this computer's git settings left out."""

    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self._root = Path(self._directory.name)
        self._platform = install.Platform(
            system_name="Darwin",
            home=self._root,
            claude_home=self._root / ".claude",
            codex_home=self._root / ".codex",
            application_paths=(),
            hook_commands=("python3",),
            links_ego_skill=False,
            git_ignore_default=self._root / ".config" / "git" / "ignore",
        )
        self._options = install.Options(apply=True, prune=False, allow_dirty=False, first_merge="", from_upstream=True)
        self._executed: list[list[str]] = []
        self._descriptors: list[int | None] = []
        self._copies: list[Path] = []
        self._copy_files: list[list[str]] = []
        self._copy_contents: list[str] = []
        self._output = io.StringIO()
        git_settings = {"GIT_CONFIG_GLOBAL": str(self._root / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1"}
        environment = mock.patch.dict(os.environ, git_settings)

        environment.start()
        self.addCleanup(environment.stop)

    def tearDown(self):
        self._directory.cleanup()

    def test_a_failed_clone_keeps_the_installed_record(self):
        """The record is forgotten only once the copy is ready to run (review of the code, 2026-12-06)."""
        checkout = self._make_checkout_behind_its_upstream()
        record = install.find_installed_record(self._root)

        record.parent.mkdir(parents=True)
        install.write_installed_record(record, PREVIOUS_COMMIT, self._platform)
        with (
            mock.patch.object(install, "clone_commit", side_effect=install.InstallError(1, "clone failed")),
            self.assertRaises(install.InstallError),
        ):
            self._install_from_upstream(checkout)
        self.assertTrue(record.exists())

    def test_an_install_forgets_the_record_just_before_the_copy_runs(self):
        checkout = self._make_checkout_behind_its_upstream()
        record = install.find_installed_record(self._root)
        seen: list[bool] = []

        record.parent.mkdir(parents=True)
        install.write_installed_record(record, PREVIOUS_COMMIT, self._platform)
        with mock.patch.object(self, "_execute", lambda arguments, descriptor: seen.append(record.exists()) or 0):
            self._install_from_upstream(checkout)
        self.assertEqual(seen, [False])

    def test_installs_the_pushed_commit_and_leaves_out_the_work_here(self):
        checkout = self._make_checkout_behind_its_upstream()
        code = self._install_from_upstream(checkout)

        self.assertEqual(code, 7)
        self.assertEqual(self._copy_contents, ["second\n"])
        self.assertEqual(self._copy_files, [["pushed.txt", "scripts"]])
        self.assertFalse(self._copies[0].exists())
        self.assertEqual(self._executed[0][:2], [sys.executable, "-I"])
        self.assertEqual(self._executed[0][3:], ["--checkout", str(checkout), "--apply"])
        self.assertEqual(self._descriptors[0] is not None, sys.platform != "win32")

    def test_a_task_branch_installs_the_remote_default_branch_not_its_own_upstream(self):
        checkout = self._make_checkout_behind_its_upstream()

        self._git(checkout, "checkout", "-q", "-b", "task")
        self._commit(checkout, "task work")
        self._git(checkout, "push", "-q", "-u", "origin", "task")
        code = self._install_from_upstream(checkout)

        self.assertEqual(code, 7)
        self.assertEqual(self._copy_contents, ["second\n"])
        self.assertIn("Installing origin/main", self._output.getvalue())

    def test_the_copy_keeps_the_recorded_checkout(self):
        recorded = make_checkout(self._root, "recorded")

        write_checkout_record(self._platform.claude_home, recorded)
        self._install_from_upstream(self._make_checkout_behind_its_upstream())
        self.assertEqual(self._executed[0][3:5], ["--checkout", str(recorded)])

    def test_a_revision_the_default_branch_holds_is_installed_and_not_passed_on(self):
        checkout = self._make_checkout_behind_its_upstream()
        self._options = install.Options(
            apply=True,
            prune=False,
            allow_dirty=False,
            first_merge="",
            from_upstream=True,
            revision="origin/main~1",
        )
        code = self._install_from_upstream(checkout)

        self.assertEqual(code, 7)
        self.assertEqual(self._copy_contents, ["first\n"])
        self.assertEqual(self._executed[0][3:], ["--checkout", str(checkout), "--apply"])

    def test_a_revision_the_default_branch_does_not_hold_is_refused(self):
        checkout = self._make_checkout_behind_its_upstream()
        self._options = install.Options(
            apply=True,
            prune=False,
            allow_dirty=False,
            first_merge="",
            from_upstream=True,
            revision="HEAD",
        )

        with self.assertRaises(install.InstallError):
            self._install_from_upstream(checkout)
        self.assertEqual(self._executed, [])

    def test_a_failed_fetch_installs_the_upstream_as_fetched_last(self):
        checkout = self._make_checkout_behind_its_upstream()

        self._git(checkout, "remote", "set-url", "origin", UNREACHABLE_REMOTE)
        code = self._install_from_upstream(checkout)

        self.assertEqual(code, 7)
        self.assertIn("Could not fetch", self._output.getvalue())
        self.assertEqual(self._copy_contents, ["second\n"])

    def test_a_checkout_without_upstream_stops(self):
        checkout = self._root / "alone"

        self._git(self._root, "init", "-q", "-b", "main", str(checkout))
        with self.assertRaises(install.InstallError) as raised:
            self._install_from_upstream(checkout)
        self.assertEqual(raised.exception.exit_code, install.EXIT_COMMAND_FAILED)
        self.assertEqual(self._executed, [])

    def test_a_failed_clone_leaves_no_copy(self):
        calls: list[list[str]] = []

        def run(arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
            is_clone = list(arguments[:2]) == ["git", "clone"]

            calls.append(list(arguments))
            return subprocess.CompletedProcess(arguments, 128 if is_clone else 0, stdout="origin/main\n", stderr="")

        with (
            mock.patch.object(install, "find_source_repository", lambda run, repository: repository),
            redirect_stdout(io.StringIO()),
            self.assertRaises(install.InstallError),
        ):
            install.run_from_upstream(self._root, self._platform, self._options, run, self._execute)
        self.assertFalse(Path(calls[-1][-1]).parent.exists())
        self.assertEqual(self._executed, [])

    def test_copy_arguments_carry_the_install_options(self):
        every_option = install.Options(apply=True, prune=True, allow_dirty=True, first_merge="keep-local")
        dry_run = install.Options(apply=False, prune=False, allow_dirty=False, first_merge="")
        checkout = Path("/checkout")

        self.assertEqual(
            install.make_copy_arguments(every_option, checkout),
            ["--checkout", str(checkout), "--apply", "--prune", "--first-merge", "keep-local"],
        )
        self.assertEqual(install.make_copy_arguments(dry_run, checkout), ["--checkout", str(checkout)])

    def _install_from_upstream(self, checkout: Path) -> int:
        with redirect_stdout(self._output):
            return install.run_from_upstream(
                checkout,
                self._platform,
                self._options,
                install.run_command,
                self._execute,
            )

    def _execute(self, arguments: Sequence[str], lock_descriptor: int | None) -> int:
        copy = Path(arguments[2]).parent.parent

        self._executed.append(list(arguments))
        self._descriptors.append(lock_descriptor)
        self._copies.append(copy)
        self._copy_files.append(sorted(path.name for path in copy.iterdir() if path.name != ".git"))
        self._copy_contents.append((copy / "pushed.txt").read_text(encoding="utf-8"))
        return 7

    def _make_checkout_behind_its_upstream(self) -> Path:
        """A checkout one commit behind its upstream, with an unpushed commit and an uncommitted file of its own."""
        remote = self._root / "remote.git"
        other = self._root / "other"
        checkout = self._root / "checkout"

        self._git(self._root, "init", "-q", "--bare", "-b", "main", str(remote))
        self._git(self._root, "clone", "-q", str(remote), str(other))
        make_checkout(self._root, other.name)
        self._commit(other, "first")
        self._git(other, "push", "-q", "origin", "main")
        self._git(self._root, "clone", "-q", str(remote), str(checkout))
        self._commit(other, "second")
        self._git(other, "push", "-q", "origin", "main")
        self._commit(checkout, "unpushed")
        self._git(checkout, "fetch", "-q")
        (checkout / "uncommitted.txt").write_text("not committed\n", encoding="utf-8")
        return checkout

    def _commit(self, repository: Path, text: str) -> None:
        (repository / "pushed.txt").write_text(f"{text}\n", encoding="utf-8")
        self._git(repository, "add", ".")
        self._git(repository, "commit", "-q", "-m", text)

    def _git(self, directory: Path, *arguments: str) -> None:
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]

        subprocess.run(["git", *identity, "-C", str(directory), *arguments], check=True, capture_output=True)


class MakeExecutableTest(unittest.TestCase):
    def test_execute_bits_follow_the_read_bits(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hook"

            path.write_text(PLAIN_HOOK_TEXT, encoding="utf-8")
            for mode, expected in ((0o644, 0o755), (0o600, 0o700), (0o640, 0o750)):
                with self.subTest(oct(mode)):
                    path.chmod(mode)
                    install.make_executable(path)
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), expected)


class WorktreeListTest(unittest.TestCase):
    def test_lists_worktrees_whose_folders_are_there(self):
        listing = (
            "worktree /repo\nHEAD abc\nbranch refs/heads/main\n\n"
            "worktree /repo/gone\nHEAD abc\nprunable gitdir file points to non-existent location\n\n"
            "worktree /repo/locked gone\nHEAD abc\nlocked\nprunable gitdir file points to non-existent location\n\n"
            "worktree /repo/task\nHEAD abc\ndetached\n"
        )

        self.assertEqual(install.list_worktree_paths(listing), [Path("/repo"), Path("/repo/task")])
        self.assertEqual(install.list_worktree_paths(""), [])


class CommitHookLinkGitTest(unittest.TestCase):
    """Runs real git: after the install's commit-check step, a worktree's commit runs that worktree's own check, even
    where Claude Code had left the original checkout's absolute core.hooksPath in the shared settings."""

    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        root = Path(self._directory.name)
        self._environment = mock.patch.dict(
            os.environ, {"GIT_CONFIG_GLOBAL": str(root / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1"}
        )
        self._checkout = make_checkout(root, "checkout")
        self._worktree = root / "worktree"
        hooks = self._checkout / install.COMMIT_HOOKS_DIRECTORY

        self._environment.start()
        install.clear_local_git_environment(install.run_command, shutil.which)
        hooks.mkdir()
        write_hook(hooks / install.COMMIT_HOOK_NAME, REFUSING_HOOK)
        self._git(self._checkout, "init", "-q", "-b", "main")
        self._git(self._checkout, "add", ".")
        self._git(self._checkout, "commit", "-q", "--no-verify", "-m", "Chore: seed")
        self._git(self._checkout, "worktree", "add", "-q", "-b", "task", str(self._worktree))
        self._git(self._checkout, "config", install.HOOKS_PATH_KEY, str(hooks))
        write_hook(self._worktree / install.COMMIT_HOOKS_DIRECTORY / install.COMMIT_HOOK_NAME, MARKING_HOOK)
        self._install_commit_check()

    def tearDown(self):
        self._environment.stop()
        self._directory.cleanup()

    @unittest.skipIf(sys.platform == "win32", "Git for Windows runs the link through its own sh, not tested here")
    def test_a_worktree_commit_runs_its_own_check(self):
        (self._worktree / "value.txt").write_text("changed\n", encoding="utf-8")
        self._git(self._worktree, "add", "value.txt")
        result = self._commit(self._worktree)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self._worktree / CHECK_RAN_MARK).exists())
        self.assertFalse((self._checkout / CHECK_RAN_MARK).exists())
        self.assertEqual(self._read_hooks_path(), "")

    @unittest.skipIf(sys.platform == "win32", "Git for Windows runs the link through its own sh, not tested here")
    def test_a_commit_from_a_subfolder_runs_the_check_at_the_top(self):
        """Git runs a hook from the top of the working tree, whatever folder the commit starts in (githooks)."""
        folder = self._worktree / "sub"

        folder.mkdir()
        (folder / "value.txt").write_text("changed\n", encoding="utf-8")
        self._git(folder, "add", "value.txt")
        result = self._commit(folder)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self._worktree / CHECK_RAN_MARK).exists())

    @unittest.skipIf(sys.platform == "win32", "Git for Windows runs the link through its own sh, not tested here")
    def test_a_branch_without_the_check_cannot_commit(self):
        self._git(self._worktree, "rm", "-q", "-f", f"{install.COMMIT_HOOKS_DIRECTORY}/{install.COMMIT_HOOK_NAME}")
        result = self._commit(self._worktree)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refused", result.stderr)

    def test_a_second_run_changes_nothing(self):
        installer = self._install_commit_check()

        self.assertEqual(installer._changes, [])
        self.assertEqual(installer._conflicts, [])
        self.assertEqual(installer._commit_check_problems, [])

    def test_a_checkout_whose_path_git_would_quote_is_cleared(self):
        """Git quotes a file name that is not plain ASCII unless asked for -z (review of the commit, 2026-12-27)."""
        root = Path(self._directory.name) / "저장소"
        checkout = make_checkout(root, "checkout")
        hooks = checkout / install.COMMIT_HOOKS_DIRECTORY

        hooks.mkdir()
        write_hook(hooks / install.COMMIT_HOOK_NAME, REFUSING_HOOK)
        self._git(checkout, "init", "-q", "-b", "main")
        self._git(checkout, "config", install.HOOKS_PATH_KEY, install.COMMIT_HOOKS_DIRECTORY)
        installer = self._install_commit_check(checkout)

        self.assertEqual(installer._conflicts, [])
        self.assertEqual(self._read_hooks_path(checkout), "")

    def test_a_hooks_path_in_an_included_file_stops_the_install(self):
        """`config --local` cannot remove it, so the link would stay hidden behind it (review, 2026-12-27)."""
        included = Path(self._directory.name) / "included"

        included.write_text(f"[core]\n\thooksPath = {install.COMMIT_HOOKS_DIRECTORY}\n", encoding="utf-8")
        self._git(self._checkout, "config", "include.path", str(included))
        installer = self._install_commit_check()

        self.assertEqual(len(installer._conflicts), 1)
        self.assertIn(str(included), installer._conflicts[0])

    def test_worktree_settings_stop_the_install_or_are_named(self):
        self._git(self._checkout, "config", "extensions.worktreeConfig", "true")
        self._git(self._worktree, "config", "--worktree", install.HOOKS_PATH_KEY, "/elsewhere/hooks")
        named = self._install_commit_check()
        self._git(self._checkout, "config", "--worktree", install.HOOKS_PATH_KEY, install.COMMIT_HOOKS_DIRECTORY)
        stopped = self._install_commit_check()

        self.assertEqual(named._conflicts, [])
        self.assertEqual(len(named._commit_check_problems), 1)
        self.assertIn(str(self._worktree), named._commit_check_problems[0])
        self.assertEqual(len(stopped._conflicts), 1)
        self.assertIn("(worktree,", stopped._conflicts[0])

    def _install_commit_check(self, checkout: Path | None = None) -> install.Installer:
        platform = make_test_platform(Path(self._directory.name) / "home")
        options = install.Options(
            apply=True, prune=False, allow_dirty=True, first_merge="", checkout=checkout or self._checkout
        )
        installer = install.Installer(platform, options, install.run_command, find_any_command)

        installer._install_commit_check()
        return installer

    def _read_hooks_path(self, checkout: Path | None = None) -> str:
        result = subprocess.run(
            ["git", "-C", str(checkout or self._checkout), "config", "--get", install.HOOKS_PATH_KEY],
            capture_output=True,
            text=True,
            check=False,
        )

        return result.stdout.strip()

    def _commit(self, directory: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *GIT_IDENTITY, "-C", str(directory), "commit", "-q", "-m", "Chore: change"],
            capture_output=True,
            text=True,
            check=False,
        )

    def _git(self, directory: Path, *arguments: str) -> None:
        subprocess.run(["git", *GIT_IDENTITY, "-C", str(directory), *arguments], check=True, capture_output=True)


class CheckoutRepositoriesTestCase(unittest.TestCase):
    """Runs real git: a remote, the recorded checkout, a computer that merges and pushes, and the temporary copy an
    install from upstream reads, with this computer's git settings and any repository a caller named left out."""

    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self._root = Path(self._directory.name)
        self._remote = self._root / "remote.git"
        self._merger = self._root / "merger"
        self._checkout = self._root / "checkout"
        git_settings = {"GIT_CONFIG_GLOBAL": str(self._root / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1"}
        environment = mock.patch.dict(os.environ, git_settings)

        environment.start()
        self.addCleanup(environment.stop)
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
            os.environ.pop(name, None)
        self._git(self._root, "init", "-q", "--bare", "-b", "main", str(self._remote))
        self._git(self._root, "clone", "-q", str(self._remote), str(self._merger))
        self._commit(self._merger, "first")
        self._git(self._merger, "push", "-q", "origin", "main")
        self._git(self._root, "clone", "-q", str(self._remote), str(self._checkout))

    def tearDown(self):
        self._directory.cleanup()

    def _merge(self, text: str, name: str = "pushed.txt", fetch: bool = True) -> str:
        """A merge another computer pushed, which the checkout has fetched, unless told not to, but not pulled."""
        self._commit(self._merger, text, name)
        self._git(self._merger, "push", "-q", "origin", "main")
        if fetch:
            self._git(self._checkout, "fetch", "-q")
        return self._read_head(self._merger)

    def _read_head(self, repository: Path, revision: str = "HEAD") -> str:
        result = subprocess.run(
            ["git", "-C", str(repository), "rev-parse", revision],
            check=True,
            capture_output=True,
            text=True,
        )

        return result.stdout.strip()

    def _commit(self, repository: Path, text: str, name: str = "pushed.txt") -> None:
        (repository / name).write_text(f"{text}\n", encoding="utf-8")
        self._git(repository, "add", ".")
        self._git(repository, "commit", "-q", "-m", text)

    def _git(self, directory: Path, *arguments: str) -> None:
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]

        subprocess.run(["git", *identity, "-C", str(directory), *arguments], check=True, capture_output=True)


class CheckoutFastForwardTest(CheckoutRepositoriesTestCase):
    """The fast-forward an --apply install ends with, through the same move the session-start catch-up uses."""

    def test_moves_a_clean_checkout_up_to_the_installed_commit(self):
        installed = self._merge("second")
        installer = self._fast_forward(installed)

        self.assertEqual(self._read_head(self._checkout), installed)
        self.assertEqual(len(installer._changes), 1)
        self.assertIn("fast-forward", installer._changes[0])
        self.assertEqual(installer._notes, [])

    def test_a_dry_run_lists_the_move_and_leaves_the_checkout(self):
        before = self._read_head(self._checkout)
        installer = self._fast_forward(self._merge("second"), apply=False)

        self.assertEqual(self._read_head(self._checkout), before)
        self.assertIn("fast-forward", installer._changes[0])

    def test_never_moves_past_the_installed_commit(self):
        installed = self._merge("second")

        self._merge("third")
        self._fast_forward(installed)
        self.assertEqual(self._read_head(self._checkout), installed)

    def test_fetches_a_commit_another_clone_installed(self):
        installed = self._merge("second", fetch=False)

        self._fast_forward(installed)
        self.assertEqual(self._read_head(self._checkout), installed)

    def test_untracked_files_out_of_the_way_do_not_stop_it(self):
        installed = self._merge("second")

        (self._checkout / "untracked.txt").write_text("left here\n", encoding="utf-8")
        self._fast_forward(installed)
        self.assertEqual(self._read_head(self._checkout), installed)

    def test_never_overwrites_an_untracked_file_in_the_way(self):
        self._assert_kept_in_the_way(ignored=False)

    def test_never_overwrites_an_ignored_file_in_the_way(self):
        self._assert_kept_in_the_way(ignored=True)

    def test_leaves_a_checkout_with_tracked_changes(self):
        before = self._read_head(self._checkout)
        installed = self._merge("second")

        (self._checkout / "pushed.txt").write_text("edited here\n", encoding="utf-8")
        installer = self._fast_forward(installed)

        self.assertEqual(self._read_head(self._checkout), before)
        self.assertIn("uncommitted changes", installer._notes[0])
        self.assertEqual(installer._changes, [])

    def test_leaves_a_linked_worktree(self):
        linked = self._root / "linked"
        installed = self._merge("second")

        self._git(self._checkout, "worktree", "add", "-q", "-b", "task", str(linked), "origin/main~1")
        self._git(linked, "branch", "-q", "--set-upstream-to=origin/main")
        installer = self._fast_forward(installed, checkout=linked)

        self.assertNotEqual(self._read_head(linked), installed)
        self.assertIn("not its repository's original checkout", installer._notes[0])

    def test_leaves_a_checkout_on_another_branch(self):
        before = self._read_head(self._checkout)
        installed = self._merge("second")

        self._git(self._checkout, "checkout", "-q", "-b", "other")
        installer = self._fast_forward(installed)

        self.assertEqual(self._read_head(self._checkout), before)
        self.assertIn("other checked out, not main", installer._notes[0])

    def test_leaves_a_detached_checkout(self):
        before = self._read_head(self._checkout)
        installed = self._merge("second")

        self._git(self._checkout, "checkout", "-q", "--detach")
        installer = self._fast_forward(installed)

        self.assertEqual(self._read_head(self._checkout), before)
        self.assertIn("a detached HEAD checked out", installer._notes[0])

    def test_leaves_it_when_the_default_branch_does_not_hold_the_installed_commit(self):
        before = self._read_head(self._checkout)

        self._git(self._checkout, "checkout", "-q", "-b", "side")
        self._commit(self._checkout, "not merged")
        self._git(self._checkout, "checkout", "-q", "main")
        installer = self._fast_forward(self._read_head(self._checkout, "side"), source=self._checkout)

        self.assertEqual(self._read_head(self._checkout), before)
        self.assertIn("origin/main there does not hold", installer._notes[0])

    def test_leaves_a_checkout_ahead_of_an_older_installed_commit(self):
        older = self._read_head(self._checkout)
        newer = self._merge("second")

        self._git(self._checkout, "merge", "--ff-only", "-q", newer)
        installer = self._fast_forward(older)

        self.assertEqual(self._read_head(self._checkout), newer)
        self.assertIn("ahead of", installer._notes[0])

    def test_leaves_it_when_some_files_were_not_written(self):
        before = self._read_head(self._checkout)
        installer = self._fast_forward(self._merge("second"), conflicts=["CLAUDE.md: a conflict"])

        self.assertEqual(self._read_head(self._checkout), before)
        self.assertIn("merge conflicts", installer._notes[0])

    def test_leaves_it_after_an_install_that_allowed_changes(self):
        before = self._read_head(self._checkout)
        installer = self._fast_forward(self._merge("second"), allow_dirty=True)

        self.assertEqual(self._read_head(self._checkout), before)
        self.assertIn("--allow-dirty", installer._notes[0])

    def test_a_checkout_at_the_installed_commit_is_left_quietly(self):
        installer = self._fast_forward(self._read_head(self._checkout))

        self.assertEqual(installer._changes, [])
        self.assertEqual(installer._notes, [])

    def test_a_failed_fast_forward_is_a_note_not_an_error(self):
        before = self._read_head(self._checkout)
        installed = self._merge("second")

        (self._checkout / ".git" / "index.lock").write_text("", encoding="utf-8")
        installer = self._fast_forward(installed)

        self.assertEqual(self._read_head(self._checkout), before)
        self.assertIn("Could not fast-forward", installer._notes[0])
        self.assertEqual(installer._changes, [])

    def test_a_git_that_cannot_start_is_a_note_not_an_error(self):
        def run(arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
            if "merge" in arguments:
                raise FileNotFoundError(2, "No such file or directory", "git")
            else:
                return install.run_command(arguments, timeout)

        installer = self._fast_forward(self._merge("second"), run=run)

        self.assertIn("Could not finish checking", installer._notes[0])
        self.assertEqual(installer._changes, [])

    def test_a_checkout_another_run_moved_meanwhile_is_a_note(self):
        installed = self._merge("second")
        newer = self._merge("third")

        def run(arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
            if "--ff-only" in arguments:
                self._git(self._checkout, "merge", "--ff-only", "-q", newer)
            return install.run_command(arguments, timeout)

        installer = self._fast_forward(installed, run=run)

        self.assertEqual(self._read_head(self._checkout), newer)
        self.assertIn("another run may have moved it", installer._notes[0])
        self.assertEqual(installer._changes, [])

    def test_a_git_directory_that_cannot_be_read_gets_a_note(self):
        unreadable = self._root / "not-a-repository"

        unreadable.mkdir()
        installer = self._fast_forward(self._merge("second"), checkout=unreadable)

        self.assertIn("Git could not read", installer._notes[0])

    def test_a_behind_checkout_points_to_the_install_from_upstream(self):
        self._merge("second")

        with self.assertRaises(install.InstallError) as raised:
            install.check_repository_up_to_date(install.run_command, self._checkout)
        self.assertIn("--from-upstream", str(raised.exception))

    def _assert_kept_in_the_way(self, ignored: bool) -> None:
        """A file the new commit adds is in the way here, which Git refuses for an untracked file and, with
        --no-overwrite-ignore only, for an ignored one too."""
        before = self._read_head(self._checkout)
        in_the_way = self._checkout / "notes.txt"

        if ignored:
            (self._checkout / ".git" / "info" / "exclude").write_text("notes.txt\n", encoding="utf-8")
        in_the_way.write_text("only here\n", encoding="utf-8")
        installer = self._fast_forward(self._merge("second", name="notes.txt"))

        self.assertEqual(self._read_head(self._checkout), before)
        self.assertEqual(in_the_way.read_text(encoding="utf-8"), "only here\n")
        self.assertIn("Could not fast-forward", installer._notes[0])

    def _fast_forward(
        self,
        installed: str,
        apply: bool = True,
        checkout: Path | None = None,
        source: Path | None = None,
        allow_dirty: bool = False,
        conflicts: Sequence[str] = (),
        run: Callable[..., subprocess.CompletedProcess[str]] = install.run_command,
    ) -> install.Installer:
        """What the copy's own install.py does last: the copy is the repository root and --checkout names the record."""
        copy = self._root / f"copy-{installed[:12]}-{apply}-{len(list(self._root.iterdir()))}"
        options = install.Options(
            apply=apply,
            prune=False,
            allow_dirty=allow_dirty,
            first_merge="",
            checkout=checkout or self._checkout,
        )
        platform = make_test_platform(self._root / "home")
        installer = install.Installer(platform, options, run, shutil.which)

        installer._conflicts.extend(conflicts)
        install.clone_commit(install.run_command, str(source or self._remote), installed, copy)
        with mock.patch.object(install, "REPOSITORY_ROOT", copy):
            installer._fast_forward_checkout()
        return installer


class ReviewedSourceTest(CheckoutRepositoriesTestCase):
    """--apply installs only reviewed work (decision 2026-12-17): each stop below passed the earlier clean and
    behind checks, so a task branch, a worktree, or a clone of one installed its own files."""

    def test_the_original_checkout_at_the_tip_passes(self):
        self._check(self._checkout)

    def test_a_pushed_task_branch_stops(self):
        self._git(self._checkout, "checkout", "-q", "-b", "task")
        self._commit(self._checkout, "task work")
        self._git(self._checkout, "push", "-q", "-u", "origin", "task")
        self._assert_stops(self._checkout, install.EXIT_DIRTY_REPOSITORY, "--from-upstream --apply")

    def test_a_branch_without_upstream_stops(self):
        self._git(self._checkout, "checkout", "-q", "-b", "local")
        self._commit(self._checkout, "local work")
        self._assert_stops(self._checkout, install.EXIT_DIRTY_REPOSITORY, NOT_AT_TIP)

    def test_a_local_main_ahead_of_origin_stops(self):
        self._commit(self._checkout, "unpushed")
        self._assert_stops(self._checkout, install.EXIT_DIRTY_REPOSITORY, NOT_AT_TIP)

    def test_a_checkout_behind_origin_stops(self):
        self._merge("second")
        self._assert_stops(self._checkout, install.EXIT_DIRTY_REPOSITORY, NOT_AT_TIP)

    def test_a_worktree_at_the_tip_stops(self):
        worktree = self._root / "worktree"

        self._git(self._checkout, "worktree", "add", "-q", "-b", "task", str(worktree), "origin/main")
        self._assert_stops(worktree, install.EXIT_DIRTY_REPOSITORY, "original checkout")

    def test_clones_of_a_task_branch_stop_however_they_name_it(self):
        self._make_task_branch()
        clone = self._clone(str(self._checkout), "clone")
        file_clone = self._clone(f"file://{self._checkout}", "file-clone")
        second_clone = self._clone(str(clone), "second-clone")

        for repository in (clone, file_clone, second_clone):
            with self.subTest(repository=repository.name):
                self._assert_stops(repository, install.EXIT_DIRTY_REPOSITORY, NOT_AT_TIP)

    def test_an_install_from_upstream_in_a_clone_of_a_task_branch_installs_main(self):
        self._make_task_branch()
        clone = self._clone(str(self._checkout), "clone")
        options = install.Options(
            apply=False,
            prune=False,
            allow_dirty=False,
            first_merge="",
            from_upstream=True,
            leave_checkout=True,
        )
        contents: list[str] = []

        def execute(arguments: Sequence[str], lock_descriptor: int | None) -> int:
            contents.append((Path(arguments[2]).parent.parent / "pushed.txt").read_text(encoding="utf-8"))
            return 0

        with redirect_stdout(io.StringIO()):
            install.run_from_upstream(clone, make_test_platform(self._root), options, install.run_command, execute)
        self.assertEqual(contents, ["first\n"])

    def test_copies_of_merged_commits_pass(self):
        first = self._read_head(self._checkout)
        second = self._merge("second")

        for commit in (second, first):
            with self.subTest(commit=commit):
                self._check(self._copy(commit))

    def test_a_copy_of_a_task_commit_stops(self):
        task = self._make_task_branch()

        self._assert_stops(self._copy(task), install.EXIT_DIRTY_REPOSITORY, "is not one origin/main")

    def test_a_copy_whose_repository_is_gone_stops(self):
        copy = self._copy(self._read_head(self._checkout))

        self._checkout.rename(self._root / "moved")
        self._assert_stops(copy, install.EXIT_COMMAND_FAILED, NOT_A_REPOSITORY)

    def test_a_copy_without_a_recorded_default_branch_names_the_repair(self):
        copy = self._copy(self._read_head(self._checkout))

        self._git(self._checkout, "remote", "set-head", "origin", "--delete")
        self._assert_stops(copy, install.EXIT_COMMAND_FAILED, HEAD_REPAIR)

    def test_an_unreachable_network_origin_compares_with_the_last_fetch(self):
        self._git(self._checkout, "remote", "set-url", "origin", UNREACHABLE_REMOTE)

        with redirect_stdout(io.StringIO()) as output:
            self._check(self._checkout)
        self.assertIn("Could not fetch", output.getvalue())

    def test_a_local_origin_that_is_gone_stops(self):
        """A folder that is gone cannot show whether it was a bare remote or a task worktree (review, 2026-12-17)."""
        self._git(self._checkout, "remote", "set-url", "origin", str(self._root / "unplugged.git"))

        self._assert_stops(self._checkout, install.EXIT_COMMAND_FAILED, NOT_A_REPOSITORY)

    def test_more_local_clones_than_the_limit_stop(self):
        repository = self._checkout

        for number in range(install.SOURCE_HOP_LIMIT):
            repository = self._clone(str(repository), f"clone-{number}")
        self._assert_stops(repository, install.EXIT_COMMAND_FAILED, "more than")

    def test_a_default_branch_the_record_does_not_name_stops_before_cloning(self):
        self._git(self._merger, "branch", "-m", "main", "trunk")
        self._git(self._merger, "push", "-q", "origin", "trunk")
        self._git(self._remote, "symbolic-ref", "HEAD", "refs/heads/trunk")
        self._git(self._checkout, "fetch", "-q")
        options = install.Options(apply=True, prune=False, allow_dirty=False, first_merge="", from_upstream=True)
        executed: list[Sequence[str]] = []

        with redirect_stdout(io.StringIO()), self.assertRaises(install.InstallError) as raised:
            install.run_from_upstream(
                self._checkout,
                make_test_platform(self._root),
                options,
                install.run_command,
                lambda arguments, descriptor: executed.append(arguments) or 0,
            )
        self.assertIn(HEAD_REPAIR, str(raised.exception))
        self.assertEqual(executed, [])

    def test_a_stop_keeps_the_installed_record(self):
        self._make_task_branch()
        platform = make_test_platform(self._root)
        record = install.find_installed_record(platform.home)
        options = install.Options(apply=True, prune=False, allow_dirty=False, first_merge="")

        record.parent.mkdir(parents=True)
        install.write_installed_record(record, PREVIOUS_COMMIT, platform)
        with (
            mock.patch.object(install, "REPOSITORY_ROOT", self._checkout),
            mock.patch.object(install, "check_registered_entries"),
            redirect_stdout(io.StringIO()),
            self.assertRaises(install.InstallError),
        ):
            install.run_install(platform, options)
        self.assertTrue(record.exists())

    def test_the_scheduled_install_reads_the_source_repository(self):
        self._make_task_branch()
        clone = self._clone(str(self._checkout), "clone")
        seen: list[Path] = []

        def run(installer: Any) -> install.RunResult:
            seen.append(installer._repository)
            return install.RunResult(install.Outcome.NEEDS_PERSON, "stand-in")

        with mock.patch.object(install.UnattendedInstall, "run", run):
            install.install_unattended(clone, make_test_platform(self._root), install.run_command)
        self.assertEqual(seen, [self._checkout.resolve()])

    def test_an_origin_loop_stops(self):
        clone = self._clone(str(self._checkout), "clone")

        self._git(self._checkout, "remote", "set-url", "origin", str(clone))
        self._assert_stops(clone, install.EXIT_COMMAND_FAILED, "leads back")

    def test_a_status_git_cannot_read_stops(self):
        def run(arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(arguments, 128, stdout="", stderr="not a repository")

        with self.assertRaises(install.InstallError) as raised:
            install.check_repository_clean(run, self._checkout)
        self.assertEqual(raised.exception.exit_code, install.EXIT_DIRTY_REPOSITORY)

    def test_a_checkout_installs_its_commit_from_a_clone_unless_told_otherwise(self) -> None:
        """Files only on disk, ignored by Git or hidden from it, passed the clean check and were installed (review,
        2026-12-17), so a checkout installs its commit from a clone; a copy, or --allow-dirty on purpose, installs
        where it runs."""
        platform = make_test_platform(self._root)
        copy = self._copy(self._read_head(self._checkout))
        cases = (
            (self._checkout, install.Options(apply=True, prune=False, allow_dirty=False, first_merge=""), True),
            (self._checkout, install.Options(apply=False, prune=False, allow_dirty=False, first_merge=""), True),
            (self._checkout, install.Options(apply=True, prune=False, allow_dirty=True, first_merge=""), False),
            (copy, install.Options(apply=True, prune=False, allow_dirty=False, first_merge=""), False),
        )

        for repository, options, clones in cases:
            with (
                self.subTest(repository=repository.name, apply=options.apply, allow_dirty=options.allow_dirty),
                self._patch_install_run(repository) as (installer, commit_copy),
            ):
                self.assertEqual(install.run_install(platform, options), 0)
                self.assertEqual(commit_copy.called, clones)
                self.assertEqual(installer.called, not clones)

    def test_a_task_branch_installs_nothing(self) -> None:
        platform = make_test_platform(self._root)
        options = install.Options(apply=True, prune=False, allow_dirty=False, first_merge="")

        self._make_task_branch()
        with self._patch_install_run(self._checkout) as (installer, commit_copy):
            self.assertRaises(install.InstallError, install.run_install, platform, options)
        installer.assert_not_called()
        commit_copy.assert_not_called()

    def test_a_hand_apply_stops_before_cloning_without_the_recorded_default_branch(self) -> None:
        """The copy reads the recorded default branch, so a checkout that passed by asking origin had its installed
        record forgotten before the copy stopped (review of the plan, 2026-12-17)."""
        self._git(self._checkout, "config", "remote.origin.followRemoteHEAD", "never")
        self._git(self._checkout, "remote", "set-head", "origin", "--delete")
        self._assert_hand_apply_stops_before_cloning(HEAD_REPAIR)

    def test_a_hand_apply_stops_before_cloning_when_the_default_branch_was_renamed(self) -> None:
        self._git(self._merger, "branch", "-m", "main", "trunk")
        self._git(self._merger, "push", "-q", "origin", "trunk")
        self._git(self._remote, "symbolic-ref", "HEAD", "refs/heads/trunk")
        self._assert_hand_apply_stops_before_cloning(HEAD_REPAIR)

    def test_a_hand_apply_stops_before_cloning_without_the_hook_commands(self) -> None:
        missing = install.InstallError(install.EXIT_COMMAND_FAILED, "python3 is missing")

        with mock.patch.object(install, "check_hook_commands", side_effect=missing):
            self._assert_hand_apply_stops_before_cloning("python3 is missing")

    def test_a_commit_copy_forgets_the_installed_commit_only_when_it_applies(self) -> None:
        platform = make_test_platform(self._root)
        record = install.find_installed_record(platform.home)
        cases = (
            (install.Options(apply=True, prune=False, allow_dirty=False, first_merge=""), record),
            (install.Options(apply=False, prune=False, allow_dirty=False, first_merge=""), None),
        )

        for options, forgotten in cases:
            with self.subTest(apply=options.apply), mock.patch.object(install, "run_copy", return_value=0) as copy:
                install.run_commit_copy(
                    self._checkout, self._checkout, platform, options, install.run_command, mock.Mock(), "c", None
                )
            self.assertEqual(copy.call_args.args[-1], forgotten)

    def test_a_copy_git_cannot_read_stops_rather_than_cloning_again(self) -> None:
        copy = self._copy(self._read_head(self._checkout))
        answer = subprocess.CompletedProcess([], 128, "", "fatal: broken")

        with self.assertRaises(install.InstallError) as raised:
            install.is_upstream_copy(lambda arguments, timeout=None: answer, copy)
        self.assertEqual(raised.exception.exit_code, install.EXIT_COMMAND_FAILED)

    def test_a_folder_that_is_no_copy_asks_git_nothing(self) -> None:
        asked: list[Sequence[str]] = []

        self.assertFalse(install.is_upstream_copy(asked.append, self._checkout))
        self.assertEqual(asked, [])

    def test_local_and_network_addresses_are_told_apart(self):
        cases = {
            "/abs/repository": True,
            "../relative": True,
            "./a:b": True,
            "file:///abs/repository": True,
            "C:\\repository": sys.platform == "win32",
            "C:/repository": sys.platform == "win32",
            "https://github.com/owner/name.git": False,
            "ssh://host/name": False,
            "git@github.com:owner/name.git": False,
            "host:path": False,
        }

        for url, is_local in cases.items():
            with self.subTest(url=url):
                self.assertEqual(install.is_local_url(url), is_local)

    def test_a_clone_of_a_deleted_task_worktree_stops(self):
        worktree = self._root / "worktree"

        clone = self._root / "clone"

        self._git(self._checkout, "worktree", "add", "-q", "-b", "task", str(worktree), "origin/main")
        self._commit(worktree, "task work")
        self._git(self._root, "clone", "-q", str(worktree), str(clone))
        worktree.rename(self._root / "deleted")
        self._assert_stops(clone, install.EXIT_COMMAND_FAILED, NOT_A_REPOSITORY)

    def test_a_bare_clone_in_the_chain_does_not_end_it(self):
        self._make_task_branch()
        bare = self._root / "task.git"
        clone = self._root / "clone"

        self._git(self._root, "clone", "-q", "--bare", str(self._checkout), str(bare))
        self._git(self._root, "clone", "-q", str(bare), str(clone))
        self._assert_stops(clone, install.EXIT_DIRTY_REPOSITORY, NOT_AT_TIP)

    def test_a_clone_whose_origin_is_a_git_folder_passes(self):
        clone = self._clone(str(self._checkout / ".git"), "clone")

        self._check(clone)

    def test_paths_with_spaces_pass(self):
        spaced = self._root / "with space"
        remote = spaced / "remote.git"

        self._git(self._root, "clone", "-q", "--bare", str(self._remote), str(remote))
        self._git(remote, "remote", "remove", "origin")
        self._git(self._root, "clone", "-q", str(remote), str(spaced / "checkout"))
        self._check(spaced / "checkout")
        self._check(self._copy_of(spaced / "checkout", self._read_head(spaced / "checkout")))

    def _make_task_branch(self) -> str:
        self._git(self._checkout, "checkout", "-q", "-b", "task")
        self._commit(self._checkout, "task work")
        return self._read_head(self._checkout)

    def _clone(self, source: str, name: str) -> Path:
        clone = self._root / name

        self._git(self._root, "clone", "-q", source, str(clone))
        return clone

    def _copy(self, commit: str) -> Path:
        return self._copy_of(self._checkout, commit)

    def _copy_of(self, repository: Path, commit: str) -> Path:
        folder = Path(tempfile.mkdtemp(prefix=install.UPSTREAM_COPY_PREFIX, dir=repository.parent))
        copy = folder / repository.name

        install.clone_commit(install.run_command, str(repository), commit, copy)
        return copy

    def _check(self, repository: Path) -> None:
        source = install.find_source_repository(install.run_command, repository)
        is_copy = install.is_upstream_copy(install.run_command, repository)

        if not is_copy:
            install.fetch_reviewed_branch(install.run_command, source)
        install.check_reviewed_source(install.run_command, repository, source, is_copy)

    def _assert_stops(self, repository: Path, exit_code: int, text: str) -> None:
        with redirect_stdout(io.StringIO()), self.assertRaises(install.InstallError) as raised:
            self._check(repository)
        self.assertEqual(raised.exception.exit_code, exit_code)
        self.assertIn(text, str(raised.exception))

    def _assert_hand_apply_stops_before_cloning(self, text: str) -> None:
        platform = make_test_platform(self._root)
        record = install.find_installed_record(platform.home)
        options = install.Options(apply=True, prune=False, allow_dirty=False, first_merge="")

        record.parent.mkdir(parents=True)
        install.write_installed_record(record, PREVIOUS_COMMIT, platform)
        with (
            mock.patch.object(install, "REPOSITORY_ROOT", self._checkout),
            mock.patch.object(install, "check_registered_entries"),
            mock.patch.object(install, "run_copy") as copy,
            mock.patch.object(install, "Installer") as installer,
            redirect_stdout(io.StringIO()),
            self.assertRaises(install.InstallError) as raised,
        ):
            install.run_install(platform, options)
        self.assertIn(text, str(raised.exception))
        copy.assert_not_called()
        installer.assert_not_called()
        self.assertTrue(record.exists())

    @contextmanager
    def _patch_install_run(self, repository: Path) -> Iterator[tuple[mock.MagicMock, mock.MagicMock]]:
        with (
            mock.patch.object(install, "REPOSITORY_ROOT", repository),
            mock.patch.object(install, "check_registered_entries"),
            mock.patch.object(install, "check_hook_commands"),
            mock.patch.object(install, "Installer") as installer,
            mock.patch.object(install, "run_commit_copy", return_value=0) as commit_copy,
            redirect_stdout(io.StringIO()),
        ):
            yield installer, commit_copy


@unittest.skipIf(sys.platform == "win32", "the install lock uses fcntl, which Windows lacks")
class InstallLockTest(unittest.TestCase):
    """Two runs that write must not interleave, so the second waits; runs that write nothing never wait, and a run that
    a lock holder starts runs inside the holder's lock."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()

        self.addCleanup(directory.cleanup)
        self._home = Path(directory.name)
        self._lock_path = self._home / install.STATE_DIRECTORY / install.INSTALL_LOCK_FILE
        self._lock_path.parent.mkdir(parents=True)
        self._lock_path.touch()
        for patcher in (
            mock.patch.object(install, "INSTALL_LOCK_POLL_SECONDS", 0.02),
            mock.patch.dict(os.environ, {install.INSTALL_LOCK_VARIABLE: ""}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_writing_run_waits_for_the_other_install_and_then_runs(self) -> None:
        waiting = install.INSTALL_LOCK_WAIT_MESSAGE.format(path=self._lock_path)
        output = ReleaseOnWait(self._hold_lock(), waiting)

        with redirect_stdout(output), install.hold_install_lock(self._home, True, wait_seconds=10):
            held_inside = not self._try_lock()
        self.assertTrue(output.released)
        self.assertTrue(held_inside)

    def test_a_writing_run_stops_with_its_own_exit_code_when_the_lock_stays_held(self) -> None:
        self._hold_lock()
        with (
            redirect_stdout(io.StringIO()),
            self.assertRaises(install.InstallError) as raised,
            install.hold_install_lock(self._home, True, wait_seconds=SHORT_WAIT_SECONDS),
        ):
            self.fail("the lock was taken while another install held it")
        self.assertEqual(raised.exception.exit_code, install.EXIT_INSTALL_LOCKED)
        self.assertIn(str(self._lock_path), str(raised.exception))

    def test_a_run_that_writes_nothing_does_not_wait(self) -> None:
        output = io.StringIO()

        self._hold_lock()
        with (
            redirect_stdout(output),
            install.hold_install_lock(self._home, False, wait_seconds=SHORT_WAIT_SECONDS) as descriptor,
        ):
            self.assertIsNone(descriptor)
        self.assertEqual(output.getvalue(), "")

    def test_the_lock_is_free_again_once_the_run_ends(self) -> None:
        with install.hold_install_lock(self._home, True, wait_seconds=SHORT_WAIT_SECONDS):
            pass
        self.assertTrue(self._try_lock())

    def test_the_lock_is_free_again_when_the_run_stops_with_an_error(self) -> None:
        with (
            self.assertRaises(RuntimeError),
            install.hold_install_lock(self._home, True, wait_seconds=SHORT_WAIT_SECONDS),
        ):
            raise RuntimeError("the install stopped half way")
        self.assertTrue(self._try_lock())

    def test_a_lock_held_by_another_process_makes_the_run_wait(self) -> None:
        command = [sys.executable, "-c", LOCK_HOLDER_SCRIPT, str(self._lock_path)]

        with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as holder:
            try:
                ready, _, _ = select.select([holder.stdout], [], [], PROCESS_READY_SECONDS)
                said = holder.stdout.readline().strip() if ready and holder.stdout else ""

                with (
                    redirect_stdout(io.StringIO()),
                    self.assertRaises(install.InstallError),
                    install.hold_install_lock(self._home, True, wait_seconds=SHORT_WAIT_SECONDS),
                ):
                    pass
            finally:
                holder.kill()
        self.assertEqual(said, "held")
        self.assertTrue(self._try_lock())

    def test_a_lock_file_that_cannot_be_opened_stops_the_run_with_a_plain_reason(self) -> None:
        self._lock_path.unlink()
        self._lock_path.mkdir()
        with (
            self.assertRaises(install.InstallError) as raised,
            install.hold_install_lock(self._home, True, wait_seconds=SHORT_WAIT_SECONDS),
        ):
            self.fail("the run went on without the lock")
        self.assertEqual(raised.exception.exit_code, install.EXIT_COMMAND_FAILED)
        self.assertIn(str(self._lock_path), str(raised.exception))

    def test_install_and_hook_removal_write_nothing_while_another_install_holds_the_lock(self) -> None:
        platform = make_test_platform(self._home)
        options = install.Options(apply=True, prune=False, allow_dirty=True, first_merge="")
        installer_class = self._stub_installer()

        self._hold_lock()
        for run in (install.run_install, install.run_codex_hook_removal):
            with (
                self.subTest(run=run.__name__),
                mock.patch.object(install, "INSTALL_LOCK_WAIT_SECONDS", SHORT_WAIT_SECONDS),
                redirect_stdout(io.StringIO()),
                self.assertRaises(install.InstallError) as raised,
            ):
                run(platform, options)
            self.assertEqual(raised.exception.exit_code, install.EXIT_INSTALL_LOCKED)
        installer_class.assert_not_called()

    def test_dry_runs_go_on_while_another_install_holds_the_lock(self) -> None:
        platform = make_test_platform(self._home)
        options = install.Options(apply=False, prune=False, allow_dirty=True, first_merge="")
        installer_class = self._stub_installer()

        self._hold_lock()
        with mock.patch.object(install, "INSTALL_LOCK_WAIT_SECONDS", SHORT_WAIT_SECONDS):
            self.assertEqual(install.run_install(platform, options), 0)
            self.assertEqual(install.run_codex_hook_removal(platform, options), 0)
        self.assertEqual(installer_class.call_count, 2)

    def test_an_install_from_upstream_runs_its_copy_inside_the_lock(self) -> None:
        """The run here holds the lock, so a copy of an older commit, whose installer has no lock, is kept apart too."""
        platform = make_test_platform(self._home)
        seen: list[tuple[bool, bool]] = []

        def run(arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(arguments, 0, stdout="origin/main\n", stderr="")

        def run_copy(*arguments: Any) -> int:
            seen.append((arguments[-1] is not None, self._try_lock()))
            return 0

        with (
            mock.patch.object(install, "run_copy", run_copy),
            mock.patch.object(install, "read_default_branch", return_value=("origin/main", STUB_COMMIT)),
            mock.patch.object(install, "find_source_repository", lambda run, repository: repository),
            mock.patch.object(install, "check_recorded_default_branch"),
            redirect_stdout(io.StringIO()),
        ):
            for apply in (True, False):
                options = install.Options(
                    apply=apply, prune=False, allow_dirty=False, first_merge="", from_upstream=True
                )

                install.run_from_upstream(self._home, platform, options, run, install.execute_command)
        self.assertEqual(seen, [(True, False), (False, True)])

    def test_the_copy_borrows_the_lock_through_the_descriptor_it_is_handed(self) -> None:
        command = [sys.executable, "-I", "-c", LOCK_BORROWER_SCRIPT, str(INSTALL_SCRIPT.parent), str(self._lock_path)]

        with install.hold_install_lock(self._home, True, wait_seconds=SHORT_WAIT_SECONDS) as descriptor:
            self.assertEqual(install.execute_command(command, descriptor), 0)
            self.assertFalse(self._try_lock())
        self.assertTrue(self._try_lock())

    def test_a_copy_that_does_not_borrow_runs_while_the_lock_stays_held(self) -> None:
        """A copy of an older commit, whose installer has no lock, still runs inside the lock the run here holds."""
        command = [sys.executable, "-I", "-c", OLDER_COPY_SCRIPT, str(self._lock_path)]

        with install.hold_install_lock(self._home, True, wait_seconds=SHORT_WAIT_SECONDS) as descriptor:
            self.assertEqual(install.execute_command(command, descriptor), OLDER_COPY_FOUND_LOCK_HELD)

    def test_a_named_descriptor_that_does_not_hold_the_lock_still_waits(self) -> None:
        descriptor = os.open(self._lock_path, LOCK_FILE_FLAGS)

        self.addCleanup(os.close, descriptor)
        self._hold_lock()
        with (
            mock.patch.dict(os.environ, {install.INSTALL_LOCK_VARIABLE: str(descriptor)}),
            redirect_stdout(io.StringIO()),
            self.assertRaises(install.InstallError),
            install.hold_install_lock(self._home, True, wait_seconds=SHORT_WAIT_SECONDS),
        ):
            self.fail("a descriptor that did not hold the lock let the run skip it")

    def test_a_named_descriptor_that_is_closed_is_ignored(self) -> None:
        """An installer from before the hand-off closes the descriptor before the copy starts, so the number names
        nothing; the run then takes the lock as any other run would."""
        closed = os.open(self._lock_path, os.O_RDONLY)

        os.close(closed)
        self._check_named_descriptor_ignored(str(closed))

    def test_a_named_descriptor_too_large_to_be_one_is_ignored(self) -> None:
        self._check_named_descriptor_ignored(TOO_LARGE_DESCRIPTOR)

    def test_a_named_descriptor_of_another_file_is_ignored(self) -> None:
        other = self._home / "other.txt"

        other.touch()
        descriptor = os.open(other, os.O_RDONLY)

        self.addCleanup(os.close, descriptor)
        self._check_named_descriptor_ignored(str(descriptor))

    def _check_named_descriptor_ignored(self, named: str) -> None:
        """The run takes the lock through a descriptor of its own, as any other run would."""
        with mock.patch.dict(os.environ, {install.INSTALL_LOCK_VARIABLE: named}):
            self.assertIsNone(install.read_inherited_lock(self._lock_path))
            with install.hold_install_lock(self._home, True, wait_seconds=SHORT_WAIT_SECONDS):
                self.assertFalse(self._try_lock())

    def _stub_installer(self) -> mock.MagicMock:
        installer = mock.patch.object(install, "Installer")

        for name in ("check_registered_entries", "check_hook_commands"):
            patcher = mock.patch.object(install, name)

            patcher.start()
            self.addCleanup(patcher.stop)
        installer_class = installer.start()

        self.addCleanup(installer.stop)
        return installer_class

    def _hold_lock(self) -> Callable[[], None]:
        """Hold the lock as another install would; the returned call lets it go, as that install's exit does."""
        descriptor = os.open(self._lock_path, LOCK_FILE_FLAGS)
        open_descriptor: int | None = descriptor

        def release() -> None:
            nonlocal open_descriptor

            if open_descriptor is not None:
                os.close(open_descriptor)
                open_descriptor = None

        self.addCleanup(release)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return release

    def _try_lock(self) -> bool:
        """Whether a new opening of the lock file could take the lock now, as another install would."""
        descriptor = os.open(self._lock_path, LOCK_FILE_FLAGS)

        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        else:
            return True
        finally:
            os.close(descriptor)


class UnlockedPlatformTest(unittest.TestCase):
    """Windows has no install lock, so an install there says so and runs without one."""

    def test_windows_notes_that_installs_are_not_kept_apart(self) -> None:
        output = io.StringIO()

        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.object(install.sys, "platform", "win32"),
            redirect_stdout(output),
            install.hold_install_lock(Path(directory), True) as descriptor,
        ):
            self.assertIsNone(descriptor)
        self.assertIn(install.UNLOCKED_PLATFORM_NOTE, output.getvalue())


INTEGRATION_LOCK_SCRIPT = REPOSITORY_ROOT / "scripts" / "integration_lock.py"
SHELL_COMMAND_SCRIPT = REPOSITORY_ROOT / "scripts" / "shell_command.py"


class CatchUpCheckoutTest(CheckoutRepositoriesTestCase):
    """install.py --check --catch-up-checkout brings the original checkout up to the installed commit, never past it."""

    def setUp(self):
        super().setUp()
        self._home = self._root / "home"
        self._platform = make_test_platform(self._home)

    def test_a_behind_checkout_is_brought_up_to_the_installed_commit(self):
        installed = self._merge("second")
        self._merge("third")
        move = self._catch_up(installed)

        self.assertEqual(move.state, install.CheckoutState.CAUGHT_UP)
        self.assertEqual(self._read_head(self._checkout), installed)

    def test_a_checkout_at_the_installed_commit_stays(self):
        move = self._catch_up(self._read_head(self._checkout))

        self.assertEqual(move.state, install.CheckoutState.CURRENT)

    def test_a_checkout_ahead_waits_for_the_scheduled_install(self):
        older = self._read_head(self._checkout)
        newer = self._merge("second")

        self._git(self._checkout, "merge", "--ff-only", "-q", newer)
        move = self._catch_up(older)

        self.assertEqual(move.state, install.CheckoutState.AHEAD)
        self.assertEqual(self._read_head(self._checkout), newer)

    def test_a_checkout_apart_from_the_installed_commit_stays(self):
        installed = self._merge("second")

        self._commit(self._checkout, "only here", "local.txt")
        before = self._read_head(self._checkout)
        move = self._catch_up(installed)

        self.assertEqual(move.state, install.CheckoutState.APART)
        self.assertEqual(self._read_head(self._checkout), before)

    def test_a_commit_another_clone_installed_is_fetched_first(self):
        installed = self._merge("second", fetch=False)
        move = self._catch_up(installed)

        self.assertEqual(move.state, install.CheckoutState.CAUGHT_UP)

    def test_a_commit_the_default_branch_does_not_hold_is_not_merged_work(self):
        before = self._read_head(self._checkout)

        self._git(self._checkout, "checkout", "-q", "-b", "side")
        self._commit(self._checkout, "not merged")
        side = self._read_head(self._checkout)
        self._git(self._checkout, "checkout", "-q", "main")
        move = self._catch_up(side)

        self.assertEqual(move.state, install.CheckoutState.LEFT)
        self.assertIn("does not hold", move.text)
        self.assertEqual(self._read_head(self._checkout), before)

    def test_tracked_changes_keep_the_checkout_where_it_is(self):
        before = self._read_head(self._checkout)
        installed = self._merge("second")

        (self._checkout / "pushed.txt").write_text("edited here\n", encoding="utf-8")
        move = self._catch_up(installed)

        self.assertEqual(move.state, install.CheckoutState.LEFT)
        self.assertIn("uncommitted changes", move.text)
        self.assertEqual(self._read_head(self._checkout), before)

    def test_without_a_record_the_checkout_stays(self):
        self._merge("second")
        move = install.catch_up_checkout(install.run_command, self._checkout, self._platform)

        self.assertEqual(move.state, install.CheckoutState.NO_RECORD)

    def test_a_record_another_claude_folder_wrote_leaves_the_checkout(self):
        """Only the record of this computer's own folders says what is installed here (review of the code,
        2026-12-07)."""
        before = self._read_head(self._checkout)
        installed = self._merge("second")
        other = dataclasses.replace(self._platform, claude_home=self._home / "other-claude")

        install.write_installed_record(install.find_installed_record(self._home), installed, other)
        move = install.catch_up_checkout(install.run_command, self._checkout, self._platform)

        self.assertEqual(move.state, install.CheckoutState.NO_RECORD)
        self.assertEqual(self._read_head(self._checkout), before)

    @unittest.skipIf(sys.platform == "win32", "the merge lock uses fcntl, which Windows lacks")
    def test_a_merge_holding_the_lock_leaves_the_checkout_in_a_few_seconds(self):
        before = self._read_head(self._checkout)
        installed = self._merge("second")

        with open(self._checkout / ".git" / install.INTEGRATION_LOCK_FILE, "a", encoding="utf-8") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            with mock.patch.object(install, "CATCH_UP_LOCK_SECONDS", 0.3):
                move = self._catch_up(installed)

        self.assertEqual(move.state, install.CheckoutState.LEFT)
        self.assertIn("still running", move.text)
        self.assertEqual(self._read_head(self._checkout), before)

    def test_the_line_for_people_names_the_state_the_hook_reads(self):
        output = io.StringIO()

        with redirect_stdout(output):
            install.print_checkout_move(install.CheckoutMove(install.CheckoutState.LEFT, "Left it."))
            install.print_checkout_move(install.CheckoutMove(install.CheckoutState.CURRENT, "At it."))
        self.assertEqual(output.getvalue(), "Checkout catch-up (left): Left it.\n")

    @unittest.skipIf(sys.platform == "win32", "no merge lock on Windows")
    def test_git_gets_the_merge_lock_so_it_stays_held_while_git_runs(self):
        """A fast-forward still running after this run is killed keeps the merge tools waiting (review of the code,
        2026-12-06), and what it gets is the lock file itself (review of the code, 2026-12-07)."""
        path = install.find_git_directory(install.run_command, self._checkout) / install.INTEGRATION_LOCK_FILE
        code = (
            f"import os; descriptor = int(os.environ['{install.INTEGRATION_LOCK_VARIABLE}'].split(':')[0]); "
            "opened = os.fstat(descriptor); print(opened.st_dev, opened.st_ino)"
        )

        with install.hold_integration_lock(install.run_command, self._checkout, 1.0):
            result = install.run_command([sys.executable, "-c", code])
            lock = os.stat(path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), [str(lock.st_dev), str(lock.st_ino)])
        self.assertNotIn(install.INTEGRATION_LOCK_VARIABLE, os.environ)

    @unittest.skipIf(sys.platform == "win32", "no merge lock on Windows")
    def test_git_under_the_merge_lock_starts_no_maintenance_that_would_keep_it(self):
        """Git's automatic maintenance, left running in the background, kept a handed-on lock held after its command
        ended (git 2.43, review of the code, 2026-12-07)."""
        with install.hold_integration_lock(install.run_command, self._checkout, 1.0):
            settings = [
                install.run_command(["git", "-C", str(self._checkout), "config", "--get", key]).stdout.strip()
                for key, _ in install.GIT_SETTINGS_UNDER_LOCK
            ]
        self.assertEqual(settings, [value for _, value in install.GIT_SETTINGS_UNDER_LOCK])

    def _catch_up(self, installed: str) -> install.CheckoutMove:
        install.write_installed_record(install.find_installed_record(self._home), installed, self._platform)
        return install.catch_up_checkout(install.run_command, self._checkout, self._platform)


class InstalledRecordTest(unittest.TestCase):
    def setUp(self):
        self._platform = make_test_platform(Path("/home/someone"))

    def test_a_written_record_reads_back_for_its_targets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "installed.json"

            install.write_installed_record(path, STUB_COMMIT, self._platform)
            record = install.read_installed_record(path)

        self.assertEqual(record.commit, STUB_COMMIT)
        self.assertTrue(record.is_for(self._platform))
        self.assertFalse(record.is_for(dataclasses.replace(self._platform, codex_home=Path("/elsewhere"))))

    def test_the_format_must_be_the_integer_this_installer_writes(self):
        fields = {"commit": STUB_COMMIT, "installed_at": "now", "claude_home": "/c", "codex_home": "/x"}

        self.assertIsInstance(install.make_installed_record({"format": 1, **fields}), install.InstalledRecord)
        self.assertEqual(install.make_installed_record({"format": 2, **fields}), install.RecordProblem.UNKNOWN_FORMAT)
        for value in (True, 1.0, "1", None):
            with self.subTest(value=value):
                self.assertEqual(
                    install.make_installed_record({"format": value, **fields}),
                    install.RecordProblem.UNREADABLE,
                )
        self.assertEqual(install.make_installed_record({"format": 1, "commit": 3}), install.RecordProblem.UNREADABLE)
        self.assertEqual(install.make_installed_record([]), install.RecordProblem.UNREADABLE)

    def test_a_record_must_name_a_commit(self):
        """The commit becomes a folder name and a revision, so a path or anything else is refused (review of the code,
        2026-12-06)."""
        for commit in ("", "../elsewhere", "/tmp/elsewhere", "1" * 39, "G" * 40, "1" * 41):
            with self.subTest(commit=commit):
                document = {"format": 1, "commit": commit, "installed_at": "x", "claude_home": "/a", "codex_home": "/b"}

                self.assertNotIsInstance(install.make_installed_record(document), install.InstalledRecord)

    def test_an_install_that_skipped_plugins_records_no_commit(self):
        """A skipped step would otherwise be recorded as installed and never tried again (review of the code,
        2026-12-06)."""
        options = install.Options(apply=True, prune=False, allow_dirty=False, first_merge="", leave_checkout=True)
        installer = install.Installer(self._platform, options, install.run_command, lambda command: None)

        installer._install_claude_plugins()
        installer._install_codex_plugins()
        problem = installer._find_record_problem("1" * 40)
        self.assertIn("`claude` is missing", problem)
        self.assertIn("`codex` is missing", problem)

    def test_missing_and_damaged_records_are_told_apart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "installed.json"
            missing = install.read_installed_record(path)
            path.write_text("{half", encoding="utf-8")
            damaged = install.read_installed_record(path)
            install.remove_installed_record(path)
            install.remove_installed_record(path)

        self.assertEqual(missing, install.RecordProblem.MISSING)
        self.assertEqual(damaged, install.RecordProblem.UNREADABLE)

    def test_a_direct_install_records_only_a_clean_unmoved_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            identity = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]

            subprocess.run(["git", "init", "-q", str(repository)], check=True)
            (repository / "a.txt").write_text("a\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
            subprocess.run(["git", *identity, "-C", str(repository), "commit", "-q", "-m", "a"], check=True)
            head = install.read_head_commit(install.run_command, repository)
            options = install.Options(apply=True, prune=False, allow_dirty=False, first_merge="", leave_checkout=True)
            installer = install.Installer(self._platform, options, install.run_command, shutil.which)

            with mock.patch.object(install, "REPOSITORY_ROOT", repository):
                clean = installer._find_record_problem(head)
                moved = installer._find_record_problem("0" * 40)
                (repository / "b.txt").write_text("b\n", encoding="utf-8")
                changed = installer._find_record_problem(head)

        self.assertIsNone(clean)
        self.assertIn("moved", moved)
        self.assertIn("uncommitted", changed)


PREVIOUS_COMMIT = "1" * 40
SELECTED_COMMIT = "2" * 40
PASSING_CHECK = '{"differences": []}'


class UnattendedInstallTest(unittest.TestCase):
    """The scheduled install's steps, with the default branch, the clones, and each step stood in for, so each ending
    a step can have is judged on its own (review of the code, 2026-12-06)."""

    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self._platform = make_test_platform(Path(self._directory.name) / "home")
        self._record = install.find_installed_record(self._platform.home)
        self._steps: list[list[str]] = []
        self._answers: list[Any] = []
        self._clones: list[str] = []
        self._is_merged = True
        self._record.parent.mkdir(parents=True)
        install.write_installed_record(self._record, PREVIOUS_COMMIT, self._platform)
        for patch in (
            mock.patch.object(install, "read_default_branch", lambda run, repository: ("main", SELECTED_COMMIT)),
            mock.patch.object(install, "check_recorded_default_branch"),
            mock.patch.object(install, "is_ancestor", lambda run, repository, older, newer: self._is_merged),
            mock.patch.object(install, "clone_commit", self._clone),
            mock.patch.object(install, "run_step", self._step),
            mock.patch("sys.stdout", io.StringIO()),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_an_installed_commit_off_the_default_branch_runs_nothing(self):
        self._is_merged = False
        result = self._run()

        self.assertEqual(result.outcome, install.Outcome.NEEDS_PERSON)
        self.assertIn("only code the default branch holds runs unattended", result.text)
        self.assertEqual((self._steps, self._clones), ([], []))

    def test_a_preview_ended_by_a_signal_stops_with_writers_unknown(self):
        self._answers = [self._passed(), install.StepResult(-9, False, "", True, True)]
        result = self._run()

        self.assertEqual(result.outcome, install.Outcome.CUT_OFF)
        self.assertTrue(result.writers_unknown)
        self.assertIn("was ended by signal 9", result.text)
        self.assertEqual(len(self._steps), 2)
        self.assertTrue(self._record.exists())

    def test_an_install_whose_processes_outlived_it_is_not_put_back(self):
        self._answers = [self._passed(), self._ended(), install.StepResult(1, False, "", True, True)]
        result = self._run()

        self.assertEqual(result.outcome, install.Outcome.CUT_OFF)
        self.assertIn("while processes it started were still running", result.text)
        self.assertEqual(len(self._steps), 3)
        self.assertIsNone(result.installed)

    def test_a_check_after_installing_that_ran_out_of_time_is_not_put_back(self):
        self._answers = [self._passed(), self._ended(), self._ended(), install.StepResult(None, True, "", True, True)]
        result = self._run()

        self.assertEqual(result.outcome, install.Outcome.CUT_OFF)
        self.assertIn("ran out of time", result.text)
        self.assertEqual(len(self._steps), 4)

    def test_a_preview_stopped_by_a_read_past_its_limit_names_it_and_leaves_no_writer_mark(self):
        failure = "`codex plugin list --marketplace taste-skill` failed: it took longer than 30 seconds"
        self._answers = [self._passed(), install.StepResult(install.EXIT_COMMAND_FAILED, False, f"{failure}\n")]
        result = self._run()

        self.assertEqual(result.outcome, install.Outcome.NEEDS_PERSON)
        self.assertFalse(result.writers_unknown)
        self.assertIn(failure, result.text)
        self.assertTrue(self._record.exists())

    def test_a_put_back_cut_off_says_so(self):
        self._answers = [
            self._passed(),
            self._ended(),
            install.StepResult(1, False, "boom"),
            install.StepResult(-15, False, "", True, True),
        ]
        result = self._run()

        self.assertEqual(result.outcome, install.Outcome.CUT_OFF)
        self.assertIn(f"Putting {PREVIOUS_COMMIT[:12]} back", result.text)

    def test_an_install_that_failed_by_itself_is_put_back(self):
        put_back = lambda: (
            install.write_installed_record(self._record, PREVIOUS_COMMIT, self._platform) or self._ended()
        )
        self._answers = [self._passed(), self._ended(), install.StepResult(1, False, "boom"), put_back, self._passed()]
        result = self._run()

        self.assertEqual(result.outcome, install.Outcome.ROLLED_BACK)
        self.assertFalse(result.writers_unknown)
        self.assertEqual(len(self._steps), 5)

    def _run(self) -> install.RunResult:
        return install.UnattendedInstall(Path("/repository"), self._platform, install.run_command, None).run()

    def _clone(self, run, repository, commit, copy):
        self._clones.append(commit)
        copy.mkdir(parents=True)

    def _step(self, arguments, seconds, lock_descriptor):
        answer = self._answers.pop(0)

        self._steps.append(list(arguments))
        return answer() if callable(answer) else answer

    def _passed(self) -> install.StepResult:
        return install.StepResult(0, False, PASSING_CHECK)

    def _ended(self) -> install.StepResult:
        return install.StepResult(0, False, "")


class CommitCopyCheckTest(unittest.TestCase):
    def test_a_check_by_hand_has_a_copy_checks_time_and_the_session_start_check_the_hooks(self) -> None:
        """A check by hand had no time limit, so it keeps a copy check's rather than the session-start hook's (plan
        review, 2026-12-27)."""
        cases = [
            (["--check"], install.COPY_CHECK_SECONDS),
            (["--check", "--catch-up-checkout"], install.CHILD_CHECK_SECONDS),
        ]
        stop = install.InstallError(install.EXIT_COMMAND_FAILED, "stopped here")

        for flags, seconds in cases:
            with self.subTest(flags=flags):
                deadline = mock.Mock(wraps=install.Deadline)
                commit = mock.patch.object(install, "read_checked_out_commit", side_effect=stop)

                with mock.patch.object(install, "Deadline", deadline), commit, self.assertRaises(install.InstallError):
                    install.run_check_from_commit_copy(install.parse_options(flags), None, None)
                self.assertEqual(deadline.call_args.args[1], seconds)

    def test_a_clone_that_used_all_the_time_starts_no_check(self) -> None:
        spent = install.Deadline(install.run_command, 0)
        child = mock.Mock()
        patches = [
            mock.patch.object(install, "Deadline", return_value=spent),
            mock.patch.object(install, "read_checked_out_commit", return_value=STUB_COMMIT),
            mock.patch.object(install, "clone_commit"),
            mock.patch.object(install, "run_child_check", child),
        ]

        with ExitStack() as stack, self.assertRaises(install.InstallError) as raised:
            for patch in patches:
                stack.enter_context(patch)
            install.run_check_from_commit_copy(install.parse_options(["--check"]), None, None)
        self.assertEqual(raised.exception.exit_code, install.EXIT_COMMAND_FAILED)
        child.assert_not_called()

    def test_a_child_check_cut_off_says_which_commit_on_a_line_of_its_own(self) -> None:
        step = install.StepResult(None, True, "", True, True, "partial")
        errors = io.StringIO()
        answer = mock.patch.object(install, "run_step", return_value=step)

        with redirect_stdout(io.StringIO()), redirect_stderr(errors), answer:
            code = install.run_child_check(COPY_FOLDER, STUB_COMMIT, install.parse_options(["--check"]), 1, None, None)
        lines = errors.getvalue().splitlines()

        self.assertEqual(code, install.EXIT_COMMAND_FAILED)
        self.assertEqual(lines[0], "partial")
        self.assertTrue(lines[1].startswith(f"The check by the install.py of {install.shorten_commit(STUB_COMMIT)} "))

    def test_a_copy_from_a_network_address_names_no_checkout(self) -> None:
        no_origin = mock.patch.object(install, "read_local_origin", return_value=None)

        with no_origin, self.assertRaises(install.InstallError):
            install.find_copy_source(install.run_command, COPY_FOLDER)
        with mock.patch.object(install, "read_local_origin", return_value=SOURCE_FOLDER):
            self.assertEqual(install.find_copy_source(install.run_command, COPY_FOLDER), SOURCE_FOLDER)

    def test_a_copy_check_lists_the_source_checkouts_work_and_keeps_the_catch_up(self) -> None:
        """A copy stands for the checkout it came from; the job's own check of a copy looks at no checkout."""
        move = install.CheckoutMove(install.CheckoutState.APART, "Left it.")
        found = [install.Difference(install.DifferenceKind.UNCOMMITTED, "x")]
        cases = [
            (["--check"], None, SOURCE_FOLDER, found),
            (["--check"], Path("recorded"), Path("recorded"), found),
            (["--check=json", "--leave-checkout"], None, None, []),
        ]

        for flags, recorded, working, differences in cases:
            with self.subTest(flags=flags, recorded=recorded):
                here = self._run_copy_check(install.parse_options(flags), recorded, move, found)

                self.assertEqual(here.call_args.args[1].checkout, working)
                self.assertEqual(here.call_args.args[2:], (move, differences))

    def _run_copy_check(
        self,
        options: install.Options,
        recorded: Path | None,
        move: install.CheckoutMove,
        found: list[install.Difference],
    ) -> mock.Mock:
        here = mock.Mock(return_value=0)
        patches = [
            mock.patch.object(install, "check_registered_entries"),
            mock.patch.object(install, "find_copy_source", return_value=SOURCE_FOLDER),
            mock.patch.object(install, "read_checkout_record", return_value=recorded),
            mock.patch.object(install, "has_install_script", return_value=True),
            mock.patch.object(install, "find_checkout_differences", return_value=found),
            mock.patch.object(install, "check_here", here),
        ]

        with ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            install.run_copy_check(mock.Mock(), options, move)
        return here


@unittest.skipIf(sys.platform == "win32", "process groups")
class RunStepTest(unittest.TestCase):
    """Real child processes: a step counts as ended by itself only when it exited alone (review of the code,
    2026-12-06)."""

    def test_a_step_that_ends_alone_is_not_cut_off(self):
        step = install.run_step([sys.executable, "-c", "print('done')"], 10, None)

        self.assertEqual((step.exit_code, step.cut_off), (0, False))

    def test_a_step_ended_by_a_signal_is_cut_off(self):
        code = "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"
        step = install.run_step([sys.executable, "-c", code], 10, None)

        self.assertTrue(step.cut_off)
        self.assertIn("was ended by signal 9", install.describe_ending(step))

    def test_a_step_whose_processes_outlive_it_is_cut_off_and_its_group_ended(self):
        code = (
            "import subprocess, sys; "
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], "
            "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
            "print(child.pid, flush=True)"
        )
        step = install.run_step([sys.executable, "-c", code], 10, None)
        left = int(step.output.split()[0])

        self.assertTrue(step.cut_off)
        self.assertEqual(step.exit_code, 0)
        self.assertIn("while processes it started were still running", install.describe_ending(step))
        self.assertTrue(step.group_empty)
        self.assertFalse(is_running(left))

    def test_a_step_past_its_time_is_cut_off(self):
        step = install.run_step([sys.executable, "-c", "import time; time.sleep(30)"], 0.5, None)

        self.assertTrue(step.cut_off)
        self.assertTrue(step.timed_out)
        self.assertIn("ran out of time", install.describe_ending(step))

    def test_the_answer_is_read_from_standard_output_whatever_standard_error_says_last(self) -> None:
        """The answer was the last line of both channels together, so a warning written after it hid it (follow-up,
        2026-12-23)."""
        step = install.run_step([sys.executable, "-c", ANSWER_THEN_WARNING], 10, None)

        self.assertEqual(install.read_check_entries(step.output), [])
        self.assertEqual(step.errors, f"{LATE_WARNING}\n")
        self.assertTrue(install.describe_step(step).endswith(f": {LATE_WARNING}"))
        self.assertEqual(install.join_step_output(step).splitlines()[-1], LATE_WARNING)

    def test_on_windows_a_step_runs_alone_and_keeps_both_channels(self) -> None:
        """Windows has no process groups, so the step is not asked about one (plan review, 2026-12-27)."""
        refusal = AssertionError("asked a process group")
        no_group = mock.patch.object(install.os, "killpg", side_effect=refusal, create=True)

        with mock.patch.object(install.sys, "platform", "win32"), no_group:
            step = install.run_step([sys.executable, "-c", ANSWER_THEN_WARNING], 10, None)
            slow = install.run_step([sys.executable, "-c", BOTH_CHANNELS_THEN_SLEEP], CHANNELS_STEP_SECONDS, None)
        self.assertEqual(install.read_check_entries(step.output), [])
        self.assertEqual(step.errors, f"{LATE_WARNING}\n")
        self.assertEqual((slow.timed_out, slow.cut_off), (True, True))
        self.assertEqual((slow.output, slow.errors), ("out\n", "err\n"))

    def test_a_step_past_its_time_keeps_both_channels(self) -> None:
        step = install.run_step([sys.executable, "-c", BOTH_CHANNELS_THEN_SLEEP], CHANNELS_STEP_SECONDS, None)

        self.assertTrue(step.timed_out)
        self.assertEqual((step.output, step.errors), ("out\n", "err\n"))

    def test_a_steps_log_lines_end_with_its_standard_error(self) -> None:
        step = install.StepResult(4, False, "out\n", errors=f"{LATE_WARNING}\n")
        output = io.StringIO()

        with redirect_stdout(output):
            install.print_step(STUB_COMMIT, ["--apply"], step)
        self.assertEqual(output.getvalue().splitlines()[1:], ["   out", f"   {LATE_WARNING}"])


def is_running(pid: int) -> bool:
    """Whether the process is still there and not a zombie waiting for its parent; an id another user now holds means
    it ended and the id was used again."""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    else:
        return read_process_state(pid) not in ("", "Z")


def read_process_state(pid: int) -> str:
    """The process's state letter, from /proc on Linux and from ps on macOS, which has no /proc; empty once it is gone."""
    stat = Path(f"/proc/{pid}/stat")

    if stat.exists():
        return stat.read_text().rsplit(")", 1)[1].split()[0]
    else:
        result = subprocess.run(["ps", "-o", "state=", "-p", str(pid)], capture_output=True, text=True, check=False)

        return result.stdout.strip()[:1]


class JudgeCheckTest(unittest.TestCase):
    """What the unattended run counts as a passing check of a copy."""

    def test_each_way_a_check_can_end(self):
        passed = [("codex-hooks", "untrusted"), ("local-only", "settings.json: env.X")]
        cases = [
            (install.StepResult(None, True, ""), passed, install.CheckVerdict.TIMED_OUT),
            (install.StepResult(4, False, ""), passed, install.CheckVerdict.FAILED_EXIT),
            (install.StepResult(7, False, ""), None, install.CheckVerdict.NOT_READABLE),
            (install.StepResult(7, False, ""), [("a-new-kind", "x")], install.CheckVerdict.UNKNOWN_KIND),
            (install.StepResult(7, False, ""), [("not-installed", "copy x")], install.CheckVerdict.NOT_INSTALLED),
            (install.StepResult(7, False, ""), [("missing-commands", "git")], install.CheckVerdict.NOT_INSTALLED),
            (install.StepResult(7, False, ""), passed, install.CheckVerdict.PASSED),
            (install.StepResult(0, False, ""), [], install.CheckVerdict.PASSED),
        ]

        for step, entries, verdict in cases:
            with self.subTest(verdict=verdict, entries=entries):
                self.assertEqual(install.judge_check(step, entries), verdict)

    def test_only_the_last_line_is_read(self):
        output = 'Installing...\n{"differences": [{"kind": "local-only", "text": "x"}]}\n'
        separated = json.dumps(SEPARATOR_ENTRY, ensure_ascii=False)

        self.assertEqual(install.read_check_entries(output), [("local-only", "x")])
        self.assertEqual(install.read_check_entries(separated), [("local-only", "a\u2028b")])
        self.assertIsNone(install.read_check_entries('{"differences": [{"kind": 1}]}'))

    def test_every_outcome_has_a_notice_and_every_notice_an_exit_code(self):
        self.assertEqual(set(install.NOTICE_BY_OUTCOME), set(install.Outcome))
        self.assertEqual(set(install.EXIT_BY_NOTICE), set(install.Notice))


class DeadlineTest(unittest.TestCase):
    def test_a_command_past_the_time_left_counts_as_failed(self):
        def slow(arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
            raise subprocess.TimeoutExpired(list(arguments), timeout or 0)

        self.assertEqual(install.Deadline(slow, 5).run(["git", "fetch"]).returncode, install.TIMED_OUT_EXIT)

    def test_no_command_starts_once_no_time_is_left(self):
        started = []
        deadline = install.Deadline(lambda arguments, timeout=None: started.append(arguments), 0)

        self.assertEqual(deadline.run(["git", "fetch"]).returncode, install.TIMED_OUT_EXIT)
        self.assertEqual(started, [])

    def test_a_real_command_past_the_limit_counts_as_failed(self):
        started = time.monotonic()
        result = install.Deadline(install.run_command, 0.5).run([sys.executable, "-c", "import time; time.sleep(30)"])

        self.assertEqual(result.returncode, install.TIMED_OUT_EXIT)
        self.assertLess(time.monotonic() - started, 10)


@unittest.skipIf(sys.platform == "win32", "process groups are ended with killpg, which Windows lacks")
class ReadCommandTest(unittest.TestCase):
    """A read of another tool's state runs apart from the install's locks and run mark, and a process it leaves past
    its limit is ended with it, so the install step's process group is empty when the step ends (review, 2026-12-27)."""

    LEAVING_SCRIPT = (
        '"$1" -c \'import time; time.sleep(30)\' &\necho $! > "$2"\n"$1" -c \'import time; time.sleep(30)\'\n'
    )
    STEP_CODE = (
        "import subprocess, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import install\n"
        "try:\n"
        "    install.run_read_command(['/bin/sh', '-c', sys.argv[2], 'sh', sys.executable, sys.argv[3]], 1.0)\n"
        "except subprocess.TimeoutExpired:\n"
        "    sys.exit(install.EXIT_COMMAND_FAILED)\n"
    )

    def test_a_process_left_past_the_limit_is_ended(self):
        with tempfile.TemporaryDirectory() as directory:
            record = Path(directory) / "pid"
            started = time.monotonic()

            with self.assertRaises(subprocess.TimeoutExpired):
                install.run_read_command(["/bin/sh", "-c", self.LEAVING_SCRIPT, "sh", sys.executable, str(record)], 1.0)
            left = int(record.read_text(encoding="utf-8"))
        self.assertLess(time.monotonic() - started, 10)
        self.assertFalse(is_running(left))

    def test_a_step_whose_read_ran_out_of_time_is_not_cut_off(self):
        """Run as run_command runs it, the read's grandchild stayed in the step's group, so the step read as cut off."""
        with tempfile.TemporaryDirectory() as directory:
            record = Path(directory) / "pid"
            arguments = [str(INSTALL_SCRIPT.parent), self.LEAVING_SCRIPT, str(record)]
            step = install.run_step([sys.executable, "-c", self.STEP_CODE, *arguments], 20, None)
            left = int(record.read_text(encoding="utf-8"))
        self.assertEqual((step.exit_code, step.cut_off, step.group_empty), (install.EXIT_COMMAND_FAILED, False, True))
        self.assertFalse(is_running(left))

    def test_a_read_gets_no_lock_or_run_mark_and_keeps_its_errors(self):
        with tempfile.TemporaryDirectory() as directory, (Path(directory) / "lock").open("a", encoding="utf-8") as held:
            descriptor = held.fileno()
            names = " ".join(f"${{{name}:-none}}" for name in sorted(install.ISOLATED_LEFT_OUT_VARIABLES))
            marks = dict.fromkeys(install.ISOLATED_LEFT_OUT_VARIABLES, str(descriptor))
            script = (
                f"echo {names}\n{{ : >&{descriptor}; }} 2>/dev/null && echo open || echo closed\necho why >&2\nexit 3\n"
            )

            os.set_inheritable(descriptor, True)
            with mock.patch.dict(os.environ, marks):
                result = install.run_read_command(["/bin/sh", "-c", script], 5.0)
        self.assertEqual(result.stdout.split(), ["none"] * len(marks) + ["closed"])
        self.assertEqual((result.stderr, result.returncode), ("why\n", 3))

    def test_every_install_gives_reads_this_runner(self):
        tree = ast.parse(INSTALL_SCRIPT.read_text(encoding="utf-8"))
        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Installer"
        ]
        runners = [ast.unparse(call.args[-1]) if len(call.args) == 5 else None for call in calls]

        self.assertEqual(runners, ["run_read_command"] * 3)


@unittest.skipIf(sys.platform == "win32", "the install lock uses fcntl, which Windows lacks")
class CheckLockTest(unittest.TestCase):
    def test_a_check_never_creates_the_lock_file(self):
        with tempfile.TemporaryDirectory() as directory, install.take_install_lock_now(Path(directory)):
            self.assertFalse((Path(directory) / install.STATE_DIRECTORY / install.INSTALL_LOCK_FILE).exists())

    def test_a_check_skips_while_an_install_holds_the_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            path = home / install.STATE_DIRECTORY / install.INSTALL_LOCK_FILE

            path.parent.mkdir()
            with open(path, "a", encoding="utf-8") as held:
                fcntl.flock(held.fileno(), fcntl.LOCK_EX)
                with self.assertRaises(install.InstallError) as raised, install.take_install_lock_now(home):
                    pass
        self.assertEqual(raised.exception.exit_code, install.EXIT_INSTALL_LOCKED)

    def test_the_merge_lock_name_is_the_merge_tools_own(self):
        specification = importlib.util.spec_from_file_location("integration_lock_names", INTEGRATION_LOCK_SCRIPT)
        module = importlib.util.module_from_spec(specification)

        specification.loader.exec_module(module)
        self.assertEqual(install.INTEGRATION_LOCK_FILE, module.LOCK_FILE_NAME)


class LockHandoffTest(unittest.TestCase):
    def test_settings_for_git_under_a_lock_follow_ones_already_set(self):
        given = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.pager", "GIT_CONFIG_VALUE_0": "cat"}
        expected = {
            **given,
            "GIT_CONFIG_COUNT": "3",
            "GIT_CONFIG_KEY_1": "gc.auto",
            "GIT_CONFIG_VALUE_1": "0",
            "GIT_CONFIG_KEY_2": "maintenance.auto",
            "GIT_CONFIG_VALUE_2": "false",
        }

        self.assertEqual(install.make_locked_environment(given), expected)

    def test_an_unreadable_count_is_left_to_git(self):
        given = {"GIT_CONFIG_COUNT": "many"}

        self.assertEqual(install.make_locked_environment(given), given)

    def test_a_named_descriptor_counts_only_while_open_on_the_file_it_named(self):
        """A process that inherited the name but not the descriptor never hands on another file with the same number
        (review of the code, 2026-12-07)."""
        with tempfile.TemporaryDirectory() as directory:
            lock = os.open(Path(directory) / "lock", os.O_CREAT | os.O_RDONLY)
            other = os.open(Path(directory) / "other", os.O_CREAT | os.O_RDONLY)
            name = install.name_open_file(lock)
            device, inode = name.split(install.NAMED_FILE_SEPARATOR)[1:]

            self.addCleanup(os.close, other)
            self.addCleanup(os.close, lock)
            self.assertEqual(install.read_named_descriptor(name), lock)
            for text in (str(lock), f"{other}:{device}:{inode}", "", "a:b:c"):
                with self.subTest(text=text):
                    self.assertIsNone(install.read_named_descriptor(text))


class NewOptionsTest(unittest.TestCase):
    def test_the_scheduled_run_needs_from_upstream_and_apply(self):
        options = install.parse_options(["--from-upstream", "--unattended", "--apply"])

        self.assertTrue(options.unattended)
        for arguments in (
            ["--unattended", "--apply"],
            ["--from-upstream", "--unattended"],
            ["--from-upstream", "--unattended", "--apply", "--revision", "abc"],
        ):
            with self.subTest(arguments=arguments), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                install.parse_options(arguments)

    def test_catching_up_needs_a_check_and_a_checkout(self):
        self.assertTrue(install.parse_options(["--check", "--catch-up-checkout"]).catch_up_checkout)
        for arguments in (["--catch-up-checkout"], ["--check", "--catch-up-checkout", "--leave-checkout"]):
            with self.subTest(arguments=arguments), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                install.parse_options(arguments)

    def test_leaving_the_checkout_takes_no_checkout(self):
        self.assertTrue(install.parse_options(["--check=json", "--leave-checkout"]).leave_checkout)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            install.parse_options(["--leave-checkout", "--checkout", "/tmp"])

    def test_a_copy_without_a_checkout_leaves_every_checkout_alone(self):
        options = install.Options(apply=True, prune=False, allow_dirty=False, first_merge="", leave_checkout=True)

        self.assertEqual(install.make_copy_arguments(options, None)[0], "--leave-checkout")
        self.assertNotIn("--checkout", install.make_copy_arguments(options, None))


class ReleaseOnWait(io.StringIO):
    """Standard output that lets another install's lock go once the waiting run says it waits, so the test fixes the
    order instead of timing it."""

    def __init__(self, release: Callable[[], None], waiting: str) -> None:
        super().__init__()
        self._release = release
        self._waiting = waiting
        self.released = False

    def write(self, text: str) -> int:
        if not self.released and self._waiting in text:
            self._release()
            self.released = True
        return super().write(text)


class InstallNetworkTest(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", NO_PROCESS_GROUPS_REASON)
    def test_a_timed_command_stays_in_this_process_group(self) -> None:
        result = install.run_command([sys.executable, "-c", "import os; print(os.getpgrp())"], 5)

        self.assertEqual(int(result.stdout), os.getpgrp())

    @unittest.skipIf(sys.platform == "win32", NO_PROCESS_GROUPS_REASON)
    def test_a_timed_command_past_its_limit_is_stopped(self) -> None:
        with mock.patch.object(install, "WAIT_SLICE_SECONDS", 0.1), self.assertRaises(subprocess.TimeoutExpired):
            install.run_command(["sleep", "30"], 0.5)

    def test_a_fetch_without_answer_reads_as_failed(self) -> None:
        limits: list[float | None] = []
        output = io.StringIO()

        def run_stuck(arguments: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
            limits.append(timeout)
            raise subprocess.TimeoutExpired(list(arguments), timeout or 0)

        with redirect_stdout(output):
            install.fetch_reviewed_branch(run_stuck, Path("/nowhere"))
        self.assertEqual(limits, [install.GIT_NETWORK_SECONDS])
        self.assertIn("Could not fetch", output.getvalue())

    def test_every_fetch_and_remote_read_has_a_limit(self) -> None:
        """Four fetches and one remote read had no limit before 2027-01-01; a new one without a limit fails here. The
        two left take their runner from the caller: has_commit_after_fetching's only caller passes a Deadline's, and
        clone_commit clones this computer's checkout. A command list built before the call is not seen, so install.py
        keeps writing each one in the call."""
        tree = ast.parse(INSTALL_SCRIPT.read_text(encoding="utf-8"))
        reader = NetworkCallReader()

        reader.visit(tree)
        self.assertEqual(sorted(reader.limited), sorted(LIMITED_NETWORK_FUNCTIONS))
        self.assertEqual(sorted(reader.unlimited), sorted(RUNNER_TAKING_FUNCTIONS))
        self.assertEqual(read_runner_arguments(tree, "has_commit_after_fetching"), ["deadline.run"])


class NetworkCallReader(ast.NodeVisitor):
    """The functions holding a git fetch or remote read, as limited (120 seconds or a Deadline) or not."""

    def __init__(self) -> None:
        self.functions: list[str] = []
        self.limited: list[str] = []
        self.unlimited: list[str] = []

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.functions.append(node.name)
        self.generic_visit(node)
        self.functions.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node: ast.Call) -> None:
        arguments = [*node.args, *(keyword.value for keyword in node.keywords)]

        if any(is_network_arguments(argument) for argument in arguments):
            found = self.limited if is_limited_call(node) else self.unlimited

            found.append(self.functions[-1] if self.functions else MODULE_LEVEL)
        self.generic_visit(node)


def is_network_arguments(node: ast.expr) -> bool:
    if isinstance(node, (ast.List, ast.Tuple)):
        words = [element.value for element in node.elts if isinstance(element, ast.Constant)]

        return bool(words) and words[0] == "git" and any(word in NETWORK_WORDS for word in words)
    else:
        return False


def is_limited_call(node: ast.Call) -> bool:
    if isinstance(node.func, ast.Name) and node.func.id == "run_within_limit":
        return ast.unparse(node.args[-1]) == "GIT_NETWORK_SECONDS"
    elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Call):
        return ast.unparse(node.func.value.func) == "Deadline"
    else:
        return False


def read_runner_arguments(tree: ast.Module, function: str) -> list[str]:
    return [
        ast.unparse(node.args[0])
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == function
    ]


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1] + sys.argv[1:])
