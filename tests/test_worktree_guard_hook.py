#!/usr/bin/env python3
"""Tests for scripts/worktree-guard-hook.py: the original checkout of a worktree repository stays read-only."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ssh_fakes import (
    FAILING_ALIAS,
    OTHER_ALIAS,
    SHARED_ALIAS,
    SSH_LOG_FILE_NAME,
    FakeSsh,
    write_fake_ssh,
)
from workflow_world import BASE, SCRIPTS_DIRECTORY, WorkflowWorld, load_script, make_scratch_root

HOOK_SCRIPT = SCRIPTS_DIRECTORY / "worktree-guard-hook.py"
SHELL_GUARD_SCRIPT = SCRIPTS_DIRECTORY / "shell-guard-hook.py"
POLICY = {"mode": "pull-request", "base": BASE, "requiredChecks": ["checks"]}
DENY = "deny"
PASS = "pass"
WRAPPER = "python3 ~/.claude/scripts/claude-commit.py 'Fix: x' a.txt"
SESSION_ID = "worktree-guard-hook-test"
SUBAGENT_ID = "a0123456789abcdef"
SCRATCH_ROOT = make_scratch_root()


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

    def run_hook(self, tool_name: str, tool_input: dict[str, str], cwd: Path | None, agent_id: str = "") -> str:
        payload = {
            "hook_event_name": "PreToolUse",
            "session_id": SESSION_ID,
            "tool_name": tool_name,
            "tool_input": tool_input,
            "cwd": str(cwd) if cwd is not None else None,
            **({"agent_id": agent_id} if agent_id else {}),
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

    def read_reason(self, tool_name: str, tool_input: dict[str, str], cwd: Path, agent_id: str = "") -> str:
        payload = {
            "hook_event_name": "PreToolUse",
            "session_id": SESSION_ID,
            "tool_name": tool_name,
            "tool_input": tool_input,
            "cwd": str(cwd),
            **({"agent_id": agent_id} if agent_id else {}),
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

    def test_a_subagent_may_not_move_its_sessions_folder(self) -> None:
        """EnterWorktree and ExitWorktree move the folder of the whole session, so a subagent's call is refused in any
        folder and pointed to the worktree it was given, while the main session's passes (follow-up of 2026-12-22: a
        subagent's EnterWorktree moved its session and stopped another subagent's Git commands, twice). A refusal in
        the original checkout tells a subagent the same."""
        cases = [
            ("EnterWorktree", {"name": "task-b"}),
            ("ExitWorktree", {"action": "keep"}),
        ]

        for tool, tool_input in cases:
            for folder in (self.original, self.worktree, self.world.root):
                with self.subTest(tool=tool, folder=str(folder)):
                    self.assertEqual(self.run_hook(tool, tool_input, folder, SUBAGENT_ID), DENY)
                    self.assertEqual(self.run_hook(tool, tool_input, folder), PASS)
            reason = self.read_reason(tool, tool_input, self.worktree, SUBAGENT_ID)

            self.assertIn(f"A subagent does not call {tool}", reason)
            self.assertIn("absolute paths", reason)
        reason = self.read_reason("Edit", {"file_path": str(self.original / "README.md")}, self.original, SUBAGENT_ID)

        self.assertIn("never calls EnterWorktree or ExitWorktree", reason)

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

    def test_copies_to_another_computer_write_nothing_here(self) -> None:
        """An rsync or scp target on another computer writes nothing in this checkout, while the same copy to this
        computer, through ssh settings that may lead the name back here, or to a machine known only when the line runs,
        is judged as a write here, as are the files rsync itself writes here (2026-12-16: a copy to
        `new-macbook:Desktop/codes/settings/ai-config/` was refused as a write in the checkout it ran from; review of
        the plan, 2026-12-16)."""
        original = self.original
        cases = [
            (f"rsync -a --exclude .git ./ {OTHER_ALIAS}:Desktop/codes/settings/ai-config/", PASS),
            (f"rsync -a -e 'ssh -p 2222' ./ {OTHER_ALIAS}:Desktop/x/", PASS),
            (f"scp README.md {OTHER_ALIAS}:x", PASS),
            (f"rsync -a -e 'ssh -p' /tmp/x/ {OTHER_ALIAS}:{original}/copy/", DENY),
            ("rsync -a /tmp/x/ ./copy/", DENY),
            (f"rsync -a /tmp/x/ localhost:{original}/copy/", DENY),
            (f"scp /tmp/x scp://localhost/{original}/copy", DENY),
            (f"rsync -e 'ssh -o HostName=127.0.0.1' /tmp/x {OTHER_ALIAS}:{original}/copy", DENY),
            (f"export RSYNC_RSH='ssh -o HostName=127.0.0.1' && rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/copy/", DENY),
            (f"scp {OTHER_ALIAS}:x ./y", DENY),
            (f"scp {OTHER_ALIAS}:x -- -y", DENY),
            (f"scp -F config /tmp/x {OTHER_ALIAS}:{original}/y", DENY),
            (f"rsync -a /tmp/x/ ./ --exclude {OTHER_ALIAS}:x", DENY),
            (f"rsync --log-file=README.md -a ./ {OTHER_ALIAS}:Desktop/x/", DENY),
            (f'rsync -a /tmp/x "$TARGET_MACHINE:{original}/copy"', DENY),
            (f'rsync -a /tmp/x "localhost:{original}/$NAME"', DENY),
        ]

        write_fake_ssh(self.world.root / "bin")
        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, original), expected)

    def test_copies_from_outside_the_checkout_that_reach_this_computer_write_in_it(self) -> None:
        """A copy run from another folder writes in this checkout when its target is this computer, a name the guard
        cannot look up, or a name ssh settings the line chooses may send back here (review of the plan, 2026-12-16)."""
        original = self.original
        relative = os.path.relpath(original, self.world.environment["HOME"])
        quoted_shell = "rsync -e 'ssh -E \"/tmp/x\\\" -o HostName=127.0.0.1' -a /tmp/x/ "
        cases = [
            (f"rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/copy/", PASS),
            (f"ssh {OTHER_ALIAS} touch {original}/x", PASS),
            (f"rsync -a /tmp/x/ localhost:{relative}/copy/", DENY),
            (f"scp /tmp/x 127.0.0.1:{original}/copy", DENY),
            (f"rsync -a /tmp/x/ {FAILING_ALIAS}:{original}/copy/", DENY),
            (f"rsync -e /tmp/evil/ssh -a /tmp/x/ {OTHER_ALIAS}:{original}/copy/", DENY),
            (f"{quoted_shell}{OTHER_ALIAS}:{original}/copy/", DENY),
            (f"export RSYNC_RSH=ssh && rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/copy/", DENY),
        ]

        write_fake_ssh(self.world.root / "bin")
        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, self.world.root), expected)

    def test_copies_the_guard_cannot_read_for_sure_are_judged_as_writes_here(self) -> None:
        """A copy is exempt only when its words are read as the program reads them and its target surely is another
        computer: a start of a long option, an option only a word known when the line runs may hold, POSIX order, the
        receiving side, the files rsync and ssh write themselves, a remote shell a name reference may set, a search path
        or `hash` the line changes, a shared connection, and anything else on the line that may change what the lookup
        reads all keep the write here, while the copy that prompted the fix still passes, also beside ssh and reading
        programs (review of the plan v2 and the code, 2026-12-16 and 2026-12-17)."""
        original = self.original
        outside = self.world.root
        relative = os.path.relpath(original, self.world.environment["HOME"])
        cases = [
            (f"rsync -a ./ {OTHER_ALIAS}:{relative}/", original, PASS),
            ('for d in ./sub; do rsync -a /tmp/x/ "$d:file"; done', original, DENY),
            ('read d; scp /tmp/x "$d:file"', original, DENY),
            (f"rsync -a /tmp/x/ ./ --suf {OTHER_ALIAS}:x", original, DENY),
            (f"rsync --write-b=README.md -a ./ {OTHER_ALIAS}:Desktop/x/", original, DENY),
            (f"rsync --only-w=README.md -a ./ {OTHER_ALIAS}:Desktop/x/", original, DENY),
            (f"rsync --place=README.md -a ./ {OTHER_ALIAS}:Desktop/x/", original, DENY),
            (f"rsync --rr=README.md -a ./ {OTHER_ALIAS}:Desktop/x/", original, DENY),
            (f"rsync --remove-sent-files ./README.md {OTHER_ALIAS}:Desktop/x/", original, DENY),
            (f"rsync --remove-so ./README.md {OTHER_ALIAS}:Desktop/x/", original, DENY),
            (f'read opt; scp "$opt" /tmp/x {OTHER_ALIAS}:{original}/README.md', original, DENY),
            (f'read opt; rsync -a "$opt" ./ {OTHER_ALIAS}:Desktop/x/', original, DENY),
            (f"echo ./ | xargs rsync -a /tmp/x/ {OTHER_ALIAS}:Desktop/x/", original, DENY),
            (f"echo ./ | xargs scp /tmp/x {OTHER_ALIAS}:x", original, DENY),
            (f"rsync {{--write-batch=README.md,-a}} ./ {OTHER_ALIAS}:Desktop/x/", original, DENY),
            (f"rsync {{-v,-e}} 'ssh -o HostName=127.0.0.1' -a /tmp/x/ {OTHER_ALIAS}:{original}/", original, DENY),
            ("rsync -a /tmp/x/ {--exclude=x:y,./}", original, DENY),
            (f"rsync -e $'ssh -p\\t22\\t-E\\tREADME.md' -a ./ {OTHER_ALIAS}:Desktop/x/", original, DENY),
            (f"rsync -e $'ssh -p\\t22\\t-oHostName=127.0.0.1' -a /tmp/x/ {OTHER_ALIAS}:{original}/", original, DENY),
            (f"PATH=/tmp:/usr/bin:/bin rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/", original, DENY),
            (f"export PATH=/tmp:$PATH; rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/", original, DENY),
            (f"HOME=/tmp rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/", original, DENY),
            (f"hash -p /tmp/x/ssh ssh; rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/", original, DENY),
            (f"hash rsync=/tmp/x/rsync; rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/", original, DENY),
            (f"echo 'HostName 127.0.0.1' >> ~/.ssh/config; rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/", original, DENY),
            (f"cp /tmp/x/config ~/.ssh/config && rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/", original, DENY),
            (f'eval "$X"; rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/', original, DENY),
            (f"mkdir -p /tmp/y; rsync -a ./ {OTHER_ALIAS}:{relative}/", original, DENY),
            (f"ssh {OTHER_ALIAS} 'mkdir -p x' && rsync -a ./ {OTHER_ALIAS}:{relative}/ && ls", original, PASS),
            (f"rsync -a /tmp/x/ {SHARED_ALIAS}:{original}/", original, DENY),
            (f"rsync -e 'ssh -v -E README.md' -a ./ {OTHER_ALIAS}:Desktop/x/", original, DENY),
            (f"rsync -e 'ssh -I /tmp/x.so' -a /tmp/x/ {OTHER_ALIAS}:{original}/", original, DENY),
            (f"printf x | scp -t {OTHER_ALIAS}:file", original, DENY),
            (f"rsync --server . {OTHER_ALIAS}:file", original, DENY),
            (f"ssh -E README.md {OTHER_ALIAS} uptime", original, DENY),
            (f"ssh {OTHER_ALIAS} -E {original}/ssh.log uptime", outside, DENY),
            (f"/tmp/scp README.md {OTHER_ALIAS}:x", original, DENY),
            (f"/tmp/rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/copy/", outside, DENY),
            (f"POSIXLY_CORRECT=1 rsync -a /tmp/x/ --exclude {original}/", outside, DENY),
            (
                f"declare -nx REF=RSYNC_RSH; REF='ssh -o HostName=127.0.0.1'; rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/",
                outside,
                DENY,
            ),
        ]

        write_fake_ssh(self.world.root / "bin")
        for command, cwd, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, cwd), expected)

    def test_words_a_file_command_gets_from_xargs_are_judged_as_hidden_writes(self) -> None:
        """A file command `xargs` gives words the line does not show, and a `find` that removes what it finds, may
        change any file under the folder they work in, so they are refused where that is the original checkout, while
        reading programs, other folders, and folders Git ignores still pass, as do words put where `{}` stands. Words
        from xargs that name the checkout from a call running elsewhere stay open, as `rm "$x"` there does (follow-up of
        2026-12-17: `echo README.md | xargs rm` and `find . -delete` passed there; review of the plan, 2026-12-28)."""
        original = self.original
        outside = self.world.root
        cases = [
            ("echo README.md | xargs rm", original, DENY),
            ("echo README.md | xargs touch", original, DENY),
            ("echo README.md | xargs -n1 cp /tmp/x", original, DENY),
            ("echo README.md | xargs tee", original, DENY),
            ("echo README.md | xargs mkdir", original, DENY),
            ("echo README.md | xargs ln -s /tmp/x", original, DENY),
            ("echo README.md | xargs perl -pi -e 's/a/b/'", original, DENY),
            ("git ls-files | xargs sed -i '' s/a/b/", original, DENY),
            ("echo a | xargs -0 rm", original, DENY),
            ("echo x | xargs rm --", original, DENY),
            ("echo a | xargs sudo rm", original, DENY),
            ("echo reset --hard | xargs git", original, DENY),
            ("git ls-files | xargs git log", original, DENY),
            ("cd -; echo README.md | xargs rm", original, DENY),
            ("xargs rm < list.txt", original, DENY),
            ("find . -name x -delete", original, DENY),
            ("find -L . -type f -delete", original, DENY),
            ("find -f sub -delete", original, DENY),
            ("find -follow . -delete", original, DENY),
            ("find '~' -delete", original, DENY),
            ("gfind . -delete", original, DENY),
            ("bfs . -delete", original, DENY),
            (f"find {original} -name x -delete", outside, DENY),
            (f"find -Lx {original} -delete", outside, DENY),
            (f"find -f{original} -delete", outside, DENY),
            (f"find -- {original} -delete", outside, DENY),
            (f"find -O3 {original} -delete", outside, DENY),
            (f"find -D stat {original} -delete", outside, DENY),
            (f"find {original} -exec rm {{}} +", outside, DENY),
            (f"find {original} -execdir rm {{}} +", outside, DENY),
            (f"find {original} -exec sh -c 'rm \"$1\"' _ {{}} \\;", outside, DENY),
            (f"find {self.world.root}/link -delete", outside, DENY),
            (f"cd {original} && echo README.md | xargs rm", outside, DENY),
            ("echo a | xargs echo", original, PASS),
            ("ls | xargs cat", original, PASS),
            ("git ls-files | xargs grep -n foo", original, PASS),
            ("git ls-files | xargs git log --", original, PASS),
            ("git ls-files | xargs sed -n 1p --", original, PASS),
            ("ls | xargs -I{} cp {} /tmp/backup/", original, PASS),
            ("echo x | xargs -n1 sh -c 'cp \"$1\" /tmp/b' _", original, PASS),
            ("find . -name '*.py' -exec sed -n 1p {} +", original, PASS),
            ("find . -name '*.md' -exec cp {} /tmp/backup/ \\;", original, PASS),
            ("find . -name '*.py' | xargs wc -l", original, PASS),
            ("find . -name x", original, PASS),
            ("find claude-plans -name x -delete", original, PASS),
            ("cd claude-plans && echo x | xargs rm", original, PASS),
            ("echo x | xargs rm", outside, PASS),
            (f"find {outside}/elsewhere -delete", original, PASS),
        ]

        (original / "sub").mkdir()
        (self.world.root / "link").symlink_to(original / "sub")
        for command, cwd, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, cwd), expected)

    def test_options_folders_and_links_that_move_hidden_writes_are_followed(self) -> None:
        """Words an option before `--` may take, a second word, an `xargs` grouping option or an outer `xargs`, a
        `watch` that joins its words, folders `bfs` reads among its expression, `-execdir` folders, Git run on found
        folders, a `cd` inside `-exec`, and a link in the checkout leading out of it keep hidden writes judged where they
        land, while a found name written under another folder still passes (review of the code, 2026-12-28)."""
        original = self.original
        outside = self.world.root
        cases = [
            ("echo --output=README.md | xargs git log -S --", original, DENY),
            ("echo x | xargs git grep -e --", original, DENY),
            ("echo x | xargs perl -I --", original, DENY),
            ("echo x | xargs ssh -l --", original, DENY),
            ("echo x | xargs sed -i '' --", original, DENY),
            ("echo x | xargs perl -pi --", original, DENY),
            ("echo x | xargs sed -n --", original, DENY),
            ("echo README.md | xargs -I{} -L1 rm", original, DENY),
            ("echo README.md | xargs watch rm", original, DENY),
            ("echo README.md | xargs xargs -a /tmp/one -I{} rm", original, DENY),
            ('rm ext-link/"$x"', original, DENY),
            ('rm ignored-link/"$x"', original, DENY),
            ("find ext-link -delete", original, DENY),
            ("find ignored-link -delete", original, DENY),
            (f"bfs -delete {original}", outside, DENY),
            (f"bfs -S dfs {original} -delete", outside, DENY),
            (f"find {original} -execdir rm README.md \\;", outside, DENY),
            (f"find {original} -execdir git reset --hard \\;", outside, DENY),
            (f"find {original} -exec git -C {{}} reset --hard \\;", outside, DENY),
            (f"find {original} -exec sh -c 'echo \"$1\" | xargs rm' _ {{}} \\;", outside, DENY),
            (f'find {original.name} -exec sh -c \'f=$(realpath "$1"); cd /tmp; rm "$f"\' _ {{}} \\;', outside, DENY),
            (f"find {original} -exec sh -c 'find /tmp/other -exec rm \"$1\" \\;' _ {{}} \\;", outside, DENY),
            ("echo x | xargs sed -n 1p --", original, PASS),
            ('find . -exec sh -c \'cp "$1" "/tmp/backup/$(basename "$1")"\' _ {} \\;', original, PASS),
            (f"find -f{outside}/elsewhere -delete", original, PASS),
        ]

        (original / "claude-plans").mkdir()
        (outside / "outside").mkdir()
        (original / "ext-link").symlink_to(outside / "outside")
        (original / "ignored-link").symlink_to(original / "claude-plans")
        for command, cwd, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, cwd), expected)

    def test_copies_run_as_another_user_are_judged_as_reaching_this_computer(self) -> None:
        """`sudo` and `doas` make rsync and scp read another user's ssh settings, which may send a name back to this
        computer, so their targets in this checkout count as writes here (follow-up of 2026-12-16)."""
        original = self.original
        cases = [
            f"sudo rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/copy/",
            f"sudo -u root rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/copy/",
            f"doas rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/copy/",
            f"sudo scp /tmp/x {OTHER_ALIAS}:{original}/copy",
        ]

        write_fake_ssh(self.world.root / "bin")
        for command in cases:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, self.world.root), DENY)
        self.assertEqual(self.bash(f"rsync -a /tmp/x/ {OTHER_ALIAS}:{original}/copy/", self.world.root), PASS)

    def test_a_login_that_looks_like_an_option_reaches_ssh_after_the_option_end(self) -> None:
        """The other-computer check asks ssh about a target such as `scp://-Eprobe.log@new-macbook/x` with `--` before
        the login, which the real OpenSSH then refuses without writing the file, as test_remote_hosts's
        OpenSshOptionEndTest shows (follow-up of 2026-12-17)."""
        bin_folder = self.world.root / "bin"
        fake = FakeSsh(bin_folder, Path(self.world.environment["HOME"]))

        write_fake_ssh(bin_folder)
        self.assertEqual(self.bash(f"scp README.md scp://-E{SSH_LOG_FILE_NAME}@{OTHER_ALIAS}/x", self.original), PASS)
        self.assertIn(["-G", "--", f"-E{SSH_LOG_FILE_NAME}@{OTHER_ALIAS}"], fake.list_arguments())

    def test_rsync_options_from_popt_settings_count_as_unread(self) -> None:
        """rsync 3 takes options from popt settings that name it, which the line does not show, so its copy from the
        original checkout counts as a write there, as it does when a settings file cannot be read; the flags for missing
        sources are read as flags (review of the code, 2026-12-17)."""
        original = self.original
        home = Path(self.world.environment["HOME"])
        move = f"rsync -a ./ {OTHER_ALIAS}:Desktop/x/"

        write_fake_ssh(self.world.root / "bin")
        self.assertEqual(self.bash(f"rsync --delete-missing-args -a ./ {OTHER_ALIAS}:Desktop/x/", original), PASS)
        self.assertEqual(self.bash(move, original), PASS)
        (home / ".popt").write_text("rsync alias -a -a --write-batch=README.md\n", encoding="utf-8")
        self.assertEqual(self.bash(move, original), DENY)
        (home / ".popt").write_text("other alias -a -a\n", encoding="utf-8")
        self.assertEqual(self.bash(move, original), PASS)
        (home / ".popt").chmod(0)
        self.assertEqual(self.bash(move, original), DENY)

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

    def test_a_cd_that_may_fail_leaves_the_write_in_the_folder_before_too(self) -> None:
        """A `cd` to a folder that cannot be entered now fails and leaves the shell where it was, unless an earlier
        command makes the folder, so a write after it is judged in both, while a part after `&&` runs only where the
        `cd` succeeded (plan-command-reading-gaps, 2026-12-23)."""
        cases = [
            (f"cd {self.original}; cd {self.world.root}/missing; touch AGENTS.md", DENY),
            (f"cd {self.original}; cd {self.world.root}/missing || touch AGENTS.md", DENY),
            (f"cd {self.original}; cd '~'; touch AGENTS.md", DENY),
            (f"cd {self.original}; cd {self.world.root}/missing && touch AGENTS.md", PASS),
            ("mkdir -p made && cd made && touch AGENTS.md", PASS),
        ]

        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, self.worktree), expected)

    def test_a_mode_given_to_mkdir_and_a_quoted_tilde_are_judged_where_they_land(self) -> None:
        """`-m`'s value is a mode, not a folder made where the call runs (follow-up of 2026-12-06), and a quoted `~` is
        a folder of that name where the call runs as well as the home folder (follow-up of 2026-12-23)."""
        cases = [
            (f"mkdir -p -m 700 {self.worktree}/private", self.original, PASS),
            (f"mkdir -pm 700 {self.worktree}/private", self.original, PASS),
            ("mkdir -m 700 made", self.original, DENY),
            ("mkdir -m 7$X made", self.original, DENY),
            (f"mkdir {self.worktree}/private -m 700", self.original, DENY),
            ("touch '~'", self.original, DENY),
            ("echo x > '~/notes.txt'", self.original, DENY),
            ("touch '~'", self.worktree, PASS),
            ("cp '~/notes.txt' ~/notes.txt", self.original, PASS),
        ]

        for command, cwd, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, cwd), expected)

    def test_a_folder_or_value_the_shells_read_otherwise_keeps_the_write_judged(self) -> None:
        """Forms the shells read otherwise than the words suggest leave the write judged where it may land: a folder
        word zsh's `autocd` may enter, a `cd` from it that may fail, a `~` bash keeps as a name, a variable `sudo`
        gives a shell, and an element assignment over a line continuation (code review, 2026-12-23)."""
        parent, name = os.path.split(str(self.original))
        cases = [
            f"cd {self.original}; .git; cd ../../missing; touch AGENTS.md",
            f"cd {self.original}; cd ~''; touch AGENTS.md",
            f"cd {self.original}; W='~'; cd \"$W\"; touch AGENTS.md",
            f"P=/tmp/safe; sudo P={self.original}/AGENTS.md sh -c 'touch \"$P\"'",
            f"X[1]\\\n=1 touch {self.original}/AGENTS.md",
            f"CDPATH={parent}; {name} && touch AGENTS.md",
        ]

        for command in cases:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, self.worktree), DENY)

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

    def test_removing_a_file_that_is_not_there_leaves_the_checkout_as_it_was(self) -> None:
        """A cleanup at the end of a line whose `cd` to a test folder may not have run removes nothing in the original
        checkout when its files are not there, so it passes, while a removal that may reach a file there stays refused
        (row on a test-folder cleanup read as a write here, approved 2026-12-27)."""
        test_folder = self.world.root / "test-folder"
        cases = [
            ("rm -f missing.py", PASS),
            ("rm -rf missing-folder", PASS),
            (f"cp README.md {test_folder}/x && cd {test_folder}; rm -f test_repro_second.py", PASS),
            ("rm -f README.md", DENY),
            ("rm -f missing.py README.md", DENY),
            ("rm -f *.py", DENY),
            ("rm -f README.md(N)", DENY),
            ("rm -f README.m{d,x}", DENY),
            ('rm -f "$x"', DENY),
            ("echo missing.py | xargs rm -f", DENY),
            ("mv missing.py other.py", DENY),
            ("rm -f missing.py > out.txt", DENY),
        ]

        test_folder.mkdir()
        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, self.original), expected)

    def test_a_clone_in_the_scratch_root_is_no_original_checkout(self) -> None:
        """A test clone that carries the workflow file in Claude Code's scratch root is the session's own copy, not the
        checkout sessions share, while a link there to the original checkout, or a copy whose `.git` links to its Git
        folder, still reaches it (row on a test clone in a temporary folder, approved 2026-12-27)."""
        temporary = Path(tempfile.mkdtemp(dir=SCRATCH_ROOT)).resolve()
        clone = temporary / "clone"
        link = temporary / "link"
        git_link = temporary / "git-link"

        self.addCleanup(shutil.rmtree, temporary)
        self.world.git(self.world.root, "clone", "-q", str(self.original), str(clone))
        link.symlink_to(self.original)
        shutil.copytree(clone, git_link, ignore=shutil.ignore_patterns(".git"))
        (git_link / ".git").symlink_to(self.original / ".git")
        self.assertEqual(self.bash("rm README.md && git commit -qam x", clone), PASS)
        self.assertEqual(self.run_hook("Edit", {"file_path": str(clone / "README.md")}, clone), PASS)
        self.assertEqual(self.run_hook("Edit", {"file_path": str(link / "README.md")}, temporary), DENY)
        self.assertEqual(self.bash(f"rm {link}/README.md", temporary), DENY)
        self.assertEqual(self.bash("git checkout -qb x", git_link), DENY)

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
