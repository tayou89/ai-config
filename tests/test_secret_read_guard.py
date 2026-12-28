"""Tests for secret-read-guard-hook.py run as Claude Code runs it: refusals before a call, masking after it, and the
settings entries that wire it in. Every secret here is a fake value built at run time."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from secret_fakes import FAKE, make_fake
from workflow_world import SCRIPTS_DIRECTORY, load_script

guard = load_script("secret-read-guard-hook")

SCRIPT = SCRIPTS_DIRECTORY / "secret-read-guard-hook.py"
SETTINGS_FILE = SCRIPTS_DIRECTORY.parent / "settings.json"
SCRIPT_NAME = SCRIPT.name
SCRIPT_PATTERN = re.compile(r'scripts/([a-z_-]+\.py)"')
REPLACING_KEYS = ("updatedToolOutput", "updatedMCPToolOutput")
PRE_TOOL_USE = "PreToolUse"
PRE_SKILL_SHELL_COMMAND = "PreSkillShellCommand"
DENY = "deny"
POST_TOOL_USE = "PostToolUse"
OUTPUT_KEY = "hookSpecificOutput"
ENCODING = "utf-8"
MASK_START = "<masked secret: "
MARK = f"{MASK_START}24 chars, sha256 85cd7776>"
FAILURE_NOTICE = "[hidden: the secret masking hook failed on this result]"
GUARDED_TOOLS = ("Read", "Grep", "Bash", "Monitor", "Edit", "Write", "NotebookEdit", "LSP", "mcp__docs__read")
TOKEN = f"ghp_{make_fake(36, 5)}"
_EMPTY_CONFIG = tempfile.TemporaryDirectory()
_EMPTY_CONFIG_PATCH = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": _EMPTY_CONFIG.name})


def setUpModule() -> None:
    """Calls made in this process read an empty settings folder, so this computer's deny rules change none."""
    _EMPTY_CONFIG_PATCH.start()


def tearDownModule() -> None:
    _EMPTY_CONFIG_PATCH.stop()
    _EMPTY_CONFIG.cleanup()


