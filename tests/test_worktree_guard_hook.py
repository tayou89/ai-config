#!/usr/bin/env python3
"""Tests for scripts/worktree-guard-hook.py: the original checkout of a worktree repository stays read-only."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from workflow_world import BASE, SCRIPTS_DIRECTORY, WorkflowWorld, load_script

HOOK_SCRIPT = SCRIPTS_DIRECTORY / "worktree-guard-hook.py"
SHELL_GUARD_SCRIPT = SCRIPTS_DIRECTORY / "shell-guard-hook.py"
POLICY = {"mode": "pull-request", "base": BASE, "requiredChecks": ["checks"]}
DENY = "deny"
PASS = "pass"
WRAPPER = "python3 ~/.claude/scripts/claude-commit.py 'Fix: x' a.txt"
SESSION_ID = "worktree-guard-hook-test"


class WorktreeGuardHookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = WorkflowWorld(POLICY)
        self.addCleanup(self.world.close)
        self.original = self.world.original
        self.worktree = self.world.add_worktree("task-a")
        self.config_directory = self.world.root / "claude"
        self.config_directory.mkdir()
        (self.original / ".git" / "info").mkdir(exist_ok=True)
        (self.original / ".git" / "info" / "exclude").write_text("claude-plans/\n", encoding="utf-8")

    def run_hook(self, tool_name: str, tool_input: dict[str, str], cwd: Path | None) -> str:
        payload = {
            "hook_event_name": "PreToolUse",
            "session_id": SESSION_ID,
            "tool_name": tool_name,
            "tool_input": tool_input,
            "cwd": str(cwd) if cwd is not None else None,
        }
        environment = {**self.world.environment, "CLAUDE_CONFIG_DIR": str(self.config_directory)}
        result = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=json.dumps(payload),
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.stderr, "")
        if result.stdout.strip():
            return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]
        else:
            return PASS

    def bash(self, command: str, cwd: Path) -> str:
        return self.run_hook("Bash", {"command": command}, cwd)

    def read_reason(self, tool_name: str, tool_input: dict[str, str], cwd: Path) -> str:
        payload = {
            "hook_event_name": "PreToolUse",
            "session_id": SESSION_ID,
            "tool_name": tool_name,
            "tool_input": tool_input,
            "cwd": str(cwd),
        }
        environment = {**self.world.environment, "CLAUDE_CONFIG_DIR": str(self.config_directory)}
        result = subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=json.dumps(payload),
            env=environment,
            capture_output=True,
            text=True,
            check=True,
        )

        return str(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"])

    def test_file_tools_are_refused_in_the_original_checkout_only(self) -> None:
        cases = [
            ("Edit", self.original / "README.md", DENY),
            ("Write", self.original / "new" / "file.txt", DENY),
            ("NotebookEdit", self.original / "book.ipynb", DENY),
            ("Write", self.original / "claude-plans" / "plan-x.md", PASS),
            ("Edit", self.worktree / "README.md", PASS),
            ("Write", self.worktree / "new.txt", PASS),
        ]

        for tool, path, expected in cases:
            with self.subTest(tool=tool, path=str(path)):
                key = "notebook_path" if tool == "NotebookEdit" else "file_path"
                self.assertEqual(self.run_hook(tool, {key: str(path)}, self.original), expected)

    def test_judging_a_call_writes_no_record(self) -> None:
        """A test or a replay judges a call without claiming a folder or noting a gap, and Git reads the folder's status
        without refreshing its index or running a filter program; the hook claims the folder once it lets the call
        through (decision 2026-12-01; review of the code, 2026-12-02)."""
        guard = load_script("worktree-guard-hook")
        tool_input = {"file_path": str(self.worktree / "new.txt"), "content": "x"}
        marker = self.world.root.parent / f"{self.world.root.name}-filter-ran"
        payload = {
            "hook_event_name": "PreToolUse",
            "session_id": SESSION_ID,
            "tool_name": "Write",
            "tool_input": tool_input,
            "cwd": str(self.worktree),
        }
        environment = {**self.world.environment, "CLAUDE_CONFIG_DIR": str(self.config_directory)}

        self.addCleanup(marker.unlink, missing_ok=True)
        self.world.git(self.worktree, "config", "filter.probe.clean", f"touch {marker}; cat")
        (self.original / ".git" / "info" / "attributes").write_text("README.md filter=probe\n", encoding="utf-8")
        os.utime(self.worktree / "README.md", (1, 1))
        before = read_record_times(self.world.root)
        with mock.patch.dict(os.environ, environment):
            verdict = guard.judge_before_call(payload, guard._make_identity_reader(payload))
        self.assertTrue(verdict.claims)
        self.assertEqual(read_record_times(self.world.root), before)
        self.assertFalse(marker.exists())
        self.assertEqual(self.run_hook("Write", tool_input, self.worktree), PASS)
        self.assertNotEqual(read_record_times(self.world.root), before)

    def test_shell_writes_and_writing_git_commands_are_refused_in_the_original_checkout(self) -> None:
        cases = [
            ("echo x > README.md", DENY),
            ("sed -i '' s/seed/x/ README.md", DENY),
            ("echo x | tee new.txt", DENY),
            ("sed -i 's/A/B/' README.md", DENY),
            ("sed -I '' 's/A/B/' README.md", DENY),
            ("sed -I '' 's/A/B/' claude-plans/plan-x.md", PASS),
            ("sed -i '' 's/A/B/' claude-plans/plan-x.md", PASS),
            ("sed -i 's/A/B/' claude-plans/plan-x.md", PASS),
            ("perl -pi -e 's/A/B/' claude-plans/plan-x.md", PASS),
            ("git commit -m x", DENY),
            ("git pull", DENY),
            ("git checkout -b other", DENY),
            ("git stash", DENY),
            (WRAPPER, DENY),
            ("~/.claude/scripts/claude-commit.py 'Fix: x' a.txt", DENY),
            ("python3 -u ~/.claude/scripts/claude-commit.py 'Fix: x' a.txt", DENY),
            ("git ls-files -s scripts/claude-commit.py", PASS),
            (f"git -C {self.original} ls-files -s scripts/claude-commit.py", PASS),
            ("ls -l ~/.claude/scripts/claude-commit.py", PASS),
            ("cat scripts/claude-commit.py", PASS),
            ("grep -n main ~/.claude/scripts/claude-commit.py", PASS),
            (f"git -C {self.original} reset --hard", DENY),
            ("cat README.md", PASS),
            ("git status", PASS),
            ("git fetch origin", PASS),
            ("git log --oneline -3", PASS),
            ("git worktree add -b task-b .claude/worktrees/task-b origin/main", PASS),
            ("echo note > claude-plans/notes.md", PASS),
            ("rm README.md", DENY),
            ("mv README.md OTHER.md", DENY),
            ("touch new.txt", DENY),
            ("cp /etc/hosts hosts.txt", DENY),
            ("cp README.md /tmp/readme-copy.txt", PASS),
            ("[[ -n x ]]>README.md", DENY),
            ("[[ -n a # '\n]]\ntouch new.txt\n# ' ]]", DENY),
            ("set -e; cat README.md", PASS),
        ]

        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, self.original), expected)

    def test_a_terminal_tab_is_guessed_to_be_in_the_session_folder(self) -> None:
        """An existing tab may have moved, so its command is judged as a guess in the session's folder, and a call that
        may write with no folder to guess is refused."""
        tab = {"command": "echo x > README.md", "tab_id": "2"}

        self.assertEqual(self.run_hook("mcp__terminal__run_in_terminal", tab, self.original), DENY)
        self.assertEqual(self.run_hook("mcp__terminal__run_in_terminal", tab, self.worktree), PASS)
        self.assertEqual(self.run_hook("Bash", {"command": "echo x > a"}, None), DENY)
        self.assertEqual(self.run_hook("Bash", {"command": "cat a"}, None), PASS)

    def test_a_relative_file_path_in_a_call_without_a_folder_is_refused(self) -> None:
        """Such a path cannot be placed, and the hook's own folder may be another session's, so it is not judged
        there."""
        self.assertEqual(self.run_hook("Write", {"file_path": "notes.txt"}, None), DENY)
        self.assertEqual(self.run_hook("Write", {"file_path": str(self.worktree / "notes.txt")}, None), PASS)

    def test_a_hidden_write_is_judged_by_where_that_call_may_write(self) -> None:
        """Only the call that hides its file counts: the literal folder before the hidden part, or the folder the call
        runs in, after a `cd` the guard cannot follow the folder that `cd` may go to."""
        cases = [
            ('echo x > "$F"', self.original, DENY),
            ('for f in *.md; do sed s/a/b/ "$f" > "$f.new"; done', self.original, DENY),
            ('cd "$(git rev-parse --show-toplevel)" && echo x > "$F"', self.original, DENY),
            (f'echo x > "{self.original}/$F"', self.worktree, DENY),
            ('git log -1 > "$(mktemp)"', self.original, PASS),
            ('cd /tmp && echo x > "$(mktemp)"', self.original, PASS),
            ('t=$(mktemp -d) && git log -1 > "$t/x"', self.original, PASS),
            ('cd "$(mktemp -d)" && echo x > "$F"', self.original, PASS),
            (f'cat {self.original}/README.md > "$(mktemp)"', self.worktree, PASS),
            ('TMPDIR=/tmp; echo x > "$TMPDIR/x.log"', self.original, PASS),
            ('for s in a b; do echo $s > "/tmp/notes/$s.md"; done', self.original, PASS),
            (f"bash -c 'cd {self.original} && ls' > out.log", self.worktree, PASS),
            ('cd /tmp && echo x > "$F"', self.original, PASS),
            ('echo x > "claude-plans/$F"', self.original, PASS),
            ('echo x > "$(echo README).md"', self.original, DENY),
            ('F=/tmp/a; for F in README.md; do echo x > "$F"; done', self.original, DENY),
            ('F=/tmp/a; read F; echo x > "$F"', self.original, DENY),
            ('cd "$(pwd)"; echo x > README.md', self.original, DENY),
            ('cd "$(pwd)"; git reset --hard', self.original, DENY),
            ('cd "$(pwd)"; python3 ~/.claude/scripts/claude-commit.py "Fix: x" README.md', self.original, DENY),
            ('cd "$(git rev-parse --show-toplevel)" && git reset --hard', self.worktree, PASS),
            ('cd "$(git rev-parse --show-toplevel)" && echo x > README.md', self.original, DENY),
            ("bash -c 'echo | cd /tmp; echo x > README.md'", self.original, DENY),
            (f'cd "$(mktemp -d)" && git clone {self.original} repo', self.original, PASS),
            (f"f() {{ cd /tmp; }}; cd {self.original}; command f; touch a", self.worktree, DENY),
            (f"f() {{ cd /tmp; }}; cd {self.original}; builtin f; touch a", self.worktree, DENY),
            (f'f() {{ cd "{self.original}/$D"; }}; f; touch a', self.worktree, DENY),
            (
                f'v=x; for i in 1 2; do cd /tmp; echo "$v"; cd "{self.original}/$D"; v=y; done; touch a',
                self.worktree,
                DENY,
            ),
            (f"true && cd {self.original}; git reset --hard", self.worktree, DENY),
            (f"if true; then cd {self.original}; fi; echo x > README.md", self.worktree, DENY),
            (f"cd {self.original} && git status && cd docs; git checkout -- .", self.worktree, DENY),
            (f"if true; then cd {self.original}; fi; bash -c 'cd /tmp; true' > README.md", self.worktree, DENY),
            (f"f() {{ bash -c 'cd /tmp; true'; }}; if true; then cd {self.original}; fi; f > README.md", self.worktree, DENY),
            ('echo x > "$F"', self.worktree, PASS),
            ('cd "$(pwd)"; echo x > claude-plans/a.md', self.original, DENY),
            ('cd "claude-plans/$D"; echo x > a.md', self.original, PASS),
            ("cd docs; cd -; echo x > README.md", self.original, DENY),
            ("cd /tmp; cd -; echo x > README.md", self.original, DENY),
            ('for d in */; do cd "$d"; ls; cd ..; done', self.worktree, PASS),
            (f'git -C "{self.original}/$D" reset --hard', self.worktree, DENY),
            (f'env -C "{self.original}/$D" touch a', self.worktree, DENY),
            ('git -C "$X" reset --hard', self.original, DENY),
            ('git -C "$X" status', self.original, PASS),
            ('env -C "$X" git reset --hard', self.original, DENY),
            ('D=$(mktemp -d); cd "$D"; git init -q; echo x > a', self.original, PASS),
            ('for d in */; do (cd "$d" && python3 ~/.claude/scripts/folder_owner.py show); done', self.original, PASS),
        ]

        for command, cwd, expected in cases:
            with self.subTest(command=command, cwd=cwd.name):
                self.assertEqual(self.bash(command, cwd), expected)

    def test_a_refused_catch_up_command_names_the_way_the_checkout_moves(self) -> None:
        """A session that tries to pull the original checkout up to date learns which tool moves it instead
        (2026-12-06), and a refusal for another writing command carries no such line."""
        commands = [
            ("git pull", True),
            ("git merge origin/main", True),
            ("git rebase origin/main", True),
            ("git reset --hard origin/main", True),
            ("git switch other", True),
            ("git checkout other", True),
            ("git commit -m x", False),
            ("git stash", False),
        ]

        for command, hinted in commands:
            with self.subTest(command=command):
                reason = self.read_reason("Bash", {"command": command}, self.original)

                self.assertIn("stays read-only", reason)
                self.assertEqual("--from-upstream --apply" in reason, hinted)
                self.assertEqual("without changing the working files" in reason, hinted)
                self.assertEqual("git show <remote>/<base>:<path>" in reason, hinted)

    def test_the_same_commands_pass_in_a_task_worktree(self) -> None:
        for command in ("echo x > a.txt", "git commit -m x", "git pull", WRAPPER):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, self.worktree), PASS)

    def test_worktree_removal_goes_through_the_cleanup_tool_from_any_folder(self) -> None:
        for cwd in (self.original, self.worktree):
            with self.subTest(cwd=str(cwd)):
                self.assertEqual(self.bash(f"git worktree remove --force {self.worktree}", cwd), DENY)
        self.assertEqual(self.bash("git worktree list", self.original), PASS)

    def test_a_repository_without_a_worktree_workflow_is_left_alone(self) -> None:
        plain = WorkflowWorld(None)
        self.addCleanup(plain.close)

        self.assertEqual(self.run_hook("Edit", {"file_path": str(plain.original / "README.md")}, plain.original), PASS)
        self.assertEqual(self.bash("git commit -m x", plain.original), PASS)
        self.assertEqual(self.bash("git worktree remove x", plain.original), PASS)

    def test_a_malformed_command_lets_the_call_through(self) -> None:
        self.assertEqual(self.bash("echo 'unclosed", self.original), PASS)

    def test_the_shell_guard_reads_the_original_checkouts_policy_not_the_task_branchs(self) -> None:
        (self.worktree / ".agent-workflow.json").unlink()
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "gh pr merge 1 --squash"},
            "cwd": str(self.worktree),
        }
        environment = {**self.world.environment, "CLAUDE_CONFIG_DIR": str(self.config_directory)}
        result = subprocess.run(
            [sys.executable, str(SHELL_GUARD_SCRIPT)],
            input=json.dumps(payload),
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"], DENY)


def read_record_times(root: Path) -> dict[str, int]:
    """Every file under the root with its change time, Git's index included."""
    return {str(path.relative_to(root)): path.stat().st_mtime_ns for path in root.rglob("*") if path.is_file()}


if __name__ == "__main__":
    unittest.main()
