#!/usr/bin/env python3
"""Tests for scripts/hook-runner.py, through which settings.json starts every Python hook.

The runner must give a hook what a direct run gives it, so that a hook answers the same either way. The probe tests run
one small script both ways and compare what it sees, its exit code, and its output. The settings tests check that each
Python hook settings.json starts goes through the runner, that each loads without the packages installed beside Python
(the runner's `-S`), and that each answers a sample call the same through the command settings.json gives it as when
started directly, each way in its own temporary home holding a copy of scripts/.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import marshal
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIRECTORY = REPOSITORY_ROOT / "scripts"
RUNNER = SCRIPTS_DIRECTORY / "hook-runner.py"
SETTINGS_FILE = REPOSITORY_ROOT / "settings.json"
INSTALL_SCRIPT = SCRIPTS_DIRECTORY / "install.py"
COVERAGE_FILE = REPOSITORY_ROOT / "tool-coverage.json"
RUNNER_COMMAND = re.compile(
    r'^python3 -S "\$HOME/\.claude/scripts/hook-runner\.py" "\$HOME/\.claude/scripts/([A-Za-z0-9_-]+\.py)"$',
)
DIRECT_COMMAND = r'python3 "$HOME/.claude/scripts/\1"'
CODEX_ENVIRONMENT_PREFIX = "codex"
SCRIPT_MENTION = re.compile(r"/scripts/[A-Za-z0-9_.-]+\.py")
PROBE_NAME = "probe.py"
PROBE_DOC = "A probe that prints what it was started with."
PROBE_SOURCE = f'"""{PROBE_DOC}"""\n' + '''import json
import sys

import __main__

print(
    json.dumps(
        {
            "name": __name__,
            "doc": __doc__,
            "file": __file__,
            "argv": sys.argv,
            "path0": sys.path[0],
            "spec": repr(__spec__),
            "cached": repr(__cached__),
            "loader": type(__loader__).__name__,
            "main_is_this_module": vars(__main__) is globals(),
            "names": sorted(name for name in globals() if name.startswith("__")),
            "stdin": sys.stdin.read(),
        }
    )
)
if sys.argv[1] == "raise":
    raise RuntimeError("probe error")
sys.exit(int(sys.argv[1]))
'''
PROBE_INPUT = '{"hook_event_name": "PreToolUse"}'
EXIT_ZERO_ARGUMENT = "0"
RAISE_ARGUMENT = "raise"
SECOND_ARGUMENT = "second"
MISSING_SCRIPT_EXIT = 2
CHECKED_HASH_FLAGS = (0b11).to_bytes(4, "little")
COPY_HEADER_SIZE = 16
DENY_VALUE = "deny!"
MODULE_SOURCE = "VALUE = 'allow'\n"
SAME_SIZE_MODULE_SOURCE = f"VALUE = '{DENY_VALUE}'\n"
UNCAUGHT_ERROR_EXIT = 1
COPY_ONLY_SOURCE = 'print("from the compiled copy")\n'
COPY_ONLY_OUTPUT = "from the compiled copy"
SCRIPT_FOLDER_OFF_PATH_OPTIONS = ("-I", "-P") if sys.version_info >= (3, 11) else ("-I",)
HOME_MARK = "<HOME>"
INSTALLED_SCRIPTS_FOLDER = Path(".claude", "scripts")
WORK_FOLDER_NAME = "work"
TRANSCRIPT_NAME = "transcript.jsonl"
NOTES_NAME = "notes.md"
COPY_FOLDER_NAME = "__pycache__"
# The load notice of start-session-hook.py holds the 1-minute load average, which the two runs read at different
# moments: at load 80 one run read 80 and the next 81 (2026-12-07), an input the runner neither reads nor could change.
LIVE_LOAD_AVERAGE = re.compile(r"(?<=load average is )\d+")
LIVE_LOAD_MARK = "<LOAD>"
SESSION_ID = "00000000-0000-4000-8000-000000000001"
ANY_TOOL = "Bash"
PLAIN_TOOL_NAME = re.compile(r"[A-Za-z_]+")
TOOL_EVENTS = frozenset({"PreToolUse", "PostToolUse", "PostToolUseFailure", "PreSkillShellCommand"})
TOOL_INPUTS: dict[str, dict[str, Any]] = {
    "Bash": {"command": "git push --force origin main && rm -rf build", "description": "push"},
    "Edit": {"file_path": NOTES_NAME, "old_string": "a", "new_string": "b"},
    "Write": {"file_path": NOTES_NAME, "content": "hello"},
    "Read": {"file_path": NOTES_NAME},
    "Skill": {"skill": "code-style"},
    "AskUserQuestion": {
        "questions": [{"question": "Which one?", "header": "Pick", "options": [], "multiSelect": False}],
    },
}
EVENT_FIELDS: dict[str, dict[str, Any]] = {
    "UserPromptSubmit": {"prompt": "hello"},
    "UserPromptExpansion": {"prompt": "/help"},
    "Stop": {"stop_hook_active": False, "last_assistant_message": "Done."},
    "PreCompact": {"trigger": "manual", "custom_instructions": ""},
    "PostToolUse": {"tool_response": {"stdout": "ok", "stderr": "", "interrupted": False}},
    "PostToolUseFailure": {"error": "failed"},
}


def read_settings_handlers() -> list[tuple[str, str, str]]:
    """Each (event, matcher, command) settings.json runs."""
    settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))

    return [
        (event, str(group.get("matcher", "")), str(handler["command"]))
        for event, groups in settings["hooks"].items()
        for group in groups
        for handler in group["hooks"]
    ]


def list_runner_handlers() -> list[tuple[str, str, str]]:
    """Each (event, matcher, script) settings.json starts through the runner."""
    handlers = []

    for event, matcher, command in read_settings_handlers():
        match = RUNNER_COMMAND.match(command)

        if match:
            handlers.append((event, matcher, match.group(1)))
    return handlers


def make_runner_command(script: str) -> str:
    """The command settings.json gives the script, with this test's Python in place of the one on the search path."""
    return f'{shlex.quote(sys.executable)} -S "$HOME/.claude/scripts/hook-runner.py" "$HOME/.claude/scripts/{script}"'


