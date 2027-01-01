"""Tests for vault-weekly.py: one weekly check in a worktree of a real repository, brought in, pushed, and cleaned up,
and every way it stops reported once in the results file and on the bulletin."""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest import mock

from workflow_world import load_script

vault_weekly = load_script("vault-weekly")

FAKE_CLAUDE = f"""#!{sys.executable}
import json, os, subprocess, sys, time
from pathlib import Path

control = Path(os.environ["FAKE_CONTROL"])
mode = (control / "claude-mode").read_text().strip()
(control / "claude-arguments.json").write_text(json.dumps(sys.argv[1:]))
(control / "claude-pid").write_text(str(os.getpid()))
if mode.startswith("commit"):
    Path("weekly-note.md").write_text("점검\\n")
    Path("tool_helper.py").write_text("VALUE = 1\\n")
    subprocess.run(["git", "add", "weekly-note.md", "tool_helper.py"], check=True)
    subprocess.run(["git", "commit", "--quiet", "-m", "Weekly check"], check=True)
    subprocess.run([sys.executable, "-c", "import tool_helper"], check=True)
    (control / "pycache-prefix").write_text(os.environ.get("PYTHONPYCACHEPREFIX", ""))
if mode == "commit-cache":
    Path("__pycache__").mkdir()
    Path("__pycache__/note.cpython-312.pyc").write_bytes(b"cache")
elif mode == "commit-child":
    (control / "child-pid").write_text(str(subprocess.Popen(["/bin/sleep", "30"]).pid))
elif mode == "commit-detached":
    subprocess.Popen(["/bin/sleep", "2"], start_new_session=True)
elif mode == "dirty":
    Path("half.md").write_text("반쯤\\n")
elif mode == "sleep":
    time.sleep(60)
sys.exit(3 if mode == "commit-fail" else 0)
"""
FAKE_UV = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path

