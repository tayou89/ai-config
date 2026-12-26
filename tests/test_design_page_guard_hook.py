#!/usr/bin/env python3
"""Tests for scripts/design-page-guard-hook.py and scripts/design-review-record.py.

Each test runs the hook as Claude Code would, with the hook input on stdin, a
working folder inside a temporary Git repository that may list protected design
pages, and the Claude folder pointed at a temporary folder for the review
records, so nothing on this computer is read or written.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))

from design_pages import ProtectedFile, build_guard, collapse_spacing

HOOK_SCRIPT = REPOSITORY_ROOT / "scripts" / "design-page-guard-hook.py"
RECORD_SCRIPT = REPOSITORY_ROOT / "scripts" / "design-review-record.py"
ENCODING = "utf-8"
TAG = "Design page guard:"
PAGES_FILE = ".agent-protected-pages.json"
FILE_KEY = "AbCdEfGhIjKlMnOpQrStUv"
OTHER_FILE_KEY = "ZyXwVuTsRqPoNmLkJiHgFe"
PAGES = ("0:1", "138:166")
SESSION_ID = "0a1b2c3d-0000-4000-8000-00000000000a"
AGENT_ID = "a1b2c3d4e5f6a7b8c"
OTHER_AGENT_ID = "c8b7a6f5e4d3c2b1a"
BYPASS_MODE = "bypassPermissions"
AUTO_MODE = "auto"
REWRITE_MODES = ("default", "acceptEdits", BYPASS_MODE, "dontAsk")
CODE_TOOL = "mcp__claude_ai_Figma__use_figma"
UPLOAD_TOOL = "mcp__claude_ai_Figma__upload_assets"
IMAGE_TOOL = "mcp__claude_ai_Figma__generate_image"
VECTOR_TOOL = "mcp__claude_ai_Figma__generate_vector_illustration"
CODE_IMPORT_TOOL = "mcp__claude_ai_Figma__send_code_to_figma"
SHELL_TOOL = "Bash"
USER_CODE = "const page = await figma.getNodeByIdAsync('138:165');\nreturn page.name;"
MARKER = "design-review-record: review finished "
GIT = ("git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false")


def make_guard(pages: tuple[str, ...] = PAGES) -> str:
    return build_guard(ProtectedFile(FILE_KEY, pages, (), ()))


def make_record_command(file_key: str = FILE_KEY) -> str:
    return f"python3 ~/.claude/scripts/design-review-record.py --file-key {file_key} --packet notes/packet.md"


class DesignPageGuardHookTest(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        base = Path(self._directory.name).resolve()
        self._project = base / "project"
        self._config = base / "claude"
        self._packet = base / "notes" / "review-packet.md"

        self._project.mkdir()
        self._run_git(self._project, "init", "-q", "-b", "main")
        (self._project / "design").mkdir()
        self._packet.parent.mkdir()
        self._packet.write_text("# review\n", encoding=ENCODING)
        self._write_pages(self._project, [{"file_key": FILE_KEY, "protected_pages": list(PAGES), "rules": "rules.md"}])

    def tearDown(self) -> None:
        self._directory.cleanup()

    def test_unguarded_code_gets_the_guard_put_before_it(self) -> None:
        tool_input = {"fileKey": FILE_KEY, "code": USER_CODE, "description": "read"}

        for mode in REWRITE_MODES:
            with self.subTest(mode=mode):
                answer = (self._run_hook(CODE_TOOL, tool_input, mode) or {})["hookSpecificOutput"]
                code = answer["updatedInput"]["code"]

                self.assertEqual(code, collapse_spacing(make_guard()) + "\n" + USER_CODE)
                self.assertEqual(code.count("\n"), USER_CODE.count("\n") + 1)
                self.assertEqual(answer["updatedInput"]["description"], "read")
                self.assertNotIn("permissionDecision", answer)
                self.assertTrue(answer["additionalContext"].startswith(TAG))

    def test_auto_mode_and_unknown_modes_refuse_with_the_guard(self) -> None:
        for mode in (AUTO_MODE, "plan", None, "someNewMode"):
            with self.subTest(mode=mode):
                reason = self._read_denial(self._run_hook(CODE_TOOL, {"fileKey": FILE_KEY, "code": USER_CODE}, mode))

                self.assertTrue(reason.startswith(TAG))
                self.assertIn(collapse_spacing(make_guard()), reason)
                self.assertIn(f"--file-key {FILE_KEY}", reason)

    def test_guarded_code_passes_whatever_its_spacing(self) -> None:
        guard = make_guard().replace("\n", "\n\n    ").replace("  ", "\t")

        for mode in (AUTO_MODE, BYPASS_MODE):
            with self.subTest(mode=mode):
                self.assertIsNone(self._run_hook(CODE_TOOL, {"fileKey": FILE_KEY, "code": guard + USER_CODE}, mode))

    def test_code_that_reaches_the_raw_api_is_refused(self) -> None:
        raw = "globalThis.figma.root.children[0].name = 'x';"

        for code in (raw, make_guard() + raw):
            with self.subTest(code=code[:20]):
                reason = self._read_denial(self._run_hook(CODE_TOOL, {"fileKey": FILE_KEY, "code": code}))

                self.assertIn("may not name globalThis", reason)

    def test_a_guard_with_other_pages_is_refused_as_old(self) -> None:
        tool_input = {"fileKey": FILE_KEY, "code": make_guard(("0:1",)) + USER_CODE}
        rewrite_reason = self._read_denial(self._run_hook(CODE_TOOL, tool_input, BYPASS_MODE))
        auto_reason = self._read_denial(self._run_hook(CODE_TOOL, tool_input, AUTO_MODE))

        self.assertIn("differs from the current one", rewrite_reason)
        self.assertIn(collapse_spacing(make_guard()), auto_reason)

    def test_the_guard_names_its_record_command(self) -> None:
        self.assertIn(f"--file-key {FILE_KEY}", make_guard())
        self.assertNotIn("__RECORD_COMMAND__", make_guard())
        self.assertNotIn("__PROTECTED_PAGES__", make_guard())

    def test_files_and_tools_outside_the_list_pass(self) -> None:
        cases = (
            (CODE_TOOL, {"fileKey": OTHER_FILE_KEY, "code": USER_CODE}),
            ("mcp__other_server__use_figma", {"fileKey": FILE_KEY, "code": USER_CODE}),
            ("mcp__claude_ai_Figma__get_metadata", {"fileKey": FILE_KEY, "nodeId": "0:1"}),
        )

        for tool_name, tool_input in cases:
            with self.subTest(tool_name=tool_name):
                self.assertIsNone(self._run_hook(tool_name, tool_input))

    def test_a_project_without_a_pages_file_passes(self) -> None:
        (self._project / PAGES_FILE).unlink()
        self.assertIsNone(self._run_hook(CODE_TOOL, {"fileKey": FILE_KEY, "code": USER_CODE}))

    def test_a_worktree_made_before_the_pages_file_reads_the_original_checkouts(self) -> None:
        worktree = Path(self._directory.name).resolve() / "worktree"

        (self._project / PAGES_FILE).rename(self._project.parent / PAGES_FILE)
        self._run_git(self._project, "commit", "-q", "--allow-empty", "-m", "start")
        self._run_git(self._project, "worktree", "add", "-q", str(worktree), "-b", "task")
        (self._project.parent / PAGES_FILE).rename(self._project / PAGES_FILE)
        self._write_pages(worktree, [{"file_key": FILE_KEY, "protected_pages": ["5:5"]}])
        reason = self._read_denial(
            self._run_hook(CODE_TOOL, {"fileKey": FILE_KEY, "code": USER_CODE}, AUTO_MODE, worktree)
        )

        self.assertIn("5:5, 0:1, 138:166", reason)

    def test_a_review_recorded_by_an_agent_lifts_the_guard_for_that_agent_only(self) -> None:
        tool_input = {"fileKey": FILE_KEY, "code": USER_CODE}
        notice = self._record_review(FILE_KEY, AGENT_ID)

        self.assertIn("Recorded the finished review", notice)
        self.assertIsNone(self._run_hook(CODE_TOOL, tool_input, agent_id=AGENT_ID))
        self.assertIsNotNone(self._run_hook(CODE_TOOL, tool_input, agent_id=OTHER_AGENT_ID))
        self.assertIsNotNone(self._run_hook(CODE_TOOL, tool_input))
        self._packet.unlink()
        self.assertIsNotNone(self._run_hook(CODE_TOOL, tool_input, agent_id=AGENT_ID))

    def test_a_fork_needs_its_own_review(self) -> None:
        tool_input = {"fileKey": FILE_KEY, "code": USER_CODE}

        self._record_review(FILE_KEY, None)
        self.assertIsNone(self._run_hook(CODE_TOOL, tool_input))
        self.assertIsNotNone(self._run_hook(CODE_TOOL, tool_input, agent_id=AGENT_ID, agent_type="fork"))

    def test_a_review_of_another_file_does_not_count(self) -> None:
        self._record_review(OTHER_FILE_KEY, None)
        self.assertIsNotNone(self._run_hook(CODE_TOOL, {"fileKey": FILE_KEY, "code": USER_CODE}))

    def test_a_marker_naming_a_missing_packet_records_nothing(self) -> None:
        line = MARKER + json.dumps({"file_key": FILE_KEY, "packet": "/nowhere/packet.md"})
        output = self._run_post_hook({"stdout": line, "stderr": ""}, None) or {}

        self.assertIn("no review was recorded", output["hookSpecificOutput"]["additionalContext"])
        self.assertIsNotNone(self._run_hook(CODE_TOOL, {"fileKey": FILE_KEY, "code": USER_CODE}))

    def test_a_marker_without_its_record_run_records_nothing(self) -> None:
        line = MARKER + json.dumps({"file_key": FILE_KEY, "packet": str(self._packet)})
        cases = (
            ("cat notes/old-output.txt", {"stdout": line, "stderr": "", "interrupted": False}),
            ("grep design-review-record.py notes/log.txt", {"stdout": line, "stderr": ""}),
            ("echo " + make_record_command() + "; cat log.txt", {"stdout": line, "stderr": ""}),
            (make_record_command(OTHER_FILE_KEY) + "; cat log.txt", {"stdout": line, "stderr": ""}),
            (make_record_command(), {"stdout": line, "stderr": "", "interrupted": True}),
        )

        for command, response in cases:
            with self.subTest(command=command, response=response):
                output = self._run_post_hook(response, AGENT_ID, command) or {}
                context = output.get("hookSpecificOutput", {}).get("additionalContext", "no review was recorded")

                self.assertIn("no review was recorded", context)
                self.assertIsNotNone(self._run_hook(CODE_TOOL, {"fileKey": FILE_KEY}, agent_id=AGENT_ID))

    def test_a_record_run_with_a_joined_file_key_records_the_review(self) -> None:
        result = self._run_record(FILE_KEY, self._packet)
        command = f"python3 ~/.claude/scripts/design-review-record.py --file-key={FILE_KEY} --packet notes/packet.md"
        output = self._run_post_hook({"stdout": result.stdout, "stderr": ""}, AGENT_ID, command) or {}

        self.assertIn("Recorded the finished review", output["hookSpecificOutput"]["additionalContext"])
        self.assertIsNone(self._run_hook(CODE_TOOL, {"fileKey": FILE_KEY}, agent_id=AGENT_ID))

    def test_a_record_failure_after_a_shell_call_exits_with_an_error(self) -> None:
        line = MARKER + json.dumps({"file_key": FILE_KEY, "packet": str(self._packet)})
        hook_input = {
            "hook_event_name": "PostToolUse",
            "session_id": SESSION_ID,
            "cwd": str(self._project),
            "tool_name": SHELL_TOOL,
            "tool_input": {"command": make_record_command()},
            "tool_response": {"stdout": line, "stderr": ""},
        }

        self._config.write_text("not a folder\n", encoding=ENCODING)
        result = self._run_raw(hook_input)

        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.strip(), "")

    def test_a_marker_without_a_session_records_nothing(self) -> None:
        line = MARKER + json.dumps({"file_key": FILE_KEY, "packet": str(self._packet)})
        output = self._run_post_hook({"stdout": line, "stderr": ""}, None, session_id="") or {}

        self.assertIn("names no session", output["hookSpecificOutput"]["additionalContext"])

    def test_a_canvas_writer_naming_an_unprotected_page_and_no_node_passes(self) -> None:
        cases = (
            (UPLOAD_TOOL, {"fileKey": FILE_KEY, "currentPageId": "138:165", "count": 1}),
            (UPLOAD_TOOL, {"fileKey": FILE_KEY, "currentPageId": "138-165", "nodeIds": []}),
            (VECTOR_TOOL, {"fileKey": FILE_KEY, "currentPageId": "138:165", "prompt": "a leaf"}),
        )

        for tool_name, tool_input in cases:
            with self.subTest(tool_input=tool_input):
                self.assertIsNone(self._run_hook(tool_name, tool_input))

    def test_a_canvas_writer_without_a_safe_page_is_refused(self) -> None:
        cases = (
            (UPLOAD_TOOL, {"fileKey": FILE_KEY, "count": 1}),
            (UPLOAD_TOOL, {"fileKey": FILE_KEY, "currentPageId": "0:1", "count": 1}),
            (UPLOAD_TOOL, {"fileKey": FILE_KEY, "currentPageId": "0-1", "count": 1}),
            (UPLOAD_TOOL, {"fileKey": FILE_KEY, "currentPageId": "138:165", "nodeIds": ["1:2"]}),
            (UPLOAD_TOOL, {"fileKey": FILE_KEY, "pageId": "138:165", "count": 1}),
            (UPLOAD_TOOL, {"fileKey": FILE_KEY, "currentPageId": "page2", "count": 1}),
            (UPLOAD_TOOL, {"fileKey": FILE_KEY, "currentPageId": " 138:165 ", "count": 1}),
            (VECTOR_TOOL, {"fileKey": FILE_KEY, "pageId": "138:165", "prompt": "a leaf"}),
            (IMAGE_TOOL, {"fileKey": FILE_KEY, "prompt": "a dish"}),
            (IMAGE_TOOL, {"fileKey": FILE_KEY, "prompt": "a dish", "pageId": "138:165", "currentPageId": "138:165"}),
            (CODE_IMPORT_TOOL, {"fileKey": FILE_KEY, "upload": True}),
            (CODE_IMPORT_TOOL, {"fileKey": FILE_KEY, "pageId": "138:165", "upload": True}),
            (CODE_IMPORT_TOOL, {"fileKey": FILE_KEY, "currentPageId": "138:165", "upload": True}),
            (CODE_IMPORT_TOOL, {"fileKey": FILE_KEY, "pageId": "138:165", "repairFrom": "9:9"}),
        )

        for tool_name, tool_input in cases:
            with self.subTest(tool_name=tool_name, tool_input=tool_input):
                self.assertIn(TAG, self._read_denial(self._run_hook(tool_name, tool_input)))

    def test_an_unreadable_pages_file_or_input_refuses_the_call(self) -> None:
        cases = (
            [{"file_key": FILE_KEY, "protected_pages": []}],
            [{"file_key": FILE_KEY, "protected_pages": ["0:1"], "pagez": []}],
            [{"file_key": "short", "protected_pages": ["0:1"]}],
        )

        for files in cases:
            with self.subTest(files=files):
                self._write_pages(self._project, files)
                self.assertIn("could not check", self._read_denial(self._run_hook(CODE_TOOL, {"fileKey": FILE_KEY})))
        for cwd in ("", "design", str(self._project / "removed-worktree")):
            with self.subTest(cwd=cwd):
                reason = self._read_denial(self._run_hook(CODE_TOOL, {"fileKey": FILE_KEY}, cwd=cwd))

                self.assertIn("could not check", reason)

    def test_a_pages_entry_that_is_not_a_file_refuses_the_call(self) -> None:
        pages_file = self._project / PAGES_FILE
        tool_input = {"fileKey": FILE_KEY}

        pages_file.unlink()
        pages_file.mkdir()
        self.assertIn("could not check", self._read_denial(self._run_hook(CODE_TOOL, tool_input)))
        pages_file.rmdir()
        pages_file.symlink_to(self._project / "missing.json")
        self.assertIn("could not check", self._read_denial(self._run_hook(CODE_TOOL, tool_input)))

    def test_a_damaged_worktree_refuses_the_call(self) -> None:
        worktree = Path(self._directory.name).resolve() / "worktree"

        self._run_git(self._project, "commit", "-q", "--allow-empty", "-m", "start")
        self._run_git(self._project, "worktree", "add", "-q", str(worktree), "-b", "task")
        (worktree / ".git").write_text("gitdir: /nowhere/at/all\n", encoding=ENCODING)
        self.assertIn(
            "could not check", self._read_denial(self._run_hook(CODE_TOOL, {"fileKey": FILE_KEY}, cwd=worktree))
        )

    def test_a_folder_below_the_repository_top_reads_its_pages_file(self) -> None:
        tool_input = {"fileKey": FILE_KEY, "code": USER_CODE}

        self.assertTrue(self._read_denial(self._run_hook(CODE_TOOL, tool_input, AUTO_MODE, self._project / "design")))

    def test_the_record_tool_refuses_what_it_cannot_record(self) -> None:
        for file_key, packet in (("short", self._packet), (FILE_KEY, self._packet.with_name("missing.md"))):
            with self.subTest(file_key=file_key, packet=packet):
                result = self._run_record(file_key, packet)

                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr.startswith("design-review-record: "))

    def _record_review(self, file_key: str, agent_id: str | None) -> str:
        result = self._run_record(file_key, self._packet)
        response = {"stdout": result.stdout, "stderr": "", "interrupted": False}
        output = self._run_post_hook(response, agent_id, make_record_command(file_key)) or {}

        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.stdout.startswith(MARKER))
        return str(output["hookSpecificOutput"]["additionalContext"])

    def _write_pages(self, folder: Path, files: list[dict[str, Any]]) -> None:
        (folder / PAGES_FILE).write_text(json.dumps({"files": files}), encoding=ENCODING)

    def _run_hook(
        self,
        tool_name: str,
        tool_input: dict[str, Any],
        mode: str | None = BYPASS_MODE,
        cwd: Path | str | None = None,
        agent_id: str | None = None,
        agent_type: str | None = None,
    ) -> dict[str, Any] | None:
        hook_input = {
            "hook_event_name": "PreToolUse",
            "session_id": SESSION_ID,
            "cwd": str(self._project if cwd is None else cwd),
            "permission_mode": mode,
            "agent_id": agent_id,
            "agent_type": agent_type,
            "tool_name": tool_name,
            "tool_input": tool_input,
        }

        return self._run(hook_input)

    def _run_post_hook(
        self,
        response: dict[str, Any],
        agent_id: str | None,
        command: str | None = None,
        session_id: str = SESSION_ID,
    ) -> dict[str, Any] | None:
        hook_input = {
            "hook_event_name": "PostToolUse",
            "session_id": session_id,
            "cwd": str(self._project),
            "agent_id": agent_id,
            "tool_name": SHELL_TOOL,
            "tool_input": {"command": command or make_record_command()},
            "tool_response": response,
        }

        return self._run(hook_input)

    def _run(self, hook_input: dict[str, Any]) -> dict[str, Any] | None:
        result = self._run_raw(hook_input)
        text = result.stdout.strip()

        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(text) if text else None

    def _run_raw(self, hook_input: dict[str, Any]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=json.dumps(hook_input),
            capture_output=True,
            text=True,
            env=self._make_environment(),
            check=False,
        )

    def _run_record(self, file_key: str, packet: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(RECORD_SCRIPT), "--file-key", file_key, "--packet", str(packet)],
            capture_output=True,
            text=True,
            env=self._make_environment(),
            check=False,
        )

    def _make_environment(self) -> dict[str, str]:
        environment = {key: value for key, value in os.environ.items() if not key.startswith(("CLAUDE", "GIT_"))}

        environment["CLAUDE_CONFIG_DIR"] = str(self._config)
        return environment

    def _run_git(self, folder: Path, *arguments: str) -> None:
        subprocess.run([*GIT, *arguments], cwd=folder, env=self._make_environment(), check=True, capture_output=True)

    @staticmethod
    def _read_denial(output: dict[str, Any] | None) -> str:
        decision = (output or {}).get("hookSpecificOutput", {})

        return str(decision.get("permissionDecisionReason", "")) if decision.get("permissionDecision") == "deny" else ""


if __name__ == "__main__":
    unittest.main()