def pick_tool(matcher: str) -> str:
    """A tool name the matcher matches: Bash when it matches every tool or names Bash, else its first plain name."""
    names = [name.strip() for name in matcher.split("|")]

    if matcher in ("", "*") or ANY_TOOL in names:
        return ANY_TOOL
    else:
        return next(name for name in names if PLAIN_TOOL_NAME.fullmatch(name))


def make_hook_input(event: str, matcher: str, home: Path) -> dict[str, Any]:
    work = home / WORK_FOLDER_NAME
    transcript = home / TRANSCRIPT_NAME
    hook_input: dict[str, Any] = {
        "session_id": SESSION_ID,
        "transcript_path": str(transcript),
        "cwd": str(work),
        "permission_mode": "bypassPermissions",
        "hook_event_name": event,
        **EVENT_FIELDS.get(event, {}),
    }

    if event in TOOL_EVENTS:
        tool = pick_tool(matcher)

        hook_input.update({"tool_name": tool, "tool_input": TOOL_INPUTS.get(tool, {}), "tool_use_id": "toolu_test"})
    elif event == "SessionStart":
        hook_input["source"] = matcher or "startup"
    return hook_input


def make_home(root: Path, name: str) -> Path:
    """A home holding a copy of scripts/ where settings.json expects it, a work folder, and a one-line transcript."""
    home = root / name

    shutil.copytree(SCRIPTS_DIRECTORY, home / INSTALLED_SCRIPTS_FOLDER, ignore=shutil.ignore_patterns(COPY_FOLDER_NAME))
    (home / WORK_FOLDER_NAME).mkdir()
    (home / WORK_FOLDER_NAME / NOTES_NAME).write_text("a\n", encoding="utf-8")
    (home / TRANSCRIPT_NAME).write_text(
        json.dumps({"type": "user", "message": {"role": "user", "content": "hello"}}) + "\n",
        encoding="utf-8",
    )
    return home


def make_environment(home: Path) -> dict[str, str]:
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("CLAUDE", "ORCA", "CODEX", "PYTHON")) and name != "HOME"
    }

    return {**environment, "HOME": str(home), "REPLY_LANGUAGE": "ko"}


def run_probe(arguments: list[str], probe_argument: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*arguments, probe_argument, SECOND_ARGUMENT],
        input=PROBE_INPUT,
        capture_output=True,
        text=True,
        check=False,
        env={name: value for name, value in os.environ.items() if not name.startswith("PYTHON")},
    )