control = Path(os.environ["FAKE_CONTROL"])
(control / "uv-arguments.json").write_text(json.dumps(sys.argv[1:]))
sys.exit(int((control / "uv-exit").read_text()))
"""
INSTRUCTIONS = "---\nname: second-brain-weekly\ndescription: test\n---\n\n이번 주 점검을 하세요.\n"
CLEANUP_COMMANDS = ("env", "lsof", "ps")
DIRECT_WORKFLOW = {"mode": "direct", "base": "main"}


class VaultWeeklyTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self._root = Path(directory.name).resolve()
        self._control = self._root / "control"
        self._vault = self._root / "vault"
        self._origin = self._root / "origin.git"
        self._worktree = self._root / "worktree"
        self._state = self._root / "state"
        self._results = self._root / "weekly-results.md"
        self._bulletin = self._root / "bulletin.md"
        instructions = self._root / "SKILL.md"
        git_config = self._root / "gitconfig"
        fake_bin = self._root / "bin"
        real_bin = self._root / "real-bin"
        environment = {
            "FAKE_CONTROL": str(self._control),
            "GIT_CONFIG_GLOBAL": str(git_config),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
            "PATH": f"{fake_bin}{os.pathsep}{real_bin}",
        }

        self.addCleanup(directory.cleanup)
        for folder in (self._control, fake_bin, real_bin):
            folder.mkdir()
        for command in ("git", *CLEANUP_COMMANDS):
            found = shlex.quote(shutil.which(command) or command)

            self._write_command(real_bin / command, f'#!/bin/sh\nexec {found} "$@"\n')
        git_config.write_text("[init]\n\tdefaultBranch = main\n", encoding="utf-8")
        instructions.write_text(INSTRUCTIONS, encoding="utf-8")
        self._write_command(fake_bin / "claude", FAKE_CLAUDE)
        self._write_command(fake_bin / "uv", FAKE_UV)
        self._write_command(fake_bin / "gh", "#!/bin/sh\n")
        self._set_claude("commit")
        (self._control / "uv-exit").write_text("0", encoding="utf-8")
        for patch in (
            mock.patch.dict(os.environ, environment),
            mock.patch.object(vault_weekly, "_VAULT_DIRECTORY", self._vault),
            mock.patch.object(vault_weekly, "_WORKTREE_DIRECTORY", self._worktree),
            mock.patch.object(vault_weekly, "_STATE_DIRECTORY", self._state),
            mock.patch.object(vault_weekly, "_INSTRUCTIONS_FILE", instructions),
            mock.patch.object(vault_weekly, "_RESULTS_FILE", self._results),
            mock.patch.object(vault_weekly, "_BULLETIN_FILE", self._bulletin),
            mock.patch.object(vault_weekly, "_MERGE_RETRY_SECONDS", 0),
            mock.patch.object(vault_weekly, "_STOP_GRACE_SECONDS", 1),
            mock.patch.object(vault_weekly, "_CLEANUP_RETRY_SECONDS", 0),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self._git(self._root, "init", "--quiet", "--bare", str(self._origin))
        self._git(self._root, "clone", "--quiet", str(self._origin), str(self._vault))
        (self._vault / "README.md").write_text("보관함\n", encoding="utf-8")
        (self._vault / ".gitignore").write_text(".vault-lock/\n__pycache__/\n", encoding="utf-8")
        (self._vault / ".agent-workflow.json").write_text(json.dumps(DIRECT_WORKFLOW), encoding="utf-8")
        self._git(self._vault, "add", "README.md", ".gitignore", ".agent-workflow.json")
        self._git(self._vault, "commit", "--quiet", "-m", "Start")
        self._git(self._vault, "push", "--quiet", "origin", "main")

    def test_a_run_brings_the_work_in_pushes_it_and_cleans_up(self) -> None:
        self.assertEqual(self._run(), 0)
        arguments = json.loads((self._control / "claude-arguments.json").read_text(encoding="utf-8"))
        session = arguments[arguments.index("--session-id") + 1]
        end_check = json.loads((self._control / "uv-arguments.json").read_text(encoding="utf-8"))

        self.assertTrue(arguments[1].startswith('<scheduled-task name="second-brain-weekly">\n이번 주 점검을 하세요.'))
        self.assertIn(str(vault_weekly._INSTRUCTIONS_FILE), arguments[arguments.index("--append-system-prompt") + 1])
        self.assertEqual(end_check[-3:], ["is-closed", "--run", session[:8]])
        self.assertIn("Weekly check", self._git(self._origin, "log", "--format=%s", "main"))
        self.assertFalse(self._worktree.exists())
        self.assertEqual(self._git(self._vault, "branch", "--list", "weekly-run"), "")
        self.assertFalse((self._vault / ".vault-lock").exists())
        self.assertFalse((self._state / "running.json").exists())
        self.assertFalse(self._results.exists())

    def test_the_cleanup_tool_removes_the_worktree_and_keeps_a_restore_list(self) -> None:
        self.assertEqual(self._run(), 0)
        restore_lists = list((self._vault / ".git" / "branch-sweep").glob("*.txt"))

        self.assertFalse(self._worktree.exists())
        self.assertEqual(len(restore_lists), 1)
        self.assertIn("local weekly-run ", restore_lists[0].read_text(encoding="utf-8"))

    def test_the_check_writes_python_caches_outside_the_worktree(self) -> None:
        """The fake check imports a module of the worktree, which without the prefix leaves an unmarked __pycache__."""
        self.assertEqual(self._run(), 0)
        prefix = (self._control / "pycache-prefix").read_text(encoding="utf-8")

        self.assertEqual(prefix, str(self._state / "pycache"))
        self.assertFalse(self._worktree.exists())
        self.assertTrue(any((self._state / "pycache").rglob("tool_helper*.pyc")))

    def test_a_program_left_in_claudes_group_is_ended_before_cleanup(self) -> None:
        self._set_claude("commit-child")
        self.addCleanup(self._stop_child)

        self.assertEqual(self._run(), 0)
        self.assertFalse(self._worktree.exists())

    def test_a_refusal_keeps_the_notice_short_and_is_not_tried_again(self) -> None:
        reasons = "".join(f"- reason {number} {'x' * 300}\n" for number in range(6))
        refusal = subprocess.CompletedProcess([], vault_weekly._CLEANUP_NOT_READY, "", f"Not removed:\n{reasons}")

        with mock.patch.object(vault_weekly, "_run_cleanup_tool", return_value=refusal) as tool:
            notice = vault_weekly._remove_worktree()

        self.assertEqual(tool.call_count, 1)
        self.assertIn("reason 3", notice)
        self.assertNotIn("reason 4", notice)
        self.assertLess(len(notice), 1200)

    def test_a_refusal_over_a_process_that_ends_soon_is_tried_again(self) -> None:
        self._set_claude("commit-detached")

        with mock.patch.object(vault_weekly, "_CLEANUP_RETRY_SECONDS", 4):
            self.assertEqual(self._run(), 0)
        self.assertFalse(self._worktree.exists())

    def test_an_unmarked_cache_left_in_the_worktree_keeps_it_and_says_why(self) -> None:
        self._set_claude("commit-cache")

        self.assertEqual(self._run(), 1)
        self.assertIn("Weekly check", self._git(self._origin, "log", "--format=%s", "main"))
        self.assertTrue(self._worktree.is_dir())
        self.assertNotEqual(self._git(self._vault, "branch", "--list", "weekly-run"), "")
        self.assertIn("__pycache__", self._results.read_text(encoding="utf-8"))
        self.assertIn("정리 도구", self._results.read_text(encoding="utf-8"))

    def test_finish_leaves_the_checkout_and_lock_of_a_session_that_took_the_vault(self) -> None:
        """The run released its lock before the cleanup refused, so the lock finish finds is no longer the runner's."""
        self._set_claude("commit-cache")
        self.assertEqual(self._run(), 1)
        (self._vault / ".vault-lock").mkdir()
        (self._vault / ".vault-lock" / "owner").write_text("다른 세션\n", encoding="utf-8")
        self._git(self._vault, "commit", "--quiet", "--allow-empty", "-m", "Other session")
        with self._quiet():
            self.assertEqual(vault_weekly.main(["finish"]), 1)
        self.assertEqual((self._vault / ".vault-lock" / "owner").read_text(encoding="utf-8"), "다른 세션\n")
        self.assertNotIn("Other session", self._git(self._origin, "log", "--format=%s", "main"))
        self.assertTrue(self._worktree.is_dir())

    def test_finish_after_a_refused_cleanup_takes_the_lock_again_and_releases_it(self) -> None:
        self._set_claude("commit-cache")
        self.assertEqual(self._run(), 1)
        with self._quiet():
            self.assertEqual(vault_weekly.main(["finish"]), 1)
        self.assertFalse((self._vault / ".vault-lock").exists())
        self.assertNotIn("잠겨 있어", self._results.read_text(encoding="utf-8"))

    def test_a_lock_whose_owner_cannot_be_written_is_removed_again(self) -> None:
        with mock.patch.object(vault_weekly, "_LOCK_OWNER_FILE", "missing/owner"), self._quiet():
            self.assertFalse(vault_weekly._take_vault_lock())
        self.assertFalse((self._vault / ".vault-lock").exists())
        self.assertIn("주인을 적지 못해", self._results.read_text(encoding="utf-8"))

    def test_rehearsal_uses_the_short_prompt_and_skips_the_end_entry(self) -> None:
        self._set_claude("none")
        (self._control / "uv-exit").write_text("1", encoding="utf-8")

        self.assertEqual(self._run("--rehearsal"), 0)
        arguments = json.loads((self._control / "claude-arguments.json").read_text(encoding="utf-8"))

        self.assertEqual(arguments[1], vault_weekly._REHEARSAL_PROMPT)
        self.assertNotIn("--append-system-prompt", arguments)
        self.assertFalse((self._control / "uv-arguments.json").exists())
        self.assertFalse(self._worktree.exists())

    def test_a_failed_claude_is_reported_and_its_saved_work_still_comes_in(self) -> None:
        self._set_claude("commit-fail")

        self.assertEqual(self._run(), 1)
        self.assertIn("실패", self._results.read_text(encoding="utf-8"))
        self.assertIn("종료 코드 3", self._bulletin.read_text(encoding="utf-8"))
        self.assertIn("Weekly check", self._git(self._origin, "log", "--format=%s", "main"))

    def test_a_missing_end_entry_fails_the_run(self) -> None:
        (self._control / "uv-exit").write_text("1", encoding="utf-8")

        self.assertEqual(self._run(), 1)
        self.assertIn("끝 항목", self._results.read_text(encoding="utf-8"))
        self.assertFalse(self._worktree.exists())

    def test_unsaved_changes_in_the_checkout_hold_the_run(self) -> None:
        (self._vault / "stray.md").write_text("저장 안 됨\n", encoding="utf-8")

        self.assertEqual(self._run(), 1)
        self.assertIn("보류", self._results.read_text(encoding="utf-8"))
        self.assertIn("stray.md", self._bulletin.read_text(encoding="utf-8"))
        self.assertFalse(self._worktree.exists())
        self.assertFalse((self._vault / ".vault-lock").exists())
        self.assertFalse((self._control / "claude-arguments.json").exists())

    def test_a_lock_someone_else_holds_is_left_to_them(self) -> None:
        (self._vault / ".vault-lock").mkdir()
        (self._vault / ".vault-lock" / "owner").write_text("다른 세션\n", encoding="utf-8")

        self.assertEqual(self._run(), 1)
        self.assertIn("다른 세션", self._results.read_text(encoding="utf-8"))
        self.assertTrue((self._vault / ".vault-lock" / "owner").is_file())

    def test_the_time_limit_stops_claude_and_leaves_the_work_and_lock(self) -> None:
        self._set_claude("sleep")

        with mock.patch.object(vault_weekly, "_TIME_LIMIT_SECONDS", 1):
            self.assertEqual(self._run(), 1)
        self.assertIn("끊김", self._results.read_text(encoding="utf-8"))
        self.assertTrue(self._worktree.is_dir())
        self.assertTrue((self._vault / ".vault-lock").is_dir())
        self.assertFalse((self._state / "running.json").exists())

    def test_unsaved_work_in_the_worktree_keeps_it_and_the_lock(self) -> None:
        self._set_claude("dirty")

        self.assertEqual(self._run(), 1)
        self.assertIn("작업 사본", self._results.read_text(encoding="utf-8"))
        self.assertTrue((self._worktree / "half.md").is_file())
        self.assertTrue((self._vault / ".vault-lock").is_dir())

    def test_finish_brings_in_what_a_stopped_run_left(self) -> None:
        self._set_claude("sleep")
        with mock.patch.object(vault_weekly, "_TIME_LIMIT_SECONDS", 1):
            self._run()
        self._git(self._worktree, "commit", "--quiet", "--allow-empty", "-m", "Left over")

        with self._quiet():
            self.assertEqual(vault_weekly.main(["finish"]), 0)
        self.assertIn("Left over", self._git(self._origin, "log", "--format=%s", "main"))
        self.assertFalse(self._worktree.exists())
        self.assertFalse((self._vault / ".vault-lock").exists())

    def test_a_repository_that_asks_before_pushing_keeps_the_work_local(self) -> None:
        self._git(self._vault, "config", "shellGuard.askBeforePush", "true")

        self.assertEqual(self._run(), 1)
        self.assertIn("묻도록", self._results.read_text(encoding="utf-8"))
        self.assertNotIn("Weekly check", self._git(self._origin, "log", "--format=%s", "main"))
        self.assertIn("Weekly check", self._git(self._vault, "log", "--format=%s", "main"))
        self.assertFalse((self._vault / ".vault-lock").exists())

    def test_a_missing_command_holds_the_run(self) -> None:
        (self._root / "bin" / "gh").unlink()

        self.assertEqual(self._run(), 1)
        self.assertIn("gh", self._results.read_text(encoding="utf-8"))
        self.assertFalse((self._vault / ".vault-lock").exists())

    def test_a_record_left_by_a_stopped_run_is_reported_once(self) -> None:
        self._state.mkdir()
        (self._state / "running.json").write_text(json.dumps({"started_at": "2026-12-21 09:00"}), encoding="utf-8")

        with self._quiet():
            self.assertEqual(vault_weekly.main(["report-interrupted"]), 0)
            self.assertEqual(vault_weekly.main(["report-interrupted"]), 0)
        self.assertEqual(self._results.read_text(encoding="utf-8").count("끊김"), 1)
        self.assertIn("2026-12-21 09:00", self._bulletin.read_text(encoding="utf-8"))
        self.assertEqual(len(list(self._state.glob("interrupted-*.json"))), 1)

    def test_a_run_still_going_is_neither_doubled_nor_reported_as_cut(self) -> None:
        self._state.mkdir()
        (self._state / "running.json").write_text("{}", encoding="utf-8")

        with self._hold(self._state / "running.lock"), self._quiet():
            self.assertEqual(vault_weekly.main(["report-interrupted"]), 0)
            self.assertEqual(vault_weekly.main(["run"]), 1)
        self.assertNotIn("끊김", self._results.read_text(encoding="utf-8"))
        self.assertIn("다른 주간 점검", self._results.read_text(encoding="utf-8"))
        self.assertTrue((self._state / "running.json").exists())

    def test_a_rehearsal_that_finds_a_run_going_reports_only_on_the_bulletin(self) -> None:
        self._state.mkdir()

        with self._hold(self._state / "running.lock"), self._quiet():
            self.assertEqual(vault_weekly.main(["run", "--rehearsal"]), 1)
        self.assertFalse(self._results.exists())
        self.assertIn("(예약 시험) 보류", self._bulletin.read_text(encoding="utf-8"))

    def test_a_tab_cut_before_its_record_is_reported_from_the_time_given(self) -> None:
        with self._quiet():
            self.assertEqual(vault_weekly.main(["report-interrupted", "--started-at", "2026-12-14 09:00"]), 0)
        self.assertIn("2026-12-14 09:00에 연 탭", self._results.read_text(encoding="utf-8"))
        self.assertIn("끊김", self._bulletin.read_text(encoding="utf-8"))

    def test_a_push_setting_that_cannot_be_read_keeps_the_work_local(self) -> None:
        self._git(self._vault, "config", "shellGuard.askBeforePush", "maybe")

        self.assertEqual(self._run(), 1)
        self.assertIn("읽지 못해", self._results.read_text(encoding="utf-8"))
        self.assertNotIn("Weekly check", self._git(self._origin, "log", "--format=%s", "main"))

    def test_a_rehearsal_reports_only_on_the_bulletin_marked_as_a_rehearsal(self) -> None:
        (self._vault / "stray.md").write_text("저장 안 됨\n", encoding="utf-8")

        self.assertEqual(self._run("--rehearsal"), 1)
        self.assertFalse(self._results.exists())
        self.assertIn("(예약 시험) 보류", self._bulletin.read_text(encoding="utf-8"))

    def test_closing_the_tab_stops_claude_and_leaves_the_run_to_be_reported_as_cut(self) -> None:
        self._set_claude("sleep")
        stopper = threading.Thread(target=self._send_stop_when_claude_starts)

        stopper.start()
        with self.assertRaises(vault_weekly._StoppedBySignalError):
            self._run()
        stopper.join()
        claude = int((self._control / "claude-pid").read_text(encoding="utf-8"))

        with self.assertRaises(ProcessLookupError):
            os.kill(claude, 0)
        self.assertTrue((self._state / "running.json").is_file())
        self.assertTrue((self._vault / ".vault-lock").is_dir())

    def test_claude_gets_no_markers_of_the_starting_session(self) -> None:
        session = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s", "CLAUDE_PROJECT_DIR": "/x", "CLAUDE_PID": "1"}
        kept = {"CLAUDE_CONFIG_DIR": "/c", "HOME": "/h"}

        with mock.patch.dict(os.environ, {**session, **kept}, clear=True):
            os.environ["CLAUDE_EFFORT"] = "high"
            environment = vault_weekly._make_claude_environment()

        self.assertEqual(
            environment,
            {
                "CLAUDE_CONFIG_DIR": "/c",
                "HOME": "/h",
                "GIT_SSH_COMMAND": "ssh -o BatchMode=yes",
                "GIT_TERMINAL_PROMPT": "0",
                "GCM_INTERACTIVE": "never",
                "PYTHONPYCACHEPREFIX": str(self._state / "pycache"),
            },
        )

    def _stop_child(self) -> None:
        """A regression would leave the fake check's child running past the test."""
        with contextlib.suppress(FileNotFoundError, ProcessLookupError, ValueError):
            os.kill(int((self._control / "child-pid").read_text(encoding="utf-8")), signal.SIGKILL)

    def _send_stop_when_claude_starts(self) -> None:
        pid_file = self._control / "claude-pid"

        for _ in range(200):
            if pid_file.exists():
                break
            time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGTERM)

    def _run(self, *options: str) -> Any:
        with self._quiet():
            return vault_weekly.main(["run", *options])

    def _set_claude(self, mode: str) -> None:
        (self._control / "claude-mode").write_text(mode, encoding="utf-8")

    def _git(self, folder: Path, *arguments: str) -> str:
        result = subprocess.run(["git", "-C", str(folder), *arguments], capture_output=True, text=True, check=True)

        return result.stdout.strip()

    @staticmethod
    def _write_command(path: Path, text: str) -> None:
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    @staticmethod
    def _quiet() -> contextlib.ExitStack:
        stack = contextlib.ExitStack()

        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        return stack

    @staticmethod
    @contextlib.contextmanager
    def _hold(path: Path) -> Generator[None, None, None]:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield


class InstructionsTest(unittest.TestCase):
    def test_the_body_after_the_front_matter_is_the_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "SKILL.md"

            path.write_text(INSTRUCTIONS, encoding="utf-8")
            with mock.patch.object(vault_weekly, "_INSTRUCTIONS_FILE", path):
                self.assertEqual(vault_weekly._read_instructions(), "이번 주 점검을 하세요.")

    def test_a_missing_file_reads_as_no_instructions(self) -> None:
        with mock.patch.object(vault_weekly, "_INSTRUCTIONS_FILE", Path("/nonexistent/SKILL.md")):
            self.assertEqual(vault_weekly._read_instructions(), "")


class WeeklyCleanupRunnerTest(unittest.TestCase):
    """The weekly run ends the cleanup tool's whole group, so no command the tool started outlives it."""

    def test_the_weekly_cleanup_runs_as_a_script_whose_group_is_ended_whole(self) -> None:
        finished = subprocess.CompletedProcess(["worktree-cleanup.py"], 0, "", "")

        with (
            mock.patch.object(vault_weekly, "run_group_within", return_value=finished) as run_group_within,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            vault_weekly._run_cleanup_tool()
        run_group_within.assert_called_once()


if __name__ == "__main__":
    unittest.main()