class GuardRunTest(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.home = Path(os.path.realpath(self._directory.name))
        self.work = self.home / "work"
        self.reader = self.home / ".claude" / "scripts" / "masked-read.py"
        self.reader.parent.mkdir(parents=True)
        self.work.mkdir()
        self.reader.write_text("", encoding=ENCODING)
        (self.work / ".env").write_text(f"API_KEY={FAKE}\n", encoding=ENCODING)
        (self.work / "config.json").write_text(json.dumps({"authToken": FAKE}), encoding=ENCODING)
        (self.work / "notes.txt").write_text("plain words", encoding=ENCODING)
        (self.home / ".gnupg" / "private-keys-v1.d").mkdir(parents=True)

    def tearDown(self) -> None:
        self._directory.cleanup()

    def run_hook(self, hook_input: dict[str, Any]) -> tuple[int, dict[str, Any] | None, str]:
        environment = {"PATH": os.environ.get("PATH", ""), "HOME": str(self.home)}
        result = subprocess.run(
            [sys.executable, str(SCRIPT)],
            input=json.dumps({"cwd": str(self.work), **hook_input}),
            capture_output=True,
            text=True,
            env=environment,
            cwd=self.work,
            check=False,
        )

        return result.returncode, json.loads(result.stdout) if result.stdout else None, result.stderr

    def judge(self, tool_name: str, tool_input: dict[str, Any]) -> str | None:
        hook_input = {"hook_event_name": PRE_TOOL_USE, "tool_name": tool_name, "tool_input": tool_input}
        code, output, stderr = self.run_hook(hook_input)

        self.assertEqual(code, 0, stderr)
        self.assertNotIn(FAKE, json.dumps(output))
        return output[OUTPUT_KEY]["permissionDecision"] if output else None

    def test_refuses_reads_that_would_show_a_secret(self) -> None:
        env_file = str(self.work / ".env")
        cases = [
            ("Read", {"file_path": env_file}),
            ("Edit", {"file_path": str(self.work / "config.json"), "old_string": "a", "new_string": "b"}),
            ("Write", {"file_path": env_file, "content": "API_KEY=other"}),
            ("NotebookEdit", {"notebook_path": env_file, "new_source": "x"}),
            ("LSP", {"operation": "hover", "filePath": env_file, "line": 1, "character": 1}),
            ("Grep", {"pattern": "key", "path": str(self.home / ".gnupg" / "private-keys-v1.d")}),
            ("Bash", {"command": "cat .env"}),
            ("Monitor", {"command": "tail -f config.json"}),
            ("mcp__files__upload", {"file": f"file://{self.work}/config.json"}),
        ]

        for tool_name, tool_input in cases:
            with self.subTest(tool=tool_name):
                self.assertEqual(self.judge(tool_name, tool_input), "deny")

    def test_refuses_reads_of_a_folder_this_computer_denies(self) -> None:
        values = self.home / ".config" / "app-server" / "values.txt"
        public_key = values.with_suffix(".pub")
        settings = {"permissions": {"deny": ["Read(~/.config/app-server/**)"]}}
        cases = [
            ("Read", {"file_path": str(values)}),
            ("Bash", {"command": f"cat {values}"}),
            ("Bash", {"command": "cat ~/.config/app-server/values.txt"}),
            ("Bash", {"command": f"python3 -c 'print(open(\"{values}\").read())'"}),
            ("Bash", {"command": f"python3 -c 'print(open(\"{public_key}\").read())'"}),
            ("Grep", {"pattern": "word", "path": str(self.home / ".config")}),
        ]

        values.parent.mkdir(parents=True)
        values.write_text("plain words", encoding=ENCODING)
        public_key.write_text("plain words", encoding=ENCODING)
        (self.home / ".claude" / "settings.json").write_text(json.dumps(settings), encoding=ENCODING)
        for tool_name, tool_input in cases:
            with self.subTest(input=tool_input):
                self.assertEqual(self.judge(tool_name, tool_input), "deny")
        self.assertIsNone(self.judge("Bash", {"command": f"ls {values.parent}"}))

    def test_passes_size_counts_over_hidden_folders(self) -> None:
        """Sizes and file counts over a hidden folder's matches show no file (2026-12-17, the move to the new computer),
        while a loop that prints each match still shows them."""
        count = (
            'ssh laptop \'cd ~ && for d in .gemini .gemini/* .ssh; do [ -d "$d" ] && '
            'echo "$(du -sk "$d" | cut -f1) $(find "$d" -type f | wc -l) $d"; done\''
        )
        show = "ssh laptop 'for d in .gemini/*; do cat \"$d\"; done'"

        self.assertIsNone(self.judge("Bash", {"command": count}))
        self.assertEqual(self.judge("Bash", {"command": show}), "deny")

    def test_refuses_commands_nested_past_its_reading(self) -> None:
        """Commands nested more than three levels deep are not read, so a read there is refused rather than passed
        unseen, while two levels are read (review of plan v1, 2026-12-17)."""
        nested = [
            'for d in .e*; do echo "$d"; done | ssh h1 "ssh h2 \'ssh h3 \\"ssh h4 xargs cat\\"\'"',
            'ssh h1 "ssh h2 \'ssh h3 \\"ssh h4 cat notes.txt\\"\'"',
        ]

        for command in nested:
            with self.subTest(command=command):
                self.assertEqual(self.judge("Bash", {"command": command}), "deny")
        self.assertIsNone(self.judge("Bash", {"command": 'ssh h1 "ssh h2 ls"'}))

    def test_a_nesting_refusal_says_it_was_not_read(self) -> None:
        """A refusal for depth alone says the guard did not read the inner command, not that it shows a secret, and
        names where the depth counts (review of the code, 2026-12-17)."""
        hook_input = {
            "hook_event_name": PRE_TOOL_USE,
            "tool_name": "Bash",
            "tool_input": {"command": 'ssh h1 "ssh h2 \'ssh h3 \\"ssh h4 cat notes.txt\\"\'"'},
        }
        code, output, stderr = self.run_hook(hook_input)
        reason = output[OUTPUT_KEY]["permissionDecisionReason"] if output else ""

        self.assertEqual(code, 0, stderr)
        self.assertIn("holds commands it does not read", reason)
        self.assertIn("ssh and package runners", reason)
        self.assertNotIn("would show a secret", reason)

    def test_refuses_a_skill_load_command_that_would_show_a_secret(self) -> None:
        hook_input = {
            "hook_event_name": PRE_SKILL_SHELL_COMMAND,
            "tool_name": "Bash",
            "tool_input": {"command": "cat .env"},
        }
        code, output, stderr = self.run_hook(hook_input)

        self.assertEqual(code, 0, stderr)
        self.assertEqual(output[OUTPUT_KEY]["permissionDecision"] if output else None, DENY)

    def test_refuses_tool_paths_given_relative_through_home_or_as_file_addresses(self) -> None:
        cases = [{"path": ".env"}, {"file": "$HOME/work/.env"}, {"uri": f"file://{self.work}/.env"}]

        for tool_input in cases:
            with self.subTest(tool_input=tool_input):
                self.assertEqual(self.judge("mcp__docs__read", tool_input), DENY)

    def test_a_grep_that_prints_lines_reads_every_file_under_its_folder(self) -> None:
        """The Grep tool's content mode shows the lines it finds in every file under the folder, hidden ones
        included; the modes that print names or counts show none (follow-up of 2026-12-17)."""
        clean = self.work / "clean"
        clean.mkdir()
        (clean / "notes.txt").write_text("plain words", encoding=ENCODING)
        refused = [
            {"pattern": "KEY", "output_mode": "content"},
            {"pattern": "KEY", "path": str(self.work), "output_mode": "content"},
            {"pattern": "KEY", "output_mode": "content", "glob": ".env"},
            {"pattern": "KEY", "output_mode": "content", "type": "py"},
            {"pattern": "KEY", "output_mode": "later-mode"},
            {"pattern": "KEY", "output_mode": "content", "glob": "*.txt .env"},
            {"pattern": "KEY", "output_mode": "content", "glob": "*.txt,.env"},
            {"pattern": "KEY", "output_mode": "content", "glob": "!*.md"},
            {"pattern": "KEY", "output_mode": "content", "glob": "!notes.txt"},
        ]
        passed = [
            {"pattern": "KEY"},
            {"pattern": "KEY", "output_mode": "files_with_matches"},
            {"pattern": "KEY", "output_mode": "count"},
            {"pattern": "KEY", "output_mode": "content", "glob": "*.txt"},
            {"pattern": "KEY", "output_mode": "content", "glob": "*.{txt,md}"},
            {"pattern": "KEY", "path": str(clean), "output_mode": "content"},
            {"pattern": "KEY", "path": str(self.work / "notes.txt"), "output_mode": "content"},
        ]

        for tool_input in refused:
            with self.subTest(tool_input=tool_input):
                self.assertEqual(self.judge("Grep", tool_input), DENY)
        for tool_input in passed:
            with self.subTest(tool_input=tool_input):
                self.assertIsNone(self.judge("Grep", tool_input))

    def test_a_grep_skips_version_control_folders_unless_its_glob_keeps_them(self) -> None:
        """The Grep tool leaves out `.git` and its kin before the call's own globs, so `*` reads them again (checked
        with the Grep tool on this Mac, 2026-12-29)."""
        clean = self.work / "clean"
        (clean / ".git").mkdir(parents=True)
        (clean / ".git" / "id_rsa").write_text("plain words", encoding=ENCODING)

        self.assertIsNone(self.judge("Grep", {"pattern": "KEY", "path": str(clean), "output_mode": "content"}))
        self.assertEqual(
            self.judge("Grep", {"pattern": "KEY", "path": str(clean), "output_mode": "content", "glob": "*"}),
            DENY,
        )

    def test_passes_other_calls_without_an_answer(self) -> None:
        cases = [
            ("Read", {"file_path": str(self.work / "notes.txt")}),
            ("Write", {"file_path": str(self.work / "new.env"), "content": "API_KEY=new"}),
            ("Grep", {"pattern": "key", "path": str(self.home)}),
            ("Bash", {"command": "docker run --env-file .env image"}),
            ("Bash", {"command": f"python3 {self.reader} .env"}),
            ("Glob", {"pattern": "**/.env"}),
            ("mcp__files__upload", {"file": str(self.work / "notes.txt")}),
        ]

        for tool_name, tool_input in cases:
            with self.subTest(tool=tool_name, tool_input=tool_input):
                self.assertIsNone(self.judge(tool_name, tool_input))

    def test_refuses_writes_that_would_add_masking_marks(self) -> None:
        source = self.work / "source.py"
        notebook = self.work / "notes.ipynb"
        cases = [
            ("Write", {"file_path": str(source), "content": f"PATTERN = {MARK}\n"}),
            ("Write", {"file_path": str(self.work / "new.py"), "content": f"PATTERN = {MARK}\n"}),
            ("Write", {"file_path": str(source), "content": FAILURE_NOTICE}),
            ("Edit", {"file_path": str(source), "old_string": "PATTERN = 1", "new_string": f"PATTERN = {MARK}"}),
            ("NotebookEdit", {"notebook_path": str(notebook), "new_source": MARK}),
            ("Bash", {"command": f"cat > source.py <<'EOF'\nPATTERN = {MARK}\nEOF"}),
            ("Bash", {"command": f"printf '%s\\n' 'PATTERN = {MARK}' > source.py"}),
            ("Bash", {"command": f"echo '{MARK}' | tee source.py"}),
            ("apply_patch", {"command": f"*** Begin Patch\n*** Add File: new.py\n+PATTERN = {MARK}\n*** End Patch"}),
            (
                "apply_patch",
                {
                    "command": f"*** Begin Patch\n*** Update File: source.py\n-PATTERN = 1\n+PATTERN = {MARK}\n*** End Patch"
                },
            ),
            (
                "Bash",
                {"command": f"apply_patch <<'EOF'\n*** Begin Patch\n*** Add File: new.py\n+{MARK}\n*** End Patch\nEOF"},
            ),
            (
                "Bash",
                {
                    "command": f"cd sub && apply_patch <<'EOF'\n*** Begin Patch\n*** Add File: n.py\n+{MARK}\n*** End Patch\nEOF"
                },
            ),
        ]

        source.write_text("PATTERN = 1\n", encoding=ENCODING)
        notebook.write_text("{}", encoding=ENCODING)
        for tool_name, tool_input in cases:
            with self.subTest(tool=tool_name, tool_input=tool_input):
                self.assertEqual(self.judge(tool_name, tool_input), DENY)

    def test_passes_writes_that_keep_the_marks_a_file_holds(self) -> None:
        source = self.work / "source.py"
        kept = f"PATTERN = {MARK}"
        cases = [
            ("Write", {"file_path": str(source), "content": f"{kept}\nOTHER = 2\n"}),
            ("Write", {"file_path": str(source), "content": "PATTERN = 2\n"}),
            ("Edit", {"file_path": str(source), "old_string": kept, "new_string": f"{kept}  # kept"}),
            ("Bash", {"command": f"grep -n '{MARK}' notes.txt > hits.txt"}),
            ("Bash", {"command": f"echo '{MARK}'"}),
            (
                "apply_patch",
                {"command": f"*** Begin Patch\n*** Update File: source.py\n {kept}\n+OTHER = 2\n*** End Patch"},
            ),
            ("apply_patch", {"command": f"*** Begin Patch\n*** Add File: source.py\n+{kept}\n*** End Patch"}),
            ("apply_patch", {"command": "*** Begin Patch\n*** Delete File: source.py\n*** End Patch"}),
            (
                "apply_patch",
                {
                    "command": f"*** Begin Patch\n*** Update File: source.py\n*** Move to: moved.py\n {kept}\n*** End Patch"
                },
            ),
        ]

        source.write_text(f"{kept}\n", encoding=ENCODING)
        for tool_name, tool_input in cases:
            with self.subTest(tool=tool_name, tool_input=tool_input):
                self.assertIsNone(self.judge(tool_name, tool_input))

    def test_a_patch_in_a_folder_only_the_run_decides_is_not_judged_by_the_hook_s_own_folder(self) -> None:
        """The hook runs in the session's folder, whose source.py keeps the mark; after `cd "$UNSET"` the patch may
        replace another source.py that holds none (review of the code, 2026-12-01)."""
        kept = f"PATTERN = {MARK}"
        patch = f"*** Begin Patch\n*** Add File: source.py\n+{kept}\n*** End Patch"
        command = f"cd \"$SECRET_TEST_UNSET_FOLDER\"; apply_patch '{patch}'"

        (self.work / "source.py").write_text(f"{kept}\n", encoding=ENCODING)
        self.assertEqual(self.judge("Bash", {"command": command}), DENY)

    def test_the_mark_refusal_names_the_file_and_the_safe_edit(self) -> None:
        tool_input = {"file_path": str(self.work / "new.py"), "content": MARK}
        hook_input = {"hook_event_name": PRE_TOOL_USE, "tool_name": "Write", "tool_input": tool_input}
        code, output, _stderr = self.run_hook(hook_input)
        reason = output[OUTPUT_KEY]["permissionDecisionReason"] if output else ""

        self.assertEqual(code, 0)
        self.assertIn("new.py would get 1 masking mark(s)", reason)
        self.assertIn("edit() in a script", reason)

    def test_a_patch_s_mark_refusal_names_the_file_it_leaves_written(self) -> None:
        patch = (
            f"*** Begin Patch\n*** Update File: notes.txt\n*** Move to: moved.txt\n-plain words\n+{MARK}\n*** End Patch"
        )
        hook_input = {"hook_event_name": PRE_TOOL_USE, "tool_name": "apply_patch", "tool_input": {"command": patch}}
        code, output, _stderr = self.run_hook(hook_input)
        reason = output[OUTPUT_KEY]["permissionDecisionReason"] if output else ""

        self.assertEqual(code, 0)
        self.assertIn(f"{self.work / 'moved.txt'} would get 1 masking mark(s)", reason)

    def test_a_line_that_runs_a_credential_file_gets_the_parser_reason(self) -> None:
        tool_input = {"command": "source .env && node app.js"}
        hook_input = {"hook_event_name": PRE_TOOL_USE, "tool_name": "Bash", "tool_input": tool_input}
        code, output, _stderr = self.run_hook(hook_input)
        reason = output[OUTPUT_KEY]["permissionDecisionReason"] if output else ""

        self.assertEqual(code, 0)
        self.assertEqual(output[OUTPUT_KEY]["permissionDecision"] if output else None, DENY)
        self.assertIn("--env-file", reason)
        self.assertNotIn("could not finish judging", reason)
        self.assertNotIn(FAKE, reason)

    def test_the_refusal_names_the_file_and_the_masked_reader(self) -> None:
        tool_input = {"file_path": str(self.work / ".env")}
        hook_input = {"hook_event_name": PRE_TOOL_USE, "tool_name": "Read", "tool_input": tool_input}
        code, output, _stderr = self.run_hook(hook_input)
        reason = output[OUTPUT_KEY]["permissionDecisionReason"] if output else ""

        self.assertEqual(code, 0)
        self.assertIn(".env is a credential file by its name", reason)
        self.assertIn("masked-read.py", reason)

    def test_masks_a_result_and_keeps_its_shape(self) -> None:
        response = {"stdout": f"pushed with {TOKEN}\nok", "stderr": "", "interrupted": False, "isImage": False}
        hook_input = {
            "hook_event_name": POST_TOOL_USE,
            "tool_name": "Bash",
            "tool_input": {"command": "git push"},
            "tool_response": response,
        }
        code, output, _stderr = self.run_hook(hook_input)
        payload = output[OUTPUT_KEY] if output else {}
        masked = payload.get("updatedToolOutput", {})

        self.assertEqual(code, 0)
        self.assertEqual(payload.get("hookEventName"), POST_TOOL_USE)
        self.assertEqual(set(masked), set(response))
        self.assertEqual((masked["interrupted"], masked["isImage"]), (False, False))
        self.assertNotIn(TOKEN, json.dumps(output))
        self.assertTrue(masked["stdout"].startswith(f"pushed with {MASK_START}"))

    def test_a_clean_result_gets_no_answer(self) -> None:
        hook_input = {
            "hook_event_name": POST_TOOL_USE,
            "tool_name": "Bash",
            "tool_input": {"command": "echo"},
            "tool_response": {"stdout": "hello", "stderr": ""},
        }
        code, output, _stderr = self.run_hook(hook_input)

        self.assertEqual((code, output), (0, None))

    def test_a_settings_file_read_whole_masks_its_secret_fields(self) -> None:
        text = 'password = "hunter2"\n'
        read = {"type": "text", "file": {"filePath": str(self.work / "app.toml"), "content": text, "numLines": 1}}

        self.assertIn(MASK_START, json.dumps(self.mask("Read", {"file_path": str(self.work / "app.toml")}, read)))
        self.assertIsNone(self.mask("Bash", {"command": "cat notes.py"}, {"stdout": text, "stderr": ""}))

    def mask(self, tool_name: str, tool_input: dict[str, Any], response: Any) -> dict[str, Any] | None:
        hook_input = {
            "hook_event_name": POST_TOOL_USE,
            "tool_name": tool_name,
            "tool_input": tool_input,
            "tool_response": response,
        }

        with mock.patch.object(guard, "list_known_values", return_value=frozenset()):
            return guard.make_output(hook_input)


class MaskingFailureTest(unittest.TestCase):
    def test_a_masking_error_hides_every_text_field(self) -> None:
        response = {"stdout": f"value {FAKE}", "stderr": "", "interrupted": False}
        hook_input = {
            "hook_event_name": POST_TOOL_USE,
            "tool_name": "Bash",
            "tool_input": {"command": "x"},
            "tool_response": response,
        }

        broken = mock.patch.object(guard, "mask_tool_response", side_effect=RuntimeError("broken on purpose"))
        no_stores = mock.patch.object(guard, "list_known_values", return_value=frozenset())

        with broken, no_stores, contextlib.redirect_stderr(io.StringIO()) as stderr:
            output = guard.make_output(hook_input)
        hidden = output[OUTPUT_KEY]["updatedToolOutput"] if output else {}

        self.assertEqual(hidden["interrupted"], False)
        self.assertNotIn(FAKE, json.dumps(hidden))
        self.assertIn("masking hook failed", hidden["stdout"])
        self.assertEqual(stderr.getvalue().strip(), "secret-read-guard-hook: RuntimeError")


class SettingsContractTest(unittest.TestCase):
    def setUp(self) -> None:
        self.hooks = json.loads(SETTINGS_FILE.read_text(encoding=ENCODING))["hooks"]

    def test_only_this_hook_replaces_tool_results(self) -> None:
        """Claude Code keeps only one replaced result, so a second hook that replaces results could undo the masking."""
        scripts = {
            match.group(1)
            for entries in self.hooks.values()
            for entry in entries
            for hook in entry["hooks"]
            for match in SCRIPT_PATTERN.finditer(hook["command"])
        }
        replacing = {
            name
            for name in scripts
            if any(key in (SCRIPTS_DIRECTORY / name).read_text(encoding=ENCODING) for key in REPLACING_KEYS)
        }

        self.assertEqual(replacing, {SCRIPT_NAME})

    def test_entries_cover_every_reading_tool_and_every_result(self) -> None:
        before = [entry for entry in self.hooks[PRE_TOOL_USE] if SCRIPT_NAME in json.dumps(entry)]
        after = [entry for entry in self.hooks[POST_TOOL_USE] if SCRIPT_NAME in json.dumps(entry)]

        self.assertEqual(len(before), 1)
        for tool_name in GUARDED_TOOLS:
            with self.subTest(tool=tool_name):
                self.assertTrue(re.fullmatch(before[0]["matcher"], tool_name))
        self.assertEqual([entry["matcher"] for entry in after], ["*"])
        self.assertIs(self.hooks[POST_TOOL_USE][0], after[0])


if __name__ == "__main__":
    unittest.main()