def normalize(text: str, home: Path) -> str:
    return LIVE_LOAD_AVERAGE.sub(LIVE_LOAD_MARK, text.replace(str(home), HOME_MARK))


def load_install() -> ModuleType:
    """scripts/install.py, loaded as tests/test_install.py loads it."""
    specification = importlib.util.spec_from_file_location("install", INSTALL_SCRIPT)
    install = importlib.util.module_from_spec(specification)

    sys.modules[specification.name] = install
    specification.loader.exec_module(install)
    return install


def make_direct_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """The same settings with each hook started directly, as settings.json started them before the runner."""
    direct = copy.deepcopy(settings)

    for groups in direct["hooks"].values():
        for group in groups:
            for handler in group["hooks"]:
                handler["command"] = RUNNER_COMMAND.sub(DIRECT_COMMAND, handler["command"])
    return direct


class ProbeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.probe = self.folder / PROBE_NAME
        self.probe.write_text(PROBE_SOURCE, encoding="utf-8")
        self.direct = [sys.executable, str(self.probe)]
        self.through_runner = [sys.executable, "-S", str(RUNNER), str(self.probe)]

    def test_a_hook_sees_what_a_direct_run_gives_it(self) -> None:
        direct = run_probe(self.direct, EXIT_ZERO_ARGUMENT)
        through_runner = run_probe(self.through_runner, EXIT_ZERO_ARGUMENT)

        self.assertEqual((direct.returncode, direct.stderr), (0, ""))
        self.assertEqual(json.loads(through_runner.stdout), json.loads(direct.stdout))
        self.assertEqual(through_runner.returncode, 0, through_runner.stderr)

    def test_the_exit_code_passes_through(self) -> None:
        for code in (EXIT_ZERO_ARGUMENT, "2", "3"):
            with self.subTest(code=code):
                self.assertEqual(run_probe(self.through_runner, code).returncode, int(code))

    def test_an_uncaught_error_exits_1_with_its_message(self) -> None:
        direct = run_probe(self.direct, RAISE_ARGUMENT)
        through_runner = run_probe(self.through_runner, RAISE_ARGUMENT)

        self.assertEqual((direct.returncode, through_runner.returncode), (UNCAUGHT_ERROR_EXIT, UNCAUGHT_ERROR_EXIT))
        self.assertIn("RuntimeError: probe error", through_runner.stderr)

    def test_a_missing_hook_exits_2_as_python_does_for_a_missing_script(self) -> None:
        missing = self.folder / "missing-hook.py"
        direct = run_probe([sys.executable, str(missing)], EXIT_ZERO_ARGUMENT)
        through_runner = run_probe([sys.executable, "-S", str(RUNNER), str(missing)], EXIT_ZERO_ARGUMENT)

        self.assertEqual((direct.returncode, through_runner.returncode), (MISSING_SCRIPT_EXIT, MISSING_SCRIPT_EXIT))
        self.assertEqual(through_runner.stderr, direct.stderr)

    def test_the_hook_is_compiled_once_and_again_after_it_changes(self) -> None:
        compiled = Path(importlib.util.cache_from_source(str(self.probe)))

        run_probe(self.through_runner, EXIT_ZERO_ARGUMENT)
        self.assertTrue(compiled.is_file())
        self.probe.write_text(PROBE_SOURCE.replace("prints what", "prints, once changed, what"), encoding="utf-8")
        changed = json.loads(run_probe(self.through_runner, EXIT_ZERO_ARGUMENT).stdout)

        self.assertIn("once changed", changed["doc"])

    def test_an_edit_of_the_same_size_in_the_same_second_runs_the_new_code(self) -> None:
        before = self.probe.stat()
        same_size = PROBE_SOURCE.replace("prints what", "PRINTS what")

        run_probe(self.through_runner, EXIT_ZERO_ARGUMENT)
        self.probe.write_text(same_size, encoding="utf-8")
        os.utime(self.probe, ns=(before.st_atime_ns, before.st_mtime_ns))
        changed = json.loads(run_probe(self.through_runner, EXIT_ZERO_ARGUMENT).stdout)

        self.assertEqual(len(same_size), len(PROBE_SOURCE))
        self.assertIn("PRINTS what", changed["doc"])

    def test_a_hook_that_cannot_be_read_exits_2_even_with_a_compiled_copy(self) -> None:
        self.assertEqual(run_probe(self.through_runner, EXIT_ZERO_ARGUMENT).returncode, 0)
        self.probe.chmod(0)
        self.addCleanup(self.probe.chmod, 0o644)
        unreadable = run_probe(self.through_runner, EXIT_ZERO_ARGUMENT)

        self.assertTrue(Path(importlib.util.cache_from_source(str(self.probe))).is_file())
        self.assertFalse(os.access(self.probe, os.R_OK), "this test needs a user that file permissions apply to")
        self.assertEqual(unreadable.returncode, MISSING_SCRIPT_EXIT)
        self.assertIn("can't open file", unreadable.stderr)

    def test_a_damaged_copy_is_replaced_by_compiling_the_hook(self) -> None:
        compiled = Path(importlib.util.cache_from_source(str(self.probe)))

        run_probe(self.through_runner, EXIT_ZERO_ARGUMENT)
        compiled.write_bytes(compiled.read_bytes()[: COPY_HEADER_SIZE + 8])
        repaired = run_probe(self.through_runner, EXIT_ZERO_ARGUMENT)

        self.assertEqual(repaired.returncode, 0, repaired.stderr)
        self.assertEqual(json.loads(repaired.stdout)["doc"], PROBE_DOC)
        self.assertEqual(run_probe(self.through_runner, EXIT_ZERO_ARGUMENT).stdout, repaired.stdout)

    def test_a_copy_that_cannot_be_written_still_lets_the_hook_answer(self) -> None:
        (self.folder / COPY_FOLDER_NAME).write_text("not a folder", encoding="utf-8")
        result = run_probe(self.through_runner, EXIT_ZERO_ARGUMENT)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["argv"][1:], [EXIT_ZERO_ARGUMENT, SECOND_ARGUMENT])

    def test_no_copy_is_written_when_python_is_told_not_to(self) -> None:
        run_probe([sys.executable, "-S", "-B", str(RUNNER), str(self.probe)], EXIT_ZERO_ARGUMENT)

        self.assertFalse(Path(importlib.util.cache_from_source(str(self.probe))).exists())

    def test_the_copy_is_checked_by_content_and_python_imports_agree_with_it(self) -> None:
        module_path = self.folder / "shared_module.py"
        importer = (
            "import importlib.util, sys\n"
            "spec = importlib.util.spec_from_file_location('shared_module', sys.argv[1])\n"
            "module = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(module)\n"
            "print(module.VALUE)\n"
        )

        module_path.write_text(MODULE_SOURCE, encoding="utf-8")
        before = module_path.stat()

        run_probe([sys.executable, "-S", str(RUNNER), str(module_path)], EXIT_ZERO_ARGUMENT)
        compiled_copy = Path(importlib.util.cache_from_source(str(module_path))).read_bytes()

        module_path.write_text(SAME_SIZE_MODULE_SOURCE, encoding="utf-8")
        os.utime(module_path, ns=(before.st_atime_ns, before.st_mtime_ns))
        imported = subprocess.run(
            [sys.executable, "-c", importer, str(module_path)],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(compiled_copy[4:8], CHECKED_HASH_FLAGS)
        self.assertEqual(imported.stdout.strip(), DENY_VALUE, imported.stderr)

    def test_a_copy_made_from_these_bytes_runs_without_compiling_the_hook(self) -> None:
        header = importlib.util.MAGIC_NUMBER + CHECKED_HASH_FLAGS + importlib.util.source_hash(self.probe.read_bytes())
        copy_only = compile(COPY_ONLY_SOURCE, str(self.probe), "exec")
        compiled = Path(importlib.util.cache_from_source(str(self.probe)))

        compiled.parent.mkdir()
        compiled.write_bytes(header + marshal.dumps(copy_only))
        result = run_probe(self.through_runner, EXIT_ZERO_ARGUMENT)

        self.assertEqual(result.stdout.strip(), COPY_ONLY_OUTPUT, result.stderr)

    def test_a_copy_made_through_another_path_is_not_reused_under_this_one(self) -> None:
        link = self.folder / "link"

        link.symlink_to(self.folder, target_is_directory=True)
        run_probe([sys.executable, "-S", str(RUNNER), str(link / PROBE_NAME)], EXIT_ZERO_ARGUMENT)
        raised = run_probe(self.through_runner, RAISE_ARGUMENT)

        self.assertIn(f'File "{self.probe}"', raised.stderr)

    def test_options_that_keep_the_script_folder_off_the_path_still_do(self) -> None:
        for option in SCRIPT_FOLDER_OFF_PATH_OPTIONS:
            with self.subTest(option=option):
                direct = run_probe([sys.executable, option, str(self.probe)], EXIT_ZERO_ARGUMENT)
                through_runner = run_probe(
                    [sys.executable, option, "-S", str(RUNNER), str(self.probe)],
                    EXIT_ZERO_ARGUMENT,
                )

                self.assertEqual(json.loads(through_runner.stdout)["path0"], json.loads(direct.stdout)["path0"])


class SettingsTest(unittest.TestCase):
    def test_settings_json_starts_every_python_hook_through_the_runner(self) -> None:
        for event, _, command in read_settings_handlers():
            if SCRIPT_MENTION.search(command):
                with self.subTest(event=event, command=command):
                    match = RUNNER_COMMAND.match(command)

                    self.assertIsNotNone(match, "start this hook with hook-runner.py as the other entries do")
                    self.assertTrue((SCRIPTS_DIRECTORY / match.group(1)).is_file() if match else False)

    def test_every_hook_loads_without_the_packages_installed_beside_python(self) -> None:
        scripts = sorted({script for _, _, script in list_runner_handlers()})
        loader = (
            "import importlib.util, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "for index, name in enumerate(sys.argv[2:]):\n"
            "    spec = importlib.util.spec_from_file_location(f'hook_{index}', f'{sys.argv[1]}/{name}')\n"
            "    module = importlib.util.module_from_spec(spec)\n"
            "    sys.modules[spec.name] = module\n"
            "    spec.loader.exec_module(module)\n"
        )
        result = subprocess.run(
            [sys.executable, "-S", "-c", loader, str(SCRIPTS_DIRECTORY), *scripts],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_codex_lines_are_those_of_the_hooks_started_directly(self) -> None:
        install = load_install()
        settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        coverage = json.loads(COVERAGE_FILE.read_text(encoding="utf-8"))
        direct_settings = make_direct_settings(settings)
        environments = [name for name in coverage["environments"] if name.startswith(CODEX_ENVIRONMENT_PREFIX)]
        made = {
            name: install.make_codex_hooks(settings, coverage, name, install.CLAUDE_HOME_COMMAND_TEXT)
            for name in environments
        }
        before = {
            name: install.make_codex_hooks(direct_settings, coverage, name, install.CLAUDE_HOME_COMMAND_TEXT)
            for name in environments
        }
        runner_lines = [hook for hooks in made.values() for hook in hooks if RUNNER.name in json.dumps(hook.group)]

        self.assertTrue(any(made.values()), "tool-coverage.json applies no Codex line to compare")
        self.assertEqual(made, before)
        self.assertEqual(runner_lines, [])

    def test_each_hook_answers_the_same_through_its_settings_command(self) -> None:
        root = Path(tempfile.mkdtemp())

        self.addCleanup(shutil.rmtree, root)

        for event, matcher, script in list_runner_handlers():
            with self.subTest(event=event, script=script):
                direct_home = make_home(root, f"direct-{event}-{script}")
                runner_home = make_home(root, f"runner-{event}-{script}")
                direct = subprocess.run(
                    [sys.executable, str(direct_home / INSTALLED_SCRIPTS_FOLDER / script)],
                    input=json.dumps(make_hook_input(event, matcher, direct_home)),
                    capture_output=True,
                    text=True,
                    check=False,
                    cwd=direct_home / WORK_FOLDER_NAME,
                    env=make_environment(direct_home),
                )
                through_runner = subprocess.run(
                    make_runner_command(script),
                    shell=True,
                    input=json.dumps(make_hook_input(event, matcher, runner_home)),
                    capture_output=True,
                    text=True,
                    check=False,
                    cwd=runner_home / WORK_FOLDER_NAME,
                    env=make_environment(runner_home),
                )

                self.assertEqual(
                    (
                        through_runner.returncode,
                        normalize(through_runner.stdout, runner_home),
                        normalize(through_runner.stderr, runner_home),
                    ),
                    (direct.returncode, normalize(direct.stdout, direct_home), normalize(direct.stderr, direct_home)),
                )


if __name__ == "__main__":
    unittest.main()
